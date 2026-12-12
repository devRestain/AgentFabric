"""Host Notify boundary acceptance. The materialized CLI fixture never uses a network."""

import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import conforming_note
from operationkit.canonical import sha256
from operationkit.notify import MAX_MESSAGE_CHARS
from test_c8_notify import eventually
from test_c12_daily import MORNING, TODAY, _daily

from knowledgeos import owner as owner_module, temporal_runtime
from knowledgeos.capabilities.c8_notify import obsidian_link
from knowledgeos.notice import HostNotify
from knowledgeos.owner import Owner
from knowledgeos.store import Store


@pytest.fixture
def host(tmp_path, monkeypatch):
    repo = tmp_path / "host"
    runtime = repo / "Runtimes/Notify-runtime"
    runtime.mkdir(parents=True)
    status_file = runtime / "configured-operation"
    status_file.write_text("knowledgeos")
    route_file = tmp_path / "route.json"
    route = dict(route="owner-notices", audience="private-owner", operation="knowledgeos",
                 channel="123456789", generation=1, bot_revision="bot-v1")

    def write_route(**changes):
        route_file.write_text(json.dumps({**route, **changes}))
        route_file.chmod(0o600)

    write_route()
    capture = runtime / "calls.jsonl"
    response_file = runtime / "response.json"

    def response(code, body=None, **fields):
        receipt = dict(success=True, status=200, message_id="321", error=None, retry_after=None)
        response_file.write_text(json.dumps([code, body if body is not None else json.dumps({**receipt, **fields})]))

    response(0)
    script = runtime / "notify.py"
    script.write_text('''import json
import sys
from pathlib import Path
root = Path(__file__).parent
if sys.argv[1:] == ["status"]:
    print("Configured operations:")
    print(f"- {(root / 'configured-operation').read_text()}")
    raise SystemExit(0)
with (root / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps({"argv": sys.argv[1:], "body": sys.stdin.read()}) + "\\n")
code, stdout = json.loads((root / "response.json").read_text())
print(stdout)
raise SystemExit(code)
''')

    original = HostNotify.__init__

    def isolated(self, owner):
        original(self, owner)
        self.runtime = runtime

    monkeypatch.setattr(HostNotify, "__init__", isolated)
    return SimpleNamespace(status_file=status_file, route_file=route_file, script=script,
                           write_route=write_route, response=response,
                           settings={"C8": {"notify_route_file": str(route_file)}},
                           calls=lambda: [json.loads(row) for row in capture.read_text().splitlines()]
                           if capture.exists() else [])


def prepare(vault, clock, kind):
    if kind == "digest":
        path = "00_Inbox/Review fixture.md"
        content = conforming_note("capture", "unprocessed")
    elif kind == "alert":
        path = "40_Knowledge/Ideas/Review fixture.md"
        content = conforming_note("idea", "seed", body="<<<<<<< ours\nA\n=======\nB\n>>>>>>> theirs\n")
    else:
        clock.set(MORNING)
        path = TODAY
        content = _daily("## 할 일\n- [ ] Review fixture #task\n")
    return path, content


def trigger(kos, vault, path, content, kind):
    vault.write(path, content)
    if kind != "alert":
        command = "digest.run" if kind == "digest" else "daily.run"
        result = kos.run(command, {}, actor=f"schedule/{kind}")
        assert result["status"] == "completed", result
        return result
    # The observer, not a GET or test invocation of alert_scan, creates the intent.
    eventually(lambda: any(n["kind"] == "alert" and n.get("receipt") for n in kos.owner.store.list("notices")))
    return None


def notice_for(kos, kind):
    [notice] = [n for n in kos.get("/api/notices")[1] if n["kind"] == kind]
    return notice


