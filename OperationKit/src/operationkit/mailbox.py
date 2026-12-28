"""Caller-invoked Git mailbox primitives. Publication is not Experience admission."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from importlib.resources import files as package_files
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
from typing import Any
from uuid import uuid4

from . import _mailbox_cli as cli
from ._mailbox_cli import GitTools, Gitleaks, SSHRemote, ToolError, init_store
from ._mailbox_frames import (
    DEFAULT_REF, HUB, Codec, Frame, Limits, MailboxError, Origin, Tuples, _id, candidate_path, candidate_slot,
    check_age, data_path, decode_frame, digest, encode_frame, limit, parse, path_token, route, shared_codec, stream_ref, utc,
)

__all__ = [
    "Addition", "Binding", "Checkpoint", "CorrelatedResult", "Frame", "GitTools", "Gitleaks", "HistoryError",
    "MailboxError", "Observation", "Occupied", "Origin", "PassBudget", "Prepared", "PublishResult", "Remediation",
    "Reparent", "SSHRemote", "ScanFinding", "Signer", "SigningKey", "ToolError", "VerifiedFetch", "candidate_path",
    "candidate_path_digest",
    "check_age", "decode_frame", "encode_frame", "fetch_verified", "init_store", "inspect_submission", "path_token",
    "prepare_commit", "publish", "observe_publication", "read_addition", "read_hub", "read_results", "result_path",
    "scan_files", "verify_commit", "verify_remediation", "workflow_asset",
]

_OID = re.compile(r"[0-9a-f]{40}")
_RAW_DIFF = re.compile(rb":([0-7]{6}) ([0-7]{6}) [0-9a-f]{40} ([0-9a-f]{40}) ([AMDT])")
_SIGNATURE = b"gpgsig -----BEGIN SSH SIGNATURE-----"
Scanner = Callable[[tuple[bytes, ...]], bool]
# True if either the authenticated idempotency scope or the repo/instance/candidate is admitted;
# False only if both are known not to be admitted. None (unknown) holds the remediation.
AdmissionLookup = Callable[[Origin, str, str], bool | None]


def _oid(value: str) -> str:
    if not _OID.fullmatch(value):
        raise MailboxError("mailbox requires a full Git SHA-1 commit or blob OID")
    return value


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True, slots=True)
class Signer:
    fingerprint: str
    principal: str
    instance: str
    repo: str
    role: str = "data"
    last_trusted_commit: str | None = None


@dataclass(frozen=True, slots=True)
class Binding:
    """Owner pins and adopted Core policy; directory and trust inputs are caller-owned."""
    repo_id: str
    operation_id: str
    directory: Path
    remote: SSHRemote | Path
    genesis: str
    tools: GitTools
    allowed_signers: Path
    signers: tuple[Signer, ...]
    tuples: Tuples
    limits: Limits
    budget: PassBudget
    quarantined_commits: frozenset[str] = frozenset()
    ref: str = DEFAULT_REF

    def __post_init__(self) -> None:
        _oid(self.genesis)
        stream = stream_ref(self.ref)
        if stream and (stream[0] != self.operation_id or re.search(r"://|^[^/@ ]+@[^/: ]+:|^[A-Za-z][A-Za-z0-9+.-]*:", self.repo_id)):
            raise ValueError("mailbox ref or logical stream ID disagrees with binding")
        cli.remote_arg(self.remote)
        if not self.directory.is_absolute() or not self.allowed_signers.is_absolute():
            raise ValueError("mailbox store and allowed signers require absolute paths")
        signers = tuple(self.signers)
        seen = set()
        for signer in signers:
            Origin(self.repo_id, self.operation_id, signer.principal, signer.instance)
            if (signer.repo != self.repo_id or signer.role not in {"data", "owner"}
                    or not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}", signer.fingerprint)
                    or signer.fingerprint in seen
                    or (stream and stream[1] and signer.role == "data" and signer.instance != stream[1])):
                raise ValueError("invalid mailbox signer pin")
            seen.add(signer.fingerprint)
            if signer.last_trusted_commit is not None:
                _oid(signer.last_trusted_commit)
        if not any(s.role == "owner" for s in signers):
            raise ValueError("mailbox requires a pinned owner signer")
        if stream and len([s for s in signers if s.role == "data" and s.last_trusted_commit is None]) != 1:
            raise ValueError("shared mailbox requires exactly one active writer")
        quarantined = frozenset(map(_oid, self.quarantined_commits))
        if self.genesis in quarantined:
            raise ValueError("mailbox genesis cannot be quarantined")
        object.__setattr__(self, "quarantined_commits", quarantined)
        object.__setattr__(self, "signers", signers)
        object.__setattr__(self, "tuples", tuple(MappingProxyType(dict(row)) for row in self.tuples))
        object.__setattr__(self, "limits", MappingProxyType(dict(self.limits)))
        items, size, _ = _limits(self.limits)
        if self.budget.items < items or self.budget.bytes < size:
            raise ValueError("mailbox binding pass budget must accommodate a full valid commit")

    def origin(self, signer: Signer) -> Origin:
        return Origin(self.repo_id, self.operation_id, signer.principal, signer.instance)

    def git(self) -> cli.Git:
        return cli.Git(self.directory, self.tools, self.allowed_signers)


def _limits(limits: Limits) -> tuple[int, int, int]:
    return (limit(limits, "max_commit_items"), limit(limits, "max_commit_bytes"), limit(limits, "max_frame_bytes"))


@dataclass(frozen=True, slots=True)
class Occupied:
    """Original (never replaced) path occupancy.

    Quarantined entries are not publications; their origin may identify only a registry slot.
    """
    commit: str
    blob: str
    mode: str
    origin: Origin
    quarantined: bool = False


@dataclass(frozen=True, slots=True)
class Addition:
    path: str
    entry: Occupied
    raw: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """Persist atomically with the owning Operation's accounted-for decisions/outbox."""
    repo_id: str
    genesis: str
    commit: str
    occupied: Mapping[str, Occupied] = field(repr=False)
    skipped: frozenset[str] = frozenset()
    ref: str = DEFAULT_REF

    def __post_init__(self) -> None:
        stream_ref(self.ref)
        object.__setattr__(self, "occupied", MappingProxyType(dict(self.occupied)))
        object.__setattr__(self, "skipped", frozenset(self.skipped))


