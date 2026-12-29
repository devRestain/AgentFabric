"""Fixed Work method for one admitted Outline round, including its correction."""

from temporalio import workflow

from operationkit.canonical import canonical
from productforge import registry, schemas, work_records as records
from productforge.spec_v2_activities import OUTLINE_FULL_PROMPT, OUTLINE_SCOPED_PROMPT
from productforge.work_method import Evaluation, NodeHandler, TechnicalStop, effect_id

_VERSION = "1.0.0"
_WRITE = "spec_outline_write"
_CHECK = "outline-check"
_DIRECTIONS = "directions-applied"
CAPABILITIES = {_WRITE: registry.Capability(_VERSION, OUTLINE_FULL_PROMPT + OUTLINE_SCOPED_PROMPT,
                                           schemas.NODE_SCHEMAS["outline"])}


def _checkout(run) -> dict:
    return {"project": run.admitted["project"], "worktree": run.admitted["target"]["integration_worktree"]}


def _inputs(run) -> dict:
    return run.admitted["context"]["method_inputs"]


def _write_key(run) -> str:
    return "outline" if run.segment == 1 else "outline-fix"


def _write_inputs(segment, _node, assignment, _eid) -> dict:
    run = segment.run
    inputs = _inputs(run)
    # Carry unabridged mechanical failures, not the bounded RemainingWork prose.
    return {**_checkout(run), "workflow_id": workflow.info().workflow_id, "round": inputs["round"],
            "attempt": run.segment, "admitted_commit": run.initial_head, "directions": inputs["directions"], "scope": inputs["scope"],
            "prior_failures": run.method_data.get("mechanical_failures", []),
            "executor_ref": run.definition["executor_refs"][assignment["executor_id"]],
            "role_bindings": run.definition["role_bindings"],
            **({"contract_references": inputs["contract_references"]} if inputs.get("contract_references") else {}),
            **({"slice_plan": inputs["slice"]["plan"], "source": inputs["source"],
                "authority_snapshot": inputs["authority_snapshot"]} if "slice" in inputs else {})}


async def _write_start(segment) -> None:
    run = segment.run
    facts = {"failures": len(run.method_data["mechanical_failures"])} if run.segment > 1 else {}
    await run.notice("outline", key=_write_key(run), phase="start", step=1, steps=2,
                     round_num=_inputs(run)["round"], **facts)


def _commit_inputs(segment, _node, _assignment, _eid) -> dict:
    run = segment.run
    inputs = _inputs(run)
    plan = inputs.get("slice", {}).get("plan")
    return {**_checkout(run), "node": _write_key(run), "round": inputs["round"], "admitted_commit": run.initial_head,
            "scope": inputs["scope"],
            **({"spec_adds": plan["spec_adds"], "slice_plan": plan, "discard": any(
                q["blocking"] for q in segment.results["write"]["questions"]
            )} if plan else {})}


def _has_commit(result: dict) -> bool:
    return bool(result.get("commit"))


async def _settled(segment, node, _eid, result, success) -> None:
    if not success:
        segment.halt(TechnicalStop(f"Outline {node} failed: {result.get('summary', 'missing result evidence')}"))
        return
    if node == "commit":
        segment.run.head = result["commit"]


def _unapplied_directions(run, writer: dict) -> list[str]:
    # Match the pre-port round: a corrective writer can replace the prior
    # reports, but an empty list does not erase an earlier explicit refusal.
    reports = writer["directives_applied"] or run.method_data.get("direction_reports", [])
    run.method_data["direction_reports"] = reports
    declined = {row["directive"].split("/", 1)[0] for row in reports
                if not row["applied"] and "/" in row["directive"]}
    return [did for did in _inputs(run)["directions"] if did in declined]


async def _effect(run, segment, name: str, payload: dict, succeeded=lambda _result: True) -> tuple[dict, dict]:
    eid = effect_id(f"{segment.graph_id}.{name}")
    effect = await run.start_effect(f"v2_{name}", payload, eid, graph_id=segment.graph_id)
    result, receipt, ref = await run.settle(*effect, succeeded)
    if receipt["outcome"] != "succeeded":
        raise TechnicalStop((result or {}).get("summary") or f"Outline effect {eid} did not succeed")
    return result, ref


