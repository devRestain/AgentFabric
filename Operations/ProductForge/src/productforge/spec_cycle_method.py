"""ProductForge Cycle Work: fixed or Manager-allocated features, exact merge and readiness."""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import timedelta
import json
import re

from temporalio import workflow

from productforge import registry, slice_plan, spec_admission, spec_layout, spec_scope, work_records as records
from productforge.graph import COMMIT_RETRY, COMMIT_TIMEOUT, SPEC_PROVIDER_ACTIVITY_ARGS
from productforge.integration_plan import (
    DIRECTIVE_DONE, INTERRUPTED, PREREQUISITE_FAILED, USAGE_LIMITED, WRITER_REFERENCE_FILE_BYTES, WRITER_REFERENCE_TOTAL_BYTES, adjustment_completed, affected_features, cycle_inbox, derive_waves, direction_id, feature_label, wave_graph,
    outline_direction, record_plan,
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
    SharedRepairInput,
    WriteCycleRecordInput,
    WriteQuestionsInput,
)
from productforge.work_method import DirectorStop, Evaluation, NodeHandler, TechnicalStop, effect_id

_FEATURE_RESULTS = ("pass", "budget_exhausted", "needs_human", "scope_violation", "outline_proposal", PREREQUISITE_FAILED,
                    USAGE_LIMITED, INTERRUPTED)
CAPABILITIES = {"spec_feature_loop": registry.Capability(
    "1.0.0",
    "Run SpecFeatureWorkflow on one pinned feature branch, bounded by the admitted scope and review budget. "
    "Detail, find/fix and review return a domain verdict; only an exact verified commit is a merge candidate.",
    {"type": "object", "required": ["feature", "branch", "workflow_id", "result", "verified_commit"],
     "properties": {"feature": {"type": "string"}, "branch": {"type": "string"}, "workflow_id": {"type": "string"},
                    "result": {"enum": list(_FEATURE_RESULTS)}, "verified_commit": {"type": "string"}}},
), "spec_cycle_shared": registry.Capability(
    "1.0.0", "Repair designated shared spec files on a task branch based on the exact Cycle parent.",
    {"type": "object", "required": ["commit", "branch"],
     "properties": {"commit": {"type": "string"}, "branch": {"type": "string"}}},
), "spec_cycle_prepare": registry.Capability(
    "1.0.0", "Materialize admitted feature worktrees at the exact Cycle candidate without a provider.",
    {"type": "object", "required": ["worktrees"], "properties": {"worktrees": {"type": "object"}}},
)}
_MECHANICAL = {"start_to_close_timeout": COMMIT_TIMEOUT, "retry_policy": COMMIT_RETRY}
_GIT = {**_MECHANICAL, "start_to_close_timeout": timedelta(minutes=2)}
_PREPARE = {**_GIT, "retry_policy": replace(COMMIT_RETRY, non_retryable_error_types=["ValueError", "KeyError", "FileNotFoundError"])}
_REVIEW = {**SPEC_PROVIDER_ACTIVITY_ARGS, "retry_policy": replace(
    SPEC_PROVIDER_ACTIVITY_ARGS["retry_policy"], non_retryable_error_types=["ProviderLimitError"],
)}


def _edit_feature(path: str, feature_dirs: dict[str, str] | None = None) -> str | None:
    if not path.startswith("spec/"):
        return None
    rel = path[5:]
    if feature_dirs:
        for fid, directory in feature_dirs.items():
            if rel.startswith(f"{directory}/"):
                return fid
        return None
    parsed = spec_layout.classify(rel)
    if parsed is not None and parsed.feature_slug:
        return parsed.feature_slug
    return None


def _declared_scope_targets(scope: dict, feature_dirs: dict[str, str] | None = None) -> tuple[set[str], set[str]]:
    writes = {fid for edit in scope["edits"] if (fid := _edit_feature(edit["path"], feature_dirs)) is not None}
    return writes, writes | set(scope["verify"])


