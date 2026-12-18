"""Offline A4: private binding, exact codecs, grants and inert entry points."""
from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from types import ModuleType

import pytest
from operationkit.mailbox import Binding, Frame, Gitleaks, MailboxError, Origin
from operationkit.versions import UnsupportedContract

import productforge
from productforge import config, experience, work_records
from productforge.experience_types import Cursor, ExitCode, Report, RunState, ScanResult

_ROOT = config.repo_root()
_PACKAGE = Path(experience.__file__).parent
_NOW = datetime(2031, 2, 3, 4, tzinfo=UTC)
_POLICY = b'{"fixture":true}\n'


def _binding(root):
    handles = root / "handles"  # Intentionally nonexistent, even in a valid offline fixture.

    def files(**names):
        return {key: str(handles / name) for key, name in names.items()}

    def mailbox(name, fingerprint):
        return dict(repo_id=f"repo-{name}", url=f"ssh://git@git.invalid/{name}.git", genesis="a" * 40,
                    signers=[dict(fingerprint="SHA256:" + "F" * 43, principal="owner", instance="owner-1", role="owner"),
                             dict(fingerprint="SHA256:" + fingerprint * 43, principal=f"data-{name}",
                                  instance=f"instance-{name}", role="data")], quarantined_commits=[],
                    **files(allowed_signers=f"signers-{name}", known_hosts="hosts", identity=f"transport-{name}"))

    return dict(format=1, enabled=True, eligible_from="2031-02-03T03:00:00Z", policy_digest=sha256(_POLICY).hexdigest(),
                instance_id="instance-home", home=mailbox("home", "A"), hub=mailbox("hub", "B"),
                tools=dict(**files(git="git", ssh="ssh", ssh_keygen="ssh-keygen", fail_program="false",
                                   launcher="operationkit-mailbox-ssh", gitleaks="gitleaks"), git_timeout=10, scan_timeout=5),
                signing=dict(principal="data-home", **files(key="signing-key"), committer_email="sender@example.invalid"),
                principals=[dict(principal_id="data-home", operation_id="productforge", principal_kind="ordinary_operation",
                                 active=True, allowed_request_kinds=[], allowed_submission_recipients=["lemnosisland"]),
                            dict(principal_id="data-hub", operation_id="lemnosisland", principal_kind="foundation_operation",
                                 active=True, allowed_request_kinds=[], allowed_submission_recipients=[])],
                grants=[dict(sender_operation_id="productforge", recipient_operation_id="lemnosisland", action="submit",
                             purpose="experience_submission"),
                        dict(sender_operation_id="lemnosisland", recipient_operation_id="productforge", action="export",
                             purpose="experience_delivery_result")])


def _write_binding(root, raw):
    path = config.state_root(root) / "experience/binding.json"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_bytes(raw if isinstance(raw, bytes) else json.dumps(raw).encode())
    path.chmod(0o600)
    return path


def _forbid(*args, **kwargs):
    pytest.fail("unexpected effect or dependency access")


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    operations = root / "Operations/ProductForge/config"
    operations.mkdir(parents=True)
    for directory in ("release", "contracts", "schemas"):
        shutil.copytree(_ROOT / "Core" / directory, root / "Core" / directory)
    adoption = json.loads((_ROOT / "Operations/ProductForge/config/core-adoption.json").read_text())
    adoption["profiles"].update(interop={"range": "^1.2", "roles": ["git-mailbox.sender"]},
                                experience={"range": "^1.2", "roles": ["producer"]})
    (operations / "core-adoption.json").write_text(json.dumps(adoption))
    (operations / "experience-redaction.json").write_bytes(_POLICY)
    monkeypatch.setattr(config, "repo_root", lambda: root)
    return root


