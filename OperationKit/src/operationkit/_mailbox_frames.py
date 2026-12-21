"""Pure mailbox wire, routing, and identity checks (Core schema selection is injected)."""
from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from .canonical import canonical, sha256
from .versions import UnsupportedContract

_ID = r"[a-z][a-z0-9_-]*(?:\.[a-z0-9][a-z0-9_-]*)*"
_VERSION = r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}"
_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])")
_CANDIDATE = re.compile(rf"instances/({_ID})/candidates/([0-9]{{4}})/(0[1-9]|1[0-2])/(candidate\.[0-9a-f]{{32}})/r([1-9][0-9]*)\.json")
_RESULT = re.compile(rf"receipts/({_ID})/({_ID})/([0-9a-f]{{64}})\.json")
_RELEASE = re.compile(rf"releases/({_ID})/({_ID})/({_VERSION})/(assertion|review|release|promotion)/({_ID})\.json")
HUB = "lemnosisland"
CANDIDATE = "experience.candidate"
RESULT = "experience.mailbox-result"
_RELEASE_TYPES = {
    "assertion": ("experience.semantic-assertion", "SemanticAssertion", "assertion_id", "semantic_assertion"),
    "review": ("experience.semantic-assertion-review", "SemanticAssertionReview", "review_id", "assertion_review"),
    "release": ("experience.capability-release", "CapabilityRelease", "capability_id", "capability_release"),
    "promotion": ("experience.capability-promotion-receipt", "CapabilityPromotionReceipt", "receipt_id", "capability_release"),
}
Codec = Callable[[str, str, str, dict[str, Any]], None]
Tuples = Sequence[Mapping[str, str]]
Limits = Mapping[str, int]


class MailboxError(ValueError):
    """A local mailbox validation failure. Diagnostics never contain frame text."""

    def __init__(self, message: str, *, code: str = "INVALID_PAYLOAD"):
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class Origin:
    """Authenticated data authority from owner-local repo and signer pins, not frame text."""
    repo_id: str
    operation_id: str
    principal: str
    instance: str

    def __post_init__(self) -> None:
        path_token(self.repo_id, "")
        for value in (self.operation_id, self.principal, self.instance):
            _id(value)


@dataclass(frozen=True, slots=True)
class Frame:
    envelope: dict[str, Any] = field(repr=False)
    payload: dict[str, Any] = field(repr=False)
    raw: bytes = field(repr=False)
    payload_bytes: bytes = field(repr=False)