def _project_child_scope(scope: dict, fid: str, feature_dirs: dict[str, str] | None = None) -> dict:
    if not scope:
        return {}
    return {**scope, "edits": [edit for edit in scope["edits"] if _edit_feature(edit["path"], feature_dirs) == fid],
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


def _shared_inputs(segment, _node, assignment, eid):
    run, plan = segment.run, segment.data["plan"]
    role, executor = assignment["role_id"], assignment["executor_id"]
    return asdict(SharedRepairInput(
        project=run.admitted["project"], specs_repo=run.admitted["context"]["specs_repo"], cycle=segment.data["cycle"],
        base_commit=plan["base_commit"], workflow_id=eid, executor_ref=run.definition["executor_refs"][executor],
        directions=plan["shared_directions"], graph_repairs=plan["graph_repairs"],
        role_bindings={role: run.definition["role_bindings"][role]},
        contract_references=run.admitted["context"]["method_inputs"].get("contract_references"),
    ))


async def _shared_settled(segment, _node, _eid, result, success):
    if errors := result.get("errors"):
        summary = "공유 파일을 고치지 못했습니다. 오류를 확인하고 수정 방향을 다시 정해 주세요. " + "; ".join(errors)
        await _notice(segment, "feature_start", 1, status="error", detail=summary, features_run=0)
        raise DirectorStop(summary)
    _require_success("shared", success)
    segment.data["shared_commit"] = result["commit"]


def _prepare_inputs(segment, *_):
    run, plan = segment.run, segment.data["plan"]
    params = asdict(PrepareCycleWorktreesInput(
        **_checkout(run), specs_repo=run.admitted["context"]["specs_repo"], cycle=segment.data["cycle"],
        base_commit=plan["base_commit"], features=plan["verify_scope"],
        shared_commit=segment.data.get("shared_commit", ""),
        restart={fid: folder for fid, folder in plan.get("feature_dirs", {}).items()
                 if fid in plan["detail_reasons"] and not plan["scope"]},
        outline_approval=run.admitted["context"]["method_inputs"]["outline_approval"],
    ))
    if not params["shared_commit"]:
        params.pop("shared_commit")
    return params


def _candidate(segment):
    return segment.data.get("shared_commit") or segment.data["plan"]["base_commit"]


async def _prepare_settled(segment, _nid, _eid, _result, success):
    _require_success("prepare", success)
    plan = segment.data["plan"]
    await _notice(segment, "feature_start", 1, status="running" if plan["detail_scope"] else "skipped",
                  features_run=len(plan["verify_scope"]))


# Leaves room for contract excerpts below the limit at which the writer's workspace refuses its references.
_NEIGHBOUR_BYTES = WRITER_REFERENCE_TOTAL_BYTES * 7 // 8


def _assignment_references(segment, fid):
    plan = segment.data["plan"]
    # What the work cites comes first; a whole neighbouring feature is extra reading and joins only while it fits.
    selectors = sorted(plan["allocation"]["references"][fid], key=lambda ref: ref["kind"] == "feature")
    references, contracts = {}, []
    writers = {group["feature"] for group in plan["allocation"].get("same_cause", ())}
    admitted = segment.run.admitted["context"]["method_inputs"].get("contract_references")
    by_id = {item["id"]: item for item in admitted["items"]} if admitted else {}
    size = sum(plan["contract_inventory"][item["path"]]["size"] for ref in selectors if ref["kind"] == "contract"
               and (item := by_id.get(ref["path"])) and item["path"] in plan["contract_inventory"])
    base = plan["reference_inventory"]
    if "spec_inventory" in segment.results["prepare"]:
        base = {**{path: meta for path, meta in base.items() if not path.startswith("spec/")},
                **segment.results["prepare"]["spec_inventory"]}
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
        commit, files = prior if prior is not None else (_candidate(segment), base)
        fdirs = plan.get("feature_dirs")
        paths = ([ref["path"]] if kind == "spec" else
                 [path for path in files if _edit_feature(path, fdirs) == source])
        found = {path: files[path] for path in paths if path in files and ("spec", path) not in references}
        added = sum(meta["size"] for meta in found.values())
        if kind == "feature" and (size + added > _NEIGHBOUR_BYTES
                                  or any(meta["size"] > WRITER_REFERENCE_FILE_BYTES for meta in found.values())):
            if source not in writers:
                continue
            # The feature that writes this one's rule is needed reading: first the files its directions edit, then small ones.
            edited = {change["path"] for group in plan["allocation"]["same_cause"] if group["feature"] == source
                      for did in group["directions"] for change in plan["rework"]["directions"][did]["changes"]}
            found, added = dict(sorted(found.items(), key=lambda item: (item[0] not in edited, item[1]["size"]))), 0
            for path, meta in list(found.items()):
                if meta["size"] > WRITER_REFERENCE_FILE_BYTES or size + added + meta["size"] > _NEIGHBOUR_BYTES:
                    del found[path]
                else:
                    added += meta["size"]
        size += added
        references.update({("spec", path): {"commit": commit, "path": path, "blob": meta["blob"]} for path, meta in found.items()})
    return list(references.values()), {"commit": admitted["commit"], "items": contracts} if contracts else None


def _assigned_direction(direction, supplied):
    """Drop optional citations that no longer have a dispatched blob, not the authority."""
    return {**{key: value for key, value in direction.items() if key not in ("status", "note", "outline")},
            "references": [row for row in direction["references"] if row["path"] in supplied]}


def _review_extensions(plan, contract_references=None):
    if plan["scope"]:
        return {"contract_references": contract_references}
    return {"directions": plan["open_directions"], "earlier_findings": plan.get("earlier_findings", []),
            "owner_can_supersede": plan["owner_can_supersede"], "goals": {fid: row["goal"] for fid, row in plan.get("managed_assignments", {}).items()},
            "contract_references": contract_references}


def _assigned_adjustments(plan, fid) -> list[str]:
    """The waiting stories of which this Cycle gives the feature an item."""
    if row := plan.get("managed_assignments", {}).get(fid):
        return list(dict.fromkeys(item.split("/")[0] for item in row["adjustments"]))
    return plan["adjustments"] if fid in (plan["detail_scope"] if plan["scope"] else plan["detail_reasons"]) else []


def _feature_stories(plan, fid) -> list[str]:
    """One set for every turn of a feature and for its pass basis."""
    return list(dict.fromkeys([*plan["feature_decisions"][fid], *_assigned_adjustments(plan, fid)]))


def _feature_inputs(segment, nid, _assignment, _eid):
    fid = nid.removeprefix("feature.")
    plan, inputs = segment.data["plan"], segment.run.admitted["context"]["method_inputs"]
    scope = plan["scope"]
    wt = segment.results["prepare"]["worktrees"][fid]
    run_detail = fid in (plan["detail_scope"] if scope else plan["detail_reasons"])
    own = [f for f in plan["carried_findings"] if f.get("feature") == fid or (not scope and not f.get("feature"))]
    shared_basis = _candidate(segment) != plan["base_commit"] and fid in plan.get("shared_features", [])
    baseline = "" if shared_basis else plan["review_baselines"].get(fid, "")
    task = {}
    if row := plan.get("managed_assignments", {}).get(fid):
        rework = plan["rework"]
        own = rework["own_items"].get(fid) or rework.get("notes", {}).get(fid, [])
        blocked = [peer for peer in plan["allocation"]["predecessors"][fid]
                   if not _verified_pass(segment.results[f"feature.{peer}"])]
        references, contracts = ([], None) if blocked else _assignment_references(segment, fid)
        supplied = {ref["path"] for ref in references}
        if contracts:
            supplied.update(item["id"] for item in contracts["items"])
        task = {"goal": row["goal"], "directives": row["adjustments"], "blocked_by": blocked,
                "directions": [_assigned_direction(rework["directions"][did], supplied) for did in row["directions"]],
                "references": references, "contract_references": contracts,
                "defines": row.get("defines", []),
                "defined_elsewhere": {name: other["feature"] for other in plan["allocation"]["assignments"]
                                      for name in other.get("defines", [])
                                      if other["feature"] != fid and fid in plan["shared_names"][name]},
                "same_cause": [{**group, "other_rules": {did: {key: rework["directions"][did][key] for key in ("rule", "check")}
                                                         for did in group["directions"] if did not in row["directions"]}}
                               for group in plan["allocation"].get("same_cause", ())
                               if set(group["directions"]) & set(row["directions"])]}
        if not baseline and fid in plan["passing_baselines"]:
            # Historical pass suppresses issue hunting, but the new Detail is still reviewed in full.
            baseline = _candidate(segment)
    elif plan.get("managed_rework"):
        own = plan["rework"]["own_items"].get(fid, [])
        task = {"review_only": True}
    if plan.get("slice"):
        envelope = inputs["slice"]["plan"]
        task["slice_rows"] = {
            **{key: [row for row in envelope[key] if row["feature"] == fid] for key in ("change", "preserve")},
            "exclude": envelope["exclude"], "verify": envelope["spec_scope"]["verify"].get(fid, ""),
        }
        if fid not in plan["slice_writes"]:
            task["review_only"] = True
    return cycle_payload(SpecFeatureInput(
        project=segment.run.admitted["project"], feature=fid, cycle=segment.data["cycle"],
        worktree=wt["worktree"], branch=wt["branch"], base_commit=_candidate(segment), terms_commit=plan["base_commit"],
        carried_findings=own,
        review_budget=1 if scope.get("mode") == "micro" else inputs.get("review_budget", 5),
        issue_cap=inputs.get("issue_cap", 10), run_detail=run_detail,
        detail_reasons=plan["detail_reasons"].get(fid, []),
        first_detail=not scope and run_detail and not (plan["detail_done_before"] or plan.get("managed_rework")),
        adjustments=_assigned_adjustments(plan, fid), decisions=_feature_stories(plan, fid),
        review_baseline=baseline, outline_approval=inputs["outline_approval"],
        source=plan["source"], evidence=plan["evidence"][fid],
        scope=_project_child_scope(scope, fid, plan.get("feature_dirs")),
        feature_dir=plan.get("feature_dirs", {}).get(fid, ""), started_from=wt.get("started_from", ""),
        role_bindings=_cycle_role_bindings(segment.run), graph_contract_references=inputs.get("contract_references"), **task,
    ))


def _require_success(node: str, success: bool) -> None:
    if not success:
        raise TechnicalStop(f"Cycle node {node} did not return valid execution evidence")


def _verified_pass(result: dict) -> bool:
    return (result["result"] == "pass" and bool(result["verified_commit"])
            and not any(q["blocking"] for q in result["questions"]))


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
            **({"feature_dir": plan["feature_dirs"][fid]} if fid in plan.get("feature_dirs", {}) else {}),
        }, effect_id(f"{eid}.tree"), graph_id=segment.graph_id, options=_GIT)
        segment.data.setdefault("verified_trees", {})[fid] = (result["verified_commit"], tree["files"])