@pytest.fixture
def stubs(monkeypatch):
    from productforge import experience_types as types

    class Journal:
        def __init__(self):
            self.cursor = Cursor()

        def read_cursor(self):
            return self.cursor

        def commit_cursor(self, cursor):
            self.cursor = cursor

        commit_proof_and_candidate = _forbid

    journal = Journal()
    calls = []
    sources = ModuleType("productforge.experience_sources")
    delivery = ModuleType("productforge.experience_delivery")

    def load_policy(raw):
        calls.append(("policy", raw))
        if raw != _POLICY:
            raise ValueError("private fixture error")
        return types.RedactionPolicy(raw, "extractor-fixture", "policy-fixture")

    def scan_sources(root, cursor, *, eligible_from, max_proofs):
        calls.append(("scan", root, cursor, eligible_from, max_proofs))
        return ScanResult((), Cursor('"next"'), (), False)

    def daily(settings, bound_sources, *, now):
        calls.append(("daily", settings, bound_sources, now))
        scan = bound_sources.scan_sources(settings.root, journal.read_cursor(), eligible_from=settings.eligible_from,
                                          max_proofs=512)
        journal.commit_cursor(scan.cursor)
        return Report(RunState.HELD, ExitCode.HELD, held=1, unresolved=1, observed_at=now,
                      oldest_unresolved_at=now - timedelta(seconds=60), reasons=(("unsupported_codec", 1),))

    def read_status(state_dir):
        calls.append(("status", state_dir))
        return Report(RunState.DEFERRED, ExitCode.DEFERRED, reasons=(("no_snapshot", 1),))

    sources.load_policy, sources.scan_sources, sources.extract = load_policy, scan_sources, _forbid
    delivery.daily, delivery.read_status = daily, read_status
    for module in (sources, delivery):
        monkeypatch.setitem(sys.modules, module.__name__, module)
        # `from productforge import ...` prefers a submodule already on the package.
        monkeypatch.setattr(productforge, module.__name__.split(".")[-1], module, raising=False)
    for obj, name in ((Binding, "git"), (Gitleaks, "available"), (Gitleaks, "__call__"), (subprocess, "Popen")):
        monkeypatch.setattr(obj, name, _forbid)

    def no_handles_access(real):
        def guarded(path, *args, **kwargs):
            if isinstance(path, (Path, str)) and "handles" in Path(path).parts:
                _forbid()
            return real(path, *args, **kwargs)
        return guarded

    for obj, name in ((os, "open"), (os, "stat"), (os, "lstat"), (Path, "open")):
        monkeypatch.setattr(obj, name, no_handles_access(getattr(obj, name)))
    return calls, journal, sources


@pytest.mark.parametrize("cmd", ["daily", "status"])
@pytest.mark.parametrize("disabled", [False, True])
def test_absent_or_disabled_loads_no_core_policy_or_effects(tmp_path, stubs, monkeypatch, capsys, cmd, disabled):
    root = tmp_path / "empty"
    state = config.state_root(root) / "experience"
    monkeypatch.setattr(config, "repo_root", lambda: root)
    monkeypatch.setattr(work_records, "load_core", _forbid)
    if disabled:
        _write_binding(root, {"format": 1, "enabled": False, "eligible_from": "irrelevant"})
    assert experience.main([cmd]) == ExitCode.OK
    assert json.loads(capsys.readouterr().out)["state"] == "disabled"
    if disabled:
        assert list(state.iterdir()) == [state / "binding.json"]
    else:
        assert not root.exists()
    assert stubs[0] == []


def test_usage_does_not_read_state(monkeypatch, capsys):
    monkeypatch.setattr(config, "repo_root", _forbid)
    assert experience.main(["unknown-private-argument"]) == ExitCode.USAGE
    assert "unknown-private-argument" not in capsys.readouterr().err


@pytest.mark.parametrize("cmd", ["daily", "status"])
@pytest.mark.parametrize(("field", "value", "reason"), [
    ("eligible_from", None, "invalid_eligible_from"), ("eligible_from", "2030-02-31T00:00:00Z", "invalid_eligible_from"),
    ("eligible_from", "2031-02-03T04:00:00+01:00", "invalid_eligible_from"),
    ("policy_digest", None, "invalid_policy_digest"), ("policy_digest", "F" * 64, "invalid_policy_digest"),
    ("policy_digest", "0" * 64, "policy_digest_mismatch"),
])
def test_config_errors_before_core_and_effects(checkout, stubs, monkeypatch, capsys, cmd, field, value, reason):
    raw = _binding(checkout)
    if value is None:
        del raw[field]
    else:
        raw[field] = value
    path = _write_binding(checkout, raw)
    monkeypatch.setattr(work_records, "load_core", _forbid)
    assert experience.main([cmd]) == ExitCode.CONFIG
    data = json.loads(capsys.readouterr().out)
    assert (data["state"], data["reasons"]) == ("config_error", {reason: 1})
    assert list(path.parent.iterdir()) == [path]
    assert stubs[0] == []