@dataclass(frozen=True, slots=True)
class VerifiedFetch:
    tip: str
    checkpoint: Checkpoint
    additions: tuple[Addition, ...]

    @property
    def complete(self) -> bool:
        return self.tip == self.checkpoint.commit


@dataclass(frozen=True, slots=True)
class PassBudget:
    commits: int
    items: int
    bytes: int

    def __post_init__(self) -> None:
        if any(type(value) is not int or value < 1 for value in (self.commits, self.items, self.bytes)):
            raise ValueError("mailbox pass budgets must be positive integers")


class _PassMeter:
    """Share verification work across all fetches of a sender pass."""

    def __init__(self, budget: PassBudget):
        self.commits, self.items, self.bytes = budget.commits, budget.items, budget.bytes


class HistoryError(MailboxError):
    """Do not use the failed history as evidence of presence or absence."""

    def __init__(self, reason: str, *, commit: str, checkpoint: Checkpoint | None,
                 additions: tuple[Addition, ...] = ()):
        self.commit = commit
        self.checkpoint = checkpoint
        self.additions = additions
        super().__init__(reason)


@dataclass(frozen=True, slots=True)
class _Change:
    path: str
    old_mode: str
    mode: str
    blob: str
    status: str


def _changes(git: cli.Git, commit: str, parent: str | None) -> Iterable[_Change]:
    refs = (parent, commit) if parent else ("--root", commit)
    raw = git.require("diff-tree", "--no-commit-id", "--no-ext-diff", "--no-textconv", "--no-renames", "-r",
                      "--raw", "-z", "--abbrev=40", *refs, "--")
    parts = raw.split(b"\0")
    if parts[-1] or len(parts) % 2 != 1:
        raise ToolError("invalid mailbox Git diff output")
    for metadata, path in zip(parts[0:-1:2], parts[1::2], strict=True):
        match = _RAW_DIFF.fullmatch(metadata)
        if not match:
            raise ToolError("invalid mailbox Git change metadata")
        old_mode, mode, blob, status = (s.decode("ascii") for s in match.groups())
        yield _Change(path.decode("utf-8", errors="surrogateescape"), old_mode, mode, blob, status)


def _object_size(git: cli.Git, oid: str) -> int:
    raw = git.require("cat-file", "-s", _oid(oid), max_output=32).strip()
    if not raw.isdigit():
        raise ToolError("invalid Git object size")
    return int(raw)


def _blob(git: cli.Git, oid: str, size: int) -> bytes:
    raw = git.require("cat-file", "blob", _oid(oid), max_output=size)
    if len(raw) != size:
        raise ToolError("mailbox blob size changed")
    return raw


def _check_parent(git: cli.Git, commit: str, parent: str | None) -> list[bytes]:
    size = _object_size(git, commit)
    if size > 128 * 1024:
        raise MailboxError("Git commit metadata exceeds the local verification bound")
    raw = git.require("cat-file", "commit", commit, max_output=size)
    header, sep, _ = raw.partition(b"\n\n")
    if not sep:
        raise MailboxError("invalid Git commit header")
    lines = header.split(b"\n")
    parents = [line[7:] for line in lines if line.startswith(b"parent ")]
    if parents != ([parent.encode("ascii")] if parent else []):
        raise MailboxError("Git commit is not the expected single-parent child")
    return lines


