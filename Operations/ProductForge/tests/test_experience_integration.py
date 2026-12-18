"""The operator entry point through collected Work, signed Git and the private journal."""
from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path

import pytest
from operationkit import mailbox
from operationkit.canonical import sha256

from productforge import config, experience, experience_delivery
from productforge.experience_types import ExitCode
from test_experience_cli import _binding, _write_binding
from test_experience_delivery import HUB, _db_read, _local_tip, _result, codecs, core, settings, signed
from test_experience_sources import NOW, SENSITIVE, fixture as write_work, resolution
from test_work_records import copy_core


class Interrupted(RuntimeError):
    pass


@pytest.fixture
def local_sender(tmp_path, monkeypatch, signed, resolution):
    local, _, hub_key = signed
    root = tmp_path / "checkout"
    copy_core(root)
    for name in ("InterOpsEnvelope", "PrincipalBinding", "ExperienceCandidate", "ExperienceMailboxResult",
                 "ExperienceDeliveryReceipt"):
        path = Path(f"Core/schemas/{name}.schema.json")
        (root / path).write_bytes((config.repo_root() / path).read_bytes())
    policy = (config.operation_root() / "config/experience-redaction.json").read_bytes()
    (root / "Operations/ProductForge/config/experience-redaction.json").write_bytes(policy)

    for index, updates in enumerate(({}, {"kind": "timeout", "prior": True},
                                      {"kind": "timeout", "end_state": "met"},
                                      {"admitted": NOW - timedelta(microseconds=1)}), 1):
        write_work(root, resolution, work_id=f"pf.private-project.b{index}", **updates)

    raw = _binding(root)
    raw.update(eligible_from=NOW.isoformat(), policy_digest=sha256(policy), instance_id=local.origin.instance)
    for name, binding, principal in (("home", local.home, local.origin.principal), ("hub", local.hub, HUB.principal)):
        raw[name].update(repo_id=binding.repo_id, genesis=binding.genesis, allowed_signers=str(binding.allowed_signers),
                         signers=[dict(fingerprint=pin.fingerprint, principal=pin.principal, instance=pin.instance,
                                       role=pin.role) for pin in binding.signers])
        next(row for row in raw["principals"] if row["principal_id"] == f"data-{name}")["principal_id"] = principal
    raw["tools"].update(git=str(local.home.tools.git), ssh_keygen=str(local.home.tools.ssh_keygen),
                        fail_program=str(local.home.tools.fail_program))
    raw["signing"].update(principal=local.signing.principal, key=str(local.signing.key))
    binding_path = _write_binding(root, raw)

    scans = set()

    def scan(inputs):
        assert inputs and all(type(raw) is bytes for raw in inputs)
        scans.update(inputs)
        return not any(token in raw for raw in inputs for token in (SENSITIVE.encode(), b"private-project"))

    daily = experience_delivery.daily
    passed = []

    def offline_daily(assembled, sources, *, now):
        # Only the transport endpoint and scanner are replaced: binding, pins, codecs,
        # source reads, journal and Git verification/publication all run as usual.
        offline = replace(assembled, home=replace(assembled.home, remote=local.home.remote),
                          hub=replace(assembled.hub, remote=local.hub.remote), scanner=scan)
        passed.append(offline)
        return daily(offline, sources, now=now)

    def no_ssh(*args, **kwargs):
        pytest.fail("fixture must never use SSH transport")

    monkeypatch.setattr(mailbox.SSHRemote, "environment", no_ssh)
    monkeypatch.setattr(experience_delivery, "daily", offline_daily)
    real_run = experience.run
    clock = [NOW + timedelta(seconds=10)]
    monkeypatch.setattr(experience, "run", lambda command: real_run(command, root=root, clock=lambda: clock[0]))
    return clock, binding_path, local, hub_key, scans, passed


def _command(command, capsys):
    code = experience.main([command])
    report = json.loads(capsys.readouterr().out)
    assert code == report["exit_code"]
    return report


