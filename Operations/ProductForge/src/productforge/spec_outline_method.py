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


def _migration_inputs(segment, _node, _assignment, _eid) -> dict:
    run = segment.run
    return {**_checkout(run), "workflow_id": workflow.info().workflow_id, "directions": _inputs(run)["directions"]}


def _write_inputs(segment, _node, assignment, _eid) -> dict:
    run = segment.run
    inputs = _inputs(run)
    gaps = {gap["criterion_id"] for gap in run.remaining["gaps"]} if run.remaining else set()
    # RemainingWork carries bounded summaries. The prior evaluation also pins the
    # unabridged failures; retain them through replay rather than splitting/truncating prose.
    exact = run.method_data.get("failures_by_criterion", {})
    return {**_checkout(run), "workflow_id": workflow.info().workflow_id, "round": inputs["round"],
            "attempt": run.segment, "directions": inputs["directions"], "scope": inputs["scope"],
            "prior_failures": [failure for criterion in (_CHECK, _DIRECTIONS) if criterion in gaps
                               for failure in exact[criterion]],
            "executor_ref": run.definition["executor_refs"][assignment["executor_id"]]}


def _commit_inputs(segment, _node, _assignment, _eid) -> dict:
    run = segment.run
    inputs = _inputs(run)
    return {**_checkout(run), "mode": "outline", "node": _write_key(run), "round": inputs["round"],
            "scope": inputs["scope"], "base_commit": inputs["scope"].get("base_commit", "")}


def _has_commit(result: dict) -> bool:
    return bool(result.get("commit"))


async def _settled(segment, node, _eid, result, success) -> None:
    if not success:
        segment.stop = TechnicalStop(f"Outline {node} failed: {result.get('summary', 'missing result evidence')}")
        return
    if node == "migrate":
        segment.run.method_data["migration"] = {"layout": _inputs(segment.run)["layout_migration"],
                                                "commit": result["commit"], "files": result["files"]}
    if node in ("migrate", "commit"):
        segment.run.head = result["commit"]


def _check_failures(check: dict, target: str, migration_failures=()) -> list[str]:
    failures = list(check["failures"])
    actual = check.get("layout", "")
    if target == "layered" and actual in ("legacy", "split"):
        failures.append(
            "spec/: this round writes the layered layout; keep spec/map.md and the layered paths "
            "instead of a legacy or split outline"
        )
    elif target in ("legacy", "split") and actual in ("legacy", "split", "layered") and actual != target:
        detail = {"layered": "do not create spec/map.md or switch to the layered layout",
                  "split": "do not create spec/contracts.md or switch to the split layout",
                  "legacy": "keep spec/contracts.md and do not switch to the legacy layout"}[actual]
        failures.append(f"spec/: this round keeps the {target} layout without layout_migration; {detail}")
    return failures + list(migration_failures)


def _direction_failures(writer: dict) -> list[str]:
    reports: dict[str, list[bool]] = {}
    for row in writer["directives_applied"]:
        reports.setdefault(row["directive"], []).append(row["applied"])
    return [f"{key}: confirmed directive was not reported applied exactly once"
            for key in writer["expected_directives"] if reports.get(key) != [True]]


async def _effect(run, segment, name: str, payload: dict, succeeded=lambda _result: True) -> tuple[dict, dict]:
    eid = effect_id(f"{segment.graph_id}.{name}")
    effect = await run.start_effect(f"v2_{name}", payload, eid, graph_id=segment.graph_id)
    result, receipt, ref = await run.settle(*effect, succeeded)
    if receipt["outcome"] != "succeeded":
        raise TechnicalStop(f"Outline effect {eid} did not succeed")
    return result, ref