def _authenticate(binding: Binding, git: cli.Git, commit: str, lines: list[bytes]) -> Signer:
    sigs = [i for i, line in enumerate(lines) if line.startswith((b"gpgsig ", b"gpgsig-"))]
    if (len(sigs) != 1 or lines[sigs[0]] != _SIGNATURE
            or not any(line == b" -----END SSH SIGNATURE-----" for line in _continuation(lines, sigs[0]))):
        raise MailboxError("Git commit does not carry a recognized SSH signature block")
    code, _ = git.call("verify-commit", commit)
    if code:
        raise MailboxError("Git SSH signature is not trusted")
    status = git.require("log", "-1", "--format=%H %G? %GS %GF", commit, "--", max_output=4096).strip()
    for signer in binding.signers:
        exact = f"{commit} G {signer.principal} {signer.fingerprint}".encode("ascii")
        if status == exact:
            if signer.last_trusted_commit and not git.ancestor(commit, signer.last_trusted_commit):
                break
            return signer
    raise MailboxError("Git signature does not match an active repo principal and fingerprint")


def _continuation(lines: list[bytes], start: int) -> Iterable[bytes]:
    for line in lines[start + 1:]:
        if not line.startswith(b" "):
            break
        yield line


def _maintenance(path: str) -> bool:
    if path == "README.md":
        return True
    parts = path.split("/")
    return len(parts) > 1 and parts[0] == ".github" and all(
        part and part.isprintable() and part.lower() not in {".", "..", ".git"} for part in parts[1:]
    )


def _entry_size(binding: Binding, git: cli.Git, entry: Occupied) -> int:
    if entry.mode != "100644":
        raise MailboxError("mailbox blob is not a regular non-executable file")
    size = _object_size(git, entry.blob)
    if size > limit(binding.limits, "max_frame_bytes"):
        raise MailboxError("mailbox blob exceeds adopted frame size")
    return size


def _quarantined_additions(binding: Binding, git: cli.Git, commit: str, parent: str | None,
                           occupied: Mapping[str, Occupied], signer: Signer | None) -> dict[str, Occupied]:
    added = {}
    stream = stream_ref(binding.ref)
    for change in _changes(git, commit, parent):
        cli.check_time()
        path = change.path
        if change.status != "A" or path in occupied:
            continue
        try:
            parts = data_path(path, binding.operation_id)
        except MailboxError:
            continue
        if stream and stream[1] is not None and parts[0] != stream[1]:
            continue
        # With no authenticated signer, use the registry only to identify the slot's origin.
        source = signer or next((s for s in binding.signers if s.role == "data"
                                 and (binding.operation_id == HUB or s.instance == parts[0])), None)
        if source is not None:
            added[path] = Occupied(commit, change.blob, change.mode, binding.origin(source), quarantined=True)
    return added


def _verify(binding: Binding, git: cli.Git, commit: str, parent: str | None,
            occupied: Mapping[str, Occupied]) -> tuple[dict[str, Occupied], dict[str, int]]:
    lines = _check_parent(git, commit, parent)
    quarantine = commit in binding.quarantined_commits
    try:
        signer = _authenticate(binding, git, commit, lines)
    except MailboxError:
        if not quarantine:
            raise
        signer = None
    if quarantine:
        return _quarantined_additions(binding, git, commit, parent, occupied, signer), {}
    assert signer is not None
    if parent is None and (commit != binding.genesis or signer.role != "owner"):
        raise MailboxError("mailbox genesis is not signed by the pinned owner")
    if parent is not None and signer.role == "owner" and binding.ref != DEFAULT_REF:
        raise MailboxError("owner maintenance is root-only on shared mailbox refs")
    origin = binding.origin(signer)
    added, sizes = {}, {}
    max_items, max_bytes, _ = _limits(binding.limits)
    total = 0
    for change in _changes(git, commit, parent):
        cli.check_time()
        path = change.path
        if signer.role == "owner":
            if (not _maintenance(path) or change.status not in {"A", "M", "D"}
                    or change.old_mode not in {"000000", "100644"} or change.mode not in {"000000", "100644"}):
                raise MailboxError("owner maintenance changed a non-maintenance path or mode")
            continue
        if change.status != "A" or path in occupied or change.mode != "100644":
            raise MailboxError("mailbox data history is not append-only regular files")
        parts = data_path(path, binding.operation_id)
        if binding.operation_id != HUB and parts[0] != signer.instance:
            raise MailboxError("Git signer is not authorized for the candidate instance path")
        if len(added) >= max_items:
            raise MailboxError("Git data commit exceeds adopted item limit")
        entry = Occupied(commit, change.blob, change.mode, origin)
        size = _entry_size(binding, git, entry)
        total += size
        if total > max_bytes:
            raise MailboxError("Git data commit exceeds adopted byte limit")
        added[path], sizes[path] = entry, size
    if signer.role == "data" and not added:
        raise MailboxError("empty Git data commit")
    return added, sizes


def _checkpoint(binding: Binding, checkpoint: Checkpoint | None) -> None:
    if checkpoint is None:
        return
    _oid(checkpoint.commit)
    if ((checkpoint.repo_id, checkpoint.genesis, checkpoint.ref) != (binding.repo_id, binding.genesis, binding.ref)
            or not checkpoint.skipped <= binding.quarantined_commits):
        raise MailboxError("mailbox checkpoint belongs to different repo pins or quarantine history")