def test_policy_digest_uses_exact_bytes_and_requires_parser_success(checkout, stubs):
    raw = _binding(checkout)
    path = _write_binding(checkout, raw)
    policy = checkout / "Operations/ProductForge/config/experience-redaction.json"
    changed = _POLICY.rstrip()  # Same JSON, different approved bytes.
    policy.write_bytes(changed)
    assert experience.run("daily").reasons == (("policy_digest_mismatch", 1),)
    raw["policy_digest"] = sha256(changed).hexdigest()
    _write_binding(checkout, raw)
    assert experience.run("daily").reasons == (("invalid_policy", 1),)
    assert stubs[0] == [("policy", changed)]
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize("case", ["owner", "retired", "wrong_instance", "wrong_genesis", "quarantine_genesis",
                                  "alias_identity", "remote_path", "known_hosts", "missing_grant", "wildcard",
                                  "request_kinds_only", "inactive_hub", "unsupported_adoption", "bad_schema",
                                  "missing_policy", "permissions", "symlink", "duplicate"])
def test_refuses_incomplete_trust_or_adoption_before_effects(checkout, stubs, case):
    raw = _binding(checkout)
    if case == "owner":
        raw["home"]["signers"].pop(0)
    elif case == "retired":
        raw["home"]["signers"][1]["last_trusted_commit"] = "b" * 40
    elif case == "wrong_instance":
        raw["instance_id"] = "instance-foreign"
    elif case == "wrong_genesis":
        raw["hub"]["genesis"] = "main"
    elif case == "quarantine_genesis":
        raw["hub"]["quarantined_commits"].append(raw["hub"]["genesis"])
    elif case == "alias_identity":
        raw["hub"]["identity"] = raw["home"]["identity"]
    elif case == "remote_path":
        raw["hub"]["url"] = str(checkout / "repo.git")
    elif case == "known_hosts":
        raw["hub"]["known_hosts"] += " contains spaces"
    elif case == "missing_grant":
        raw["grants"].pop()
    elif case == "wildcard":
        raw["grants"][1]["recipient_operation_id"] = "*"
    elif case == "request_kinds_only":
        raw["principals"][0].update(allowed_request_kinds=["task_request"], allowed_submission_recipients=[])
    elif case == "inactive_hub":
        raw["principals"][1]["active"] = False
    elif case == "unsupported_adoption":
        (checkout / "Operations/ProductForge/config/core-adoption.json").write_text('{"format":2,"kernel":"^1.0","profiles":{}}')
    elif case == "bad_schema":
        (checkout / "Core/schemas/ExperienceDeliveryReceipt.schema.json").write_text("{}")
    elif case == "missing_policy":
        (checkout / "Operations/ProductForge/config/experience-redaction.json").unlink()
    path = _write_binding(checkout, raw)
    if case == "permissions":
        path.chmod(0o644)
    elif case == "symlink":
        alternative = checkout / "other-binding"
        path.rename(alternative)
        path.symlink_to(alternative)
    elif case == "duplicate":
        _write_binding(checkout, b'{"format":1,"enabled":true,"enabled":false}')
    assert experience.run("daily").exit_code == ExitCode.CONFIG
    assert list(path.parent.iterdir()) == [path]
    assert stubs[0] == []


def test_daily_passes_settings_and_emits_safe_summary(checkout, stubs, capsys, monkeypatch):
    raw = _binding(checkout)
    path = _write_binding(checkout, raw)
    # Make the same CLI path deterministic without introducing a production clock override.
    real_run = experience.run
    monkeypatch.setattr(experience, "run", lambda command: real_run(command, clock=lambda: _NOW))
    assert experience.main(["daily"]) == ExitCode.HELD
    printed = capsys.readouterr().out
    data = json.loads(printed)
    assert data["state"] == "held"
    assert data["oldest_unresolved_age_seconds"] == 60
    assert data["reasons"] == {"unsupported_codec": 1}
    assert "ssh://" not in printed and '"next"' not in printed and "signing-key" not in printed
    calls, journal, sources = stubs
    assert calls[0] == ("policy", _POLICY)
    kind, settings, bound_sources, now = calls[1]
    assert (kind, bound_sources, now) == ("daily", sources, _NOW)
    assert calls[2] == ("scan", checkout, Cursor(), datetime(2031, 2, 3, 3, tzinfo=UTC), 512)
    assert journal.read_cursor() == Cursor('"next"')
    assert settings.budget == settings.home.budget == settings.hub.budget
    assert (settings.budget.commits, settings.budget.items, settings.budget.bytes) == (128, 256, 17 * 1024 * 1024)
    core = work_records.load_core(checkout)
    assert settings.envelope_schema_version == core.profile_version("interop")
    assert settings.pins.schema_version == core.profile_version("experience")
    assert settings.policy_digest == raw["policy_digest"]
    assert settings.policy.raw == _POLICY
    assert settings.home.directory == path.parent / "stores/home.git"
    assert settings.hub.directory == path.parent / "stores/hub.git"
    assert settings.scanner.scratch == path.parent / "scratch"
    assert settings.origin == Origin("repo-home", "productforge", "data-home", "instance-home")
    assert settings.clock() == now and list(path.parent.iterdir()) == [path]


