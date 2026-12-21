"""Operation-owned, caller-invoked Experience sender (no timer or Work sweep)."""
from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import sqlite3
import stat
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from time import monotonic
from typing import Any, Generic, Protocol, TypeAlias, TypeVar

from . import _experience_journal as jn
from . import _mailbox_cli as cli
from . import mailbox as m
from ._mailbox_frames import CANDIDATE, HUB, HUB_REF, RESULT, _id, decode_frame, digest, parse, shared_codec, utc
from .canonical import canonical, sha256
from .core import AdoptedCore
from .versions import SchemaRegistryBuilder, UnsupportedContract

EventSource = TypeVar("EventSource", contravariant=True)
Source = TypeVar("Source")
FieldValue: TypeAlias = str | int | bool | None
CodecPin: TypeAlias = tuple[str, str, str]  # profile, record type, exact version
# Validator(schema, record): return None or raise ValueError / mailbox.MailboxError.
SchemaValidator: TypeAlias = Callable[[dict[str, Any], Any], None]
Codec: TypeAlias = Callable[[str, str, str, dict[str, Any]], None]
MAX_TRIGGER_SECONDS = 60.0  # Caller ceiling for flush; binding may set less.


class State(StrEnum):
    DISABLED = "disabled"
    OK = "ok"
    NO_SNAPSHOT = "no_snapshot"
    BUSY = "busy"
    DEFERRED = "deferred"
    HELD = "held"
    CONFIG_ERROR = "config_error"


class CaptureState(StrEnum):
    DISABLED = "disabled"
    SKIPPED = "skipped"
    CAPTURED = "captured"  # Durable locator, not publication or admission.
    DEFERRED = "deferred"  # Capture not established; safe to replay locator.
    CONFIG_ERROR = "config_error"


@dataclass(frozen=True, slots=True)
class Policy:
    extractor_version: str
    redaction_version: str
    compiled: object = field(repr=False)


@dataclass(frozen=True, slots=True)
class EventRef:
    key: str  # Local stable event/revision dedup key.
    source_digest: str
    eligible_at: datetime  # Operation's activation-fence basis, UTC.
    locator: str = field(repr=False)  # Bounded opaque locator, not wire/logs.


@dataclass(frozen=True, slots=True)
class Skip:
    code: str  # Stable normal skip.


@dataclass(frozen=True, slots=True)
class Hold:
    code: str  # Stable non-sensitive permanent/quarantined condition.


@dataclass(frozen=True, slots=True)
class Defer:
    code: str  # Stable non-sensitive incomplete-proof/tool condition.


@dataclass(frozen=True, slots=True)
class Evidence:
    slot: str  # Closed per-policy slot used in the opaque artifact ID.
    facts_text: str = field(repr=False)
    rows: tuple[tuple[tuple[str, FieldValue], ...], ...] = field(default=(), repr=False)


@dataclass(frozen=True, slots=True)
class Account:
    """Verified material; Kit takes source_revision from source_record['source_revision']."""

    source_event_id: str  # Opaque stable producer-provenance ID.
    source_record: Mapping[str, Any] = field(repr=False)  # ExperienceSourceReference.
    proof_digest: str  # Private digest of the exact verified local proof pins.
    occurred_at: datetime
    category: str
    outcome_state: str
    evaluation_state: str
    classification: str
    semantic_term_ids: tuple[str, ...]
    summary: str = field(repr=False)
    observation: str = field(repr=False)
    evidence: tuple[Evidence, ...] = field(repr=False)
    mask_roots: tuple[tuple[Path, str], ...] = field(default=(), repr=False)


class Adapter(Protocol[EventSource]):
    def load_policy(self, raw: bytes) -> Policy: ...

    def capture(self, event_source: EventSource, *, deadline: float) -> EventRef | Skip | Defer:
        """Return committed locator/fence pins only, before policy loading."""
        ...

    def extract(self, ref: EventRef, *, instance_id: str, policy: Policy,
                deadline: float) -> Account | Skip | Hold | Defer:
        """Defer means incomplete locator-specific proof; raise on a global outage."""
        ...

    def check(self, payload: Mapping[str, Any], *, policy: Policy) -> None:
        """Validate the assembled disclosure against closed policy; ValueError holds it."""
        ...


@dataclass(frozen=True, slots=True)
class Settings:
    operation_id: str
    state_dir: Path = field(repr=False)  # Private absolute directory; binding.json inside.
    policy_path: Path = field(repr=False)
    load_core: Callable[[], AdoptedCore] = field(repr=False)
    validate: SchemaValidator = field(repr=False)  # Raise on invalid, return None on success.
    clock: Callable[[], datetime] = field(repr=False)  # Fresh aware UTC for evidence and TTL.
    historical_codecs: Callable[[], SchemaRegistryBuilder] | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class FlushReport:
    state: State
    observed_at: datetime | None = None
    reasons: tuple[tuple[str, int], ...] = ()  # Includes admitted and rejected(CODE).
    ready: int | None = None  # None = no trusted snapshot, not zero.
    unresolved: int | None = None
    held: int | None = None
    awaiting_result: int | None = None
    oldest_unresolved_at: datetime | None = None
    home_checkpoint: str | None = None
    hub_checkpoint: str | None = None
    home_observation: str | None = None  # published/absent/conflict/unobserved


@dataclass(frozen=True, slots=True)
class RecordOutcome:
    state: CaptureState
    reason: str | None = None
    delivery: FlushReport | None = None  # Can be CONFIG_ERROR after CAPTURED.


@dataclass(frozen=True, slots=True)
class Alert:
    incident_id: str  # Stable opaque notice key, not a Work/project ID.
    code: str
    consecutive_failures: int


class Notify(Protocol):
    def __call__(self, alert: Alert, *, deadline: float) -> bool:
        """True only for confirmed delivery (including retained duplicate)."""
        ...


def build_codec(core: AdoptedCore, *, exact: Iterable[CodecPin],
                validator: SchemaValidator, historical: SchemaRegistryBuilder | None = None) -> Codec:
    """Install exact adopted and explicitly supplied historical codecs; no fallback."""
    pins = tuple(exact)
    if not pins or len(set(pins)) != len(pins):
        raise ValueError("duplicate or absent exact codec pins")
    kinds = {kind for _, kind, _ in pins}
    adopted = SchemaRegistryBuilder.from_adopted_core(core, sorted(kinds), validator).build()
    old = historical.build() if historical is not None else None
    selected = {}
    for profile, kind, version in pins:
        if version in adopted.versions(profile, kind):
            selected[profile, kind, version] = adopted
        elif old is not None and version in old.versions(profile, kind):
            selected[profile, kind, version] = old
        else:
            raise UnsupportedContract(profile, kind, version, adopted.versions(profile, kind))

    def validate(profile: str, kind: str, version: str, record: dict[str, Any]) -> None:
        registry = selected.get((profile, kind, version))
        if registry is None:
            raise UnsupportedContract(profile, kind, version, frozenset(
                v for p, k, v in selected if (p, k) == (profile, kind)))
        if registry.validate(profile, kind, version, (version,), record) is not None:
            raise ValueError("Experience schema validator must return None")

    return validate


_KEYS = frozenset("""password passwd pwd secret token api_key apikey api-key access_token refresh_token
client_secret authorization github_token gh_token anthropic_api_key openai_api_key typesafe_api_key
aws_access_key_id aws_secret_access_key secret_key private_key session_token secret_access_key pgpassword""".split())
_ASSIGNMENT = re.compile(r'''(?<![a-zA-Z0-9_\-])(?P<q>(?:(?<!\\)\\*['"])?)(?P<key>[a-zA-Z0-9_-]+)(?P=q)[ \t]*(?P<op>[=:])[ \t]*''')
_LINE_DELIMITER = re.compile(r"[\r\n,;}\]]")
_TOKEN_DELIMITER = re.compile(r"[\s,;}\]]")
_CONTINUATION = re.compile(r"[ \t]*\\[ \t]*(?:\r?\n|$)")
# Consume a whole non-email word once rather than retrying at each character.
_EMAIL = re.compile(r"[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+(@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+)?")


