"""ProductForge's fixed Cycle Work method: feature fan-out, exact merge and readiness."""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import timedelta
from typing import Any

from temporalio import workflow

from productforge import registry, work_records as records
from productforge.graph import COMMIT_RETRY, COMMIT_TIMEOUT, SPEC_PROVIDER_ACTIVITY_ARGS
from productforge.integration_plan import PREREQUISITE_FAILED
from productforge.models import SpecFeatureInput, SpecSnapshotInput, cycle_payload
from productforge.spec_feature_graph import (
    CommitV2RecordsInput,
    IntegratedReviewActivityInput,
    MarkDirectionsInput,
    MergePassedFeaturesInput,
    PrepareCycleInput,
    PrepareCycleWorktreesInput,
    ReadinessGateV2Input,
    RenderStatusInput,
    WriteCycleRecordInput,
    WriteQuestionsInput,
)
from productforge.specs import feature_of_spec_path
from productforge.work_method import Evaluation, NodeHandler, TechnicalStop, effect_id

_FEATURE_RESULTS = ("pass", "budget_exhausted", "needs_human", "scope_violation", "outline_proposal", PREREQUISITE_FAILED)
CAPABILITIES = {"spec_feature_loop": registry.Capability(
    "1.0.0",
    "Run SpecFeatureWorkflow on one pinned feature branch, bounded by the admitted scope and review budget. "
    "Detail, find/fix and review return a domain verdict; only an exact verified commit is a merge candidate.",
    {"type": "object", "required": ["feature", "branch", "workflow_id", "result", "verified_commit"],
     "properties": {"feature": {"type": "string"}, "branch": {"type": "string"}, "workflow_id": {"type": "string"},
                    "result": {"enum": list(_FEATURE_RESULTS)}, "verified_commit": {"type": "string"}}},
)}
_MECHANICAL = {"start_to_close_timeout": COMMIT_TIMEOUT, "retry_policy": COMMIT_RETRY}
_GIT = {**_MECHANICAL, "start_to_close_timeout": timedelta(minutes=2)}
_PREPARE = {**_GIT, "retry_policy": replace(COMMIT_RETRY, non_retryable_error_types=["ValueError", "KeyError", "FileNotFoundError"])}
_REVIEW = {**SPEC_PROVIDER_ACTIVITY_ARGS, "retry_policy": replace(
    SPEC_PROVIDER_ACTIVITY_ARGS["retry_policy"], non_retryable_error_types=["ProviderLimitError"],
)}


def _edit_feature(path: str) -> str | None:
    return feature_of_spec_path(path.removeprefix("spec/")) if path.startswith("spec/") else None


def _declared_scope_targets(scope: dict) -> tuple[set[str], set[str]]:
    writes = {fid for edit in scope["edits"] if (fid := _edit_feature(edit["path"])) is not None}
    return writes, writes | set(scope["verify"])


def _project_child_scope(scope: dict, fid: str) -> dict:
    if not scope:
        return {}
    return {**scope, "edits": [edit for edit in scope["edits"] if _edit_feature(edit["path"]) == fid],
            "verify": {fid: scope["verify"][fid]} if fid in scope["verify"] else {}}


def _checkout(run) -> dict:
    return {"worktree": run.admitted["target"]["integration_worktree"], "project": run.admitted["project"]}


async def _notice(segment, node: str, step: int, *, phase="end", status="running", verdict="", summary="", **facts):
    cycle = segment.data["cycle"]
    await segment.run.notice(node, round_num=cycle, phase=phase, step=step, steps=5, status=status,
                             verdict=verdict, summary=summary, detail=summary, cycle=cycle, **facts)


async def _effect(run, name: str, params, eid: str, *, graph_id=None, options=_MECHANICAL):
    payload = cycle_payload(params)
    if isinstance(params, PrepareCycleInput) and not params.scope_ref:
        payload.pop("scope_ref")
        payload.pop("slice_plan")
    if isinstance(params, (ReadinessGateV2Input, RenderStatusInput)):
        for key in ("required_feature_passes", "reached_features", "authority_snapshot"):
            if payload.get(key) is None:
                payload.pop(key, None)
    effect = await run.start_effect(name, payload, eid, graph_id=graph_id, activity_options=options)
    result, _, ref = await run.settle(*effect, lambda _: True)
    if result is None or result.get("failed"):
        raise TechnicalStop(f"{name} did not settle successfully")
    return result, ref