@pytest.mark.parametrize(("code", "body", "fields", "expected"), [
    (0, None, {}, "delivered"),
    (1, None, dict(success=False, status=403, message_id=None, error="private error"), "not_delivered"),
    (1, None, dict(success=False, status=429, message_id=None, error="private error", retry_after=1.25),
     "not_delivered"),
    (2, "", {}, "not_delivered"),
    (3, None, dict(success=False, status=503, message_id=None, error="private error"), "unknown"),
    (0, "lost receipt", {}, "unknown"),
    (1, None, {}, "unknown"),  # Contradictory failure exit and success payload.
    (0, None, dict(skipped=True), "unknown"),
])
def test_NTF_3_host_classifies_one_receipt(host, vault, clock, make_kos, code, body, fields, expected):
    host.response(code, body, **fields)
    kos = make_kos(settings=host.settings)
    result = trigger(kos, vault, *prepare(vault, clock, "digest"), "digest")
    notice = notice_for(kos, "digest")
    notice_id = notice["notice_id"]
    assert result["outcome"]["notice_id"] == notice_id
    assert notice["delivery"] == notice["receipt"]["outcome"] == expected
    assert notice["receipt"]["notice_id"] == notice_id and "private error" not in json.dumps(notice)
    if expected == "delivered":
        assert notice["receipt"]["message_id"] == "321"
    if fields.get("status") == 429:
        assert notice["receipt"]["retry_after"] == 1.25
    [sent] = host.calls()
    assert sent["argv"] == ["send", "--operation", "knowledgeos", "--channel", "123456789", "--idempotency-key", notice_id]
    retained = kos.owner.store.get("notices", notice_id)
    assert retained["payload_digest"] == sha256(sent["body"].encode())
    assert "Review fixture" in sent["body"] and "bot-v1" not in json.dumps(retained)
    assert retained["binding"].keys() == {"operation", "route", "audience", "destination", "generation",
                                         "binding_revision", "route_revision"}
    export = retained["export"]
    assert datetime.fromisoformat(export["observed_at"]) < datetime.fromisoformat(export["expires_at"])
    assert "export" not in notice and "binding" not in notice
    assert [u["ref"]["notice_id"] for u in kos.get("/api/unknowns")[1]] == (
        [notice_id] if expected == "unknown" else [])


def assert_whole_links(body, console, expected, *, overflow):
    first, *lines = body.splitlines()
    assert first == console
    listed = [line for line in lines if line.startswith(("obsidian:", "http:", "https:"))]
    assert len(body) <= MAX_MESSAGE_CHARS and "[truncated]" not in body
    assert listed and len(set(listed)) == len(listed) and set(listed) <= expected
    if overflow:
        assert len(listed) < len(expected)
        assert lines[-1] == f"외 {len(expected) - len(listed)}건"
    else:
        assert set(listed) == expected and not any(line.startswith("외 ") for line in lines)
    return lines


@pytest.mark.parametrize(("count", "long_title"), [(8, False), (12, False), (12, True)])
def test_NTF_9_korean_proposal_digest_keeps_console_and_whole_links(host, vault, make_kos, count, long_title):
    paths = [f"01_AI_Review/Proposals/다음분기운영계획검토제안서 {i:02}.md" for i in range(count)]
    for i, path in enumerate(paths):
        extra = f"title: {'검토' * MAX_MESSAGE_CHARS}\n" if long_title and i == 0 else ""
        vault.write(path, conforming_note("proposal", "open", extra=extra))
    kos = make_kos(settings=host.settings)
    for command, total in (("index.embed", 10), ("organize.auto", 6), ("digest.run", 3)):
        request_id = "request-" + command.replace(".", "-")
        kos.owner.store.put("requests", request_id, {"request_id": request_id, "command": command})
        for _ in range(total):
            kos.owner.add_unknown("runtime_phase", {"request_id": request_id, "phase": "s0.compose"})
    for _ in range(2):
        kos.owner.add_unknown("notice", {})

    result = kos.run("digest.run", {}, actor="schedule/digest")
    assert result["status"] == "completed" and result["outcome"]["counts"]["proposals"] == count
    assert result["outcome"]["counts"]["attention"] == 21
    [sent] = host.calls()
    endpoint = kos.owner.config.endpoint
    expected = {obsidian_link(kos.owner, path) for path in paths} | {endpoint + "/#unknowns"}
    lines = assert_whole_links(sent["body"], endpoint + "/#attention", expected, overflow=count == 12)
    assert lines.count(endpoint + "/#unknowns") == 1
    [attention] = [line for line in lines if line.startswith("확인 필요: 21")]
    for label in ("자동 임베딩 10", "자동 정리 6", "검토 요약 3", "알림 전송 2"):
        assert attention.count(label) == 1
    [proposals] = [line for line in lines if line.startswith(f"검토할 제안: {count}")]
    if long_title:
        assert proposals == f"검토할 제안: {count}"
    else:
        assert "다음분기운영계획검토제안서" in proposals


