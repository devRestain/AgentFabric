from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from operationkit import mailbox as m
from operationkit.canonical import canonical, sha256
from operationkit.core import load_adopted_core
from operationkit.versions import SchemaRegistryBuilder

from productforge import experience_delivery as d
from productforge.experience_types import (
    Candidate, CandidatePins, Category, Cursor, EvaluationState, ExitCode, Hold, InlineEvidence, Proof, PublicationState,
    RecordPin, RedactionPolicy, RunState, ScanResult, Settings,
)

ROOT = Path(__file__).resolve().parents[3]
GOLDEN = (ROOT / "Core/tools/fixtures/git-mailbox-1.2.jsonl").read_bytes().splitlines()
T0 = datetime(2026, 6, 1, 10, tzinfo=timezone.utc)
DAY = timedelta(days=1)
BUDGET = m.PassBudget(128, 256, 17 * 1024 * 1024)
OWNER = "principal.owner"
HOME = m.Origin("mailbox.productforge", "productforge", "principal.productforge.wsl", "wsl")
HUB = m.Origin("mailbox.lemnosisland", "lemnosisland", "principal.lemnosisland.wsl", "wsl")


def digest(raw):
    return "sha256:" + sha256(raw)


def fmt(when):
    return when.isoformat().replace("+00:00", "Z")


@pytest.fixture(scope="module")
def core(tmp_path_factory):
    file = tmp_path_factory.mktemp("experience-adoption") / "adoption.json"
    file.write_text(json.dumps({"format": 2, "kernel": "^1.0", "profiles": {
        "interop": {"range": "^1.2", "roles": ["git-mailbox.sender"]},
        "experience": {"range": "^1.2", "roles": ["producer"]}}}))
    return load_adopted_core(ROOT / "Core", file)


@pytest.fixture(scope="module")
def codecs(core):
    types = {"InterOpsEnvelope": "interop", "ExperienceCandidate": "experience",
             "ExperienceMailboxResult": "experience", "ExperienceDeliveryReceipt": "experience"}

    def validator(schema, data):
        if not Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER).is_valid(data):
            raise ValueError("test codec refused record")

    registry = SchemaRegistryBuilder.from_adopted_core(core, types, validator).build()
    exact = {name: (core.profile_version(profile),) for name, profile in types.items()}
    interop_version = (core.profile_version("interop"),)
    experience_version = (core.profile_version("experience"),)
    assert exact == {"InterOpsEnvelope": interop_version, "ExperienceCandidate": experience_version,
                     "ExperienceMailboxResult": experience_version, "ExperienceDeliveryReceipt": experience_version}
    return lambda profile, name, version, value: registry.validate(profile, name, version, exact[name], value)


@pytest.fixture
def settings(tmp_path, core, codecs):
    wire = core.catalog()["interop_policy"]["bindings"]["git-mailbox"]
    terms = tuple(json.loads(GOLDEN[0])["payload"]["semantic_term_ids"])
    pins = CandidatePins(**core.pins("experience"), semantic_term_ids=terms,
                         max_payload_bytes=wire["limits"]["max_payload_bytes"])
    policy = RedactionPolicy(b"closed test policy", "1.0.0", "policy.1")
    state = tmp_path / "experience"
    tools = m.GitTools(Path("/usr/bin/git"), Path("/usr/bin/ssh-keygen"), Path("/usr/bin/false"), 10)

    def binding(origin, stream):
        return m.Binding(origin.repo_id, origin.operation_id, state / "stores" / f"{stream}.git",
                         tmp_path / f"{stream}-remote.git", "1" * 40, tools, tmp_path / "allowed-signers",
                         (m.Signer("SHA256:" + "A" * 43, OWNER, "owner", origin.repo_id, "owner"),
                          m.Signer("SHA256:" + "B" * 43, origin.principal, origin.instance, origin.repo_id)),
                         tuple(wire["tuples"]), wire["limits"], BUDGET)

    return Settings(ROOT, state, binding(HOME, "home"), binding(HUB, "hub"), HOME,
                    m.SigningKey(HOME.principal, tmp_path / "data.key", "fixture@example.invalid"),
                    lambda _: True, lambda: codecs, lambda *_: None, lambda: T0, BUDGET, T0 - DAY,
                    sha256(policy.raw), policy, pins, core.profile_version("interop"))


def _proof(i, **updates):
    pin = RecordPin(f"work/private-{i}/checkpoint.json", digest(str(i).encode()))
    p = Proof((f"work-run.private-{i}", 1), Category.FAILURE, T0 - timedelta(seconds=10),
              EvaluationState.NOT_EVALUATED, pin, 1, (pin,), (("segment", 1),))
    return replace(p, **updates)