def test_status_is_local_and_missing_snapshot_is_not_absence(checkout, stubs, capsys):
    path = _write_binding(checkout, _binding(checkout))
    assert experience.main(["status"]) == ExitCode.DEFERRED
    data = json.loads(capsys.readouterr().out)
    assert data["observed_at"] is None and "unresolved" not in data
    assert data["reasons"] == {"no_snapshot": 1}
    assert stubs[0] == [("policy", _POLICY), ("status", path.parent)]
    assert list(path.parent.iterdir()) == [path]


def _receipt(schema_version):
    return dict(schema_version=schema_version, receipt_id="receipt.r1", idempotency_key="submission.candidate.c1",
                candidate_id="candidate.c1", owner_operation_id="productforge", recipient_operation_id="lemnosisland",
                source_revision="r1", payload_digest="sha256:" + "a" * 64, received_at="2031-02-03T04:00:00Z",
                disposition="admitted", admission_level="owner_durable")


def test_exact_codecs_validate_format_and_do_not_fallback(checkout):
    core = work_records.load_core(checkout)
    interop_version = core.profile_version("interop")
    experience_version = core.profile_version("experience")
    exact = (
        ("interop", "InterOpsEnvelope", interop_version),
        ("experience", "ExperienceCandidate", experience_version),
        ("experience", "ExperienceMailboxResult", experience_version),
        ("experience", "ExperienceDeliveryReceipt", experience_version),
    )
    verify = experience.build_codecs_factory(core, exact=exact)()
    receipt = _receipt(experience_version)
    assert verify("experience", "ExperienceDeliveryReceipt", experience_version, receipt) is None
    with pytest.raises(MailboxError, match="^mailbox schema rejected record$"):
        verify("experience", "ExperienceDeliveryReceipt", experience_version, receipt | {"received_at": "2031-02-31T04:00:00Z"})
    for profile, kind, version in exact:
        with pytest.raises(MailboxError, match="^mailbox schema rejected record$"):
            verify(profile, kind, version, {})
        for marker in (None, "1.2", "0.0.0"):
            with pytest.raises(UnsupportedContract):
                verify(profile, kind, marker, {})
    with pytest.raises(UnsupportedContract):
        verify("interop", "ExperienceDeliveryReceipt", experience_version, receipt)
    with pytest.raises(UnsupportedContract):
        experience.build_codecs_factory(core, exact=(("experience", "ExperienceDeliveryReceipt", "1.0.0"),))
    with pytest.raises(ValueError, match="one exact codec"):
        experience.build_codecs_factory(core, exact=exact + (exact[0],))


@pytest.fixture
def frame_checks(checkout, stubs):
    raw = _binding(checkout)
    _write_binding(checkout, raw)
    experience.run("daily", clock=lambda: _NOW)
    settings = stubs[0][1][1]
    return settings, settings.hub.origin(settings.hub.signers[1])


def _frame(settings, origin, *, result=False):
    kind = "experience.mailbox-result" if result else "experience.candidate"
    terms = ["agentfabric.core.interop_message"] if result else list(settings.pins.semantic_term_ids)
    pins = dict(semantic_version=settings.pins.semantic_version, semantic_digest=settings.pins.semantic_digest,
                semantic_term_ids=terms)
    route = next(row for row in settings.home.tuples if row["payload_type"] == kind)
    envelope = dict({k: v for k, v in route.items() if k != "sender"}, **pins,
                    sender_operation_id=origin.operation_id, sender_principal_id=origin.principal,
                    recipient_operation_id="productforge" if result else "lemnosisland",
                    core_version="0.0.0", core_digest="sha256:" + "b" * 64)
    payload = {"receipt": _receipt(settings.pins.schema_version)} if result else dict(pins)
    return Frame(envelope, payload, b"", b"")


def test_frame_checks_both_granted_routes_and_preserves_core_provenance(frame_checks):
    settings, hub = frame_checks
    for origin, result in ((settings.origin, False), (hub, True)):
        assert settings.check_frame(origin, _frame(settings, origin, result=result)) is None