@pytest.mark.parametrize("count", [8, 12])
def test_NTF_9_korean_alert_keeps_console_and_whole_links(host, vault, make_kos, count):
    paths = [f"40_Knowledge/Ideas/다음분기운영계획검토제안서 {i:02}.md" for i in range(count)]
    for path in paths:
        vault.write(path, conforming_note("idea", "seed"))
    kos = make_kos(settings=host.settings)
    kos.owner.add_unknown("effect", {"paths": paths})
    eventually(lambda: any(n.get("receipt") for n in kos.owner.store.list("notices")))
    [sent] = host.calls()
    lines = assert_whole_links(sent["body"], kos.owner.config.endpoint + "/#unknowns",
                               {obsidian_link(kos.owner, path) for path in paths}, overflow=count == 12)
    assert lines[0].startswith("Unknown:") and "다음분기운영계획검토제안서" in lines[0]


def test_NTF_8_default_host_path_reads_real_offline_status(core_checkout, tmp_path, make_kos):
    repo = core_checkout.parents[1]
    runtime = repo / "Runtimes/Notify-runtime"
    bots = repo / "States/System/Notify/bots"
    runtime.mkdir(parents=True)
    bots.mkdir(parents=True, mode=0o700)
    source = Path(__file__).resolve().parents[3] / "Host/notify/notify.py"
    shutil.copyfile(source, runtime / "notify.py")
    marker = json.dumps({"owner": "AgentFabric Host provisioning", "root": str(repo), "component": "notify"})
    for folder in (runtime, bots.parent):
        (folder / ".host-provision.json").write_text(marker)
    route = tmp_path / "route.json"
    route.write_text(json.dumps({"route": "owner-notices", "audience": "private-owner", "operation": "knowledgeos",
                                 "channel": "123456789", "generation": 1, "bot_revision": "bot-v1"}))
    route.chmod(0o600)
    kos = make_kos(root=core_checkout, settings={"C8": {"notify_route_file": str(route)}})

    def readiness():
        return kos.get("/api/health")[1]["dependencies"]["notifier"]

    assert readiness() == "binding_unavailable"
    credential = bots / "knowledgeos.json"
    credential.write_text('{"token":"fixture-only"}')
    credential.chmod(0o600)
    assert readiness() == "configured"
    credential.chmod(0o644)
    assert readiness() == "binding_unavailable"


@pytest.mark.parametrize(("problem", "expected"), [
    ("no setting", "unconfigured"), ("old channel", "legacy_config"),
    ("missing route", "route_unavailable"), ("wrong operation", "route_unavailable"),
    ("bad channel", "route_unavailable"), ("audience", "route_unavailable"),
    ("missing host", "host_unavailable"), ("missing bot", "binding_unavailable"),
    ("wrong revision format", "route_unavailable"), ("missing revision", "route_unavailable"),
])
def test_NTF_8_missing_or_wrong_route_or_binding_never_spawns(host, vault, clock, make_kos, problem, expected):
    settings = host.settings
    if problem == "no setting":
        settings = {}
    elif problem == "old channel":
        settings = {"C8": {"discord_channel": "123:456"}}
    elif problem == "missing route":
        host.route_file.unlink()
    elif problem == "wrong operation":
        host.write_route(operation="productforge")
    elif problem == "bad channel":
        host.write_route(channel="123:456")
    elif problem == "audience":
        host.write_route(audience="public")
    elif problem == "missing host":
        host.script.unlink()
    elif problem == "missing bot":
        host.status_file.write_text("productforge")
    elif problem == "wrong revision format":
        host.write_route(bot_revision="not a revision")
    else:
        host.write_route(bot_revision=None)
    kos = make_kos(settings=settings)
    trigger(kos, vault, *prepare(vault, clock, "digest"), "digest")
    notice = notice_for(kos, "digest")
    assert not host.calls() and notice["delivery"] == "not_delivered"
    assert notice["receipt"]["reason"] == kos.get("/api/health")[1]["dependencies"]["notifier"] == expected
    assert "Review fixture" not in json.dumps(kos.owner.store.list("notices"))