def _candidate(p, origin, pins, policy, **changes):
    body = json.loads(GOLDEN[0])["payload"]
    for field in ("source_run_id", "candidate_id", "idempotency_key", "candidate_fingerprint"):
        del body[field]
    event = "event." + sha256(canonical([p.checkpoint.digest, p.identity[1], origin.instance]))[:32]
    body.update(core_version=pins.core_version, core_digest=pins.core_digest, schema_version=pins.schema_version,
                semantic_version=pins.semantic_version, semantic_digest=pins.semantic_digest,
                semantic_term_ids=list(pins.semantic_term_ids), source_instance_id=origin.instance,
                occurred_at=fmt(p.occurred_at), source_event_id=event, evaluation_state=p.evaluation.value,
                extractor_version=policy.extractor_version, redaction_policy_version=policy.redaction_policy_version)
    body["source_record"].update(record_kind="graph_checkpoint", record_id="checkpoint." + event,
                                 content_digest=p.checkpoint.digest)
    body.update(changes)
    ident = "candidate." + sha256(canonical([origin.operation_id, origin.instance, event, body["source_revision"]]))[:32]
    body.update(candidate_fingerprint=digest(canonical(body)), candidate_id=ident,
                idempotency_key="submission." + ident)
    return Candidate(event, ident, p.occurred_at, canonical(body),
                     tuple(InlineEvidence(**e) for e in body["content"]["evidence"]))


class Sources:
    def __init__(self, *proofs, extract=_candidate, complete=True):
        self.proofs, self.builder, self.complete = proofs, extract, complete
        self.scans, self.extracted = [], []

    def scan_sources(self, root, cursor, *, eligible_from, max_proofs):
        self.scans.append((root, cursor, eligible_from, max_proofs))
        return ScanResult(self.proofs[:max_proofs], Cursor('{"last":1}'), (),
                          self.complete and len(self.proofs) <= max_proofs)

    def extract(self, proof, origin, pins, policy):
        self.extracted.append(proof.identity)
        return self.builder(proof, origin, pins, policy)


def _run(settings, sources=None, when=T0):
    return d.daily(settings, sources or Sources(), now=when)


def _db_read(s, callback):
    with sqlite3.connect(s.state_dir / "sender.sqlite3") as db:
        return callback(d.Journal(db))


def _owner_commit(binding, key, parent=None):
    git = binding.git()
    tree = git.require("mktree", data=b"").decode().strip()
    # Maintenance fixtures only use this helper before any data has been added.
    env = {"GIT_AUTHOR_NAME": OWNER, "GIT_COMMITTER_NAME": OWNER,
           "GIT_AUTHOR_EMAIL": "owner@example.invalid", "GIT_COMMITTER_EMAIL": "owner@example.invalid"}
    commit = git.require("commit-tree", tree, *(("-p", parent) if parent else ()), "-S", "-m", "Owner maintenance",
                         extra_env=env, extra_config=(f"user.signingKey={key}",)).decode().strip()
    git.require("update-ref", "refs/heads/main", commit)
    return commit


@pytest.fixture
def signed(settings, tmp_path):
    git, ssh, fail = (shutil.which(tool) for tool in ("git", "ssh-keygen", "false"))
    if not all((git, ssh, fail)):
        pytest.skip("local signed mailbox fixtures require git, ssh-keygen and false")
    tools = m.GitTools(Path(git).absolute(), Path(ssh).absolute(), Path(fail).absolute(), 15)
    keys = {}
    signers = settings.home.allowed_signers
    for principal, name in ((OWNER, "owner"), (HOME.principal, "data"), (HUB.principal, "hub")):
        path = tmp_path / f"{name}.key"
        subprocess.run([ssh, "-q", "-t", "ed25519", "-N", "", "-f", str(path)], cwd=tmp_path, check=True)
        pub = path.with_suffix(".key.pub")
        fingerprint = subprocess.check_output([ssh, "-lf", str(pub)], cwd=tmp_path, text=True).split()[1]
        with signers.open("a") as out:
            out.write(f"{principal} {pub.read_text()}")
        keys[principal] = (path, fingerprint)

    def bind(b, origin):
        b = replace(b, tools=tools, signers=tuple(replace(s, fingerprint=keys[s.principal][1]) for s in b.signers))
        assert isinstance(b.remote, Path) and b.remote.is_relative_to(tmp_path)
        m.init_store(b.remote, tools=tools)
        genesis = _owner_commit(replace(b, directory=b.remote), keys[OWNER][0])
        return replace(b, genesis=genesis)

    home, hub = bind(settings.home, HOME), bind(settings.hub, HUB)
    return replace(settings, home=home, hub=hub), keys[OWNER][0], m.SigningKey(
        HUB.principal, keys[HUB.principal][0], "hub@example.invalid")