def _feature_record(out: dict, *, managed: bool = False) -> dict:
    record = {key: out[key] for key in ("result", "reviews", "findings", "branch", "commit", "workflow_id",
                                        "detail_ran", "verified_commit", "review_modes", "adjustments", "evidence_requests")}
    if out["outline_proposals"] and not managed:
        record["result"] = "outline_proposal"
    elif out["result"] not in (USAGE_LIMITED, INTERRUPTED) and any(q["blocking"] for q in out["questions"]):
        record["result"] = "needs_human"
    if out.get("references"):
        record["references"] = out["references"]
    return dict(record, basis="")


def _merge_inputs(segment, *_):
    plan = segment.data["plan"]
    outputs = {fid: segment.results[f"feature.{fid}"] for fid in plan["verify_scope"]}
    features = {fid: _feature_record(result, managed=not plan["scope"] and (fid in plan.get("managed_assignments", ()) or result["detail_ran"]))
                for fid, result in outputs.items()}
    segment.data.update(outputs=outputs, features=features)
    order = list(features)
    if allocation := plan.get("allocation"):
        order = [*allocation["order"], *(fid for fid in features if fid not in plan["managed_assignments"])]
    return cycle_payload(MergePassedFeaturesInput(
        **_checkout(segment.run), cycle=segment.data["cycle"], base_commit=plan["base_commit"],
        shared_commit=segment.data.get("shared_commit", ""), decisions={fid: _feature_stories(plan, fid) for fid in plan["all_features"]},
        prior_bases=plan.get("prior_bases", {}),
        source_commit=plan["source"].get("commit", ""), evidence=plan["evidence"],
        slice_writes=plan.get("slice_writes", []),
        contract_references=segment.run.admitted["context"]["method_inputs"].get("contract_references"),
        candidates=[{"feature": fid, "branch": row["branch"], "verified_commit": row["verified_commit"],
                     **({"references": row["references"]} if row.get("references") else {})}
                    for fid in order if (row := features[fid])["result"] == "pass"],
    ))


async def _merge_settled(segment, _nid, _eid, result, success):
    _require_success("merge", success)
    segment.run.head = result["commit"]
    features = segment.data["features"]
    # A pass whose linked text changed in the merge waits for the integrated review, which reads the merged text.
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
        ) and all(set(named) <= reports.keys() for item, named in plan.get("directive_features", {}).items()
                  if item.startswith(f"{did}/"))
        if plan["scope"]:
            applied = applied and set(plan["verify_scope"]) <= merged
            if set(plan["detail_scope"]) != set(plan["all_features"]):
                applied = applied and "applied" in reports.values()
        status[did] = {"status": "applied" if applied else "queued", "features": reports}
    return status


def _order(plan, cycle, groups) -> dict:
    """What the owner sees of this Cycle: the settled groups, by name, and what each feature does."""
    goals = {row["feature"]: row["goal"] for row in plan.get("managed_assignments", {}).values()}

    def label(item):
        return feature_label(plan.get("feature_dirs", {}), item)

    return {"cycle": cycle, "waves": [[{
        "feature": fid, "label": label(fid),
        "goal": goals.get(fid) or ("명세를 씁니다." if fid in plan["detail_scope"] else "고치지 않고 다시 확인합니다."),
    } for fid in group] for group in groups], "deferred": [
        {"item": label(row["item"]), "reason": row["reason"]} for row in plan.get("allocation", {}).get("deferred", [])]}