def _prepare_inputs(segment, *_):
    run, plan = segment.run, segment.data["plan"]
    return asdict(PrepareCycleWorktreesInput(
        **_checkout(run), specs_repo=run.admitted["context"]["specs_repo"], cycle=segment.data["cycle"],
        base_commit=plan["base_commit"], features=plan["verify_scope"],
    ))


async def _prepare_settled(segment, _nid, _eid, _result, success):
    _require_success("prepare", success)
    plan = segment.data["plan"]
    await _notice(segment, "feature_start", 1, status="running" if plan["detail_scope"] else "skipped",
                  features_run=len(plan["verify_scope"]))


def _feature_inputs(segment, nid, _assignment, _eid):
    fid = nid.removeprefix("feature.")
    plan, inputs = segment.data["plan"], segment.run.admitted["context"]["method_inputs"]
    scope = plan["scope"]
    wt = segment.results["prepare"]["worktrees"][fid]
    run_detail = fid in (plan["detail_scope"] if scope else plan["detail_reasons"])
    payload = cycle_payload(SpecFeatureInput(
        project=segment.run.admitted["project"], feature=fid, cycle=segment.data["cycle"],
        worktree=wt["worktree"], branch=wt["branch"], base_commit=plan["base_commit"],
        carried_findings=[f for f in plan["carried_findings"] if f.get("feature") == fid or (not scope and not f.get("feature"))],
        review_budget=1 if scope.get("mode") == "micro" else inputs.get("review_budget", 5),
        issue_cap=inputs.get("issue_cap", 10), run_detail=run_detail,
        detail_reasons=plan["detail_reasons"].get(fid, []),
        first_detail=not scope and run_detail and not plan["detail_done_before"],
        adjustments=plan["adjustments"] if run_detail else [], decisions=plan["feature_decisions"][fid],
        review_baseline=plan["review_baselines"].get(fid, ""), outline_approval=inputs["outline_approval"],
        source=plan["source"], evidence=plan["evidence"][fid], scope=_project_child_scope(scope, fid),
        role_bindings=segment.run.definition["role_bindings"],
        first_scoped_review=bool(plan.get("slice")) and fid not in plan["review_baselines"],
    ))
    if not plan.get("slice"):
        payload.pop("first_scoped_review")
    return payload


def _require_success(node: str, success: bool) -> None:
    if not success:
        raise TechnicalStop(f"Cycle node {node} did not return valid execution evidence")


async def _feature_settled(segment, nid, eid, result, success):
    _require_success(nid, success)
    fid = nid.removeprefix("feature.")
    if (result["feature"], result["workflow_id"], result["branch"]) != (
        fid, eid, segment.results["prepare"]["worktrees"][fid]["branch"],
    ):
        raise TechnicalStop(f"Feature result does not match the admitted child binding: {nid}")


def _feature_record(out: dict) -> dict:
    record = {key: out[key] for key in ("result", "reviews", "findings", "branch", "commit", "workflow_id",
                                        "detail_ran", "verified_commit", "review_modes", "adjustments", "evidence_requests")}
    if out["outline_proposals"]:
        record["result"] = "outline_proposal"
    elif any(q["blocking"] for q in out["questions"]):
        record["result"] = "needs_human"
    return dict(record, basis="")


def _merge_inputs(segment, *_):
    plan = segment.data["plan"]
    outputs = {fid: segment.results[f"feature.{fid}"] for fid in plan["verify_scope"]}
    features = {fid: _feature_record(result) for fid, result in outputs.items()}
    segment.data.update(outputs=outputs, features=features)
    payload = asdict(MergePassedFeaturesInput(
        **_checkout(segment.run), cycle=segment.data["cycle"], base_commit=plan["base_commit"],
        decisions=plan["decision_blobs"], source_commit=plan["source"].get("commit", ""), evidence=plan["evidence"],
        slice_scope=plan["scope"] if plan.get("slice") else {},
        candidates=[{"feature": fid, "branch": row["branch"], "verified_commit": row["verified_commit"]}
                    for fid, row in features.items() if row["result"] == "pass"],
    ))
    if not plan.get("slice"):
        payload.pop("slice_scope")
    return payload