@pytest.mark.parametrize("kind", ["digest", "alert", "daily"])
@pytest.mark.parametrize("change", ["channel", "bot", "policy", "expiry"])
def test_NTF_8_each_producer_fences_stale_bytes_after_intent(host, vault, clock, make_kos, monkeypatch, kind, change):
    path, content = prepare(vault, clock, kind)
    original = Store.update
    mutations = []

    def update(store, table, key, patch):
        row = original(store, table, key, patch)
        if table == "notices" and row["kind"] == kind and row["delivery"] == "delivering":
            mutations.append(key)
            if change == "channel":
                host.write_route(channel="9876", generation=2)
            elif change == "bot":
                host.write_route(bot_revision="bot-v2")
            elif change == "policy":
                vault.write(path, content.replace("ai_policy: approve", "ai_policy: deny"))
            else:
                clock.advance(minutes=2)
        return row

    monkeypatch.setattr(Store, "update", update)
    kos = make_kos(settings=host.settings)
    trigger(kos, vault, path, content, kind)
    notice = notice_for(kos, kind)
    assert mutations == [notice["notice_id"]] and host.calls() == []
    assert notice["delivery"] == "not_delivered"
    assert notice["receipt"]["reason"] == ("binding_changed" if change in ("channel", "bot") else "export_changed")
    assert not {"title", "lines", "links", "counts"} & notice.keys()
    assert kos.owner.store.get("notices", notice["notice_id"])["binding"]["generation"] == 1


def test_NTF_8_route_changed_during_offline_status_is_fenced(host, vault, clock, make_kos, monkeypatch):
    kos = make_kos(settings=host.settings)
    original = subprocess.run

    def run(argv, **kwargs):
        result = original(argv, **kwargs)
        if str(host.script) in argv and argv[-1] == "status":
            assert kos.owner.store.list("notices") == []
            host.write_route(channel="9876", generation=2)
        return result

    monkeypatch.setattr(subprocess, "run", run)
    trigger(kos, vault, *prepare(vault, clock, "digest"), "digest")
    assert host.calls() == []
    [notice] = kos.owner.store.list("notices")
    assert notice["receipt"]["reason"] == "binding_changed"
    assert "export" not in notice and "title" not in notice


