"""Temporal Workflow definitions for ProductForge revision 2 SPEC workflows."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

with workflow.unsafe.imports_passed_through():
    from langgraph.checkpoint.memory import InMemorySaver
    from temporalio.langgraph import graph

from productforge.graph import SPEC_PROVIDER_ACTIVITY_ARGS
from productforge.models import (
    SPEC_FEATURE_GRAPH_NAME,
    MigrateLayoutInput,
    SpecFeatureInput,
    SpecFeatureState,
    SpecOutlineInput,
)
from productforge.spec_feature_graph import (
    CommitV2RecordsInput,
    CommitV2SpecInput,
    FeatureSourceMapInput,
    MarkDirectionsInput,
    OutlineActivityInput,
    OutlineCheckInput,
    RenderStatusInput,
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