def verify_commit(binding: Binding, commit: str, *, checkpoint: Checkpoint | None) -> tuple[Checkpoint, tuple[Addition, ...]]:
    """Verify one locally available next commit under the same rules as fetch_verified."""
    _checkpoint(binding, checkpoint)
    git = binding.git()
    occupied = dict(checkpoint.occupied) if checkpoint else {}
    parent = checkpoint.commit if checkpoint else None
    entries, sizes = _verify(binding, git, commit, parent, occupied)
    occupied.update(entries)
    skipped = set(checkpoint.skipped) if checkpoint else set()
    if commit in binding.quarantined_commits:
        skipped.add(commit)
    additions = tuple(Addition(path, entries[path], _blob(git, entries[path].blob, size)) for path, size in sizes.items())
    return Checkpoint(binding.repo_id, binding.genesis, commit, occupied, frozenset(skipped), binding.ref), additions


def fetch_verified(binding: Binding, *, checkpoint: Checkpoint | None, budget: PassBudget | None = None,
                   _meter: _PassMeter | None = None) -> VerifiedFetch:
    """Fetch the exact pinned ref; verify linear ancestry and return only whole commits.

    The checkpoint and its index are trusted caller data. On HistoryError its partial
    checkpoint/additions identify the last trusted boundary, not the remote tip.
    A pass-budget stop is not a history error and never demonstrates absence.
    """
    _checkpoint(binding, checkpoint)
    git = binding.git()
    budget = budget or binding.budget
    if _meter is not None and not _meter.commits:
        raise ToolError("mailbox verification budget spent")
    incoming = "refs/mailbox/incoming/" + uuid4().hex
    try:
        git.require("fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
                    "--no-auto-maintenance", "--", cli.remote_arg(binding.remote), f"{binding.ref}:{incoming}",
                    remote=binding.remote)
        tip = _oid(git.require("rev-parse", "--verify", incoming, max_output=64).decode("ascii").strip())
        # Keep the last fetched tip for negotiation only; trust still comes from the checkpoint.
        git.require("update-ref", "--no-deref", "refs/mailbox/seen", tip)
    except BaseException:
        # Best effort within the deadline; the exclusive owner can discard stale staging.
        try:
            git.require("update-ref", "--no-deref", "-d", incoming)
        except (ToolError, OSError):
            pass
        raise
    else:
        git.require("update-ref", "--no-deref", "-d", incoming)
    base = checkpoint.commit if checkpoint else binding.genesis
    if not git.ancestor(base, tip):
        raise HistoryError("mailbox remote history rewound or diverged", commit=tip, checkpoint=checkpoint)
    span = f"{base}..{tip}"
    n = int(git.require("rev-list", "--first-parent", "--count", span, "--", max_output=32))
    commits = min(budget.commits, _meter.commits) if _meter is not None else budget.commits
    take = min(n, commits - int(checkpoint is None))
    chain = git.require("rev-list", "--first-parent", "--reverse", f"--max-count={take}",
                        f"--skip={n - take}", span, "--").decode("ascii").splitlines() if take else []
    if checkpoint is None:
        chain.insert(0, base)
    elif binding.quarantined_commits - checkpoint.skipped:
        for oid in sorted(binding.quarantined_commits - checkpoint.skipped):
            # Quarantining an already accounted-for commit requires an owner rebuild.
            code, _ = git.call("cat-file", "-e", oid + "^{commit}")
            if code == 0 and git.ancestor(oid, base):
                raise HistoryError("quarantine changed behind the mailbox checkpoint", commit=oid, checkpoint=checkpoint)
    occupied = dict(checkpoint.occupied) if checkpoint else {}
    skipped = set(checkpoint.skipped) if checkpoint else set()
    last = checkpoint.commit if checkpoint else None
    retained: list[Addition] = []
    total = 0

    def snapshot() -> Checkpoint | None:
        return Checkpoint(binding.repo_id, binding.genesis, last, occupied, frozenset(skipped), binding.ref) if last else None

    for oid in chain:
        if _meter is not None:
            _meter.commits -= 1
        try:
            entries, sizes = _verify(binding, git, oid, last, occupied)
            size = sum(sizes.values())
            if len(retained) + len(sizes) > budget.items or total + size > budget.bytes:
                break
            if _meter is not None:
                if _meter.items < len(sizes) or _meter.bytes < size:
                    break
                _meter.items -= len(sizes)
                _meter.bytes -= size
            additions = [Addition(path, entries[path], _blob(git, entries[path].blob, size)) for path, size in sizes.items()]
        except MailboxError as exc:
            raise HistoryError(str(exc), commit=oid, checkpoint=snapshot(), additions=tuple(retained)) from None
        occupied.update(entries)
        retained.extend(additions)
        total += size
        last = oid
        if oid in binding.quarantined_commits:
            skipped.add(oid)
    verified = snapshot()
    assert verified is not None  # Genesis is always verified before a possible pass-budget stop.
    return VerifiedFetch(tip, verified, tuple(retained))


def read_addition(binding: Binding, checkpoint: Checkpoint, path: str) -> Addition | None:
    """Read an original trusted blob by OID, not by looking at the latest Git tree."""
    _checkpoint(binding, checkpoint)
    entry = checkpoint.occupied.get(path)
    if entry is None or entry.quarantined:
        return None
    git = binding.git()
    return Addition(path, entry, _blob(git, entry.blob, _entry_size(binding, git, entry)))


