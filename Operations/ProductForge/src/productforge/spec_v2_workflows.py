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

from productforge.graph import NODE_ACTIVITY_METADATA
from productforge.models import (
    SPEC_FEATURE_GRAPH_NAME,
    SpecCycleInput,
    SpecFeatureInput,
    SpecFeatureState,
    SpecOutlineInput,
    SpecSnapshotInput,
)
from productforge.spec_feature_graph import (
    CommitV2RecordsInput,
    CommitV2SpecInput,
    DetailActivityInput,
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

# Activity execution options for interactive provider panes (without LangGraph execute_in).
PROVIDER_ACTIVITY_ARGS: dict[str, Any] = {
    key: NODE_ACTIVITY_METADATA[key]
    for key in ("start_to_close_timeout", "heartbeat_timeout", "retry_policy")
}


def _workflow_utc_now() -> str:
    """Deterministic ISO-8601 UTC timestamp (`YYYY-MM-DDTHH:MM:SSZ`) from Temporal workflow time."""
    return workflow.now().replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _default_cycle_summary(
    *,
    decision: str,
    stop_reason: str,
    merged_count: int,
    total_features: int,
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
        return "이전 사이클 대비 진전이 없어 사이클을 중단했습니다."
    if stop_reason == "cycle_budget":
        return f"사이클 한도에 도달해 중단했습니다(전체 {total_features}개 기능 중 {merged_count}개 병합)."
    return "사이클 실행을 중단했습니다."


def _compute_affected_features(
    *,
    all_features: list[str],
    requested_features: list[str],
    changed_features: list[str],
    carried_findings: list[dict[str, Any]],
    prior_passed_features: list[str],
) -> list[str]:
    """Deterministic affected-feature selection preserving `spec/index.md` order."""
    all_set = set(all_features)
    changed_set = set(changed_features) & all_set
    carried_set = {
        str(item.get("feature", ""))
        for item in carried_findings
        if str(item.get("feature", "")) in all_set
    }
    prior_passed_set = set(prior_passed_features) & all_set
    not_yet_passed = all_set - prior_passed_set

    # A restriction narrows only the not-yet-passed set: whatever Detail changed or a
    # carried finding names is always verified.
    if requested_features:
        not_yet_passed &= set(requested_features)
    affected_set = changed_set | carried_set | not_yet_passed

    return [fid for fid in all_features if fid in affected_set]


@workflow.defn
class SpecOutlineWorkflow:
    """Writes or revises the revision 2 L0 outline with one mechanical-check corrective retry."""

    @workflow.run
    async def run(self, params: SpecOutlineInput) -> dict[str, Any]:
        if type(params.round) is not int or params.round < 1:
            raise ApplicationError("round must be a positive integer", non_retryable=True)

        wf_id = workflow.info().workflow_id
        round_num = params.round
        all_questions: list[dict[str, Any]] = []
        all_proposals: list[str] = []
        directives_applied: list[dict[str, Any]] = []
        failures: list[str] = []
        summary = ""
        commit = ""
        status = "outlined"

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
            ),
            **PROVIDER_ACTIVITY_ARGS,
        )
        summary = str(outline_res.get("summary", ""))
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
            failures = list(check_res.get("failures", []))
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
                    ),
                    **PROVIDER_ACTIVITY_ARGS,
                )
                summary = str(fix_res.get("summary", summary))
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
                    failures = list(second_check.get("failures", []))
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

        return {
            "status": status,
            "commit": final_commit,
            "failures": failures,
            "questions": written_question_ids,
            "summary": summary,
            "proposals": list(dict.fromkeys(all_proposals)),
        }


