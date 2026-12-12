"""Temporal interpreter for admitted ProductForge Work; graph data never runs as code."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import ActivityError, ApplicationError, ChildWorkflowError, WorkflowAlreadyStartedError

with workflow.unsafe.imports_passed_through():
    from operationkit import core, work
    from operationkit.canonical import canonical
    from productforge import config, work_records as records
    from productforge.graph import emit_notify
    from productforge.models import WorkRunInput
    from productforge.usage_policy import OBSERVE_USAGE_OPTIONS
    from productforge.work_method import (
        DEFINITE_FAILURE, PROVIDER_LIMIT, Disposition, DirectorStop as _DirectorStop,
        TechnicalStop as _TechnicalStop, effect_id as _id,
    )
    from productforge.work_methods import METHODS

_READ_WRITE = {"start_to_close_timeout": timedelta(seconds=30), "retry_policy": RetryPolicy(maximum_attempts=3)}
_EFFECT_TIMEOUT = timedelta(hours=3)
_EFFECT_OPTIONS = {"schedule_to_close_timeout": _EFFECT_TIMEOUT, "heartbeat_timeout": timedelta(seconds=45)}
_EFFECT_RETRY = RetryPolicy(initial_interval=timedelta(seconds=5), backoff_coefficient=2, maximum_attempts=3)
_ADMISSION_FIRST_DELAY = timedelta(minutes=1)
_ADMISSION_MAX_DELAY = timedelta(minutes=30)
_USAGE_CAP = timedelta(hours=6)
_USAGE_FIRST_DELAY = timedelta(minutes=5)
_USAGE_MAX_DELAY = timedelta(minutes=30)
class _UsageWait:
    def __init__(self):
        self.deadline: datetime | None = None
        self.backoff = _USAGE_FIRST_DELAY

    def check(self, subject: str) -> None:
        if self.deadline is not None and workflow.now() >= self.deadline:
            raise _DirectorStop(f"{subject}: 제공자 사용 한도를 6시간 안에 확인하거나 해소하지 못했습니다.")

    def defer(self, subject: str, reset: datetime | None = None) -> datetime:
        now = workflow.now()
        self.check(subject)
        if reset is not None:
            return min(self.deadline, reset) if self.deadline else reset
        if self.deadline is None:
            self.deadline = now + _USAGE_CAP
        reset = now + self.backoff
        self.backoff = min(self.backoff * 2, _USAGE_MAX_DELAY)
        return min(self.deadline, reset)


def _error_type(error: ActivityError) -> str | None:
    return error.cause.type if isinstance(error.cause, ApplicationError) else None


def _artifact(artifact_id: str, revision: str, content) -> dict:
    return {"reference": records.artifact_reference(core.core_id(artifact_id, "pf-artifact"), revision, canonical(content)),
            "content": content}


def _decision(usage: dict, executor: str, candidates: list[str]) -> tuple[str, str | datetime | None]:
    """Combine per-executor observations in order, only within the already admitted role."""
    decisions = usage["decisions"]
    if decisions[executor]["kind"] == "allow":
        return "allow", executor
    for candidate in candidates:
        if candidate != executor and decisions[candidate]["kind"] == "allow":
            return "reroute", candidate
    if any(decisions[key]["kind"] == "unknown" for key in candidates):
        return "unknown", None
    times = [datetime.fromisoformat(decisions[key]["wait_until"]) for key in candidates
             if decisions[key]["kind"] == "wait" and decisions[key].get("wait_until")]
    return ("wait", min(times)) if times else ("unknown", None)


def _composite_decision(usage: dict, executors: list[str]) -> tuple[str, datetime | None]:
    decisions = [_decision(usage, key, [key]) for key in executors]
    if any(action == "unknown" for action, _ in decisions):
        return "unknown", None
    resets = [reset for action, reset in decisions if action == "wait"]
    return ("wait", max(resets)) if resets else ("allow", None)


def _delay(until: datetime) -> float:
    # Even if the reset passed while an observation was in transit, reobserve rather than using it.
    return max(1.0, (until - workflow.now()).total_seconds())


class _Run:
    def __init__(self, params: WorkRunInput, admitted: dict):
        self.params, self.admitted = params, admitted
        self.spec, self.pins = admitted["spec"], admitted["pins"]
        self.definition = admitted["definition"]
        ref = self.definition["method"]
        self.method = METHODS[ref["method_id"], ref["method_version"]]
        self.fixed_method = ref["method_id"] != "build"
        self.method_data: dict = {}
        self.result_fields: dict = {}
        self.data: dict = {}  # method-owned state across segments
        self.run_id = _id(f"{params.work_id}.r{params.work_spec_revision}")
        info = workflow.info()
        self.fence = _id(f"pf.fence.{info.run_id}")
        self.lock_owner = {**asdict(params), "fence": self.fence}
        self.binding = _artifact(f"{self.run_id}.binding", "r1", {
            "workflow_id": info.workflow_id, "temporal_run_id": info.run_id,
            "receipt_digest": admitted["receipt_digest"], "definition_digest": core.core_digest(self.definition),
        })
        policy = self.spec.get("continuation_policy")
        bounds = self.definition["continuation"]
        self.max_segments = min(bounds["max_segments"], policy["max_segments"]) if policy else 1
        self.max_repeats = min(bounds["max_repeated_gaps"], policy["max_repeated_gap_assessments"]) if policy else 1
        self.max_profiles = policy["max_profile_invocations"] if policy else None
        self.graph_ids: list[str] = []
        self.head = self.initial_head = ""
        self.segment = 0
        self.revision = 0
        self.profile_invocations = 0
        self.unresolved: list[str] = []
        self.usage_index = 0
        self.usage_refs: list[dict] = []
        self.questions: list[dict] = []
        self.assessment = None
        self.assessment_ref = None
        self.remaining = None
        self.repeats = 0
        self.findings: list[dict] = []
        self.checks: list[dict] = []
        self.active_effects: dict = {}
        self.child_settlements: dict = {}
        self.cancelling = False

    async def write(self, *rows: tuple[str, dict], artifacts: list[dict] | None = None) -> dict:
        return await workflow.execute_activity("write_work_state", {
            "work_id": self.params.work_id, "records": list(rows), "artifacts": artifacts or [],
        }, **_READ_WRITE)

    async def retain_evidence(self, artifact_id: str, content) -> dict:
        artifact = _artifact(artifact_id, "r1", content)
        await self.write(artifacts=[artifact])
        return artifact["reference"]

    async def save_run(self, state: str, *, active: str | None = None, result: dict | None = None) -> None:
        self.revision += 1
        fields = dict(revision=self.revision, control_revision=self.revision, state=state,
                      graph_run_ids=self.graph_ids, segments_started=len(self.graph_ids),
                      profile_invocations=self.profile_invocations, repeated_gap_count=self.repeats,
                      unresolved_effect_ids=sorted(self.unresolved))
        if active:
            fields["active_graph_run_id"] = active
        if self.assessment:
            fields.update(latest_assessment_id=self.assessment["assessment_id"],
                          latest_assessment_digest=core.core_digest(self.assessment))
        if self.remaining:
            fields["last_gap_signature"] = self.remaining["gap_signature"]
        artifacts = [self.binding] if self.revision == 1 else []
        if result is not None:
            fields["result_reference"] = result["reference"]
            artifacts.append(result)
        run = records.work_run(self.pins, self.spec, work_run_id=self.run_id,
                               binding_reference=self.binding["reference"], fencing_token=self.fence, **fields)
        await self.write(("WorkRun", run), artifacts=artifacts)

    async def observe(self, executor_ids: list[str]) -> tuple[dict, dict]:
        refs = self.definition["executor_refs"]
        try:
            usage = await workflow.execute_activity("observe_usage", {key: refs[key] for key in executor_ids},
                                                    **OBSERVE_USAGE_OPTIONS)
        except ActivityError:
            usage = {"policy": {}, "decisions": {key: {"kind": "unknown"} for key in executor_ids}}
        self.usage_index += 1
        evidence = await workflow.execute_activity("write_work_usage", {
            "work_id": self.params.work_id, "index": self.usage_index, "usage": usage,
        }, **_READ_WRITE)
        self.usage_refs.append(evidence)
        return usage, evidence

    usage_gate = staticmethod(_UsageWait)

    async def gate_fixed(self, executor: str, gate: _UsageWait, *, all_candidates: bool = False) -> dict:
        internal = self.definition.get("composite_executors", {}).get(executor)
        keys = sorted(self.definition["executor_refs"]) if all_candidates else internal or [executor]
        while True:
            gate.check(executor)
            usage, _ = await self.observe(keys)
            gate.check(executor)
            action, value = _composite_decision(usage, internal) if internal else _decision(usage, executor, [executor])
            if action == "allow":
                return usage
            await workflow.sleep(_delay(gate.defer(executor, value if action == "wait" else None)))

    def require_profile_budget(self) -> None:
        if self.max_profiles is not None and self.profile_invocations >= self.max_profiles:
            raise _DirectorStop("승인된 실행 횟수 한도에 도달했습니다.")

    async def start_effect(self, activity_name: str, params, effect_id: str, *, graph_id: str | None = None,
                           generation: int = 1, profile: bool = False, child_workflow: bool = False,
                           activity_options=None):
        if profile:
            self.require_profile_budget()
        issued = workflow.now()
        intent = records.execution_intent(
            effect_id=effect_id, fencing_token=self.fence, generation=generation, work_run_id=self.run_id,
            issued_at=issued.isoformat(), expires_at=(issued + _EFFECT_TIMEOUT).isoformat(),
            content={"child_workflow" if child_workflow else "activity": activity_name, "input": params},
            **({"graph_run_id": graph_id} if graph_id else {}),
        )
        await self.write(("ExecutionIntent", intent))
        if self.cancelling:
            await self.write(("ExecutionReceipt", records.execution_receipt(
                intent, observed_at=workflow.now().isoformat(), outcome="failed",
            )))
            raise asyncio.CancelledError
        if profile:
            self.profile_invocations += 1
        if child_workflow:
            # Replay reattaches to this exact child. A technical failure never
            # starts a second feature loop on the same task branch.
            handle = asyncio.create_task(workflow.execute_child_workflow(
                activity_name, params, id=effect_id, task_queue=workflow.info().task_queue,
                result_type=dict, id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            ))
        else:
            options = activity_options or {**_EFFECT_OPTIONS, "retry_policy": _EFFECT_RETRY}
            handle = workflow.start_activity(activity_name, params, activity_id=effect_id, **options)
        self.active_effects[effect_id] = handle
        return intent, handle

    async def save_receipt(self, receipt: dict, *, artifact: dict | None = None) -> None:
        try:
            await self.write(("ExecutionReceipt", receipt), artifacts=[artifact] if artifact else None)
        except ActivityError as error:
            eid = receipt["effect_id"]
            if eid not in self.unresolved:
                self.unresolved.append(eid)
            raise _TechnicalStop(f"Could not persist effect receipt {eid}") from error

    async def settle(self, intent: dict, handle, succeeded) -> tuple[dict | None, dict, dict | None]:
        try:
            result = await asyncio.shield(handle)
        except (ActivityError, ChildWorkflowError, WorkflowAlreadyStartedError) as error:
            error_type = _error_type(error) if isinstance(error, ActivityError) else None
            if error_type == DEFINITE_FAILURE:
                result = {"failed": True, "summary": error.cause.message}
            elif error_type in (PROVIDER_LIMIT, "ProviderLimitError"):
                result = {"failed": True, "provider_limit": True, "summary": "Provider reported a usage limit"}
            else:
                # No reconciled outcome after technical retry: do not take a failure edge.
                workflow.logger.warning("Could not reconcile effect %s (%s)", intent["effect_id"], type(error).__name__)
                self.unresolved.append(intent["effect_id"])
                receipt = records.execution_receipt(intent, observed_at=workflow.now().isoformat(), outcome="outcome_unknown")
                await self.save_receipt(receipt)
                return None, receipt, None
        finally:
            if handle.done():
                self.active_effects.pop(intent["effect_id"], None)
        artifact = _artifact(f"{intent['effect_id']}.result", "r1", result)
        receipt = records.execution_receipt(intent, observed_at=workflow.now().isoformat(),
                                            outcome="succeeded" if not result.get("failed") and succeeded(result) else "failed",
                                            result_digest=artifact["reference"]["content_digest"])
        await self.save_receipt(receipt, artifact=artifact)
        return result, receipt, artifact["reference"]

    async def resume_limited(self, effect: tuple, activity: str, inputs: dict, effect_id: str, gate: _UsageWait,
                             executor: str, succeeded, *, graph_id: str | None = None, generation: int = 1,
                             can_resume=lambda: True, on_limit=lambda receipt, ref: None,
                             refresh_candidates: bool = False, activity_options=None) -> tuple:
        # Keep the task workspace and graph attempt; journal each new Activity request
        # separately. A started assignment cannot be swapped to a different executor.
        retry = 0
        while True:
            result, receipt, ref = await self.settle(*effect, succeeded)
            if not (result and result.get("provider_limit")):
                return result, receipt, ref
            on_limit(receipt, ref)
            await workflow.sleep(_delay(gate.defer(executor)))
            if self.cancelling or not can_resume():
                return result, receipt, ref
            usage = await self.gate_fixed(executor, gate, all_candidates=refresh_candidates)
            if refresh_candidates:
                inputs = {**inputs, "usage": usage, "usage_index": self.usage_index}
            if self.cancelling or not can_resume():
                return result, receipt, ref
            retry += 1
            effect = await self.start_effect(activity, inputs, _id(f"{effect_id}.limit{retry}"), graph_id=graph_id,
                                             generation=generation, activity_options=activity_options)

    async def notice(self, node: str, *, key: str | None = None, phase: str = "end", step: int | None = None,
                     steps: int | None = None, task: str = "", status: str = "running", summary: str = "",
                     round_num: int | None = None, verdict: str | None = None, detail: str = "", **facts) -> None:
        # Notify has its own durable idempotency key and delivery outbox.
        if verdict is None:
            verdict = status if status in ("pass", "fail") else ""
        try:
            await emit_notify(workflow_id=workflow.info().workflow_id, project=self.admitted["project"],
                              node=node, notice_node_key=key, round_num=round_num or max(1, self.segment), phase=phase,
                              task=task, status=status, summary=summary, verdict=verdict, detail=detail,
                              facts={"segment": self.segment, **facts}, step=step, steps=steps)
        except ActivityError:
            workflow.logger.warning("Work progress notice did not settle: %s/%s", node, phase)

    async def segments(self, predecessor_results: list[dict]) -> tuple[str, str]:
        for index in range(1, self.max_segments + 1):
            self.segment = index
            self.usage_refs = []
            self.checks = []
            segment = await self.method.instantiate(self)
            graph_id = _id(f"{self.run_id}.s{index}")
            try:
                cap = segment.get("dispatch_cap")
                if cap is not None and (type(cap) is not int or not 1 <= cap <= self.definition["max_parallel_branches"]):
                    raise ValueError("Segment dispatch cap exceeds the admitted Team cap")
                if self.fixed_method and any(row["selection_authority"] != "operation_fixed" for row in segment["assignments"]):
                    raise ValueError("Fixed Team methods require operation_fixed assignments")
                progress = work.start(self.spec, self.definition, segment["graph_spec"],
                                      segment["nodes"], segment["edges"], segment["assignments"], self.admitted["limits"])
            except ValueError as error:
                summary = ("빌드 그래프가 실행 검증을 통과하지 못했습니다." if not self.fixed_method
                           else "작업 그래프가 실행 검증을 통과하지 못했습니다.")
                raise _DirectorStop(summary) from error
            trigger = {}
            if self.remaining:
                trigger = {"trigger_kind": "remaining_work", "trigger_reference_id": self.remaining["remaining_work_id"],
                           "trigger_digest": core.core_digest(self.remaining), "predecessor_graph_run_id": self.graph_ids[-1]}
            # WorkSpec and trigger pins already bind their inputs. Reserve the
            # segment's reference slots for up to 32 predecessor results.
            graph = segment["graph_spec"]
            record = records.graph_segment(self.pins, self.spec, graph, work_run_id=self.run_id, graph_run_id=graph_id,
                                           segment_index=index, target_criterion_ids=segment["target_criterion_ids"],
                                           input_references=predecessor_results, **trigger)
            await self.write(("GraphSegment", record), ("GraphSpec", graph),
                             *(("GraphNode", row) for row in segment["nodes"]),
                             *(("GraphEdge", row) for row in segment["edges"]),
                             *(("GraphAssignment", row) for row in segment["assignments"]))
            self.graph_ids.append(graph_id)
            await self.save_run("running", active=graph_id)
            execution = _Segment(self, graph_id, segment, progress)
            checkpoint = await execution.execute()
            await self.save_run("running")  # the checkpoint closed the active graph, even while evaluation waits
            disposition = await self.evaluate(execution, checkpoint)
            if disposition.outcome != "continue":
                return disposition.outcome, disposition.summary
            await self.save_run("running")
            await self.end_notice("return_to_director", disposition.summary)
        raise AssertionError("Missing segment disposition")

    async def evaluate(self, segment: _Segment, checkpoint: dict) -> Disposition:
        assessed = await self.method.evaluate(self, segment, checkpoint)
        graph_id, outcomes = segment.graph_id, assessed.outcomes
        ids = [row["criterion_id"] for row in self.spec["acceptance_criteria"]]
        if outcomes.keys() != set(ids):
            raise _TechnicalStop("Evaluation did not judge exactly the admitted criteria")
        evaluation = records.run_evaluation(self.spec, run_id=graph_id, work_run_id=self.run_id,
                                            checkpoint_digest=checkpoint["checkpoint_digest"], evaluation_id=assessed.evaluation_id,
                                            evaluator_id=assessed.evaluator_id, evidence_references=assessed.evidence, outcomes=outcomes)
        assessment_evidence = assessed.evidence if assessed.assessment_evidence is None else assessed.assessment_evidence
        rows = [{"criterion_id": cid, "outcome": outcomes[cid], "evaluation_ids": [assessed.evaluation_id],
                 "evidence_references": assessment_evidence} for cid in ids]
        self.assessment = records.completion_assessment(
            self.pins, self.spec, criterion_outcomes=rows, work_run_id=self.run_id,
            graph_run_ids=self.graph_ids, assessment_id=_id(f"{graph_id}.assessment"),
            assessor_id=assessed.evaluator_id, assessed_at=workflow.now().isoformat(),
        )
        refs = await self.write(("RunEvaluation", evaluation), ("CompletionAssessment", self.assessment))
        self.assessment_ref = refs["CompletionAssessment"]
        remaining, repeats = None, self.repeats
        if not assessed.director_stop and self.assessment["completion_state"] == "incomplete":
            gaps = self.method.continuation_gaps(assessed)
            pending = {cid for cid in ids if outcomes[cid] != "satisfied"}
            if gaps.keys() != pending:
                raise _TechnicalStop("Continuation gaps did not match the unmet or unrun criteria")
            remaining = records.remaining_work(self.pins, self.assessment, remaining_work_id=_id(f"{graph_id}.remaining"),
                                               summaries={cid: gaps[cid][:512] for cid in ids if cid in pending})
            # BUILD histories count the first observation. Fixed methods count
            # only actual repetitions (their one-repeat limit permits a correction).
            repeats = (self.repeats + 1 if self.remaining and self.remaining["gap_signature"] == remaining["gap_signature"]
                       else int(not self.fixed_method))
        summary = assessed.summary
        if assessed.director_stop:
            disposition = Disposition("return_to_director", "domain_stop", summary)
        elif remaining is None:
            disposition = Disposition("complete", "complete", summary)
        elif "continuation_policy" not in self.spec:
            disposition = Disposition("return_to_director", "no_policy", f"추가 실행이 승인되지 않아 디렉터에게 반환합니다. {summary}")
        elif repeats >= self.max_repeats:
            disposition = Disposition("return_to_director", "repeated_gap", f"같은 미충족 기준이 반복되어 디렉터에게 반환합니다. {summary}")
        elif self.segment == self.max_segments:
            disposition = Disposition("return_to_director", "max_segments", f"실행 구간 한도에 도달해 디렉터에게 반환합니다. {summary}")
        else:
            disposition = Disposition("continue", "remaining_work", summary)
        await self.method.post_step(self, segment, checkpoint, assessed, disposition)
        if remaining is not None:
            self.remaining, self.repeats = remaining, repeats
            await self.write(("RemainingWork", remaining))
        return disposition

    async def end_notice(self, outcome: str, summary: str) -> None:
        if getattr(self.method, "owns_segment_notices", False):
            return
        status = ("pass" if outcome == "complete" else "needs_spec" if self.questions else
                  "remaining_work" if outcome == "return_to_director" else "fail")
        rows = self.assessment["criterion_outcomes"] if self.assessment else []
        await self.notice("workflow", status=status, summary=summary, commit=self.head[:7],
                          checks_passed=sum(row["exit_code"] == 0 for row in self.checks), checks_total=len(self.checks),
                          ac_met=sum(row["outcome"] == "satisfied" for row in rows),
                          ac_total=len(self.spec["acceptance_criteria"]), findings=len(self.findings), questions=len(self.questions))


class _Segment:
    def __init__(self, run: _Run, graph_id: str, segment: dict, progress: work.Progress):
        self.run, self.graph_id, self.graph, self.progress = run, graph_id, segment["graph_spec"], progress
        self.base = run.head
        self.nodes = {row["node_id"]: row for row in segment["nodes"]}
        self.edges = segment["edges"]
        self.assignments = {row["node_id"]: row for row in segment["assignments"]}
        self.data: dict = segment.get("data", {})  # method-owned, deterministic per-segment state
        self.dispatch_cap = segment.get("dispatch_cap")  # optional stricter bound within the admitted Team cap
        self.results: dict[str, dict] = {}
        self.started: set[str] = set()
        self.waiting: dict[str, datetime] = {}
        self.gates: dict[str, _UsageWait] = {}
        self.running: dict[str, tuple] = {}
        self.evidence: list[dict] = []
        self.stop: Exception | None = None

    async def assignment(self, nid: str) -> dict | None:
        assignment = self.assignments.get(nid)
        if assignment is None:
            return None
        executor = assignment["executor_id"]
        keys = ("role_id", "role_version", "role_digest", "capability_id", "capability_version", "capability_digest")
        candidates = {row["executor_id"]: row for row in self.run.definition["candidate_executors"]
                      if all(assignment[key] == row[key] for key in keys)}
        alternatives = [key for key in self.run.admitted["reroute_order"] if key in candidates and key != executor]
        allowed = [executor] if nid in self.started else [executor, *alternatives]
        gate = self.gates.setdefault(nid, _UsageWait())
        gate.check(nid)
        internal = self.run.definition.get("composite_executors", {}).get(executor)
        usage, evidence = await self.run.observe(internal or allowed)
        gate.check(nid)
        action, value = _composite_decision(usage, internal) if internal else _decision(usage, executor, allowed)
        if action in ("wait", "unknown"):
            self.waiting[nid] = gate.defer(nid, value if action == "wait" else None)
            return None
        if action == "reroute":
            generation = assignment["assignment_generation"] + 1
            assignment = records.graph_assignment(
                self.run.pins, self.run.spec, candidates[value], graph_id=self.graph["graph_id"],
                graph_revision=self.graph["graph_revision"], node_id=nid, work_run_id=self.run.run_id,
                selection_authority="limit_reroute", assignment_generation=generation, selection_evidence_reference=evidence,
            )
            await self.run.write(("GraphAssignment", assignment))
            self.progress = self.progress.with_assignment_generation(nid, generation, selection_evidence_reference=evidence)
            self.assignments[nid] = assignment
        return assignment

    async def launch(self, nid: str) -> None:
        node = self.nodes[nid]
        if "handler_id" not in node:
            self.progress = work.advance(work.dispatch(self.progress, nid), nid, "success")
            return
        if nid in self.assignments:
            self.run.require_profile_budget()
        assignment = await self.assignment(nid)
        if nid in self.waiting:
            return
        generation = assignment["assignment_generation"] if assignment else None
        handler_id = node["handler_id"]
        handler = self.run.method.handlers.get(handler_id)
        if handler is None:
            raise _TechnicalStop(f"Unregistered handler {handler_id!r}")
        name = handler_id.removeprefix("productforge.")
        effect_id = _id(f"{self.graph_id}.{nid}.n{self.progress.steps + 1}")
        run = self.run
        inputs = handler.inputs(self, nid, assignment, effect_id)
        if handler.before_start is not None:
            await handler.before_start(self)
        intent, task = await run.start_effect(handler.activity, inputs, effect_id, graph_id=self.graph_id,
                                              generation=generation or 1, profile=assignment is not None,
                                              child_workflow=handler.child_workflow, activity_options=handler.activity_options)
        self.progress = work.dispatch(self.progress, nid)
        if assignment and not handler.child_workflow:
            task = asyncio.create_task(run.resume_limited(
                (intent, task), handler.activity, inputs, effect_id, self.gates.pop(nid), assignment["executor_id"],
                handler.success, graph_id=self.graph_id, generation=generation,
                can_resume=lambda: self.stop is None and nid not in self.progress.reconcile_node_ids,
                on_limit=lambda receipt, ref: self.evidence.append({"node_id": nid, "handler": name,
                                                                    "receipt": receipt, "result_reference": ref}),
                activity_options=handler.activity_options,
            ))
        else:
            self.gates.pop(nid, None)
            task = asyncio.create_task(run.settle(intent, task, handler.success))
            if handler.child_workflow:
                run.child_settlements[effect_id] = task
        self.running[nid] = (intent, task, generation, handler)
        self.started.add(nid)

    async def settle(self, nid: str) -> None:
        intent, task, generation, handler = self.running.pop(nid)
        self.run.child_settlements.pop(intent["effect_id"], None)
        try:
            result, receipt, ref = await task
        except _DirectorStop as error:
            if handler.uncertain:
                handler.uncertain(self)
            self.progress = work.advance(self.progress, nid, "failure", assignment_generation=generation)
            if not isinstance(self.stop, _TechnicalStop):
                self.stop = error
            return
        except (_TechnicalStop, ActivityError) as error:
            if handler.uncertain:
                handler.uncertain(self)
            if isinstance(error, ActivityError):
                # A failed read or intent write prevented the next request.
                # The preceding provider response has already been journaled.
                self.progress = work.advance(self.progress, nid, "failure", assignment_generation=generation)
                self.stop = _TechnicalStop(f"Could not resume {nid}: {error}")
            else:
                self.stop = error  # receipt failure: keep this invocation active for reconciliation
            return
        if not (result and result.get("provider_limit")):  # already journaled by on_limit
            self.evidence.append({"node_id": nid, "handler": self.nodes[nid]["handler_id"].removeprefix("productforge."),
                                  "receipt": receipt, "result_reference": ref})
        if result is None:
            if handler.uncertain:
                handler.uncertain(self)
            self.stop = _TechnicalStop(f"Effect {receipt['effect_id']} did not settle")
            return  # Keep the invocation active in the checkpoint for reconciliation.
        success = not result.get("failed") and handler.success(result)
        self.progress = work.advance(self.progress, nid, "success" if success else "failure", assignment_generation=generation)
        self.results[nid] = result
        try:
            await handler.settled(self, nid, intent["effect_id"], result, success)
        except _TechnicalStop as error:
            self.stop = error

    async def execute(self) -> dict:
        while True:
            # Settle completed siblings first; never launch after a known terminal effect.
            completed = sorted(nid for nid, (_, task, _, _) in self.running.items() if task.done())
            if completed:
                for nid in completed:
                    await self.settle(nid)
                continue
            can_dispatch = not self.stop and (self.dispatch_cap is None or len(self.running) < self.dispatch_cap)
            if can_dispatch:
                ready = [nid for nid in self.progress.ready_node_ids
                         if nid not in self.waiting or self.waiting[nid] <= workflow.now()]
                if ready:
                    nid = ready[0]  # OperationKit FIFO with stable edge-ID ties
                    self.waiting.pop(nid, None)
                    try:
                        await self.launch(nid)
                    except (_DirectorStop, _TechnicalStop) as error:
                        self.stop = error
                    except ActivityError as error:
                        self.stop = _TechnicalStop(f"Could not dispatch {nid}: {error}")
                    continue
            resets = [self.waiting[nid] for nid in self.progress.ready_node_ids if nid in self.waiting] if can_dispatch else []
            delay = _delay(min(resets)) if resets else None
            if self.running:
                await workflow.wait([self.running[nid][1] for nid in sorted(self.running)], timeout=delay,
                                    return_when=asyncio.FIRST_COMPLETED)
            elif delay is not None:
                await workflow.sleep(delay)
            else:
                break
        snapshot = self.progress.to_record()
        has_unknown = bool(self.run.unresolved)
        completed = self.stop is None and self.progress.status == "completed" and not self.progress.unrepaired_failed_node_ids
        state = "unknown" if has_unknown else "completed" if completed else "failed"
        journal = _artifact(f"{self.graph_id}.progress", "r1", {"progress": snapshot, "effects": self.evidence,
                                                                "usage_references": self.run.usage_refs})
        checkpoint = records.graph_checkpoint(
            self.run.pins, self.graph, run_id=self.graph_id, state=state, checkpoint_revision=1,
            node_state=journal["content"], edge_state=snapshot["traversals"], attempt_state=snapshot["attempts"],
            assignment_generation=max(snapshot["assignment_generations"].values(), default=1),
            lock_digest=self.run.binding["reference"]["content_digest"], policy_revision=str(self.run.definition["registry_version"]),
            completed_node_ids=snapshot["completed_node_ids"], active_node_ids=snapshot["active_node_ids"],
            effect_state="unknown" if has_unknown else "reconciled" if self.evidence else "not_applicable",
        )
        await self.run.write(("GraphCheckpoint", checkpoint), artifacts=[journal])
        if self.stop:
            raise self.stop
        return checkpoint


@workflow.defn
class WorkRunWorkflow:
    @workflow.run
    async def run(self, params: WorkRunInput) -> dict:
        result = dict(work_id=params.work_id, outcome="failed", segments=0, integration_head="", assessment_ref=None,
                      questions=[], summary="승인 기록을 확인하지 못했습니다.")
        try:
            admitted = await workflow.execute_activity("load_work_admission", params, **_READ_WRITE)
        except ActivityError:
            workflow.logger.warning("Could not load admission", exc_info=True)
            info = workflow.info()
            match = config.WORK_ID_RE.fullmatch(params.work_id)
            if match:
                try:
                    await workflow.execute_activity("work_failed_admission", {
                        **asdict(params), "workflow_id": info.workflow_id, "temporal_run_id": info.run_id,
                        "fence": _id(f"pf.fence.{info.run_id}"),
                    }, **_READ_WRITE)
                except ActivityError:
                    workflow.logger.warning("Failed admission could not be persisted", exc_info=True)
            try:
                await emit_notify(workflow_id=info.workflow_id, project=match[1] if match else "productforge",
                                  node="workflow", round_num=1, phase="end", status="fail", verdict="fail",
                                  summary=result["summary"])
            except ActivityError:
                workflow.logger.warning("Admission failure notice did not settle", exc_info=True)
            return result
        run = _Run(params, admitted)
        try:
            await run.save_run("admitted")  # immutable binding fences a second workflow for this WorkSpec
        except ActivityError:
            workflow.logger.warning("Could not bind WorkRun", exc_info=True)
            await run.end_notice("failed", result["summary"])
            return result
        # Existing histories may have waited without a queue ticket or notices.
        queued = workflow.patched("build-branch-wait-v1")
        lock = {"target": admitted["target"], "owner": run.lock_owner}
        if queued:
            lock["admitted_at"] = admitted.get("admitted_at")
        lock_requested = waiting = False
        method_error = None
        try:
            predecessor_results = None if run.spec.get("after_work_ids") else []
            backoff = _ADMISSION_FIRST_DELAY
            while True:
                if predecessor_results is None:
                    observed = await workflow.execute_activity("work_predecessors", run.spec, **_READ_WRITE)
                    if observed["action"] == "return_to_director":
                        raise _DirectorStop("선행 작업이 완료될 수 없어 디렉터에게 반환합니다.")
                    if observed["action"] == "ready":
                        predecessor_results = observed["results"]
                if predecessor_results is not None:
                    lock_requested = True  # Even a lost response may have acquired the lock.
                    acquisition = workflow.start_activity("work_branch_lock", lock, **_READ_WRITE)
                    if await asyncio.shield(acquisition):
                        break
                    lock_requested = queued  # an unsuccessful acquisition can leave a queue ticket
                if queued and not waiting:
                    waiting = True
                    reason = "predecessor" if predecessor_results is None else "branch_busy"
                    await run.notice("work_wait", phase="start", task=params.work_id, status=reason)
                await workflow.sleep(backoff)
                backoff = min(backoff * 2, _ADMISSION_MAX_DELAY)
            run.initial_head = run.head = await workflow.execute_activity("work_integration_head", {
                "target": admitted["target"], "target_base": admitted["target_base"],
            }, **_READ_WRITE)
            await run.save_run("running")
            if waiting:
                await run.notice("work_wait", task=params.work_id)
            outcome, summary = await run.segments(predecessor_results)
        except _DirectorStop as error:
            outcome, summary = "return_to_director", str(error)
        except (ActivityError, _TechnicalStop) as error:
            workflow.logger.warning("WorkRun stopped: %s", error)
            failure = ("실행 오류로 빌드를 완료하지 못했습니다." if not run.fixed_method
                       else "실행 오류로 작업을 완료하지 못했습니다.")
            outcome, summary = "failed", failure
        except ApplicationError as error:
            method_error = error
            outcome, summary = "failed", error.message
        except asyncio.CancelledError:
            # Stop new work and let already issued effects settle before giving up the branch.
            run.cancelling = True
            if lock_requested:
                await asyncio.gather(acquisition, *run.active_effects.values(), *run.child_settlements.values(),
                                     return_exceptions=True)
            await run.save_run("cancelled")
            if lock_requested:
                await workflow.execute_activity("work_branch_lock", {**lock, "release": True}, **_READ_WRITE)
            raise
        result.update(run.result_fields)
        result.update(outcome=outcome, segments=len(run.graph_ids), integration_head=run.head,
                      assessment_ref=run.assessment_ref, questions=run.questions, summary=summary)
        work_result = _artifact(f"{run.run_id}.result", run.head, {"integration_head": run.head}) if outcome == "complete" else None
        try:
            await run.save_run({"complete": "completed", "return_to_director": "blocked", "failed": "failed"}[outcome],
                               result=work_result)
        except ActivityError:
            outcome, summary = "failed", "최종 작업 기록을 저장하지 못했습니다."
            result.update(outcome=outcome, summary=summary)
        else:
            if lock_requested:
                try:
                    await workflow.execute_activity("work_branch_lock", {**lock, "release": True}, **_READ_WRITE)
                except ActivityError:
                    # The next requester can reclaim it after this execution closes.
                    workflow.logger.warning("Could not release terminal branch lock", exc_info=True)
        await run.end_notice(outcome, summary)
        if method_error:
            raise method_error
        return result