def _local_tip(binding):
    return replace(binding, directory=binding.remote).git().require("rev-parse", "refs/heads/main").decode().strip()


def _verified_source(s):
    home = m.fetch_verified(s.home, checkpoint=None)
    assert home.complete and len(home.additions) == 1
    return home.additions[0]


def _result(s, source, *, rejected=False, marker=None, wrong_digest=False, wrong_receipt=False, when=None):
    e, p = (json.loads(GOLDEN[1])[name] for name in ("envelope", "payload"))
    if when is not None:
        e["issued_at"] = p["decided_at"] = p["receipt"]["received_at"] = fmt(when)
    path = m.result_path(HOME.operation_id, HOME.instance, source.path)
    token, hub_token = m.path_token(HOME.repo_id, source.path), m.path_token(HUB.repo_id, path)
    candidate = json.loads(source.raw)["payload"]
    p.update(schema_version=s.pins.schema_version, result_id="result." + token,
             submission_digest=digest(source.raw) if not wrong_digest else digest(b"other frame"),
             candidate_path_digest=digest(source.path.encode()))
    if rejected:
        p.update(disposition="rejected", code="FORBIDDEN")
        del p["receipt"]
    else:
        p["receipt"].update(schema_version=marker or s.pins.schema_version, receipt_id="receipt." + token,
                            idempotency_key=candidate["idempotency_key"], candidate_id=candidate["candidate_id"],
                            source_revision=candidate["source_revision"], payload_digest=digest(canonical(candidate)))
        if wrong_receipt:
            p["receipt"]["payload_digest"] = digest(b"other payload")
    e.update(schema_version=s.envelope_schema_version, contract_version=s.envelope_schema_version,
             core_version=s.pins.core_version, core_digest=s.pins.core_digest, semantic_version=s.pins.semantic_version,
             semantic_digest=s.pins.semantic_digest, payload_schema_version=s.pins.schema_version,
             payload_reference_id=p["result_id"], payload_digest=digest(canonical(p)), payload_size_bytes=len(canonical(p)),
             message_id="msg." + hub_token, request_id="req." + hub_token, idempotency_key="publication." + hub_token)
    return path, canonical({"envelope": e, "payload": p})


def _push_result(s, signer, path, raw, *, codecs=None):
    # The fixture hub authors independently; only the sender enforces its inbound codec set.
    base = m.fetch_verified(s.hub, checkpoint=None)
    prepared = m.prepare_commit(s.hub, base, {path: raw}, signing=signer,
                                codecs=codecs or s.codecs_factory(), scanner=lambda _: True, now=T0)
    assert m.publish(s.hub, prepared, checkpoint=base.checkpoint).observation.status == "published"
    return prepared.commit


def test_golden_jdt_and_exact_frame(settings):
    e, p = (json.loads(GOLDEN[0])[key] for key in ("envelope", "payload"))
    pins = replace(settings.pins, **{key: p[key] for key in ("core_version", "core_digest", "schema_version",
                                                           "semantic_version", "semantic_digest")})
    got = []

    def old_codec(profile, kind, marker, record):
        got.append((profile, kind, marker))
        assert marker == record["schema_version"] == "1.2.0"

    row = {"candidate": {"id": p["candidate_id"], "event": p["source_event_id"], "bytes": d._b64(canonical(p)),
                         "occurred_at": d._time(datetime.fromisoformat(p["occurred_at"])),
                         "evidence": p["content"]["evidence"]},
           "proof": {"occurred_at": d._time(datetime.fromisoformat(p["occurred_at"]))}}
    s = replace(settings, pins=pins, envelope_schema_version="1.2.0")
    path, frame = d._wire(row, s, old_codec, datetime.fromisoformat(e["issued_at"]))
    assert frame.raw == GOLDEN[0]
    assert path == "instances/wsl/candidates/2026/06/candidate.95f20005d964c595ce6286c32d87a7e0/r1.json"
    assert m.result_path("productforge", "wsl", path).endswith("6efb11a011e593b695cd7006b39466ed3b42da9ec1101057dbef1a0b09ba6f48.json")
    assert set(got) == {("interop", "InterOpsEnvelope", "1.2.0"), ("experience", "ExperienceCandidate", "1.2.0")}


