"""Workflow-side interface for a registered ProductForge Work method."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Protocol, TYPE_CHECKING

from operationkit import core

if TYPE_CHECKING:
    from productforge.work_workflow import _Run, _Segment

# Existing wire error types are retained for recorded BUILD activities.
DEFINITE_FAILURE = "BuildInputFailure"
PROVIDER_LIMIT = "BuildProviderLimit"


class DirectorStop(Exception):
    """A known domain outcome needs the Director rather than another segment."""


class UsageStop(DirectorStop):
    """Provider usage will not return within the allowed wait."""


class TechnicalStop(Exception):
    """An execution or evidence failure prevents progress."""


def effect_id(value: str) -> str:
    return core.core_id(value, "pf-run")


@dataclass(frozen=True)
class NodeHandler:
    activity: str
    inputs: Callable[[_Segment, str, dict | None, str], dict]
    success: Callable[[dict], bool]
    settled: Callable[[_Segment, str, str, dict, bool], Awaitable[None]]
    uncertain: Callable[[_Segment], None] | None = None
    child_workflow: bool = False
    activity_options: Mapping | None = None
    before_start: Callable[[_Segment], Awaitable[None]] | None = None
    mechanical: bool = False  # a deterministic task can have a graph assignment without a provider invocation


@dataclass(frozen=True)
class Evaluation:
    evaluation_id: str
    evaluator_id: str
    outcomes: dict[str, str]  # Core outcome for each admitted criterion
    evidence: list[dict]
    summary: str
    domain: dict
    director_stop: bool = False
    assessment_evidence: list[dict] | None = None


@dataclass(frozen=True)
class Disposition:
    outcome: str  # complete | return_to_director | continue
    reason: str   # complete | domain_stop | no_policy | nothing_merged | repeated_gap | max_segments | remaining_work
    summary: str


class Method(Protocol):
    handlers: Mapping[str, NodeHandler]  # keyed by full GraphNode.handler_id

    async def instantiate(self, run: _Run) -> dict: ...
    async def evaluate(self, run: _Run, segment: _Segment, checkpoint: dict) -> Evaluation: ...
    async def post_step(self, run: _Run, segment: _Segment, checkpoint: dict, evaluation: Evaluation,
                        disposition: Disposition) -> None: ...
    def continuation_gaps(self, evaluation: Evaluation) -> dict[str, str]: ...