class OutlineMethod:
    owns_segment_notices = True
    handlers = {
        f"productforge.{_WRITE}": NodeHandler("v2_outline", _write_inputs, lambda row: "directives_applied" in row, _settled,
                                            before_start=_write_start),
        "productforge.spec_outline_commit": NodeHandler("v2_commit_spec", _commit_inputs, _has_commit, _settled),
    }

    async def instantiate(self, run) -> dict:
        stages = [("write", "task", _WRITE), ("commit", "decision", "spec_outline_commit")]
        graph_key = {"graph_id": effect_id(f"{run.run_id}.s{run.segment}.graph"), "graph_revision": 1}
        criteria = ([gap["criterion_id"] for gap in run.remaining["gaps"]] if run.remaining else
                    [row["criterion_id"] for row in run.spec["acceptance_criteria"]])
        nodes = [records.graph_node(**graph_key, node_id=node, node_kind=kind, handler_id=f"productforge.{handler}",
                                    handler_version=_VERSION, **({"criterion_ids": criteria} if node == "write" else {}))
                 for node, kind, handler in stages]
        edges = [records.graph_edge(**graph_key, edge_id=f"e{idx}", source_node_id=source[0], target_node_id=target[0],
                                    condition="success") for idx, (source, target) in enumerate(zip(stages, stages[1:]), 1)]
        graph = records.graph_spec(run.pins, **graph_key, start_node_id=stages[0][0], max_steps=len(nodes),
                                   nodes=nodes, edges=edges)
        writer = next(row for row in run.definition["candidate_executors"] if row["role_id"] == "spec_draft_full")
        assignment = records.graph_assignment(run.pins, run.spec, writer, **graph_key, node_id="write",
                                              work_run_id=run.run_id, selection_authority="operation_fixed")
        return {"graph_spec": graph, "nodes": nodes, "edges": edges, "assignments": [assignment],
                "target_criterion_ids": criteria}

    async def evaluate(self, run, segment, checkpoint) -> Evaluation:
        writer = segment.results["write"]
        questions = run.method_data.setdefault("questions", [])
        questions.extend(writer["questions"])
        needs_human = any(question["blocking"] for question in questions)
        note = {"round_num": _inputs(run)["round"], "steps": 2}
        summary = writer["summary"]
        await run.notice("outline", key=_write_key(run), step=1, status="needs_human" if needs_human else "running",
                         summary=summary, detail=summary, questions=len(questions), **note)
        evidence = [row["result_reference"] for row in segment.evidence if row["result_reference"]]
        mechanical = segment.results["commit"].get("failures", [])
        if not needs_human:
            key = "outline_check" if run.segment == 1 else "outline_check-fix"
            await run.notice("outline_check", key=key, phase="start", step=2, **note)
            payload = {**_checkout(run), "commit": run.head, "base_commit": run.initial_head, "draft": bool(mechanical)}
            if scope_ref := _inputs(run).get("scope_ref"):
                payload["scope_ref"] = scope_ref
            if references := _inputs(run).get("contract_references"):
                payload["contract_references"] = references
            check, ref = await _effect(run, segment, "outline_check", payload,
                                       lambda result: result.get("commit") == run.head)
            evidence.append(ref)
            mechanical = list(dict.fromkeys([*mechanical, *check["failures"]]))
            await run.notice("outline_check", key=key, step=2, status="check_failed" if mechanical else "pass",
                             verdict="fail" if mechanical else "pass", failures=len(mechanical), **note)
        unapplied = _unapplied_directions(run, writer)
        outcomes = {
            _CHECK: "not_run" if needs_human else "unmet" if mechanical else "satisfied",
            _DIRECTIONS: ("unmet" if unapplied else "not_run" if _inputs(run)["directions"] and
                          (mechanical or needs_human) else "satisfied"),
        }
        failures = {_CHECK: mechanical, _DIRECTIONS: [f"{did}: writer reported a directive unapplied" for did in unapplied]}
        eid = effect_id(f"{segment.graph_id}.evaluation")
        evaluator = run.definition["evaluator_executor_id"]
        # Pin the unabridged, criterion-specific failures alongside the underlying receipts.
        content = {"commit": run.head, "evaluator_id": evaluator, "selection_authority": "operation_fixed",
                   "outcomes": outcomes, "failures_by_criterion": failures}
        exact = records.artifact_reference(effect_id(f"{eid}.details"), "r1", canonical(content))
        await run.write(artifacts=[{"reference": exact, "content": content}])
        return Evaluation(eid, evaluator, outcomes, [*evidence, exact], summary,
                          {"failures_by_criterion": failures, "unapplied_directions": unapplied,
                           "needs_human": needs_human, "proposals": writer["proposals"]},
                          director_stop=needs_human or (not mechanical and bool(unapplied)))

    def continuation_gaps(self, evaluation: Evaluation) -> dict[str, str]:
        failures = evaluation.domain["failures_by_criterion"]
        return {key: "\n".join(failures[key]) or "Wait for the committed Outline check before confirming directions."
                for key, outcome in evaluation.outcomes.items() if outcome != "satisfied"}

    async def post_step(self, run, segment, checkpoint, evaluation, disposition) -> None:
        domain = evaluation.domain
        proposals = run.method_data.setdefault("proposals", [])
        proposals.extend(domain["proposals"])
        if disposition.outcome == "continue":
            run.method_data["mechanical_failures"] = domain["failures_by_criterion"][_CHECK]
            return  # Keep the Outline-only ancestry for a scoped corrective write.

        inputs = _inputs(run)
        checkout = _checkout(run)
        run.questions = run.method_data["questions"]
        question_ids = []
        if run.questions:
            result, _ = await _effect(run, segment, "write_questions", {**checkout, "questions": run.questions})
            question_ids = result["question_ids"]
        outlined = evaluation.outcomes[_CHECK] == "satisfied"
        unapplied = domain["unapplied_directions"]
        directions = [did for did in inputs["directions"] if did not in unapplied]
        if outlined and directions:
            await _effect(run, segment, "mark_directions_applied", {**checkout, "directions": directions})
        observed_at = workflow.now().replace(microsecond=0).isoformat().replace("+00:00", "Z")
        await _effect(run, segment, "render_status", {**checkout, "source_commit": run.head, "observed_at": observed_at,
                      **({"authority_snapshot": inputs["authority_snapshot"]} if "slice" in inputs else {})})
        result, _ = await _effect(run, segment, "commit_records", {**checkout, "label": "outline-records",
                                                                  "round": inputs["round"],
                                                                  "keep_draft": bool(segment.results["commit"].get("failures"))}, _has_commit)
        run.head = result["commit"]
        status = "outlined" if outlined else "needs_human" if domain["needs_human"] else "check_failed"
        failures = domain["failures_by_criterion"][_CHECK]
        run.result_fields.update(status=status, commit=run.head, failures=failures, question_ids=question_ids,
                                 proposals=list(dict.fromkeys(proposals)), unapplied_directions=unapplied)
        await run.notice("outline_done", round_num=inputs["round"], step=2, steps=2, status=status,
                         verdict="pass" if outlined else "fail", summary=evaluation.summary, detail=evaluation.summary,
                         failures=len(failures), questions=len(question_ids), commit=run.head[:7])


METHOD = OutlineMethod()