class ScanFinding(MailboxError):
    def __init__(self) -> None:
        super().__init__("mailbox secret scan found a prohibited value", code="SECRET_DETECTED")


def _strings(value: Any) -> Iterable[bytes]:
    if isinstance(value, str):
        yield value.encode("utf-8")
    elif isinstance(value, dict):
        for child in value.values():
            yield from _strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from _strings(child)


def scan_files(files: Mapping[str, bytes], *, scanner: Scanner, limits: Limits) -> None:
    """Scan exact wire bytes and each decoded string value independently, fail closed."""
    max_items, max_bytes, _ = _limits(limits)
    if not files or len(files) > max_items or sum(map(len, files.values())) > max_bytes:
        raise MailboxError("mailbox scan exceeds adopted commit bounds")
    inputs = []
    for raw in files.values():
        frame = parse(raw, limits)
        inputs.append(raw)
        inputs.extend(_strings(frame.envelope))
        inputs.extend(_strings(frame.payload))
    _scan(tuple(inputs), scanner)


def _scan(inputs: tuple[bytes, ...], scanner: Scanner) -> None:
    try:
        clean = scanner(inputs)
    except Exception:
        raise ToolError("mailbox scanner failed") from None
    if clean is False:
        raise ScanFinding()
    if clean is not True:
        raise ToolError("mailbox scanner returned no valid verdict")


def inspect_submission(addition: Addition, *, tuples: Tuples, limits: Limits) -> Frame:
    """Route a verified source blob for replay lookup before codec or age checks."""
    if addition.entry.quarantined or addition.entry.origin.operation_id == HUB:
        raise MailboxError("not a trusted candidate publication")
    frame = parse(addition.raw, limits)
    route(frame, addition.entry.origin, addition.path, tuples)
    return frame


def read_hub(addition: Addition, *, codecs: Codec, tuples: Tuples, limits: Limits, scanner: Scanner) -> Frame:
    """Decode a verified hub frame. This is not closure, revocation or adoption approval."""
    origin = addition.entry.origin
    if addition.entry.quarantined or origin.operation_id != HUB:
        raise MailboxError("not a trusted hub publication")
    frame = decode_frame(addition.raw, origin=origin, path=addition.path, codecs=codecs, tuples=tuples, limits=limits)
    scan_files({addition.path: addition.raw}, scanner=scanner, limits=limits)
    return frame


@dataclass(frozen=True, slots=True)
class CorrelatedResult:
    source: Addition
    publication: Addition
    frame: Frame = field(repr=False)


def candidate_path_digest(source_path: str, *, source: Binding | None = None) -> str:
    """Hash the exact candidate path, adding the logical stream ID for shared refs."""
    instance, *_ = candidate_slot(source_path)
    stream = stream_ref(source.ref) if source else None
    if stream and stream[1] != instance:
        raise MailboxError("candidate path is not on the pinned producer ref")
    return digest((f"{source.repo_id}\n{source_path}" if stream else source_path).encode("utf-8"))


def result_path(producer: str, instance: str, source_path: str, *, source: Binding | None = None) -> str:
    if candidate_slot(source_path)[0] != instance or (source and source.operation_id != producer):
        raise MailboxError("result route differs from the pinned candidate route")
    slot = candidate_path_digest(source_path, source=source).removeprefix("sha256:")
    return f"receipts/{_id(producer)}/{_id(instance)}/{slot}.json"


def _source_pin(binding: Binding, origin: Origin) -> None:
    if (origin.repo_id, origin.operation_id) != (binding.repo_id, binding.operation_id) or not any(
            s.role == "data" and binding.origin(s) == origin for s in binding.signers):
        raise MailboxError("verified source is not from the pinned producer stream", code="FORBIDDEN")


def _correlate(publication: Addition, source: Addition, original: Frame, *, codecs: Codec,
               tuples: Tuples, limits: Limits, scanner: Scanner, binding: Binding | None = None) -> CorrelatedResult:
    origin = source.entry.origin
    expected = result_path(origin.operation_id, origin.instance, source.path, source=binding)
    token = path_token(origin.repo_id, source.path)
    frame = read_hub(publication, codecs=codecs, tuples=tuples, limits=limits, scanner=scanner)
    p = frame.payload
    if (publication.path != expected or p.get("result_id") != "result." + token
            or p.get("submission_digest") != digest(source.raw)):
        raise MailboxError("signed result does not correlate to the pinned source publication", code="DIGEST_MISMATCH")
    if p["disposition"] == "admitted":
        record = original.payload
        expected_receipt = {"receipt_id": "receipt." + token, "idempotency_key": record.get("idempotency_key"),
                            "candidate_id": record.get("candidate_id"), "owner_operation_id": origin.operation_id,
                            "recipient_operation_id": HUB, "source_revision": record.get("source_revision"),
                            "payload_digest": digest(original.payload_bytes)}
        if any(value is None or p["receipt"].get(key) != value for key, value in expected_receipt.items()):
            raise MailboxError("signed admission receipt does not match the source", code="DIGEST_MISMATCH")
    return CorrelatedResult(source, publication, frame)