def _id(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 96 or not re.fullmatch(_ID, value):
        raise MailboxError("invalid mailbox identity")
    return value


def path_token(repo_id: str, path: str) -> str:
    """First 32 hex digits of SHA-256 over the stable repo ID, LF, and exact path."""
    if not repo_id or any(c in repo_id for c in "\0\r\n"):
        raise MailboxError("invalid stable mailbox repo ID")
    return sha256(f"{repo_id}\n{path}".encode("utf-8"))[:32]


def utc(value: Any, *, require_utc: bool = False) -> datetime:
    if not isinstance(value, str) or len(value) > 40 or not _TIME.fullmatch(value):
        raise MailboxError("invalid mailbox timestamp")
    if require_utc and not value.endswith(("Z", "+00:00")):
        raise MailboxError("mailbox timestamp must be UTC")
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise MailboxError("invalid mailbox timestamp") from None


def digest(data: bytes) -> str:
    return "sha256:" + sha256(data)


def candidate_path(instance: str, occurred_at: str, candidate_id: str, revision: int = 1) -> str:
    timestamp = utc(occurred_at)
    if type(revision) is not int or revision <= 0:
        raise MailboxError("invalid candidate revision")
    path = (f"instances/{_id(instance)}/candidates/{timestamp.year:04d}/{timestamp.month:02d}/"
            f"{_id(candidate_id)}/r{revision}.json")
    candidate_slot(path)
    return path


def candidate_slot(path: str) -> tuple[str, str, str, str, int]:
    match = _CANDIDATE.fullmatch(path) if len(path) <= 512 else None
    if not match:
        raise MailboxError("invalid candidate path")
    instance, year, month, candidate_id, rev = match.groups()
    return _id(instance), year, month, candidate_id, int(rev)


DEFAULT_REF = "refs/heads/main"
HUB_REF = "refs/heads/hub"
_PRODUCER_REF = re.compile(rf"refs/heads/mailbox/({_ID})/({_ID})")


def stream_ref(ref: str) -> tuple[str, str | None] | None:
    if ref == DEFAULT_REF:
        return None
    if ref == HUB_REF:
        return HUB, None
    match = _PRODUCER_REF.fullmatch(ref) if isinstance(ref, str) and len(ref) <= 212 else None
    if not match or match[1] == HUB or any(part.endswith(".lock") for part in match.groups()):
        raise MailboxError("invalid pinned mailbox ref")
    return _id(match[1]), _id(match[2])


def shared_codec(codecs: Codec) -> Codec:
    """Shared-layout floor, not a version lookup or compatibility range."""
    def validate(profile: str, kind: str, version: str, record: dict[str, Any]) -> None:
        minimum = (1, 3, 0) if profile == "interop" else (1, 2, 1)
        if tuple(map(int, _marker(version).split("."))) < minimum:
            raise MailboxError("codec predates the shared layout", code="UNSUPPORTED_CONTRACT")
        return codecs(profile, kind, version, record)
    return validate


def data_path(path: str, operation: str) -> tuple[str, ...]:
    if len(path) > 512:
        raise MailboxError("mailbox path exceeds bounds")
    if operation != HUB:
        instance, *_ = candidate_slot(path)
        return (instance,)
    match = _RESULT.fullmatch(path)
    if match:
        recipient, instance, path_hash = match.groups()
        return "result", _id(recipient), _id(instance), path_hash
    match = _RELEASE.fullmatch(path)
    if match:
        recipient, capability, version, kind, record_id = match.groups()
        if len(version) <= 32:
            return kind, _id(recipient), _id(capability), version, _id(record_id)
    raise MailboxError("invalid hub path")


def limit(limits: Limits, name: str, *, allow_zero: bool = False) -> int:
    value = limits.get(name)
    if type(value) is not int or value < (0 if allow_zero else 1):
        raise ValueError(f"invalid adopted mailbox limit: {name}")
    return value


def _json_value(value: Any) -> None:
    if type(value) is dict:
        for key, child in value.items():
            if type(key) is not str:
                raise ValueError
            _json_value(child)
    elif type(value) is list:
        for child in value:
            _json_value(child)
    elif type(value) is float:
        if not math.isfinite(value):
            raise ValueError
    elif value is not None and type(value) not in (str, int, bool):
        raise ValueError


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError
    return value


def _forbid_constant(_: str) -> None:
    raise ValueError


def parse(raw: bytes, limits: Limits) -> Frame:
    if type(raw) is not bytes or len(raw) > limit(limits, "max_frame_bytes"):
        raise MailboxError("mailbox frame exceeds adopted bounds")
    try:
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_forbid_constant)
        _json_value(body)  # Also rejects floats parsed as infinity from finite-looking literals.
        if (type(body) is not dict or body.keys() != {"envelope", "payload"}
                or any(type(record) is not dict for record in body.values()) or canonical(body) != raw):
            raise ValueError
        payload = canonical(body["payload"])
    except (ValueError, RecursionError):
        raise MailboxError("not an exact canonical mailbox frame") from None
    if len(payload) > limit(limits, "max_payload_bytes"):
        raise MailboxError("mailbox payload exceeds adopted bounds")
    return Frame(body["envelope"], body["payload"], raw, payload)


