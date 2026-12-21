"""Work, adopted schemas, common sender and ProductForge notices at their boundaries."""
from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from operationkit import _mailbox_cli, experience as kit, mailbox
from operationkit.canonical import canonical, sha256

from productforge import config, experience, work as work_cli
from test_experience_sources import NOW, POLICY_PATH, collected_event, digest, fixture, inline_rows, resolution, write
from test_work_records import copy_core

PINS = (("interop", "InterOpsEnvelope"), ("experience", "ExperienceCandidate"),
        ("experience", "ExperienceMailboxResult"), ("experience", "ExperienceDeliveryReceipt"))
GOLDEN = config.repo_root() / "Core/tools/fixtures/git-mailbox-1.3.jsonl"


def private(path, value):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    write(path, value).chmod(0o600)


def signed_binding(root, composed):
    git, ssh, fail = (shutil.which(tool) for tool in ("git", "ssh-keygen", "false"))
    if not all((git, ssh, fail)):
        pytest.skip("local signed mailbox requires git and ssh-keygen")
    tools = mailbox.GitTools(Path(git), Path(ssh), Path(fail), 10)
    state = composed.settings.state_dir
    adopted = composed.settings.load_core()
    keys = {}
    for role in ("owner", "productforge", "lemnosisland", "transport"):
        path = root / f"{role}.key"
        subprocess.run([ssh, "-q", "-t", "ed25519", "-N", "", "-f", str(path)], cwd=root, check=True)
        public = path.with_suffix(".key.pub")
        fp = subprocess.check_output([ssh, "-lf", str(public)], cwd=root, text=True).split()[1]
        keys[role] = SimpleNamespace(path=path, public=public.read_text(), fingerprint=fp, principal=f"principal.{role}")
    remote = root / "mailbox.git"
    mailbox.init_store(remote, tools=tools)
    bare = _mailbox_cli.Git(remote, tools, root / "unused-signers")
    owner, sender, hub = (keys[role] for role in ("owner", "productforge", "lemnosisland"))
    env = {f"GIT_{actor}_{key}": val for actor in ("AUTHOR", "COMMITTER")
           for key, val in (("NAME", owner.principal), ("EMAIL", "owner@example.invalid"))}
    tree = bare.require("mktree", data=b"").decode().strip()
    genesis = bare.require("commit-tree", tree, "-S", "-m", "Fixture genesis", extra_env=env,
                           extra_config=(f"user.signingKey={owner.path}",)).decode().strip()

    def stream(operation, ref, writer):
        bare.require("update-ref", ref, genesis)
        trust = root / f"{operation}-signers"
        trust.write_text(f"{owner.principal} {owner.public}{writer.principal} {writer.public}")
        return dict(repo_id=f"test.{operation}", ref=ref, allowed_signers=str(trust), quarantined_commits=[],
                    signers=[dict(fingerprint=key.fingerprint, principal=key.principal, instance=instance, role=role)
                             for key, instance, role in ((owner, "owner", "owner"), (writer, "wsl", "data"))])

    def principal(key, op, kind, recipients):
        return dict(principal_id=key.principal, operation_id=op, principal_kind=kind, active=True,
                    allowed_submission_recipients=recipients, allowed_request_kinds=[])

    exact = [(profile, name, adopted.profile_version(profile)) for profile, name in PINS]
    private(state / "binding.json", dict(format=2, enabled=True, eligible_from=NOW.isoformat(), instance_id="wsl",
        policy_digest=sha256(composed.settings.policy_path.read_bytes()),
        repository=dict(repo_id="test.private", url="ssh://git@fixture.invalid/private.git", genesis=genesis,
                        known_hosts=str(root / "hosts"), identity=str(keys["transport"].path)),
        home=stream("productforge", "refs/heads/mailbox/productforge/wsl", sender),
        hub=stream("lemnosisland", "refs/heads/hub", hub),
        signing=dict(principal=sender.principal, key=str(sender.path), committer_email="sender@example.invalid"),
        codecs=exact, tools=dict(git=git, ssh=ssh, ssh_keygen=ssh, fail_program=fail, launcher=fail, gitleaks=fail,
                                git_timeout=10, scan_timeout=10),
        principals=[principal(sender, "productforge", "ordinary_operation", ["lemnosisland"]),
                    principal(hub, "lemnosisland", "foundation_operation", [])],
        grants=[dict(sender_operation_id="productforge", recipient_operation_id="lemnosisland", action="submit",
                     purpose="experience_submission"),
                dict(sender_operation_id="lemnosisland", recipient_operation_id="productforge", action="export",
                     purpose="experience_delivery_result")]))
    return remote, mailbox.SigningKey(hub.principal, hub.path, "hub@example.invalid"), exact


