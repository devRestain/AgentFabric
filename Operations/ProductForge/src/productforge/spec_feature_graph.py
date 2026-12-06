"""LangGraph StateGraph topology, v2 activity models, and workflow-side routing for `spec_feature`."""

from __future__ import annotations

import functools
from dataclasses import dataclass, field
from typing import Any, Callable

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from langgraph.graph import END, START, StateGraph

from productforge.graph import (
    COMMIT_RETRY,
    COMMIT_TIMEOUT,
    NODE_ACTIVITY_METADATA,
    NOTIFY_RETRY,
    NOTIFY_TIMEOUT,
)
from productforge.models import NotifyInput, SpecFeatureState


# --- Revision 2 Activity input models (pure dataclasses, workflow-sandbox-safe) ---


@dataclass
class OutlineActivityInput:
    """Activity input for running the outline writer (`spec_draft_full`)."""

    workflow_id: str
    project: str
    worktree: str
    round: int = 1
    attempt: int = 1
    directions: list[str] = field(default_factory=list)
    brief: str = ""
    prior_failures: list[str] = field(default_factory=list)
    source: dict[str, Any] = field(default_factory=dict)


@dataclass
class OutlineCheckInput:
    """Activity input for running mechanical `specs.outline_check`."""

    worktree: str
    project: str


@dataclass
class CommitV2SpecInput:
    """Activity input for committing revision 2 spec edits (`outline` or `detail`)."""

    worktree: str
    project: str
    mode: str  # "outline" | "detail"
    node: str
    round: int
    base_commit: str = ""
    previous_cycle_commit: str = ""


@dataclass
class CommitFeatureSpecInput:
    """Activity input for committing one feature file with strict single-file scope enforcement."""

    worktree: str
    project: str
    feature: str
    node: str  # "revise" | "fix"
    cycle: int
    round: int
    declared_files: list[str] = field(default_factory=list)


@dataclass
class MarkDirectionsInput:
    """Activity input for updating direction statuses via `specs.set_direction_status`."""

    worktree: str
    project: str
    directions: list[str]
    status: str = "applied"


@dataclass
class RenderStatusInput:
    """Activity input for regenerating `<project>/STATUS.md` via `status.render`."""

    worktree: str
    project: str
    source_commit: str
    observed_at: str
    pr: dict[str, Any] | None = None


@dataclass
class CommitV2RecordsInput:
    """Activity input for committing non-`spec/` records (`cycles/`, `directions/`, `questions/`, `STATUS.md`)."""

    worktree: str
    project: str
    label: str
    round: int


@dataclass
class PrepareCycleInput:
    """Activity input for reading index, prior cycles, directions, and base commit for a cycle."""

    worktree: str
    project: str
    cycle: int
    outline_approval: str
    adjustments: list[str] = field(default_factory=list)
    features: list[str] = field(default_factory=list)
    source: dict[str, Any] = field(default_factory=dict)


@dataclass
class DetailActivityInput:
    """Activity input for running one sequential batch of the Detail writer (`spec_draft_full`)."""

    workflow_id: str
    project: str
    worktree: str
    cycle: int
    outline_approval: str
    batch_features: list[str]
    batch_index: int = 1
    total_batches: int = 1
    carried_findings: list[dict[str, Any]] = field(default_factory=list)
    adjustments: list[str] = field(default_factory=list)


@dataclass
class EnsureFeatureWorktreeInput:
    """Activity input for creating or reconciling a feature Specs task worktree."""

    specs_repo: str
    project: str
    feature: str
    cycle: int
    base_commit: str


@dataclass
class MergePassedFeaturesInput:
    """Activity input for selectively merging passed feature branches into `<project>`."""

    worktree: str
    project: str
    cycle: int
    candidates: list[dict[str, str]] = field(default_factory=list)
    base_commit: str = ""
    decisions: dict[str, dict[str, str]] = field(default_factory=dict)
    source_commit: str = ""
    evidence: dict[str, list[str]] = field(default_factory=dict)


@dataclass
class WriteQuestionsInput:
    """Activity input for serializing returned questions into `questions/Q-<n>.md`."""

    worktree: str
    project: str
    questions: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class IntegratedReviewActivityInput:
    """Activity input for running the Opus integrated review (`spec_macro_review`)."""

    workflow_id: str
    project: str
    worktree: str
    cycle: int
    digest: str
    commit: str
    feature_summary: dict[str, Any] = field(default_factory=dict)
    merged: list[str] = field(default_factory=list)
    pins: dict[str, Any] = field(default_factory=dict)
    source: dict[str, Any] = field(default_factory=dict)


