"""Pure data models and constants for ProductForge workflows."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, NotRequired, TypedDict

OPERATION_ID = "productforge"
BUILD_SEGMENT_GRAPH_NAME = "build_segment"
SPEC_FEATURE_GRAPH_NAME = "spec_feature"


@dataclass
class SpecSnapshotInput:
    """Activity input for computing the current spec digest and worktree commit."""

    worktree: str
    project: str


@dataclass
class NotifyInput:
    """Activity input for recording outbox intent/outcome and delivering Discord notices."""

    notice_id: str
    workflow_id: str
    node: str
    round: int
    phase: str  # "start" | "end"
    status: str = "running"
    verdict: str = ""
    detail: str = ""
    project: str = ""
    links: list[str] = field(default_factory=list)
    task: str = ""
    facts: dict[str, Any] = field(default_factory=dict)
    summary: str = ""
    # Feature id for revision 2 per-feature Discord threads; "" = main channel.
    thread: str = ""


@dataclass
class BuildSegmentInput:
    """Workflow input for BuildSegmentWorkflow."""

    project: str
    plan: dict[str, Any]
    specs_repo: str
    target: dict[str, Any]


@dataclass
class EvalInput:
    """Activity input for evaluate_acceptance (shared wire contract with T15)."""

    workflow_id: str
    project: str
    worktree: str
    criteria: list[dict[str, Any]]
    path: list[str] = field(default_factory=list)
    segment: int = 1


@dataclass
class RunWorkerTaskInput:
    """Activity input for creating/reconciling a task worktree and running its pi pane."""

    workflow_id: str
    project: str
    segment: int
    task: dict[str, Any]
    criteria: list[dict[str, Any]]
    spec_sha: str
    target: dict[str, Any]
    base_commit: str
    path: list[str] = field(default_factory=list)
    dependency_branches: list[str] = field(default_factory=list)
    requirement_sections: dict[str, str] = field(default_factory=dict)


@dataclass
class RunTaskReviewInput:
    """Activity input for reviewing one task's diff (build_review_light or build_review_complex)."""

    workflow_id: str
    project: str
    segment: int
    task: dict[str, Any]
    task_result: dict[str, Any]
    criteria: list[dict[str, Any]]
    checks: list[dict[str, Any]]
    spec_sha: str
    integration_worktree: str
    base_commit: str
    requirement_sections: dict[str, str] = field(default_factory=dict)


@dataclass
class EvalReviewInput:
    """Activity input for running Sonnet (eval_review) on every cited acceptance criterion."""

    workflow_id: str
    project: str
    segment: int
    worktree: str
    pending: list[dict[str, Any]]
    criteria: dict[str, dict[str, Any]]
    spec_sha: str = ""
    requirement_sections: dict[str, str] = field(default_factory=dict)
    path: list[str] = field(default_factory=list)


class BuildSegmentState(TypedDict):
    """LangGraph StateGraph state for build_segment."""

    workflow_id: str
    project: str
    plan: dict[str, Any]
    specs_repo: str
    target: dict[str, Any]
    segment: int
    spec_sha: str
    requirement_sections: dict[str, str]
    criteria: dict[str, dict[str, Any]]
    criteria_order: list[str]
    base_commit: str
    integration_head: str
    total_steps: int
    tasks: dict[str, dict[str, Any]]
    integrate_ok: bool
    integrate_summary: str
    integrate_conflicts: int
    merged_tasks: list[dict[str, Any]]
    checks: list[dict[str, Any]]
    checks_passed: bool
    task_reviews: dict[str, dict[str, Any]]
    macro_review: dict[str, Any] | None
    eval_raw: dict[str, Any] | None
    eval_review: dict[str, Any] | None
    acceptance: dict[str, str]
    findings: list[dict[str, Any]]
    questions: list[dict[str, Any]]
    needs_spec: bool
    status: str
    summary: str


# --- Revision 2 spec workflows (SPEC.md sections 3-5) ---


@dataclass
class SpecOutlineInput:
    """Workflow input for SpecOutlineWorkflow (write or revise the L0 outline)."""

    project: str
    worktree: str  # absolute project integration checkout on branch <project>
    round: int = 1  # outline round number, unique per project
    directions: list[str] = field(default_factory=list)  # confirmed outline_revise D-ids to apply
    brief: str = ""  # absolute brief source; "" means <worktree>/<project>/brief.md when present
    source: dict[str, Any] = field(default_factory=dict)
    scope: dict[str, Any] = field(default_factory=dict)
    # "layered" moves a legacy/split spec/ to the layered layout before the writer (full mode only).
    layout_migration: str = ""