def read_results(additions: Iterable[Addition], intents: Iterable[Addition], *, codecs: Codec,
                 tuples: Tuples, limits: Limits, scanner: Scanner,
                 source: Binding | None = None) -> tuple[CorrelatedResult, ...]:
    """Match verified hub results to one pinned source stream (legacy layout when omitted)."""
    shared = source is not None and source.ref != DEFAULT_REF
    if shared:
        codecs = shared_codec(codecs)
    sources: dict[str, Addition] = {}
    for intent in intents:
        origin = intent.entry.origin
        if source is not None:
            _source_pin(source, origin)
        path = result_path(origin.operation_id, origin.instance, intent.path, source=source)
        other = sources.setdefault(path, intent)
        if (other.entry.origin.repo_id, other.raw) != (origin.repo_id, intent.raw):
            raise MailboxError("ambiguous source mailbox result correlation")
    results: dict[str, CorrelatedResult] = {}
    for publication in additions:
        intent = sources.get(publication.path)
        if intent is None:
            continue
        prior = results.get(publication.path)
        if prior:
            if prior.publication != publication:
                raise MailboxError("conflicting verified results at one hub path")
            continue
        original = inspect_submission(intent, tuples=source.tuples if source else tuples,
                                      limits=source.limits if source else limits)
        result = _correlate(publication, intent, original, codecs=codecs, tuples=tuples,
                            limits=limits, scanner=scanner, binding=source)
        if shared and result.frame.payload["disposition"] == "admitted":
            # A refusal is bound by path and submission digest; its source may be refused for failing this decode.
            decode_frame(intent.raw, origin=intent.entry.origin, path=intent.path, codecs=codecs,
                         tuples=source.tuples, limits=source.limits)
        results[publication.path] = result
    return tuple(results.values())


@dataclass(frozen=True, slots=True)
class Remediation:
    admitted: AdmissionLookup
    prior_result: Addition | None = None
    owner_approved: bool = False  # Local sender action; not asserted by the wire.


def _validate_revision(binding: Binding, checkpoint: Checkpoint, path: str, current: Frame, origin: Origin,
                       remediation: Remediation | None, *, codecs: Codec, scanner: Scanner) -> None:
    instance, _, _, candidate_id, revision = candidate_slot(path)
    if revision == 1:
        return
    prior_path = candidate_path(instance, current.payload["occurred_at"], candidate_id, revision - 1)
    entry = checkpoint.occupied.get(prior_path)
    if remediation is None or entry is None or remediation.admitted(origin, candidate_id, current.payload["idempotency_key"]) is not False:
        raise MailboxError("candidate revision requires a known unadmitted original and remediation evidence")
    git = binding.git()
    raw = _blob(git, entry.blob, _entry_size(binding, git, entry))
    original = parse(raw, binding.limits)
    route(original, entry.origin, prior_path, binding.tuples)
    if original.payload_bytes != current.payload_bytes:
        raise MailboxError("candidate remediation changed the original candidate bytes", code="DIGEST_MISMATCH")
    try:
        issued = utc(original.envelope.get("issued_at"))
    except MailboxError:
        issued = None
    if issued == utc(current.envelope.get("issued_at")):
        raise MailboxError("candidate remediation must pin a new issue time")
    if entry.quarantined:
        if entry.commit not in binding.quarantined_commits or entry.commit not in checkpoint.skipped:
            raise MailboxError("candidate remediation has no pinned quarantine evidence")
        return
    if remediation.prior_result is None:
        raise MailboxError("candidate remediation requires a signed refusal")
    results = read_results((remediation.prior_result,), (Addition(prior_path, entry, raw),),
                           codecs=codecs, tuples=binding.tuples, limits=binding.limits, scanner=scanner, source=binding)
    if not results:
        raise MailboxError("signed refusal is not in the pinned result slot", code="DIGEST_MISMATCH")
    if results[0].frame.payload["disposition"] != "rejected" or results[0].frame.payload["code"] not in {"EXPIRED", "UNSUPPORTED_CONTRACT"}:
        raise MailboxError("signed result does not permit candidate remediation")


def verify_remediation(binding: Binding, checkpoint: Checkpoint, addition: Addition, *, remediation: Remediation,
                       codecs: Codec, scanner: Scanner) -> None:
    """Receiver-side B1 check; local admission lookup must fail closed on unknown."""
    _checkpoint(binding, checkpoint)
    inspect_submission(addition, tuples=binding.tuples, limits=binding.limits)
    origin = addition.entry.origin
    _source_pin(binding, origin)
    if binding.ref != DEFAULT_REF:
        codecs = shared_codec(codecs)
    frame = decode_frame(addition.raw, origin=origin, path=addition.path, tuples=binding.tuples,
                         limits=binding.limits, codecs=codecs)
    _validate_revision(binding, checkpoint, addition.path, frame, origin, remediation, codecs=codecs, scanner=scanner)


