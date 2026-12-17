"""Private, owner-configured ProductForge Experience mailbox entry point."""
from __future__ import annotations

import json
import os
import re
import stat
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker, SchemaError, ValidationError
from operationkit.core import AdoptedCore
from operationkit.mailbox import Binding, Frame, GitTools, Gitleaks, MailboxError, Origin, PassBudget, SSHRemote, Signer, SigningKey
from operationkit.versions import SchemaRegistryBuilder, UnsupportedContract

from productforge import config, work_records
from productforge.experience_types import CandidatePins, CheckFrame, CodecFactory, ExitCode, Report, RunState, Settings
from productforge.models import OPERATION_ID

_HUB = "lemnosisland"
_BUDGET = PassBudget(128, 256, 17 * 1024 * 1024)
_CODECS = (
    ("interop", "InterOpsEnvelope"),
    ("experience", "ExperienceCandidate"),
    ("experience", "ExperienceMailboxResult"),
    ("experience", "ExperienceDeliveryReceipt"),
)
_CANDIDATE = "experience.candidate"
_RESULT = "experience.mailbox-result"
_TUPLE_FIELDS = ("message_kind", "purpose", "payload_type", "action", "resource_kind", "scope", "resource_id")
_GRANT_FIELDS = ("sender_operation_id", "recipient_operation_id", "action", "purpose")
_DATE_TIME = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
_UTC = re.compile(_DATE_TIME + r"(?:\.[0-9]{1,6})?(?:Z|\+00:00)")
_RFC3339 = re.compile(_DATE_TIME + r"(?:\.[0-9]+)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])")
_FORMATS = FormatChecker()
_LABEL = re.compile(r"[a-z][a-z0-9_-]*(?:\.[a-z0-9][a-z0-9_-]*)*")


class _ConfigError(ValueError):
    pass


@_FORMATS.checks("date-time", raises=ValueError)
def _valid_date_time(value: Any) -> bool:
    # jsonschema's built-in date-time checker needs an optional dependency not in our lock.
    if not isinstance(value, str):
        return True
    value = value.upper()
    if not _RFC3339.fullmatch(value):
        return False
    datetime.fromisoformat(value)
    return True


def _validator(schema: dict, record: Any) -> None:
    try:
        Draft202012Validator(schema, format_checker=_FORMATS).validate(record)
    except ValidationError:
        raise MailboxError("mailbox schema rejected record") from None


def build_codecs_factory(core: AdoptedCore, *, exact: tuple[tuple[str, str, str], ...]) -> CodecFactory:
    """Install one exact adopted codec per declared type, without historical fallback."""
    accepted = {(profile, kind): frozenset((version,)) for profile, kind, version in exact}
    if len(accepted) != len(exact) or len({kind for _, kind in accepted}) != len(exact):
        raise ValueError("expected one exact codec per record type")
    registry = SchemaRegistryBuilder.from_adopted_core(core, (kind for _, kind in accepted), _validator).build()
    for profile, kind, version in exact:
        installed = registry.versions(profile, kind)
        if version not in installed:
            raise UnsupportedContract(profile, kind, version, installed)
        Draft202012Validator.check_schema(core.schema(kind))

    def validate(profile: str, kind: str, version: str, record: dict) -> None:
        registry.validate(profile, kind, version, accepted.get((profile, kind), ()), record)

    return lambda: validate


def _object(value: Any, keys: str, *, optional: str = "") -> dict:
    required = set(keys.split())
    if not isinstance(value, dict) or not required <= value.keys() <= required | set(optional.split()):
        raise ValueError("invalid binding fields")
    return value


def _array(value: Any) -> list:
    if not isinstance(value, list):
        raise ValueError("expected binding array")
    return value


def _string(value: Any) -> str:
    if not isinstance(value, str) or not value or any(c in value for c in "\0\r\n"):
        raise ValueError("expected nonempty binding string")
    return value


def _label(value: Any) -> str:
    value = _string(value)
    if len(value) > 96 or not _LABEL.fullmatch(value):
        raise ValueError("invalid opaque binding label")
    return value


def _path(value: Any) -> Path:
    path = Path(_string(value))
    if not path.is_absolute() or ".." in path.parts or path.anchor != "/":
        raise ValueError("expected an absolute binding path")
    return path


