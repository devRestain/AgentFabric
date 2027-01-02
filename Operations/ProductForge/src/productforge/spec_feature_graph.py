"""LangGraph StateGraph topology, v2 activity models, and workflow-side routing for `spec_feature`."""

from __future__ import annotations

import functools
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, NotRequired, TypedDict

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
from productforge import spec_layout
from productforge.integration_plan import InboxItem, NameUse, OpenDirection, Plan, Previous, ReviewDirection, ReworkItems
from productforge.models import NotifyInput, SpecFeatureState
from productforge.spec_references import ContractReferences


SPEC_CYCLE_COMPOSE_ACTIVITY = "v2_compose_spec_cycle"
SPEC_REFERENCE_TREE_ACTIVITY = "v2_feature_reference_tree"


# --- Revision 2 Activity input models (pure dataclasses, Temporal-workflow-safe) ---


@dataclass
class OutlineActivityInput:
    """Activity input for running the outline writer (`spec_draft_full`)."""

    workflow_id: str
    project: str
    worktree: str
    round: int = 1
    attempt: int = 1
    directions: list[str] = field(default_factory=list)
    prior_failures: list[str] = field(default_factory=list)
    source: dict[str, Any] = field(default_factory=dict)
    scope: dict[str, Any] = field(default_factory=dict)
    executor_ref: str | None = None
    role_bindings: dict[str, list[str]] = field(default_factory=dict)
    slice_plan: dict[str, Any] = field(default_factory=dict)
    admitted_commit: str = ""  # Specs pin of the Work; a slice's scope base is where its plan was confirmed
    authority_snapshot: dict[str, Any] = field(default_factory=dict)
    contract_references: ContractReferences | None = None


@dataclass
class OutlineCheckInput:
    """Activity input for running mechanical `specs.outline_check`."""

    worktree: str
    project: str
    commit: str = ""
    contract_references: ContractReferences | None = None
    scope_ref: str = ""
    base_commit: str = ""  # the Work's start; words added since then are checked against the terms
    draft: bool = False


@dataclass
class CommitV2SpecInput:
    """Activity input for committing Outline edits."""

    worktree: str
    project: str
    node: str
    round: int
    scope: dict[str, Any] = field(default_factory=dict)
    spec_adds: list[str] = field(default_factory=list)
    admitted_commit: str = ""
    discard: bool = False
    slice_plan: dict | None = None


@dataclass
class CommitFeatureSpecInput:
    """Activity input for copying back and committing one feature node's `work/` directory."""

    worktree: str
    project: str
    feature: str
    node: str  # "detail" | "find_fix" | "fix"
    cycle: int
    round: int = 0  # review round of a `fix`; 0 = none
    workspace: str = ""  # the node's working folder (its `work/` directory is inspected)
    terms_commit: str = ""
    discard: bool = False  # check scope, but copy and commit nothing
    scope: dict[str, Any] = field(default_factory=dict)  # optional focused/micro plan for cumulative edit check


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
    """Activity input for regenerating `<project>/현재-상태.md` via `status.render`."""

    worktree: str
    project: str
    source_commit: str
    observed_at: str
    pr: dict[str, Any] | None = None
    authority_snapshot: dict[str, Any] | None = None


@dataclass
class CommitV2RecordsInput:
    """Activity input for committing non-`spec/` records (`cycles/`, `결정/`, `현재-상태.md`)."""

    worktree: str
    project: str
    label: str
    round: int
    expected_parent: str = field(default="", metadata={"omit_empty": True})
    keep_draft: bool = False


class ComposeFeatureSummary(TypedDict):
    feature: str
    summary: str


@dataclass
class ComposeSpecCycleInput:
    """Cycle method → spec Manager: pinned rework, no writable worktree or whole-spec content."""

    workflow_id: str
    worktree: str  # code reads only the terms here, at base_commit
    project: str
    base_commit: str
    cycle: int
    rework: ReworkItems
    feature_summaries: list[ComposeFeatureSummary]  # in feature-map order
    file_sizes: dict[str, int]  # project-relative path → bytes
    remaining_segments: int
    executor_ref: str
    role_bindings: dict[str, list[str]]
    answered_questions: list[str] = field(default_factory=list)
    shared_names: dict[str, dict[str, NameUse]] = field(default_factory=dict)
    feature_links: dict[str, list[str]] = field(default_factory=dict)  # feature → features whose nodes it links