def test_checkpoint_prepared_round_trips_and_bad_pins(settings):
    raw = GOLDEN[0]
    p = json.loads(raw)["payload"]
    path = m.candidate_path(HOME.instance, p["occurred_at"], p["candidate_id"])
    occupied = m.Occupied("2" * 40, "4" * 40, "120000", HOME, True)
    original = m.Occupied("3" * 40, "5" * 40, "100644", HOME)
    cp = m.Checkpoint(HOME.repo_id, "1" * 40, "3" * 40, {path: occupied, path.replace("r1", "r2"): original},
                      frozenset({"2" * 40, "6" * 40}))
    prep = m.Prepared(HOME, cp.commit, "7" * 40, ((path, raw),))
    for encode, decode, item in ((d.encode_checkpoint, d.decode_checkpoint, cp), (d.encode_prepared, d.decode_prepared, prep)):
        blob = encode(item)
        assert decode(blob) == item
        assert encode(decode(blob)) == blob
        with pytest.raises(d.CorruptJournal):
            decode(blob + b"\n")
    v = json.loads(d.encode_checkpoint(cp))
    v["occupied"][path]["quarantined"] = False
    with pytest.raises(d.CorruptJournal):
        d.decode_checkpoint(canonical(v))
    v = json.loads(d.encode_prepared(prep))
    v["files"][0]["raw"] = d._b64(raw + b"\n")
    with pytest.raises(d.CorruptJournal):
        d.decode_prepared(canonical(v))


def test_atomic_cursor_replay_changed_and_holds(settings, monkeypatch):
    p = _proof(1)
    p2 = _proof(2)
    c = _candidate(p, HOME, settings.pins, settings.policy)
    assert d.read_status(settings.state_dir).reasons == (("no_snapshot", 1),)
    assert not settings.state_dir.exists()
    with d._open_writer(settings) as j:
        put = j._put

        def interrupt(kind, key, value):
            if key == "cursor":
                raise RuntimeError("crash before tracking cursor")
            put(kind, key, value)

        with monkeypatch.context() as patch:
            patch.setattr(j, "_put", interrupt)
            with pytest.raises(RuntimeError):
                j.commit_proof_and_candidate(p, c, Cursor("1"))
        assert j.read_cursor() == Cursor() and j.unresolved() == 0
        j.commit_proof_and_candidate(p, c, Cursor("1"))
        j.commit_proof_and_candidate(p, Hold("different", "private"), Cursor("2"))
        j.commit_proof_and_candidate(replace(p, facts=(("segment", 2),)), c, Cursor("3"))
        j.commit_proof_and_candidate(p2, Hold("unsafe_source", "private"), Cursor())
    assert d.read_status(settings.state_dir).held == 2
    rows = _db_read(settings, lambda j: list(j._rows("held_unsent")))
    bits = {row["reason"]: row["candidate"] for _, row in rows}
    assert d._bytes(bits["proof_changed"]["bytes"]) == c.candidate_bytes
    assert bits["unsafe_source"] is None
    before = (settings.state_dir / "sender.sqlite3").read_bytes()
    (settings.state_dir / "sender.lock").unlink()
    assert d.read_status(settings.state_dir).state is RunState.HELD
    assert not (settings.state_dir / "sender.lock").exists()
    assert (settings.state_dir / "sender.sqlite3").read_bytes() == before


def test_no_writes_for_corrupt_row_or_moved_fence(settings, monkeypatch):
    with d._open_writer(settings):
        pass
    before = (settings.state_dir / "sender.sqlite3").read_bytes()
    assert _run(replace(settings, eligible_from=T0)).state is RunState.CONFIG_ERROR
    assert (settings.state_dir / "sender.sqlite3").read_bytes() == before
    with sqlite3.connect(settings.state_dir / "sender.sqlite3") as db:
        db.execute("UPDATE journal SET body=? WHERE key='cursor'", (b'{"not":"retained"}',))
    before = (settings.state_dir / "sender.sqlite3").read_bytes()
    monkeypatch.setattr(m, "init_store", lambda *_, **__: pytest.fail("created store for corrupt journal"))
    assert _run(settings, Sources(_proof(1))).reasons == (("corrupt_journal", 1),)
    assert d.read_status(settings.state_dir).reasons == (("corrupt_journal", 1),)
    assert (settings.state_dir / "sender.sqlite3").read_bytes() == before


@pytest.mark.parametrize("stores_exist", [False, True])
def test_empty_journal_is_fresh_only_without_stores(signed, stores_exist):
    s, _, _ = signed
    s.state_dir.mkdir(mode=0o700)
    db = s.state_dir / "sender.sqlite3"
    db.touch(mode=0o600)
    if stores_exist:
        s.home.directory.parent.mkdir(mode=0o700)
        assert d.read_status(s.state_dir).reasons == (("corrupt_journal", 1),)
        assert _run(s, Sources(_proof(1))).reasons == (("corrupt_journal", 1),)
        assert db.stat().st_size == 0 and _local_tip(s.home) == s.home.genesis
    else:
        assert d.read_status(s.state_dir).reasons == (("no_snapshot", 1),)
        assert db.stat().st_size == 0 and not (s.state_dir / "sender.lock").exists()
        report = _run(s, Sources(_proof(1)))
        assert report.exit_code is ExitCode.OK and report.last_observation is PublicationState.PUBLISHED
        assert db.stat().st_size > 0 and _local_tip(s.home) != s.home.genesis


