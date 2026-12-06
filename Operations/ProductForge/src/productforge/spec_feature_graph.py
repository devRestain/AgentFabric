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
    NOTIFY_RETRY,
    NOTIFY_TIMEOUT,
    SPEC_NODE_ACTIVITY_METADATA,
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
    """Activity input for copying back and committing one feature node's `work/<fid>.md`."""

    worktree: str
    project: str
    feature: str
    node: str  # "detail" | "find_fix" | "fix"
    cycle: int
    round: int = 0  # review round of a `fix`; 0 = none
    workspace: str = ""  # the node's sandbox workspace (its `work/` directory is inspected)
    discard: bool = False  # check scope, but copy and commit nothing


@dataclass
class FeatureSourceMapInput:
    """Activity input for refreshing one feature's source map with the files nodes used."""

    project: str
    feature: str
    source: dict[str, Any]
    used_paths: list[str] = field(default_factory=list)
    updated_by: str = ""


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
#
# START -> (run_detail ? detail -> commit_detail) -> find_fix -> commit_find_fix -> review
#   -> pass -> finalize | fail & reviews < budget -> fix -> commit_fix -> review
#   | fail at budget -> finalize.
# `needs_human`, `scope_violation` and Detail outline proposals go straight to `finalize`.
# Feature-thread notices number their steps 1..N with `detail` only when it runs.


def _steps(state: SpecFeatureState) -> int:
    return 4 if state.get("run_detail") else 3


def _step(state: SpecFeatureState, node: str) -> int:
    offset = 1 if state.get("run_detail") else 0
    return {
        "feature_detail": 1,
        "find_fix": 1 + offset,
        "review": 2 + offset,
        "fix": 3 + offset,
        "feature_done": _steps(state),
    }[node]


