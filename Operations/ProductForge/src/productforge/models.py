"""Pure data models and constants for ProductForge SPEC_LOOP and BUILD_LOOP workflows."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, TypedDict

OPERATION_ID = "productforge"
SPEC_ROUND_GRAPH_NAME = "spec_round"
BUILD_SEGMENT_GRAPH_NAME = "build_segment"
SPEC_FEATURE_GRAPH_NAME = "spec_feature"


@dataclass
class SpecRoundInput:
    """Workflow input for SpecRoundWorkflow."""

    project: str
    task: str
    worktree: str
    brief: str
    requirements: list[str] = field(default_factory=list)
    budget: int = 2
    level: int = 2


@dataclass
class SpecMacroReviewInput:
    """Workflow input for SpecMacroReviewWorkflow."""

    project: str
    worktree: str
    open_high_issues: int = 0
    focus: list[str] = field(default_factory=list)


@dataclass
class CommitSpecInput:
    """Activity input for committing <project>/spec changes after a writer node."""

    worktree: str
    project: str
    node: str
    round: int
    level_record: dict[str, Any] | None = None
    change: str = ""


@dataclass
class SpecSnapshotInput:
    """Activity input for computing the current spec digest and worktree commit."""

    worktree: str
    project: str


@dataclass
class MacroReviewActivityInput:
    """Activity input for running the interactive spec_macro_review pane."""

    workflow_id: str
    project: str
    worktree: str
    digest: str
    commit: str
    open_high_issues: int = 0
    focus: list[str] = field(default_factory=list)


@dataclass
class SpecChangeInput:
    """One confirmed lane-1 delta, with one write and one review."""

    project: str
    change: str
    worktree: str
    budget: int = 1


@dataclass
class ChangeActivityInput:
    workflow_id: str
    project: str
    change: str
    worktree: str
    digest: str = ""
    commit: str = ""


@dataclass
class ReadinessGateInput:
    """Activity input for running productforge.gate.check."""

    worktree: str
    project: str
    open_high_issues: int
    macro: dict[str, Any] | None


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


class SpecRoundState(TypedDict):
    """LangGraph StateGraph state for spec_round."""

    workflow_id: str
    project: str
    task: str
    worktree: str
    brief: str
    requirements: list[str]
    level: int
    budget: int
    round: int
    status: str
    commit: str
    files: list[str]
    issues: list[dict[str, Any]]
    addressed: list[str]
    findings: list[dict[str, Any]]
    open_high_issues: int
    verdict: str
    needs_human: bool
    questions: list[dict[str, Any]]
    summary: str
    results_dir: str
    node_log: list[dict[str, Any]]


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
    max_parallel: int = 2
    cycle_budget: int = 3
    detail_batch: int = 8


@dataclass
class SpecFeatureInput:
    """Child workflow input for one feature's verification loop."""

    project: str
    feature: str
    cycle: int
    worktree: str  # absolute feature task worktree
    branch: str
    base_commit: str
    carried_findings: list[dict[str, Any]] = field(default_factory=list)
    review_budget: int = 5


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
    reviews: int
    status: str  # running | ready | budget_exhausted | needs_human | scope_violation
    commit: str
    files: list[str]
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
