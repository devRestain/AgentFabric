"""References-only Experience transport to an authenticated Unix InterOps receiver.

Learning owns eligibility and durable outbox transitions. A dispatched request is never
replayed automatically: recovery queries its original effective request digest.
"""

from __future__ import annotations

import re
import socket
from pathlib import Path
from typing import Any

from operationkit.canonical import canonical, sha256
from operationkit.interops import MAX_FRAME, Unavailable, exchange, load_secret, request_digest

from .core_records import DIGEST_RE, SEMVER_RE, AdoptedCore, adopted_core
from .util import iso, parse_iso

EXPERIENCE_RECEIVER = "lemnosisland"

_ID = re.compile(r"[a-z][a-z0-9_-]*(\.[a-z0-9][a-z0-9_-]*)*")
_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})")
_RECEIPT_FIELDS = {"admission_level", "candidate_id", "disposition", "idempotency_key",
                   "owner_operation_id", "payload_digest", "receipt_id", "received_at",
                   "recipient_operation_id", "source_revision"}
_REFUSED = {"INVALID_PAYLOAD", "DIGEST_MISMATCH", "SCOPE_DENIED", "FORBIDDEN", "EXPIRED",
            "SEMANTIC_PROFILE_UNKNOWN", "IDEMPOTENCY_CONFLICT", "RATE_LIMITED", "MIGRATION_REQUIRED"}


class IncompatibleExperienceProfile(ValueError):
    """A queued candidate has a missing or incompatible Experience profile version."""


def _binding(owner) -> tuple[Path, Path] | None:
    endpoint = owner.setting("C9", "lemnosisland_socket")
    credential = owner.setting("C9", "lemnosisland_credential_file")
    if not endpoint and not credential:
        return None
    if not isinstance(endpoint, str) or not isinstance(credential, str) \
            or not Path(endpoint).is_absolute() or not Path(credential).is_absolute():
        raise ValueError("C9 LemnosIsland requires absolute socket and credential-file paths")
    return Path(endpoint), Path(credential)


def configured(owner) -> bool:
    return _binding(owner) is not None


def status(owner) -> str:
    binding = _binding(owner)
    if binding is None:
        return "unconfigured"
    try:
        load_secret(binding[1])
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(0.5)
            connection.connect(str(binding[0]))
        return "reachable"
    except (OSError, ValueError):
        return "unreachable"


def _profile(owner) -> tuple[AdoptedCore, dict]:
    """Read the live Core and its current ExperienceCandidate schema under adoption."""
    core = adopted_core(owner.config.root)
    return core, core.schema("ExperienceCandidate")


def _exportable(candidate: dict, schema: dict) -> bool:
    """Reject undeclared text fields before crossing the transport boundary."""
    if not isinstance(candidate, dict) or not set(candidate).issubset(schema["properties"]) \
            or not set(schema["required"]).issubset(candidate):
        return False
    for field in ("core_version", "core_digest", "semantic_version", "semantic_digest"):
        value = candidate[field]
        pattern = DIGEST_RE if field.endswith("_digest") else SEMVER_RE
        if not isinstance(value, str) or not pattern.fullmatch(value):
            return False
    source = candidate["source_record"]
    source_schema = schema["properties"]["source_record"]
    if not isinstance(source, dict) or set(source) != set(source_schema["properties"]):
        return False
    evidence_schema = schema["properties"]["evidence_references"]["items"]
    evidence = candidate["evidence_references"]
    return candidate["classification"] in {"public", "internal"} and isinstance(evidence, list) and all(
        isinstance(ref, dict) and set(ref).issubset(evidence_schema["properties"])
        and set(evidence_schema["required"]).issubset(ref)
        and ref["classification"] in {"public", "internal"}
        and ref["availability"] == "available_by_owner_export"
        for ref in evidence)


def prepare(owner, entry: dict[str, Any]) -> dict[str, Any]:
    """Build once; caller commits this value as ``entry.interops`` before dispatch."""
    core, schema = _profile(owner)
    selected, catalog = core.pins("interop"), core.catalog
    if not core.supports_major("experience", entry.get("experience_profile_version")):
        raise IncompatibleExperienceProfile("queued candidate has a missing or incompatible Experience profile version")
    candidate, outbox = entry["candidate"], entry["outbox"]
    if owner.config.operation_id != "knowledgeos" or not _exportable(candidate, schema):
        raise ValueError("Experience is not a references-only KnowledgeOS export")
    data = canonical(candidate)
    payload_digest = "sha256:" + sha256(data)
    expected = {"candidate_id": candidate["candidate_id"], "owner_operation_id": "knowledgeos",
                "recipient_operation_id": EXPERIENCE_RECEIVER, "idempotency_key": candidate["idempotency_key"],
                "payload_digest": payload_digest}
    if any(outbox.get(key) != value for key, value in expected.items()) \
            or candidate["owner_operation_id"] != "knowledgeos":
        raise ValueError("Experience outbox identity or payload differs")
    if len(data) > catalog["limits"]["max_experience_candidate_bytes"]:
        raise ValueError("Experience candidate exceeds the Core byte limit")
    key = sha256(candidate["idempotency_key"].encode("utf-8"))
    envelope = {
        **selected, "contract_version": selected["schema_version"],
        "message_id": f"knowledgeos.message.{key}", "request_id": f"knowledgeos.request.{key}",
        "message_kind": "standard_submission", "idempotency_key": candidate["idempotency_key"],
        "sender_operation_id": "knowledgeos", "sender_principal_id": "knowledgeos.local",
        "recipient_operation_id": EXPERIENCE_RECEIVER, "purpose": "experience_submission", "action": "submit",
        "scope": "experience", "resource_owner_operation_id": EXPERIENCE_RECEIVER, "resource_kind": "exchange",
        "resource_id": f"exchange.{EXPERIENCE_RECEIVER}.experience", "payload_type": "experience.candidate",
        "payload_reference_id": candidate["candidate_id"], "payload_digest": payload_digest,
        "payload_size_bytes": len(data), "classification": candidate["classification"],
        "semantic_term_ids": candidate["semantic_term_ids"], "issued_at": iso(owner.clock.now()),
        "ttl_seconds": catalog["limits"]["experience_ttl_seconds"], "hop_count": 0, "revision": 1,
    }
    fields = catalog["digest_policy"]["effective_request_fields"]
    return {"envelope": envelope, "request_digest": request_digest(envelope, fields)}


