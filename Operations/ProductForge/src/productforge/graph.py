"""LangGraph StateGraph topology and workflow-side routing for spec_round."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Callable

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from langgraph.graph import END, START, StateGraph

from productforge.models import CommitSpecInput, NotifyInput, SpecRoundState

NOTIFY_TIMEOUT = timedelta(seconds=30)
NOTIFY_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=10),
    maximum_attempts=3,
)

COMMIT_TIMEOUT = timedelta(seconds=30)
COMMIT_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=10),
    maximum_attempts=3,
)

NODE_ACTIVITY_METADATA: dict[str, Any] = {
    "execute_in": "activity",
    "start_to_close_timeout": timedelta(minutes=15),
    "heartbeat_timeout": timedelta(seconds=35),
    "retry_policy": RetryPolicy(
        initial_interval=timedelta(seconds=2),
        backoff_coefficient=2.0,
        maximum_interval=timedelta(seconds=30),
        maximum_attempts=3,
    ),
}


async def emit_notify(
    *,
    workflow_id: str,
    node: str,
    round_num: int,
    phase: str,
    status: str = "running",
    verdict: str = "",
    detail: str = "",
    project: str = "",
    links: list[str] | None = None,
    task: str = "",
    facts: dict[str, Any] | None = None,
    summary: str = "",
    budget: int = 1,
    level: int | None = None,
    step: int | None = None,
    steps: int | None = None,
    notice_node_key: str | None = None,
) -> None:
    """Invoke the standalone Temporal notify activity with deterministic notice_id."""
    # All time and node positions are workflow-side facts, safe to recompute on replay.
    progress: dict[str, Any] = {
        "round": round_num,
        "budget": budget,
        "elapsed_min": max(0, int((workflow.now() - workflow.info().start_time).total_seconds() // 60)),
    }
    if level is not None:
        progress["level"] = level
    if step is not None and steps is not None:
        progress.update(step=step, steps=steps)
    elif node != "workflow":
        nodes = (
            ("apply_change", "change_review")
            if node in ("apply_change", "change_review")
            else ("macro_review", "readiness_gate")
            if node in ("macro_review", "readiness_gate")
            else (("draft", "find_issues", "revise", "review") if round_num == 1 else ("find_issues", "revise", "review"))
        )
        progress.update(step=nodes.index(node) + 1, steps=len(nodes))
    id_node = notice_node_key or node
    notice = NotifyInput(
        notice_id=f"{workflow_id}:{id_node}:{round_num}:{phase}",
        workflow_id=workflow_id,
        node=node,
        round=round_num,
        phase=phase,
        status=status,
        verdict=verdict,
        detail=detail,
        project=project,
        links=list(links or []),
        task=task,
        facts={**dict(facts or {}), **progress},
        summary=summary,
    )
    await workflow.execute_activity(
        "notify",
        notice,
        start_to_close_timeout=NOTIFY_TIMEOUT,
        retry_policy=NOTIFY_RETRY,
    )


async def _commit_after_writer(state: SpecRoundState, node: str) -> dict[str, Any]:
    """Workflow-side helper invoking the commit_spec Activity after a writer node."""
    res = await workflow.execute_activity(
        "commit_spec",
        CommitSpecInput(
            worktree=state["worktree"],
            project=state["project"],
            node=node,
            round=state["round"],
        ),
        start_to_close_timeout=COMMIT_TIMEOUT,
        retry_policy=COMMIT_RETRY,
    )
    return {"commit": str(res.get("commit", state.get("commit", "")))}


async def commit_after_draft(state: SpecRoundState) -> dict[str, Any]:
    """Commit <project>/spec changes produced by draft."""
    return await _commit_after_writer(state, "draft")


async def commit_after_revise(state: SpecRoundState) -> dict[str, Any]:
    """Commit <project>/spec changes produced by revise."""
    return await _commit_after_writer(state, "revise")


async def after_draft(state: SpecRoundState) -> str:
    """Deterministic workflow-side routing after draft + commit."""
    wf_id = state["workflow_id"]
    round_num = state["round"]
    project = state["project"]
    await emit_notify(
        workflow_id=wf_id,
        project=project,
        task=state["task"],
        budget=state["budget"],
        level=state.get("level", 2),
        node="draft",
        round_num=round_num,
        phase="end",
        status="needs_human" if state.get("needs_human") else "running",
        detail=state.get("summary", ""),
        summary=state.get("summary", ""),
    )
    if state.get("needs_human"):
        return "finalize"
    await emit_notify(
        workflow_id=wf_id,
        project=project,
        task=state["task"],
        budget=state["budget"],
        level=state.get("level", 2),
        node="find_issues",
        round_num=round_num,
        phase="start",
    )
    return "find_issues"


async def after_find_issues(state: SpecRoundState) -> str:
    """Deterministic workflow-side routing after find_issues."""
    wf_id = state["workflow_id"]
    round_num = state["round"]
    project = state["project"]
    await emit_notify(
        workflow_id=wf_id,
        project=project,
        task=state["task"],
        budget=state["budget"],
        level=state.get("level", 2),
        node="find_issues",
        round_num=round_num,
        phase="end",
        status="needs_human" if state.get("needs_human") else "running",
        facts={"open_high_issues": int(state.get("open_high_issues", 0))},
        summary=state.get("summary", ""),
        detail=f"issues={len(state.get('issues', []))} high={state.get('open_high_issues', 0)}",
    )
    if state.get("needs_human"):
        return "finalize"
    await emit_notify(
        workflow_id=wf_id,
        project=project,
        task=state["task"],
        budget=state["budget"],
        level=state.get("level", 2),
        node="revise",
        round_num=round_num,
        phase="start",
    )
    return "revise"


async def after_revise(state: SpecRoundState) -> str:
    """Deterministic workflow-side routing after revise + commit."""
    wf_id = state["workflow_id"]
    round_num = state["round"]
    project = state["project"]
    await emit_notify(
        workflow_id=wf_id,
        project=project,
        task=state["task"],
        budget=state["budget"],
        level=state.get("level", 2),
        node="revise",
        round_num=round_num,
        phase="end",
        status="needs_human" if state.get("needs_human") else "running",
        detail=state.get("summary", ""),
        summary=state.get("summary", ""),
    )
    if state.get("needs_human"):
        return "finalize"
    await emit_notify(
        workflow_id=wf_id,
        project=project,
        task=state["task"],
        budget=state["budget"],
        level=state.get("level", 2),
        node="review",
        round_num=round_num,
        phase="start",
    )
    return "review"


async def after_review(state: SpecRoundState) -> str:
    """Deterministic workflow-side conditional edge after review."""
    wf_id = state["workflow_id"]
    round_num = state["round"]
    project = state["project"]
    verdict = state.get("verdict", "")
    needs_human = bool(state.get("needs_human"))
    budget = state["budget"]

    if needs_human:
        next_status = "needs_human"
        target = "finalize"
    elif verdict == "pass":
        next_status = "ready"
        target = "finalize"
    elif round_num < budget:
        next_status = "running"
        target = "next_round"
    else:
        next_status = "budget_exhausted"
        target = "finalize"

    await emit_notify(
        workflow_id=wf_id,
        project=project,
        task=state["task"],
        budget=state["budget"],
        level=state.get("level", 2),
        node="review",
        round_num=round_num,
        phase="end",
        status=next_status,
        verdict=verdict,
        detail=state.get("summary", ""),
        summary=state.get("summary", ""),
    )
    if target == "next_round":
        await emit_notify(
            workflow_id=wf_id,
            project=project,
            task=state["task"],
            budget=state["budget"],
            level=state.get("level", 2),
            node="find_issues",
            round_num=round_num + 1,
            phase="start",
        )
    return target


async def route_next_round(state: SpecRoundState) -> dict[str, Any]:
    """Deterministic workflow-side round counter increment."""
    return {
        "round": state["round"] + 1,
        "status": "running",
    }


async def route_finalize(state: SpecRoundState) -> dict[str, Any]:
    """Deterministic workflow-side terminal status assignment."""
    if state.get("needs_human"):
        status = "needs_human"
    elif state.get("verdict") == "pass":
        status = "ready"
    else:
        status = "budget_exhausted"
    return {"status": status}


def build_spec_round_graph(
    *,
    draft_fn: Callable[..., Any] | None = None,
    find_issues_fn: Callable[..., Any] | None = None,
    revise_fn: Callable[..., Any] | None = None,
    review_fn: Callable[..., Any] | None = None,
    activity_metadata: dict[str, Any] | None = None,
) -> StateGraph[SpecRoundState, Any, Any, Any]:
    """Build the spec_round LangGraph StateGraph.

    Provider nodes execute as Temporal Activities (`execute_in: "activity"`) with
    Temporal RetryPolicy and 35s heartbeat_timeout in metadata (no LangGraph retry_policy).
    Commit invocation and all routing/state transitions run deterministically in the Workflow.
    """
    if (
        draft_fn is None
        or find_issues_fn is None
        or revise_fn is None
        or review_fn is None
    ):
        from productforge.activities import (
            draft_node,
            find_issues_node,
            review_node,
            revise_node,
        )

        draft_fn = draft_fn or draft_node
        find_issues_fn = find_issues_fn or find_issues_node
        revise_fn = revise_fn or revise_node
        review_fn = review_fn or review_node

    node_meta = dict(activity_metadata or NODE_ACTIVITY_METADATA)
    node_meta["execute_in"] = "activity"

    g: StateGraph[SpecRoundState, Any, Any, Any] = StateGraph(SpecRoundState)
    g.add_node("draft", draft_fn, metadata=dict(node_meta))
    g.add_node("commit_draft", commit_after_draft, metadata={"execute_in": "workflow"})
    g.add_node("find_issues", find_issues_fn, metadata=dict(node_meta))
    g.add_node("revise", revise_fn, metadata=dict(node_meta))
    g.add_node("commit_revise", commit_after_revise, metadata={"execute_in": "workflow"})
    g.add_node("review", review_fn, metadata=dict(node_meta))
    g.add_node("next_round", route_next_round, metadata={"execute_in": "workflow"})
    g.add_node("finalize", route_finalize, metadata={"execute_in": "workflow"})

    g.add_edge(START, "draft")
    g.add_edge("draft", "commit_draft")
    g.add_conditional_edges(
        "commit_draft",
        after_draft,
        {"find_issues": "find_issues", "finalize": "finalize"},
    )
    g.add_conditional_edges(
        "find_issues",
        after_find_issues,
        {"revise": "revise", "finalize": "finalize"},
    )
    g.add_edge("revise", "commit_revise")
    g.add_conditional_edges(
        "commit_revise",
        after_revise,
        {"review": "review", "finalize": "finalize"},
    )
    g.add_conditional_edges(
        "review",
        after_review,
        {"next_round": "next_round", "finalize": "finalize"},
    )
    g.add_edge("next_round", "find_issues")
    g.add_edge("finalize", END)
    return g