def _mask_assignments(text: str) -> str:
    pieces: list[str] = []
    end = 0
    while match := _ASSIGNMENT.search(text, end):
        key = match["key"].lower()
        suffixes = {name for name in _KEYS if key == name or key.endswith(("_" + name, "-" + name))}
        start = match.end()
        if not suffixes:
            pieces.append(text[end:start])
            end = start
            continue
        head = text[max(0, match.start() - 2):match.start()]
        outer = head[-1] if not match["q"] and head.endswith(("'", '"')) else ""
        if match["q"].startswith("\\") or head.endswith(('\\"', "\\'")):
            raise ValueError("escaped secret assignment")
        first = text[start:start + 1]
        if match["op"] == "=" and first in ("=", ">"):
            raise ValueError("ambiguous secret assignment operator")
        closing = first if first in ("'", '"') else ""
        quote = closing or outer
        after = None
        if quote:
            stop = start + bool(closing)
            while stop < len(text) and text[stop] not in "\r\n" and text[stop] != quote:
                if text[stop] == "\\":
                    stop += 1
                    if stop >= len(text) or text[stop] in "\r\n":
                        raise ValueError("continued secret assignment")
                stop += 1
            if stop >= len(text) or text[stop] != quote or stop == start:
                raise ValueError("unterminated or empty quoted secret assignment")
            after = stop + 1
            if closing:
                stop = after
                if outer and text[after:after + 1] == outer:
                    after += 1
            if after < len(text) and text[after] not in " \t\r\n,;}]":
                raise ValueError("concatenated secret assignment")
        else:
            delimiter = _LINE_DELIMITER if match["op"] == ":" or "authorization" in suffixes else _TOKEN_DELIMITER
            boundary = delimiter.search(text, start)
            stop = boundary.start() if boundary else len(text)
            if stop == start or any(c in text[start:stop] for c in "'\"\\"):
                raise ValueError("missing or ambiguous secret assignment value")
        if _CONTINUATION.match(text, stop if after is None else after):
            raise ValueError("continued secret assignment")
        pieces.extend((text[end:start], closing, "<SECRET>", closing))
        end = stop
    return "".join(pieces) + text[end:]


def mask_text(text: str, *, roots: tuple[tuple[Path, str], ...] = ()) -> str:
    """Deterministic masks only; raise ValueError on ambiguous assignment syntax."""
    if not isinstance(text, str):
        raise ValueError("Experience mask requires text")
    text = _mask_assignments(text)
    # One pass prevents substituted placeholders from becoming further matches.
    prefixes = {}
    for path, label in roots:
        raw = str(path)
        if (not path.is_absolute() or path == Path("/") or ".." in path.parts
                or label not in ("<HOME>", "<WORKTREE>") or any(c in raw for c in "\0\r\n")
                or (raw in prefixes and prefixes[raw] != label)):
            raise ValueError("invalid Experience mask root")
        prefixes[raw] = label
    if prefixes:
        options = "|".join(map(re.escape, sorted(prefixes, key=lambda p: (-len(p), p))))
        text = re.sub(r"(?:(?<![\w./~%+\-])|(?<=file://)|(?<=-[IL]))(?:" + options + r")(?![\w~%+\-]|\.[\w.])", lambda r: prefixes[r[0]], text)
    return _EMAIL.sub(lambda r: "<EMAIL>" if r[1] else r[0], text)


_BUDGET = m.PassBudget(128, 256, 17 * 1024 * 1024)
_CODECS = (("interop", "InterOpsEnvelope"), ("experience", "ExperienceCandidate"),
           ("experience", "ExperienceMailboxResult"), ("experience", "ExperienceDeliveryReceipt"))
_TUPLE_FIELDS = ("message_kind", "purpose", "payload_type", "action", "resource_kind", "scope", "resource_id")
_GRANT_FIELDS = ("sender_operation_id", "recipient_operation_id", "action", "purpose")
_BINDING_BYTES = 128 * 1024
_POLICY_BYTES = 256 * 1024
_LOCATOR_BYTES = 4096
_LOCATORS_PER_PASS = 64
_DEFAULT_TRIGGER_SECONDS = 30.0
_POST_PUSH_OBSERVATION_SECONDS = 6.0  # Within transport, separate from the notice reserve.
_LOG = logging.getLogger(__name__)


class _ConfigError(ValueError):
    pass


def _object(value: Any, keys: str, *, optional: str = "") -> dict:
    required = set(keys.split())
    if type(value) is not dict or not required <= value.keys() <= required | set(optional.split()):
        raise ValueError("unexpected binding fields")
    return value


def _array(value: Any) -> list:
    if type(value) is not list:
        raise ValueError("expected binding array")
    return value


def _string(value: Any, *, maximum: int = 512) -> str:
    if type(value) is not str or not value or len(value.encode("utf-8")) > maximum or any(c in value for c in "\0\r\n"):
        raise ValueError("invalid nonempty binding string")
    return value


def _path(value: Any) -> Path:
    raw = _string(value, maximum=4096)
    path = Path(raw)
    if path.anchor != "/" or ".." in path.parts or path == Path("/") or str(path) != raw:
        raise ValueError("expected a canonical absolute path")
    return path


def _number(value: Any) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError("expected positive finite seconds")
    return float(value)


def _seconds(raw: dict) -> float:
    seconds = _number(raw.get("trigger_seconds", _DEFAULT_TRIGGER_SECONDS))
    if not 10 <= seconds <= MAX_TRIGGER_SECONDS:
        raise _ConfigError("invalid_trigger_seconds")
    return seconds


def _unique_object(rows: list[tuple[str, Any]]) -> dict:
    result = dict(rows)
    if len(result) != len(rows):
        raise ValueError("duplicate binding field")
    return result


def _bad_constant(_: str) -> None:
    raise ValueError("nonfinite binding number")


def _read(path: Path, limit: int, *, private: bool = False) -> bytes:
    if path.parent.resolve() != path.parent:
        path.lstat()  # Absent binding still means disabled; never read redirected data.
        raise ValueError("Experience path traverses a symlink")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_size > limit
                or (private and (stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.geteuid()))):
            raise ValueError("Experience file type, size or ownership refused")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Experience file exceeds read bound")
    return data


def _header(state_dir: Path) -> tuple[dict, datetime] | None:
    _path(str(state_dir))
    try:
        data = _read(state_dir / "binding.json", _BINDING_BYTES, private=True)
    except FileNotFoundError:
        return None
    jn._private(state_dir, directory=True)
    raw = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_bad_constant)
    if type(raw) is not dict or type(raw.get("format")) is not int or raw["format"] != 2 or type(raw.get("enabled")) is not bool:
        raise _ConfigError("invalid_header")
    if not raw["enabled"]:
        return None
    try:
        fence = raw.get("eligible_from")
        if not isinstance(fence, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)", fence, re.ASCII):
            raise ValueError
        return raw, utc(fence, require_utc=True)
    except ValueError:
        raise _ConfigError("invalid_eligible_from") from None


def _repo_id(value: Any) -> str:
    value = _string(value)
    if re.search(r"://|^[^/@ ]+@[^/: ]+:|^[a-zA-Z][a-zA-Z0-9+.-]*:", value):
        raise ValueError("expected an opaque repository identifier, not a URL")
    return value


def _mailbox(raw: dict, operation: str, state: Path, remote: m.SSHRemote, genesis: str,
             tools: m.GitTools, policy: dict) -> m.Binding:
    row = _object(raw, "repo_id ref allowed_signers signers quarantined_commits")
    repo_id = _repo_id(row["repo_id"])
    signers = []
    for signer in _array(row["signers"]):
        pin = _object(signer, "fingerprint principal instance role", optional="last_trusted_commit")
        retired = pin.get("last_trusted_commit")
        signers.append(m.Signer(_string(pin["fingerprint"]), _id(pin["principal"]), _id(pin["instance"]), repo_id,
                                _string(pin["role"]), _string(retired) if retired is not None else None))
    quarantine = tuple(map(_string, _array(row["quarantined_commits"])))
    if len(set(quarantine)) != len(quarantine):
        raise ValueError("duplicate quarantine pin")
    return m.Binding(repo_id, operation, state, remote, genesis, tools, _path(row["allowed_signers"]), tuple(signers),
                     policy["tuples"], policy["limits"], _BUDGET, frozenset(quarantine), _string(row["ref"]))