async def _manage_segment(run, plan, cycle, graph_id, ref):
    if not (plan.get("bootstrap") or plan["detail_done_before"] or plan["open_directions"]):
        return ref, None
    plan["managed_rework"] = True
    allocation = None
    waves = None
    if not plan.get("bootstrap") and any(plan["rework"][key] for key in ("directions", "directives", "own_items")):
        executor = run.definition["method_manager_executor_id"]
        role = run.definition["method_manager_role"]
        run.require_profile_budget()
        gate = run.usage_gate()
        await run.gate_fixed(executor, gate)
        payload = cycle_payload(ComposeSpecCycleInput(
            workflow_id=workflow.info().workflow_id, **_checkout(run), base_commit=plan["base_commit"], cycle=cycle,
            rework=plan["rework"], feature_summaries=plan["feature_summaries"],
            file_sizes={path: entry["size"] for path, entry in plan["reference_inventory"].items()},
            remaining_segments=min(run.max_segments - run.segment + 1,
                                   run.definition["ordinary_cycle_allowance"] - plan["consumed_budget"]),
            executor_ref=run.definition["executor_refs"][executor], role_bindings={role: run.definition["role_bindings"][role]},
            answered_questions=plan["answered_questions"], shared_names=plan["shared_names"],
            feature_links=plan["feature_links"],
        ))
        eid = effect_id(f"{graph_id}.compose")
        effect = await run.start_effect(SPEC_CYCLE_COMPOSE_ACTIVITY, payload, eid, graph_id=graph_id,
                                        profile=True, activity_options=_REVIEW)
        result, _, _ = await run.resume_limited(
            effect, SPEC_CYCLE_COMPOSE_ACTIVITY, payload, eid, gate, executor,
            lambda row: bool(row.get("plan")) and not row.get("errors"), graph_id=graph_id, activity_options=_REVIEW,
        )
        plan["manager_terms"] = (result or {}).get("terms", "")
        if not result or result.get("failed") or not result.get("plan") or result.get("errors"):
            errors = ((result or {}).get("errors") or [(result or {}).get("summary") or
                      ("Spec Manager outcome could not be reconciled" if result is None else
                       "Spec Manager did not return a usable allocation")])
            await run.notice("compose", round_num=cycle, status="error", detail=json.dumps({"errors": errors}, ensure_ascii=False))
            if result is None:
                raise TechnicalStop(errors[0])
            raise DirectorStop("Spec Manager: " + "; ".join(errors))
        allocation = result["plan"]
        steps = derive_waves(allocation, plan["rework"]["directions"], plan["all_features"], plan["shared_names"],
                             feature_dirs=plan.get("feature_dirs"))
        plan["allocation"] = record_plan(allocation, steps, plan["rework"]["own_items"])
        waves = plan["allocation"]["waves"]
        ref = await run.retain_evidence(effect_id(f"{graph_id}.allocation"), plan["allocation"])
        plan["read_verified_trees"] = sorted({ref["feature"] for step in steps for ref in step.references if "feature" in ref})
        ids = {ref["path"] for step in steps for ref in step.references if ref["kind"] == "contract"}
        admitted = run.admitted["context"]["method_inputs"].get("contract_references")
        plan["contract_inventory"] = {}
        if admitted and (paths := [item["path"] for item in admitted["items"] if item["id"] in ids]):
            inventory, _ = await _effect(run, SPEC_REFERENCE_TREE_ACTIVITY, {"contracts": paths, "commit": admitted["commit"]},
                                         effect_id(f"{graph_id}.contracts"), graph_id=graph_id, options=_GIT)
            plan["contract_inventory"] = inventory["files"]
    assigned = {row["feature"]: row for row in allocation["assignments"]} if allocation else {}
    plan.update(spec_scope.managed_scopes(plan, assigned), managed_assignments=assigned)
    return ref, waves


def _review_progress(plan, review, integrated, merged, cycle, *, shared_changed=False):
    """Apply the independent snapshot review; accept obsolete only with a basis for closure."""
    directions = plan["open_directions"]
    shared = plan.get("shared_directions", {})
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
        participants = assigned.get(did, set())
        integrated_edits = (shared_changed and set(affected_features(shared[did])) <= participants <= merged
                            if did in shared else bool(participants) and participants <= merged)
        if status == "obsolete" and not (did in plan.get("owner_can_supersede", ()) or did in removed or integrated_edits):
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
    return open_ids, (bool(assigned or shared) and not progressed
                      or bool(plan.get("graph_repairs")) and not (shared_changed or progressed)), invalid


def _finding_levels(review):
    page_findings = {n for row in review["directions"] if outline_direction(row) for n in row["resolves"]}
    review["findings"] = [{**finding, "level": "outline" if n in page_findings else "detail"}
                          for n, finding in enumerate(review["findings"], 1)]


def _slice_review_gaps(writes, review, directions, feature_dirs=None):
    return [*(f"{row['id']}: 승인한 범위 밖의 수정이 필요합니다."
              for row in directions if not outline_direction(row) and not row["needs_owner"]
              and not slice_plan.allows_direction(row, writes, feature_dirs=feature_dirs)),
            *(f"보존 조건 {row['obligation']}: 승인한 근거로 확인하지 못했습니다."
              for row in review.get("preservation", []) if row["status"] == "missing")]


def _read_only_failures(writes, features, directions, feature_dirs=None):
    """Name verify-only features whose review failed when no permitted direction can still help them."""
    if any(slice_plan.allows_direction(row, writes, feature_dirs=feature_dirs) for row in directions):
        return []
    return [f"{fid}: 검증만 하기로 한 기능이 검토를 통과하지 못했습니다. 이번 범위에서는 이 기능을 고칠 수 없습니다."
            for fid, row in features.items() if fid not in writes and row["result"] == "budget_exhausted"]


def _cycle_summary(disposition, domain, *, scoped):
    summary = _stop_summary(disposition, domain, scoped=scoped)
    if lost := domain.get("interrupted"):
        named = ", ".join(f"{fid}({reason})" for fid, reason in lost.items())
        summary += f" 실행이 끊긴 기능: {named} 그 기능의 브랜치는 그대로 두었습니다."
    return summary