@workflow.defn
class SpecFeatureWorkflow:
    """Child workflow executing the registered `spec_feature` graph for one feature.

    Runs the isolated loop on the child's own feature branch: `[detail]` -> `find_fix` ->
    `review` -> `fix` ... and returns the exact commit a passing review examined.
    """

    @workflow.run
    async def run(self, params: SpecFeatureInput) -> dict[str, Any]:
        wf_id = workflow.info().workflow_id
        review_budget = params.review_budget if params.review_budget > 0 else 5
        issue_cap = params.issue_cap if params.issue_cap > 0 else 10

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
            # A diff review needs a valid earlier verification; a Detail in this loop, or no
            # baseline, makes the first review a full-file review.
            "diff_base": (
                params.review_baseline if params.review_baseline and not params.run_detail else ""
            ),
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

        await feature_notify(
            initial_state,
            "feature_detail" if params.run_detail else "find_fix",
            round_num=1,
            phase="start",
            review=0,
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
    """Runs one revision 2 cycle: Detail, parallel feature verification, selective merge, Opus review, gate."""

    @workflow.run
    async def run(self, params: SpecCycleInput) -> dict[str, Any]:
        if type(params.cycle) is not int or params.cycle < 1:
            raise ApplicationError("cycle must be a positive integer", non_retryable=True)

        wf_id = workflow.info().workflow_id
        cycle = params.cycle
        review_budget = params.review_budget if params.review_budget > 0 else 5
        max_parallel = params.max_parallel if params.max_parallel > 0 else 2
        cycle_budget = params.cycle_budget if params.cycle_budget > 0 else 3
        detail_batch = params.detail_batch if params.detail_batch > 0 else 8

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
            ),
            start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
            retry_policy=PREPARE_ACTIVITY_RETRY,
        )
        base_commit = str(prep["base_commit"])
        all_features = list(prep["all_features"])
        outline_approved = bool(prep["outline_approved"])
        prior_passed_features = list(prep.get("prior_passed_features", []))
        has_prev_cycle = bool(prep.get("has_prev_cycle", False))
        carried_from = str(prep.get("carried_from", ""))
        carried_findings = list(prep.get("carried_findings", []))
        prev_open_findings = int(prep.get("prev_open_findings", 0))
        cycles_in_budget = int(prep.get("cycles_in_budget", 1))
        existing_blocking = list(prep.get("existing_open_blocking_questions", []))

        # 1. Detail (sequential batches of up to detail_batch features, default 8).
        detail_scope = list(params.features) if params.features else list(all_features)
        batches = [
            detail_scope[i : i + detail_batch]
            for i in range(0, len(detail_scope), detail_batch)
        ]
        total_batches = len(batches)

        await emit_v2_notify(
            workflow_id=wf_id,
            project=params.project,
            node="detail",
            round_num=cycle,
            phase="start",
            step=1,
            steps=6,
            thread="",
            facts={"cycle": cycle, "features_total": len(all_features)},
        )

        detail_questions: list[dict[str, Any]] = []
        outline_proposals: list[str] = []
        detail_needs_human = False
        detail_summary = ""
        detail_halted = False

        for batch_index, batch_features in enumerate(batches, start=1):
            batch_set = set(batch_features)
            batch_carried = [
                item
                for item in carried_findings
                if not item.get("feature") or str(item.get("feature")) in batch_set
            ]
            d_res = await workflow.execute_activity(
                "v2_detail",
                DetailActivityInput(
                    workflow_id=wf_id,
                    project=params.project,
                    worktree=params.worktree,
                    cycle=cycle,
                    outline_approval=params.outline_approval,
                    batch_features=batch_features,
                    batch_index=batch_index,
                    total_batches=total_batches,
                    carried_findings=batch_carried,
                    adjustments=list(params.adjustments),
                ),
                **PROVIDER_ACTIVITY_ARGS,
            )
            if d_res.get("summary"):
                detail_summary = str(d_res["summary"])
            batch_questions = list(d_res.get("questions", []))
            detail_questions.extend(batch_questions)
            batch_proposals = list(d_res.get("outline_proposals", []))
            outline_proposals.extend(batch_proposals)
            batch_needs_human = bool(d_res.get("needs_human")) or any(
                bool(q.get("blocking")) for q in batch_questions
            )
            if batch_needs_human:
                detail_needs_human = True
            if batch_needs_human or batch_proposals:
                detail_halted = True
                break

        outline_proposals = list(dict.fromkeys(outline_proposals))

        detail_commit_res = await workflow.execute_activity(
            "v2_commit_spec",
            CommitV2SpecInput(
                worktree=params.worktree,
                project=params.project,
                mode="detail",
                node="detail",
                round=cycle,
                base_commit=base_commit,
                previous_cycle_commit=str(prep.get("previous_cycle_commit", "")),
            ),
            start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
            retry_policy=SHORT_ACTIVITY_RETRY,
        )
        detail_commit = str(detail_commit_res.get("commit", base_commit))
        changed_features = list(detail_commit_res.get("changed_features", []))

        if not detail_halted and params.adjustments:
            await workflow.execute_activity(
                "v2_mark_directions_applied",
                MarkDirectionsInput(
                    worktree=params.worktree,
                    project=params.project,
                    directions=list(params.adjustments),
                    status="applied",
                ),
                start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
                retry_policy=SHORT_ACTIVITY_RETRY,
            )

        await emit_v2_notify(
            workflow_id=wf_id,
            project=params.project,
            node="detail",
            round_num=cycle,
            phase="end",
            step=1,
            steps=6,
            thread="",
            status="needs_human" if detail_needs_human else "running",
            summary=detail_summary,
            detail=detail_summary,
            facts={
                "cycle": cycle,
                "features_total": len(all_features),
                "questions": len(detail_questions),
            },
        )

        # 2. Affected features (deterministic) + 3. Parallel verification + 4. Selective merge.
        affected_features: list[str] = []
        feature_records: dict[str, dict[str, Any]] = {}
        merged_features: list[str] = []
        merge_conflicts: dict[str, list[str]] = {}
        all_questions: list[dict[str, Any]] = list(detail_questions)
        post_merge_commit = detail_commit

        if not detail_halted:
            affected_features = _compute_affected_features(
                all_features=all_features,
                requested_features=list(params.features),
                changed_features=changed_features,
                carried_findings=carried_findings,
                prior_passed_features=prior_passed_features,
            )

        if affected_features:
            await emit_v2_notify(
                workflow_id=wf_id,
                project=params.project,
                node="feature_start",
                round_num=cycle,
                phase="end",
                step=2,
                steps=6,
                thread="",
                status="running",
                facts={
                    "cycle": cycle,
                    "features_total": len(all_features),
                    "features_run": len(affected_features),
                },
            )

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
                        base_commit=detail_commit,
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
                    if not item.get("feature") or str(item.get("feature")) == fid
                ]
                handle = await workflow.start_child_workflow(
                    SpecFeatureWorkflow.run,
                    SpecFeatureInput(
                        project=params.project,
                        feature=fid,
                        cycle=cycle,
                        worktree=str(wt_info["worktree"]),
                        branch=str(wt_info["branch"]),
                        base_commit=detail_commit,
                        carried_findings=fid_carried,
                        review_budget=review_budget,
                    ),
                    id=child_id,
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
                raw_res = str(out.get("result") or out.get("status") or "budget_exhausted")
                norm_res = "pass" if raw_res == "ready" else raw_res
                feature_records[fid] = {
                    "result": norm_res,
                    "reviews": int(out.get("reviews", 0)),
                    "findings": list(out.get("findings", [])),
                    "branch": str(out.get("branch", feature_worktrees[fid]["branch"])),
                    "commit": str(out.get("commit", detail_commit)),
                    "workflow_id": str(out.get("workflow_id", f"{wf_id}-f-{fid}")),
                }
                all_questions.extend(list(out.get("questions", [])))
                if norm_res == "pass":
                    passed_candidates.append(
                        {"feature": fid, "branch": feature_records[fid]["branch"]}
                    )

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
                step=3,
                steps=6,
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
                ),
                start_to_close_timeout=MERGE_ACTIVITY_TIMEOUT,
                retry_policy=SHORT_ACTIVITY_RETRY,
            )
            merged_features = list(merge_res.get("merged", []))
            merge_conflicts = dict(merge_res.get("conflicts", {}))
            post_merge_commit = str(merge_res.get("commit", detail_commit))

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
                step=3,
                steps=6,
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

        # 5. Integrated review (Opus 5.5 high) at exact spec/ digest (skipped if Detail halted).
        integrated: dict[str, Any] = {"verdict": "skipped", "digest": "", "findings": []}
        integrated_summary = ""
        snapshot_digest = ""

        if not detail_halted:
            snapshot = await workflow.execute_activity(
                "compute_spec_snapshot",
                SpecSnapshotInput(worktree=params.worktree, project=params.project),
                start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
                retry_policy=SHORT_ACTIVITY_RETRY,
            )
            snapshot_digest = str(snapshot["digest"])
            snapshot_commit = str(snapshot["commit"])
            post_merge_commit = snapshot_commit
            short_digest = snapshot_digest.removeprefix("sha256:")[:12]

            await emit_v2_notify(
                workflow_id=wf_id,
                project=params.project,
                node="integrated_review",
                round_num=cycle,
                phase="start",
                step=4,
                steps=6,
                thread="",
                facts={"cycle": cycle, "digest": short_digest},
            )
            int_res = await workflow.execute_activity(
                "v2_integrated_review",
                IntegratedReviewActivityInput(
                    workflow_id=wf_id,
                    project=params.project,
                    worktree=params.worktree,
                    cycle=cycle,
                    digest=snapshot_digest,
                    commit=snapshot_commit,
                    feature_summary=feature_records,
                    merged=merged_features,
                ),
                **PROVIDER_ACTIVITY_ARGS,
            )
            integrated = {
                "verdict": str(int_res["verdict"]),
                "digest": str(int_res["digest"]),
                "findings": list(int_res.get("findings", [])),
            }
            integrated_summary = str(int_res.get("summary", ""))
            await emit_v2_notify(
                workflow_id=wf_id,
                project=params.project,
                node="integrated_review",
                round_num=cycle,
                phase="end",
                step=4,
                steps=6,
                thread="",
                status="running",
                verdict=integrated["verdict"],
                summary=integrated_summary,
                detail=integrated_summary,
                facts={
                    "cycle": cycle,
                    "findings": len(integrated["findings"]),
                    "digest": short_digest,
                },
            )

        # Effective per-feature results across the whole project for readiness gate.
        # A Detail edit that this cycle did not verify (Detail halted) is not a pass.
        prior_passed_set = set(prior_passed_features) - (set(changed_features) - set(feature_records))
        merged_set = set(merged_features)
        effective_feature_results: dict[str, str] = {}
        for fid in all_features:
            if fid in feature_records:
                effective_feature_results[fid] = str(feature_records[fid]["result"])
            elif fid in prior_passed_set:
                effective_feature_results[fid] = "pass"
            else:
                effective_feature_results[fid] = "not_run"

        open_high_issues = sum(
            1
            for rec in feature_records.values()
            if rec["result"] != "pass"
            for f in rec.get("findings", [])
            if f.get("severity") == "high"
        ) + sum(
            1 for f in integrated["findings"] if f.get("severity") == "high"
        )

        # 6. Readiness gate (5 conditions via gate.check_v2).
        await emit_v2_notify(
            workflow_id=wf_id,
            project=params.project,
            node="readiness_gate",
            round_num=cycle,
            phase="start",
            step=5,
            steps=6,
            thread="",
            facts={"cycle": cycle},
        )
        gate_integrated_arg = (
            {"verdict": integrated["verdict"], "digest": integrated["digest"]}
            if integrated["verdict"] != "skipped"
            else None
        )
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
            step=5,
            steps=6,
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
        all_features_passed = bool(all_features) and all(
            effective_feature_results.get(fid) == "pass" for fid in all_features
        )
        integrated_passed = (
            integrated["verdict"] == "pass"
            and bool(integrated["digest"])
            and integrated["digest"] == snapshot_digest
            and integrated["digest"] == gate_digest
        )
        has_outline_issue = bool(outline_proposals) or any(
            item.get("level") == "outline" for item in integrated["findings"]
        )
        has_blocking_question = (
            bool(existing_blocking)
            or new_blocking_written
            or any(bool(q.get("blocking")) for q in all_questions)
            or detail_needs_human
            or any(rec["result"] == "needs_human" for rec in feature_records.values())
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
            and has_prev_cycle
            and not newly_passed
            and curr_open_findings >= prev_open_findings
        )

        converged = (
            all_features_passed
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
        elif is_no_progress:
            decision, stop_reason = "stop", "no_progress"
        elif cycles_in_budget >= cycle_budget:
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
            )
        )

        # 8. Cycle record (cycles/C-<n>.md), STATUS.md, commit outside spec/, cycle_done notice.
        cycle_record: dict[str, Any] = {
            "cycle": cycle,
            "workflow_id": wf_id,
            "base_commit": base_commit,
            "final_commit": post_merge_commit,
            "outline_approval": params.outline_approval,
            "inputs": {
                "carried_from": carried_from,
                "findings": carried_findings,
                "adjustments": [] if detail_halted else list(params.adjustments),
            },
            "detail": {
                "commit": detail_commit,
                "changed_features": changed_features,
                "outline_proposals": outline_proposals,
            },
            "features": feature_records,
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
            step=6,
            steps=6,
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