def _frame_check(core: AdoptedCore, settings: Settings, home: m.Binding, origin: m.Origin, hub: m.Binding,
                 raw: dict, pins: dict, terms: tuple[str, ...], result_terms: tuple[str, ...]):
    # PR #84 grant and semantic gate, now driven by the supplied Operation's pins.
    routes = {}
    for kind, selector, sender, recipient in ((CANDIDATE, "producer", origin.operation_id, HUB),
                                               (RESULT, HUB, HUB, origin.operation_id)):
        route, = (row for row in home.tuples if (row["payload_type"], row["sender"]) == (kind, selector))
        routes[kind] = (route, (sender, recipient, route["action"], route["purpose"]))
    grants = set()
    for grant in _array(raw["grants"]):
        row = _object(grant, " ".join(_GRANT_FIELDS))
        grant_pin = tuple(_string(row[key]) for key in _GRANT_FIELDS)
        if grant_pin in grants:
            raise ValueError("duplicate grant")
        grants.add(grant_pin)
    if grants != {grant for _, grant in routes.values()}:
        raise ValueError("missing or invalid explicit mailbox grants")

    principals = {}
    for row in _array(raw["principals"]):
        if settings.validate(core.schema("PrincipalBinding"), row) is not None:
            raise ValueError("principal schema refused")
        principal = _id(row["principal_id"])
        if principal in principals:
            raise ValueError("ambiguous principal binding")
        principals[principal] = row

    def allowed(sender: m.Origin, submission: bool) -> bool:
        row = principals.get(sender.principal, {})
        return (row.get("active") is True and row.get("operation_id") == sender.operation_id
                and (not submission or HUB in row["allowed_submission_recipients"]))

    hub_origins = {hub.origin(s) for s in hub.signers if s.role == "data"}
    if not allowed(origin, True) or not any(s.role == "data" and s.last_trusted_commit is None
                                           and allowed(hub.origin(s), False) for s in hub.signers):
        raise ValueError("missing active mailbox principal binding")

    def check_terms(record: dict, expected_terms: tuple[str, ...], *, required: bool) -> None:
        expected = {"semantic_version": pins["semantic_version"], "semantic_digest": pins["semantic_digest"],
                    "semantic_term_ids": list(expected_terms)}
        pinned = required or "semantic_version" in record or "semantic_digest" in record
        if any(record.get(key) != value for key, value in expected.items()
               if key in record or required or (pinned and key != "semantic_term_ids")):
            raise m.MailboxError("mailbox semantic pins do not match installed policy", code="SEMANTIC_PROFILE_UNKNOWN")

    def check(sender: m.Origin, frame: m.Frame) -> None:
        e, p = frame.envelope, frame.payload
        kind = e.get("payload_type")
        if kind not in routes:
            raise m.MailboxError("unauthorized mailbox payload", code="FORBIDDEN")
        submission = kind == CANDIDATE
        if (sender != origin if submission else sender not in hub_origins) or not allowed(sender, submission):
            raise m.MailboxError("unauthorized mailbox principal", code="FORBIDDEN")
        route, grant = routes[kind]
        if (tuple(e.get(k) for k in _GRANT_FIELDS) != grant or e["sender_principal_id"] != sender.principal
                or any(e.get(k) != route[k] for k in _TUPLE_FIELDS)):
            raise m.MailboxError("unauthorized mailbox route", code="FORBIDDEN")
        selected = terms if submission else result_terms
        check_terms(e, selected, required=True)
        check_terms(p, selected, required=submission)
        if not submission and isinstance(p.get("receipt"), dict):
            check_terms(p["receipt"], selected, required=False)

    return check


@dataclass(frozen=True, slots=True)
class _Configured:
    settings: Settings
    home: m.Binding
    hub: m.Binding
    origin: m.Origin
    signing: m.SigningKey
    scanner: m.Scanner
    codecs: Codec
    check_frame: Callable[[m.Origin, m.Frame], None]
    policy: Policy
    policy_digest: str
    pins: dict
    terms: tuple[str, ...]
    interop: str
    physical_id: str
    repository_url: str

    @property
    def streams(self) -> dict:
        return {"repository": [self.physical_id, self.repository_url], "instance": self.origin.instance,
                **{name: [b.repo_id, b.ref, b.operation_id, b.genesis] for name, b in (("home", self.home), ("hub", self.hub))}}

    @property
    def policy_pin(self) -> dict:
        return {"digest": self.policy_digest, "extractor": self.policy.extractor_version,
                "redaction": self.policy.redaction_version}


def _assemble(settings: Settings, adapter: Adapter, raw: dict) -> _Configured:
    _object(raw, "format enabled eligible_from policy_digest instance_id repository home hub signing codecs tools principals grants",
            optional="trigger_seconds")
    _seconds(raw)
    operation, instance = _id(settings.operation_id), _id(raw["instance_id"])
    if operation == HUB:
        raise ValueError("the hub is not a producer")
    policy_digest = raw["policy_digest"]
    if type(policy_digest) is not str or not re.fullmatch(jn._HEX, policy_digest):
        raise _ConfigError("invalid_policy_digest")
    data = _read(_path(str(settings.policy_path)), _POLICY_BYTES)
    if sha256(data) != policy_digest:
        raise _ConfigError("policy_digest_mismatch")
    core = settings.load_core()
    catalog = core.catalog()
    policy = catalog["interop_policy"]["bindings"]["git-mailbox"]
    if (policy["history"]["ref"] != "refs/heads/main" or policy["streams"]["hub_ref"] != HUB_REF
            or policy["streams"]["producer_ref"] != "refs/heads/mailbox/<operation_id>/<instance_id>"):
        raise ValueError("adopted Core does not support the shared layout")
    for name, cap in (("max_payload_bytes", 65536), ("max_frame_bytes", 69632),
                      ("max_commit_items", 64), ("max_commit_bytes", 4456448)):
        if type(policy["limits"][name]) is not int or not 0 < policy["limits"][name] <= cap:
            raise ValueError("unsupported mailbox bounds")
    exact = []
    for pin in _array(raw["codecs"]):
        profile, kind, version = map(_string, _array(pin))
        if (profile, kind) not in _CODECS or not re.fullmatch(jn._VERSION, version) or len(version) > 32:
            raise ValueError("invalid codec pin")
        if tuple(map(int, version.split("."))) < ((1, 3, 0) if profile == "interop" else (1, 2, 1)):
            raise ValueError("codec predates the shared layout")
        exact.append((profile, kind, version))
    if not {(p, k, core.profile_version(p)) for p, k in _CODECS} <= set(exact):
        raise ValueError("missing exact adopted codec")
    history = settings.historical_codecs() if settings.historical_codecs else None
    codecs = shared_codec(build_codec(core, exact=exact, validator=settings.validate, historical=history))
    pins = core.pins("experience")
    terms = tuple(sorted(core.schema("ExperienceCandidate")["properties"]["semantic_term_ids"]["items"]["enum"]))
    result_terms = tuple(policy["id_derivation"]["semantic_term_ids"][RESULT])
    installed = {term["id"] for term in catalog["semantic_bundle"]["terms"]}
    if any(not ts or ts != tuple(sorted(set(ts))) or not set(ts) <= installed for ts in (terms, result_terms)):
        raise ValueError("mailbox semantic terms are not installed")
    tool = _object(raw["tools"], "git ssh ssh_keygen fail_program launcher gitleaks git_timeout scan_timeout")
    git = m.GitTools(_path(tool["git"]), _path(tool["ssh_keygen"]), _path(tool["fail_program"]), _number(tool["git_timeout"]))
    repo = _object(raw["repository"], "repo_id url genesis known_hosts identity")
    remote = m.SSHRemote(_string(repo["url"]), _path(tool["ssh"]), _path(tool["launcher"]),
                         _path(repo["known_hosts"]), _path(repo["identity"]))
    state = settings.state_dir
    genesis = _string(repo["genesis"])
    home = _mailbox(raw["home"], operation, state / "stores/home.git", remote, genesis, git, policy)
    hub = _mailbox(raw["hub"], HUB, state / "stores/hub.git", remote, genesis, git, policy)
    if (home.ref, hub.ref) != (f"refs/heads/mailbox/{operation}/{instance}", HUB_REF) or home.repo_id == hub.repo_id:
        raise ValueError("ref pins must name the instance and distinct logical streams")
    owners = lambda binding: {(s.fingerprint, s.principal, s.instance) for s in binding.signers if s.role == "owner"}
    data_keys = lambda binding: {s.fingerprint for s in binding.signers if s.role == "data"}
    if (owners(home) != owners(hub) or data_keys(home) & data_keys(hub)
            or home.allowed_signers == hub.allowed_signers):
        raise ValueError("shared genesis requires common owner pins and separate stream trust")
    signer = _object(raw["signing"], "principal key committer_email")
    signing = m.SigningKey(_id(signer["principal"]), _path(signer["key"]), _string(signer["committer_email"]))
    origin = m.Origin(home.repo_id, operation, signing.principal, instance)
    if signing.key != remote.identity or not any(home.origin(s) == origin and s.role == "data"
                                                and s.last_trusted_commit is None for s in home.signers):
        raise ValueError("signing key handle must be the bound producer identity")
    trust = (remote.known_hosts, remote.identity, home.allowed_signers, hub.allowed_signers)
    if len(set(trust)) != len(trust) or any(p.is_relative_to(state / s) for p in trust for s in ("stores", "scratch")):
        raise ValueError("unsafe trust/identity path")
    scanner = m.Gitleaks(_path(tool["gitleaks"]), state / "scratch", _number(tool["scan_timeout"]))
    check_frame = _frame_check(core, settings, home, origin, hub, raw, pins, terms, result_terms)
    try:
        compiled = adapter.load_policy(data)
        if not isinstance(compiled, Policy):
            raise ValueError
        if not re.fullmatch(jn._VERSION, _string(compiled.extractor_version, maximum=32)):
            raise ValueError
        _id(_string(compiled.redaction_version, maximum=64))
    except Exception:
        raise _ConfigError("invalid_policy") from None
    return _Configured(settings, home, hub, origin, signing, scanner, codecs, check_frame, compiled, policy_digest,
                       pins, terms, core.profile_version("interop"), _repo_id(repo["repo_id"]), remote.url)