@dataclass
class ComposeSpecCycleOutput:
    """Spec Manager → Cycle method: a checked plan or corrective errors, never owner questions."""

    plan: Plan | None = None
    errors: list[str] = field(default_factory=list)
    terms: str = ""  # digest of the terms the Manager received


@dataclass
class PrepareCycleInput:
    """Activity input for reading index, prior cycles, directions, and base commit for a cycle."""

    worktree: str
    project: str
    cycle: int
    outline_approval: str
    adjustments: list[str] = field(default_factory=list)
    source: dict[str, Any] = field(default_factory=dict)
    scope: dict[str, Any] = field(default_factory=dict)


    scope_ref: str = ""
    slice_plan: dict[str, Any] = field(default_factory=dict)
    slice_admission_commit: str = field(default="", metadata={"omit_empty": True})
    mode: str = field(default="", metadata={"omit_empty": True})
    contract_references: ContractReferences | None = field(default=None, metadata={"omit_empty": True})


@dataclass
class EnsureFeatureWorktreeInput:
    """Activity input for creating or reconciling a feature Specs task worktree."""

    specs_repo: str
    project: str
    feature: str
    cycle: int
    base_commit: str


@dataclass
class PrepareCycleWorktreesInput:
    worktree: str
    specs_repo: str
    project: str
    cycle: int
    base_commit: str
    features: list[str]
    shared_commit: str = ""
    restart: dict[str, str] = field(default_factory=dict)  # feature folders that a full writer may take over
    outline_approval: str = ""


@dataclass
class SharedRepairInput:
    specs_repo: str
    project: str
    cycle: int
    base_commit: str
    workflow_id: str
    executor_ref: str
    directions: dict[str, OpenDirection]
    graph_repairs: dict[str, list[str]]
    role_bindings: dict[str, list[str]]
    contract_references: ContractReferences | None = None


@dataclass
class MergePassedFeaturesInput:
    """Activity input for selectively merging passed feature branches into `<project>`."""

    worktree: str
    project: str
    cycle: int
    candidates: list[dict[str, Any]] = field(default_factory=list)
    base_commit: str = ""
    prior_bases: dict[str, str] = field(default_factory=dict, metadata={"omit_empty": True})
    decisions: dict[str, list[str]] = field(default_factory=dict)  # stories in the pass basis per feature
    source_commit: str = ""
    evidence: dict[str, list[str]] = field(default_factory=dict)
    slice_writes: list[str] = field(default_factory=list, metadata={"omit_empty": True})
    shared_commit: str = field(default="", metadata={"omit_empty": True})
    contract_references: ContractReferences | None = field(default=None, metadata={"omit_empty": True})


@dataclass
class WriteQuestionsInput:
    """Activity input for serializing returned questions into `결정/결정-<nnn>-<제목>.md`."""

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
    scope: dict[str, Any] = field(default_factory=dict)
    executor_ref: str | None = None
    assessment_context: dict[str, Any] = field(default_factory=dict)
    role_bindings: dict[str, list[str]] = field(default_factory=dict)
    slice_context: dict[str, Any] = field(default_factory=dict)
    directions: dict[str, OpenDirection] = field(default_factory=dict, metadata={"omit_empty": True})
    earlier_findings: list[dict[str, Any]] = field(default_factory=list, metadata={"omit_empty": True})
    owner_can_supersede: list[str] = field(default_factory=list, metadata={"omit_empty": True})
    goals: dict[str, str] = field(default_factory=dict, metadata={"omit_empty": True})
    inbox: list[InboxItem] = field(default_factory=list, metadata={"omit_empty": True})
    rechecks: list[str] = field(default_factory=list, metadata={"omit_empty": True})
    contract_references: ContractReferences | None = field(default=None, metadata={"omit_empty": True})
    base_commit: str = field(default="", metadata={"omit_empty": True})
    base_contract_commit: str = field(default="", metadata={"omit_empty": True})
    final_review: bool = field(default=False, metadata={"omit_empty": True})
    full_read: bool = field(default=False, metadata={"omit_empty": True})
    terms_commit: str = field(default="", metadata={"omit_empty": True})
    decided: dict[str, str] = field(default_factory=dict, metadata={"omit_empty": True})
    prior_items: list[dict[str, Any]] = field(default_factory=list, metadata={"omit_empty": True})  # final: met earlier
    recheck: list[str] = field(default_factory=list, metadata={"omit_empty": True})  # final: what the last failure points at