def _marker(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 32 or not re.fullmatch(_VERSION, value):
        raise MailboxError("missing or invalid exact mailbox codec marker", code="UNSUPPORTED_CONTRACT")
    return value


def _validate(codecs: Codec, profile: str, kind: str, version: str, value: dict[str, Any]) -> None:
    try:
        result = codecs(profile, kind, version, deepcopy(value))
    except UnsupportedContract:
        raise MailboxError("exact mailbox codec not installed", code="UNSUPPORTED_CONTRACT") from None
    except MailboxError:
        raise
    except ValueError:
        raise MailboxError("mailbox schema rejected record") from None
    if result is not None:
        raise MailboxError("mailbox validator must return None on success")


def route(frame: Frame, origin: Origin, path: str, tuples: Tuples) -> str:
    """Check attributable route and path identity before codec/age reinterpretation."""
    e, p = frame.envelope, frame.payload
    parts = data_path(path, origin.operation_id)
    if origin.operation_id != HUB:
        instance, _, _, candidate_id, revision = candidate_slot(path)
        expected = (CANDIDATE, candidate_id, HUB, revision, "submission." + candidate_id)
        if (instance != origin.instance or p.get("source_instance_id") != instance
                or p.get("owner_operation_id") != origin.operation_id or p.get("candidate_id") != candidate_id
                or p.get("idempotency_key") != expected[4]):
            raise MailboxError("candidate identity does not match its authenticated route", code="FORBIDDEN")
    else:
        kind, recipient, *slot = parts
        if kind == "result":
            instance, path_hash = slot
            record_id = p.get("result_id")
            payload_type = RESULT
            if (p.get("producer_operation_id") != recipient or p.get("source_instance_id") != instance
                    or p.get("candidate_path_digest") != "sha256:" + path_hash):
                raise MailboxError("result identity does not match its hub path")
        else:
            payload_type, _, id_field, _ = _RELEASE_TYPES[kind]
            capability_id, capability_version, record_id = slot
            if p.get(id_field) != record_id:
                raise MailboxError("hub payload identity does not match its path")
            if kind in ("release", "promotion") and (p.get("capability_id"), p.get("capability_version")) != (capability_id, capability_version):
                raise MailboxError("capability tuple does not match its hub path")
            if kind == "release" and not ((p.get("promotion_scope") == "operation" and p.get("target_operation_id") == recipient)
                                          or (p.get("promotion_scope") == "global" and "target_operation_id" not in p)):
                raise MailboxError("capability scope does not match its explicit recipient", code="SCOPE_DENIED")
        expected = (payload_type, _id(record_id), recipient, 1, "publication." + path_token(origin.repo_id, path))
    fields = ("payload_type", "payload_reference_id", "recipient_operation_id", "revision", "idempotency_key")
    token = path_token(origin.repo_id, path)
    if (tuple(e.get(field) for field in fields) != expected or type(e.get("revision")) is not int
            or e.get("sender_operation_id") != origin.operation_id or e.get("sender_principal_id") != origin.principal
            or e.get("message_id") != "msg." + token or e.get("request_id") != "req." + token
            or e.get("resource_owner_operation_id") != HUB or "correlation_id" in e
            or e.get("classification") not in ("public", "internal")):
        raise MailboxError("envelope does not match the authenticated mailbox route", code="FORBIDDEN")
    hops = e.get("hop_count")
    if type(hops) is not int or hops < 0:
        raise MailboxError("invalid mailbox hop count")
    if hops > 0:
        raise MailboxError("mailbox does not permit forwarded frames", code="HOP_LIMIT")
    keys = ("message_kind", "purpose", "payload_type", "action", "resource_kind", "scope", "resource_id")
    # `sender` is the Core tuple selector; `producer` resolves to the repo's authenticated Operation.
    if not any(all(key in rule and e.get(key) == rule[key] for key in keys)
               and ((origin.operation_id != HUB and rule.get("sender") == "producer")
                    or (origin.operation_id == HUB and rule.get("sender") == HUB)) for rule in tuples):
        raise MailboxError("envelope tuple not permitted by adopted mailbox policy", code="FORBIDDEN")
    return expected[0]


def _candidate(frame: Frame, origin: Origin, path: str) -> None:
    e, p = frame.envelope, frame.payload
    instance, _, _, candidate_id, revision = candidate_slot(path)
    if (candidate_path(instance, p.get("occurred_at"), candidate_id, revision) != path
            or e["classification"] != p.get("classification")):
        raise MailboxError("candidate month or classification does not match route")
    for pin in ("semantic_version", "semantic_digest", "semantic_term_ids"):
        if pin not in p or e.get(pin) != p[pin]:
            raise MailboxError("candidate semantic pins do not match envelope", code="SEMANTIC_PROFILE_UNKNOWN")
    terms = p["semantic_term_ids"]
    if not isinstance(terms, list) or any(not isinstance(t, str) for t in terms) or terms != sorted(set(terms)):
        raise MailboxError("candidate semantic terms are not sorted and unique")
    source = p.get("source_record")
    if (not isinstance(source, dict) or source.get("owner_operation_id") != origin.operation_id
            or not all(isinstance(p.get(field), str) and p[field] for field in ("source_event_id", "source_revision"))
            or source.get("source_revision") != p["source_revision"]):
        raise MailboxError("candidate source provenance is not same-owner and revision-pinned")
    identity = [origin.operation_id, instance, p["source_event_id"], p["source_revision"]]
    body = {k: v for k, v in p.items() if k not in {"candidate_id", "idempotency_key", "candidate_fingerprint"}}
    if candidate_id != "candidate." + sha256(canonical(identity))[:32] or p.get("candidate_fingerprint") != digest(canonical(body)):
        raise MailboxError("candidate identity or fingerprint mismatch", code="DIGEST_MISMATCH")
    content, references = p.get("content"), p.get("evidence_references")
    if (not isinstance(content, dict) or content.keys() != {"observation", "evidence"}
            or not isinstance(content.get("observation"), str) or not content["observation"].strip()
            or not isinstance(content.get("evidence"), list) or len(content["evidence"]) > 8
            or not isinstance(references, list)):
        raise MailboxError("missing or invalid inline candidate content")
    refs = {}
    for ref in references:
        if not isinstance(ref, dict):
            raise MailboxError("invalid inline evidence reference")
        artifact = _id(ref.get("artifact_id"))
        if artifact in refs:
            raise MailboxError("duplicate evidence reference")
        refs[artifact] = ref
    for evidence in content["evidence"]:
        if not isinstance(evidence, dict) or evidence.keys() != {"artifact_id", "text"} or not isinstance(evidence["text"], str):
            raise MailboxError("invalid inline evidence")
        ref = refs.pop(_id(evidence["artifact_id"]), {})
        text = evidence["text"].encode("utf-8")
        if (ref.get("owner_operation_id") != origin.operation_id or ref.get("availability") != "unavailable"
                or ref.get("media_type") != "text/plain" or "export_capability_id" in ref
                or ref.get("classification") not in ("public", "internal") or ref.get("content_digest") != digest(text)
                or type(ref.get("size_bytes")) is not int or ref["size_bytes"] != len(text)):
            raise MailboxError("inline evidence does not match its safe same-owner snapshot")
    if refs:
        raise MailboxError("candidate has evidence references without snapshots")


def check_age(frame: Frame, now: datetime, limits: Limits) -> None:
    """Only call for a first admission or an unpublished intent, never for replay."""
    if now.utcoffset() != timedelta(0):
        raise ValueError("mailbox clock must be timezone-aware UTC")
    issued = utc(frame.envelope.get("issued_at"))
    age = (now.astimezone(timezone.utc) - issued).total_seconds()
    if age < -limit(limits, "max_future_clock_skew_seconds", allow_zero=True):
        raise MailboxError("mailbox publication clock is ahead of the allowed skew")
    ttl = frame.envelope.get("ttl_seconds")
    if type(ttl) is not int or not 0 < ttl <= limit(limits, "max_ttl_seconds"):
        raise MailboxError("mailbox TTL outside adopted bounds")
    if age >= ttl:
        raise MailboxError("mailbox submission expired", code="EXPIRED")


def decode_frame(raw: bytes, *, origin: Origin, path: str, tuples: Tuples, limits: Limits,
                 codecs: Codec, now: datetime | None = None) -> Frame:
    """Validate exact wire bytes. The caller supplies adopted policy and exact codec validation."""
    frame = parse(raw, limits)
    kind = route(frame, origin, path, tuples)
    e, p = frame.envelope, frame.payload
    ev, pv = _marker(e.get("schema_version")), _marker(p.get("schema_version"))
    if e.get("contract_version") != ev or e.get("payload_schema_version") != pv:
        raise MailboxError("mailbox codec markers disagree", code="UNSUPPORTED_CONTRACT")
    if (type(e.get("payload_size_bytes")) is not int or e["payload_size_bytes"] != len(frame.payload_bytes)
            or e.get("payload_digest") != digest(frame.payload_bytes)):
        raise MailboxError("mailbox payload digest or size mismatch", code="DIGEST_MISMATCH")
    ttl = e.get("ttl_seconds")
    maximum = limit(limits, "max_ttl_seconds")
    if type(ttl) is not int or not 0 < ttl <= maximum or (origin.operation_id == HUB and ttl != maximum):
        raise MailboxError("mailbox TTL outside adopted bounds")
    utc(e.get("issued_at"))
    _validate(codecs, "interop", "InterOpsEnvelope", ev, e)
    if kind == CANDIDATE:
        _validate(codecs, "experience", "ExperienceCandidate", pv, p)
        _candidate(frame, origin, path)
        if now is not None:
            check_age(frame, now, limits)
        return frame
    hub_kind = data_path(path, HUB)[0]
    receipt = None
    if kind == RESULT:
        record, term = "ExperienceMailboxResult", "interop_message"
        if p.get("disposition") == "admitted" and "code" not in p and isinstance(p.get("receipt"), dict):
            receipt = p["receipt"]
            receipt_version = _marker(receipt.get("schema_version"))
    else:
        _, record, _, term = _RELEASE_TYPES[hub_kind]
    _validate(codecs, "experience", record, pv, p)
    if e.get("semantic_term_ids") != ["agentfabric.core." + term]:
        raise MailboxError("hub semantic term does not match payload type", code="SEMANTIC_PROFILE_UNKNOWN")
    if kind == RESULT:
        utc(p.get("decided_at"), require_utc=True)
        if receipt is not None:
            _validate(codecs, "experience", "ExperienceDeliveryReceipt", receipt_version, receipt)
            if (receipt.get("disposition"), receipt.get("admission_level")) != ("admitted", "owner_durable"):
                raise MailboxError("result receipt is not a durable admission")
        elif not (p.get("disposition") == "rejected" and "receipt" not in p and isinstance(p.get("code"), str)):
            raise MailboxError("invalid mailbox result disposition")
    if hub_kind == "assertion" and (not isinstance(p.get("claim"), str) or p.get("value_digest") != digest(p["claim"].encode("utf-8"))):
        raise MailboxError("assertion claim digest mismatch", code="DIGEST_MISMATCH")
    if hub_kind == "release" and (not isinstance(p.get("release_content"), str)
            or p.get("payload_digest") != digest(p["release_content"].encode("utf-8"))
            or p.get("capability_digest") != digest(canonical({k: v for k, v in p.items() if k != "capability_digest"}))):
        raise MailboxError("release content or capability digest mismatch", code="DIGEST_MISMATCH")
    return frame


def encode_frame(envelope: dict[str, Any], payload: dict[str, Any], *, origin: Origin, path: str,
                 tuples: Tuples, limits: Limits, codecs: Codec, now: datetime | None = None) -> bytes:
    """Encode without silently filling or changing any pins, markers or digests."""
    try:
        _json_value(envelope)
        _json_value(payload)
        raw = canonical({"envelope": envelope, "payload": payload})
    except (ValueError, RecursionError):
        raise MailboxError("mailbox records are not strict JSON values") from None
    return decode_frame(raw, origin=origin, path=path, tuples=tuples, limits=limits, codecs=codecs, now=now).raw