@dataclass
class ReadinessGateV2Input:
    """Activity input for running `gate.check_v2`."""

    worktree: str
    project: str
    integrated: dict[str, Any] | None
    feature_results: dict[str, str]
    open_high_issues: int
    outline_approved: bool


@dataclass
class WriteCycleRecordInput:
    """Activity input for rendering and writing `cycles/C-<n>.md`."""

    worktree: str
    project: str
    cycle: int
    record: dict[str, Any]
    date: str


# --- Threaded notice helper for revision 2 workflows ---


async def emit_v2_notify(
    *,
    workflow_id: str,
    node: str,
    round_num: int,
    phase: str,
    step: int,
    steps: int,
    status: str = "running",
    verdict: str = "",
    detail: str = "",
    project: str = "",
    links: list[str] | None = None,
    task: str = "",
    facts: dict[str, Any] | None = None,
    summary: str = "",
    budget: int = 1,
    thread: str = "",
    notice_node_key: str | None = None,
) -> None:
    """Invoke the standalone Temporal `notify` activity with deterministic ID and optional feature thread."""
    progress: dict[str, Any] = {
        "round": round_num,
        "budget": budget,
        "elapsed_min": max(
            0, int((workflow.now() - workflow.info().start_time).total_seconds() // 60)
        ),
        "step": step,
        "steps": steps,
    }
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
        thread=thread,
    )
    await workflow.execute_activity(
        "notify",
        notice,
        start_to_close_timeout=NOTIFY_TIMEOUT,
        retry_policy=NOTIFY_RETRY,
    )


# --- `spec_feature` workflow-side nodes and routing ---


async def _commit_feature_after_writer(
    state: SpecFeatureState,
    node: str,
    round_num: int,
) -> dict[str, Any]:
    """Workflow-side helper invoking `v2_commit_feature_spec` with single-file scope enforcement."""
    res = await workflow.execute_activity(
        "v2_commit_feature_spec",
        CommitFeatureSpecInput(
            worktree=state["worktree"],
            project=state["project"],
            feature=state["feature"],
            node=node,
            cycle=int(state["cycle"]),
            round=round_num,
            declared_files=list(state.get("files", [])),
        ),
        start_to_close_timeout=COMMIT_TIMEOUT,
        retry_policy=COMMIT_RETRY,
    )
    out: dict[str, Any] = {"commit": str(res.get("commit", state.get("commit", "")))}
    if res.get("scope_violation"):
        violating = list(res.get("violating_files", []))
        out["status"] = "scope_violation"
        out["findings"] = [
            *state.get("findings", []),
            {
                "severity": "high",
                "requirement": state["feature"],
                "text": (
                    f"Scope violation in {node}: modified outside "
                    f"{state['project']}/spec/features/{state['feature']}.md: "
                    f"{', '.join(violating)}"
                ),
            },
        ]
        out["summary"] = "허용된 기능 파일 밖을 수정해 범위 위반으로 중단했습니다."
    return out


async def commit_revise_node(state: SpecFeatureState) -> dict[str, Any]:
    """Commit `<project>/spec/features/<fid>.md` after initial `revise`."""
    return await _commit_feature_after_writer(state, "revise", 1)


async def commit_fix_node(state: SpecFeatureState) -> dict[str, Any]:
    """Commit `<project>/spec/features/<fid>.md` after review-driven `fix`."""
    return await _commit_feature_after_writer(state, "fix", max(1, int(state["reviews"])))