@dataclass(frozen=True, slots=True)
class SigningKey:
    principal: str
    key: Path
    committer_email: str

    def __post_init__(self) -> None:
        cli._absolute(self.key)
        if not re.fullmatch(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9.-]+", self.committer_email):
            raise ValueError("invalid mailbox committer email")


@dataclass(frozen=True, slots=True)
class Prepared:
    origin: Origin
    base: str
    commit: str
    files: tuple[tuple[str, bytes], ...] = field(repr=False)


def prepare_commit(binding: Binding, base: VerifiedFetch, files: Mapping[str, bytes], *, signing: SigningKey,
                   codecs: Codec, scanner: Scanner, now: datetime,
                   remediations: Mapping[str, Remediation] | None = None) -> Prepared:
    """Stage exact checked blobs into a fresh index, scan, sign; does not push."""
    _checkpoint(binding, base.checkpoint)
    if not base.complete:
        raise MailboxError("mailbox preparation requires a fully verified remote tip")
    files = dict(files)
    max_items, max_bytes, _ = _limits(binding.limits)
    if not files or len(files) > max_items or sum(map(len, files.values())) > max_bytes:
        raise MailboxError("mailbox publication exceeds adopted commit bounds")
    eligible = [s for s in binding.signers if s.principal == signing.principal and s.role == "data" and s.last_trusted_commit is None]
    if not eligible or len({s.instance for s in eligible}) != 1:
        raise MailboxError("no unambiguous active mailbox origin for signing key")
    origin = binding.origin(eligible[0])
    if binding.ref != DEFAULT_REF:
        codecs = shared_codec(codecs)
    for path, raw in files.items():
        if path in base.checkpoint.occupied:
            raise MailboxError("mailbox publication path already occupied")
        frame = decode_frame(raw, origin=origin, path=path, tuples=binding.tuples,
                             limits=binding.limits, codecs=codecs, now=now)
        if origin.operation_id != HUB and candidate_slot(path)[-1] > 1:
            remediation = (remediations or {}).get(path)
            if remediation is None or remediation.owner_approved is not True:
                raise MailboxError("candidate remediation requires explicit owner action")
            _validate_revision(binding, base.checkpoint, path, frame, origin, remediation, codecs=codecs, scanner=scanner)
    scan_files(files, scanner=scanner, limits=binding.limits)
    git = binding.git()
    with TemporaryDirectory(prefix="mailbox-index-", dir=binding.directory) as root:
        env = {"GIT_INDEX_FILE": str(Path(root) / "index"), "GIT_AUTHOR_NAME": signing.principal,
               "GIT_COMMITTER_NAME": signing.principal, "GIT_AUTHOR_EMAIL": signing.committer_email,
               "GIT_COMMITTER_EMAIL": signing.committer_email}
        git.require("read-tree", _oid(base.tip), extra_env=env)
        entries = bytearray()
        for path, raw in sorted(files.items()):
            blob = _oid(git.require("hash-object", "-w", "--stdin", data=raw, max_output=64).decode("ascii").strip())
            entries.extend(f"100644 {blob}\t{path}\0".encode("ascii"))
        git.require("update-index", "-z", "--index-info", data=bytes(entries), extra_env=env)
        tree = _oid(git.require("write-tree", extra_env=env, max_output=64).decode("ascii").strip())
        commit = _oid(git.require("commit-tree", tree, "-p", base.tip, "-S", "-m", "Mailbox publication",
                                  extra_config=(f"user.signingKey={signing.key}",), extra_env=env,
                                  max_output=64).decode("ascii").strip())
    prepared = Prepared(origin, base.tip, commit, tuple(sorted(files.items())))
    _check_prepared(binding, prepared, base.checkpoint)
    return prepared


def _check_prepared(binding: Binding, prepared: Prepared, base: Checkpoint | None) -> None:
    if _oid(prepared.commit) in binding.quarantined_commits or prepared.origin.repo_id != binding.repo_id:
        raise MailboxError("prepared commit is quarantined or for a different mailbox")
    if base is not None and base.commit != prepared.base:
        raise MailboxError("prepared commit parent does not match verified base")
    git = binding.git()
    added, sizes = _verify(binding, git, prepared.commit, _oid(prepared.base), base.occupied if base else {})
    contents = tuple(sorted((path, _blob(git, added[path].blob, size)) for path, size in sizes.items()))
    if not contents or contents != prepared.files or any(entry.origin != prepared.origin for entry in added.values()):
        raise MailboxError("prepared commit does not match immutable intent bytes and origin")


@dataclass(frozen=True, slots=True)
class Observation:
    status: str  # published, absent, conflict, unobserved
    verified: VerifiedFetch | None = None
    mode: str | None = None  # exact_commit or matching_paths
    reason: str | None = None
    blocked_commit: str | None = None