async def feature_notify(
    state: SpecFeatureState,
    node: str,
    *,
    round_num: int,
    phase: str,
    status: str = "running",
    verdict: str = "",
    summary: str = "",
    review: int | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Send one feature-thread notice with the step numbering of this child."""
    budget = int(state["review_budget"])
    await emit_v2_notify(
        workflow_id=state["workflow_id"],
        project=state["project"],
        task=state["feature"],
        node=node,
        round_num=round_num,
        phase=phase,
        step=_step(state, node),
        steps=_steps(state),
        budget=budget,
        thread=state["feature"],
        status=status,
        verdict=verdict,
        summary=summary,
        detail=summary,
        facts={
            "cycle": int(state["cycle"]),
            "feature": state["feature"],
            "review": int(state["reviews"]) if review is None else review,
            "review_budget": budget,
            **dict(extra or {}),
        },
    )


async def _commit_feature_after_writer(
    state: SpecFeatureState,
    node: str,
    round_num: int,
    *,
    discard: bool = False,
) -> dict[str, Any]:
    """Workflow-side helper: copy the node's feature file back and commit it (trusted Activity)."""
    res = await workflow.execute_activity(
        "v2_commit_feature_spec",
        CommitFeatureSpecInput(
            worktree=state["worktree"],
            project=state["project"],
            feature=state["feature"],
            node=node,
            cycle=int(state["cycle"]),
            round=round_num,
            workspace=str(state.get("workspace", "")),
            discard=discard,
        ),
        start_to_close_timeout=COMMIT_TIMEOUT,
        retry_policy=COMMIT_RETRY,
    )
    out: dict[str, Any] = {"commit": str(res.get("commit", state.get("commit", "")))}
    if res.get("discarded"):
        out["node_log"] = [
            *state.get("node_log", []),
            {"node": node, "discarded_edit": True, "commit": out["commit"]},
        ]
    if res.get("scope_violation"):
        violating = list(res.get("violating_files", []))
        out["status"] = "scope_violation"
        out["findings"] = [
            *state.get("findings", []),
            {
                "severity": "high",
                "requirement": "none",
                "text": (
                    f"Scope violation in {node}: the writable directory must hold exactly "
                    f"work/{state['feature']}.md; found: {', '.join(violating)}"
                ),
            },
        ]
        out["summary"] = "허용된 기능 파일 밖을 수정해 범위 위반으로 중단했습니다."
    return out


async def commit_detail_node(state: SpecFeatureState) -> dict[str, Any]:
    """Commit the Detail draft (kept even when the loop stops right after it)."""
    return await _commit_feature_after_writer(state, "detail", 0)


async def commit_find_fix_node(state: SpecFeatureState) -> dict[str, Any]:
    """Commit the find+fix edit; an edit without a reported high/medium issue is discarded."""
    return await _commit_feature_after_writer(
        state, "find_fix", 0, discard=bool(state.get("discard_edit"))
    )


async def commit_fix_node(state: SpecFeatureState) -> dict[str, Any]:
    """Commit the review-driven `fix`."""
    return await _commit_feature_after_writer(state, "fix", max(1, int(state["reviews"])))


def _stop_status(state: SpecFeatureState, *, proposals: bool = False) -> str:
    if state.get("status") == "scope_violation":
        return "scope_violation"
    if state.get("needs_human"):
        return "needs_human"
    if proposals and state.get("outline_proposals"):
        return "outline_proposal"
    return "running"


def route_start(state: SpecFeatureState) -> str:
    """Detail runs only for features in the cycle's Detail scope."""
    return "detail" if state.get("run_detail") else "find_fix"


async def after_detail(state: SpecFeatureState) -> str:
    """Routing after `detail` + `commit_detail`."""
    status = _stop_status(state, proposals=True)
    await feature_notify(
        state,
        "feature_detail",
        round_num=1,
        phase="end",
        status=status,
        summary=str(state.get("summary", "")),
        review=0,
        extra={"questions": len(state.get("questions", []))},
    )
    if status != "running":
        return "finalize"
    await feature_notify(state, "find_fix", round_num=1, phase="start", review=0)
    return "find_fix"


async def after_find_fix(state: SpecFeatureState) -> str:
    """Routing after `find_fix` + `commit_find_fix` (runs once per feature loop)."""
    issues = list(state.get("issues", []))
    status = _stop_status(state)
    await feature_notify(
        state,
        "find_fix",
        round_num=1,
        phase="end",
        status=status,
        summary=str(state.get("summary", "")),
        review=0,
        extra={
            "findings": len(issues),
            "open_high_issues": sum(
                1 for item in issues if item.get("severity") == "high" and item.get("status") == "open"
            ),
        },
    )
    if status != "running":
        return "finalize"
    await feature_notify(state, "review", round_num=1, phase="start", review=1)
    return "review"


async def after_review(state: SpecFeatureState) -> str:
    """Deterministic workflow-side conditional edge after `review` (budget default 5)."""
    reviews = int(state["reviews"])
    budget = int(state["review_budget"])
    verdict = str(state.get("verdict", ""))
    findings = list(state.get("findings", []))
    high_count = sum(1 for item in findings if item.get("severity") == "high")

    if state.get("status") == "scope_violation":
        next_status = "scope_violation"
        target = "finalize"
    elif state.get("needs_human"):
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

    await feature_notify(
        state,
        "review",
        round_num=reviews,
        phase="end",
        status=next_status,
        verdict=verdict,
        summary=str(state.get("summary", "")),
        extra={"findings": len(findings), "open_high_issues": high_count},
    )
    if target == "fix":
        await feature_notify(state, "fix", round_num=reviews, phase="start")
    return target


async def after_fix(state: SpecFeatureState) -> str:
    """Deterministic workflow-side routing after `fix` + `commit_fix`."""
    reviews = int(state["reviews"])
    status = _stop_status(state)
    await feature_notify(
        state,
        "fix",
        round_num=reviews,
        phase="end",
        status=status,
        summary=str(state.get("summary", "")),
    )
    if status != "running":
        return "finalize"
    await feature_notify(state, "review", round_num=reviews + 1, phase="start", review=reviews + 1)
    return "review"


async def route_finalize(state: SpecFeatureState) -> dict[str, Any]:
    """Deterministic workflow-side terminal status assignment for `spec_feature`."""
    if state.get("status") == "scope_violation":
        status = "scope_violation"
    elif state.get("needs_human"):
        status = "needs_human"
    elif state.get("outline_proposals"):
        status = "outline_proposal"
    elif state.get("verdict") == "pass":
        status = "ready"
    else:
        status = "budget_exhausted"
    return {"status": status}


def build_spec_feature_graph(
    *,
    detail_fn: Callable[..., Any] | None = None,
    find_fix_fn: Callable[..., Any] | None = None,
    review_fn: Callable[..., Any] | None = None,
    fix_fn: Callable[..., Any] | None = None,
    activity_metadata: dict[str, Any] | None = None,
) -> StateGraph[SpecFeatureState, Any, Any, Any]:
    """Build the `spec_feature` LangGraph StateGraph.

    Topology:
    `START` -> [`detail` -> `commit_detail`] -> `find_fix` -> `commit_find_fix` -> `review`
    -> (`pass` -> `finalize` | `fail & reviews < budget` -> `fix` -> `commit_fix` -> `review`
        | `fail at budget` -> `finalize`) -> `END`.
    `detail` is entered only when the input asks for it. `needs_human`, `scope_violation` and
    Detail outline proposals route immediately to `finalize`. The review count rises only with
    a valid review result, so Activity retries and provider-slot waits never count.
    """
    if detail_fn is None or find_fix_fn is None or review_fn is None or fix_fn is None:
        from productforge.spec_feature_nodes import (
            feature_detail_node,
            feature_find_fix_node,
            feature_fix_node,
            feature_review_node,
        )

        detail_fn = detail_fn or feature_detail_node
        find_fix_fn = find_fix_fn or feature_find_fix_node
        review_fn = review_fn or feature_review_node
        fix_fn = fix_fn or feature_fix_node

    raw_review_fn = review_fn

    @functools.wraps(raw_review_fn)
    async def counted_review(state: SpecFeatureState) -> dict[str, Any]:
        out = dict(await raw_review_fn(state))
        out.setdefault("reviews", int(state["reviews"]) + 1)
        return out

    node_meta = dict(activity_metadata or SPEC_NODE_ACTIVITY_METADATA)
    node_meta["execute_in"] = "activity"

    g: StateGraph[SpecFeatureState, Any, Any, Any] = StateGraph(SpecFeatureState)
    g.add_node("detail", detail_fn, metadata=dict(node_meta))
    g.add_node("commit_detail", commit_detail_node, metadata={"execute_in": "workflow"})
    g.add_node("find_fix", find_fix_fn, metadata=dict(node_meta))
    g.add_node("commit_find_fix", commit_find_fix_node, metadata={"execute_in": "workflow"})
    g.add_node("review", counted_review, metadata=dict(node_meta))
    g.add_node("fix", fix_fn, metadata=dict(node_meta))
    g.add_node("commit_fix", commit_fix_node, metadata={"execute_in": "workflow"})
    g.add_node("finalize", route_finalize, metadata={"execute_in": "workflow"})

    g.add_conditional_edges(START, route_start, {"detail": "detail", "find_fix": "find_fix"})
    g.add_edge("detail", "commit_detail")
    g.add_conditional_edges(
        "commit_detail",
        after_detail,
        {"find_fix": "find_fix", "finalize": "finalize"},
    )
    g.add_edge("find_fix", "commit_find_fix")
    g.add_conditional_edges(
        "commit_find_fix",
        after_find_fix,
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