async def after_find_issues(state: SpecFeatureState) -> str:
    """Deterministic workflow-side routing after `find_issues` (runs once per feature loop)."""
    wf_id = state["workflow_id"]
    project = state["project"]
    feature = state["feature"]
    cycle = int(state["cycle"])
    budget = int(state["review_budget"])
    issues = list(state.get("issues", []))
    high_count = sum(1 for item in issues if item.get("severity") == "high")
    needs_human = bool(state.get("needs_human"))

    await emit_v2_notify(
        workflow_id=wf_id,
        project=project,
        task=feature,
        node="find_issues",
        round_num=1,
        phase="end",
        step=1,
        steps=4,
        budget=budget,
        thread=feature,
        status="needs_human" if needs_human else "running",
        summary=str(state.get("summary", "")),
        detail=f"issues={len(issues)} high={high_count}",
        facts={
            "cycle": cycle,
            "feature": feature,
            "review": 0,
            "review_budget": budget,
            "findings": len(issues),
            "open_high_issues": high_count,
        },
    )
    if needs_human:
        return "finalize"

    await emit_v2_notify(
        workflow_id=wf_id,
        project=project,
        task=feature,
        node="revise",
        round_num=1,
        phase="start",
        step=2,
        steps=4,
        budget=budget,
        thread=feature,
        facts={
            "cycle": cycle,
            "feature": feature,
            "review": 0,
            "review_budget": budget,
        },
    )
    return "revise"


async def after_revise(state: SpecFeatureState) -> str:
    """Deterministic workflow-side routing after `revise` + `commit_revise`."""
    wf_id = state["workflow_id"]
    project = state["project"]
    feature = state["feature"]
    cycle = int(state["cycle"])
    budget = int(state["review_budget"])
    scope_violation = state.get("status") == "scope_violation"
    needs_human = bool(state.get("needs_human"))
    next_status = (
        "scope_violation"
        if scope_violation
        else "needs_human"
        if needs_human
        else "running"
    )

    await emit_v2_notify(
        workflow_id=wf_id,
        project=project,
        task=feature,
        node="revise",
        round_num=1,
        phase="end",
        step=2,
        steps=4,
        budget=budget,
        thread=feature,
        status=next_status,
        summary=str(state.get("summary", "")),
        detail=str(state.get("summary", "")),
        facts={
            "cycle": cycle,
            "feature": feature,
            "review": 0,
            "review_budget": budget,
        },
    )
    if scope_violation or needs_human:
        return "finalize"

    await emit_v2_notify(
        workflow_id=wf_id,
        project=project,
        task=feature,
        node="review",
        round_num=1,
        phase="start",
        step=3,
        steps=4,
        budget=budget,
        thread=feature,
        facts={
            "cycle": cycle,
            "feature": feature,
            "review": 1,
            "review_budget": budget,
        },
    )
    return "review"


async def after_review(state: SpecFeatureState) -> str:
    """Deterministic workflow-side conditional edge after `review` (budget default 5)."""
    wf_id = state["workflow_id"]
    project = state["project"]
    feature = state["feature"]
    cycle = int(state["cycle"])
    reviews = int(state["reviews"])
    budget = int(state["review_budget"])
    verdict = str(state.get("verdict", ""))
    needs_human = bool(state.get("needs_human"))
    findings = list(state.get("findings", []))
    high_count = sum(1 for item in findings if item.get("severity") == "high")

    if needs_human:
        next_status = "needs_human"
        target = "finalize"
    elif verdict == "pass":
        next_status = "ready"
        target = "finalize"
    elif reviews < budget:
        next_status = "running"
        target = "fix"
    else:
        next_status = "budget_exhausted"
        target = "finalize"

    await emit_v2_notify(
        workflow_id=wf_id,
        project=project,
        task=feature,
        node="review",
        round_num=reviews,
        phase="end",
        step=3,
        steps=4,
        budget=budget,
        thread=feature,
        status=next_status,
        verdict=verdict,
        summary=str(state.get("summary", "")),
        detail=str(state.get("summary", "")),
        facts={
            "cycle": cycle,
            "feature": feature,
            "review": reviews,
            "review_budget": budget,
            "findings": len(findings),
            "open_high_issues": high_count,
        },
    )
    if target == "fix":
        await emit_v2_notify(
            workflow_id=wf_id,
            project=project,
            task=feature,
            node="fix",
            round_num=reviews,
            phase="start",
            step=4,
            steps=4,
            budget=budget,
            thread=feature,
            facts={
                "cycle": cycle,
                "feature": feature,
                "review": reviews,
                "review_budget": budget,
            },
        )
    return target