@pytest.mark.parametrize("kind", ["alert", "daily", "digest"])
def test_NTF_8_status_timeout_before_intent_allows_later_attempt(host, vault, clock, make_kos, monkeypatch, caplog, kind):
    kos = make_kos(settings=host.settings)
    path, content = prepare(vault, clock, kind)
    original = subprocess.run
    status_reads = []

    def run(argv, **kwargs):
        if str(host.script) in argv and argv[-1] == "status":
            status_reads.append(argv)
            if len(status_reads) == 1:
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return original(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    message = f"notice dropped before intent: kind={kind} reason=host_unavailable"
    if kind == "alert":
        vault.write(path, content)
        eventually(lambda: message in caplog.messages)
        # Wait for the observer to release the unattempted claim.
        with kos.owner.store.lock("C8.alerts"):
            assert kos.owner.store.list("alerts") == []
    else:
        result = trigger(kos, vault, path, content, kind)
        assert result["outcome"]["notice_reason"] == "host_unavailable"
        assert result["outcome"]["notice_id"] is None
    assert message in caplog.messages
    assert len(status_reads) == 1 and kos.owner.store.list("notices") == [] and host.calls() == []
    assert kos.owner.store.get("digest", "cursor") is None

    if kind == "alert":
        kos.close()
        kos = make_kos(settings=host.settings)
        eventually(lambda: any(n.get("receipt") for n in kos.owner.store.list("notices")))
    else:
        result = kos.run(f"{kind}.run", {}, actor=f"schedule/{kind}")
        assert result["status"] == "completed" and result["outcome"]["notice_id"] is not None
    assert len(status_reads) == 2  # Once per attempt, including the successful dispatch.
    [notice] = kos.owner.store.list("notices")
    assert notice["kind"] == kind and notice["delivery"] == "delivered"
    [sent] = host.calls()
    assert sent["argv"][-1] == notice["notice_id"]


def test_NTF_8_output_source_revoked_before_recording_is_not_recorded(host, vault, make_kos, monkeypatch, caplog):
    path = "40_Knowledge/Ideas/Source.md"
    note = conforming_note("idea", "seed")
    vault.write(path, note)
    report = "01_AI_Review/Reports/Review fixture.md"
    vault.write(report, conforming_note("report", "complete", extra='inputs: ["[[40_Knowledge/Ideas/Source]]"]\n'))
    original = Owner.post_notice
    called = []

    def post(owner, kind, *args, **kwargs):
        if kind == "digest":
            called.append(kind)
            vault.write(path, note.replace("ai_policy: approve", "ai_policy: deny"))
        return original(owner, kind, *args, **kwargs)

    monkeypatch.setattr(Owner, "post_notice", post)
    kos = make_kos(settings=host.settings)
    result = kos.run("digest.run", {}, actor="schedule/digest")
    assert result["status"] == "completed" and called == ["digest"]
    assert result["outcome"]["counts"] == {} and result["outcome"]["notice_id"] is None
    assert result["outcome"]["notice_reason"] == "export_changed"
    assert "notice dropped before intent: kind=digest reason=export_changed" in caplog.messages
    assert kos.owner.store.list("notices") == [] and host.calls() == []


def test_NTF_8_expired_daily_is_dropped_before_checking_vault_evidence(host, vault, clock, make_kos, monkeypatch, caplog):
    original = Owner.post_notice

    def post(owner, kind, *args, **kwargs):
        clock.advance(minutes=2)
        return original(owner, kind, *args, **kwargs)

    def check(*args):
        pytest.fail("expired send rechecked Vault evidence")

    monkeypatch.setattr(Owner, "post_notice", post)
    monkeypatch.setattr(owner_module, "export_current", check)
    kos = make_kos(settings=host.settings)
    result = trigger(kos, vault, *prepare(vault, clock, "daily"), "daily")
    assert result["outcome"]["notice_id"] is None and result["outcome"]["notice_reason"] == "export_expired"
    assert "notice dropped before intent: kind=daily reason=export_expired" in caplog.messages
    assert "Review fixture" not in caplog.text
    assert kos.get("/api/notices")[1] == [] and host.calls() == []


def test_NTF_7_work_dispatch_cannot_outlive_final_export_check(host, vault, clock, make_kos, monkeypatch):
    now = [temporal_runtime.awake_clock()]
    monkeypatch.setattr(temporal_runtime, "awake_clock", lambda: now[0])
    original = owner_module.export_current
    expired = []

    def check(owner, evidence):
        fresh = original(owner, evidence)
        deadline = getattr(temporal_runtime._WINDOW, "deadline", None)
        if deadline is not None and any(n["delivery"] == "delivering" for n in owner.store.list("notices")):
            expired.append(fresh)
            now[0] = deadline + 1
        return fresh

    monkeypatch.setattr(owner_module, "export_current", check)
    kos = make_kos(settings=host.settings)
    path, content = prepare(vault, clock, "digest")
    vault.write(path, content)
    result = kos.run("digest.run", {}, actor="schedule/digest")
    notice = notice_for(kos, "digest")
    assert expired == [True] and host.calls() == []
    assert notice["delivery"] == "not_delivered" and notice["receipt"]["reason"] == "dispatch_fenced"
    assert result["status"] == "failed" and result["outcome"]["notice_id"] == notice["notice_id"]
    assert kos.owner.store.get("digest", "cursor") is None


@pytest.mark.parametrize("change", ["policy", "expiry", "generation"])
def test_NTF_8_notice_read_rechecks_delivered_content_without_sending(host, vault, clock, make_kos, monkeypatch, change):
    kos = make_kos(settings=host.settings)
    path, content = prepare(vault, clock, "digest")
    trigger(kos, vault, path, content, "digest")
    original = notice_for(kos, "digest")
    assert "Review fixture" in json.dumps(original) and original["delivery"] == "delivered"
    clock.advance(minutes=2)
    assert notice_for(kos, "digest") == original
    if change == "policy":
        vault.write(path, content.replace("ai_policy: approve", "ai_policy: deny"))
    elif change == "generation":
        host.write_route(generation=2)

        def check(*args):
            pytest.fail("a mismatched binding rechecked Vault evidence")

        monkeypatch.setattr(owner_module, "export_current", check)
    view = notice_for(kos, "digest")
    assert view["receipt"] == original["receipt"]
    if change == "expiry":
        assert view == original
    else:
        assert not {"title", "lines", "links", "counts"} & view.keys()
    assert len(host.calls()) == 1


@pytest.mark.parametrize("kind", ["digest", "alert", "daily"])
def test_NTF_3_uncertain_host_delivery_is_not_retried_on_reboot(host, vault, clock, make_kos, kind):
    host.response(3, "")
    kos = make_kos(settings=host.settings)
    result = trigger(kos, vault, *prepare(vault, clock, kind), kind)
    notice = notice_for(kos, kind)
    assert notice["delivery"] == "unknown"
    kos.close()
    restarted = make_kos(settings=host.settings)
    if kind == "digest":
        assert restarted.submit("digest.run", {}, actor="schedule/digest", request_id=result["request_id"]) == (200, result)
    elif kind == "daily":
        assert restarted.run("daily.run", {})["outcome"]["notice_id"] == notice["notice_id"]
    else:
        assert restarted.run("digest.run", {}, actor="schedule/digest")["status"] == "completed"
    assert notice_for(restarted, kind)["notice_id"] == notice["notice_id"]
    assert sum(call["argv"][-1] == notice["notice_id"] for call in host.calls()) == 1
    assert len([u for u in restarted.get("/api/unknowns")[1] if u["ref"].get("notice_id") == notice["notice_id"]]) == 1


def test_NTF_3_restart_settles_interrupted_intents_without_dispatch(host, make_kos):
    kos = make_kos(settings=host.settings)
    for state in ("pending", "delivering"):
        kos.owner.store.put("notices", state, {"notice_id": state, "kind": "digest", "created_at": "2026-11-21",
                                               "item_id": f"digest/{state}", "delivery": state, "title": "legacy data"})
    kos.close()
    for _ in range(2):
        restarted = make_kos(settings=host.settings)
        assert {n["receipt"]["reason"] for n in restarted.get("/api/notices")[1]} == {"interrupted"}
        assert all("title" not in n and n["delivery"] == "unknown" for n in restarted.get("/api/notices")[1])
        assert sorted(u["ref"]["notice_id"] for u in restarted.get("/api/unknowns")[1]) == ["delivering", "pending"]
        assert host.calls() == []
        restarted.close()


def test_NTF_3_timeout_is_unknown_even_without_a_receipt(host, vault, clock, make_kos, monkeypatch):
    original = subprocess.run
    attempts = []

    def run(argv, **kwargs):
        if str(host.script) not in argv or argv[-1] == "status":
            return original(argv, **kwargs)
        attempts.append(argv[-1])
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", run)
    kos = make_kos(settings=host.settings)
    trigger(kos, vault, *prepare(vault, clock, "digest"), "digest")
    notice = notice_for(kos, "digest")
    assert attempts == [notice["notice_id"]]
    assert notice["receipt"]["reason"] == "host_timeout" and notice["delivery"] == "unknown"
