"""Frozen ProductForge Experience sender integration types."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import Any, Protocol, TypeAlias

from operationkit.core import AdoptedCore
from operationkit.mailbox import Binding, Frame, Gitleaks, Origin, PassBudget, SigningKey

FactValue: TypeAlias = str | int | bool
Codec: TypeAlias = Callable[[str, str, str, dict[str, Any]], None]
Scanner: TypeAlias = Callable[[tuple[bytes, ...]], bool]


class Category(StrEnum):
    FAILURE = "failure"
    TIMEOUT = "timeout"


class EvaluationState(StrEnum):
    NOT_EVALUATED = "not_evaluated"
    FAIL = "fail"
    UNKNOWN = "unknown"


class PublicationState(StrEnum):
    PUBLISHED = "published"
    ABSENT = "absent"
    CONFLICT = "conflict"
    UNOBSERVED = "unobserved"


class RunState(StrEnum):
    DISABLED = "disabled"
    OK = "ok"
    CONFIG_ERROR = "config_error"
    DEFERRED = "deferred"
    HELD = "held"


class ExitCode(IntEnum):
    OK = 0  # Also DISABLED; differentiated by RunState.
    USAGE = 2
    CONFIG = 3
    DEFERRED = 4
    HELD = 5


@dataclass(frozen=True, slots=True)
class Cursor:
    json_text: str = field(default="null", repr=False)


@dataclass(frozen=True, slots=True)
class RecordPin:
    path: str  # Operation State-relative, never on the wire.
    digest: str


@dataclass(frozen=True, slots=True)
class Proof:
    identity: tuple[str, int] = field(repr=False)
    category: Category
    occurred_at: datetime
    evaluation: EvaluationState
    checkpoint: RecordPin = field(repr=False)
    checkpoint_revision: int
    records: tuple[RecordPin, ...] = field(repr=False)
    facts: tuple[tuple[str, FactValue], ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class ScanResult:
    proofs: tuple[Proof, ...]
    cursor: Cursor
    deferred: tuple[str, ...] = field(repr=False)  # Private retry identities.
    complete: bool


@dataclass(frozen=True, slots=True)
class InlineEvidence:
    artifact_id: str
    text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Candidate:
    event_id: str
    candidate_id: str
    occurred_at: datetime
    candidate_bytes: bytes = field(repr=False)
    evidence: tuple[InlineEvidence, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class Hold:
    code: str  # Stable local reason or sanitized Kit code, not a message.
    identity: str


@dataclass(frozen=True, slots=True)
class CandidatePins:
    core_version: str
    core_digest: str
    schema_version: str  # Exact ExperienceCandidate writer codec.
    semantic_version: str
    semantic_digest: str
    semantic_term_ids: tuple[str, ...]
    max_payload_bytes: int


@dataclass(frozen=True, slots=True)
class RedactionPolicy:
    raw: bytes = field(repr=False)
    extractor_version: str
    redaction_policy_version: str


class Sources(Protocol):
    def scan_sources(self, root: Path, cursor: Cursor, *, eligible_from: datetime,
                     max_proofs: int) -> ScanResult: ...

    def extract(self, proof: Proof, origin: Origin, pins: CandidatePins,
                policy: RedactionPolicy) -> Candidate | Hold: ...


class LoadPolicy(Protocol):
    def __call__(self, raw: bytes) -> RedactionPolicy: ...


class CodecFactory(Protocol):
    def __call__(self) -> Codec: ...


class BuildCodecFactory(Protocol):
    def __call__(self, core: AdoptedCore, *,
                 exact: tuple[tuple[str, str, str], ...]) -> CodecFactory: ...


class CheckFrame(Protocol):
    def __call__(self, origin: Origin, frame: Frame) -> None: ...


@dataclass(frozen=True, slots=True)
class Settings:
    root: Path  # Repo root for pure source reads; injected only in tests.
    state_dir: Path  # Private experience/ directory.
    home: Binding
    hub: Binding
    origin: Origin
    signing: SigningKey
    scanner: Gitleaks | Scanner
    codecs_factory: CodecFactory
    check_frame: CheckFrame  # Installed semantic pins and configured grants.
    clock: Callable[[], datetime]  # Fresh time for Kit age checks.
    budget: PassBudget  # Same value on both bindings.
    eligible_from: datetime
    policy_digest: str  # Lowercase raw SHA-256 hex of the exact file bytes.
    policy: RedactionPolicy
    pins: CandidatePins
    envelope_schema_version: str


@dataclass(frozen=True, slots=True)
class Report:
    state: RunState
    exit_code: ExitCode
    ready: int = 0
    unresolved: int = 0
    held: int = 0
    oldest_unresolved_at: datetime | None = None
    reasons: tuple[tuple[str, int], ...] = ()
    last_batch_day: date | None = None
    home_checkpoint: str | None = None
    hub_checkpoint: str | None = None
    last_observation: PublicationState | None = None
    source_sweep_complete: bool | None = None
    deferred_sources: int = 0
    observed_at: datetime | None = None  # Journal snapshot time, not status request time.


class Journal(Protocol):
    def read_cursor(self) -> Cursor: ...

    def commit_proof_and_candidate(self, proof: Proof, candidate_or_hold: Candidate | Hold,
                                   cursor: Cursor) -> None: ...

    def commit_cursor(self, cursor: Cursor) -> None: ...


class Daily(Protocol):
    def __call__(self, settings: Settings, sources: Sources, *, now: datetime) -> Report: ...


class ReadStatus(Protocol):
    def __call__(self, state_dir: Path) -> Report: ...