def _timeout(value: Any) -> float:
    if type(value) not in (int, float):
        raise ValueError("expected numeric tool timeout")
    return float(value)  # Kit validates positivity and finiteness.


def _unique_object(pairs: list[tuple[str, Any]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate binding field")
    return result


def _bad_constant(_: str) -> None:
    raise ValueError("nonfinite binding number")


def _read_binding(path: Path) -> dict | None:
    try:
        if path.parent.resolve() != path.parent:
            path.lstat()  # Missing still means disabled; do not open a redirected binding.
            raise ValueError("binding path traverses a symlink")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.geteuid():
            raise ValueError("binding must be an owner-local regular 0600 file")
        raw = json.loads(stream.read().decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_bad_constant)
    if (not isinstance(raw, dict) or type(raw.get("format")) is not int or raw["format"] != 1
            or type(raw.get("enabled")) is not bool):
        raise ValueError("invalid Experience binding header")
    return raw


def _mailbox(raw: dict, operation: str, directory: Path, tools: GitTools, ssh: Path, launcher: Path,
             policy: dict) -> Binding:
    row = _object(raw, "repo_id url genesis allowed_signers known_hosts identity signers quarantined_commits")
    repo_id = _string(row["repo_id"])
    signers = []
    for signer in _array(row["signers"]):
        pin = _object(signer, "fingerprint principal instance role", optional="last_trusted_commit")
        retired = pin.get("last_trusted_commit")
        signers.append(Signer(_string(pin["fingerprint"]), _label(pin["principal"]), _label(pin["instance"]),
                              repo_id, _string(pin["role"]), _string(retired) if retired is not None else None))
    quarantine = tuple(map(_string, _array(row["quarantined_commits"])))
    if len(set(quarantine)) != len(quarantine):
        raise ValueError("duplicate quarantine pin")
    remote = SSHRemote(_string(row["url"]), ssh, launcher, _path(row["known_hosts"]), _path(row["identity"]))
    return Binding(repo_id, operation, directory, remote, _string(row["genesis"]), tools,
                   _path(row["allowed_signers"]), tuple(signers), policy["tuples"], policy["limits"], _BUDGET,
                   frozenset(quarantine))


def _check_frame_factory(core: AdoptedCore, policy: dict, home: Origin, hub: Binding, pins: CandidatePins,
                         raw: dict, result_terms: tuple[str, ...]) -> CheckFrame:
    routes = {}
    for kind, selector, sender, recipient in ((_CANDIDATE, "producer", OPERATION_ID, _HUB),
                                               (_RESULT, _HUB, _HUB, OPERATION_ID)):
        route, = (row for row in policy["tuples"] if (row["payload_type"], row["sender"]) == (kind, selector))
        routes[kind] = (route, (sender, recipient, route["action"], route["purpose"]))
    grants = set()
    for grant in _array(raw["grants"]):
        row = _object(grant, " ".join(_GRANT_FIELDS))
        value = tuple(_string(row[key]) for key in _GRANT_FIELDS)
        if value in grants:
            raise ValueError("duplicate grant")
        grants.add(value)
    if grants != {grant for _, grant in routes.values()}:
        raise ValueError("missing or invalid explicit mailbox grants")

    schema = core.schema("PrincipalBinding")
    Draft202012Validator.check_schema(schema)
    principals = {}
    for row in _array(raw["principals"]):
        _validator(schema, row)
        principal = row["principal_id"]
        if principal in principals:
            raise ValueError("ambiguous principal binding")
        principals[principal] = row

    def principal_allowed(origin: Origin, submission: bool) -> bool:
        row = principals.get(origin.principal, {})
        return (row.get("active") is True and row.get("operation_id") == origin.operation_id
                and (not submission or _HUB in row["allowed_submission_recipients"]))

    hub_origins = {hub.origin(s) for s in hub.signers if s.role == "data"}
    if not principal_allowed(home, True) or not any(
            s.role == "data" and s.last_trusted_commit is None and principal_allowed(hub.origin(s), False)
            for s in hub.signers):
        raise ValueError("missing active mailbox principal binding")

    def check_terms(record: dict, terms: tuple[str, ...], *, required: bool) -> None:
        expected = {"semantic_version": pins.semantic_version, "semantic_digest": pins.semantic_digest,
                    "semantic_term_ids": list(terms)}
        # If an optional record pins a semantic bundle, require both parts of the pin.
        pinned = required or "semantic_version" in record or "semantic_digest" in record
        if any(record.get(key) != value for key, value in expected.items()
               if key in record or required or (pinned and key != "semantic_term_ids")):
            raise MailboxError("mailbox semantic pins do not match installed policy", code="SEMANTIC_PROFILE_UNKNOWN")

    def check_frame(origin: Origin, frame: Frame) -> None:
        envelope, payload = frame.envelope, frame.payload
        kind = envelope.get("payload_type")
        if kind not in (_CANDIDATE, _RESULT):
            raise MailboxError("unauthorized mailbox payload", code="FORBIDDEN")
        submission = kind == _CANDIDATE
        if (origin != home if submission else origin not in hub_origins) or not principal_allowed(origin, submission):
            raise MailboxError("unauthorized mailbox principal", code="FORBIDDEN")
        route, grant = routes[kind]
        if (tuple(envelope.get(key) for key in _GRANT_FIELDS) != grant
                or envelope.get("sender_principal_id") != origin.principal
                or any(envelope.get(key) != route[key] for key in _TUPLE_FIELDS)):
            raise MailboxError("unauthorized mailbox route", code="FORBIDDEN")
        terms = pins.semantic_term_ids if submission else result_terms
        check_terms(envelope, terms, required=True)
        check_terms(payload, terms, required=submission)
        if not submission and isinstance(payload.get("receipt"), dict):
            check_terms(payload["receipt"], terms, required=False)

    return check_frame


def _assemble(root: Path, state_dir: Path, raw: dict, clock: Callable[[], datetime]) -> Settings:
    fence = raw.get("eligible_from")
    if not isinstance(fence, str) or not _UTC.fullmatch(fence):
        raise _ConfigError("invalid_eligible_from")
    try:
        eligible_from = datetime.fromisoformat(fence)
    except ValueError:
        raise _ConfigError("invalid_eligible_from") from None
    policy_path = root / "Operations/ProductForge/config/experience-redaction.json"
    digest = raw.get("policy_digest")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise _ConfigError("invalid_policy_digest")
    _object(raw, "format enabled eligible_from policy_digest instance_id tools home hub signing principals grants")
    if policy_path.is_symlink() or not policy_path.is_file():
        raise _ConfigError("unavailable_policy")
    policy_bytes = policy_path.read_bytes()
    if sha256(policy_bytes).hexdigest() != digest:
        raise _ConfigError("policy_digest_mismatch")

    core = work_records.load_core(root)
    catalog = core.catalog()
    policy = catalog["interop_policy"]["bindings"]["git-mailbox"]
    if policy["history"]["ref"] != "refs/heads/main":
        raise ValueError("unsupported mailbox ref")
    exact = tuple((profile, kind, core.profile_version(profile)) for profile, kind in _CODECS)
    codecs_factory = build_codecs_factory(core, exact=exact)
    # The candidate uses the full exact wire vocabulary; the hub result has its own tuple terms.
    semantic = catalog["semantic_bundle"]
    terms = tuple(sorted(core.schema("ExperienceCandidate")["properties"]["semantic_term_ids"]["items"]["enum"]))
    result_terms = tuple(policy["id_derivation"]["semantic_term_ids"][_RESULT])
    installed = {term["id"] for term in semantic["terms"]}
    if any(not ids or ids != tuple(sorted(set(ids))) or not set(ids) <= installed for ids in (terms, result_terms)):
        raise ValueError("mailbox terms are not installed")
    pins = CandidatePins(**core.pins("experience"), semantic_term_ids=terms,
                         max_payload_bytes=policy["limits"]["max_payload_bytes"])

    tool = _object(raw["tools"], "git ssh ssh_keygen fail_program launcher gitleaks git_timeout scan_timeout")
    git = GitTools(_path(tool["git"]), _path(tool["ssh_keygen"]), _path(tool["fail_program"]), _timeout(tool["git_timeout"]))
    ssh, launcher = _path(tool["ssh"]), _path(tool["launcher"])
    home = _mailbox(raw["home"], OPERATION_ID, state_dir / "stores/home.git", git, ssh, launcher, policy)
    hub = _mailbox(raw["hub"], _HUB, state_dir / "stores/hub.git", git, ssh, launcher, policy)
    signer = _object(raw["signing"], "principal key committer_email")
    signing = SigningKey(_label(signer["principal"]), _path(signer["key"]), _string(signer["committer_email"]))
    origin = Origin(home.repo_id, OPERATION_ID, signing.principal, _label(raw["instance_id"]))
    if {home.origin(s) for s in home.signers if s.role == "data" and s.principal == signing.principal
            and s.last_trusted_commit is None} != {origin}:
        raise ValueError("missing or ambiguous active home signer pin")
    # Production bindings only use SSH; no path resolution or credential-file access here.
    assert isinstance(home.remote, SSHRemote) and isinstance(hub.remote, SSHRemote)
    if (home.repo_id == hub.repo_id or home.remote.url == hub.remote.url
            or len({home.remote.identity, hub.remote.identity, signing.key}) != 3):
        raise ValueError("home and hub must use distinct repos and identities")
    if any(path.is_relative_to(state_dir / "stores") for path in (
            signing.key, home.remote.identity, hub.remote.identity, home.allowed_signers, hub.allowed_signers,
            home.remote.known_hosts, hub.remote.known_hosts)):
        raise ValueError("trust and credential files must be outside mailbox stores")
    check_frame = _check_frame_factory(core, policy, origin, hub, pins, raw, result_terms)
    scanner = Gitleaks(_path(tool["gitleaks"]), state_dir / "scratch", _timeout(tool["scan_timeout"]))

    from productforge.experience_sources import load_policy

    try:
        redaction = load_policy(policy_bytes)
    except (ValueError, KeyError, TypeError, RecursionError):
        raise _ConfigError("invalid_policy") from None
    return Settings(root, state_dir, home, hub, origin, signing, scanner, codecs_factory, check_frame, clock,
                    _BUDGET, eligible_from, digest, redaction, pins, exact[0][2])


def _utcnow() -> datetime:
    return datetime.now(UTC)


def run(command: str, *, root: Path | None = None, clock: Callable[[], datetime] = _utcnow) -> Report:
    """Read configuration before importing the effect boundary or accessing its journal."""
    if command not in {"daily", "status"}:
        raise ValueError("expected daily or status")
    root = config.repo_root() if root is None else root
    state_dir = config.state_root(root) / "experience"
    try:
        raw = _read_binding(state_dir / "binding.json")
        if raw is None or not raw["enabled"]:
            return Report(RunState.DISABLED, ExitCode.OK)
        settings = _assemble(root, state_dir, raw, clock)
    except _ConfigError as error:
        return Report(RunState.CONFIG_ERROR, ExitCode.CONFIG, reasons=((str(error), 1),))
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RuntimeError, SchemaError):
        return Report(RunState.CONFIG_ERROR, ExitCode.CONFIG, reasons=(("invalid_binding", 1),))

    from productforge import experience_delivery

    if command == "status":
        return experience_delivery.read_status(state_dir)

    from productforge import experience_sources

    return experience_delivery.daily(settings, experience_sources, now=clock())


def _output(report: Report, *, status: bool) -> dict:
    data = {"state": report.state, "exit_code": report.exit_code,
            "reasons": dict(report.reasons), "observed_at": report.observed_at}
    if status and report.observed_at is None:
        return data  # No snapshot does not certify zero pending publications.
    data.update(ready=report.ready, unresolved=report.unresolved, held=report.held, last_batch_day=report.last_batch_day,
                home_checkpoint=report.home_checkpoint, hub_checkpoint=report.hub_checkpoint,
                last_observation=report.last_observation, source_sweep_complete=report.source_sweep_complete,
                deferred_sources=report.deferred_sources)
    oldest = report.oldest_unresolved_at
    if oldest is not None:
        data["oldest_unresolved_at"] = oldest
        if report.observed_at is not None:
            data["oldest_unresolved_age_seconds"] = int((report.observed_at - oldest).total_seconds())
    return data


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args not in (["daily"], ["status"]):
        print("usage: python -m productforge.experience daily|status", file=sys.stderr)
        return ExitCode.USAGE
    report = run(args[0])
    print(json.dumps(_output(report, status=args[0] == "status"), default=lambda value: value.isoformat(), sort_keys=True))
    return report.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