class IntegratedReviewOutput(TypedDict):
    """Integrated review → Cycle evaluation; only inline scoped packets omit directions."""

    summary: str
    verdict: Literal["pass", "fail"]
    digest: str
    findings: list[dict[str, Any]]
    pins: dict[str, Any]
    slice: NotRequired[dict[str, Any]]
    preservation: NotRequired[list[dict[str, Any]]]
    directions: NotRequired[list[ReviewDirection]]
    previous: NotRequired[list[Previous]]
    inbox_rulings: NotRequired[list[dict[str, Any]]]  # packet positions, not recorded I-IDs
    removed_directions: NotRequired[list[str]]
    rejection: NotRequired[str]  # why the directions of an `invalid_directions` stop were refused
    stop_reason: NotRequired[Literal["invalid_directions", "error"]]
    base_commit: NotRequired[str]
    changed_nodes: NotRequired[list[str]]
    items: NotRequired[list[dict[str, Any]]]
    carried: NotRequired[dict[str, int]]


@dataclass
class ReadinessGateV2Input:
    """Activity input for running `gate.check_v2`."""

    worktree: str
    project: str
    integrated: dict[str, Any] | None
    feature_results: dict[str, str]
    open_high_issues: int
    include_criteria: bool = False
    expected_commit: str = ""
    required_feature_passes: list[str] | None = None
    reached_features: list[str] | None = None
    contract_references: ContractReferences | None = field(default=None, metadata={"omit_empty": True})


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
# Legacy (no scope):
#   START -> (run_detail ? detail -> commit_detail) -> find_fix -> commit_find_fix -> review
#     -> pass -> finalize | fail & reviews < budget -> fix -> commit_fix -> review
#     | fail at budget -> finalize.
# Scoped (`scope.mode` in `{"focused", "micro"}`):
#   - No `find_fix` (no new issue hunt).
#   - Admitted edits + `run_detail`: START -> detail -> commit_detail -> review
#       -> (`focused` only & fail & reviews < budget) -> fix -> commit_fix -> review
#       | pass / `micro` / budget exhausted -> finalize.
#   - Review-only (no admitted edits for this feature): START -> review -> finalize
#     (never enters `detail`, `find_fix`, or `fix`).
# `needs_human`, `scope_violation` and Detail outline proposals go straight to `finalize`.
# Feature-thread notices number their steps 1..N with `detail` only when it runs.

SCOPED_MODES = ("focused", "micro")


def scope_mode(state: Mapping[str, Any]) -> str:
    """Return `'focused'` or `'micro'` when `state` carries an active scope plan, else `''`."""
    scope = state.get("scope")
    if not scope:
        return ""
    if not isinstance(scope, Mapping):
        raise ValueError(f"scope must be a mapping, got {type(scope).__name__}")
    mode = scope.get("mode")
    if mode not in SCOPED_MODES:
        raise ValueError(f"Unsupported scope mode: {mode!r}")
    return str(mode)


def is_scoped(state: Mapping[str, Any]) -> bool:
    """True when the child runs under an active `focused` or `micro` scope plan."""
    return bool(scope_mode(state))


