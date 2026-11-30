"""Pure data models and constants for ProductForge SPEC_LOOP workflows."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, TypedDict

OPERATION_ID = "productforge"
SPEC_ROUND_GRAPH_NAME = "spec_round"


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
    """Activity input for running the interactive macro_reviewer pane."""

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