class Sender(Generic[Source]):
    def __init__(self, settings: Settings, adapter: Adapter[Source], notify: Notify | None = None):
        """Keep caller inputs only; no configuration reads or State creation."""
        self.settings, self.adapter, self.notify = settings, adapter, notify

    def _notice(self, alert: Alert, deadline: float) -> bool:
        if self.notify is None or monotonic() >= deadline:
            return False
        try:
            return self.notify(alert, deadline=deadline) is True
        except Exception:
            return False

    def _independent(self, kind: str, code: str, deadline: float) -> None:
        try:
            _LOG.warning("Experience %s: %s", kind, code)
            if self.notify is None or monotonic() >= deadline:
                return
            day = jn._time(self.settings.clock())[:10]
            self._notice(Alert(f"experience.{kind}.{code}.{day}", code, 1), deadline)
        except Exception:
            pass

    def _read_header(self, deadline: float) -> tuple[dict, datetime] | FlushReport:
        try:
            return _header(self.settings.state_dir) or FlushReport(State.DISABLED)
        except Exception as exc:
            code = str(exc) if isinstance(exc, _ConfigError) else "invalid_header"
            self._independent("config", code, deadline)
            return _simple(State.CONFIG_ERROR, code)

    def _capture(self, event_source: Source, fence: datetime, deadline: float) -> tuple[CaptureState, str | None]:
        try:
            cli.check_time()
            value = self.adapter.capture(event_source, deadline=deadline)
            cli.check_time()
            if isinstance(value, Skip):
                return CaptureState.SKIPPED, jn._reason(value.code, "ineligible")
            if isinstance(value, Defer):
                return CaptureState.DEFERRED, jn._reason(value.code, "capture_unavailable")
            if not isinstance(value, EventRef):
                raise ValueError("invalid capture result")
            at = jn._time(value.eligible_at)
            if at < jn._time(fence):
                return CaptureState.SKIPPED, "before_fence"
            key = sha256(_string(value.key).encode("utf-8"))
            locator = _string(value.locator, maximum=_LOCATOR_BYTES)
            pins = {"key": value.key, "occurred_at": at, "source_digest": jn._match(value.source_digest, jn._DIGEST),
                    "locator": locator, "locator_digest": sha256(locator.encode("utf-8"))}
            with jn.open_db(self.settings.state_dir, deadline=deadline) as journal:
                _pin(journal, "epoch", [_id(self.settings.operation_id), jn._time(fence)], deadline)
                result = jn.capture(journal, key, pins, deadline)
            if result == "captured":
                return CaptureState.CAPTURED, None
            return CaptureState.DEFERRED, result
        except Exception as exc:
            code = str(exc) if isinstance(exc, _ConfigError) else "capture_unavailable"
            return CaptureState.DEFERRED, code

    def _pass(self, raw: dict, fence: datetime, transport: float, observation: float) -> tuple[FlushReport, list[tuple[str, dict]]]:
        try:
            with cli.bounded(transport):
                cli.check_time()
                try:
                    configured = _assemble(self.settings, self.adapter, raw)
                except Exception as exc:
                    code = str(exc) if isinstance(exc, _ConfigError) else "invalid_binding"
                    return _simple(State.CONFIG_ERROR, code), []
                cli.check_time()
                state_dir = self.settings.state_dir
                with jn.writer_lock(state_dir), jn.open_db(state_dir, deadline=transport) as journal:
                    _pin(journal, "epoch", [self.settings.operation_id, jn._time(fence)], transport)
                    _pin(journal, "binding", configured.streams, transport)
                    passing = _Pass(configured, journal, self.adapter, transport, observation)
                    report = passing.run()
                    return report, journal.notices()
        except _ConfigError as exc:
            return _simple(State.CONFIG_ERROR, str(exc)), []
        except BlockingIOError:
            return _simple(State.BUSY, "sender_busy"), []
        except (jn.CorruptJournal, sqlite3.DatabaseError) as exc:
            if isinstance(exc, sqlite3.Error) and (getattr(exc, "sqlite_errorcode", 0) & 0xff) in (
                    sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_IOERR, sqlite3.SQLITE_CANTOPEN,
                    sqlite3.SQLITE_FULL, sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PERM):
                return _simple(State.DEFERRED, "journal_unavailable"), []
            return _simple(State.HELD, "corrupt_journal"), []
        except Exception:
            return _simple(State.DEFERRED, "sender_unavailable"), []

    def _finish(self, report: FlushReport, notices: list[tuple[str, dict]], deadline: float) -> None:
        if report.state is State.CONFIG_ERROR:
            self._independent("config", report.reasons[0][0], deadline)
        if report.state is State.HELD and report.reasons == (("corrupt_journal", 1),):
            self._independent("integrity", "corrupt_journal", deadline)
        for key, row in notices:
            if not self._notice(Alert(row["id"], row["code"], row["count"]), deadline):
                continue
            try:
                with jn.open_db(self.settings.state_dir, deadline=deadline) as journal, journal.transaction(deadline):
                    journal.confirm(key, row["id"])
            except Exception:
                # Unknown confirmation is retried with the same incident key.
                pass

    def record(self, event_source: Source) -> RecordOutcome:
        """Capture a committed locator, then attempt one bounded delivery pass."""
        state, reason = CaptureState.DEFERRED, "capture_unavailable"
        try:
            start = monotonic()
            header = self._read_header(start + _DEFAULT_TRIGGER_SECONDS)
            if isinstance(header, FlushReport):
                if header.state is State.DISABLED:
                    return RecordOutcome(CaptureState.DISABLED)
                return RecordOutcome(CaptureState.CONFIG_ERROR, header.reasons[0][0], header)
            raw, fence = header
            transport, observation, final = _deadlines(raw, start, start + MAX_TRIGGER_SECONDS)
            with cli.bounded(transport):
                state, reason = self._capture(event_source, fence, transport)
            report, notices = self._pass(raw, fence, transport, observation)
            if state is CaptureState.DEFERRED:
                self._independent("capture", reason, final)
            self._finish(report, notices, final)
            return RecordOutcome(state, reason, report)
        except Exception:
            return RecordOutcome(state, reason, _simple(State.DEFERRED, "sender_unavailable"))

    def flush(self, *, deadline: float) -> FlushReport:
        """Run one bounded pass under the absolute monotonic deadline."""
        start = monotonic()
        try:
            if type(deadline) not in (int, float) or not math.isfinite(deadline):
                return _simple(State.DEFERRED, "invalid_deadline")
            caller = min(deadline, start + MAX_TRIGGER_SECONDS)
            header = self._read_header(caller)
            if isinstance(header, FlushReport):
                return header
            raw, fence = header
            transport, observation, final = _deadlines(raw, start, caller)
            result, notices = self._pass(raw, fence, transport, observation)
            self._finish(result, notices, final)
            return result
        except Exception:
            return _simple(State.DEFERRED, "sender_unavailable")

    def status(self) -> FlushReport:
        """Read the last committed snapshot with no callbacks, recovery or writes."""
        try:
            if _header(self.settings.state_dir) is None:
                return FlushReport(State.DISABLED)
            with jn.open_db(self.settings.state_dir, deadline=monotonic() + 0.05, write=False) as journal:
                snap = journal.meta("snapshot")
                if snap is not None:
                    return _snapshot(snap)
        except FileNotFoundError:
            pass
        except (_ConfigError, ValueError) as exc:
            return _simple(State.HELD if isinstance(exc, jn.CorruptJournal) else State.CONFIG_ERROR,
                           "corrupt_journal" if isinstance(exc, jn.CorruptJournal) else "invalid_header")
        except Exception:
            return _simple(State.DEFERRED, "journal_unavailable")
        return FlushReport(State.NO_SNAPSHOT)


