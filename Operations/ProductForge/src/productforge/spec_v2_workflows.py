"""Temporal Workflow definitions for ProductForge revision 2 SPEC workflows."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

with workflow.unsafe.imports_passed_through():
    from langgraph.checkpoint.memory import InMemorySaver
    from temporalio.langgraph import graph
    # Only the pure path helper is used here; workflow code reads no files.
    from productforge.specs import feature_of_spec_path

from productforge.graph import SPEC_PROVIDER_ACTIVITY_ARGS
from productforge.models import (
    SPEC_FEATURE_GRAPH_NAME,
    MigrateLayoutInput,
    SpecCycleInput,
    SpecFeatureInput,
    SpecFeatureState,
    SpecOutlineInput,
    SpecSnapshotInput,
)
from productforge.spec_feature_graph import (
    CommitV2RecordsInput,
    CommitV2SpecInput,
    EnsureFeatureWorktreeInput,
    FeatureSourceMapInput,
    IntegratedReviewActivityInput,
    MarkDirectionsInput,
    MergePassedFeaturesInput,
    OutlineActivityInput,
    OutlineCheckInput,
    PrepareCycleInput,
    ReadinessGateV2Input,
    RenderStatusInput,
    WriteCycleRecordInput,
    WriteQuestionsInput,
    emit_v2_notify,
    feature_notify,
    feature_start_notice_node,
)

SHORT_ACTIVITY_TIMEOUT = timedelta(seconds=30)
SHORT_ACTIVITY_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=10),
    maximum_attempts=3,
)

PREPARE_ACTIVITY_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=10),
    maximum_attempts=3,
    non_retryable_error_types=["ValueError", "KeyError", "FileNotFoundError"],
)

MERGE_ACTIVITY_TIMEOUT = timedelta(minutes=2)
SPEC_CYCLE_MAX_PARALLEL = 4


def _workflow_utc_now() -> str:
    """Deterministic ISO-8601 UTC timestamp (`YYYY-MM-DDTHH:MM:SSZ`) from Temporal workflow time."""
    return workflow.now().replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _require_scope_dict(raw: Any) -> dict[str, Any]:
    """Fail closed on non-mapping scope input so malformed scope never widens routing."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ApplicationError("scope must be a dict", non_retryable=True)
    return dict(raw)


def _edit_feature(path: Any) -> str | None:
    """Feature owning a scope edit path: its flat file or anything under its directory."""
    if not isinstance(path, str) or not path.startswith("spec/"):
        return None
    return feature_of_spec_path(path.removeprefix("spec/"))


def _project_child_scope(scope: dict[str, Any], feature: str) -> dict[str, Any]:
    """Project a normalized cycle scope plan down to one feature child's edits and verify entry."""
    if not scope:
        return {}
    verify = scope.get("verify") or {}
    return {
        "mode": scope["mode"],
        "base_commit": scope["base_commit"],
        "edits": [
            dict(item) for item in scope.get("edits", []) if _edit_feature(item.get("path")) == feature
        ],
        "verify": {feature: verify[feature]} if feature in verify else {},
    }


def _declared_scope_targets(scope: dict[str, Any]) -> tuple[set[str], set[str]]:
    """Return `(write_features, all_target_features)` declared by a normalized cycle scope."""
    writes = {
        fid for item in scope.get("edits", []) if (fid := _edit_feature(item.get("path"))) is not None
    }
    verify_keys = set((scope.get("verify") or {}).keys())
    return writes, writes | verify_keys


def _default_cycle_summary(
    *,
    decision: str,
    stop_reason: str,
    merged_count: int,
    total_features: int,
    scoped: bool = False,
) -> str:
    """Deterministic Korean fallback summary (<=200 chars, no hashes/paths/IDs)."""
    if decision == "converged":
        return "모든 기능 검증과 통합 검토를 통과해 승인 요청 준비가 끝났습니다."
    if decision == "continue":
        return f"통과한 기능 {merged_count}개를 반영했고 남은 항목을 다음 사이클에서 이어갑니다."
    if stop_reason == "outline":
        return "개요 수준 수정이 필요해 사이클을 멈추고 개요 검토로 전환합니다."
    if stop_reason == "question":
        return "사용자 답변이 필요한 차단 질문이 있어 사이클을 멈췄습니다."
    if stop_reason == "no_progress":
        if scoped:
            return "지정 범위 작업을 마쳤지만 남은 승인 조건이 있어 자동 계속 없이 중단했습니다."
        return "이전 사이클 대비 진전이 없어 사이클을 중단했습니다."
    if stop_reason == "cycle_budget":
        return f"사이클 한도에 도달해 중단했습니다(전체 {total_features}개 기능 중 {merged_count}개 병합)."
    return "사이클 실행을 중단했습니다."


def _outline_check_failures(
    check: dict[str, Any],
    target_layout: str,
    extra_failures: list[str] | tuple[str, ...] = (),
) -> list[str]:
    """Mechanical failures, plus layout drift and migration-preservation failures."""
    failures = list(check.get("failures", []))
    actual = check.get("layout", "")
    if target_layout == "layered" and actual in ("legacy", "split"):
        failures.append(
            "spec/: this round writes the layered layout; keep spec/map.md and the layered paths "
            "instead of a legacy or split outline"
        )
    elif (
        target_layout in ("legacy", "split")
        and actual in ("legacy", "split", "layered")
        and actual != target_layout
    ):
        if actual == "layered":
            detail = "do not create spec/map.md or switch to the layered layout"
        elif actual == "split":
            detail = "do not create spec/contracts.md or switch to the split layout"
        else:
            detail = "keep spec/contracts.md and do not switch to the legacy layout"
        failures.append(
            f"spec/: this round keeps the {target_layout} layout without layout_migration; {detail}"
        )
    failures.extend(extra_failures)
    return failures


