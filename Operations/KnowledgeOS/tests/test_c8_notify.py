"""C8 notices: policy, current-state digests and single-attempt delivery."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from datetime import timedelta

import pytest
from conftest import classifier_script, conforming_note, organize_scripts
from test_c7_jobs import run_job

from knowledgeos import temporal_runtime
from knowledgeos.capabilities import c5_stewardship, c8_notify
from knowledgeos.roles import RoleUnavailable
from knowledgeos.util import iso


def eventually(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while True:
        result = predicate()
        if result:
            return result
        assert time.monotonic() < deadline, "notification did not arrive"
        time.sleep(0.02)


def digest(kos):
    receipt = kos.run("digest.run", {}, actor="schedule/digest")
    assert receipt["status"] == "completed", receipt
    return receipt


def test_NTF_1_deny_notes_never_appear_in_notices_or_attention(make_kos, vault):
    sent = []
    kos = make_kos(notifier=sent.append)
    vault.write("40_Knowledge/Ideas/Forbidden title.md", "---\nai_policy: deny\ntype: idea\nstatus: dropped\n---\n<<<<<<< ours\nsecret body\n=======\nsecret\n>>>>>>> theirs\n")
    vault.write("40_Knowledge/Ideas/Allowed title.md", conforming_note("idea", "seed", body="Never export this body.\n"), age=timedelta(days=40))
    vault.write("00_Inbox/Review me.md", conforming_note("capture", "unprocessed"))
    receipt = digest(kos)
    assert receipt["outcome"]["counts"]["revisit"] == 1
    payload = json.dumps(sent, ensure_ascii=False)
    assert "Allowed title" in payload
    assert "Forbidden" not in payload and "secret" not in payload
    assert "Never export this body" not in payload
    assert "Forbidden" not in json.dumps(kos.get("/api/attention")[1])
    assert any(link.startswith("obsidian://open?vault=") for notice in sent for link in notice["links"])
    assert any("/#attention" in link for notice in sent for link in notice["links"])


def test_NTF_2_unresolved_conflict_alert_once_but_both_digests(make_kos, vault, clock):
    sent = []
    kos = make_kos(notifier=sent.append)
    vault.write("40_Knowledge/Ideas/Unresolved.md", "<<<<<<< ours\nFirst body\n=======\nSecond body\n>>>>>>> theirs\n")
    # Detection must occur without a digest, job or GET initiating it.
    eventually(lambda: [notice for notice in sent if notice["kind"] == "alert"])
    digest(kos)
    clock.advance(days=1)
    digest(kos)
    alerts = [notice for notice in sent if notice["kind"] == "alert"]
    digests = [notice for notice in sent if notice["kind"] == "digest"]
    assert len(alerts) == 1 and len(digests) == 2
    assert "Unresolved" in alerts[0]["title"]
    assert all("Unresolved" in " ".join(notice["lines"]) for notice in digests)
    assert "First body" not in json.dumps(sent) and "Second body" not in json.dumps(sent)


def test_NTF_3_unknown_delivery_is_never_resent_even_after_restart(make_kos, vault):
    sent = []

    def notifier(notice):
        sent.append(notice)
        return "unknown"

    kos = make_kos(notifier=notifier)
    vault.write("40_Knowledge/Ideas/Unknown delivery.md", "<<<<<<< ours\nA\n=======\nB\n>>>>>>> theirs\n")
    eventually(lambda: [notice for notice in sent if notice["kind"] == "alert"])
    digest(kos)
    alerts = [notice for notice in kos.get("/api/notices")[1] if notice["kind"] == "alert"]
    assert len(alerts) == 1 and alerts[0]["delivery"] == "unknown"
    original_id = alerts[0]["notice_id"]
    kos.close()
    restarted = make_kos(notifier=notifier)
    digest(restarted)
    assert len([notice for notice in sent if notice["kind"] == "alert"]) == 1
    assert len([notice for notice in sent if notice["notice_id"] == original_id]) == 1
    assert len([notice for notice in sent if notice["kind"] == "digest"]) == 2
    assert "Unknown delivery" in " ".join([n for n in sent if n["kind"] == "digest"][-1]["lines"])


def test_NTF_4_failed_jobs_never_alert_and_quiet_digest_sends_nothing(make_kos, vault, clock):
    sent = []
    kos = make_kos(notifier=sent.append)
    path = "00_Inbox/Fresh.md"
    vault.write(path, "---\nai_policy: approve\n---\nCapture to classify.\n")
    organize_scripts(kos.runner, graph=("scout", "classifier"))

    def unavailable(session):
        raise RoleUnavailable("configured classifier route is unavailable")

    kos.runner.script("classifier", unavailable)
    failed, job = run_job(kos, "curate")
    assert failed["status"] == "failed" and job["last_outcome"] == "failed"
    quiet = digest(kos)
    assert quiet["outcome"]["notice_id"] is None
    assert quiet["outcome"]["counts"]["failed_jobs"] == 1
    assert quiet["outcome"]["counts"]["attention"] == 0
    assert kos.owner.store.get("digest", "cursor")["at"] == iso(clock.now())
    assert sent == [] and kos.get("/api/notices")[1] == []

    kos.runner.script("classifier", classifier_script())
    organized = kos.run("organize", {"paths": [path], "digests": {path: vault.sha(path)}})
    assert organized["status"] == "completed" and len(organized["outcome"]["proposals"]) == 1
    status, repeated = kos.post("/api/requests", {
        "request_id": quiet["request_id"], "command": "digest.run", "params": {}, "actor": "schedule/digest",
    })
    assert status == 200 and repeated == quiet and sent == []
    review = digest(kos)
    assert review["outcome"]["counts"]["proposals"] == 1
    assert review["outcome"]["counts"]["failed_jobs"] == 1
    assert len(sent) == 1 and sent[0]["kind"] == "digest"
    assert sent[0]["title"] == "KnowledgeOS 검토 요약"
    assert any(line.startswith("검토할 제안: 1 — ") for line in sent[0]["lines"])
    assert sent[0]["lines"].count("자동 작업 점검 필요: curate") == 1
    assert not any("missed job" in line or "blocked job" in line for line in sent[0]["lines"])
    assert "autofix" not in review["outcome"]["counts"]
    completed, job = run_job(kos, "curate")
    assert completed["status"] == "completed" and job["last_outcome"] == "completed"
    assert digest(kos)["outcome"]["counts"]["failed_jobs"] == 0
    assert not any(line.startswith("자동 작업 점검 필요:") for line in sent[-1]["lines"])
    assert all(notice["kind"] == "digest" for notice in sent)


def test_notice_intent_precedes_callable_and_exception_is_unknown(make_kos, vault):
    gate = threading.Event()
    release = threading.Event()

    def notifier(notice):
        gate.set()
        assert release.wait(5)
        raise OSError("delivery response lost")

    kos = make_kos(notifier=notifier)
    vault.write("00_Inbox/Review me.md", conforming_note("capture", "unprocessed"))
    status, receipt = kos.submit("digest.run", {}, actor="schedule/digest")
    assert status == 202 and gate.wait(5)
    try:
        notices = kos.get("/api/notices")[1]
        assert len(notices) == 1 and notices[0]["delivery"] == "delivering"
    finally:
        release.set()
    assert kos.wait(receipt["request_id"])["status"] == "completed"
    assert kos.get("/api/notices")[1][0]["delivery"] == "unknown"
    assert len(kos.get("/api/unknowns")[1]) == 1


def test_alert_fenced_after_claim_before_dispatch_can_be_delivered_once_later(make_kos):
    sent = []
    kos = make_kos(notifier=sent.append)
    calls = 0

    def expires_before_dispatch():
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("Activity fenced before notification dispatch")

    # Keep the independent observer from racing the explicitly guarded scan.
    with kos.owner.store.lock("C8.alerts"):
        unknown_id = kos.owner.add_unknown("effect", {"effect_id": "effect-fenced-alert"})
        with pytest.raises(RuntimeError, match="fenced before notification dispatch"):
            c8_notify.alert_scan(kos.owner, guard=expires_before_dispatch)
        assert calls == 2 and sent == [] and kos.get("/api/notices")[1] == []
        c8_notify.alert_scan(kos.owner)
        c8_notify.alert_scan(kos.owner)
        [notice] = sent
        item = next(item for item in kos.get("/api/attention")[1] if item.get("unknown_id") == unknown_id)
        assert notice["kind"] == "alert" and notice["item_id"] == item["item_id"]
        assert len(kos.get("/api/notices")[1]) == 1


def test_unknown_effect_alert_is_observed_without_digest(make_kos):
    sent = []
    kos = make_kos(notifier=sent.append)
    uid = kos.owner.add_unknown("effect", {"effect_id": "unresolved-effect"})
    notice = eventually(lambda: next((n for n in sent if n["kind"] == "alert"), None))
    assert notice["item_id"] and "Unknown" in notice["title"]
    assert any("/#unknowns" in link for link in notice["links"])
    assert any(item["kind"] == "unknown" and item["unknown_id"] == uid for item in kos.get("/api/attention")[1])


def test_NTF_5_unknown_model_step_never_alerts_but_unknown_vault_effect_does(make_kos, vault):
    sent = []
    kos = make_kos(notifier=sent.append)
    path = "40_Knowledge/Ideas/Unknown write.md"
    vault.write(path, conforming_note("idea", "seed"))
    quiet_ids = {
        kos.owner.add_unknown(kind, ref)
        for kind, ref in (
            ("runtime_phase", {"work_id": "classifier-work", "phases": ["s0.produce.classifier"]}),
            ("runtime_phase", {"work_id": "producer-work", "phase": "s0.produce.classifier"}),
            ("runtime_phase", {"work_id": "empty-work", "phases": []}),
            ("role_invocation", {"work_id": "role-work", "role": "classifier"}),
            ("request", {"request_id": "unknown-request"}),
            ("experience_delivery", {"work_id": "delivery-work"}),
            ("notice", {"notice_id": "unknown-notice"}),
        )
    }
    effect_id = kos.owner.add_unknown("effect", {"effect_id": "unknown-write", "path": path})
    notice = eventually(lambda: next((n for n in sent if n["kind"] == "alert"), None))
    # A second scan must not alert again or turn the State-only unknowns into alerts.
    digest(kos)
    items = {item["unknown_id"]: item for item in kos.get("/api/attention")[1] if item["kind"] == "unknown"}
    assert quiet_ids | {effect_id} <= items.keys()
    assert notice["item_id"] == items[effect_id]["item_id"]
    assert any(link.startswith("obsidian://") for link in notice["links"])
    assert [n for n in sent if n["kind"] == "alert"] == [notice]


def test_unknown_actions_cancellations_and_commit_phases_alert_once(make_kos):
    sent = []
    kos = make_kos(notifier=sent.append)
    for work_id in ("action-work", "cancelled-work", "commit-work", "recovered-work"):
        kos.owner.store.put("works", work_id, {
            "work_id": work_id, "status": "unknown", "workspec": {"command": "index.embed"},
        })
    unknown_ids = {
        kos.owner.add_unknown(kind, ref)
        for kind, ref in (
            ("action", {"work_id": "action-work", "action_id": "unknown-action"}),
            ("cancellation", {"work_id": "cancelled-work"}),
            ("runtime_phase", {"work_id": "commit-work", "phase": "commit.0"}),
            ("runtime_phase", {"work_id": "recovered-work", "phases": ["s0.produce.classifier", "commit.1"]}),
        )
    }
    eventually(lambda: len([n for n in sent if n["kind"] == "alert"]) == len(unknown_ids))
    digest(kos)
    expected = {item["item_id"] for item in kos.get("/api/attention")[1]
                if item.get("unknown_id") in unknown_ids}
    alerts = [n for n in sent if n["kind"] == "alert"]
    assert len(alerts) == len(unknown_ids)
    assert {notice["item_id"] for notice in alerts} == expected
    assert all("자동 임베딩" in notice["title"] for notice in alerts)
    assert all(notice["links"].count(kos.owner.config.endpoint + "/#unknowns") == 1 for notice in alerts)
    digest(kos)
    assert [notice for notice in sent if notice["kind"] == "alert"] == alerts


def test_unknown_digest_groups_command_labels_with_one_unknowns_link(make_kos, clock):
    sent = []
    kos = make_kos(notifier=sent.append)
    for command, count in (("index.embed", 10), ("organize.auto", 6), ("digest.run", 3)):
        work_id = "work-" + command.replace(".", "-")
        kos.owner.store.put("works", work_id, {
            "work_id": work_id, "status": "unknown", "workspec": {"command": command},
        })
        for _ in range(count):
            kos.owner.add_unknown("runtime_phase", {"work_id": work_id, "phases": ["s0.compose"]})
    for index in range(2):
        kos.owner.add_unknown("notice", {"notice_id": f"notice-unconfirmed-{index}"})

    first = digest(kos)
    clock.advance(days=1)
    second = digest(kos)
    assert first["outcome"]["counts"]["attention"] == second["outcome"]["counts"]["attention"] == 21
    assert len(sent) == 2 and all(notice["kind"] == "digest" for notice in sent)
    for notice in sent:
        attention_lines = [line for line in notice["lines"] if line.startswith("확인 필요:")]
        assert len(attention_lines) == 1
        line = attention_lines[0]
        for label, count in (("자동 임베딩", 10), ("자동 정리", 6), ("검토 요약", 3), ("알림 전송", 2)):
            assert f"{label} {count}" in line
            assert line.count(label) == 1
        assert "Unknown effect outcome" not in line
        assert notice["links"].count(kos.owner.config.endpoint + "/#unknowns") == 1

    status, repeated = kos.post("/api/requests", {
        "request_id": second["request_id"], "command": "digest.run", "params": {}, "actor": "schedule/digest",
    })
    assert status == 200 and repeated == second and len(sent) == 2


@pytest.mark.parametrize("policies", [
    ("deny",), ("missing",), ("deny", "deny"),
    ("approve", "deny"), ("approve", "missing"), ("approve", "approve"),
])
def test_unknown_ref_paths_privacy_applies_before_attention_digest_and_alert(make_kos, vault, policies):
    sent = []
    kos = make_kos(notifier=sent.append)
    paths = []
    for index, policy in enumerate(policies):
        path = f"40_Knowledge/Ideas/{policy}-{index}.md"
        paths.append(path)
        if policy != "missing":
            vault.write(path, conforming_note("idea", "seed", policy=policy, body="Private body must not leave.\n"))
    unknown_id = kos.owner.add_unknown("runtime_phase", {"paths": paths, "phases": ["commit.0"]})
    attention = [item for item in kos.get("/api/attention")[1] if item.get("unknown_id") == unknown_id]
    receipt = digest(kos)
    visible = all(policy == "approve" for policy in policies)
    assert receipt["outcome"]["counts"]["attention"] == int(visible)
    assert len(attention) == int(visible)
    if visible:
        assert attention[0]["paths"] == paths
        alerts = [notice for notice in sent if notice["kind"] == "alert"]
        assert len(alerts) == 1
        console, *notes = alerts[0]["links"]
        assert console == kos.owner.config.endpoint + "/#unknowns"
        assert len(notes) == len(paths) and all(link.startswith("obsidian://") for link in notes)
        assert len([notice for notice in sent if notice["kind"] == "digest"]) == 1
    else:
        assert receipt["outcome"]["notice_id"] is None and sent == []
    assert "Private body must not leave" not in json.dumps(sent)


def test_unknown_ref_path_cannot_override_hidden_ref_paths(make_kos, vault):
    sent = []
    kos = make_kos(notifier=sent.append)
    allowed, denied = "40_Knowledge/Ideas/Allowed.md", "40_Knowledge/Ideas/Denied.md"
    vault.write(allowed, conforming_note("idea", "seed"))
    vault.write(denied, conforming_note("idea", "seed", policy="deny"))
    unknown_id = kos.owner.add_unknown("runtime_phase", {
        "path": allowed, "paths": [denied], "phases": ["commit.0"],
    })
    attention = kos.get("/api/attention")[1]
    receipt = digest(kos)
    assert not any(item.get("unknown_id") == unknown_id for item in attention)
    assert receipt["outcome"]["counts"]["attention"] == 0
    assert receipt["outcome"]["notice_id"] is None and sent == []


@pytest.mark.parametrize("delay_boundary", ["maintain", "shareable"])
def test_digest_commit_resumed_after_timeout_cannot_send_notice_or_advance_cursor(
    make_kos, vault, monkeypatch, delay_boundary,
):
    sent = []
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    original_maintain = c5_stewardship.maintain_proposals
    original_finish = c5_stewardship.finish
    original_shareable = c8_notify._shareable

    def delayed_maintain(ctx):
        result = original_maintain(ctx)
        entered.set()
        assert release.wait(20), "test did not resume the timed-out digest commit"
        return result

    def delayed_shareable(owner, paths, *args, **kwargs):
        result = original_shareable(owner, paths, *args, **kwargs)
        entered.set()
        assert release.wait(20), "test did not resume the timed-out digest scan"
        return result

    def observed_finish(ctx, artifact):
        try:
            return original_finish(ctx, artifact)
        finally:
            finished.set()

    if delay_boundary == "maintain":
        monkeypatch.setattr(c5_stewardship, "maintain_proposals", delayed_maintain)
    else:
        monkeypatch.setattr(c8_notify, "_shareable", delayed_shareable)
    monkeypatch.setattr(c5_stewardship, "finish", observed_finish)
    monkeypatch.setattr(temporal_runtime, "WINDOW_MARGIN_SECONDS", 0)
    vault.write("00_Inbox/Review.md", conforming_note("capture", "unprocessed"))
    kos = make_kos(notifier=sent.append, settings={"runtime": {"activity_timeout_seconds": 2}})
    assert kos.owner.store.get("digest", "cursor") is None
    try:
        status, receipt = kos.submit("digest.run", {}, actor="schedule/digest")
        assert status == 202 and entered.wait(10)
        running = kos.get(f"/api/requests/{receipt['request_id']}")[1]
        runtime = kos.owner.engine.runtime

        async def wait_for_server_timeout():
            handle = runtime.client.get_workflow_handle(runtime.workflow_id(running["work_id"]))
            async for event in handle.fetch_history_events(wait_new_event=True):
                if event.HasField("activity_task_timed_out_event_attributes"):
                    return
            raise AssertionError("Workflow ended without timing out the delayed commit")

        runtime._call(asyncio.wait_for(wait_for_server_timeout(), timeout=10))
    finally:
        release.set()
    assert finished.wait(10), "timed-out commit did not finish after resuming"
    assert sent == [] and kos.get("/api/notices")[1] == []
    assert kos.owner.store.get("digest", "cursor") is None


def test_unknown_digest_keeps_distinct_kinds_for_the_same_command(make_kos):
    sent = []
    kos = make_kos(notifier=sent.append)
    kos.owner.store.put("requests", "request-shared-command", {
        "request_id": "request-shared-command", "command": "index.embed", "status": "unknown",
    })
    for kind in ("runtime_phase", "runtime_phase", "request"):
        kos.owner.add_unknown(kind, {"request_id": "request-shared-command", "phases": ["s0.compose"]})
    items = [item for item in kos.get("/api/attention")[1] if item["kind"] == "unknown"]
    assert len({item["title"] for item in items}) == 2
    assert all("자동 임베딩" in item["title"] for item in items)

    receipt = digest(kos)
    assert receipt["outcome"]["counts"]["attention"] == 3
    [notice] = sent
    line = next(line for line in notice["lines"] if line.startswith("확인 필요:"))
    assert "자동 임베딩 2" in line and "요청 자동 임베딩 1" in line
    assert "자동 임베딩 3" not in line
    assert notice["links"].count(kos.owner.config.endpoint + "/#unknowns") == 1


def test_grouped_unknown_digest_keeps_privacy_and_literal_unknown_command(make_kos, vault):
    sent = []
    kos = make_kos(notifier=sent.append)
    kos.owner.store.put("requests", "request-custom", {
        "request_id": "request-custom", "command": "future.custom-command", "status": "unknown",
    })
    for title, policy in (("Allowed", "approve"), ("Forbidden", "deny"), ("Local", "local_only")):
        path = f"40_Knowledge/Ideas/{title}.md"
        vault.write(path, conforming_note("idea", "seed", policy=policy, body=f"{title} body must not leave.\n"))
        kos.owner.add_unknown("request", {"request_id": "request-custom", "path": path})
    resolved_id = kos.owner.add_unknown("request", {"request_id": "request-custom"})
    kos.owner.store.update("unknowns", resolved_id, lambda record: record.update(resolution="confirmed"))

    receipt = digest(kos)
    assert receipt["outcome"]["counts"]["attention"] == 1
    [notice] = sent
    line = next(line for line in notice["lines"] if line.startswith("확인 필요:"))
    assert "future.custom-command 1" in line and line.count("future.custom-command") == 1
    assert notice["links"].count(kos.owner.config.endpoint + "/#unknowns") == 1
    payload = json.dumps(sent, ensure_ascii=False)
    assert "Forbidden" not in payload and "Local" not in payload and "body must not leave" not in payload


def test_grouped_unknown_digest_preserves_conflict_duplicate_and_invalid_yaml(make_kos, vault):
    sent = []
    kos = make_kos(notifier=sent.append)
    vault.write("40_Knowledge/Ideas/Conflict.md", conforming_note(
        "idea", "seed", body="<<<<<<< ours\nA\n=======\nB\n>>>>>>> theirs\n"))
    vault.write("40_Knowledge/Ideas/Broken.md", "---\ntitle: [broken\n---\n")
    twin = conforming_note("idea", "seed")
    for name in ("Twin A", "Twin B"):
        vault.write(f"40_Knowledge/Ideas/{name}.md", twin)
    kos.owner.add_unknown("notice", {"notice_id": "notice-unconfirmed"})

    receipt = digest(kos)
    assert receipt["outcome"]["counts"]["attention"] == 4
    [notice] = [notice for notice in sent if notice["kind"] == "digest"]
    line = next(line for line in notice["lines"] if line.startswith("확인 필요:"))
    assert "conflict: Conflict" in line
    assert "duplicate id: Twin A, Twin B" in line
    assert "invalid yaml: Broken" in line
    assert "알림 전송 1" in line
    assert notice["links"].count(kos.owner.config.endpoint + "/#unknowns") == 1
    assert any(link.startswith("obsidian://") for link in notice["links"])


def test_retired_policy_is_hidden_but_confidential_approve_title_may_leave(make_kos, vault):
    sent = []
    kos = make_kos(notifier=sent.append)
    vault.write("40_Knowledge/Ideas/Local title.md", conforming_note("idea", "seed", policy="local_only"), age=timedelta(days=40))
    vault.write("40_Knowledge/Ideas/Confidential title.md", conforming_note("idea", "seed", extra="sensitivity: confidential\n"), age=timedelta(days=40))
    vault.write("00_Inbox/Review me.md", conforming_note("capture", "unprocessed"))
    digest(kos)
    assert len(sent) == 1 and sent[0]["kind"] == "digest"
    payload = json.dumps(sent)
    assert "Local title" not in payload and "Confidential title" in payload
    assert "local_only" not in payload


def test_digest_lists_only_reports_created_after_previous_digest(make_kos, vault, clock):
    sent = []
    kos = make_kos(notifier=sent.append)
    vault.write("01_AI_Review/Reports/First.md",
                conforming_note("report", "complete", body="Report body must not leave.\n"))
    first = digest(kos)
    assert first["outcome"]["counts"]["reports"] == 1
    assert any(line.startswith("새 보고서: 1 — First") for line in sent[-1]["lines"])
    clock.advance(hours=1)
    quiet = digest(kos)
    assert quiet["outcome"]["counts"]["reports"] == 0 and quiet["outcome"]["notice_id"] is None
    assert kos.owner.store.get("digest", "cursor")["at"] == iso(clock.now())
    vault.write("01_AI_Review/Reports/At cursor.md", conforming_note("report", "complete").replace(
        "2026-11-01T09:00:00+09:00", iso(clock.now())))
    assert digest(kos)["outcome"]["notice_id"] is None
    clock.advance(hours=1)
    vault.write("01_AI_Review/Reports/New.md", conforming_note("report", "complete").replace(
        "2026-11-01T09:00:00+09:00", iso(clock.now())))
    vault.write("00_Inbox/Fresh.md", "Body must not leave.\n", age=timedelta(hours=1))
    assert kos.run("standardize.auto", {}, actor="schedule/standardize")["status"] == "completed"
    latest = digest(kos)
    assert latest["outcome"]["counts"]["reports"] == 1
    assert "autofix" not in latest["outcome"]["counts"]
    assert sent[-1]["lines"] == ["새 보고서: 1 — New"]
    assert len(sent) == 2
    assert "body must not leave" not in json.dumps(sent).lower()
    status, repeated = kos.post("/api/requests", {
        "request_id": latest["request_id"], "command": "digest.run", "params": {}, "actor": "schedule/digest",
    })
    assert status == 200 and repeated == latest and len(sent) == 2


def test_revisit_alone_is_quiet(make_kos, vault):
    sent = []
    kos = make_kos(notifier=sent.append)
    vault.write("40_Knowledge/Ideas/Revisit.md", conforming_note("idea", "seed"), age=timedelta(days=40))
    receipt = digest(kos)
    assert receipt["outcome"]["counts"]["revisit"] == 1
    assert receipt["outcome"]["notice_id"] is None and sent == []


def test_digest_pending_work_uses_console_link_without_disclosing_note(make_kos, vault):
    sent = []
    kos = make_kos(notifier=sent.append)
    path = "40_Knowledge/Ideas/Private title.md"
    sha = vault.write(path, "---\nai_policy: approve\n---\nPrivate body.\n")
    preview = kos.run("standardize.preview", {"paths": [path], "digests": {path: sha}})
    assert preview["status"] == "completed", preview
    receipt = digest(kos)
    assert receipt["outcome"]["counts"]["pending"] == 1
    assert sent[0]["lines"] == ["확인 대기 작업: 1"]
    assert any(link.endswith("/#works") for link in sent[0]["links"])
    assert "Private" not in json.dumps(sent)
    assert kos.run("work.cancel", {"work_id": preview["work_id"]})["status"] == "completed"
    quiet = digest(kos)
    assert quiet["outcome"]["counts"]["pending"] == 0 and quiet["outcome"]["notice_id"] is None
    assert len(sent) == 1


def test_legacy_custom_notifier_is_refused_without_running_it(make_kos, vault, tmp_path):
    vault.write("00_Inbox/Review me.md", conforming_note("capture", "unprocessed"))
    output = tmp_path / "dispatched"
    kos = make_kos(settings={"C8": {"notifier_command": [sys.executable, "-c",
        f"from pathlib import Path; Path({str(output)!r}).touch()"]}})
    receipt = digest(kos)
    notice = next(n for n in kos.get("/api/notices")[1] if n["notice_id"] == receipt["outcome"]["notice_id"])
    assert notice["delivery"] == "not_delivered" and notice["receipt"]["reason"] == "legacy_config"
    assert not output.exists()