def _stop_summary(disposition, domain, *, scoped):
    merged = len(domain["merged"])
    if disposition.outcome == "complete":
        return domain["integrated_summary"] or "모든 기능 검증과 통합 검토를 통과했습니다."
    if disposition.outcome == "continue":
        return f"통과한 기능 {merged}개를 반영했고 남은 항목을 다음 사이클에서 이어갑니다."
    if domain["stop_reason"] == "error":
        return ("최종 검토 담당이 두 번 모두 확인할 수 있는 결과를 내지 못해 멈췄습니다. 명세가 통과하지 못했다는 뜻은 아니며, "
                "이번 사이클은 한도에서 빼지 않습니다. 사이클을 다시 실행해 주세요.")
    if domain["stop_reason"] == USAGE_LIMITED:
        return (f"제공자 사용량 한도 때문에 멈췄습니다(통과 병합 {merged}개). 이번 사이클은 한도에서 빼지 않습니다. "
                "사용량이 초기화된 뒤 사이클을 다시 실행해 주세요.")
    if domain["stop_reason"] == INTERRUPTED:
        return (f"실행이 끊긴 기능이 있어 멈췄습니다(통과 병합 {merged}개). 이번 사이클은 한도에서 빼지 않습니다. "
                "연결과 실행 환경을 확인한 뒤 사이클을 다시 실행해 주세요.")
    if domain["stop_reason"] == "outline":
        return "개요 수준 수정이 필요해 사이클을 멈추고 개요 검토로 전환합니다."
    if domain["stop_reason"] == "question":
        return "사용자 답변이 필요한 차단 질문이 있어 사이클을 멈췄습니다."
    if domain["stop_reason"] == "slice_scope":
        return " ".join(["승인한 범위 밖의 수정이나 추가 근거가 필요합니다. 아래 내용을 확인하고 작업 범위를 다시 정해 주세요.",
                          *domain["scope_gaps"]])
    if domain["stop_reason"] == "final_review":
        action = ("남은 지적을 확인하고 고치려면 전체 사이클을 승인해 주세요." if scoped else
                  "남은 지적을 확인하고 다음 수정 방향을 정해 주세요.")
        return f"최종 검토를 통과하지 못했습니다. {domain['final']['summary']} {action}"
    if domain["stop_reason"] == "invalid_directions":
        return "통합 검토의 수정 지시를 검증하지 못해 사이클을 멈췄습니다. 지적 사항은 기록에 남겼습니다."
    if domain.get("open_directions") and domain["stop_reason"] == "no_progress":
        return "통합 지시에서 확인된 진전이 없어 사이클을 멈췄습니다."
    if domain["stop_reason"] == "cycle_budget" or disposition.reason == "max_segments":
        return f"사이클 한도에 도달해 중단했습니다(통과 병합 {merged}개)."
    if scoped:
        return "지정 범위 작업을 마쳤지만 남은 승인 조건이 있어 자동 계속 없이 중단했습니다."
    return "남은 명세에서 진전을 확인하지 못해 사이클을 멈췄습니다."