def _outline_round_failures(
    check: dict[str, Any], target_layout: str, migration_failures: list[str]
) -> list[str]:
    actual = check.get("layout", "")
    if (
        target_layout in ("legacy", "split") and actual in ("legacy", "split")
        and actual != target_layout and not workflow.patched("outline-reject-flat-layout-drift")
    ):
        # An already-recorded check may have accepted this transition before the new guard.
        target_layout = actual
    return _outline_check_failures(check, target_layout, migration_failures)


@workflow.defn
class SpecOutlineWorkflow:
    """Writes or revises the revision 2 L0 outline with one mechanical-check corrective retry."""

    @workflow.run
    async def run(self, params: SpecOutlineInput) -> dict[str, Any]:
        if type(params.round) is not int or params.round < 1:
            raise ApplicationError("round must be a positive integer", non_retryable=True)
        scope = _require_scope_dict(params.scope)
        if params.layout_migration not in ("", "layered"):
            raise ApplicationError(
                f"layout_migration must be '' or 'layered', got {params.layout_migration!r}",
                non_retryable=True,
            )
        if params.layout_migration and scope:
            raise ApplicationError(
                "layout_migration is only allowed for a full Outline; remove scope",
                non_retryable=True,
            )

        wf_id = workflow.info().workflow_id
        round_num = params.round
        all_questions: list[dict[str, Any]] = []
        all_proposals: list[str] = []
        directives_applied: list[dict[str, Any]] = []
        failures: list[str] = []
        summary = ""
        commit = ""
        status = "outlined"

        # Layout migration is deterministic and committed before any writer pane starts.
        migration: dict[str, Any] = {}
        if params.layout_migration:
            migration = await workflow.execute_activity(
                "v2_migrate_layout",
                MigrateLayoutInput(
                    workflow_id=wf_id,
                    project=params.project,
                    worktree=params.worktree,
                    directions=list(params.directions),
                    brief=params.brief,
                    source=params.source,
                ),
                start_to_close_timeout=MERGE_ACTIVITY_TIMEOUT,
                retry_policy=PREPARE_ACTIVITY_RETRY,
            )

        # Attempt 1: initial outline write + commit + mechanical check.
        await emit_v2_notify(
            workflow_id=wf_id,
            project=params.project,
            node="outline",
            round_num=round_num,
            phase="start",
            step=1,
            steps=2,
            thread="",
        )
        outline_res = await workflow.execute_activity(
            "v2_outline",
            OutlineActivityInput(
                workflow_id=wf_id,
                project=params.project,
                worktree=params.worktree,
                round=round_num,
                attempt=1,
                directions=list(params.directions),
                brief=params.brief,
                prior_failures=[],
                source=params.source,
                scope=dict(scope),
            ),
            **SPEC_PROVIDER_ACTIVITY_ARGS,
        )
        summary = str(outline_res.get("summary", ""))
        target_layout = str(outline_res.get("target_layout", outline_res.get("layout", "")))
        migration_failures = list(outline_res.get("migration_failures", []))
        all_questions.extend(list(outline_res.get("questions", [])))
        all_proposals.extend(list(outline_res.get("proposals", [])))
        directives_applied = list(outline_res.get("directives_applied", []))
        needs_human = bool(outline_res.get("needs_human")) or any(
            bool(q.get("blocking")) for q in all_questions
        )

        commit_res = await workflow.execute_activity(
            "v2_commit_spec",
            CommitV2SpecInput(
                worktree=params.worktree,
                project=params.project,
                mode="outline",
                node="outline",
                round=round_num,
                base_commit=str(scope.get("base_commit", "")) if scope else "",
                scope=dict(scope),
            ),
            start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
            retry_policy=SHORT_ACTIVITY_RETRY,
        )
        commit = str(commit_res.get("commit", ""))

        await emit_v2_notify(
            workflow_id=wf_id,
            project=params.project,
            node="outline",
            round_num=round_num,
            phase="end",
            step=1,
            steps=2,
            thread="",
            status="needs_human" if needs_human else "running",
            summary=summary,
            detail=summary,
        )

        if needs_human:
            failures = _outline_check_failures(
                {"layout": outline_res.get("written_layout", "")}, target_layout, migration_failures
            )
            status = "needs_human"
        else:
            await emit_v2_notify(
                workflow_id=wf_id,
                project=params.project,
                node="outline_check",
                round_num=round_num,
                phase="start",
                step=2,
                steps=2,
                thread="",
            )
            check_res = await workflow.execute_activity(
                "v2_outline_check",
                OutlineCheckInput(worktree=params.worktree, project=params.project),
                start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
                retry_policy=SHORT_ACTIVITY_RETRY,
            )
            failures = _outline_round_failures(check_res, target_layout, migration_failures)
            await emit_v2_notify(
                workflow_id=wf_id,
                project=params.project,
                node="outline_check",
                round_num=round_num,
                phase="end",
                step=2,
                steps=2,
                thread="",
                status="pass" if not failures else "check_failed",
                verdict="pass" if not failures else "fail",
                facts={"failures": len(failures)},
            )

            if failures:
                # One corrective outline write with exact mechanical check failures.
                await emit_v2_notify(
                    workflow_id=wf_id,
                    project=params.project,
                    node="outline",
                    notice_node_key="outline-fix",
                    round_num=round_num,
                    phase="start",
                    step=1,
                    steps=2,
                    thread="",
                    facts={"failures": len(failures)},
                )
                fix_res = await workflow.execute_activity(
                    "v2_outline",
                    OutlineActivityInput(
                        workflow_id=wf_id,
                        project=params.project,
                        worktree=params.worktree,
                        round=round_num,
                        attempt=2,
                        directions=list(params.directions),
                        brief=params.brief,
                        prior_failures=list(failures),
                        source=params.source,
                        scope=dict(scope),
                    ),
                    **SPEC_PROVIDER_ACTIVITY_ARGS,
                )
                summary = str(fix_res.get("summary", summary))
                fix_target_layout = str(fix_res.get("target_layout", target_layout))
                fix_migration_failures = list(fix_res.get("migration_failures", []))
                all_questions.extend(list(fix_res.get("questions", [])))
                all_proposals.extend(list(fix_res.get("proposals", [])))
                if fix_res.get("directives_applied"):
                    directives_applied = list(fix_res["directives_applied"])
                needs_human = bool(fix_res.get("needs_human")) or any(
                    bool(q.get("blocking")) for q in all_questions
                )

                fix_commit = await workflow.execute_activity(
                    "v2_commit_spec",
                    CommitV2SpecInput(
                        worktree=params.worktree,
                        project=params.project,
                        mode="outline",
                        node="outline-fix",
                        round=round_num,
                        base_commit=str(scope.get("base_commit", "")) if scope else "",
                        scope=dict(scope),
                    ),
                    start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
                    retry_policy=SHORT_ACTIVITY_RETRY,
                )
                commit = str(fix_commit.get("commit", commit))

                await emit_v2_notify(
                    workflow_id=wf_id,
                    project=params.project,
                    node="outline",
                    notice_node_key="outline-fix",
                    round_num=round_num,
                    phase="end",
                    step=1,
                    steps=2,
                    thread="",
                    status="needs_human" if needs_human else "running",
                    summary=summary,
                    detail=summary,
                )

                if needs_human:
                    # Old results without either field keep the first check's failures.
                    if "migration_failures" in fix_res or "target_layout" in fix_res:
                        failures = _outline_check_failures(
                            {"layout": fix_res.get("written_layout", "")}, fix_target_layout, fix_migration_failures
                        )
                    status = "needs_human"
                else:
                    await emit_v2_notify(
                        workflow_id=wf_id,
                        project=params.project,
                        node="outline_check",
                        notice_node_key="outline_check-fix",
                        round_num=round_num,
                        phase="start",
                        step=2,
                        steps=2,
                        thread="",
                    )
                    second_check = await workflow.execute_activity(
                        "v2_outline_check",
                        OutlineCheckInput(worktree=params.worktree, project=params.project),
                        start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
                        retry_policy=SHORT_ACTIVITY_RETRY,
                    )
                    failures = _outline_round_failures(second_check, fix_target_layout, fix_migration_failures)
                    await emit_v2_notify(
                        workflow_id=wf_id,
                        project=params.project,
                        node="outline_check",
                        notice_node_key="outline_check-fix",
                        round_num=round_num,
                        phase="end",
                        step=2,
                        steps=2,
                        thread="",
                        status="pass" if not failures else "check_failed",
                        verdict="pass" if not failures else "fail",
                        facts={"failures": len(failures)},
                    )
                    status = "outlined" if not failures else "check_failed"
            else:
                status = "outlined"

        # Serialize any returned questions before updating STATUS and committing records.
        written_question_ids: list[str] = []
        if all_questions:
            q_res = await workflow.execute_activity(
                "v2_write_questions",
                WriteQuestionsInput(
                    worktree=params.worktree,
                    project=params.project,
                    questions=all_questions,
                ),
                start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
                retry_policy=SHORT_ACTIVITY_RETRY,
            )
            written_question_ids = list(q_res.get("question_ids", []))

        # Mark applied outline_revise directions only when the outline check passed.
        if status == "outlined" and params.directions:
            unapplied_dirs = {
                str(item.get("directive", "")).split("/", 1)[0]
                for item in directives_applied
                if not item.get("applied") and "/" in str(item.get("directive", ""))
            }
            directions_to_mark = [d for d in params.directions if d not in unapplied_dirs]
            if directions_to_mark:
                await workflow.execute_activity(
                    "v2_mark_directions_applied",
                    MarkDirectionsInput(
                        worktree=params.worktree,
                        project=params.project,
                        directions=directions_to_mark,
                        status="applied",
                    ),
                    start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
                    retry_policy=SHORT_ACTIVITY_RETRY,
                )

        observed_at = _workflow_utc_now()
        await workflow.execute_activity(
            "v2_render_status",
            RenderStatusInput(
                worktree=params.worktree,
                project=params.project,
                source_commit=commit,
                observed_at=observed_at,
            ),
            start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
            retry_policy=SHORT_ACTIVITY_RETRY,
        )
        rec_commit = await workflow.execute_activity(
            "v2_commit_records",
            CommitV2RecordsInput(
                worktree=params.worktree,
                project=params.project,
                label="outline-records",
                round=round_num,
            ),
            start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
            retry_policy=SHORT_ACTIVITY_RETRY,
        )
        final_commit = str(rec_commit.get("commit", commit))

        await emit_v2_notify(
            workflow_id=wf_id,
            project=params.project,
            node="outline_done",
            round_num=round_num,
            phase="end",
            step=2,
            steps=2,
            thread="",
            status=status,
            verdict="pass" if status == "outlined" else "fail",
            summary=summary,
            detail=summary,
            facts={
                "failures": len(failures),
                "questions": len(written_question_ids),
                "commit": final_commit[:7],
            },
        )

        result = {
            "status": status,
            "commit": final_commit,
            "failures": failures,
            "questions": written_question_ids,
            "summary": summary,
            "proposals": list(dict.fromkeys(all_proposals)),
        }
        if migration:
            result["layout_migration"] = {
                "layout": params.layout_migration,
                "commit": migration["commit"],
                "files": migration["files"],
            }
        return result