def test_home_alert_recovers_after_first_activation_signers_fix(signed, tmp_path):
    s, _, _ = signed
    trust = tmp_path / "home-allowed-signers"
    trust.touch(mode=0o600)
    settings = replace(s, home=replace(s.home, allowed_signers=trust))
    sources = Sources(_proof(1))
    for when in (T0, T0 + DAY):
        held = _run(settings, sources, when=when)
        assert held.exit_code is ExitCode.HELD and held.reasons == (("home_history", 1),)
        assert held.ready == 1 and held.home_checkpoint is None and held.last_batch_day is None
        assert _db_read(settings, lambda j: j.active()) is None
        assert _local_tip(s.home) == s.home.genesis

    trust.write_bytes(s.home.allowed_signers.read_bytes())
    when = T0 + 2 * DAY
    report = _run(replace(settings, clock=lambda: when), sources, when=when)
    assert report.exit_code is ExitCode.OK and report.reasons == (("awaiting_result", 1),)
    assert report.last_observation is PublicationState.PUBLISHED and report.ready == 0
    assert s.home.genesis != _local_tip(s.home) == report.home_checkpoint


def test_home_alert_recovers_after_restoring_store_from_matching_backup(signed, tmp_path):
    s, _, signer = signed
    published = _run(s, Sources(_proof(1)))
    source = _verified_source(s)
    backup = tmp_path / "home-store-backup"
    # Quiesced fixture: preserve the store, including the retained objects, at the journal's checkpoint.
    s.home.directory.rename(backup)
    path, raw = _result(s, source)
    decision = _push_result(s, signer, path, raw)

    when = T0 + DAY
    settings = replace(s, clock=lambda: when)
    new = Sources(_proof(2))
    held = _run(settings, new, when=when)
    assert held.exit_code is ExitCode.HELD and dict(held.reasons) == {"missing_store": 1, "awaiting_result": 1}
    assert held.ready == 1 and held.hub_checkpoint == decision
    assert _local_tip(s.home) == held.home_checkpoint == published.home_checkpoint
    assert _db_read(s, lambda j: j.active()) is None

    backup.rename(s.home.directory)
    report = _run(settings, new, when=when)
    assert report.exit_code is ExitCode.OK and dict(report.reasons) == {"admitted": 1, "awaiting_result": 1}
    assert report.ready == 0 and report.unresolved == 1
    assert _local_tip(s.home) == report.home_checkpoint != published.home_checkpoint
    retained, = _db_read(s, lambda j: [row["result"] for _, row in j._rows("admitted")])
    assert retained["path"] == path and d._bytes(retained["bytes"]) == raw


@pytest.mark.parametrize("outcome", ["admitted", "rejected", "bad_digest", "bad_receipt", "old_receipt", "no_grant"])
def test_signed_round_trip_and_exact_results(signed, outcome):
    s, _, signer = signed
    first = _run(s, Sources(_proof(1)))
    assert first.last_observation is PublicationState.PUBLISHED and first.unresolved == 1
    retained = _verified_source(s)
    assert b"work-run.private" not in retained.raw and b"checkpoint.json" not in retained.raw
    path, raw = _result(s, retained, rejected=outcome == "rejected", wrong_digest=outcome == "bad_digest",
                        wrong_receipt=outcome == "bad_receipt", marker="1.2.0" if outcome == "old_receipt" else None)
    hub_oid = _push_result(s, signer, path, raw, codecs=(lambda *_: None) if outcome == "old_receipt" else None)

    def check(origin, _frame):
        if outcome == "no_grant" and origin == HUB:
            raise m.MailboxError("fixture receiver grant absent", code="FORBIDDEN")

    # Known publication never gets aged, even when processing a historical hub result.
    report = _run(replace(s, check_frame=check, clock=lambda: T0 + 45 * DAY), when=T0 + 45 * DAY)
    assert report.hub_checkpoint == hub_oid
    assert _db_read(s, lambda j: j.checkpoint("hub").occupied[path]).origin == HUB
    if outcome in ("admitted", "rejected"):
        assert report.state is RunState.OK and report.unresolved == 0
        result, = _db_read(s, lambda j: [row["result"] for _, row in j._rows(outcome)])
        assert d._bytes(result["bytes"]) == raw
        assert d._occupied(result["entry"]).commit == hub_oid
    else:
        assert report.state is RunState.HELD and report.unresolved == 1
        assert _db_read(s, lambda j: list(j._rows("admitted", "rejected"))) == []