async def _merge_settled(segment, _nid, _eid, result, success):
    _require_success("merge", success)
    segment.run.head = result["commit"]
    features = segment.data["features"]
    for fid, basis in result["bases"].items():
        features[fid]["basis"] = basis
    for fid, paths in result["conflicts"].items():
        row = features[fid]
        row["result"] = "conflict"
        row["findings"] = [*row["findings"], {"severity": "high", "requirement": fid,
                                             "text": f"Merge conflict integrating {fid}: {', '.join(paths) or 'conflicting changes'}"}]
    if features:
        conflicts, merged = len(result["conflicts"]), len(result["merged"])
        await _notice(segment, "merge", 2, status="conflict" if conflicts else "pass", verdict="fail" if conflicts else "pass",
                      merged=merged, conflicts=conflicts, features_passed=merged,
                      features_exhausted=sum(row["result"] == "budget_exhausted" for row in features.values()))


async def _snapshot_settled(segment, _nid, _eid, result, success):
    _require_success("snapshot", success)
    if segment.run.head != result["commit"] or not result["digest"]:
        raise TechnicalStop("Cycle snapshot does not bind the exact merged commit")


def _adjustment_status(plan, features, merged):
    merged = set(merged)
    status = {}
    for did in plan["adjustments"]:
        reports = {fid: features[fid]["adjustments"].get(did, "not_applied") for fid in plan["detail_scope"]}
        applied = bool(reports) and all(
            verdict in ("applied", "not_needed") and fid in merged and features[fid]["detail_ran"]
            for fid, verdict in reports.items()
        )
        if plan["scope"]:
            applied = applied and set(plan["verify_scope"]) <= merged
            if set(plan["detail_scope"]) != set(plan["all_features"]):
                applied = applied and "applied" in reports.values()
        status[did] = {"status": "applied" if applied else "queued", "features": reports}
    return status


def _cycle_summary(disposition, domain, *, scoped):
    merged = len(domain["merged"])
    if disposition.outcome == "complete":
        return domain["integrated_summary"] or "모든 기능 검증과 통합 검토를 통과했습니다."
    if disposition.outcome == "continue":
        return f"통과한 기능 {merged}개를 반영했고 남은 항목을 다음 사이클에서 이어갑니다."
    if domain["stop_reason"] == "outline":
        return "개요 수준 수정이 필요해 사이클을 멈추고 개요 검토로 전환합니다."
    if domain["stop_reason"] == "question":
        return "사용자 답변이 필요한 차단 질문이 있어 사이클을 멈췄습니다."
    if disposition.reason == "max_segments":
        return f"사이클 한도에 도달해 중단했습니다(통과 병합 {merged}개)."
    if scoped:
        return "지정 범위 작업을 마쳤지만 남은 승인 조건이 있어 자동 계속 없이 중단했습니다."
    return "같은 미충족 기준이 반복되어 사이클을 중단했습니다."