class CycleMethod:
    owns_segment_notices = True
    handlers = {
        "productforge.spec_cycle_shared": NodeHandler("v2_repair_shared_spec", _shared_inputs,
                                                      lambda row: bool(row.get("commit")), _shared_settled,
                                                      activity_options=_REVIEW),
        "productforge.spec_cycle_prepare": NodeHandler("v2_prepare_cycle_worktrees", _prepare_inputs,
                                                       lambda row: "worktrees" in row, _prepare_settled,
                                                       activity_options=_GIT, mechanical=True),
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
            scope=inputs["scope"], mode="full" if managed else "",
            contract_references=inputs.get("contract_references"),
            **({"scope_ref": inputs["scope_ref"], "slice_plan": inputs["slice"]["plan"],
                "source": inputs["source"], "slice_admission_commit": run.initial_head} if inputs.get("scope_ref") else {}),
        ), effect_id(f"{graph_id}.plan"), options=_PREPARE)
        if message := plan.get("outline_approval_required"):
            raise DirectorStop(message)
        if plan["base_commit"] != run.head:
            raise TechnicalStop("Cycle preparation does not match the pinned head")
        if owner := plan.get("owner_graph_failures"):
            raise DirectorStop("Outline이나 결정 기록을 확인하고 오류를 고쳐 주세요: " + "; ".join(owner))
        if repairs := plan.get("scoped_graph_repairs"):
            raise DirectorStop("공유 파일을 고치려면 전체 사이클을 승인해 주세요: " + ", ".join(repairs))
        scope = plan["scope"]
        if inputs["scope"] != scope:
            raise TechnicalStop("Cycle preparation changed the admitted scope")
        waves = None
        if managed and plan.get("managed"):
            ref, waves = await _manage_segment(run, plan, cycle, graph_id, ref)
        shared = bool(plan.get("shared_directions") or plan.get("graph_repairs"))
        plan["shared_features"] = sorted({fid for row in plan.get("shared_directions", {}).values()
                                         for fid in affected_features(row)})
        selected = plan["verify_scope"] = [fid for fid in plan["all_features"]
                                          if fid in plan["verify_scope"] or fid in plan["shared_features"]]
        if scope:
            writes, targets = _declared_scope_targets(scope, plan.get("feature_dirs"))
            if not targets or set(selected) - targets or set(plan["detail_scope"]) - writes:
                raise TechnicalStop("Cycle preparation widened the admitted scope")
        if inputs.get("scope_ref"):
            expected = set(inputs["required_feature_passes"])
            writes = slice_plan.writable_features(inputs["slice"]["plan"])
            if (set(plan["required_feature_passes"]) != expected or set(selected) - expected
                    or set(plan["detail_scope"]) - writes or set(plan["slice_writes"]) != writes
                    or plan["slice"]["direction_id"] != inputs["scope_ref"]
                    or plan["slice"]["specs_commit"] != run.initial_head):
                raise TechnicalStop("Cycle preparation changed the admitted feature-pass or slice binding")
        # Features that are only checked again wait for nothing.
        waiting = {fid for wave in (waves or [])[1:] for fid in wave}
        groups = [[fid for fid in selected if fid not in waiting], *(waves or [])[1:]] if selected else []
        extra, links = wave_graph([[f"feature.{fid}" for fid in group] for group in groups], "prepare", "merge")
        if len(selected) + len(extra) + 3 + shared > run.admitted["limits"]["max_graph_nodes"]:
            raise TechnicalStop("Cycle graph exceeds the admitted node bound")
        order = _order(plan, cycle, groups)
        await run.retain_evidence(effect_id(f"{graph_id}.order"), order)
        if groups:
            await run.notice("compose", round_num=cycle, status="pass", cycle=cycle, detail=json.dumps(
                {"waves": [[row["label"] for row in wave] for wave in order["waves"]]}, ensure_ascii=False))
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
                     *([("shared", "task", "spec_cycle_shared", {"task_reference": ref})] if shared else []),
                     ("prepare", "task" if shared else "start", "spec_cycle_prepare", {"task_reference": ref}),
                     *((nid, "task", "spec_feature_loop", {}) for nid in f_nodes),
                     ("merge", "join", "spec_cycle_merge", {"join_policy": "all"}),
                     ("snapshot", "decision", "spec_cycle_snapshot", {}),
                 ]]
        nodes.extend(records.graph_node(**ids, node_id=nid, node_kind=kind, **({"join_policy": "all"} if kind == "join" else {}))
                     for nid, kind in extra)
        links = links or [("prepare", "merge")]
        if shared:
            links.insert(0, ("shared", "prepare"))
        edges = [records.graph_edge(**ids, edge_id=f"e{index:03}", source_node_id=src, target_node_id=dst, condition="success")
                 for index, (src, dst) in enumerate([*links, ("merge", "snapshot")], 1)]
        assignments = [records.graph_assignment(run.pins, run.spec, profile, **ids, node_id=nid,
                                                work_run_id=run.run_id, selection_authority="operation_fixed") for nid in f_nodes]
        # A post-root fork must be a task in work 3. Its local deterministic
        # assignment satisfies the graph contract without launching a profile.
        local = [(nid, "spec_method") for nid, kind in extra if kind == "task"]
        for nid, role in [*local, *([("prepare", "spec_method"), ("shared", "spec_feature_fixer")] if shared else [])]:
            fixed, = [row for row in run.definition["candidate_executors"] if row["role_id"] == role]
            assignments.insert(0, records.graph_assignment(run.pins, run.spec, fixed, **ids, node_id=nid,
                                                           work_run_id=run.run_id, selection_authority="operation_fixed"))
        return {"graph_spec": records.graph_spec(run.pins, **ids, start_node_id="shared" if shared else "prepare", max_steps=len(nodes),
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

        inbox_mode = not plan["scope"]
        inbox = cycle_inbox(cycle, plan.get("pending_inbox", []), outputs) if inbox_mode else []
        questions = ([] if inbox_mode else [
            {"text": q["text"], "requirement": q["requirement"], "blocking": q["blocking"],
             "raised_by": q.get("raised_by") or "productforge"} for out in outputs.values() for q in out["questions"]
        ])
        written = await mechanical("v2_write_questions", WriteQuestionsInput(**project, questions=questions), "questions") if questions else {}
        rechecks = {fid for fid in merge["stale_passes"] if fid not in features or features[fid]["result"] == "pass"}
        reused = set(plan["valid_passed_features"])
        effective = {fid: features[fid]["result"] if fid in features else ("pass" if fid in reused else "not_run")
                     for fid in plan["all_features"]}
        proposals = [] if inbox_mode else list(dict.fromkeys(p for out in outputs.values() for p in out["outline_proposals"]))
        outline = not inbox_mode and (bool(proposals) or any(row["result"] == "outline_proposal" for row in features.values()))
        blocking = (bool(plan["existing_open_blocking_questions"]) or bool(written.get("has_blocking"))
                    or any(q["blocking"] for q in questions) or (not inbox_mode and any(
                        row["result"] == "needs_human" for row in features.values())))
        feature_findings = [f for row in features.values() if row["result"] != "pass" for f in row["findings"]]
        high = sum(f.get("severity") == "high" for f in feature_findings)
        if plan.get("allocation"):
            adjustments = _managed_adjustment_status(plan, features, outputs, set(merged))
        elif plan.get("bootstrap"):
            adjustments = {did: {"status": "queued", "features": {}} for did in plan["adjustments"]}
        else:
            adjustments = _adjustment_status(plan, features, merged)
        pending = [did for did, status in adjustments.items() if status["status"] != "applied"]
        replaced = {*plan.get("replaced_directions", ()), *(
            id for did in adjustments.keys() - set(pending) for id in plan.get("decided_replacements", {}).get(did, ()))}
        if inbox_mode:
            # The review may retire a direction that an adjust applied in this Cycle replaces.
            plan = {**plan, "owner_can_supersede": sorted({*plan["owner_can_supersede"], *(replaced & plan["open_directions"].keys())})}
        open_ids, no_progress, invalid = set(), False, False
        used_terms = {plan.get("manager_terms"), segment.results.get("shared", {}).get("terms"),
                      *(out.get("terms") for out in outputs.values())}
        question_ids = list(written.get("question_ids", []))
        direction_review = False
        executor = run.definition["evaluator_executor_id"]
        inputs = run.admitted["context"]["method_inputs"]
        review_inputs = dict(**project, workflow_id=workflow.info().workflow_id, cycle=cycle, commit=snapshot["commit"],
                             digest=snapshot["digest"], pins=plan["pins"], terms_commit=plan["base_commit"], role_bindings=_cycle_role_bindings(run),
                             executor_ref=run.definition["executor_refs"][executor])

        async def call_reviewer(params, suffix):
            run.require_profile_budget()
            offset = len(run.usage_refs)
            usage = run.usage_gate()
            await run.gate_fixed(executor, usage)
            name, review_id = "v2_integrated_review", effect_id(f"{eid}{suffix}")
            payload = cycle_payload(IntegratedReviewActivityInput(**review_inputs, **params))
            if not payload["slice_context"]:
                payload.pop("slice_context")
            effect = await run.start_effect(name, payload, review_id, graph_id=segment.graph_id, profile=True, activity_options=_REVIEW)
            limit_receipts = []
            result, _, ref = await run.resume_limited(effect, name, payload, review_id, usage, executor, lambda _: True,
                                                      graph_id=segment.graph_id, activity_options=_REVIEW,
                                                      on_limit=lambda receipt, _: limit_receipts.append(receipt))
            if result is None or result.get("failed"):
                raise TechnicalStop("Cycle EvalOfficer did not settle against the pinned review inputs")
            used_terms.add(result.pop("terms", None))
            evidence.extend([ref, await run.retain_evidence(f"{review_id}.usage", {
                "usage_references": run.usage_refs[offset:], "limit_receipts": limit_receipts,
            })])
            return result

        async def write_review_questions(directions):
            for row in directions:
                if not row["needs_owner"]:
                    continue
                requirement = next((change["requirement"] for change in row["changes"]
                                    if re.fullmatch(r"REQ-[1-9][0-9]*", change["requirement"])), "none")
                question = {"text": row["question"], "requirement": requirement, "blocking": True,
                            "raised_by": "spec_macro_review"}
                written = await mechanical("v2_write_questions", WriteQuestionsInput(**project, questions=[question]),
                                           f"question.{row['id']}")
                row["question_id"] = written["question_ids"][0]
                questions.append(question)
                question_ids.extend(written["question_ids"])

        required = plan.get("required_feature_passes")
        needed = effective if required is None else required
        scope_gaps = []
        slice_review = {}
        if plan.get("slice"):
            slice_review = {"source": plan["source"], "slice_context": {
                "pins": plan["slice"], "manifest": plan["slice_manifest"], "plan": inputs["slice"]["plan"],
            }}
            scope_gaps.extend(f"{fid}: 추가 근거가 필요합니다(요청한 파일: {', '.join(out['evidence_requests'])})."
                              for fid, out in outputs.items() if out["evidence_requests"])
        skipped = bool(plan["scope"]) and (not all(effective[fid] == "pass" for fid in needed)
                                            or outline or blocking or high or pending)
        if skipped:
            executor = run.definition["fallback_evaluator_executor_id"]
            integrated = {"verdict": "skipped", "digest": snapshot["digest"], "findings": [], "pins": plan["pins"]}
            summary = "필수 기능 통과가 부족하거나 중단 사유가 있어 통합 검토를 생략했습니다."
        else:
            review = await call_reviewer(dict(
                **({"rechecks": sorted(rechecks)} if rechecks else {}), feature_summary=features, merged=merged, scope=plan["scope"], inbox=inbox,
                assessment_context={"work_id": run.spec["work_id"], "work_spec_digest": run.spec["spec_digest"],
                                    "acceptance_criteria": run.spec["acceptance_criteria"],
                                    "checkpoint_digest": checkpoint["checkpoint_digest"], "snapshot": snapshot_ref},
                **(slice_review or {"source": plan["source"]}),
                **plan.get("integrated_base", {}), **_review_extensions(plan, inputs.get("contract_references")),
            ), "")
            if plan.get("slice") and (review.get("slice") != plan["slice"] or review.get("digest") != snapshot["digest"]):
                raise TechnicalStop("Cycle EvalOfficer did not settle against the pinned slice inputs")
            integrated = {key: review[key] for key in ("verdict", "digest", "findings", "pins", "preservation") if key in review}
            summary = review["summary"]
            # The Activity's directions field identifies the protocol even when it is empty.
            direction_review = inbox_mode and "directions" in review
            if direction_review:
                open_ids, no_progress, invalid = _review_progress(
                    plan, review, integrated, merged, cycle, shared_changed=_candidate(segment) != plan["base_commit"],
                )
                await write_review_questions(integrated["directions"])
                blocking = blocking or bool(questions)
                # The owner's answer settled the Outline part; what is still open is work for the features.
                outline = (any(row["outline"] and row.get("question_id") not in plan["answered_questions"]
                               for did, row in plan["open_directions"].items() if did in open_ids)
                           or any(outline_direction(row) for row in integrated["directions"]))
                blocking = blocking or any(
                    row["needs_owner"] and row.get("question_id") not in plan["answered_questions"]
                    for did, row in plan["open_directions"].items() if did in open_ids
                )
        # Silence on a named feature confirms its pass; a blocking finding or an open direction keeps it unconfirmed.
        named = {row["feature"] for row in integrated["findings"] if row["severity"] != "low"}
        for row in [*(plan["open_directions"][did] for did in open_ids), *integrated.get("directions", ())]:
            named.update(affected_features(row, integrated["findings"]))
        for fid in sorted(rechecks):
            if not (skipped or invalid or fid in named):
                integrated.setdefault("confirmed", {})[fid] = merge["merged_bases"][fid]
                continue
            effective[fid] = "budget_exhausted"
            if fid in features:
                stale = {"severity": "high", "requirement": fid, "text": "병합 뒤 검증 근거가 바뀌어 다시 확인해야 합니다."}
                features[fid].update(result="budget_exhausted", findings=[*features[fid]["findings"], stale])
                feature_findings.append(stale)
                high += 1
        rulings = None
        if inbox and not invalid:
            rulings = [{**row, "direction": direction_id(cycle, row["direction"]) if row["direction"] else ""}
                       for row in review["inbox_rulings"]]
        await _notice(segment, "integrated_review", 3, verdict=integrated["verdict"], summary=summary,
                      findings=len(integrated["findings"]), digest=snapshot["digest"].removeprefix("sha256:")[:12])
        high += sum(f.get("severity") == "high" for f in integrated["findings"])
        assessment = await mechanical("v2_readiness_gate", ReadinessGateV2Input(
            **project, integrated={key: integrated[key] for key in ("verdict", "digest")}, feature_results=effective,
            open_high_issues=high, include_criteria=True,
            expected_commit=snapshot["commit"], required_feature_passes=required, reached_features=plan.get("reached_features"),
            contract_references=run.admitted["context"]["method_inputs"].get("contract_references"),
        ), "gate")
        if assessment["digest"] != snapshot["digest"]:
            raise TechnicalStop("Readiness gate did not check the merged spec snapshot")
        if direction_review:
            _finding_levels(integrated)
        judged = assessment["criterion_failures"]
        criteria = [row["criterion_id"] for row in run.spec["acceptance_criteria"]]
        failures = {cid: list(judged.get(cid, [f"{cid}: no current readiness evidence"]))
                    for cid in criteria if cid != "gate-final-review"}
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
        if slice_review:
            writes = set(plan["slice_writes"])
            directions = [*(plan["open_directions"][did] for did in sorted(open_ids)), *integrated.get("directions", [])]
            scope_gaps.extend(_slice_review_gaps(writes, integrated, directions, plan.get("feature_dirs")))
            scope_gaps.extend(_read_only_failures(writes, features, directions, plan.get("feature_dirs")))
        failures["gate-structure"].extend(scope_gaps)
        open_count = 0
        if direction_review:
            closed = {row["id"] for row in integrated.get("previous", []) if row["status"] in ("resolved", "obsolete")}
            if deferred := [row["item"] for row in plan.get("allocation", {}).get("deferred", []) if row["item"] not in closed]:
                failures["gate-structure"].append(f"Deferred rework: {', '.join(deferred)}")
            open_count = len(open_ids) + len(integrated["directions"])
            if open_count and not failures["gate-integrated-review"]:
                failures["gate-integrated-review"].append("Integration directions remain open.")
        if invalid:
            failures["gate-integrated-review"].append(
                f"The integrated review's directions were still invalid after one correction: {review['rejection']}")
        final, final_stop, failed_final, unusable = None, False, False, ""
        if not skipped and not any(failures.values()):
            decided = {id: text for id, text in plan.get("decided", {}).items() if id not in replaced}
            closed = {row["id"] for row in integrated.get("previous", ()) if row["status"] == "resolved"}
            decided.update((id, row["decided"]) for id, row in plan.get("open_directions", {}).items()
                           if id in closed and row.get("decided") and id not in replaced)
            final = await call_reviewer(dict(final_review=True, full_read=inputs.get("final_scope") == "full",
                                            decided=decided, contract_references=inputs.get("contract_references"),
                                            **slice_review, **plan.get("final_base", {})), ".final")
            if final.get("stop_reason") == "error":
                final, unusable = None, final["summary"]
        if final:
            if final["digest"] != snapshot["digest"] or (slice_review and final.pop("slice", None) != plan["slice"]):
                raise TechnicalStop("Final review did not check the merged spec snapshot")
            final["directions"] = [{**row, "id": direction_id(cycle, n)} for n, row in enumerate(
                final["directions"], len(integrated.get("directions", [])) + 1)]
            _finding_levels(final)
            failed_final = final["verdict"] == "fail"
            if failed_final:
                await write_review_questions(final["directions"])
                if questions:
                    blocking = True
                    failures["gate-no-blocking-question"].append("최종 검토에서 소유자 답변이 필요한 질문이 생겼습니다.")
                outline = any(outline_direction(row) for row in final["directions"])
                if slice_review:
                    scope_gaps.extend(_slice_review_gaps(writes, final, final["directions"], plan.get("feature_dirs")))
                final_stop = bool(plan["scope"] or plan.get("failed_final_before") or not final["directions"])
                open_count += len(final["directions"])
        outcomes = {key: "unmet" if messages else "satisfied" for key, messages in failures.items()}
        if skipped:
            outcomes["gate-integrated-review"] = "not_run"
        failures["gate-final-review"] = ([unusable or final["summary"]] if unusable or failed_final else [] if final else
                                          ["다른 승인 조건이 남아 최종 검토를 하지 않았습니다."])
        outcomes["gate-final-review"] = "unmet" if failed_final else "satisfied" if final else "not_run"
        assessment["ready"] = all(value == "satisfied" for value in outcomes.values())
        assessment["failures"] = list(dict.fromkeys([*assessment["failures"], *(msg for rows in failures.values() for msg in rows)]))
        await _notice(segment, "readiness_gate", 4, status="ready" if assessment["ready"] else "running",
                      verdict="pass" if assessment["ready"] else "fail", failures=len(assessment["failures"]),
                      gate_failures=len(assessment["failures"]))
        limited = any(row["result"] == USAGE_LIMITED for row in features.values())
        interrupted = {fid: outputs[fid]["summary"] for fid, row in features.items() if row["result"] == INTERRUPTED}
        allowance = run.definition["ordinary_cycle_allowance"]
        used = plan["consumed_budget"] + spec_scope.charges_cycle_allowance(
            bootstrap=bool(plan.get("bootstrap")), first_failed_final=failed_final and not plan.get("failed_final_before"),
            technical=bool(unusable) or spec_scope.technically_ended(features))
        budget_exhausted = plan.get("managed") and used >= allowance and not assessment["ready"]
        reason = ("error" if unusable else "invalid_directions" if invalid else "final_review" if final_stop and not scope_gaps
                  else "outline" if outline else "question" if blocking else "slice_scope" if scope_gaps
                  else USAGE_LIMITED if limited else INTERRUPTED if interrupted
                  else "no_progress" if no_progress and not failed_final
                  else "cycle_budget" if budget_exhausted else "")
        work_summary = summary if all(value == "satisfied" for value in outcomes.values()) else (
            unusable or final["summary"] if unusable or failed_final else "개요 수준 수정이 필요합니다." if outline else "사용자 답변이 필요합니다." if blocking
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
            **({"open_directions": open_count} if direction_review else {}),
            "terms": sorted(filter(None, used_terms)),
            **({"scope_gaps": scope_gaps} if scope_gaps else {}), **({"interrupted": interrupted} if interrupted else {}),
            **({"inbox": inbox} if inbox else {}), **({"inbox_rulings": rulings} if rulings is not None else {}),
            **({"final": final} if final is not None else {}),
            "outstanding_findings": len(feature_findings) + len(integrated["findings"]) + len(final["findings"] if final else []),
            "effective_feature_results": effective, "stop_reason": reason, "remaining_cycles": max(0, allowance - used),
        }, director_stop=bool(reason), assessment_evidence=[proof])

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
        summary = _cycle_summary(disposition, domain, scoped=bool(plan["scope"]))
        contracts = run.admitted["context"]["method_inputs"].get("contract_references")
        record = {
            "cycle": cycle, "workflow_id": workflow.info().workflow_id,
            "base_commit": plan["base_commit"], "final_commit": segment.results["snapshot"]["commit"],
            **({"shared_commit": segment.data["shared_commit"]} if "shared_commit" in segment.data else {}),
            "outline_approval": plan["pins"]["outline_approval"],
            "inputs": {"carried_from": plan["carried_from"], "findings": plan["carried_findings"],
                       "adjustments": plan["new_adjustments"], "carry_source_questions": plan["carry_source_questions"],
                       "excluded_findings": plan["excluded_findings"], "answered": plan["answered"],
                       **({"plan": plan["allocation"]} if "allocation" in plan else {}),
                       **({"bootstrap": True} if plan.get("bootstrap") else {}),
                       **({"contract_commit": contracts["commit"]} if contracts else {}),
                       **({"slice": plan["slice"]} if plan.get("slice") else
                          {"source": plan["source"]} if plan["source"] else {})},
            "detail": {"commit": plan["base_commit"], "scope": plan["detail_scope"], "reasons": plan["detail_reasons"],
                       "skipped": not plan["detail_scope"], "outline_proposals": domain["outline_proposals"],
                       "changed_features": [fid for fid in plan["all_features"] if fid in plan["changed_features"]
                                            or (fid in merged and features[fid]["detail_ran"])],
                       "findings_status": {fid: out["findings_status"] for fid, out in outputs.items() if out["findings_status"]}},
            "adjustments_status": domain["adjustments"], "features": features, "merged": merged,
            "integrated": domain["integrated"], "gate": domain["gate"], "questions": domain["question_ids"],
            **{key: domain[key] for key in ("final", "inbox", "inbox_rulings", "terms") if key in domain},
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
                "remaining_cycles": domain["remaining_cycles"],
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