def _matches_feature_path(
    path: str,
    feature: str,
    project: str,
    *,
    feature_dir: str = "",
    projected: bool = False,
) -> bool:
    rel = path
    if project and rel.startswith(f"{project}/"):
        rel = rel[len(project) + 1:]
    parsed = spec_layout.classify(spec_layout.strip_spec_prefix(rel) or "")
    if parsed is None or parsed.feature_dir is None:
        return False
    if feature_dir:
        return parsed.feature_dir == feature_dir
    return projected


def feature_scope_edits(
    scope: Mapping[str, Any] | None,
    feature: str,
    project: str = "",
    *,
    feature_dir: str = "",
) -> list[dict[str, Any]]:
    """Return only the admitted edit entries belonging to `feature`."""
    if not scope or not feature:
        return []
    raw_edits = scope.get("edits")
    if not raw_edits:
        return []
    verify = scope.get("verify")
    projected = isinstance(verify, Mapping) and set(verify.keys()) == {feature}
    matched: list[dict[str, Any]] = []
    for item in raw_edits:
        if not isinstance(item, Mapping):
            continue
        path = str(item.get("path", ""))
        if _matches_feature_path(path, feature, project, feature_dir=feature_dir, projected=projected):
            matched.append(dict(item))
    return matched


def feature_verify_reason(scope: Mapping[str, Any] | None, feature: str) -> str:
    """Return this feature's verification reason from `scope['verify']`, or `''`."""
    if not scope or not feature:
        return ""
    verify = scope.get("verify")
    if not isinstance(verify, Mapping):
        return ""
    reason = verify.get(feature)
    return str(reason).strip() if isinstance(reason, str) else ""


def has_feature_edits(state: Mapping[str, Any]) -> bool:
    """True when `state['scope']` admits at least one edit for this feature."""
    return bool(
        feature_scope_edits(
            state.get("scope"),
            str(state.get("feature", "")),
            str(state.get("project", "")),
            feature_dir=str(state.get("feature_dir", "")),
        )
    )


def can_enter_fix(state: Mapping[str, Any]) -> bool:
    """True when a failed review may route to `fix`."""
    if state.get("review_only"):
        return False
    mode = scope_mode(state)
    if not mode:
        return True
    if mode == "micro":
        return False
    return has_feature_edits(state)


def _effective_review_budget(state: Mapping[str, Any]) -> int:
    budget = int(state["review_budget"])
    if state.get("review_only"):
        return 1
    mode = scope_mode(state)
    if not mode:
        return budget
    if mode == "micro" or not has_feature_edits(state):
        return 1
    return budget


def _skip_find_fix(state: SpecFeatureState) -> bool:
    return is_scoped(state) or bool(state.get("goal") and state.get("review_baseline"))


def _steps(state: SpecFeatureState) -> int:
    if state.get("review_only"):
        return 2
    if _skip_find_fix(state):
        return 3 if state.get("run_detail") and (state.get("goal") or has_feature_edits(state)) else 2
    return 4 if state.get("run_detail") else 3


def _step(state: SpecFeatureState, node: str) -> int:
    if _skip_find_fix(state) or state.get("review_only"):
        steps = _steps(state)
        if not state.get("review_only") and state.get("run_detail") and (state.get("goal") or has_feature_edits(state)):
            return {
                "feature_detail": 1,
                "review": 2,
                "fix": 3,
                "feature_done": steps,
            }.get(node, steps)
        return {
            "review": 1,
            "fix": 2,
            "feature_done": steps,
        }.get(node, steps)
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
    budget = _effective_review_budget(state)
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
    """Workflow-side helper: copy the node's feature files back and commit it (trusted Activity)."""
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
            terms_commit=state.get("terms_commit", ""),
            discard=discard,
            scope=dict(state.get("scope") or {}),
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
        detail_msg = str(res.get("violation_detail", "")).strip()
        out["status"] = "scope_violation"
        work_files = "the feature's work/ files (<n>-<이름>.md, REQ-<m>-<이름>.md, 기준/기준-<n>-<nn>-<이름>.md)"
        if detail_msg:
            finding_text = f"Scope violation in {node} for {work_files}: {detail_msg}"
            summary_text = "허용된 수정 범위 밖을 변경해 범위 위반으로 중단했습니다."
        else:
            finding_text = (
                f"Scope violation in {node}: the writable directory must hold only "
                f"{work_files}; found: {', '.join(violating)}"
            )
            summary_text = "허용된 기능 파일 밖을 수정해 범위 위반으로 중단했습니다."
        out["findings"] = [
            *state.get("findings", []),
            {
                "severity": "high",
                "requirement": "none",
                "text": finding_text,
            },
        ]
        out["summary"] = summary_text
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