@workflow.defn
class SpecFeatureWorkflow:
    """Child workflow executing the registered `spec_feature` graph for one feature.

    Runs the isolated loop on the child's own feature branch: `[detail]` -> `find_fix` ->
    `review` -> `fix` ... and returns the exact commit a passing review examined.
    """

    @workflow.run
    async def run(self, params: SpecFeatureInput) -> dict[str, Any]:
        scope = _require_scope_dict(params.scope)
        wf_id = workflow.info().workflow_id
        review_budget = params.review_budget if params.review_budget > 0 else 5
        if scope and scope.get("mode") == "micro":
            review_budget = 1
        issue_cap = params.issue_cap if params.issue_cap > 0 else 10
        if scope:
            # Scoped runs keep targeted diff against the prior reviewed SHA even when Detail ran,
            # or fall back to scope.base_commit when the admitted pass exists only as historical.
            diff_base = params.review_baseline or str(scope.get("base_commit", ""))
        else:
            # A diff review needs a valid earlier verification; a Detail in this loop, or no
            # baseline, makes the first review a full-file review.
            diff_base = (
                params.review_baseline if params.review_baseline and not params.run_detail else ""
            )

        initial_state: SpecFeatureState = {
            "workflow_id": wf_id,
            "project": params.project,
            "feature": params.feature,
            "cycle": params.cycle,
            "worktree": params.worktree,
            "branch": params.branch,
            "base_commit": params.base_commit,
            "review_budget": review_budget,
            "issue_cap": issue_cap,
            "reviews": 0,
            "status": "running",
            "commit": params.base_commit,
            "run_detail": bool(params.run_detail),
            "detail_reasons": list(params.detail_reasons),
            "first_detail": bool(params.first_detail),
            "adjustments": list(params.adjustments),
            "decisions": list(params.decisions),
            "review_baseline": params.review_baseline,
            "outline_approval": params.outline_approval,
            "source": dict(params.source),
            "evidence": list(params.evidence),
            "workspace": "",
            "discard_edit": False,
            "diff_base": diff_base,
            "reviewed_commit": "",
            "verified_commit": "",
            "review_modes": [],
            "detail_ran": False,
            "detail_summary": "",
            "findings_status": [],
            "outline_proposals": [],
            "adjustment_status": {},
            "adjustment_reasons": {},
            "sources": [],
            "evidence_requests": [],
            "issues": [],
            "addressed": [],
            "findings": [],
            "carried_findings": list(params.carried_findings),
            "verdict": "",
            "needs_human": False,
            "questions": [],
            "summary": "",
            "results_dir": "",
            "node_log": [],
        }
        if scope:
            initial_state["scope"] = dict(scope)

        start_node = feature_start_notice_node(initial_state)
        await feature_notify(
            initial_state,
            start_node,
            round_num=1,
            phase="start",
            review=int(start_node == "review"),
        )

        # LangGraph in-memory checkpointer only; Temporal owns durability.
        compiled = graph(SPEC_FEATURE_GRAPH_NAME).compile(checkpointer=InMemorySaver())
        final_state = await compiled.ainvoke(
            initial_state,
            config={"configurable": {"thread_id": wf_id}},
        )

        state_status = str(final_state["status"])
        result_status = "pass" if state_status == "ready" else state_status
        reviews = int(final_state.get("reviews", 0))
        findings = list(final_state.get("findings", []))
        questions = list(final_state.get("questions", []))
        commit = str(final_state.get("commit", ""))
        summary = str(final_state.get("summary", ""))
        sources = list(final_state.get("sources", []))
        verified_commit = (
            str(final_state.get("verified_commit", "")) if result_status == "pass" else ""
        )

        if params.source and sources:
            # One writer per feature (own map file): the files the nodes used refresh recency.
            await workflow.execute_activity(
                "v2_update_feature_source_map",
                FeatureSourceMapInput(
                    project=params.project,
                    feature=params.feature,
                    source=dict(params.source),
                    used_paths=sources,
                    updated_by=f"{wf_id}:feature",
                ),
                start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
                retry_policy=SHORT_ACTIVITY_RETRY,
            )

        await feature_notify(
            final_state,
            "feature_done",
            round_num=reviews,
            phase="end",
            status=result_status,
            verdict="pass" if result_status == "pass" else "fail",
            summary=summary,
            extra={
                "findings": len(findings),
                "questions": len(questions),
                "commit": commit[:7],
            },
        )

        return {
            "feature": params.feature,
            "status": state_status,
            "result": result_status,
            "reviews": reviews,
            "findings": findings,
            "questions": questions,
            "branch": params.branch,
            "worktree": params.worktree,
            "commit": commit,
            "workflow_id": wf_id,
            "summary": summary,
            "results_dir": str(final_state.get("results_dir", "")),
            "verified_commit": verified_commit,
            "detail_ran": bool(final_state.get("detail_ran", False)),
            "detail_summary": str(final_state.get("detail_summary", "")),
            "findings_status": list(final_state.get("findings_status", [])),
            "outline_proposals": list(final_state.get("outline_proposals", [])),
            "adjustments": dict(final_state.get("adjustment_status", {})),
            "adjustment_reasons": dict(final_state.get("adjustment_reasons", {})),
            "review_modes": list(final_state.get("review_modes", [])),
            "sources": sources,
            "evidence_requests": list(final_state.get("evidence_requests", [])),
        }