def test_retained_collect_publishes_then_correlates_signed_shared_result(tmp_path, monkeypatch, capsys, resolution):
    copy_core(tmp_path)
    for _, name in (*PINS, ("interop", "PrincipalBinding")):
        dest = tmp_path / "Core/schemas" / f"{name}.schema.json"
        shutil.copyfile(config.repo_root() / "Core/schemas" / dest.name, dest)
    when = NOW + timedelta(minutes=1)
    composed = experience.sender(tmp_path)
    composed.settings = replace(composed.settings, clock=lambda: when)
    write(composed.settings.policy_path, json.loads(POLICY_PATH.read_bytes()) | {"allowed_projects": [resolution["project"]]})
    files = fixture(tmp_path, resolution, diagnostic="Could not complete check. DB_PASSWORD=fixture-token")
    remote, hub_key, exact = signed_binding(tmp_path, composed)
    real_assemble = kit._assemble
    assemblies = []

    def assemble(*args):
        # Local transport and scanner fixture only; parse the binding, verify
        # signatures/refs, validate the actual frozen schemas and use real State.
        config = real_assemble(*args)
        local = replace(config, home=replace(config.home, remote=remote), hub=replace(config.hub, remote=remote),
                        scanner=lambda _: True)
        assemblies.append(local)
        return local

    monkeypatch.setattr(kit, "_assemble", assemble)
    monkeypatch.setattr(config, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(experience, "sender", lambda *_: composed)
    event = collected_event(files["admission"], files["collected"])
    assert work_cli.main(["collect", event.work_id]) == 0
    assert json.loads(capsys.readouterr().out)["outcome"] == "failed"
    snapshot = composed.status()
    assert snapshot.home_observation == "published" and snapshot.awaiting_result == 1
    assert "admitted" not in dict(snapshot.reasons)
    local, = assemblies
    source, = mailbox.fetch_verified(local.home, checkpoint=None).additions
    payload = json.loads(source.raw)["payload"]
    assert inline_rows(payload) == [{"cause_message": "Could not complete check. DB_PASSWORD=<SECRET>"}]
    assert event.work_id not in source.raw.decode()

    body = json.loads(GOLDEN.read_bytes().splitlines()[1])
    result, envelope = body["payload"], body["envelope"]
    token = mailbox.path_token(local.home.repo_id, source.path)
    path = mailbox.result_path("productforge", "wsl", source.path, source=local.home)
    hub_token = mailbox.path_token(local.hub.repo_id, path)
    stamp = when.isoformat().replace("+00:00", "Z")
    pins = local.pins.copy()
    version = pins.pop("schema_version")
    result.update(result_id=f"result.{token}", submission_digest=digest(source.raw), schema_version=version,
                  candidate_path_digest=mailbox.candidate_path_digest(source.path, source=local.home), decided_at=stamp)
    result["receipt"].update(receipt_id=f"receipt.{token}", candidate_id=payload["candidate_id"],
                             idempotency_key=payload["idempotency_key"], payload_digest=digest(canonical(payload)),
                             received_at=stamp, schema_version=version)
    envelope.update(**pins, schema_version=local.interop, contract_version=local.interop, payload_schema_version=version,
                    sender_principal_id=hub_key.principal, issued_at=stamp,
                    message_id=f"msg.{hub_token}", request_id=f"req.{hub_token}", idempotency_key=f"publication.{hub_token}",
                    payload_reference_id=result["result_id"], payload_digest=digest(canonical(result)),
                    payload_size_bytes=len(canonical(result)))
    codec = kit.shared_codec(kit.build_codec(composed.settings.load_core(), exact=exact, validator=composed.settings.validate))
    base = mailbox.fetch_verified(local.hub, checkpoint=None)
    prepared = mailbox.prepare_commit(local.hub, base, {path: canonical(body)}, signing=hub_key, codecs=codec,
                                      scanner=local.scanner, now=when)
    assert mailbox.publish(local.hub, prepared, checkpoint=base.checkpoint).observation.status == "published"
    assert composed.status() == snapshot  # Status cannot poll the newly published hub result.
    assert work_cli.main(["collect", event.work_id]) == 0
    assert json.loads(capsys.readouterr().out)["outcome"] == "failed"
    settled = composed.status()
    assert dict(settled.reasons)["admitted"] == 1 and settled.unresolved == settled.awaiting_result == 0
    assert settled.home_checkpoint == snapshot.home_checkpoint and settled.hub_checkpoint == prepared.commit