async def after_fix(state: SpecFeatureState) -> str:
    """Deterministic workflow-side routing after `fix` + `commit_fix`."""
    wf_id = state["workflow_id"]
    project = state["project"]
    feature = state["feature"]
    cycle = int(state["cycle"])
    reviews = int(state["reviews"])
    budget = int(state["review_budget"])
    scope_violation = state.get("status") == "scope_violation"
    needs_human = bool(state.get("needs_human"))
    next_status = (
        "scope_violation"
        if scope_violation
        else "needs_human"
        if needs_human
        else "running"
    )

    await emit_v2_notify(
        workflow_id=wf_id,
        project=project,
        task=feature,
        node="fix",
        round_num=reviews,
        phase="end",
        step=4,
        steps=4,
        budget=budget,
        thread=feature,
        status=next_status,
        summary=str(state.get("summary", "")),
        detail=str(state.get("summary", "")),
        facts={
            "cycle": cycle,
            "feature": feature,
            "review": reviews,
            "review_budget": budget,
        },
    )
    if scope_violation or needs_human:
        return "finalize"

    await emit_v2_notify(
        workflow_id=wf_id,
        project=project,
        task=feature,
        node="review",
        round_num=reviews + 1,
        phase="start",
        step=3,
        steps=4,
        budget=budget,
        thread=feature,
        facts={
            "cycle": cycle,
            "feature": feature,
            "review": reviews + 1,
            "review_budget": budget,
        },
    )
    return "review"


async def route_finalize(state: SpecFeatureState) -> dict[str, Any]:
    """Deterministic workflow-side terminal status assignment for `spec_feature`."""
    if state.get("status") == "scope_violation":
        status = "scope_violation"
    elif state.get("needs_human"):
        status = "needs_human"
    elif state.get("verdict") == "pass":
        status = "ready"
    else:
        status = "budget_exhausted"
    return {"status": status}


def build_spec_feature_graph(
    *,
    find_issues_fn: Callable[..., Any] | None = None,
    revise_fn: Callable[..., Any] | None = None,
    review_fn: Callable[..., Any] | None = None,
    fix_fn: Callable[..., Any] | None = None,
    activity_metadata: dict[str, Any] | None = None,
) -> StateGraph[SpecFeatureState, Any, Any, Any]:
    """Build the `spec_feature` LangGraph StateGraph (revision 2).

    Topology:
    `START` -> `find_issues` (once) -> `revise` -> `commit_revise` -> `review`
    -> (`pass` -> `finalize` | `fail & reviews < budget` -> `fix` -> `commit_fix` -> `review`
        | `fail at budget` -> `finalize`) -> `END`.
    Any `needs_human` or `scope_violation` routes immediately to `finalize`.
    """
    if (
        find_issues_fn is None
        or revise_fn is None
        or review_fn is None
        or fix_fn is None
    ):
        from productforge.spec_v2_activities import (
            feature_find_issues_node,
            feature_fix_node,
            feature_review_node,
            feature_revise_node,
        )

        find_issues_fn = find_issues_fn or feature_find_issues_node
        revise_fn = revise_fn or feature_revise_node
        review_fn = review_fn or feature_review_node
        fix_fn = fix_fn or feature_fix_node

    raw_review_fn = review_fn

    @functools.wraps(raw_review_fn)
    async def counted_review(state: SpecFeatureState) -> dict[str, Any]:
        out = dict(await raw_review_fn(state))
        out.setdefault("reviews", int(state["reviews"]) + 1)
        return out

    node_meta = dict(activity_metadata or NODE_ACTIVITY_METADATA)
    node_meta["execute_in"] = "activity"

    g: StateGraph[SpecFeatureState, Any, Any, Any] = StateGraph(SpecFeatureState)
    g.add_node("find_issues", find_issues_fn, metadata=dict(node_meta))
    g.add_node("revise", revise_fn, metadata=dict(node_meta))
    g.add_node("commit_revise", commit_revise_node, metadata={"execute_in": "workflow"})
    g.add_node("review", counted_review, metadata=dict(node_meta))
    g.add_node("fix", fix_fn, metadata=dict(node_meta))
    g.add_node("commit_fix", commit_fix_node, metadata={"execute_in": "workflow"})
    g.add_node("finalize", route_finalize, metadata={"execute_in": "workflow"})

    g.add_edge(START, "find_issues")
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
        {"fix": "fix", "finalize": "finalize"},
    )
    g.add_edge("fix", "commit_fix")
    g.add_conditional_edges(
        "commit_fix",
        after_fix,
        {"review": "review", "finalize": "finalize"},
    )
    g.add_edge("finalize", END)
    return g