def _receipt(value: Any, entry: dict) -> dict | None:
    if not isinstance(value, dict) or set(value) != _RECEIPT_FIELDS \
            or value["admission_level"] != "owner_durable" or value["disposition"] not in {"admitted", "rejected"}:
        return None
    envelope = entry["interops"]["envelope"]
    expected = {"candidate_id": envelope["payload_reference_id"], "owner_operation_id": "knowledgeos",
                "recipient_operation_id": EXPERIENCE_RECEIVER, "idempotency_key": envelope["idempotency_key"],
                "payload_digest": envelope["payload_digest"]}
    if any(value[key] != expected_value for key, expected_value in expected.items()):
        return None
    for name in ("receipt_id", "source_revision"):
        if not isinstance(value[name], str) or len(value[name]) > 96 or not _ID.fullmatch(value[name]):
            return None
    timestamp = value["received_at"]
    if not isinstance(timestamp, str) or len(timestamp) > 40 or not _TIMESTAMP.fullmatch(timestamp):
        return None
    try:
        if parse_iso(timestamp).tzinfo is None:
            return None
    except (TypeError, ValueError):
        return None
    return value


def deliver(owner, entry: dict[str, Any]) -> dict[str, Any]:
    """Admit a pending entry, or query an unknown original request without resending."""
    result = {"delivery": "unknown", "receipt": None, "last_error_code": "OUTCOME_UNKNOWN"}
    query_only = entry["delivery"] in {"unknown", "delivering"}
    if entry["delivery"] not in {"pending", "unknown", "delivering"}:
        return result
    binding = _binding(owner)
    if binding is None:
        return {**result, "delivery": "unknown" if query_only else "pending", "last_error_code": "UNAVAILABLE"}
    if not entry.get("experience_profile_version"):
        raise IncompatibleExperienceProfile("queued candidate has a missing Experience profile version")
    candidate, envelope = entry["candidate"], entry["interops"]["envelope"]
    if envelope.get("recipient_operation_id") != EXPERIENCE_RECEIVER:
        raise ValueError("Experience request has no compatible queue binding")
    if (envelope["payload_digest"] != "sha256:" + sha256(canonical(candidate))
            or envelope["payload_size_bytes"] != len(canonical(candidate))
            or envelope["payload_reference_id"] != candidate["candidate_id"]
            or envelope["idempotency_key"] != candidate["idempotency_key"]):
        return {**result, "last_error_code": "DIGEST_MISMATCH"}
    request = ({"method": "query_admission", "sender_operation_id": "knowledgeos",
                "idempotency_key": envelope["idempotency_key"],
                "request_digest": entry["interops"]["request_digest"]} if query_only else
               {"method": "admit", "envelope": envelope, "candidate": candidate})
    body = canonical(request)
    if not 2 <= len(body) <= MAX_FRAME:
        return {**result, "delivery": "unknown" if query_only else "rejected", "last_error_code": "INVALID_PAYLOAD"}
    try:
        secret = load_secret(binding[1])
    except (OSError, ValueError):
        return {**result, "delivery": "unknown" if query_only else "pending", "last_error_code": "SCOPE_DENIED"}
    try:
        response = exchange(binding[0], secret, body,
                            timeout=float(owner.setting("C9", "lemnosisland_timeout_seconds", 5)))
        if set(response) != {"ok", "result"}:
            return result
        if response["ok"] is False:
            error = response["result"]
            code = error.get("code") if isinstance(error, dict) else None
            return {**result, "delivery": "rejected" if not query_only and code in _REFUSED else "unknown",
                    "last_error_code": code if isinstance(code, str) else "OUTCOME_UNKNOWN"}
        if response["ok"] is not True:
            return result
        receipt = _receipt(response["result"], entry)
        if receipt is not None:
            return {"delivery": "delivered" if receipt["disposition"] == "admitted" else "rejected",
                    "receipt": receipt, "last_error_code": None}
    except Unavailable:
        return {**result, "delivery": "unknown" if query_only else "pending", "last_error_code": "UNAVAILABLE"}
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return result