@workflow.defn
class SpecCycleWorkflow:
    """Prepare and run bounded feature children, selectively merge, review and gate."""

    @workflow.run
    async def run(self, params: SpecCycleInput) -> dict[str, Any]:
        if type(params.cycle) is not int or params.cycle < 1:
            raise ApplicationError("cycle must be a positive integer", non_retryable=True)
        input_scope = _require_scope_dict(params.scope)

        wf_id = workflow.info().workflow_id
        cycle = params.cycle
        review_budget = params.review_budget if params.review_budget > 0 else 5
        if workflow.patched("spec-cycle-max-parallel-4"):
            requested_parallel = (
                params.max_parallel if params.max_parallel > 0 else SPEC_CYCLE_MAX_PARALLEL
            )
            max_parallel = min(requested_parallel, SPEC_CYCLE_MAX_PARALLEL)
        else:
            max_parallel = params.max_parallel if params.max_parallel > 0 else 8
        cycle_budget = params.cycle_budget if params.cycle_budget > 0 else 3
        issue_cap = params.issue_cap if params.issue_cap > 0 else 10

        # 0. Prepare cycle context (index, prior cycles, carried findings, base commit).
        prep = await workflow.execute_activity(
            "v2_prepare_cycle",
            PrepareCycleInput(
                worktree=params.worktree,
                project=params.project,
                cycle=cycle,
                outline_approval=params.outline_approval,
                adjustments=list(params.adjustments),
                features=list(params.features),
                source=params.source,
                scope=dict(input_scope),
            ),
            start_to_close_timeout=MERGE_ACTIVITY_TIMEOUT,
            retry_policy=PREPARE_ACTIVITY_RETRY,
        )
        base_commit = str(prep["base_commit"])
        all_features = list(prep["all_features"])
        outline_approved = bool(prep["outline_approved"])
        prior_passed_set = set(prep["valid_passed_features"])
        detail_scope: list[str] = prep["detail_scope"]
        detail_reasons = prep["detail_reasons"]
        affected_features: list[str] = prep["verify_scope"]
        source = prep["source"]
        scope = _require_scope_dict(prep.get("scope"))
        if input_scope and not scope:
            raise ApplicationError(
                "Scoped cycle preparation returned empty scope", non_retryable=True
            )
        scoped = bool(scope)
        is_micro = scoped and scope.get("mode") == "micro"
        if scoped:
            declared_writes, declared_targets = _declared_scope_targets(scope)
            if not declared_targets:
                raise ApplicationError(
                    "Scoped cycle declares no valid feature targets", non_retryable=True
                )
            if any(fid not in declared_targets for fid in affected_features) or any(
                fid not in declared_writes for fid in detail_scope
            ):
                raise ApplicationError(
                    "Prepared cycle targets widen beyond declared scope", non_retryable=True
                )
        pins = prep["pins"]
        adjustments: list[str] = prep["adjustments"]
        carried_findings = prep["carried_findings"]

        # Detail exists only inside the selected feature children, never on the integration branch.
        feature_records: dict[str, dict[str, Any]] = {}
        merged_features: list[str] = []
        merge_conflicts: dict[str, list[str]] = {}
        all_questions: list[dict[str, Any]] = []
        outline_proposals: list[str] = []
        findings_status: dict[str, list[dict[str, str]]] = {}

        await emit_v2_notify(
            workflow_id=wf_id,
            project=params.project,
            node="feature_start",
            round_num=cycle,
            phase="end",
            step=1,
            steps=5,
            thread="",
            status="running" if detail_scope else "skipped",
            facts={"cycle": cycle, "features_run": len(affected_features)},
        )

        if affected_features:
            # Create/reconcile task worktrees sequentially to avoid git worktree lock races.
            feature_worktrees: dict[str, dict[str, Any]] = {}
            for fid in affected_features:
                feature_worktrees[fid] = await workflow.execute_activity(
                    "v2_ensure_feature_worktree",
                    EnsureFeatureWorktreeInput(
                        specs_repo=params.specs_repo,
                        project=params.project,
                        feature=fid,
                        cycle=cycle,
                        base_commit=base_commit,
                    ),
                    start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
                    retry_policy=SHORT_ACTIVITY_RETRY,
                )

            # Fan out child SpecFeatureWorkflows bounded by max_parallel.
            pending = list(affected_features)
            running: dict[str, asyncio.Task[dict[str, Any]]] = {}
            feature_outputs: dict[str, dict[str, Any]] = {}

            async def _run_feature_child(fid: str) -> dict[str, Any]:
                wt_info = feature_worktrees[fid]
                child_id = f"{wf_id}-f-{fid}"
                fid_carried = [
                    item
                    for item in carried_findings
                    if (
                        str(item.get("feature")) == fid
                        if scoped
                        else (not item.get("feature") or str(item.get("feature")) == fid)
                    )
                ]
                run_detail = (fid in detail_scope) if scoped else (fid in detail_reasons)
                child_scope = _project_child_scope(scope, fid) if scoped else {}
                child_review_budget = 1 if is_micro else review_budget
                handle = await workflow.start_child_workflow(
                    "SpecFeatureWorkflow",
                    SpecFeatureInput(
                        project=params.project,
                        feature=fid,
                        cycle=cycle,
                        worktree=str(wt_info["worktree"]),
                        branch=str(wt_info["branch"]),
                        base_commit=base_commit,
                        carried_findings=fid_carried,
                        review_budget=child_review_budget,
                        issue_cap=issue_cap,
                        run_detail=run_detail,
                        detail_reasons=detail_reasons.get(fid, []),
                        first_detail=False if scoped else (run_detail and not prep["detail_done_before"]),
                        adjustments=adjustments if run_detail else [],
                        decisions=prep["feature_decisions"][fid],
                        review_baseline=prep["review_baselines"].get(fid, ""),
                        outline_approval=params.outline_approval,
                        source=source,
                        evidence=prep["evidence"][fid],
                        scope=child_scope,
                    ),
                    id=child_id,
                    result_type=dict,
                    task_queue=workflow.info().task_queue,
                )
                return await handle

            while pending or running:
                while pending and len(running) < max_parallel:
                    fid = pending.pop(0)
                    running[fid] = asyncio.create_task(_run_feature_child(fid))
                if not running:
                    break
                done_futs, _ = await workflow.wait(
                    list(running.values()),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                completed_fids = [
                    fid
                    for fid in affected_features
                    if fid in running and running[fid] in done_futs
                ]
                for fid in completed_fids:
                    fut = running.pop(fid)
                    feature_outputs[fid] = fut.result()

            # Build per-feature records and collect questions in deterministic index order.
            passed_candidates: list[dict[str, str]] = []
            for fid in affected_features:
                out = feature_outputs[fid]
                result = out["result"]
                questions = out["questions"]
                proposals = out["outline_proposals"]
                if proposals:
                    result = "outline_proposal"
                elif any(q["blocking"] for q in questions):
                    result = "needs_human"
                branch = feature_worktrees[fid]["branch"]
                feature_records[fid] = {
                    "result": result,
                    "reviews": out["reviews"],
                    "findings": out["findings"],
                    "branch": branch,
                    "commit": out["commit"],
                    "workflow_id": out["workflow_id"],
                    "detail_ran": out["detail_ran"],
                    "verified_commit": out["verified_commit"],
                    "basis": "",
                    "review_modes": out["review_modes"],
                    "adjustments": out["adjustments"],
                    "evidence_requests": out["evidence_requests"],
                }
                if out["findings_status"]:
                    findings_status[fid] = out["findings_status"]
                all_questions.extend(questions)
                outline_proposals.extend(proposals)
                if result == "pass":
                    passed_candidates.append({
                        "feature": fid, "branch": branch, "verified_commit": out["verified_commit"],
                    })

            exhausted_count = sum(
                1 for rec in feature_records.values() if rec["result"] == "budget_exhausted"
            )

            # 4. Selective merge: merge passed features only.
            await emit_v2_notify(
                workflow_id=wf_id,
                project=params.project,
                node="merge",
                round_num=cycle,
                phase="start",
                step=2,
                steps=5,
                thread="",
                facts={
                    "cycle": cycle,
                    "features_passed": len(passed_candidates),
                    "features_exhausted": exhausted_count,
                },
            )
            merge_res = await workflow.execute_activity(
                "v2_merge_passed_features",
                MergePassedFeaturesInput(
                    worktree=params.worktree,
                    project=params.project,
                    cycle=cycle,
                    candidates=passed_candidates,
                    base_commit=base_commit,
                    decisions=prep["decision_blobs"],
                    source_commit=source.get("commit", ""),
                    evidence=prep["evidence"],
                ),
                start_to_close_timeout=MERGE_ACTIVITY_TIMEOUT,
                retry_policy=SHORT_ACTIVITY_RETRY,
            )
            merged_features = list(merge_res.get("merged", []))
            merge_conflicts = dict(merge_res.get("conflicts", {}))
            for fid, basis in merge_res["bases"].items():
                feature_records[fid]["basis"] = basis

            for fid, conflicted_files in merge_conflicts.items():
                if fid in feature_records:
                    feature_records[fid]["result"] = "conflict"
                    feature_records[fid]["findings"] = [
                        *feature_records[fid]["findings"],
                        {
                            "severity": "high",
                            "requirement": fid,
                            "text": (
                                f"Merge conflict integrating {fid}: "
                                f"{', '.join(conflicted_files) or 'conflicting changes'}"
                            ),
                        },
                    ]

            await emit_v2_notify(
                workflow_id=wf_id,
                project=params.project,
                node="merge",
                round_num=cycle,
                phase="end",
                step=2,
                steps=5,
                thread="",
                status="conflict" if merge_conflicts else "pass",
                verdict="fail" if merge_conflicts else "pass",
                facts={
                    "cycle": cycle,
                    "merged": len(merged_features),
                    "conflicts": len(merge_conflicts),
                    "features_passed": len(merged_features),
                    "features_exhausted": exhausted_count,
                },
            )

        # Serialize returned questions to questions/Q-<n>.md BEFORE gating.
        written_question_ids: list[str] = []
        new_blocking_written = False
        if all_questions:
            q_res = await workflow.execute_activity(
                "v2_write_questions",
                WriteQuestionsInput(
                    worktree=params.worktree,
                    project=params.project,
                    questions=all_questions,
                ),
                start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
                retry_policy=SHORT_ACTIVITY_RETRY,
            )
            written_question_ids = list(q_res.get("question_ids", []))
            new_blocking_written = bool(q_res.get("has_blocking"))

        merged_set = set(merged_features)
        all_targets_merged = all(
            fid in merged_set and feature_records.get(fid, {}).get("result") == "pass"
            for fid in affected_features
        )
        partial_detail_scope = scoped and set(detail_scope) != set(all_features)
        adjustments_status: dict[str, dict[str, Any]] = {}
        for did in adjustments:
            statuses = {
                fid: feature_records[fid]["adjustments"].get(did, "not_applied")
                for fid in detail_scope
            }
            applied = bool(statuses) and all(
                status in ("applied", "not_needed") and fid in merged_set and feature_records[fid]["detail_ran"]
                for fid, status in statuses.items()
            )
            if scoped:
                applied = applied and all_targets_merged
                if partial_detail_scope:
                    # Do not falsely mark an adjustment applied when a partial scope only reported not_needed.
                    applied = applied and any(status == "applied" for status in statuses.values())
            adjustments_status[did] = {"status": "applied" if applied else "queued", "features": statuses}
        applied_adjustments = [did for did, state in adjustments_status.items() if state["status"] == "applied"]

        # Effective per-feature results across the whole project for readiness gate.
        effective_feature_results: dict[str, str] = {}
        for fid in all_features:
            if fid in feature_records:
                effective_feature_results[fid] = str(feature_records[fid]["result"])
            elif fid in prior_passed_set:
                effective_feature_results[fid] = "pass"
            else:
                effective_feature_results[fid] = "not_run"

        all_features_passed = bool(all_features) and all(
            effective_feature_results.get(fid) == "pass" for fid in all_features
        )
        feature_has_outline_proposal = bool(outline_proposals) or any(
            rec["result"] == "outline_proposal" for rec in feature_records.values()
        )
        has_blocking_question = (
            bool(prep["existing_open_blocking_questions"])
            or new_blocking_written
            or any(q["blocking"] for q in all_questions)
            or any(rec["result"] == "needs_human" for rec in feature_records.values())
        )
        feature_open_high_issues = sum(
            1
            for rec in feature_records.values()
            if rec["result"] != "pass"
            for f in rec.get("findings", [])
            if f.get("severity") == "high"
        )

        # Integrated review examines exactly the merged tree and the pinned owner records.
        # In scoped runs, skip the provider when convergence is already impossible (missing pass,
        # blocking question, outline proposal, unapproved outline, or unapplied adjustment).
        snapshot = await workflow.execute_activity(
            "compute_spec_snapshot",
            SpecSnapshotInput(worktree=params.worktree, project=params.project),
            start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
            retry_policy=SHORT_ACTIVITY_RETRY,
        )
        snapshot_digest = snapshot["digest"]
        post_merge_commit = snapshot["commit"]
        skip_integrated = scoped and (
            not all_features_passed
            or feature_has_outline_proposal
            or has_blocking_question
            or not outline_approved
            or feature_open_high_issues > 0
            or len(applied_adjustments) != len(adjustments)
        )
        if skip_integrated:
            integrated = {
                "verdict": "skipped",
                "digest": snapshot_digest,
                "findings": [],
                "pins": pins,
            }
            integrated_summary = "필수 기능 통과가 부족하거나 중단 사유가 있어 통합 검토를 생략했습니다."
        else:
            review_res = await workflow.execute_activity(
                "v2_integrated_review",
                IntegratedReviewActivityInput(
                    workflow_id=wf_id,
                    project=params.project,
                    worktree=params.worktree,
                    cycle=cycle,
                    digest=snapshot_digest,
                    commit=post_merge_commit,
                    feature_summary=feature_records,
                    merged=merged_features,
                    pins=pins,
                    source=source,
                    scope=dict(scope),
                ),
                **SPEC_PROVIDER_ACTIVITY_ARGS,
            )
            integrated = {key: review_res[key] for key in ("verdict", "digest", "findings", "pins")}
            integrated_summary = review_res["summary"]
        await emit_v2_notify(
            workflow_id=wf_id,
            project=params.project,
            node="integrated_review",
            round_num=cycle,
            phase="end",
            step=3,
            steps=5,
            thread="",
            status="running",
            verdict=integrated["verdict"],
            summary=integrated_summary,
            detail=integrated_summary,
            facts={"cycle": cycle, "findings": len(integrated["findings"]),
                   "digest": snapshot_digest.removeprefix("sha256:")[:12]},
        )

        open_high_issues = feature_open_high_issues + sum(
            1 for f in integrated["findings"] if f.get("severity") == "high"
        )

        # 6. Readiness gate (5 conditions via gate.check_v2).
        await emit_v2_notify(
            workflow_id=wf_id,
            project=params.project,
            node="readiness_gate",
            round_num=cycle,
            phase="start",
            step=4,
            steps=5,
            thread="",
            facts={"cycle": cycle},
        )
        gate_integrated_arg = {"verdict": integrated["verdict"], "digest": integrated["digest"]}
        gate_res = await workflow.execute_activity(
            "v2_readiness_gate",
            ReadinessGateV2Input(
                worktree=params.worktree,
                project=params.project,
                integrated=gate_integrated_arg,
                feature_results=effective_feature_results,
                open_high_issues=open_high_issues,
                outline_approved=outline_approved,
            ),
            start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
            retry_policy=SHORT_ACTIVITY_RETRY,
        )
        gate_ready = bool(gate_res.get("ready"))
        gate_failures = list(gate_res.get("failures", []))
        gate_digest = str(gate_res.get("digest") or snapshot_digest)

        await emit_v2_notify(
            workflow_id=wf_id,
            project=params.project,
            node="readiness_gate",
            round_num=cycle,
            phase="end",
            step=4,
            steps=5,
            thread="",
            status="ready" if gate_ready else "running",
            verdict="pass" if gate_ready else "fail",
            facts={
                "cycle": cycle,
                "failures": len(gate_failures),
                "gate_failures": len(gate_failures),
            },
        )

        # 7. Continuation decision (deterministic).
        integrated_passed = (
            integrated["verdict"] == "pass"
            and bool(integrated["digest"])
            and integrated["digest"] == snapshot_digest
            and integrated["digest"] == gate_digest
        )
        has_outline_issue = feature_has_outline_proposal or any(
            item.get("level") == "outline" for item in integrated["findings"]
        )

        # Compute clean passed set & open findings symmetrically with prepare_spec_cycle.
        curr_passed_clean = {
            fid
            for fid in all_features
            if (
                (fid in feature_records and feature_records[fid]["result"] == "pass" and fid in merged_set)
                or (fid not in feature_records and fid in prior_passed_set)
            )
        }
        for finding in integrated["findings"]:
            fid = str(finding.get("feature") or "")
            if finding.get("level") == "detail" and fid in curr_passed_clean:
                curr_passed_clean.discard(fid)

        curr_open_findings = sum(
            len(rec.get("findings", []))
            for rec in feature_records.values()
            if rec["result"] != "pass"
        ) + len(integrated["findings"])

        newly_passed = curr_passed_clean - prior_passed_set
        is_no_progress = (
            cycle > 1
            and prep["has_prev_cycle"]
            and not newly_passed
            and curr_open_findings >= prep["prev_open_findings"]
        )

        converged = (
            len(applied_adjustments) == len(adjustments)
            and all_features_passed
            and integrated_passed
            and gate_ready
            and not has_outline_issue
            and not has_blocking_question
        )

        if converged:
            decision, stop_reason = "converged", ""
        elif has_outline_issue:
            decision, stop_reason = "stop", "outline"
        elif has_blocking_question:
            decision, stop_reason = "stop", "question"
        elif scoped:
            # Bounded scopes (focused and micro) never auto-continue when unready.
            decision, stop_reason = "stop", "no_progress"
        elif is_no_progress:
            decision, stop_reason = "stop", "no_progress"
        elif prep["cycles_in_budget"] >= cycle_budget:
            decision, stop_reason = "stop", "cycle_budget"
        else:
            decision, stop_reason = "continue", ""

        cycle_summary = (
            integrated_summary
            if decision == "converged" and integrated_summary
            else _default_cycle_summary(
                decision=decision,
                stop_reason=stop_reason,
                merged_count=len(merged_features),
                total_features=len(all_features),
                scoped=scoped,
            )
        )

        # 8. Cycle record (cycles/C-<n>.md), STATUS.md, commit outside spec/, cycle_done notice.
        carried_passes = {
            fid: {
                "result": "pass", "reviews": 0, "findings": [], "branch": "", "workflow_id": "",
                "commit": base_commit, "detail_ran": False, "review_modes": [], **carried,
            }
            for fid, carried in prep.get("migration_reused", {}).items()
        }
        cycle_record: dict[str, Any] = {
            "cycle": cycle,
            "workflow_id": wf_id,
            "base_commit": base_commit,
            "final_commit": post_merge_commit,
            "outline_approval": params.outline_approval,
            "inputs": {
                "carried_from": prep["carried_from"],
                "findings": carried_findings,
                "adjustments": prep["new_adjustments"],
                "carry_source_questions": prep["carry_source_questions"],
                "excluded_findings": prep["excluded_findings"],
                "answered": prep["answered"],
                **({"source": source} if source else {}),
            },
            "detail": {
                "commit": base_commit,
                "changed_features": [
                    fid for fid in all_features
                    if fid in prep["changed_features"] or (fid in merged_set and feature_records[fid]["detail_ran"])
                ],
                "outline_proposals": list(dict.fromkeys(outline_proposals)),
                "scope": detail_scope,
                "reasons": detail_reasons,
                "skipped": not detail_scope,
                "findings_status": findings_status,
            },
            "adjustments_status": adjustments_status,
            "features": {**feature_records, **carried_passes},
            "merged": merged_features,
            "integrated": integrated,
            "gate": {
                "ready": gate_ready,
                "failures": gate_failures,
            },
            "questions": written_question_ids,
            "decision": decision,
            "stop_reason": stop_reason,
            "summary": cycle_summary,
        }

        observed_at = _workflow_utc_now()
        await workflow.execute_activity(
            "v2_write_cycle_record",
            WriteCycleRecordInput(
                worktree=params.worktree,
                project=params.project,
                cycle=cycle,
                record=cycle_record,
                date=observed_at,
            ),
            start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
            retry_policy=SHORT_ACTIVITY_RETRY,
        )
        if applied_adjustments:
            await workflow.execute_activity(
                "v2_mark_directions_applied",
                MarkDirectionsInput(worktree=params.worktree, project=params.project, directions=applied_adjustments),
                start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
                retry_policy=SHORT_ACTIVITY_RETRY,
            )
        await workflow.execute_activity(
            "v2_render_status",
            RenderStatusInput(
                worktree=params.worktree,
                project=params.project,
                source_commit=post_merge_commit,
                observed_at=observed_at,
            ),
            start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
            retry_policy=SHORT_ACTIVITY_RETRY,
        )
        rec_commit = await workflow.execute_activity(
            "v2_commit_records",
            CommitV2RecordsInput(
                worktree=params.worktree,
                project=params.project,
                label="cycle-records",
                round=cycle,
            ),
            start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
            retry_policy=SHORT_ACTIVITY_RETRY,
        )
        final_commit = str(rec_commit.get("commit", post_merge_commit))

        exhausted_total = sum(
            1 for rec in feature_records.values() if rec["result"] == "budget_exhausted"
        )
        passed_total = sum(
            1 for res in effective_feature_results.values() if res == "pass"
        )

        await emit_v2_notify(
            workflow_id=wf_id,
            project=params.project,
            node="cycle_done",
            round_num=cycle,
            phase="end",
            step=5,
            steps=5,
            thread="",
            status=decision,
            verdict=str(integrated["verdict"]),
            summary=cycle_summary,
            detail=cycle_summary,
            facts={
                "cycle": cycle,
                "features_total": len(all_features),
                "features_run": len(affected_features),
                "features_passed": passed_total,
                "features_exhausted": exhausted_total,
                "merged": len(merged_features),
                "conflicts": len(merge_conflicts),
                "findings": curr_open_findings,
                "decision": decision,
                "stop_reason": stop_reason,
                "questions": len(written_question_ids),
                "commit": final_commit[:7],
            },
        )

        return {
            **cycle_record,
            "commit": final_commit,
        }
