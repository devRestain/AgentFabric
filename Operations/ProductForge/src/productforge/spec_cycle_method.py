"""ProductForge Cycle Work: fixed or Manager-allocated features, exact merge and readiness."""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import timedelta
import json
import re

from temporalio import workflow

from productforge import registry, spec_admission, spec_scope, work_records as records
from productforge.graph import COMMIT_RETRY, COMMIT_TIMEOUT, SPEC_PROVIDER_ACTIVITY_ARGS
from productforge.integration_plan import (
    DIRECTIVE_DONE, PREREQUISITE_FAILED, adjustment_completed, affected_features, derive_chains, direction_id, record_plan,
)
from productforge.models import SpecFeatureInput, SpecSnapshotInput, cycle_payload
from productforge.spec_feature_graph import (
    SPEC_CYCLE_COMPOSE_ACTIVITY,
    SPEC_REFERENCE_TREE_ACTIVITY,
    CommitV2RecordsInput,
    ComposeSpecCycleInput,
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
from productforge.work_method import DirectorStop, Evaluation, NodeHandler, TechnicalStop, effect_id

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


def _cycle_role_bindings(run) -> dict:
    manager = run.definition.get("method_manager_role")
    return {role: refs for role, refs in run.definition["role_bindings"].items() if role != manager}


async def _notice(segment, node: str, step: int, *, phase="end", status="running", verdict="", summary="", detail=None, **facts):
    cycle = segment.data["cycle"]
    await segment.run.notice(node, round_num=cycle, phase=phase, step=step, steps=5, status=status,
                             verdict=verdict, summary=summary, detail=summary if detail is None else detail, cycle=cycle, **facts)


async def _effect(run, name: str, params, eid: str, *, graph_id=None, options=_MECHANICAL):
    payload = params if isinstance(params, dict) else cycle_payload(params)
    if isinstance(params, PrepareCycleInput) and not params.scope_ref:
        payload.pop("scope_ref")
        payload.pop("slice_plan")
    if isinstance(params, (ReadinessGateV2Input, RenderStatusInput)):
        for key in ("required_feature_passes", "reached_features", "authority_snapshot", "contract_references"):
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


def _assignment_references(segment, fid):
    plan = segment.data["plan"]
    selectors = plan["allocation"]["references"][fid]
    references, contracts = {}, []
    admitted = segment.run.admitted["context"]["method_inputs"].get("contract_references")
    by_id = {item["id"]: item for item in admitted["items"]} if admitted else {}
    base = plan["reference_inventory"]
    for ref in selectors:
        kind, source = ref["kind"], ref.get("feature")
        if kind == "contract":
            if item := by_id.get(ref["path"]):
                contracts.append(item)
                path = item["path"]
                if meta := plan["contract_inventory"].get(path):
                    references["contract", path] = {"commit": admitted["commit"], "path": path, "blob": meta["blob"]}
            continue
        prior = segment.data.get("verified_trees", {}).get(source)
        commit, files = prior if prior is not None else (plan["base_commit"], base)
        paths = ([ref["path"]] if kind == "spec" else
                 [path for path in files if _edit_feature(path) == source])
        for path in paths:
            if meta := files.get(path):
                references["spec", path] = {"commit": commit, "path": path, "blob": meta["blob"]}
    return list(references.values()), {"commit": admitted["commit"], "items": contracts} if contracts else None


def _assigned_direction(direction, supplied):
    """Drop optional citations that no longer have a dispatched blob, not the authority."""
    return {**{key: value for key, value in direction.items() if key not in ("status", "note", "outline")},
            "references": [row for row in direction["references"] if row["path"] in supplied]}


def _review_extensions(plan, contract_references=None):
    if plan["scope"] or plan.get("slice"):
        return {}
    return {"directions": plan["rework"]["directions"], "earlier_findings": plan.get("earlier_findings", []),
            "owner_can_supersede": plan["owner_can_supersede"], "goals": {fid: row["goal"] for fid, row in plan.get("managed_assignments", {}).items()},
            "contract_references": contract_references}


def _feature_inputs(segment, nid, _assignment, _eid):
    fid = nid.removeprefix("feature.")
    plan, inputs = segment.data["plan"], segment.run.admitted["context"]["method_inputs"]
    scope = plan["scope"]
    wt = segment.results["prepare"]["worktrees"][fid]
    run_detail = fid in (plan["detail_scope"] if scope else plan["detail_reasons"])
    own = [f for f in plan["carried_findings"] if f.get("feature") == fid or (not scope and not f.get("feature"))]
    adjustments = plan["adjustments"] if run_detail else []
    baseline = plan["review_baselines"].get(fid, "")
    task = {}
    if row := plan.get("managed_assignments", {}).get(fid):
        rework = plan["rework"]
        own = rework["own_items"].get(fid, [])
        blocked = [peer for peer in plan["allocation"]["predecessors"][fid]
                   if not _verified_pass(segment.results[f"feature.{peer}"])]
        references, contracts = ([], None) if blocked else _assignment_references(segment, fid)
        supplied = {ref["path"] for ref in references}
        if contracts:
            supplied.update(item["id"] for item in contracts["items"])
        task = {"goal": row["goal"], "directives": row["adjustments"], "blocked_by": blocked,
                "directions": [_assigned_direction(rework["directions"][did], supplied) for did in row["directions"]],
                "references": references, "contract_references": contracts}
        adjustments = list(dict.fromkeys(item.split("/")[0] for item in row["adjustments"]))
        if not baseline and fid in plan["passing_baselines"]:
            # Historical pass suppresses issue hunting, but the new Detail is still reviewed in full.
            baseline = plan["base_commit"]
    elif plan.get("managed") and (plan.get("bootstrap") or plan["detail_done_before"]):
        own = plan["rework"]["own_items"].get(fid, [])
        task = {"review_only": True}
    payload = cycle_payload(SpecFeatureInput(
        project=segment.run.admitted["project"], feature=fid, cycle=segment.data["cycle"],
        worktree=wt["worktree"], branch=wt["branch"], base_commit=plan["base_commit"],
        carried_findings=own,
        review_budget=1 if scope.get("mode") == "micro" else inputs.get("review_budget", 5),
        issue_cap=inputs.get("issue_cap", 10), run_detail=run_detail,
        detail_reasons=plan["detail_reasons"].get(fid, []),
        first_detail=not scope and run_detail and not plan["detail_done_before"],
        adjustments=adjustments, decisions=plan["feature_decisions"][fid],
        review_baseline=baseline, outline_approval=inputs["outline_approval"],
        source=plan["source"], evidence=plan["evidence"][fid], scope=_project_child_scope(scope, fid),
        role_bindings=_cycle_role_bindings(segment.run), graph_contract_references=inputs.get("contract_references"),
        first_scoped_review=bool(plan.get("slice")) and fid not in plan["review_baselines"], **task,
    ))
    if not plan.get("slice"):
        payload.pop("first_scoped_review")
    return payload


def _require_success(node: str, success: bool) -> None:
    if not success:
        raise TechnicalStop(f"Cycle node {node} did not return valid execution evidence")


def _verified_pass(result: dict) -> bool:
    return (result["result"] == "pass" and bool(result["verified_commit"])
            and not result["outline_proposals"] and not any(q["blocking"] for q in result["questions"]))


async def _feature_settled(segment, nid, eid, result, success):
    _require_success(nid, success)
    fid = nid.removeprefix("feature.")
    if (result["feature"], result["workflow_id"], result["branch"]) != (
        fid, eid, segment.results["prepare"]["worktrees"][fid]["branch"],
    ):
        raise TechnicalStop(f"Feature result does not match the admitted child binding: {nid}")
    plan = segment.data["plan"]
    if _verified_pass(result) and fid in plan.get("read_verified_trees", ()):
        tree, _ = await _effect(segment.run, SPEC_REFERENCE_TREE_ACTIVITY, {
            **_checkout(segment.run), "feature": fid, "commit": result["verified_commit"],
        }, effect_id(f"{eid}.tree"), graph_id=segment.graph_id, options=_GIT)
        segment.data.setdefault("verified_trees", {})[fid] = (result["verified_commit"], tree["files"])


def _feature_record(out: dict) -> dict:
    record = {key: out[key] for key in ("result", "reviews", "findings", "branch", "commit", "workflow_id",
                                        "detail_ran", "verified_commit", "review_modes", "adjustments", "evidence_requests")}
    if out["outline_proposals"]:
        record["result"] = "outline_proposal"
    elif any(q["blocking"] for q in out["questions"]):
        record["result"] = "needs_human"
    if out.get("references"):
        record["references"] = out["references"]
    return dict(record, basis="")


def _merge_inputs(segment, *_):
    plan = segment.data["plan"]
    outputs = {fid: segment.results[f"feature.{fid}"] for fid in plan["verify_scope"]}
    features = {fid: _feature_record(result) for fid, result in outputs.items()}
    segment.data.update(outputs=outputs, features=features)
    order = list(features)
    if allocation := plan.get("allocation"):
        order = [*allocation["order"], *(fid for fid in features if fid not in plan["managed_assignments"])]
    payload = cycle_payload(MergePassedFeaturesInput(
        **_checkout(segment.run), cycle=segment.data["cycle"], base_commit=plan["base_commit"],
        decisions=plan["decision_blobs"], source_commit=plan["source"].get("commit", ""), evidence=plan["evidence"],
        slice_scope=plan["scope"] if plan.get("slice") else {},
        contract_references=segment.run.admitted["context"]["method_inputs"].get("contract_references"),
        candidates=[{"feature": fid, "branch": row["branch"], "verified_commit": row["verified_commit"],
                     **({"references": row["references"]} if row.get("references") else {})}
                    for fid in order if (row := features[fid])["result"] == "pass"],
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


def _managed_adjustment_status(plan, features, outputs, merged):
    allocation = plan["allocation"]
    deferred = {row["item"] for row in allocation["deferred"]}
    progress = dict(plan["directive_progress"])
    assigned = plan["managed_assignments"]
    status = {}
    for owner in plan["owner_adjustments"]:
        did = owner["id"]
        directives, reports = {}, {}
        for entry in owner["directives"]:
            key = entry.partition(": ")[0]
            item = f"{did}/{key}"
            if progress.get(item) not in DIRECTIVE_DONE:
                if item in deferred:
                    progress[item] = "deferred"
                else:
                    rows = [(fid, outputs[fid].get("directive_status", {}).get(item, "not_applied"))
                            for fid, row in assigned.items() if item in row["adjustments"]]
                    values = []
                    for fid, report in rows:
                        value = report if fid in merged and features[fid]["detail_ran"] else "not_applied"
                        values.append(value)
                        prior = reports.get(fid, "not_needed")
                        reports[fid] = ("not_applied" if "not_applied" in (prior, value) else
                                        "applied" if "applied" in (prior, value) else "not_needed")
                    progress[item] = ("not_applied" if not values or "not_applied" in values else
                                      "applied" if "applied" in values else "not_needed")
            directives[key] = progress[item]
        status[did] = {"status": "applied" if adjustment_completed(owner, progress) else "queued",
                       "features": reports, "directives": directives}
    return status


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


def _relation_groups(plan):
    """Give the Manager a board of potential dependencies; actual chains follow its allocations."""
    rework = plan["rework"]
    rows = [{"feature": fid, "goal": "배분 후보", "directions": [did for did, row in rework["directions"].items()
                                                       if fid in affected_features(row)],
             "adjustments": []} for fid in plan["all_features"]]
    chains = derive_chains({"assignments": rows, "deferred": [], "summary": "배분 후보"},
                           rework["directions"], plan["all_features"])
    groups = []
    for row in chains:
        if row.after is None:
            groups.append([])
        groups[-1].append(row.feature)
    return groups


async def _manage_segment(run, plan, cycle, graph_id, ref):
    if not plan.get("bootstrap") and not plan["detail_done_before"]:
        return ref, None
    allocation = None
    chains = None
    if not plan.get("bootstrap") and any(plan["rework"].values()):
        executor = run.definition["method_manager_executor_id"]
        role = run.definition["method_manager_role"]
        run.require_profile_budget()
        gate = run.usage_gate()
        await run.gate_fixed(executor, gate)
        payload = cycle_payload(ComposeSpecCycleInput(
            workflow_id=workflow.info().workflow_id, project=run.admitted["project"], cycle=cycle,
            rework=plan["rework"], feature_summaries=plan["feature_summaries"],
            relation_groups=_relation_groups(plan),
            file_sizes={path: entry["size"] for path, entry in plan["reference_inventory"].items()},
            remaining_segments=run.max_segments - run.segment + 1,
            executor_ref=run.definition["executor_refs"][executor], role_bindings={role: run.definition["role_bindings"][role]},
            answered_questions=plan["answered_questions"],
        ))
        eid = effect_id(f"{graph_id}.compose")
        effect = await run.start_effect(SPEC_CYCLE_COMPOSE_ACTIVITY, payload, eid, graph_id=graph_id,
                                        profile=True, activity_options=_REVIEW)
        result, _, _ = await run.resume_limited(
            effect, SPEC_CYCLE_COMPOSE_ACTIVITY, payload, eid, gate, executor,
            lambda row: bool(row.get("plan")) and not row.get("errors"), graph_id=graph_id, activity_options=_REVIEW,
        )
        if not result or result.get("failed") or not result.get("plan") or result.get("errors"):
            errors = ((result or {}).get("errors") or [(result or {}).get("summary") or
                      ("Spec Manager outcome could not be reconciled" if result is None else
                       "Spec Manager did not return a usable allocation")])
            await run.notice("compose", round_num=cycle, status="error", detail=json.dumps({"errors": errors}, ensure_ascii=False))
            if result is None:
                raise TechnicalStop(errors[0])
            raise DirectorStop("Spec Manager: " + "; ".join(errors))
        allocation = result["plan"]
        chains = derive_chains(allocation, plan["rework"]["directions"], plan["all_features"])
        plan["allocation"] = record_plan(allocation, chains, plan["rework"]["own_items"])
        ref = await run.retain_evidence(effect_id(f"{graph_id}.allocation"), plan["allocation"])
        plan["read_verified_trees"] = [row.after for row in chains if row.after is not None]
        ids = {ref["path"] for step in chains for ref in step.references if ref["kind"] == "contract"}
        admitted = run.admitted["context"]["method_inputs"].get("contract_references")
        plan["contract_inventory"] = {}
        if admitted and (paths := [item["path"] for item in admitted["items"] if item["id"] in ids]):
            inventory, _ = await _effect(run, SPEC_REFERENCE_TREE_ACTIVITY, {"contracts": paths, "commit": admitted["commit"]},
                                         effect_id(f"{graph_id}.contracts"), graph_id=graph_id, options=_GIT)
            plan["contract_inventory"] = inventory["files"]
    assigned = {row["feature"]: row for row in allocation["assignments"]} if allocation else {}
    plan.update(spec_scope.managed_scopes(plan, assigned), managed_assignments=assigned)
    return ref, chains


def _managed_links(chains, selected):
    prior = {row.feature: row.after for row in chains}
    parents = set(prior.values())
    return ([(f"feature.{prior[fid]}" if prior.get(fid) else "prepare", f"feature.{fid}") for fid in selected]
            + [(f"feature.{fid}", "merge") for fid in selected if fid not in parents])


def _review_progress(plan, review, integrated, merged, cycle):
    """Apply the independent snapshot review; accept obsolete only with a basis for closure."""
    directions = plan["rework"]["directions"]
    assigned = {}
    for fid, row in plan.get("managed_assignments", {}).items():
        for did in row["directions"]:
            assigned.setdefault(did, set()).add(fid)
    previous = {row["id"]: row for row in review.get("previous", [])}
    invalid = review.get("stop_reason") == "invalid_directions"
    rows = []
    obsolete = plan["obsolete_directions"]
    progressed = bool(obsolete)
    removed = set(review.get("removed_directions", ()))
    merged = set(merged)
    for did, old in directions.items():
        earlier = {key: old[key] for key in ("id", "status", "note")}
        judged = previous.get(did)
        if invalid or not judged:
            rows.append(earlier)
            continue
        status = judged["status"]
        participants = assigned.get(did)
        if status == "obsolete" and not (did in plan.get("owner_can_supersede", ()) or
                                         (participants and participants <= merged) or did in removed):
            rows.append(earlier)
        else:
            rows.append(judged)
            progressed |= status in ("resolved", "partial", "obsolete")
    rows.extend(obsolete)
    open_ids = {row["id"] for row in rows if row["status"] not in ("resolved", "obsolete")}
    new = [] if invalid else [{**row, "id": direction_id(cycle, n)} for n, row in enumerate(review.get("directions", []), 1)]
    integrated["directions"] = new
    if rows or "previous" in review:
        integrated["previous"] = rows
    if invalid or open_ids or new:
        integrated["verdict"] = "fail"
    # Only real results in this review count, not a persisted partial from an earlier cycle.
    return open_ids, bool(assigned) and not progressed, invalid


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
    if domain["stop_reason"] == "invalid_directions":
        return "통합 검토의 수정 지시를 검증하지 못해 사이클을 멈췄습니다. 지적 사항은 기록에 남겼습니다."
    if domain.get("needs_full_cycle"):
        return "열린 통합 방향을 처리하려면 기능을 제한하지 않은 전체 사이클이 필요합니다."
    if domain.get("open_directions") and domain["stop_reason"] == "no_progress":
        return "통합 지시에서 확인된 진전이 없어 사이클을 멈췄습니다."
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
        managed = spec_admission.unfiltered_full_cycle(inputs) and bool(run.definition.get("method_manager_executor_id"))
        plan, ref = await _effect(run, "v2_prepare_cycle", PrepareCycleInput(
            **_checkout(run), cycle=cycle, outline_approval=inputs["outline_approval"], adjustments=adjustments,
            features=inputs.get("features", []), scope=inputs["scope"], mode="full" if managed else "",
            contract_references=inputs.get("contract_references"),
            **({"scope_ref": inputs["scope_ref"], "slice_plan": inputs["slice"]["plan"],
                "source": inputs["source"]} if inputs.get("scope_ref") else {}),
        ), effect_id(f"{graph_id}.plan"), options=_PREPARE)
        if plan["base_commit"] != run.head or not plan["outline_approved"]:
            raise TechnicalStop("Cycle preparation does not match the approved outline and pinned head")
        if shared := plan.get("shared_graph_failures"):
            raise DirectorStop("기능 작업 범위 밖의 명세 오류를 먼저 고쳐야 합니다: " + "; ".join(shared))
        scope = plan["scope"]
        if inputs["scope"] != scope:
            raise TechnicalStop("Cycle preparation changed the admitted scope")
        chains = None
        if managed and plan.get("managed"):
            ref, chains = await _manage_segment(run, plan, cycle, graph_id, ref)
        selected = plan["verify_scope"]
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
        if chains:
            links = _managed_links(chains, selected)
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
        if plan.get("allocation"):
            adjustments = _managed_adjustment_status(plan, features, outputs, set(merged))
        elif plan.get("bootstrap"):
            adjustments = {did: {"status": "queued", "features": {}} for did in plan["adjustments"]}
        else:
            adjustments = _adjustment_status(plan, features, merged)
        pending = [did for did, status in adjustments.items() if status["status"] != "applied"]
        open_ids, no_progress, invalid = set(), False, False
        question_ids = list(written.get("question_ids", []))
        direction_review = False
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
                role_bindings=_cycle_role_bindings(run),
                assessment_context={"work_id": run.spec["work_id"], "work_spec_digest": run.spec["spec_digest"],
                                    "acceptance_criteria": run.spec["acceptance_criteria"],
                                    "checkpoint_digest": checkpoint["checkpoint_digest"], "snapshot": snapshot_ref},
                slice_context=({"pins": plan["slice"], "manifest": plan["slice_manifest"],
                                "plan": run.admitted["context"]["method_inputs"]["slice"]["plan"]} if plan.get("slice") else {}),
                **_review_extensions(plan, run.admitted["context"]["method_inputs"].get("contract_references")),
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
            # The Activity's directions field identifies the protocol even when it is empty.
            direction_review = not plan["scope"] and not plan.get("slice") and "directions" in review
            if direction_review:
                open_ids, no_progress, invalid = _review_progress(plan, review, integrated, merged, cycle)
                for row in integrated["directions"]:
                    if not row["needs_owner"]:
                        continue
                    requirement = next((change["requirement"] for change in row["changes"]
                                        if re.fullmatch(r"REQ-[1-9][0-9]*", change["requirement"])), "none")
                    question = {"text": row["question"], "requirement": requirement, "blocking": True,
                                "raised_by": "spec_macro_review"}
                    answer = await mechanical("v2_write_questions", WriteQuestionsInput(**project, questions=[question]),
                                              f"question.{row['id']}")
                    row["question_id"] = answer["question_ids"][0]
                    questions.append(question)
                    question_ids.extend(answer["question_ids"])
                    blocking = True
                outline = (outline or any(plan["rework"]["directions"][did]["outline"] for did in open_ids)
                           or any(_edit_feature(change["path"]) != change["feature"]
                                  for row in integrated["directions"] for change in row["changes"]))
                blocking = blocking or any(
                    row["needs_owner"] and row.get("question_id") not in plan["answered_questions"]
                    for did, row in plan["rework"]["directions"].items() if did in open_ids
                )
        await _notice(segment, "integrated_review", 3, verdict=integrated["verdict"], summary=summary,
                      findings=len(integrated["findings"]), digest=snapshot["digest"].removeprefix("sha256:")[:12])
        high += sum(f.get("severity") == "high" for f in integrated["findings"])
        assessment = await mechanical("v2_readiness_gate", ReadinessGateV2Input(
            **project, integrated={key: integrated[key] for key in ("verdict", "digest")}, feature_results=effective,
            open_high_issues=high, outline_approved=plan["outline_approved"], include_criteria=True,
            expected_commit=snapshot["commit"], required_feature_passes=required, reached_features=plan.get("reached_features"),
            contract_references=run.admitted["context"]["method_inputs"].get("contract_references"),
        ), "gate")
        if assessment["digest"] != snapshot["digest"]:
            raise TechnicalStop("Readiness gate did not check the merged spec snapshot")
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
        open_count = 0
        if direction_review:
            closed = {row["id"] for row in integrated.get("previous", []) if row["status"] in ("resolved", "obsolete")}
            if deferred := [row["item"] for row in plan.get("allocation", {}).get("deferred", []) if row["item"] not in closed]:
                failures["gate-structure"].append(f"Deferred rework: {', '.join(deferred)}")
            open_count = len(open_ids) + len(integrated["directions"])
            if open_count and not failures["gate-integrated-review"]:
                failures["gate-integrated-review"].append("Integration directions remain open.")
            # Keep the C gate consistent with the method's additional convergence conditions.
            assessment["ready"] = not any(failures.values())
            for messages in failures.values():
                for message in messages:
                    if message not in assessment["failures"]:
                        assessment["failures"].append(message)
        await _notice(segment, "readiness_gate", 4, status="ready" if assessment["ready"] else "running",
                      verdict="pass" if assessment["ready"] else "fail", failures=len(assessment["failures"]),
                      gate_failures=len(assessment["failures"]))
        outcomes = {key: "unmet" if messages else "satisfied" for key, messages in failures.items()}
        if skipped:
            outcomes["gate-integrated-review"] = "not_run"
        needs_full_cycle = bool(open_count and not plan.get("managed"))
        reason = ("invalid_directions" if invalid else "outline" if outline else "question" if blocking else
                  "no_progress" if reached_gaps or no_progress or needs_full_cycle else "")
        work_summary = summary if all(value == "satisfied" for value in outcomes.values()) else (
            "개요 수준 수정이 필요합니다." if outline else "사용자 답변이 필요합니다." if blocking
            else "열린 통합 방향을 처리하려면 기능을 제한하지 않은 전체 사이클이 필요합니다." if needs_full_cycle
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
            "questions": questions, "question_ids": list(dict.fromkeys(question_ids)), "outline_proposals": proposals,
            **({"open_directions": open_count, "needs_full_cycle": needs_full_cycle} if direction_review else {}),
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
                       **({"plan": plan["allocation"]} if "allocation" in plan else {}),
                       **({"bootstrap": True} if plan.get("bootstrap") else {}),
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
        commit = await write("v2_commit_records", CommitV2RecordsInput(
            **project, label="cycle-records", round=cycle,
            expected_parent=record["final_commit"] if plan.get("managed") else "",
        ), "commit")
        run.head = commit["commit"]
        run.data.setdefault("applied_adjustments", []).extend(applied)
        run.result_fields.update({key: value for key, value in record.items() if key not in ("summary", "questions")},
                                 commit=run.head, question_ids=domain["question_ids"], cycle_summary=summary)
        if evaluation.director_stop:
            run.questions.extend(q for q in domain["questions"] if q["blocking"])
        notice_detail = None
        if "open_directions" in domain:
            notice_detail = json.dumps({
                **({"plan": plan["allocation"]} if "allocation" in plan else {}),
                "open_directions": domain["open_directions"],
                "remaining_cycles": max(0, run.definition["continuation"]["max_segments"] - plan["consumed_budget"]
                                        - (not plan.get("bootstrap"))),
                "obsolete_directions": [row["id"] for row in domain["integrated"].get("previous", []) if row["status"] == "obsolete"],
            }, ensure_ascii=False)
        await _notice(
            segment, "cycle_done", 5, status=decision, verdict=domain["integrated"]["verdict"], summary=summary, detail=notice_detail,
            features_total=len(plan["all_features"]), features_run=len(outputs),
            features_passed=sum(res == "pass" for res in domain["effective_feature_results"].values()),
            features_exhausted=sum(row["result"] == "budget_exhausted" for row in features.values()),
            merged=len(merged), conflicts=len(segment.results["merge"]["conflicts"]), findings=domain["outstanding_findings"],
            decision=decision, stop_reason=stop_reason, questions=len(domain["question_ids"]), commit=run.head[:7],
        )


METHOD = CycleMethod()