def _simple(state: State, reason: str) -> FlushReport:
    return FlushReport(state, reasons=((reason, 1),))


def _deadlines(raw: dict, start: float, caller: float) -> tuple[float, float, float]:
    try:
        budget = _seconds(raw)
    except Exception:
        budget = _DEFAULT_TRIGGER_SECONDS  # Keep capture available for an otherwise valid header.
    final = min(caller, start + budget)
    share = max(0.0, final - start) / 3
    notice = min(5.0, share)
    return final - notice, min(_POST_PUSH_OBSERVATION_SECONDS, share), final


def _pin(journal: jn.Journal, key: str, value: object, deadline: float) -> None:
    with journal.transaction(deadline):
        existing = journal.meta(key)
        if existing is None:
            journal.set(key, value)
        elif existing != value:
            raise _ConfigError(key + "_changed")


def _snapshot(snap: dict) -> FlushReport:
    if snap.keys() != FlushReport.__dataclass_fields__.keys():
        raise jn.CorruptJournal("invalid report snapshot")
    return FlushReport(**(snap | {"state": State(snap["state"]), "observed_at": jn._date_time(snap["observed_at"]),
                                  "oldest_unresolved_at": jn._date_time(snap["oldest_unresolved_at"])
                                  if snap["oldest_unresolved_at"] else None,
                                  "reasons": tuple((key, count) for key, count in snap["reasons"])}))


def _candidate(account: Account, s: _Configured, adapter: Adapter) -> tuple[list[str], bytes]:
    owner, instance = s.origin.operation_id, s.origin.instance
    event, proof = _string(account.source_event_id), account.source_record
    source_revision = _string(proof["source_revision"])
    identity = [owner, instance, event, source_revision]
    candidate_id = "candidate." + sha256(canonical(identity))[:32]
    if (account.classification != "internal" or proof.get("owner_operation_id") != owner
            or account.semantic_term_ids != s.terms or not 1 <= len(account.evidence) <= 8):
        raise m.MailboxError("unsafe account or provenance pins", code="FORBIDDEN")
    fields: list[bytes] = []
    size = 0
    cap = s.home.limits["max_payload_bytes"]

    def safe(value: FieldValue) -> FieldValue:
        nonlocal size
        cli.check_time()
        if type(value) is str:
            if len(value) > cap:
                raise m.MailboxError("Experience account exceeds disclosure bound", code="account_too_large")
            try:
                value = mask_text(value, roots=account.mask_roots)
            except ValueError:
                raise m.MailboxError("ambiguous redaction", code="mask_hold") from None
            data = value.encode("utf-8")
        elif value is None or type(value) in (int, bool):
            data = canonical(value)
        else:
            raise ValueError("unsupported Experience evidence field")
        size += len(data)
        if size > cap or len(fields) >= 2048:
            raise m.MailboxError("Experience account exceeds disclosure bound", code="account_too_large")
        fields.append(data)
        return value

    summary, observation = safe(account.summary), safe(account.observation)
    if not summary.strip() or len(summary) > 512 or not observation.strip():
        raise ValueError("empty or oversized Experience account")
    references, evidence = [], []
    seen = set()
    for item in account.evidence:
        slot = _id(item.slot)
        if slot in seen:
            raise ValueError("duplicate Experience slot")
        seen.add(slot)
        artifact = "evidence." + sha256(canonical([event, slot]))
        text = safe(item.facts_text)
        rows = []
        for row in item.rows:
            if not row:
                raise ValueError("empty designated record")
            values = {}
            for field_name, value in row:
                key = _string(field_name, maximum=96)
                if key in values:
                    raise ValueError("duplicate Experience evidence field")
                values[key] = safe(value)
            rows.append(values)
        if rows:
            text += "\n" + canonical(rows).decode("utf-8")
        if not text.strip():
            raise ValueError("empty inline evidence")
        data = text.encode("utf-8")
        evidence.append({"artifact_id": artifact, "text": text})
        references.append({"artifact_id": artifact, "owner_operation_id": owner, "source_revision": "r1",
                           "media_type": "text/plain", "content_digest": digest(data), "size_bytes": len(data),
                           "classification": "internal", "availability": "unavailable"})
    # PR #84 wire builder; the Operation supplies proof and checks the assembled disclosure.
    payload = dict(s.pins, owner_operation_id=owner, source_instance_id=instance, source_event_id=event,
                   source_revision=source_revision, source_record=dict(proof), category=account.category,
                   classification="internal", observation_summary=summary, occurred_at=jn._time(account.occurred_at),
                   outcome_state=account.outcome_state, evaluation_state=account.evaluation_state,
                   content={"observation": observation, "evidence": evidence}, evidence_references=references,
                   extractor_version=s.policy.extractor_version, redaction_policy_version=s.policy.redaction_version,
                   semantic_term_ids=list(s.terms))
    payload = dict(payload, candidate_id=candidate_id, idempotency_key="submission." + candidate_id,
                   candidate_fingerprint=digest(canonical(payload)))
    raw = canonical(payload)
    if len(raw) > cap:
        raise m.MailboxError("Experience account exceeds disclosure bound", code="account_too_large")
    if adapter.check(jn._json(raw), policy=s.policy) is not None:
        raise ValueError("Experience disclosure check must return None")
    s.codecs("experience", "ExperienceCandidate", payload["schema_version"], jn._json(raw))
    m._scan(tuple(fields), s.scanner)
    return identity, raw


def _wire(row: dict, s: _Configured, now: datetime) -> tuple[str, m.Frame]:
    payload = jn._bytes(row["candidate"])
    p = jn._json(payload)
    path = m.candidate_path(s.origin.instance, p["occurred_at"], p["candidate_id"])
    rule, = (rule for rule in s.home.tuples if rule["sender"] == "producer" and rule["payload_type"] == CANDIDATE)
    token = m.path_token(s.origin.repo_id, path)
    envelope = {k: v for k, v in rule.items() if k != "sender"}
    envelope.update(schema_version=row["interop"], contract_version=row["interop"],
                    core_version=p["core_version"], core_digest=p["core_digest"],
                    message_id="msg." + token, request_id="req." + token, revision=1,
                    sender_operation_id=s.origin.operation_id, sender_principal_id=s.origin.principal,
                    recipient_operation_id=HUB, resource_owner_operation_id=HUB,
                    issued_at=jn._time(now), ttl_seconds=s.home.limits["max_ttl_seconds"], hop_count=0,
                    payload_reference_id=p["candidate_id"], payload_schema_version=p["schema_version"],
                    payload_size_bytes=len(payload), payload_digest=digest(payload),
                    **{k: p[k] for k in ("classification", "idempotency_key", "semantic_version",
                                          "semantic_digest", "semantic_term_ids")})
    frame = decode_frame(canonical({"envelope": envelope, "payload": p}), origin=s.origin, path=path,
                         tuples=s.home.tuples, limits=s.home.limits, codecs=s.codecs)
    if frame.payload_bytes != payload:
        raise jn.CorruptJournal("wire does not match frozen candidate")
    return path, frame