class OutlineMethod:
    handlers = {
        "productforge.spec_outline_migrate": NodeHandler("v2_migrate_layout", _migration_inputs, _has_commit, _settled),
        f"productforge.{_WRITE}": NodeHandler("v2_outline", _write_inputs, lambda row: "expected_directives" in row, _settled),
        "productforge.spec_outline_commit": NodeHandler("v2_commit_spec", _commit_inputs, _has_commit, _settled),
    }

    async def instantiate(self, run) -> dict:
        stages = [("write", "task", _WRITE), ("commit", "decision", "spec_outline_commit")]
        if run.remaining is None and _inputs(run).get("layout_migration"):
            stages.insert(0, ("migrate", "start", "spec_outline_migrate"))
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
        needs_human = writer["needs_human"] or bool(writer["questions"])
        note = {"round_num": _inputs(run)["round"], "steps": 2}
        summary = writer["summary"]
        await run.notice("outline", key=_write_key(run), step=1, status="needs_human" if needs_human else "running",
                         summary=summary, detail=summary, **note)
        key = "outline_check" if run.segment == 1 else "outline_check-fix"
        await run.notice("outline_check", key=key, phase="start", step=2, **note)
        check, ref = await _effect(run, segment, "outline_check", {**_checkout(run), "commit": run.head},
                                   lambda result: result.get("commit") == run.head)
        mechanical = _check_failures(check, writer["target_layout"], writer["migration_failures"])
        directions = _direction_failures(writer)
        outcomes = {
            _CHECK: "unmet" if mechanical else "satisfied",
            _DIRECTIONS: ("unmet" if directions else "not_run" if writer["expected_directives"] and
                          (mechanical or needs_human) else "satisfied"),
        }
        await run.notice("outline_check", key=key, step=2, status="check_failed" if mechanical else "pass",
                         verdict="fail" if mechanical else "pass", failures=len(mechanical), **note)
        failures = {_CHECK: mechanical, _DIRECTIONS: directions}
        eid = effect_id(f"{segment.graph_id}.evaluation")
        evaluator = run.definition["evaluator_executor_id"]
        # Pin the unabridged, criterion-specific failures alongside the underlying receipts.
        content = {"commit": run.head, "evaluator_id": evaluator, "selection_authority": "operation_fixed",
                   "outcomes": outcomes, "failures_by_criterion": failures}
        exact = records.artifact_reference(effect_id(f"{eid}.details"), "r1", canonical(content))
        await run.write(artifacts=[{"reference": exact, "content": content}])
        evidence = [row["result_reference"] for row in segment.evidence if row["result_reference"]]
        return Evaluation(eid, evaluator, outcomes, [*evidence, ref, exact], summary,
                          {"failures_by_criterion": failures, "questions": writer["questions"],
                           "proposals": writer["proposals"]}, director_stop=needs_human)

    def continuation_gaps(self, evaluation: Evaluation) -> dict[str, str]:
        failures = evaluation.domain["failures_by_criterion"]
        return {key: "\n".join(failures[key]) or "Wait for the committed Outline check before confirming directions."
                for key, outcome in evaluation.outcomes.items() if outcome != "satisfied"}

    async def post_step(self, run, segment, checkpoint, evaluation, disposition) -> None:
        domain = evaluation.domain
        proposals = run.method_data.setdefault("proposals", [])
        proposals.extend(domain["proposals"])
        if disposition.outcome == "continue":
            run.method_data["failures_by_criterion"] = domain["failures_by_criterion"]
            return  # Keep the Outline-only ancestry for a scoped corrective write.

        inputs = _inputs(run)
        checkout = _checkout(run)
        run.questions = domain["questions"]
        question_ids = []
        if run.questions:
            result, _ = await _effect(run, segment, "write_questions", {**checkout, "questions": run.questions})
            question_ids = result["question_ids"]
        complete = disposition.outcome == "complete"
        if complete and inputs["directions"]:
            await _effect(run, segment, "mark_directions_applied", {**checkout, "directions": inputs["directions"]})
        observed_at = workflow.now().replace(microsecond=0).isoformat().replace("+00:00", "Z")
        await _effect(run, segment, "render_status", {**checkout, "source_commit": run.head, "observed_at": observed_at})
        result, _ = await _effect(run, segment, "commit_records", {**checkout, "label": "outline-records",
                                                                  "round": inputs["round"]}, _has_commit)
        run.head = result["commit"]
        status = "outlined" if complete else "needs_human" if evaluation.director_stop else "check_failed"
        failures = [failure for items in domain["failures_by_criterion"].values() for failure in items]
        run.result_fields.update(status=status, commit=run.head, failures=failures, question_ids=question_ids,
                                 proposals=list(dict.fromkeys(proposals)))
        if "migration" in run.method_data:
            run.result_fields["layout_migration"] = run.method_data["migration"]
        await run.notice("outline_done", round_num=inputs["round"], step=2, steps=2, status=status,
                         verdict="pass" if complete else "fail", summary=evaluation.summary, detail=evaluation.summary,
                         failures=len(failures), questions=len(question_ids), commit=run.head[:7])


METHOD = OutlineMethod()