@pytest.mark.parametrize("interrupt", [False, True], ids=["one-shot", "restart"])
def test_offline_sender_and_signed_results(local_sender, monkeypatch, capsys, interrupt):
    clock, binding_path, local, hub_key, scans, passed = local_sender
    prepared_before_restart = None
    if interrupt:
        def interrupt_publish(binding, prepared, **kwargs):
            nonlocal prepared_before_restart
            assert binding == passed[-1].home
            assert _db_read(passed[-1], lambda journal: journal.active().prepared) == prepared
            prepared_before_restart = prepared
            raise Interrupted

        with monkeypatch.context() as patch:
            patch.setattr(mailbox, "publish", interrupt_publish)
            with pytest.raises(Interrupted):
                _command("daily", capsys)
        assert _local_tip(local.home) == local.home.genesis
        same_day = _command("daily", capsys)
        assert same_day["exit_code"] == ExitCode.DEFERRED and same_day["reasons"] == {"daily_slot_used": 1}
        assert _local_tip(local.home) == local.home.genesis
        clock[0] += timedelta(days=1)

    sent = _command("daily", capsys)
    assert sent.get("last_observation") == "published", sent
    assert sent["state"] == "ok" and sent["exit_code"] == ExitCode.OK
    actual = passed[-1]
    assert sent["ready"] == sent["held"] == sent["deferred_sources"] == 0
    assert sent["source_sweep_complete"] is True
    assert sent["unresolved"] == 2 and sent["reasons"] == {"awaiting_result": 2}
    assert _command("status", capsys) == sent
    assert _command("daily", capsys) == sent  # Idle poll before any hub result exists.
    home = mailbox.fetch_verified(actual.home, checkpoint=None)
    assert home.complete and home.tip == sent["home_checkpoint"]
    assert actual.home.git().require("rev-list", f"{actual.home.genesis}..{home.tip}").decode().splitlines() == [home.tip]
    by_category = {}
    for addition in home.additions:
        frame = mailbox.decode_frame(addition.raw, path=addition.path, origin=addition.entry.origin,
                                     tuples=actual.home.tuples, limits=actual.home.limits, codecs=actual.codecs_factory())
        assert addition.entry.commit == home.tip and addition.entry.origin == actual.origin
        assert addition.raw in scans and frame.payload["observation_summary"].encode() in scans
        by_category[frame.payload["category"]] = addition
    assert len(home.additions) == 2 and by_category.keys() == {"failure", "timeout"}
    if prepared_before_restart is not None:
        assert prepared_before_restart.commit == home.tip
        assert dict(prepared_before_restart.files) == {item.path: item.raw for item in home.additions}

    files = dict(_result(actual, source, when=clock[0], rejected=kind == "timeout")
                 for kind, source in by_category.items())
    base = mailbox.fetch_verified(actual.hub, checkpoint=None)
    decision = mailbox.prepare_commit(actual.hub, base, files, signing=hub_key, codecs=actual.codecs_factory(),
                                      scanner=actual.scanner, now=clock[0])
    assert mailbox.publish(actual.hub, decision, checkpoint=base.checkpoint,
                           clock=lambda: clock[0]).observation.status == "published"
    clock[0] += timedelta(days=1)
    settled = _command("daily", capsys)
    assert settled["exit_code"] == ExitCode.OK
    assert settled["ready"] == settled["held"] == settled["unresolved"] == 0
    assert settled["reasons"] == {"admitted": 1, "rejected(FORBIDDEN)": 1}
    assert settled["last_batch_day"] == sent["last_batch_day"]
    assert settled["hub_checkpoint"] == decision.commit
    assert settled["home_checkpoint"] == _local_tip(actual.home) == home.tip
    retained = _db_read(actual, lambda journal: {
        row["result"]["path"]: experience_delivery._bytes(row["result"]["bytes"])
        for _, row in journal._rows("admitted", "rejected")
    })
    assert retained == files

    # Status is an unchanged snapshot even if neither fixture remote is available.
    journal = binding_path.parent / "sender.sqlite3"
    before = journal.read_bytes()
    lock = binding_path.parent / "sender.lock"
    lock.unlink()
    for binding in (actual.home, actual.hub):
        binding.remote.rename(binding.remote.with_suffix(".offline"))
    assert _command("status", capsys) == settled
    assert not lock.exists() and journal.read_bytes() == before


def test_absent_binding_does_not_create_state(tmp_path, monkeypatch, capsys):
    root = tmp_path / "unconfigured"
    monkeypatch.setattr(config, "repo_root", lambda: root)
    assert _command("daily", capsys)["state"] == "disabled"
    assert _command("status", capsys)["state"] == "disabled"
    assert not root.exists()