@dataclass
class MigrateLayoutInput:
    """Activity input for the deterministic layout migration that precedes an Outline writer.

    The writer's own inputs are included so that a bad one is refused before spec/ changes.
    """

    workflow_id: str
    project: str
    worktree: str
    directions: list[str] = field(default_factory=list)
    brief: str = ""
    source: dict[str, Any] = field(default_factory=dict)


@dataclass
class SpecCycleInput:
    """Workflow input for SpecCycleWorkflow (one Detail + feature verification cycle)."""

    project: str
    worktree: str  # absolute project integration checkout on branch <project>
    specs_repo: str  # absolute main Vaults/Specs repository (worktree add source)
    cycle: int
    outline_approval: str  # D-id of the outline_approve direction in force
    adjustments: list[str] = field(default_factory=list)  # queued adjust D-ids to apply
    features: list[str] = field(default_factory=list)  # restrict to these features; [] = all
    review_budget: int = 5
    max_parallel: int = 0  # omitted: workflow selects default 4 (legacy replay: 8)
    cycle_budget: int = 3
    issue_cap: int = 10
    source: dict[str, Any] = field(default_factory=dict)
    scope: dict[str, Any] = field(default_factory=dict)


@dataclass
class SpecFeatureInput:
    """Child workflow input for one feature's isolated Detail -> find+fix -> review loop."""

    project: str
    feature: str
    cycle: int
    worktree: str  # absolute feature task worktree (the child's own)
    branch: str
    base_commit: str
    carried_findings: list[dict[str, Any]] = field(default_factory=list)
    review_budget: int = 5
    issue_cap: int = 10
    run_detail: bool = False  # run the Detail node before find_fix
    detail_reasons: list[str] = field(default_factory=list)  # short Korean reasons for this Detail
    first_detail: bool = False  # write-everything Detail instead of improvement mode
    adjustments: list[str] = field(default_factory=list)  # queued `adjust` D-ids
    decisions: list[str] = field(default_factory=list)  # mapped ADR/Q ids for this feature
    review_baseline: str = ""  # last valid verified commit of this feature, or ""
    outline_approval: str = ""
    source: dict[str, Any] = field(default_factory=dict)  # validated {repo, commit, paths} or {}
    evidence: list[str] = field(default_factory=list)  # allowed evidence paths under source
    scope: dict[str, Any] = field(default_factory=dict)  # projected child scope plan or {}


class SpecFeatureState(TypedDict):
    """LangGraph StateGraph state for spec_feature."""

    workflow_id: str
    project: str
    feature: str
    cycle: int
    worktree: str
    branch: str
    base_commit: str
    review_budget: int
    issue_cap: int
    reviews: int
    status: str  # running | ready | budget_exhausted | needs_human | scope_violation | outline_proposal
    commit: str
    run_detail: bool
    detail_reasons: list[str]
    first_detail: bool
    adjustments: list[str]
    decisions: list[str]
    review_baseline: str
    outline_approval: str
    source: dict[str, Any]
    evidence: list[str]
    workspace: str  # working folder of the last provider node (input of its commit step)
    discard_edit: bool  # find_fix reported no high/medium issue: its edit is not committed
    diff_base: str  # commit a diff-mode review judges against ("" = next review is full-file)
    reviewed_commit: str  # HEAD the last review examined
    verified_commit: str  # reviewed_commit of the passing review
    review_modes: list[str]
    detail_ran: bool
    detail_summary: str
    findings_status: list[dict[str, Any]]
    outline_proposals: list[str]
    adjustment_status: dict[str, str]
    adjustment_reasons: dict[str, str]  # {D-n/D<k>: reason} of the Detail's directive reports
    sources: list[str]
    evidence_requests: list[str]
    issues: list[dict[str, Any]]
    addressed: list[str]
    findings: list[dict[str, Any]]
    carried_findings: list[dict[str, Any]]
    verdict: str
    needs_human: bool
    questions: list[dict[str, Any]]
    summary: str
    results_dir: str
    node_log: list[dict[str, Any]]
    scope: NotRequired[dict[str, Any]]
