"""Internal Temporal child for ProductForge feature verification."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError, is_cancelled_exception

with workflow.unsafe.imports_passed_through():
    from langgraph.checkpoint.memory import InMemorySaver
    from temporalio.langgraph import graph

from productforge.integration_plan import INTERRUPTED, PREREQUISITE_FAILED, USAGE_LIMITED
from productforge.models import SPEC_FEATURE_GRAPH_NAME, SpecFeatureInput, SpecFeatureState
from productforge.spec_feature_graph import FeatureSourceMapInput, feature_notify, feature_start_notice_node
from productforge.work_method import PROVIDER_LIMIT

SHORT_ACTIVITY_TIMEOUT = timedelta(seconds=30)
PANE_CLOSE_TIMEOUT = timedelta(minutes=2)
SHORT_ACTIVITY_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=10),
    maximum_attempts=3,
)

def _require_scope_dict(raw: Any) -> dict[str, Any]:
    """Fail closed on non-mapping scope input so malformed scope never widens routing."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ApplicationError("scope must be a dict", non_retryable=True)
    return dict(raw)


@workflow.defn
class SpecFeatureWorkflow:
    """Child workflow executing the registered `spec_feature` graph for one feature.

    Runs the isolated loop on the child's own feature branch: `[detail]` -> `find_fix` ->
    `review` -> `fix` ... and returns the exact commit a passing review examined.
    """

    @workflow.run
    async def run(self, params: SpecFeatureInput) -> dict[str, Any]:
        scope = _require_scope_dict(params.scope)
        if not params.role_bindings:
            raise ApplicationError("Feature Work needs admitted role bindings", non_retryable=True)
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
            "terms_commit": params.terms_commit,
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
            "role_bindings": params.role_bindings,
        }
        if scope:
            initial_state["scope"] = dict(scope)

        for field in ("review_only", "goal", "slice_rows", "directions", "directives", "references", "contract_references",
                      "graph_contract_references", "blocked_by", "defines", "defined_elsewhere", "same_cause", "feature_dir", "started_from"):
            if value := getattr(params, field):
                initial_state[field] = value

        if params.blocked_by:
            # The parent has already recorded/gated the feature assignment. Do not launch any
            # provider, or execute anything in the feature worktree, for an unmet prerequisite.
            final_state = dict(initial_state, status=PREREQUISITE_FAILED, findings=list(params.carried_findings),
                               summary="선행 기능이 통과하지 못해 이 기능은 실행하지 않았습니다: " + ", ".join(params.blocked_by))
        else:
            start_node = feature_start_notice_node(initial_state)
            await feature_notify(initial_state, start_node, round_num=1, phase="start", review=int(start_node == "review"))

            # LangGraph in-memory checkpointer only; Temporal owns durability.
            compiled = graph(SPEC_FEATURE_GRAPH_NAME).compile(checkpointer=InMemorySaver())
            config = {"configurable": {"thread_id": wf_id}}
            try:
                final_state = await compiled.ainvoke(initial_state, config=config)
            except ActivityError as error:
                if is_cancelled_exception(error):
                    raise
                kind, detail = error.cause.type if isinstance(error.cause, ApplicationError) else "", ""
                if kind == PROVIDER_LIMIT:
                    status, reason = USAGE_LIMITED, "제공자 사용량 한도가 제때 풀리지 않아"
                else:
                    # The loop writes only its own task branch. Once its panes are gone, the feature is lost, not the Cycle.
                    workflow.logger.warning("Feature %s ended without a known outcome: %s", params.feature, error.cause)
                    await workflow.execute_activity("v2_close_feature_panes", wf_id, start_to_close_timeout=PANE_CLOSE_TIMEOUT,
                                                    retry_policy=SHORT_ACTIVITY_RETRY)
                    status, reason = INTERRUPTED, ("제공자 연결이 돌아오지 않아" if kind == "ProviderConnectionLost" else
                                                   "실행 결과를 확인하지 못해")
                    detail = " ".join(str(error.cause or error).split())[:200]
                # Keep what earlier nodes committed and reported, so the Cycle can merge and record the other features.
                final_state = dict((await compiled.aget_state(config)).values, status=status, verified_commit="",
                                   summary=f"{reason} 이 기능을 끝내지 못했습니다." + (f" 오류: {detail}" if detail else ""))
                final_state["findings"] = final_state.get("findings") or list(params.carried_findings)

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

        directives = ({item["directive"]: item["status"] for entry in final_state.get("node_log", [])
                       if entry.get("node") == "detail" for item in entry.get("adjustments", [])
                       if item["directive"] in params.directives} if params.directives else {})
        return {
            "feature": params.feature,
            **({"references": params.references} if params.references and not params.blocked_by else {}),
            **({"directive_status": directives} if directives else {}),
            **{"terms": entry["terms"] for entry in final_state.get("node_log", []) if "terms" in entry},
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