@pytest.mark.parametrize("case", ["origin", "repo", "principal", "direction", "purpose", "action", "recipient", "release",
                                  "envelope_pin", "payload_pin", "sorted", "duplicate", "unknown_term", "missing_term",
                                  "result_term", "result_pin", "receipt_pin"])
def test_frame_checks_reject_ungranted_and_semantically_invalid_frames(frame_checks, case):
    settings, hub = frame_checks
    origin = hub if case in {"result_term", "result_pin", "receipt_pin"} else settings.origin
    frame = _frame(settings, origin, result=origin == hub)
    e, p = frame.envelope, frame.payload
    if case == "origin":
        origin = Origin(origin.repo_id, origin.operation_id, origin.principal, "foreign-instance")
    elif case == "repo":
        origin = Origin("other-repo", origin.operation_id, origin.principal, origin.instance)
    elif case == "principal":
        e["sender_principal_id"] = "other-principal"
    elif case == "direction":
        origin = hub
    elif case == "purpose":
        e["purpose"] = "capability_distribution"
    elif case == "action":
        e["action"] = "export"
    elif case == "recipient":
        e["recipient_operation_id"] = "knowledgeos"
    elif case == "release":
        e["payload_type"] = "experience.capability-release"
    elif case == "envelope_pin":
        e["semantic_version"] = "0.0.0"
    elif case == "payload_pin":
        p["semantic_digest"] = "sha256:" + "0" * 64
    elif case == "sorted":
        e["semantic_term_ids"] = list(reversed(e["semantic_term_ids"]))
    elif case == "duplicate":
        e["semantic_term_ids"] = e["semantic_term_ids"] + e["semantic_term_ids"][-1:]
    elif case == "unknown_term":
        e["semantic_term_ids"] = ["agentfabric.core.unknown_term"]
    elif case == "missing_term":
        e["semantic_term_ids"] = e["semantic_term_ids"][:-1]
    elif case == "result_term":
        e["semantic_term_ids"] = list(settings.pins.semantic_term_ids)
    elif case == "result_pin":
        p["semantic_version"] = "0.0.0"
    elif case == "receipt_pin":
        p["receipt"].update(semantic_version=settings.pins.semantic_version, semantic_digest="sha256:" + "0" * 64)
    expected = "FORBIDDEN" if case in {"origin", "repo", "principal", "direction", "purpose", "action", "recipient", "release"} else "SEMANTIC_PROFILE_UNKNOWN"
    with pytest.raises(MailboxError) as error:
        settings.check_frame(origin, frame)
    assert error.value.code == expected


def _imports(source):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            yield from (name.name for name in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = ".".join(["productforge"] * node.level + ([node.module] if node.module else []))
            yield from (f"{module}.{alias.name}" for alias in node.names)


def _allowed_module(module):
    package, _, member = module.partition(".")
    if package in {"temporalio", "langgraph", "langsmith"} or module.startswith("operationkit.graphrun.") or module == "operationkit.graphrun":
        return False
    if package != "productforge" or not member:
        return True
    submodule = member.split(".", 1)[0]
    if submodule.endswith("_activities"):
        return False
    return submodule in {"config", "models", "work_records", "experience"} or submodule.startswith("experience_")


@pytest.mark.parametrize("source", ["import temporalio", "from operationkit import graphrun",
                                    "from productforge import work as alias", "from . import work_method",
                                    "from .build_activities import evaluate", "from .worker import main",
                                    "from . import experience_activities"])
def test_import_guard_resolves_aliases_and_relative_imports(source):
    assert not all(map(_allowed_module, _imports(source)))


def test_experience_import_boundary():
    modules = sorted(_PACKAGE.glob("experience*.py"))
    assert {path.name for path in modules} >= {"experience.py", "experience_types.py"}
    for path in modules:
        assert all(map(_allowed_module, _imports(path.read_text()))), path.name
    script = '''
import importlib
import sys

class NoWorkflowImports:
    def find_spec(self, fullname, *args):
        if fullname.split('.')[0] in frozenset({'temporalio', 'langgraph', 'langsmith'}) or fullname == 'operationkit.graphrun':
            raise AssertionError('forbidden workflow dependency: ' + fullname)

sys.meta_path.insert(0, NoWorkflowImports())
sys.path.insert(0, sys.argv[1])
for module in sys.argv[2:]:
    importlib.import_module('productforge.' + module)
'''
    subprocess.run([sys.executable, "-I", "-B", "-c", script, str(_PACKAGE.parent),
                    *(path.stem for path in modules)], check=True)