def _object_commit(binding: m.Binding, oid: str) -> None:
    answer = binding.git().require("cat-file", "--batch-check=%(objectname) %(objecttype)",
                                   data=(oid + "\n").encode("ascii"), max_output=128).strip()
    if answer == f"{oid} missing".encode("ascii"):
        raise jn._MissingObject
    if answer != f"{oid} commit".encode("ascii"):
        raise jn.CorruptJournal("journaled Git object is not a commit")


def _retain(binding: m.Binding, prepared: m.Prepared) -> None:
    binding.git().require("update-ref", "--no-deref", "refs/mailbox/retained/" + prepared.commit, prepared.commit)


def _check_partial_init(directory: Path) -> None:
    # An init marker is necessary but not sufficient. Never discard a store with
    # any refs, packs or loose objects, even when they are not in the journal yet.
    dirs = {"refs", "refs/heads", "refs/tags", "objects", "objects/info", "objects/pack", "branches", "hooks", "info"}
    files = {"HEAD", "HEAD.lock", "config", "config.lock", "description"}
    for path in directory.rglob("*"):
        cli.check_time()
        name = path.relative_to(directory).as_posix()
        if path.is_symlink() or not ((name in dirs and path.is_dir()) or (name in files and path.is_file())):
            raise jn.CorruptJournal("partial initialization contains unrecognized objects or metadata")