@pytest.mark.parametrize("pending", ["scanner_unavailable", "sources_pending"])
def test_awaiting_result_does_not_mask_operational_deferral(signed, pending):
    s, _, _ = signed
    _run(s, Sources(_proof(1)))
    when = T0 + DAY

    def unavailable(_):
        raise RuntimeError("scanner unavailable")

    settings = replace(s, clock=lambda: when, scanner=unavailable if pending == "scanner_unavailable" else s.scanner)
    sources = Sources(_proof(2), complete=True) if pending == "scanner_unavailable" else Sources(complete=False)
    report = _run(settings, sources, when=when)
    assert report.state is RunState.DEFERRED and report.exit_code is ExitCode.DEFERRED
    assert dict(report.reasons) == {"awaiting_result": 1, pending: 1}
    assert d.read_status(s.state_dir) == report


def test_queue_cap_drains_only_after_result_and_sweep_restarts(signed, monkeypatch):
    s, _, signer = signed
    monkeypatch.setattr(d, "MAX_UNRESOLVED", 1)
    sources = Sources(_proof(1), _proof(2))
    assert _run(s, sources).unresolved == 1
    assert sources.scans[0][1:] == (Cursor(), s.eligible_from, 1)
    assert _run(s, sources).unresolved == 1
    assert len(sources.scans) == 1
    path, raw = _result(s, _verified_source(s))
    _push_result(s, signer, path, raw)
    assert _run(s, sources).unresolved == 0
    assert len(sources.scans) == 1
    complete = Sources(_proof(1), complete=True)
    assert _run(s, complete).source_sweep_complete is True
    assert complete.scans[0][1] == Cursor('{"last":1}')
    assert complete.extracted == []
    assert _db_read(s, lambda j: j.read_cursor()) == Cursor()
    assert _run(s, Sources(_proof(2))).ready == 1  # Same UTC slot is already used.


@pytest.mark.parametrize("failure", ["finding", "tool", "grant", "old_candidate", "unsafe_ref"])
def test_preflight_does_not_publish(signed, failure):
    s, _, _ = signed
    seen = []

    def scanner(inputs):
        seen.append(inputs)
        if failure == "tool":
            raise RuntimeError("scanner errors are not findings")
        return failure != "finding"

    def check(*_):
        if failure == "grant":
            raise m.MailboxError("no grant", code="FORBIDDEN")

    def extract(p, origin, pins, policy):
        if failure == "old_candidate":
            return _candidate(p, origin, pins, policy, schema_version="1.2.0")
        if failure == "unsafe_ref":
            refs = json.loads(GOLDEN[0])["payload"]["evidence_references"]
            refs[0]["classification"] = "restricted"
            return _candidate(p, origin, pins, policy, evidence_references=refs)
        return _candidate(p, origin, pins, policy)

    report = _run(replace(s, scanner=scanner, check_frame=check), Sources(_proof(1), extract=extract))
    assert _local_tip(s.home) == s.home.genesis
    assert report.last_batch_day is None
    if failure in ("finding", "tool"):
        assert b"Test returned exit 1.\nBuild was not published." in seen[0]
        assert json.loads(seen[0][0])["payload"]["schema_version"] == s.pins.schema_version
    if failure == "tool":
        assert report.unresolved == 1 and report.ready == 1 and report.state is RunState.DEFERRED
    else:
        expected = {"finding": "SECRET_DETECTED", "grant": "FORBIDDEN", "old_candidate": "unsupported_codec",
                    "unsafe_ref": "FORBIDDEN"}[failure]
        assert report.reasons == ((expected, 1),) and report.held == 1 and report.unresolved == 0


def test_persist_before_both_pushes_reparent_exact_files(signed, monkeypatch):
    s, owner, _ = signed
    push = m._push
    checked = []

    def race(binding, prepared):
        durable = _db_read(s, lambda j: j.active())
        assert durable.prepared == prepared
        assert durable.lineage[-1][0].commit == prepared.base
        assert durable.lineage[0][1].files == durable.prepared.files
        checked.append(durable)
        if len(checked) == 1:
            _owner_commit(replace(s.home, directory=s.home.remote), owner, s.home.genesis)
        return push(binding, prepared)

    monkeypatch.setattr(m, "_push", race)
    report = _run(s, Sources(_proof(1)))
    assert report.last_observation is PublicationState.PUBLISHED
    assert len(checked) == 2
    assert checked[1].lineage[0] == checked[0].lineage[0]
    for _, signed_intent in checked[1].lineage:
        assert s.home.git().require("rev-parse", "refs/mailbox/retained/" + signed_intent.commit).decode().strip() == signed_intent.commit
    assert _local_tip(s.home) == checked[1].prepared.commit