class CycleMethod:
    owns_segment_notices = True
    handlers = {
        "productforge.spec_cycle_prepare": NodeHandler("v2_prepare_cycle_worktrees", _prepare_inputs,
                                                       lambda row: "worktrees" in row, _prepare_settled, activity_options=_GIT),
        "productforge.spec_feature_loop": NodeHandler("SpecFeatureWorkflow", _feature_inputs,
                                                      lambda row: row.get("result") in _FEATURE_RESULTS,
                                                      _feature_settled, child_workflow=True),
        "productforge.spec_cycle_merge": NodeHandler("v2_merge_passed_features", _merge_inputs,
                                                     lambda row: "commit" in row, _merge_settled, activity_options=_GIT),
        "productforge.spec_cycle_snapshot": NodeHandler("compute_spec_snapshot", lambda segment, *_: asdict(
            SpecSnapshotInput(**_checkout(segment.run))), lambda row: "digest" in row,
            _snapshot_settled, activity_options=_MECHANICAL),
    }

    async def instantiate(self, run) -> dict:
        inputs = run.admitted["context"]["method_inputs"]
        cycle = inputs["cycle"] + run.segment - 1
        adjustments = [did for did in inputs.get("adjustments", []) if did not in run.data.get("applied_adjustments", [])]
        # Selection needs the pinned preparation result before the graph can be frozen.
        # It reads the Specs tree; feature worktrees are materialized only by the start node.
        graph_id = effect_id(f"{run.run_id}.s{run.segment}")
        plan, ref = await _effect(run, "v2_prepare_cycle", PrepareCycleInput(
            **_checkout(run), cycle=cycle, outline_approval=inputs["outline_approval"], adjustments=adjustments,
            features=inputs.get("features", []), scope=inputs["scope"],
            **({"scope_ref": inputs["scope_ref"], "slice_plan": inputs["slice"]["plan"],
                "source": inputs["source"]} if inputs.get("scope_ref") else {}),
        ), effect_id(f"{graph_id}.plan"), options=_PREPARE)
        if plan["base_commit"] != run.head or not plan["outline_approved"]:
            raise TechnicalStop("Cycle preparation does not match the approved outline and pinned head")
        scope = plan["scope"]
        selected = plan["verify_scope"]
        if inputs["scope"] != scope:
            raise TechnicalStop("Cycle preparation changed the admitted scope")
        if scope:
            writes, targets = _declared_scope_targets(scope)
            if not targets or set(selected) - targets or set(plan["detail_scope"]) - writes:
                raise TechnicalStop("Cycle preparation widened the admitted scope")
        if inputs.get("scope_ref"):
            expected = set(scope["verify"])
            required = plan.get("required_feature_passes")
            if (not isinstance(required, list) or len(set(required)) != len(required)
                    or set(selected) != expected or set(required) != expected
                    or set(required) - set(plan["all_features"])
                    or plan.get("slice", {}).get("direction_id") != inputs["scope_ref"]):
                raise TechnicalStop("Cycle preparation changed the admitted feature-pass or slice binding")
        if len(selected) + 3 > run.admitted["limits"]["max_graph_nodes"]:
            raise TechnicalStop("Cycle graph exceeds the admitted node bound")
        candidates = [row for row in run.definition["candidate_executors"] if row["role_id"] == "spec_feature_loop"]
        if len(candidates) != 1 or not run.definition.get("composite_executors", {}).get(candidates[0]["executor_id"]):
            raise TechnicalStop("Cycle requires a single admitted composite feature executor")
        profile = candidates[0]
        ids = {"graph_id": graph_id, "graph_revision": 1}
        criteria = ([row["criterion_id"] for row in run.spec["acceptance_criteria"]] if run.remaining is None
                    else [row["criterion_id"] for row in run.remaining["gaps"]])
        f_nodes = [f"feature.{fid}" for fid in selected]
        nodes = [records.graph_node(**ids, node_id=nid, node_kind=kind, handler_id=f"productforge.{handler}",
                                    handler_version="1.0.0", **fields)
                 for nid, kind, handler, fields in [
                     ("prepare", "start", "spec_cycle_prepare", {"task_reference": ref}),
                     *((nid, "task", "spec_feature_loop", {}) for nid in f_nodes),
                     ("merge", "join", "spec_cycle_merge", {"join_policy": "all"}),
                     ("snapshot", "decision", "spec_cycle_snapshot", {}),
                 ]]
        links = ([("prepare", nid) for nid in f_nodes] + [(nid, "merge") for nid in f_nodes]
                 if f_nodes else [("prepare", "merge")])
        edges = [records.graph_edge(**ids, edge_id=f"e{index:03}", source_node_id=src, target_node_id=dst, condition="success")
                 for index, (src, dst) in enumerate([*links, ("merge", "snapshot")], 1)]
        assignments = [records.graph_assignment(run.pins, run.spec, profile, **ids, node_id=nid,
                                                work_run_id=run.run_id, selection_authority="operation_fixed") for nid in f_nodes]
        return {"graph_spec": records.graph_spec(run.pins, **ids, start_node_id="prepare", max_steps=len(nodes),
                                                 nodes=nodes, edges=edges),
                "nodes": nodes, "edges": edges, "assignments": assignments, "target_criterion_ids": criteria,
                "cap": inputs.get("max_parallel"), "data": {"plan": plan, "cycle": cycle}}

    async def evaluate(self, run, segment, checkpoint: dict) -> Evaluation:
        if checkpoint["state"] != "completed":
            raise TechnicalStop("Cycle evaluation requires a completed graph")
        plan, cycle = segment.data["plan"], segment.data["cycle"]
        project = _checkout(run)
        features, outputs = segment.data["features"], segment.data["outputs"]
        snapshot, merge = segment.results["snapshot"], segment.results["merge"]
        merged = merge["merged"]
        snapshot_ref = next(entry["result_reference"] for entry in segment.evidence if entry["node_id"] == "snapshot")
        evidence = [snapshot_ref]
        eid = effect_id(f"{segment.graph_id}.eval")

        async def mechanical(name, params, suffix):
            result, ref = await _effect(run, name, params, effect_id(f"{eid}.{suffix}"), graph_id=segment.graph_id)
            evidence.append(ref)
            return result

        questions = [{"text": q["text"], "requirement": q["requirement"], "blocking": q["blocking"],
                      "raised_by": q.get("raised_by") or "productforge"} for out in outputs.values() for q in out["questions"]]
        written = await mechanical("v2_write_questions", WriteQuestionsInput(**project, questions=questions), "questions") if questions else {}
        effective = {fid: features[fid]["result"] if fid in features else ("pass" if fid in plan["valid_passed_features"] else "not_run")
                     for fid in plan["all_features"]}
        proposals = list(dict.fromkeys(p for out in outputs.values() for p in out["outline_proposals"]))
        outline = bool(proposals) or any(row["result"] == "outline_proposal" for row in features.values())
        blocking = (bool(plan["existing_open_blocking_questions"]) or bool(written.get("has_blocking"))
                    or any(q["blocking"] for q in questions) or any(row["result"] == "needs_human" for row in features.values()))
        feature_findings = [f for row in features.values() if row["result"] != "pass" for f in row["findings"]]
        high = sum(f.get("severity") == "high" for f in feature_findings)
        adjustments = _adjustment_status(plan, features, merged)
        pending = [did for did, status in adjustments.items() if status["status"] != "applied"]
        executor = run.definition["evaluator_executor_id"]
        required = plan.get("required_feature_passes")
        needed = effective if required is None else required
        reached_gaps = {reason: targets for reason, targets in plan["scope_gaps"].items() if targets} if plan.get("slice") else {}
        if plan.get("slice") and (missing := [fid for fid, out in outputs.items() if out["evidence_requests"]]):
            reached_gaps["requested_evidence"] = missing
        skipped = bool(plan["scope"]) and (not all(effective[fid] == "pass" for fid in needed)
                                            or outline or blocking or high or pending or reached_gaps)
        if skipped:
            executor = run.definition["fallback_evaluator_executor_id"]
            integrated = {"verdict": "skipped", "digest": snapshot["digest"], "findings": [], "pins": plan["pins"]}
            summary = "필수 기능 통과가 부족하거나 중단 사유가 있어 통합 검토를 생략했습니다."
        else:
            run.require_profile_budget()
            usage_offset = len(run.usage_refs)
            usage_gate = run.usage_gate()
            await run.gate_fixed(executor, usage_gate)
            name = "v2_integrated_review"
            params = cycle_payload(IntegratedReviewActivityInput(
                **project, workflow_id=workflow.info().workflow_id, cycle=cycle, commit=snapshot["commit"],
                digest=snapshot["digest"], feature_summary=features, merged=merged, pins=plan["pins"],
                source=plan["source"], scope=plan["scope"], executor_ref=run.definition["executor_refs"][executor],
                role_bindings=run.definition["role_bindings"],
                assessment_context={"work_id": run.spec["work_id"], "work_spec_digest": run.spec["spec_digest"],
                                    "acceptance_criteria": run.spec["acceptance_criteria"],
                                    "checkpoint_digest": checkpoint["checkpoint_digest"], "snapshot": snapshot_ref},
                slice_context=({"pins": plan["slice"], "manifest": plan["slice_manifest"],
                                "plan": run.admitted["context"]["method_inputs"]["slice"]["plan"]} if plan.get("slice") else {}),
            ))
            if not plan.get("slice"):
                params.pop("slice_context")
            effect = await run.start_effect(name, params, eid, graph_id=segment.graph_id, profile=True, activity_options=_REVIEW)
            limit_receipts = []
            review, _, ref = await run.resume_limited(effect, name, params, eid, usage_gate, executor, lambda _: True,
                                                      graph_id=segment.graph_id, activity_options=_REVIEW,
                                                      on_limit=lambda receipt, _: limit_receipts.append(receipt))
            if (review is None or review.get("failed") or (plan.get("slice") and
                    (review.get("slice") != plan["slice"] or review.get("digest") != snapshot["digest"]))):
                raise TechnicalStop("Cycle EvalOfficer did not settle against the pinned review inputs")
            evidence.extend([ref, await run.retain_evidence(f"{eid}.usage", {
                "usage_references": run.usage_refs[usage_offset:], "limit_receipts": limit_receipts,
            })])
            integrated = {key: review[key] for key in ("verdict", "digest", "findings", "pins")}
            summary = review["summary"]
        await _notice(segment, "integrated_review", 3, verdict=integrated["verdict"], summary=summary,
                      findings=len(integrated["findings"]), digest=snapshot["digest"].removeprefix("sha256:")[:12])
        high += sum(f.get("severity") == "high" for f in integrated["findings"])
        assessment = await mechanical("v2_readiness_gate", ReadinessGateV2Input(
            **project, integrated={key: integrated[key] for key in ("verdict", "digest")}, feature_results=effective,
            open_high_issues=high, outline_approved=plan["outline_approved"], include_criteria=True,
            expected_commit=snapshot["commit"], required_feature_passes=required, reached_features=plan.get("reached_features"),
        ), "gate")
        if assessment["digest"] != snapshot["digest"]:
            raise TechnicalStop("Readiness gate did not check the merged spec snapshot")
        await _notice(segment, "readiness_gate", 4, status="ready" if assessment["ready"] else "running",
                      verdict="pass" if assessment["ready"] else "fail", failures=len(assessment["failures"]),
                      gate_failures=len(assessment["failures"]))

        outline = outline or any(f.get("level") == "outline" for f in integrated["findings"])
        judged = assessment["criterion_failures"]
        criteria = [row["criterion_id"] for row in run.spec["acceptance_criteria"]]
        failures = {cid: list(judged.get(cid, [f"{cid}: no current readiness evidence"])) for cid in criteria}
        # A scoped Work does not reserve criteria for unrelated features, but
        # current passes for those features are still required to converge.
        failures["gate-structure"].extend(message for cid, messages in judged.items() if cid not in failures
                                          for message in messages)
        # Preserve the domain prerequisites for convergence even when the raw gate passes.
        if outline:
            failures["gate-structure"].append("An outline-level finding requires owner review.")
        if blocking and not failures["gate-no-blocking-question"]:
            failures["gate-no-blocking-question"].append("A feature requires a blocking owner answer.")
        if pending:
            failures["gate-structure"].append(f"Queued adjustments not fully applied: {', '.join(pending)}")
        if reached_gaps:
            failures["gate-structure"].extend(f"Slice scope gap ({key}): {', '.join(fids)}" for key, fids in reached_gaps.items())
        outcomes = {key: "unmet" if messages else "satisfied" for key, messages in failures.items()}
        if skipped:
            outcomes["gate-integrated-review"] = "not_run"
        reason = "outline" if outline else "question" if blocking else "no_progress" if reached_gaps else ""
        work_summary = summary if all(value == "satisfied" for value in outcomes.values()) else (
            "개요 수준 수정이 필요합니다." if outline else "사용자 답변이 필요합니다." if blocking
            else "사이클 승인 조건이 남았습니다."
        )
        # The assessment repeats its citation on every criterion. Keep the
        # full receipts in one proof rather than repeating their inventory.
        proof = await run.retain_evidence(f"{eid}.proof", {
            "commit": snapshot["commit"], "outcomes": outcomes, "failures": failures, "evidence_references": evidence,
        })
        return Evaluation(eid, executor, outcomes, [*evidence, proof], work_summary, {
            "integrated": integrated, "integrated_summary": summary, "merged": merged, "adjustments": adjustments,
            "gate": {key: assessment[key] for key in ("ready", "failures")}, "failures": failures,
            "questions": questions, "question_ids": written.get("question_ids", []), "outline_proposals": proposals,
            "outstanding_findings": len(feature_findings) + len(integrated["findings"]),
            "effective_feature_results": effective, "stop_reason": reason,
        }, director_stop=bool(reason or reached_gaps), assessment_evidence=[proof])

    def continuation_gaps(self, evaluation: Evaluation) -> dict[str, str]:
        return {cid: "; ".join(evaluation.domain["failures"][cid]) for cid, outcome in evaluation.outcomes.items()
                if outcome != "satisfied"}

    async def post_step(self, run, segment, checkpoint, evaluation, disposition) -> None:
        plan, cycle = segment.data["plan"], segment.data["cycle"]
        features, outputs = segment.data["features"], segment.data["outputs"]
        domain = evaluation.domain
        merged = domain["merged"]
        decision = {"complete": "converged", "continue": "continue", "return_to_director": "stop"}[disposition.outcome]
        stop_reason = domain["stop_reason"] or {"no_policy": "no_progress", "repeated_gap": "no_progress",
                                                "max_segments": "cycle_budget"}.get(disposition.reason, "")
        summary = _cycle_summary(disposition, domain, scoped=disposition.reason == "no_policy")
        record = {
            "cycle": cycle, "workflow_id": workflow.info().workflow_id,
            "base_commit": plan["base_commit"], "final_commit": segment.results["snapshot"]["commit"],
            "outline_approval": plan["pins"]["outline_approval"],
            "inputs": {"carried_from": plan["carried_from"], "findings": plan["carried_findings"],
                       "adjustments": plan["new_adjustments"], "carry_source_questions": plan["carry_source_questions"],
                       "excluded_findings": plan["excluded_findings"], "answered": plan["answered"],
                       **({"slice": plan["slice"]} if plan.get("slice") else
                          {"source": plan["source"]} if plan["source"] else {})},
            "detail": {"commit": plan["base_commit"], "scope": plan["detail_scope"], "reasons": plan["detail_reasons"],
                       "skipped": not plan["detail_scope"], "outline_proposals": domain["outline_proposals"],
                       "changed_features": [fid for fid in plan["all_features"] if fid in plan["changed_features"]
                                            or (fid in merged and features[fid]["detail_ran"])],
                       "findings_status": {fid: out["findings_status"] for fid, out in outputs.items() if out["findings_status"]}},
            "adjustments_status": domain["adjustments"], "features": features, "merged": merged,
            "integrated": domain["integrated"], "gate": domain["gate"], "questions": domain["question_ids"],
            "decision": decision, "stop_reason": stop_reason, "summary": summary,
        }
        observed_at = workflow.now().replace(microsecond=0).isoformat().replace("+00:00", "Z")
        project = _checkout(run)

        async def write(name, params, suffix):
            return (await _effect(run, name, params, effect_id(f"{segment.graph_id}.records.{suffix}"), graph_id=segment.graph_id))[0]

        await write("v2_write_cycle_record", WriteCycleRecordInput(**project, cycle=cycle, record=record, date=observed_at), "cycle")
        applied = [did for did, status in domain["adjustments"].items() if status["status"] == "applied"]
        if applied:
            await write("v2_mark_directions_applied", MarkDirectionsInput(**project, directions=applied), "directions")
        await write("v2_render_status", RenderStatusInput(**project, source_commit=record["final_commit"], observed_at=observed_at,
                    authority_snapshot=run.admitted["context"]["method_inputs"].get("authority_snapshot")), "status")
        commit = await write("v2_commit_records", CommitV2RecordsInput(**project, label="cycle-records", round=cycle), "commit")
        run.head = commit["commit"]
        run.data.setdefault("applied_adjustments", []).extend(applied)
        run.result_fields.update({key: value for key, value in record.items() if key not in ("summary", "questions")},
                                 commit=run.head, question_ids=domain["question_ids"], cycle_summary=summary)
        if evaluation.director_stop:
            run.questions.extend(q for q in domain["questions"] if q["blocking"])
        await _notice(
            segment, "cycle_done", 5, status=decision, verdict=domain["integrated"]["verdict"], summary=summary,
            features_total=len(plan["all_features"]), features_run=len(outputs),
            features_passed=sum(res == "pass" for res in domain["effective_feature_results"].values()),
            features_exhausted=sum(row["result"] == "budget_exhausted" for row in features.values()),
            merged=len(merged), conflicts=len(segment.results["merge"]["conflicts"]), findings=domain["outstanding_findings"],
            decision=decision, stop_reason=stop_reason, questions=len(domain["question_ids"]), commit=run.head[:7],
        )


METHOD = CycleMethod()