class _Pass:
    """Bounded #84 selection/reconciliation/accounting, without sweep or daily slots."""

    def __init__(self, s: _Configured, j: jn.Journal, adapter: Adapter, deadline: float, observation: float):
        self.s, self.j, self.adapter = s, j, adapter
        self.deadline = deadline
        self.tool_deadline = deadline - min(0.05, observation / 4)
        self.push_deadline = self.tool_deadline - observation
        self.meter = m._PassMeter(_BUDGET)
        self.reasons: set[str] = set()
        self.pushed = False

    def tx(self):
        # Tools stop before the last 50 ms of transport, leaving a short
        # local accounting boundary without drawing on the notice reserve.
        return self.j.transaction(self.deadline)

    def _failed(self, condition: str, code: str, *, immediate: bool = False) -> None:
        self.reasons.add(code)
        if monotonic() < self.deadline:
            with self.tx():
                self.j.failure(condition, code, immediate=immediate)

    def _recovered(self, condition: str) -> None:
        if self.j.get("incident", condition) is not None:
            with self.tx():
                self.j.delete("incident", condition)

    def alert(self, stream: str, code: str) -> None:
        with self.tx():
            self.j.set(stream + "_alert", code)
            self.j.failure(stream + "_integrity", code, immediate=True)
            if stream == "home":
                self.j.set("observation", "unobserved")

    def save(self, stream: str, binding: m.Binding, fetched: m.VerifiedFetch) -> None:
        self.j.save_checkpoint(stream, binding, fetched.checkpoint)
        self.j.delete("incident", stream + "_fetch")
        if fetched.complete:
            self.j.set(stream + "_alert", None)
            self.j.delete("incident", stream + "_integrity")

    def store(self, stream: str, binding: m.Binding) -> bool:
        dirname = binding.directory
        marker = dirname.with_suffix(".initializing")
        known = self.j.meta(stream + "_store")
        try:
            cli.check_time()
            dirname.parent.mkdir(mode=0o700, exist_ok=True)
            jn._private(dirname.parent, directory=True)
            exists = dirname.exists(follow_symlinks=False)
            pending = marker.exists(follow_symlinks=False)
            pinned = self.j.checkpoint(stream, binding) is not None or (stream == "home" and self.j.count("intent") != 0)
            if pending:
                if jn._private(marker, directory=False).st_size != 0:
                    raise jn.CorruptJournal("unrecognized store initialization marker")
            if exists:
                jn._private(dirname, directory=True)
                if not known:
                    if not pending or pinned:
                        raise jn.CorruptJournal("unrecognized preexisting mailbox store")
                    _check_partial_init(dirname)
                try:
                    cli.validate_store(dirname)
                except m.ToolError:
                    if not pending or pinned or known:
                        raise jn.CorruptJournal("mailbox store configuration refused") from None
                    shutil.rmtree(dirname)
                    exists = False
            if not exists:
                if pinned or known:
                    self.alert(stream, stream + "_missing_store")
                    return False
                if not pending:
                    os.close(os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600))
                m.init_store(dirname, tools=binding.tools)
            cli.recover_staging(binding.git())
            if not known:
                with self.tx():
                    self.j.set(stream + "_store", True)
            marker.unlink(missing_ok=True)
            self._recovered(stream + "_store")
            return True
        except jn.CorruptJournal:
            self.alert(stream, stream + "_store_integrity")
        except (OSError, m.ToolError):
            self._failed(stream + "_store", stream + "_store_unavailable")
        return False

    def collect(self, deadline: float) -> None:
        s, j = self.s, self.j
        for key, pins in list(j.rows("inbox", limit=_LOCATORS_PER_PASS)):
            cli.check_time()
            event = j.get("event", key)
            if event is None or sha256(_string(pins["key"]).encode()) != key or (
                    sha256(_string(pins["locator"], maximum=_LOCATOR_BYTES).encode()) != pins["locator_digest"]
                    or event["identity"] != {k: pins[k] for k in ("source_digest", "occurred_at", "locator_digest")}):
                raise jn.CorruptJournal("invalid inbox locator pins")
            if event["conflict"]:
                with self.tx():
                    j.delete("inbox", key)
                continue
            if j.count("proof", *jn._UNRESOLVED) >= jn.MAX_UNRESOLVED:
                self.reasons.add("queue_capacity")
                break
            ref = EventRef(pins["key"], pins["source_digest"], jn._date_time(pins["occurred_at"]), pins["locator"])
            try:
                value = self.adapter.extract(ref, instance_id=s.origin.instance, policy=s.policy, deadline=deadline)
            except Exception:
                self._failed("extraction", "extraction_unavailable")
                break
            cli.check_time()
            self._recovered("extraction")
            account = None
            if isinstance(value, Account):
                try:
                    jn._match(value.proof_digest, jn._DIGEST)
                    identity, raw = _candidate(value, s, self.adapter)
                    account = {"identity": identity, "event": key, "proof_digest": value.proof_digest,
                               "occurred_at": jn._time(value.occurred_at), "candidate": jn._b64(raw), "policy": s.policy_pin,
                               "interop": s.interop, "status": "ready", "reason": None, "intent": None, "path": None, "source": None, "result": None}
                except m.MailboxError as exc:
                    value = Hold(jn._kit_code(exc))
                except (m.ToolError, OSError):
                    self._failed("scanner", "scanner_unavailable")
                    break
                except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
                    value = Hold("invalid_account")
                except Exception:
                    self._failed("account", "account_unavailable")
                    break
                else:
                    self._recovered("scanner")
                    self._recovered("account")
            elif not isinstance(value, (Skip, Hold, Defer)):
                value = Hold("invalid_account")
            with self.tx():
                event = j.get("event", key)  # Capture can commit while extraction or scanning is in progress.
                if event["conflict"]:
                    j.delete("inbox", key)
                    continue
                if isinstance(value, Defer):
                    pins["deferrals"] += 1
                    if pins["deferrals"] < 3:
                        j.put("inbox", key, pins)
                        self.reasons.add(jn._reason(value.code, "proof_pending"))
                        continue
                    value = Hold("proof_deferrals_exhausted")
                if isinstance(value, Hold):
                    code = jn._reason(value.code, "extraction_hold")
                    event["disposition"] = code
                    j.tally("@held")
                    j.tally(code)
                    j.failure("disclosure" if code in ("SECRET_DETECTED", "mask_hold", "FORBIDDEN") else "extraction_hold",
                              code, immediate=True, occurrence=True)
                elif isinstance(value, Skip):
                    event["disposition"] = "skipped"
                else:
                    proof_key = sha256(canonical(account["identity"]))
                    old = j.get("proof", proof_key)
                    event["disposition"] = proof_key
                    if old is None:
                        j.save_proof(proof_key, account)
                    elif any(old[k] != account[k] for k in ("proof_digest", "candidate", "policy")):
                        if j.get("changed", proof_key) is None:
                            j.put("changed", proof_key, "proof_changed")
                            j.tally("proof_changed")
                        j.failure("proof_integrity", "proof_changed", immediate=True, occurrence=True)
                j.put("event", key, event)
                j.delete("inbox", key)

    def fetch(self, stream: str, binding: m.Binding) -> m.VerifiedFetch | None:
        if monotonic() >= self.tool_deadline or not self.meter.commits:
            self.reasons.add(stream + "_budget")
            return None
        try:
            fetched = m.fetch_verified(binding, checkpoint=self.j.checkpoint(stream, binding), _meter=self.meter)
        except m.HistoryError as exc:
            if exc.checkpoint is not None:
                with self.tx():
                    self.j.save_checkpoint(stream, binding, exc.checkpoint)
            self.alert(stream, stream + "_history")
        except m.MailboxError as exc:
            self.alert(stream, jn._kit_code(exc))
        except (m.ToolError, OSError):
            self._failed(stream + "_fetch", stream + "_unobserved")
        else:
            if not fetched.complete:
                self.reasons.add(stream + "_budget")
            return fetched
        return None

    def _observe(self, intent: jn._Intent, fetched: m.VerifiedFetch | None) -> str:
        j, home = self.j, self.s.home
        got = m._observe_verified(home, intent.prepared, fetched) if fetched else m.Observation("unobserved")
        additions = {}
        if got.status == "published":
            for path, raw in intent.prepared.files:
                addition = m.read_addition(home, fetched.checkpoint, path)
                if addition is None or addition.entry.origin != intent.prepared.origin or addition.raw != raw:
                    raise m.ToolError("verified publication objects unavailable")
                additions[path] = addition
        with self.tx():
            if fetched is not None:
                self.save("home", home, fetched)
            j.set("observation", got.status)
            if got.status == "published":
                j.end_intent(intent, state="published", additions=additions)
                j.delete("incident", "publication")
            elif got.status == "conflict":
                j.end_intent(intent, state="held_uncertain", reason="publication_conflict")
                j.failure("publication_integrity", "publication_conflict", immediate=True, occurrence=True)
        return got.status

    def _gates(self, key: str, row: dict, frame: m.Frame) -> None:
        j, s = self.j, self.s
        if j.get("event", row["event"])["conflict"]:
            raise m.MailboxError("candidate locator changed", code="capture_conflict")
        if j.get("changed", key) is not None:
            raise m.MailboxError("verified proof pins changed", code="proof_changed")
        if row["policy"] != s.policy_pin:
            raise m.MailboxError("candidate policy pin changed", code="policy_changed")
        if (frame.payload_bytes != jn._bytes(row["candidate"]) or frame.envelope["schema_version"] != row["interop"]
                or any(frame.envelope.get(k) != frame.payload.get(k) for k in ("core_version", "core_digest"))):
            raise jn.CorruptJournal("intent bytes and candidate codec pins disagree")
        p = frame.payload
        if (p.get("extractor_version"), p.get("redaction_policy_version")) != (
                s.policy.extractor_version, s.policy.redaction_version):
            raise jn.CorruptJournal("candidate policy markers disagree with pinned bytes")
        s.check_frame(s.origin, frame)

    def _push(self, intent: jn._Intent, base: m.VerifiedFetch) -> bool:
        s, j = self.s, self.j
        prepared = intent.prepared
        with cli.bounded(self.push_deadline):
            cli.check_time()
            if prepared.origin != s.origin or intent.policy != s.policy_pin:
                raise m.MailboxError("prepared policy or origin no longer active", code="policy_changed")
            if not s.home.git().ancestor(prepared.base, base.tip):
                raise jn._MissingObject
            m._check_prepared(s.home, prepared, base.checkpoint if base.tip == prepared.base else None)
            frames = []
            for path, raw in prepared.files:
                frame = decode_frame(raw, origin=prepared.origin, path=path, tuples=s.home.tuples,
                                     limits=s.home.limits, codecs=s.codecs)
                key = intent.paths[path]
                self._gates(key, j.get("proof", key), frame)
                frames.append((key, frame))
            m.scan_files(dict(prepared.files), scanner=s.scanner, limits=s.home.limits)
            # Recheck conflict and age immediately before giving Git the OID. A capture
            # racing the tool itself cannot revoke it; never discard its outcome.
            with self.tx():
                for key, frame in frames:
                    self._gates(key, j.get("proof", key), frame)
                    m.check_age(frame, s.settings.clock(), s.home.limits)
                j.set("observation", "unobserved")
            cli.check_time()
            self.pushed = True
            return m._push(s.home, prepared)

    def reconcile(self, intent: jn._Intent, fetched: m.VerifiedFetch | None) -> None:
        s, j = self.s, self.j
        absent = False
        try:
            # Check pinned lineage even when no new commits arrived. Do not try to
            # reconstruct a missing signed object from today's tools or policy.
            for base, signed in intent.lineage:
                _object_commit(s.home, base.commit)
                _object_commit(s.home, signed.commit)
            absent = self._observe(intent, fetched) == "absent"
            if not absent:
                return
            nff = self._push(intent, fetched)
            absent = False
            observed = self.fetch("home", s.home)
            absent = self._observe(intent, observed) == "absent"
            if nff and absent and observed.tip != intent.prepared.base and monotonic() < self.push_deadline:
                with cli.bounded(self.push_deadline):
                    replacement = m.prepare_commit(s.home, observed, dict(intent.prepared.files), signing=s.signing,
                                                   codecs=s.codecs, scanner=s.scanner, now=s.settings.clock())
                    if (replacement.origin, replacement.files) != (intent.prepared.origin, intent.prepared.files):
                        raise jn.CorruptJournal("re-parent changed immutable intent")
                    _retain(s.home, replacement)
                    updated = jn._Intent(intent.id, intent.policy, intent.paths,
                                         (*intent.lineage, (observed.checkpoint, replacement)))
                    with self.tx():
                        j.put("intent", intent.id, updated.encode())
                    intent = updated
                self._push(intent, observed)
                absent = False
                absent = self._observe(intent, self.fetch("home", s.home)) == "absent"
            if absent:
                self._failed("publication", "publication_absent")
            elif j.meta("active") is not None:
                self.reasons.add("publication_unobserved")
        except jn._MissingObject:
            self.alert("home", "missing_prepared")
        except (m.ToolError, OSError):
            self._failed("publication", "publication_unobserved" if self.pushed else "publication_unavailable")
        except m.MailboxError as exc:
            code = jn._kit_code(exc, age=absent)
            with self.tx():
                j.end_intent(intent, state="held_unsent" if absent else "held_uncertain", reason=code)
                j.failure("publication_integrity", code, immediate=True, occurrence=True)

    def select(self, base: m.VerifiedFetch) -> jn._Intent | None:
        s, j = self.s, self.j
        files, paths = {}, {}
        size = 0
        now = s.settings.clock()
        scan_until = monotonic() + max(0.0, self.push_deadline - monotonic()) / 2
        for key, row in list(j.rows("proof", "ready")):
            cli.check_time()
            if len(files) >= s.home.limits["max_commit_items"] or (files and monotonic() >= scan_until):
                break
            try:
                path, frame = _wire(row, s, now)
                self._gates(key, row, frame)
                if path in base.checkpoint.occupied or path in files:
                    with self.tx():
                        j.save_proof(key, row | {"status": "held_uncertain", "reason": "publication_conflict"})
                        j.failure("publication_integrity", "publication_conflict", immediate=True, occurrence=True)
                    continue
                if size + len(frame.raw) > s.home.limits["max_commit_bytes"]:
                    break
                # Do not let a large ready queue spend all remaining time scanning
                # before it can sign even its oldest clean frame.
                with cli.bounded(scan_until if files else self.push_deadline):
                    m.scan_files({path: frame.raw}, scanner=s.scanner, limits=s.home.limits)
            except m.MailboxError as exc:
                code = jn._kit_code(exc)
                with self.tx():
                    j.save_proof(key, row | {"status": "held_unsent", "reason": code})
                    j.failure("disclosure", code, immediate=True, occurrence=True)
                continue
            except (m.ToolError, OSError):
                if files and monotonic() >= scan_until:
                    self.reasons.add("prepare_budget")
                else:
                    self._failed("scanner", "scanner_unavailable")
                break
            paths[path], files[path] = key, frame.raw
            size += len(frame.raw)
        if not files:
            return
        self._recovered("scanner")
        try:
            prepared = m.prepare_commit(s.home, base, files, signing=s.signing, codecs=s.codecs,
                                        scanner=s.scanner, now=s.settings.clock())
            if prepared.origin != s.origin or dict(prepared.files) != files or prepared.base != base.tip:
                raise jn.CorruptJournal("prepared intent pins disagree")
            _retain(s.home, prepared)
        except (m.ToolError, OSError):
            self._failed("prepare", "prepare_unavailable")
            return
        except m.MailboxError as exc:
            with self.tx():
                code = jn._kit_code(exc, age=True)
                for key in paths.values():
                    j.save_proof(key, j.get("proof", key) | {"status": "held_unsent", "reason": code})
                j.failure("prepare_integrity", code, immediate=True, occurrence=True)
            return
        intent = jn._Intent(prepared.commit, s.policy_pin, paths, ((base.checkpoint, prepared),))
        with self.tx():
            # Intent persistence precedes any push, including a push in this same pass.
            j.begin_intent(intent)
        self._recovered("prepare")
        return intent

    def results(self, fetched: m.VerifiedFetch | None) -> None:
        s, j = self.s, self.j
        hub = fetched.checkpoint if fetched else j.checkpoint("hub", s.hub)
        home = j.checkpoint("home", s.home)
        if hub is None:
            return
        updates = []
        failure = None
        fresh = False  # A newly mismatched slot starts a new incident even when the code repeats.
        complete = False
        if (home is not None and not j.meta("home_alert") and
                (not j.meta("hub_alert") or (fetched is not None and fetched.complete))):
            intents = {}
            # Release SQLite's read lock before running Git or the scanner.
            for key, row in list(j.rows("proof", "published", "held_uncertain")):
                if monotonic() >= self.tool_deadline:
                    break
                if row["intent"] is None:
                    continue
                path = row["path"]
                slot = m.result_path(s.origin.operation_id, s.origin.instance, path, source=s.home)
                if slot not in hub.occupied or path not in home.occupied:
                    continue
                if row["intent"] not in intents:
                    intents[row["intent"]] = j.intent(row["intent"], s.home)
                intent = intents[row["intent"]]
                if intent.paths.get(path) != key:
                    raise jn.CorruptJournal("result intent link mismatch")
                try:
                    result = m.read_addition(s.hub, hub, slot)
                    if result is None or result.entry.commit in s.hub.quarantined_commits:
                        raise m.MailboxError("result slot was quarantined", code="quarantined_result")
                    source = m.read_addition(s.home, home, path)
                    if (source is None or source.entry.origin != intent.prepared.origin
                            or source.entry.commit in s.home.quarantined_commits
                            or source.raw != dict(intent.prepared.files)[path]):
                        continue
                    if row["source"] is not None and jn._occupied(row["source"]) != source.entry:
                        raise jn.CorruptJournal("source occupancy changed")
                    match, = m.read_results((result,), (source,), codecs=s.codecs, tuples=s.hub.tuples,
                                            limits=s.hub.limits, scanner=s.scanner, source=s.home)
                    s.check_frame(result.entry.origin, match.frame)
                except m.MailboxError as exc:
                    code = jn._kit_code(exc)
                    if row["status"] == "published" and row["reason"] != code:
                        updates.append((key, row | {"reason": code}))
                        fresh = True
                    failure = code
                    continue
                except (m.ToolError, OSError):
                    self._failed("results", "result_unavailable")
                    break
                p = match.frame.payload
                updates.append((key, row | {"status": p["disposition"], "reason": p.get("code"), "source": asdict(source.entry),
                                           "result": {"path": slot, "entry": asdict(result.entry), "bytes": jn._b64(result.raw)}}))
            else:
                complete = True
                self._recovered("results")
        # No Git, validation or scanning inside this writer transaction. The
        # checkpoint and its accounted results commit at the same boundary.
        with self.tx():
            if fetched:
                self.save("hub", s.hub, fetched)
            for key, row in updates:
                j.save_proof(key, row)
            if failure is not None:
                j.failure("result_integrity", failure, immediate=True, occurrence=fresh)
            elif complete:
                j.delete("incident", "result_integrity")

    def report(self) -> FlushReport:
        j, s = self.j, self.s
        ready = j.count("proof", "ready")
        if j.count("inbox") and not self.reasons:
            self.reasons.add("inbox_pending")
        unresolved = j.count("proof", *jn._UNRESOLVED)
        first = next(j.rows("proof", *jn._UNRESOLVED, limit=1), None)
        reasons = Counter({key: count for key, count in j.rows("count", limit=-1)})
        held = reasons.pop("@held", 0)
        awaiting = reasons["awaiting_result"]
        alerts = [code for stream in ("home", "hub") if (code := j.meta(stream + "_alert")) is not None]
        reasons.update(self.reasons)
        reasons.update(alerts)
        state = (State.HELD if held or alerts or reasons["capture_conflict"] or reasons["proof_changed"] else
                 State.DEFERRED if self.reasons or j.meta("active") else State.OK)
        home, hub = (j.meta(stream) for stream in ("home", "hub"))
        return FlushReport(state, s.settings.clock(), tuple(sorted((k, n) for k, n in reasons.items() if n)),
                           ready, unresolved, held, awaiting, jn._date_time(first[1]["occurred_at"]) if first else None,
                           home["commit"] if home else None, hub["commit"] if hub else None, j.meta("observation"))

    def run(self) -> FlushReport:
        s, j = self.s, self.j
        if isinstance(s.scanner, m.Gitleaks):
            s.scanner.scratch.mkdir(mode=0o700, exist_ok=True)
            jn._private(s.scanner.scratch, directory=True)
        try:
            collect_deadline = monotonic() + max(0.0, self.push_deadline - monotonic()) / 3
            with cli.bounded(collect_deadline):
                self.collect(collect_deadline)
        except m.ToolError:
            self.reasons.add("locator_budget")
        with cli.bounded(self.tool_deadline):
            home_ok = self.store("home", s.home)
            hub_ok = self.store("hub", s.hub)
            base = self.fetch("home", s.home) if home_ok else None
            active = j.active(s.home)
            if home_ok and active is not None:
                self.reconcile(active, base)
            else:
                with self.tx():
                    if base is not None:
                        self.save("home", s.home, base)
                    if (base is None or not base.complete) and j.meta("observation") is not None:
                        j.set("observation", "unobserved")
            if (base is not None and base.complete and not self.pushed and j.meta("active") is None
                    and not j.meta("home_alert") and monotonic() < self.push_deadline):
                # No-push settlement leaves the pass free to take one ready batch.
                try:
                    with cli.bounded(self.push_deadline):
                        intent = self.select(base)
                    if intent is not None:
                        self.reconcile(intent, base)
                except m.ToolError:
                    self.reasons.add("prepare_budget")
            if hub_ok:
                self.results(self.fetch("hub", s.hub))
        with self.tx():
            report = self.report()
            snapshot = asdict(report)
            for key in ("observed_at", "oldest_unresolved_at"):
                snapshot[key] = jn._time(snapshot[key]) if snapshot[key] is not None else None
            j.set("snapshot", snapshot)
        return report