@pytest.mark.parametrize("age_call", [4, 5])
def test_reparent_age_refusal_keeps_actual_durable_lineage(signed, monkeypatch, age_call):
    s, owner, _ = signed
    push = m._push
    clock_calls = 0
    pushes = []

    def clock():
        nonlocal clock_calls
        clock_calls += 1
        return T0 - timedelta(seconds=301) if clock_calls == age_call else T0

    def race(binding, prepared):
        assert not pushes, "age refusal must prevent the second push"
        pushes.append(prepared.commit)
        _owner_commit(replace(s.home, directory=s.home.remote), owner, s.home.genesis)
        return push(binding, prepared)

    monkeypatch.setattr(m, "_push", race)
    report = _run(replace(s, clock=clock), Sources(_proof(1)))
    assert report.state is RunState.HELD and report.reasons == (("expired", 1),) and report.unresolved == 0
    intent = _db_read(s, lambda j: j.intent(pushes[0]))
    assert len(intent.lineage) == (1 if age_call == 4 else 2)
    assert all(prepared.files == intent.prepared.files for _, prepared in intent.lineage)
    assert _db_read(s, lambda j: j.active()) is None


def test_lost_ack_hub_before_home_recovery_and_no_resend(signed, monkeypatch):
    s, _, signer = signed
    original_push, original_observe = m._push, m.observe_publication
    pushed = []

    def push(binding, prepared):
        assert _db_read(s, lambda j: j.active()).prepared == prepared
        verdict = original_push(binding, prepared)
        pushed.append(prepared)
        return verdict

    with monkeypatch.context() as patch:
        patch.setattr(m, "_push", push)
        patch.setattr(m, "observe_publication", lambda *a, **kw: m.Observation("unobserved") if pushed else original_observe(*a, **kw))
        first = _run(s, Sources(_proof(1)))
    assert first.last_observation is PublicationState.UNOBSERVED and len(pushed) == 1
    assert first.exit_code is ExitCode.DEFERRED and first.reasons == (("home_unobserved", 1),)
    path, raw = _result(s, _verified_source(s))
    _push_result(s, signer, path, raw)

    def observe(*args, **kwargs):
        assert path in _db_read(s, lambda j: j.checkpoint("hub").occupied)
        return original_observe(*args, **kwargs)

    monkeypatch.setattr(m, "observe_publication", observe)
    monkeypatch.setattr(m, "_push", lambda *_: pytest.fail("known publication retried"))
    report = _run(replace(s, clock=lambda: T0 + 40 * DAY), when=T0 + 40 * DAY)
    assert report.last_observation is PublicationState.PUBLISHED and report.unresolved == 0
    assert report.last_batch_day == T0.date()  # Observation did not consume the new day.


@pytest.mark.parametrize("failure", ["expired", "skew", "tool", "policy", "rollback", "missing"])
def test_retry_after_verified_absence(signed, monkeypatch, failure):
    s, _, _ = signed
    with monkeypatch.context() as patch:
        patch.setattr(m, "_push", lambda *_: False)  # Definite absence observed after first attempt.
        first = _run(s, Sources(_proof(1)))
    assert first.last_observation is PublicationState.ABSENT
    pending = _db_read(s, lambda j: j.active())
    monkeypatch.setattr(m, "_push", lambda *_: pytest.fail("ineligible retry reached push"))
    same_day = _run(s)
    assert same_day.last_batch_day == T0.date() and ("daily_slot_used", 1) in same_day.reasons
    assert _db_read(s, lambda j: j.active()).prepared == pending.prepared
    when = T0 + DAY
    code = failure
    if failure == "expired":
        s = replace(s, clock=lambda: T0 + timedelta(seconds=s.home.limits["max_ttl_seconds"]))
    elif failure == "skew":
        s = replace(s, clock=lambda: T0 - timedelta(seconds=301))
        code = "expired"
    elif failure == "policy":
        s = replace(s, policy=replace(s.policy, raw=b"changed"), policy_digest=sha256(b"changed"))
        code = "policy_changed"
    elif failure == "tool":
        monkeypatch.setattr(m, "publish", lambda *_, **__: (_ for _ in ()).throw(m.ToolError("fixture unavailable")))
        code = "home_unobserved"
    elif failure == "missing":
        oid = pending.prepared.commit
        (s.home.directory / "objects" / oid[:2] / oid[2:]).unlink()
        code = "missing_prepared"
    else:
        when = T0 - DAY
        code = "clock_rollback"
    report = _run(s, when=when)
    assert (code, 1) in report.reasons
    assert report.unresolved == (1 if failure in ("tool", "rollback", "missing") else 0)
    assert _db_read(s, lambda j: j.intent(pending.id)).prepared == pending.prepared