def observe_publication(binding: Binding, prepared: Prepared, *, checkpoint: Checkpoint | None,
                        budget: PassBudget | None = None, _meter: _PassMeter | None = None) -> Observation:
    """Only a fully verified remote ref can show presence, absence, or conflict."""
    if (prepared.origin.repo_id, prepared.origin.operation_id) != (binding.repo_id, binding.operation_id) or not prepared.files:
        raise MailboxError("publication intent belongs to a different or empty mailbox")
    try:
        fetched = fetch_verified(binding, checkpoint=checkpoint, budget=budget, **({"_meter": _meter} if _meter else {}))
        return _observe_verified(binding, prepared, fetched)
    except HistoryError as exc:
        return Observation("unobserved", reason=str(exc), blocked_commit=exc.commit)
    except (MailboxError, ToolError, OSError):
        return Observation("unobserved", reason="mailbox ref or verified objects unavailable")


def _observe_verified(binding: Binding, prepared: Prepared, fetched: VerifiedFetch) -> Observation:
    _checkpoint(binding, fetched.checkpoint)
    if not fetched.complete:
        return Observation("unobserved", fetched, reason="mailbox verification pass budget exhausted")
    git = binding.git()
    found = []
    for path, raw in prepared.files:
        entry = fetched.checkpoint.occupied.get(path)
        if entry is None:
            continue
        if (entry.quarantined or entry.origin != prepared.origin or _entry_size(binding, git, entry) != len(raw)
                or _blob(git, entry.blob, len(raw)) != raw):
            return Observation("conflict", fetched)
        found.append(entry)
    if len(found) == len(prepared.files):
        mode = "exact_commit" if all(entry.commit == prepared.commit for entry in found) else "matching_paths"
        return Observation("published", fetched, mode)
    return Observation("conflict" if found else "absent", fetched)


@dataclass(frozen=True, slots=True)
class Reparent:
    signing: SigningKey
    codecs: Codec
    scanner: Scanner
    persist: Callable[[Prepared], None]
    remediations: Mapping[str, Remediation] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PublishResult:
    prepared: Prepared
    observation: Observation
    attempts: int


def _push(binding: Binding, prepared: Prepared) -> bool:
    """Return True only for a definite non-fast-forward (never for timeout/unknown)."""
    try:
        code, raw = binding.git().call("push", "--porcelain", "--no-verify", "--no-follow-tags", "--", cli.remote_arg(binding.remote),
                                       f"{_oid(prepared.commit)}:{binding.ref}", remote=binding.remote)
    except ToolError:
        return False
    lines = (line.split(b"\t") for line in raw.splitlines())
    refspec = f"{prepared.commit}:{binding.ref}".encode("ascii")
    return code != 0 and any(len(fields) == 3 and fields[:2] == [b"!", refspec]
                             and fields[2] in (b"[rejected] (non-fast-forward)", b"[rejected] (fetch first)")
                             for fields in lines)


def publish(binding: Binding, prepared: Prepared, *, checkpoint: Checkpoint | None,
            clock: Callable[[], datetime] = _now, reparent: Reparent | None = None,
            budget: PassBudget | None = None) -> PublishResult:
    """Observe before pushing and after every attempt. Caller must already persist `prepared`.

    After a definite non-fast-forward only, optionally re-sign the exact intent on
    the newly verified tip, persist the new OID via the callback, and push once more.
    """
    first = observe_publication(binding, prepared, checkpoint=checkpoint, budget=budget)
    if first.status != "absent":
        return PublishResult(prepared, first, 0)
    assert first.verified is not None
    prior = first.verified.checkpoint
    if not binding.git().ancestor(_oid(prepared.base), prior.commit):
        return PublishResult(prepared, Observation("unobserved", first.verified,
                                                   reason="prepared base is not reachable from the verified ref"), 0)
    _check_prepared(binding, prepared, prior if prior.commit == prepared.base else None)
    if prepared.origin.operation_id != HUB:
        for _, raw in prepared.files:
            check_age(parse(raw, binding.limits), clock(), binding.limits)
    nff = _push(binding, prepared)
    observed = observe_publication(binding, prepared, checkpoint=prior, budget=budget)
    if not nff or reparent is None or observed.status != "absent":
        return PublishResult(prepared, observed, 1)
    assert observed.verified is not None
    if observed.verified.tip == prepared.base:
        return PublishResult(prepared, observed, 1)
    replacement = prepare_commit(binding, observed.verified, dict(prepared.files), signing=reparent.signing,
                                 codecs=reparent.codecs, scanner=reparent.scanner, now=clock(),
                                 remediations=reparent.remediations)
    if replacement.origin != prepared.origin or replacement.files != prepared.files:
        raise MailboxError("re-parent changed the immutable mailbox intent")
    reparent.persist(replacement)
    if replacement.origin.operation_id != HUB:
        for _, raw in replacement.files:
            check_age(parse(raw, binding.limits), clock(), binding.limits)
    _push(binding, replacement)
    observed_again = observe_publication(binding, replacement, checkpoint=observed.verified.checkpoint, budget=budget)
    return PublishResult(replacement, observed_again, 2)


def workflow_asset() -> bytes:
    """Owner-installable static Actions workflow; reading it has no remote effects."""
    return package_files("operationkit").joinpath("mailbox_assets", "mailbox.yml").read_bytes()