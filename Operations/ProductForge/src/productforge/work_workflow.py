"""Temporal interpreter for admitted ProductForge Work; graph data never runs as code."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

with workflow.unsafe.imports_passed_through():
    from operationkit import core, work
    from operationkit.canonical import canonical
    from productforge import config, work_records as records
    from productforge.graph import emit_notify
    from productforge.models import WorkRunInput
    from productforge.usage_policy import OBSERVE_USAGE_OPTIONS
    from productforge.work_activities import DEFINITE_FAILURE, PROVIDER_LIMIT, ComposeGraphInput

_READ_WRITE = {"start_to_close_timeout": timedelta(seconds=30), "retry_policy": RetryPolicy(maximum_attempts=3)}
_EFFECT_TIMEOUT = timedelta(hours=3)
_EFFECT_OPTIONS = {"schedule_to_close_timeout": _EFFECT_TIMEOUT, "heartbeat_timeout": timedelta(seconds=45)}
_EFFECT_RETRY = RetryPolicy(initial_interval=timedelta(seconds=5), backoff_coefficient=2, maximum_attempts=3)
_ADMISSION_FIRST_DELAY = timedelta(minutes=1)
_ADMISSION_MAX_DELAY = timedelta(minutes=30)
_USAGE_CAP = timedelta(hours=6)
_USAGE_FIRST_DELAY = timedelta(minutes=5)
_USAGE_MAX_DELAY = timedelta(minutes=30)
_STAGE = {"implement": ("worker", 1), "review": ("task_review", 2), "integrate": ("integrate", 3),
          "check": ("checks", 4), "evaluate": ("eval", 5)}


class _DirectorStop(Exception):
    pass


class _TechnicalStop(Exception):
    pass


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


def _id(value: str) -> str:
    return core.core_id(value, "pf-run")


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


def _delay(until: datetime) -> float:
    # Even if the reset passed while an observation was in transit, reobserve rather than using it.
    return max(1.0, (until - workflow.now()).total_seconds())


class _Run:
    def __init__(self, params: WorkRunInput, admitted: dict):
        self.params, self.admitted = params, admitted
        self.spec, self.pins = admitted["spec"], admitted["pins"]
        self.definition = admitted["definition"]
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
        self.cancelling = False

    async def write(self, *rows: tuple[str, dict], artifacts: list[dict] | None = None) -> dict:
        return await workflow.execute_activity("write_work_state", {
            "work_id": self.params.work_id, "records": list(rows), "artifacts": artifacts or [],
        }, **_READ_WRITE)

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

    async def gate_fixed(self, executor: str, gate: _UsageWait, *, all_candidates: bool = False) -> dict:
        keys = sorted(self.definition["executor_refs"]) if all_candidates else [executor]
        while True:
            gate.check(executor)
            usage, _ = await self.observe(keys)
            gate.check(executor)
            action, value = _decision(usage, executor, [executor])
            if action == "allow":
                return usage
            await workflow.sleep(_delay(gate.defer(executor, value if action == "wait" else None)))

    def require_profile_budget(self) -> None:
        if self.max_profiles is not None and self.profile_invocations >= self.max_profiles:
            raise _DirectorStop("승인된 실행 횟수 한도에 도달했습니다.")

    async def start_effect(self, activity_name: str, params, effect_id: str, *, graph_id: str | None = None,
                           generation: int = 1, profile: bool = False):
        if profile:
            self.require_profile_budget()
        issued = workflow.now()
        intent = records.execution_intent(
            effect_id=effect_id, fencing_token=self.fence, generation=generation, work_run_id=self.run_id,
            issued_at=issued.isoformat(), expires_at=(issued + _EFFECT_TIMEOUT).isoformat(),
            content={"activity": activity_name, "input": params},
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
        handle = workflow.start_activity(
            activity_name, params, activity_id=effect_id, **_EFFECT_OPTIONS,
            retry_policy=_EFFECT_RETRY,
        )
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
        except ActivityError as error:
            error_type = _error_type(error)
            if error_type == DEFINITE_FAILURE:
                result = {"failed": True, "summary": error.cause.message}
            elif error_type == PROVIDER_LIMIT:
                result = {"failed": True, "provider_limit": True, "summary": "Provider reported a usage limit"}
            else:
                # No reconciled outcome after technical retry: do not take a failure edge.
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
                             refresh_candidates: bool = False) -> tuple:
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
                                             generation=generation)

    async def notice(self, node: str, *, key: str | None = None, phase: str = "end", step: int | None = None,
                     task: str = "", status: str = "running", summary: str = "", **facts) -> None:
        # Notify has its own durable idempotency key and delivery outbox; delivery must not affect a build verdict.
        try:
            await emit_notify(workflow_id=workflow.info().workflow_id, project=self.admitted["project"],
                              node=node, notice_node_key=key, round_num=max(1, self.segment), phase=phase, task=task,
                              status=status, summary=summary, verdict=status if status in ("pass", "fail") else "",
                              facts={"segment": self.segment, **facts}, step=step, steps=5 if step else None)
        except ActivityError:
            workflow.logger.warning("Build progress notice did not settle: %s/%s", node, phase)

    async def compose(self) -> dict:
        self.require_profile_budget()
        executor, gate = self.definition["manager_executor_id"], _UsageWait()
        usage = await self.gate_fixed(executor, gate, all_candidates=True)
        params = ComposeGraphInput(self.params.work_id, self.params.work_spec_revision, self.run_id, self.segment,
                                   usage, self.remaining, self.findings, self.usage_index, self.head)
        # Hash a plain JSON payload for the intent (the Temporal converter also accepts it as ComposeGraphInput).
        effect_id = _id(f"{self.run_id}.s{self.segment}.compose")
        inputs = asdict(params)
        effect = await self.start_effect("compose_graph", inputs, effect_id, profile=True)
        result, _, _ = await self.resume_limited(effect, "compose_graph", inputs, effect_id, gate, executor,
                                                 lambda row: row["outcome"] == "composed", refresh_candidates=True)
        if result is None or result.get("failed"):
            raise _TechnicalStop("Manager composition did not settle")
        if result["outcome"] != "composed":
            self.questions.extend(result.get("questions", []))
            raise _DirectorStop(result["summary"])
        if result["resolved_definition"] != self.definition:
            raise _DirectorStop("승인된 팀 정의와 일치하지 않는 그래프를 반환합니다.")
        return result

    async def segments(self, predecessor_results: list[dict]) -> tuple[str, str]:
        for index in range(1, self.max_segments + 1):
            self.segment = index
            self.usage_refs = []
            self.checks = []
            segment = await self.compose()
            graph_id = _id(f"{self.run_id}.s{index}")
            try:
                progress = work.start(self.spec, self.definition, segment["graph_spec"], segment["nodes"],
                                      segment["edges"], segment["assignments"], self.admitted["limits"])
            except ValueError as error:
                raise _DirectorStop("빌드 그래프가 실행 검증을 통과하지 못했습니다.") from error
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
            checkpoint, graph_evidence = await _Segment(self, graph_id, segment, progress).execute()
            await self.save_run("running")  # the checkpoint closed the active graph, even while evaluation waits
            summary = await self.evaluate(graph_id, checkpoint, graph_evidence)
            if self.assessment["completion_state"] == "complete":
                return "complete", summary
            if "continuation_policy" not in self.spec:
                return "return_to_director", f"추가 실행이 승인되지 않아 디렉터에게 반환합니다. {summary}"
            if self.repeats >= self.max_repeats:
                return "return_to_director", f"같은 미충족 기준이 반복되어 디렉터에게 반환합니다. {summary}"
            if index == self.max_segments:
                return "return_to_director", f"실행 구간 한도에 도달해 디렉터에게 반환합니다. {summary}"
            await self.save_run("running")
            await self.end_notice("return_to_director", summary)
        raise AssertionError("Missing segment disposition")

    async def evaluate(self, graph_id: str, checkpoint: dict, graph_evidence: list[dict]) -> str:
        self.require_profile_budget()
        executor, gate = self.definition["evaluator_executor_id"], _UsageWait()
        await self.gate_fixed(executor, gate)
        admitted = {row["criterion_id"]: row for row in self.spec["acceptance_criteria"]}
        ids = list(admitted)
        criteria = [self.admitted["context"]["criteria"][cid] for cid in ids]
        eid = _id(f"{graph_id}.eval")
        params = dict(effect_id=eid, project=self.admitted["project"], target=self.admitted["target"],
                      work_id=self.params.work_id, integration_head=self.head, initial_head=self.initial_head,
                      checkpoint_digest=checkpoint["checkpoint_digest"], graph_state=checkpoint["state"],
                      graph_evidence=graph_evidence, criteria=criteria, admitted_criteria=[admitted[cid] for cid in ids],
                      previously_satisfied=[],  # every admitted criterion is a current target
                      segment=self.segment, evaluator_role=self.definition["evaluator_role"],
                      evaluator_role_digest=self.definition["evaluator_role_digest"],
                      executor_ref=self.definition["executor_refs"][executor],
                      requirement_sections=self.admitted["context"]["requirements"],
                      spec_sha=self.admitted["context"]["pin"].removeprefix("Specs@"))
        effect = await self.start_effect("evaluate", params, eid, graph_id=graph_id, profile=True)
        outcome, _, result_ref = await self.resume_limited(effect, "evaluate", params, eid, gate, executor, lambda _: True,
                                                           graph_id=graph_id)
        if outcome is None or outcome.get("failed"):
            raise _TechnicalStop("EvalOfficer did not settle")
        judgments = {row["ac"].lower(): row for row in outcome["judgments"]}
        if sorted(judgments) != sorted(ids) or len(judgments) != len(outcome["judgments"]):
            raise _TechnicalStop("Evaluation did not judge exactly the admitted criteria")
        core_terms = {"met": "satisfied", "unmet": "unmet", "not_run": "not_run"}
        evidence = [result_ref, *outcome["evidence_references"]]
        outcomes = {cid: core_terms[row["status"]] for cid, row in judgments.items()}
        evaluation = records.run_evaluation(self.spec, run_id=graph_id, work_run_id=self.run_id,
                                            checkpoint_digest=checkpoint["checkpoint_digest"], evaluation_id=eid,
                                            evaluator_id=executor, evidence_references=evidence, outcomes=outcomes)
        rows = [{"criterion_id": cid, "outcome": outcomes[cid], "evaluation_ids": [eid], "evidence_references": evidence}
                for cid in ids]
        self.assessment = records.completion_assessment(
            self.pins, self.spec, criterion_outcomes=rows, work_run_id=self.run_id,
            graph_run_ids=self.graph_ids, assessment_id=_id(f"{graph_id}.assessment"),
            assessor_id=executor, assessed_at=workflow.now().isoformat(),
        )
        refs = await self.write(("RunEvaluation", evaluation), ("CompletionAssessment", self.assessment))
        self.assessment_ref = refs["CompletionAssessment"]
        self.findings.extend(outcome["findings"])
        summary = outcome["summary"]
        self.questions.extend(outcome.get("questions", []) if outcome.get("needs_spec") else [])
        await self.notice("eval", step=5, status="needs_spec" if self.questions else
                          ("pass" if all(value == "satisfied" for value in outcomes.values()) else "fail"),
                          summary=summary, ac_met=sum(o == "satisfied" for o in outcomes.values()), ac_total=len(ids))
        if self.questions:
            raise _DirectorStop(summary)
        if self.assessment["completion_state"] == "complete" and checkpoint["state"] != "completed":
            raise _DirectorStop("인수 기준은 충족했지만 빌드 그래프의 실행 조건을 충족하지 못했습니다.")
        if self.assessment["completion_state"] == "incomplete":
            gap_rows = [row for row in rows if row["outcome"] != "satisfied"]
            remaining = records.remaining_work(self.pins, self.assessment, remaining_work_id=_id(f"{graph_id}.remaining"),
                                               summaries={row["criterion_id"]: judgments[row["criterion_id"]]["reason"][:512]
                                                          for row in gap_rows})
            self.repeats = (self.repeats + 1 if self.remaining and
                            self.remaining["gap_signature"] == remaining["gap_signature"] else 1)
            self.remaining = remaining
            await self.write(("RemainingWork", remaining))
        return summary

    async def end_notice(self, outcome: str, summary: str) -> None:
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
        self.implement_nodes = [row for row in segment["nodes"] if row.get("handler_id") == "productforge.implement"]
        self.reviewed = {edge["target_node_id"]: edge["source_node_id"] for edge in self.edges
                         if self.nodes[edge["target_node_id"]].get("handler_id") == "productforge.review"
                         and edge["condition"] == "success"}
        self.implementations: dict[str, dict] = {}
        self.reviews: dict[str, dict] = {}
        self.approved: dict[str, dict] = {}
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
        usage, evidence = await self.run.observe(allowed)
        gate.check(nid)
        action, value = _decision(usage, executor, allowed)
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

    def dependencies(self, node_id: str) -> dict[str, str]:
        ancestors: set[str] = set()
        todo = [node_id]
        while todo:
            target = todo.pop()
            for edge in self.edges:
                src = edge["source_node_id"]
                if edge["target_node_id"] == target and "max_traversals" not in edge and src not in ancestors:
                    ancestors.add(src)
                    todo.append(src)
        return {row["implementation"]["branch"]: row["implementation"]["branch_head"]
                for nid, row in self.approved.items() if nid in ancestors}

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
        handler = node["handler_id"].removeprefix("productforge.")
        effect_id = _id(f"{self.graph_id}.{nid}.n{self.progress.steps + 1}")
        run = self.run
        inputs = dict(work_id=run.params.work_id, work_spec_revision=run.params.work_spec_revision, segment=run.segment,
                      project=run.admitted["project"], target=run.admitted["target"], context=run.admitted["context"],
                      node=node, assignment=assignment, effect_id=effect_id, base_commit=self.base, integration_head=run.head)
        if assignment:
            inputs["executor_ref"] = run.definition["executor_refs"][assignment["executor_id"]]
        if handler == "implement":
            inputs.update(dependencies=self.dependencies(nid), rework=self.implementations.get(nid),
                          rework_findings=self.reviews.get(nid, {}).get("findings", []))
        elif handler == "review":
            iid = self.reviewed[nid]
            inputs.update(reviewed_node=self.nodes[iid], implementation=self.implementations[iid])
        elif handler == "integrate":
            if len(self.approved) != len(self.implement_nodes):
                raise _TechnicalStop("Integration barrier has unreviewed implementations")
            # A known partial merge may be followed by a graph-level retry using the new exact head.
            inputs.update(approved=list(self.approved.values()), base_commit=run.head, lock_owner=run.lock_owner)
        elif handler == "check":
            inputs["implement_nodes"] = self.implement_nodes
        intent, task = await run.start_effect("execute_work_node", inputs, effect_id, graph_id=self.graph_id,
                                              generation=generation or 1, profile=assignment is not None)
        self.progress = work.dispatch(self.progress, nid)
        succeeded = lambda row: self._success(handler, row)
        if assignment:
            task = asyncio.create_task(run.resume_limited(
                (intent, task), "execute_work_node", inputs, effect_id, self.gates.pop(nid), assignment["executor_id"],
                succeeded, graph_id=self.graph_id, generation=generation,
                can_resume=lambda: self.stop is None and nid not in self.progress.reconcile_node_ids,
                on_limit=lambda receipt, ref: self.evidence.append({"node_id": nid, "handler": handler,
                                                                    "receipt": receipt, "result_reference": ref}),
            ))
        else:
            task = asyncio.create_task(run.settle(intent, task, succeeded))
        self.running[nid] = (intent, task, generation, handler)
        self.started.add(nid)

    @staticmethod
    def _success(handler: str, result: dict) -> bool:
        if result.get("needs_spec") or result.get("failed"):
            return False
        if handler == "implement":
            return not (result["scope_violations"] or result["commit_violations"])
        if handler == "review":
            return result["verdict"] == "pass"
        if handler == "integrate":
            return result["integrate_ok"]
        return result["checks_passed"]

    async def settle(self, nid: str) -> None:
        intent, task, generation, handler = self.running.pop(nid)
        try:
            result, receipt, ref = await task
        except _DirectorStop as error:
            if handler == "integrate":
                # Earlier merges in this invocation may have completed before the limited pane.
                self.run.head = ""
            self.progress = work.advance(self.progress, nid, "failure", assignment_generation=generation)
            if not isinstance(self.stop, _TechnicalStop):
                self.stop = error
            return
        except (_TechnicalStop, ActivityError) as error:
            if handler == "integrate":
                self.run.head = ""
            if isinstance(error, ActivityError):
                # A failed read or intent write prevented the next request.
                # The preceding provider response has already been journaled.
                self.progress = work.advance(self.progress, nid, "failure", assignment_generation=generation)
                self.stop = _TechnicalStop(f"Could not resume {nid}: {error}")
            else:
                self.stop = error  # receipt failure: keep this invocation active for reconciliation
            return
        if not (result and result.get("provider_limit")):  # already journaled by on_limit
            self.evidence.append({"node_id": nid, "handler": handler, "receipt": receipt, "result_reference": ref})
        if result is None:
            if handler == "integrate":
                self.run.head = ""  # the integration effect may have changed it
            self.stop = _TechnicalStop(f"Effect {receipt['effect_id']} did not settle")
            return  # Keep the invocation active in the checkpoint for reconciliation.
        success = self._success(handler, result)
        self.progress = work.advance(self.progress, nid, "success" if success else "failure", assignment_generation=generation)
        if handler == "implement" and success:
            self.implementations[nid] = result
        elif handler == "review":
            iid = self.reviewed[nid]
            self.reviews[iid] = result
            if success:
                self.approved[iid] = {"implementation": self.implementations[iid], "review": result}
        elif handler == "integrate":
            self.run.head = result.get("integration_head", "")
        elif handler == "check":
            self.run.checks = result.get("checks", [])
        findings = result.get("findings", [])
        if findings:
            self.run.findings.extend(findings)
        needs_spec = result.get("needs_spec", False)
        if needs_spec:
            self.run.questions.extend(result["questions"])
            if not isinstance(self.stop, _TechnicalStop):
                self.stop = _DirectorStop(result["summary"])
        elif handler == "integrate" and result.get("cleanup_blocked"):
            self.stop = _TechnicalStop("Integration cleanup blocked; the branch lock is retained")
        node, step = _STAGE[handler]
        await self.run.notice(node, key=f"{node}:{intent['effect_id']}", step=step, task=nid,
                              status="needs_spec" if needs_spec else "pass" if success else "fail",
                              summary=result.get("summary", ""), tasks_done=len(self.implementations),
                              tasks_total=len(self.implement_nodes), findings=len(findings),
                              checks_passed=sum(row["exit_code"] == 0 for row in self.run.checks),
                              checks_total=len(self.run.checks), conflicts=result.get("integrate_conflicts", 0))

    async def execute(self) -> tuple[dict, list[dict]]:
        while True:
            # Settle completed siblings first; never launch after a known terminal effect.
            completed = sorted(nid for nid, (_, task, _, _) in self.running.items() if task.done())
            if completed:
                for nid in completed:
                    await self.settle(nid)
                continue
            if not self.stop:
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
            resets = [self.waiting[nid] for nid in self.progress.ready_node_ids if nid in self.waiting] if not self.stop else []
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
        return checkpoint, self.evidence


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
            outcome, summary = "failed", "실행 오류로 빌드를 완료하지 못했습니다."
        except asyncio.CancelledError:
            # Stop new work and let already issued effects settle before giving up the branch.
            run.cancelling = True
            if lock_requested:
                await asyncio.gather(acquisition, *run.active_effects.values(), return_exceptions=True)
            await run.save_run("cancelled")
            if lock_requested:
                await workflow.execute_activity("work_branch_lock", {**lock, "release": True}, **_READ_WRITE)
            raise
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
        return result