def _proposal_stops(state: SpecFeatureState) -> bool:
    """A full Cycle (first Detail or managed) passes proposals to the integrated review; the feature's own files still get theirs."""
    return bool(state.get("outline_proposals")) and not (state.get("goal") or state.get("first_detail"))


def _stop_status(state: SpecFeatureState, *, proposals: bool = False) -> str:
    if state.get("status") == "scope_violation":
        return "scope_violation"
    if state.get("needs_human"):
        return "needs_human"
    if proposals and _proposal_stops(state):
        return "outline_proposal"
    return "running"


def route_start(state: SpecFeatureState) -> str:
    """Route from START: legacy uses detail/find_fix; scoped skips find_fix and review-only starts at review."""
    if state.get("review_only"):
        return "review"
    if is_scoped(state):
        return "detail" if (state.get("run_detail") and has_feature_edits(state)) else "review"
    return "detail" if state.get("run_detail") else "review" if _skip_find_fix(state) else "find_fix"


def feature_start_notice_node(state: SpecFeatureState) -> str:
    """Notice node name corresponding to the graph's start route."""
    target = route_start(state)
    return "feature_detail" if target == "detail" else target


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
    if _skip_find_fix(state):
        await feature_notify(state, "review", round_num=1, phase="start", review=1)
        return "review"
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
    budget = _effective_review_budget(state)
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
    elif reviews < budget and can_enter_fix(state):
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
    elif _proposal_stops(state):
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

    Legacy topology (no `scope`):
    `START` -> [`detail` -> `commit_detail`] -> `find_fix` -> `commit_find_fix` -> `review`
    -> (`pass` -> `finalize` | `fail & reviews < budget` -> `fix` -> `commit_fix` -> `review`
        | `fail at budget` -> `finalize`) -> `END`.

    Scoped topology (`scope.mode` in `{"focused", "micro"}`):
    - Admitted edits + `run_detail`: `START` -> `detail` -> `commit_detail` -> `review`
      -> (`focused` only & `fail & reviews < budget` -> `fix` -> `commit_fix` -> `review`
          | `pass` / `micro` / budget exhausted -> `finalize`) -> `END`.
    - Review-only (no admitted edits for this feature): `START` -> `review` -> `finalize` -> `END`.

    `needs_human`, `scope_violation` and Detail outline proposals route immediately to `finalize`.
    The review count rises only with a valid review result, so Activity retries and provider-slot
    waits never count.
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

    g.add_conditional_edges(
        START,
        route_start,
        {"detail": "detail", "find_fix": "find_fix", "review": "review"},
    )
    def after_writer(state: SpecFeatureState) -> str:
        return "finalize" if state.get("status") == "scope_violation" else "commit"

    g.add_conditional_edges("detail", after_writer, {"commit": "commit_detail", "finalize": "finalize"})
    g.add_conditional_edges(
        "commit_detail",
        after_detail,
        {"find_fix": "find_fix", "review": "review", "finalize": "finalize"},
    )
    g.add_conditional_edges("find_fix", after_writer, {"commit": "commit_find_fix", "finalize": "finalize"})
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
    g.add_conditional_edges("fix", after_writer, {"commit": "commit_fix", "finalize": "finalize"})
    g.add_conditional_edges(
        "commit_fix",
        after_fix,
        {"review": "review", "finalize": "finalize"},
    )
    g.add_edge("finalize", END)
    return g