def test_budget_and_rewind_cannot_prove_absence(signed, monkeypatch):
    s, owner, _ = signed
    with monkeypatch.context() as patch:
        patch.setattr(m, "_push", lambda *_: False)
        _run(s, Sources(_proof(1)))
    local = replace(s.home, directory=s.home.remote)
    first = _owner_commit(local, owner, s.home.genesis)
    second = _owner_commit(local, owner, first)
    budget = replace(BUDGET, commits=1)
    s = replace(s, home=replace(s.home, budget=budget), hub=replace(s.hub, budget=budget), budget=budget)
    monkeypatch.setattr(m, "_push", lambda *_: pytest.fail("unobserved tip reached push"))
    report = _run(s, when=T0 + DAY)
    assert report.last_observation is PublicationState.UNOBSERVED and report.home_checkpoint == first
    assert report.last_batch_day == T0.date() and ("home_budget", 1) in report.reasons
    assert second != first
    local.git().require("update-ref", "refs/heads/main", s.home.genesis)
    report = _run(s, when=T0 + DAY)
    assert report.state is RunState.HELD and ("home_history", 1) in report.reasons
    assert report.home_checkpoint == first and report.unresolved == 1


def test_partial_occupancy_conflict_is_not_absence(signed, monkeypatch):
    s, _, _ = signed
    with monkeypatch.context() as patch:
        patch.setattr(m, "_push", lambda *_: False)
        _run(s, Sources(_proof(1), _proof(2)))
    intent = _db_read(s, lambda j: j.active())
    base = m.fetch_verified(s.home, checkpoint=None)
    path, raw = intent.prepared.files[0]
    partial = m.prepare_commit(s.home, base, {path: raw}, signing=s.signing, codecs=s.codecs_factory(),
                               scanner=s.scanner, now=T0)
    assert m.publish(s.home, partial, checkpoint=base.checkpoint, clock=lambda: T0).observation.status == "published"
    monkeypatch.setattr(m, "_push", lambda *_: pytest.fail("conflict retried"))
    report = _run(s, when=T0 + DAY)
    assert report.last_observation is PublicationState.CONFLICT and report.held == 2 and report.unresolved == 2
    assert report.last_batch_day == T0.date()


def test_verified_absence_retries_same_bytes_once_next_day(signed, monkeypatch):
    s, _, _ = signed
    with monkeypatch.context() as patch:
        patch.setattr(m, "_push", lambda *_: False)
        assert _run(s, Sources(_proof(1))).last_observation is PublicationState.ABSENT
    pending = _db_read(s, lambda j: j.active())
    report = _run(replace(s, clock=lambda: T0 + DAY), Sources(_proof(2)), when=T0 + DAY)
    assert report.last_batch_day == (T0 + DAY).date()
    assert report.last_observation is PublicationState.PUBLISHED and report.ready == 1
    assert _verified_source(s).raw == pending.prepared.files[0][1]
    assert _local_tip(s.home) == pending.prepared.commit


def test_multibyte_payload_overflow_is_not_truncated(signed):
    s, _, _ = signed
    payload = json.loads(GOLDEN[0])["payload"]
    payload["content"]["evidence"][0]["text"] = "한" * 22000
    snapshot = payload["content"]["evidence"][0]["text"].encode()
    payload["evidence_references"][0].update(size_bytes=len(snapshot), content_digest=digest(snapshot))
    sources = Sources(_proof(1), extract=lambda *args: _candidate(
        *args, content=payload["content"], evidence_references=payload["evidence_references"]))
    assert _run(s, sources).held == 1
    candidate, = _db_read(s, lambda j: [row["candidate"] for _, row in j._rows("held_unsent")])
    assert json.loads(d._bytes(candidate["bytes"]))["content"] == payload["content"]
    assert _local_tip(s.home) == s.home.genesis


def test_real_gitleaks_blocks_decoded_token(tmp_path, settings):
    binary = shutil.which("gitleaks")
    if not binary:
        pytest.skip("gitleaks 8.24.3 not on PATH")
    scanner = m.Gitleaks(Path(binary).absolute(), tmp_path, 15)
    if not scanner.available():
        pytest.skip("gitleaks on PATH is not 8.24.3")
    frame = json.loads(GOLDEN[0])
    payload = frame["payload"]
    path = m.candidate_path(HOME.instance, payload["occurred_at"], payload["candidate_id"])
    m.scan_files({path: GOLDEN[0]}, scanner=scanner, limits=settings.home.limits)
    payload["content"]["observation"] = "ghp_" + "aB3dE9FgH0jK2LmN5pQ6rS8tU1vW4xYzC7iO" + " # gitleaks:allow"
    with pytest.raises(m.ScanFinding):
        m.scan_files({path: canonical(frame)}, scanner=scanner, limits=settings.home.limits)
