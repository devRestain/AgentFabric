"""Tests for ProductForge notice outbox, unconfigured handling, and idempotency."""

from __future__ import annotations

import asyncio
import dataclasses
import fcntl
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from productforge import notify as pf_notify
from productforge.config import notify_route_path, notify_runtime_dir, notify_threads_path, outbox_path
from productforge.models import NotifyInput
from productforge.notice_templates import render_thread_starter
from productforge.notify import format_notice_text, deliver_notice


def _read_outbox(root: Path) -> list[dict]:
    path = outbox_path(root)
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.mark.asyncio
async def test_notify_missing_route_records_unconfigured_without_failing(tmp_path: Path) -> None:
    notice = NotifyInput(
        notice_id="wf-1:outline:1:end",
        workflow_id="wf-1",
        project="demo",
        node="outline",
        round=1,
        phase="end",
    )
    res = await deliver_notice(notice, root=tmp_path)
    assert res["outcome"] == "unconfigured"
    assert res["notice_id"] == "wf-1:outline:1:end"

    entries = _read_outbox(tmp_path)
    assert [e["kind"] for e in entries] == ["intent", "outcome"]
    assert entries[0]["notice_id"] == "wf-1:outline:1:end"
    assert entries[0]["text"] == format_notice_text(notice)
    assert entries[0]["summary"] == ""
    assert entries[1]["outcome"] == "unconfigured"


@pytest.mark.asyncio
async def test_notify_missing_runtime_records_unconfigured_without_failing(tmp_path: Path) -> None:
    route = notify_route_path(tmp_path)
    route.parent.mkdir(parents=True)
    route.write_text(json.dumps({"channel": "1234567890"}), encoding="utf-8")

    notice = NotifyInput(
        notice_id="wf-2:outline:1:end",
        workflow_id="wf-2",
        project="demo",
        node="outline",
        round=1,
        phase="end",
        detail="Draft complete.",
    )
    res = await deliver_notice(notice, root=tmp_path)
    assert res["outcome"] == "unconfigured"
    assert "notify runtime missing" in res["reason"]


@pytest.mark.asyncio
async def test_notify_delivers_via_host_runtime_and_deduplicates_idempotently(tmp_path: Path) -> None:
    route = notify_route_path(tmp_path)
    route.parent.mkdir(parents=True)
    route.write_text(json.dumps({"channel": "9876543210"}), encoding="utf-8")

    runtime_dir = notify_runtime_dir(tmp_path)
    runtime_dir.mkdir(parents=True)
    calls_file = tmp_path / "notify_calls.jsonl"
    fake_notify = runtime_dir / "notify.py"
    fake_notify.write_text(
        f"""
import json, sys
from pathlib import Path
stdin_text = sys.stdin.read()
calls = Path({str(calls_file)!r})
with calls.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"argv": sys.argv[1:], "stdin": stdin_text}}) + "\\n")
print(json.dumps({{
    "success": True,
    "error": None,
    "status": 200,
    "message_id": "msg-42",
    "retry_after": None,
}}))
raise SystemExit(0)
""".strip()
        + "\n",
        encoding="utf-8",
    )

    notice = NotifyInput(
        notice_id="wf-3:task_review:1:end",
        workflow_id="wf-3",
        project="demo",
        node="task_review",
        round=1,
        phase="end",
        status="ready",
        verdict="pass",
        detail="Spec passed round review.",
        task="core",
        facts={"round": 1, "segment": 1, "findings": 0, "step": 4, "steps": 4, "elapsed_min": 5},
        summary="명세가 검토를 통과했습니다.",
    )

    first = await deliver_notice(notice, root=tmp_path, python=sys.executable)
    assert first["outcome"] == "delivered"
    assert first["message_id"] == "msg-42"

    # Second call with same notice_id must deduplicate without re-invoking notify.py.
    second = await deliver_notice(notice, root=tmp_path, python=sys.executable)
    assert second["outcome"] == "delivered"
    assert second["deduplicated"] is True
    assert second["message_id"] == "msg-42"

    invocations = [
        json.loads(line) for line in calls_file.read_text(encoding="utf-8").splitlines()
    ]
    assert len(invocations) == 1
    assert invocations[0]["argv"] == [
        "send",
        "--operation",
        "productforge",
        "--channel",
        "9876543210",
        "--idempotency-key",
        "wf-3:task_review:1:end",
    ]
    assert invocations[0]["stdin"] == "🧐 demo/core 구간 1 작업 검토 결과: 통과 · 지적 0건\n▰▰▰▰ 4/4단계 · 5분 경과\n└ 명세가 검토를 통과했습니다."
    assert notice.detail not in invocations[0]["stdin"]

    # Outbox recorded exactly one intent and one delivered outcome.
    entries = _read_outbox(tmp_path)
    assert [e["kind"] for e in entries] == ["intent", "outcome"]
    assert entries[0]["task"] == "core"
    assert entries[0]["facts"] == notice.facts
    assert entries[0]["detail"] == notice.detail


@pytest.mark.asyncio
async def test_notify_unknown_then_retry_reuses_same_idempotency_key_and_not_delivered_never_raises(
    tmp_path: Path,
) -> None:
    route = notify_route_path(tmp_path)
    route.parent.mkdir(parents=True)
    route.write_text(json.dumps({"channel": "111222333"}), encoding="utf-8")

    runtime_dir = notify_runtime_dir(tmp_path)
    runtime_dir.mkdir(parents=True)
    state_file = tmp_path / "attempt.txt"
    fake_notify = runtime_dir / "notify.py"
    fake_notify.write_text(
        f"""
import json, sys
from pathlib import Path
sf = Path({str(state_file)!r})
n = int(sf.read_text()) + 1 if sf.exists() else 1
sf.write_text(str(n))
if n == 1:
    print(json.dumps({{"success": False, "error": "timeout", "status": None, "message_id": None, "retry_after": None}}))
    raise SystemExit(3)
if n == 2:
    print(json.dumps({{"success": True, "error": None, "status": 200, "message_id": "msg-recovered", "retry_after": None}}))
    raise SystemExit(0)
print(json.dumps({{"success": False, "error": "HTTP 400: bad channel", "status": 400, "message_id": None, "retry_after": None}}))
raise SystemExit(1)
""".strip()
        + "\n",
        encoding="utf-8",
    )

    n1 = NotifyInput(
        notice_id="wf-4:outline_check:1:end",
        workflow_id="wf-4",
        node="outline_check",
        round=1,
        phase="end",
    )
    r1 = await deliver_notice(n1, root=tmp_path, python=sys.executable)
    assert r1["outcome"] == "unknown"

    r2 = await deliver_notice(n1, root=tmp_path, python=sys.executable)
    assert r2["outcome"] == "delivered"
    assert r2["message_id"] == "msg-recovered"

    # Once delivered, a 3rd call does not hit notify.py again.
    r3 = await deliver_notice(n1, root=tmp_path, python=sys.executable)
    assert r3["deduplicated"] is True

    # A different notice_id returning HTTP 400 records not_delivered without raising.
    n2 = NotifyInput(
        notice_id="wf-4:outline:1:end",
        workflow_id="wf-4",
        node="outline",
        round=1,
        phase="end",
    )
    r4 = await deliver_notice(n2, root=tmp_path, python=sys.executable)
    assert r4["outcome"] == "not_delivered"


@pytest.mark.asyncio
async def test_muted_event_is_recorded_but_never_sent(tmp_path: Path) -> None:
    route = notify_route_path(tmp_path)
    route.parent.mkdir(parents=True)
    route.write_text(json.dumps({"channel": "1234567890"}), encoding="utf-8")
    notice = NotifyInput(notice_id="wf-m:outline:1:start", workflow_id="wf-m", project="demo",
                         task="core", node="outline", round=1, phase="start")
    res = await deliver_notice(notice, root=tmp_path, python="/nonexistent/python")
    assert res["outcome"] == "muted"
    entries = _read_outbox(tmp_path)
    assert [e["kind"] for e in entries] == ["intent", "outcome"]
    assert entries[0]["text"] is None and entries[1]["outcome"] == "muted"


CHANNEL = "700"
# Fake Host notify.py: `plan.json` queues behaviours per call kind; default is success.
FAKE_HOST = """
import json, os, sys, time
from pathlib import Path
base = Path(BASE)
action = sys.argv[1]
args = dict(zip(sys.argv[2::2], sys.argv[3::2]))
text = sys.stdin.read()
if action == "thread":
    kind = "thread"
elif args["--idempotency-key"].startswith("thread-start:"):
    kind = "starter"
else:
    kind = "notice"
threads = Path(THREADS)
mapping = json.loads(threads.read_text()) if threads.is_file() else None
with (base / "calls.jsonl").open("a") as fh:
    fh.write(json.dumps({"kind": kind, "args": args, "stdin": text, "mapping": mapping}) + "\\n")
plan_file = base / "plan.json"
plan = json.loads(plan_file.read_text()) if plan_file.is_file() else {}
queue = plan.get(kind) or ["ok"]
behaviour = queue.pop(0)
plan[kind] = queue
plan_file.write_text(json.dumps(plan))
if behaviour == "hang":
    (base / "pid").write_text(str(os.getpid()))
    time.sleep(60)
receipt = {"success": behaviour in ("ok", "existing"), "error": None, "status": 200, "retry_after": None}
code = 0
if behaviour == "unknown":
    receipt.update(error="transport error: timeout", status=None)
    code = 3
elif behaviour == "refused":
    receipt.update(error="HTTP 403: Missing Permissions", status=403)
    code = 1
if kind == "thread":
    receipt.update(thread_id="9" + args["--message"] if code == 0 else None, existing=behaviour == "existing")
else:
    key = args["--idempotency-key"]
    receipt.update(message_id=str(sum(key.encode())) if code == 0 else None)
print(json.dumps(receipt))
raise SystemExit(code)
"""


def _fake_host(root: Path, **plan: list[str]) -> Path:
    route = notify_route_path(root)
    route.parent.mkdir(parents=True, exist_ok=True)
    route.write_text(json.dumps({"channel": CHANNEL}), encoding="utf-8")
    runtime_dir = notify_runtime_dir(root)
    runtime_dir.mkdir(parents=True, exist_ok=True)
    script = FAKE_HOST.replace("BASE", repr(str(root))).replace("THREADS", repr(str(notify_threads_path(root))))
    (runtime_dir / "notify.py").write_text(script, encoding="utf-8")
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    return root


def _calls(root: Path) -> list[dict]:
    path = root / "calls.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []


def _feature_notice(node: str = "review", *, feature: str = "search", cycle: int = 1, **changes) -> NotifyInput:
    values = {"phase": "end", "project": "atlas", "thread": feature, "verdict": "pass", **changes}
    facts = values.pop("facts", {"cycle": cycle, "review": 1, "review_budget": 5})
    round_num = values.pop("round", 1)
    return NotifyInput(
        notice_id=f"pf-atlas-cycle-{cycle}-f-{feature}:{node}:{round_num}:{values['phase']}",
        workflow_id=f"pf-atlas-cycle-{cycle}-f-{feature}",
        node=node,
        round=round_num,
        facts=facts,
        **values,
    )


def _threads(root: Path) -> dict:
    return json.loads(notify_threads_path(root).read_text(encoding="utf-8"))


def _send_to_host(root: Path, notice: NotifyInput):
    return deliver_notice(notice, root=root, python=sys.executable)


@pytest.mark.asyncio
async def test_first_feature_notice_creates_thread_persists_mapping_then_sends(tmp_path: Path) -> None:
    root = _fake_host(tmp_path)
    notice = _feature_notice()
    result = await _send_to_host(root, notice)

    starter, thread, sent = _calls(root)
    assert starter["kind"] == "starter"
    assert starter["args"] == {"--operation": "productforge", "--channel": CHANNEL,
                               "--idempotency-key": "thread-start:atlas:1:search"}
    assert starter["stdin"] == render_thread_starter("atlas", 1, "search")
    assert "사이클 1" in starter["stdin"]
    message = str(sum(b"thread-start:atlas:1:search"))
    assert thread["args"] == {"--operation": "productforge", "--channel": CHANNEL,
                              "--message": message, "--name": "atlas · 사이클 1 · search"}
    entry = {"thread": "9" + message, "starter": message}
    assert thread["mapping"] is None and sent["mapping"] == {"atlas/1/search": entry}
    assert sent["args"] == {"--operation": "productforge", "--channel": "9" + message,
                            "--idempotency-key": notice.notice_id}
    assert sent["stdin"] == format_notice_text(notice)
    assert result["outcome"] == "delivered" and result["channel"] == "9" + message
    assert _threads(root) == {"atlas/1/search": entry}
    assert stat.S_IMODE(notify_threads_path(root).stat().st_mode) == 0o600
    assert not list(notify_threads_path(root).parent.glob("*.tmp"))
    assert [(e["kind"], e["notice_id"], e.get("outcome")) for e in _read_outbox(root)] == [
        ("intent", notice.notice_id, None),
        ("intent", "thread-start:atlas:1:search", None),
        ("outcome", "thread-start:atlas:1:search", "delivered"),
        ("intent", "thread-create:atlas:1:search", None),
        ("outcome", "thread-create:atlas:1:search", "created"),
        ("outcome", notice.notice_id, "delivered"),
    ]


@pytest.mark.asyncio
async def test_feature_thread_is_reused_and_features_keep_separate_entries(tmp_path: Path) -> None:
    root = _fake_host(tmp_path)
    await _send_to_host(root, _feature_notice())
    await _send_to_host(root, _feature_notice("fix"))
    await _send_to_host(root, _feature_notice("review", round=2))
    assert [c["kind"] for c in _calls(root)] == ["starter", "thread", "notice", "notice", "notice"]
    assert _calls(root)[-1]["args"]["--channel"] == _threads(root)["atlas/1/search"]["thread"]

    results = await asyncio.gather(
        _send_to_host(root, _feature_notice(feature="billing")),
        _send_to_host(root, _feature_notice(feature="export")),
    )
    assert [r["outcome"] for r in results] == ["delivered", "delivered"]
    assert set(_threads(root)) == {"atlas/1/search", "atlas/1/billing", "atlas/1/export"}
    assert len({entry["thread"] for entry in _threads(root).values()}) == 3


@pytest.mark.asyncio
async def test_next_cycle_same_feature_creates_fresh_thread_and_retains_history(tmp_path: Path) -> None:
    root = _fake_host(tmp_path)
    r1 = await _send_to_host(root, _feature_notice(cycle=1))
    r2 = await _send_to_host(root, _feature_notice(cycle=2))
    r2_again = await _send_to_host(root, _feature_notice("fix", cycle=2, round=2))

    assert [r["outcome"] for r in (r1, r2, r2_again)] == ["delivered", "delivered", "delivered"]
    assert [c["kind"] for c in _calls(root)] == ["starter", "thread", "notice", "starter", "thread", "notice", "notice"]

    mapping = _threads(root)
    assert set(mapping) == {"atlas/1/search", "atlas/2/search"}
    assert mapping["atlas/1/search"]["thread"] != mapping["atlas/2/search"]["thread"]
    assert mapping["atlas/1/search"]["starter"] != mapping["atlas/2/search"]["starter"]
    assert r1["channel"] == mapping["atlas/1/search"]["thread"]
    assert r2["channel"] == r2_again["channel"] == mapping["atlas/2/search"]["thread"]

    c2_starter, c2_thread = _calls(root)[3], _calls(root)[4]
    assert c2_starter["args"]["--idempotency-key"] == "thread-start:atlas:2:search"
    assert c2_starter["stdin"] == render_thread_starter("atlas", 2, "search")
    assert c2_thread["args"]["--name"] == "atlas · 사이클 2 · search"

    main_cycle = await _send_to_host(
        root,
        NotifyInput(
            notice_id="pf-atlas-cycle-2:cycle_done:2:end",
            workflow_id="pf-atlas-cycle-2",
            project="atlas",
            node="cycle_done",
            round=2,
            phase="end",
            status="continue",
            verdict="pass",
            facts={"cycle": 2, "features_passed": 1, "features_exhausted": 0, "merged": 1},
        ),
    )
    assert main_cycle["outcome"] == "delivered" and main_cycle["channel"] == CHANNEL
    assert set(_threads(root)) == {"atlas/1/search", "atlas/2/search"}


@pytest.mark.asyncio
async def test_stale_unscoped_thread_map_entry_is_retained_and_never_selected(tmp_path: Path) -> None:
    root = _fake_host(tmp_path)
    stale = {"atlas/search": {"thread": "999", "starter": "5"}, "other/search": {"thread": "888", "starter": "6"}}
    notify_threads_path(root).write_text(json.dumps(stale), encoding="utf-8")

    result = await _send_to_host(root, _feature_notice(cycle=1))
    assert result["outcome"] == "delivered"
    assert result["channel"] != "999"
    assert [c["kind"] for c in _calls(root)] == ["starter", "thread", "notice"]
    mapping = _threads(root)
    assert mapping["atlas/search"] == stale["atlas/search"]
    assert mapping["other/search"] == stale["other/search"]
    assert mapping["atlas/1/search"]["thread"] == result["channel"]


@pytest.mark.asyncio
async def test_unknown_starter_is_not_repeated_and_retry_reuses_its_key(tmp_path: Path) -> None:
    root = _fake_host(tmp_path, starter=["unknown"])
    notice = _feature_notice()
    first = await _send_to_host(root, notice)
    assert first["outcome"] == "not_delivered" and "starter outcome: unknown" in first["reason"]
    assert [c["kind"] for c in _calls(root)] == ["starter"]
    assert not notify_threads_path(root).exists()
    assert _read_outbox(root)[2]["outcome"] == "unknown"

    assert (await _send_to_host(root, notice))["outcome"] == "delivered"
    calls = _calls(root)
    assert [c["kind"] for c in calls] == ["starter", "starter", "thread", "notice"]
    assert calls[0]["args"] == calls[1]["args"]


@pytest.mark.asyncio
@pytest.mark.parametrize("behaviour,outcome", [("unknown", "unknown"), ("refused", "not_created")])
async def test_failed_thread_creation_retries_without_a_second_starter(tmp_path: Path, behaviour, outcome) -> None:
    root = _fake_host(tmp_path, thread=[behaviour, "existing"])
    notice = _feature_notice()
    first = await _send_to_host(root, notice)
    assert first["outcome"] == "not_delivered" and f"creation outcome: {outcome}" in first["reason"]
    assert [c["kind"] for c in _calls(root)] == ["starter", "thread"]  # never the main channel
    assert not notify_threads_path(root).exists()

    assert (await _send_to_host(root, notice))["outcome"] == "delivered"
    calls = _calls(root)
    assert [c["kind"] for c in calls] == ["starter", "thread", "thread", "notice"]
    assert calls[1]["args"] == calls[2]["args"]
    assert [e["outcome"] for e in _read_outbox(root)
            if e["kind"] == "outcome" and e["notice_id"].startswith("thread-create:")] == [outcome, "existing"]


@pytest.mark.asyncio
async def test_changed_main_channel_does_not_reuse_an_old_starter(tmp_path: Path) -> None:
    root = _fake_host(tmp_path, thread=["refused"])
    await _send_to_host(root, _feature_notice())
    notify_route_path(root).write_text(json.dumps({"channel": "800"}), encoding="utf-8")
    await _send_to_host(root, _feature_notice())
    assert [c["kind"] for c in _calls(root)] == ["starter", "thread", "starter", "thread", "notice"]
    assert _calls(root)[3]["args"]["--channel"] == "800"


@pytest.mark.asyncio
async def test_unpersisted_mapping_blocks_the_thread_notice(tmp_path: Path, monkeypatch) -> None:
    root = _fake_host(tmp_path)

    def fail(path, data):
        raise OSError("disk full")

    monkeypatch.setattr(pf_notify, "_write_private_json", fail)
    result = await _send_to_host(root, _feature_notice())
    assert result["outcome"] == "not_delivered" and "not persisted" in result["reason"]
    assert [c["kind"] for c in _calls(root)] == ["starter", "thread"]


@pytest.mark.asyncio
@pytest.mark.parametrize("contents", ["{", "[]", '{"atlas/1/search": {"starter": "1"}}', "symlink"])
async def test_unreadable_thread_map_is_left_alone_and_nothing_is_sent(tmp_path: Path, contents) -> None:
    root = _fake_host(tmp_path)
    path = notify_threads_path(root)
    if contents == "symlink":
        path.symlink_to(root / "elsewhere.json")
    else:
        path.write_text(contents, encoding="utf-8")
    result = await _send_to_host(root, _feature_notice())
    assert result["outcome"] == "unconfigured" and "thread map" in result["reason"]
    assert _calls(root) == []
    assert path.is_symlink() if contents == "symlink" else path.read_text(encoding="utf-8") == contents


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [{"feature": "../x"}, {"project": ""}])
async def test_invalid_thread_identity_sends_nothing(tmp_path: Path, changes) -> None:
    root = _fake_host(tmp_path)
    result = await _send_to_host(root, _feature_notice(**changes))
    assert result["outcome"] == "unconfigured"
    assert _calls(root) == [] and not notify_threads_path(root).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_facts", [
    {},
    {"cycle": None},
    {"cycle": 0},
    {"cycle": -1},
    {"cycle": True},
    {"cycle": "1"},
    {"cycle": 1.5},
])
async def test_missing_or_invalid_cycle_fails_closed_without_fallback(tmp_path: Path, bad_facts) -> None:
    root = _fake_host(tmp_path)
    stale = {"atlas/search": {"thread": "999", "starter": "5"}}
    notify_threads_path(root).write_text(json.dumps(stale), encoding="utf-8")

    # round=2 must never substitute for facts['cycle'].
    result = await _send_to_host(root, _feature_notice(round=2, facts=bad_facts))
    assert result["outcome"] == "unconfigured" and "cycle" in result["reason"]
    assert _calls(root) == []
    assert _threads(root) == stale


@pytest.mark.asyncio
async def test_muted_feature_notice_creates_no_thread(tmp_path: Path) -> None:
    root = _fake_host(tmp_path)
    assert (await _send_to_host(root, _feature_notice(phase="start")))["outcome"] == "muted"
    assert _calls(root) == [] and not notify_threads_path(root).exists()


@pytest.mark.asyncio
async def test_hung_host_call_is_killed_and_recorded_unknown(tmp_path: Path) -> None:
    root = _fake_host(tmp_path, notice=["hang"])
    notice = _feature_notice(feature="search", thread="")
    result = await deliver_notice(notice, root=root, python=sys.executable, timeout=2.0)
    assert result["outcome"] == "unknown"
    with pytest.raises(ProcessLookupError):
        os.kill(int((root / "pid").read_text()), 0)


@pytest.mark.asyncio
async def test_exhausted_delivery_budget_starts_no_host_call(tmp_path: Path, monkeypatch) -> None:
    root = _fake_host(tmp_path)
    monkeypatch.setattr(pf_notify, "NOTIFY_DELIVERY_BUDGET_SECS", 0.0)
    result = await _send_to_host(root, _feature_notice())
    assert result["outcome"] == "not_delivered"
    assert _calls(root) == []


def _event(*extra: str, node: str = "pr", status: str = "ready", notice_id: str = "atlas:pr:ready:1") -> list[str]:
    return ["event", "--project", "atlas", "--node", node, "--status", status, "--notice-id", notice_id, *extra]


def test_manager_event_delivers_once_to_the_main_channel(tmp_path: Path, capsys) -> None:
    root = _fake_host(tmp_path)
    argv = _event("--link", "https://example.test/pr/7", "--summary", "검토를 요청합니다.")
    assert pf_notify.main(argv, root=root) == 0
    assert json.loads(capsys.readouterr().out)["outcome"] == "delivered"
    assert pf_notify.main(argv, root=root) == 0
    assert json.loads(capsys.readouterr().out)["deduplicated"] is True

    (call,) = _calls(root)
    assert call["args"] == {"--operation": "productforge", "--channel": CHANNEL,
                            "--idempotency-key": "atlas:pr:ready:1"}
    assert call["stdin"].splitlines() == [
        "✅ atlas 명세 병합 요청 검토 대기 · 사람의 승인이 필요합니다",
        "└ 검토를 요청합니다.", "https://example.test/pr/7",
    ]
    assert not notify_threads_path(root).exists()
    intent, outcome = _read_outbox(root)
    assert intent["workflow_id"] == "manager" and outcome["outcome"] == "delivered"


@pytest.mark.parametrize("behaviour,code", [("unknown", 3), ("refused", 1)])
def test_manager_event_reports_failures_and_retries_with_the_same_id(tmp_path, capsys, behaviour, code) -> None:
    root = _fake_host(tmp_path, notice=[behaviour])
    argv = _event(node="park", status="parked", notice_id="atlas:park:D-3")
    assert pf_notify.main(argv, root=root) == code
    assert pf_notify.main(argv, root=root) == 0
    first, second = _calls(root)
    assert first == second and first["stdin"] == "⏸️ atlas 프로젝트 보류"


def test_manager_event_announces_an_implementation_pr(tmp_path: Path, capsys) -> None:
    root = _fake_host(tmp_path)
    argv = _event("--link", "https://example.test/pr/9", status="open", notice_id="atlas:pr:open:T1")
    assert pf_notify.main(argv, root=root) == 0
    assert _calls(root)[0]["stdin"] == "🔨 atlas 구현 병합 요청 생성·갱신\nhttps://example.test/pr/9"


def test_manager_event_without_route_is_unconfigured(tmp_path, capsys) -> None:
    assert pf_notify.main(_event(node="resume", status="resumed"), root=tmp_path) == 1
    assert json.loads(capsys.readouterr().out)["outcome"] == "unconfigured"


@pytest.mark.parametrize("argv", [
    _event(node="review"),
    _event(status=" "),
    _event(notice_id="thread-start:atlas:search"),
    _event(notice_id="두\n줄"),
    _event("--link", "javascript:alert(1)"),
    _event("--link", "https://example.test/a b"),
    ["event", "--project", "Atlas!", "--node", "pr", "--status", "draft", "--notice-id", "x"],
    ["event", "--project", "atlas", "--node", "pr", "--status", "draft"],
])
def test_manager_event_rejects_invalid_arguments_without_effects(tmp_path, capsys, argv) -> None:
    root = _fake_host(tmp_path)
    with pytest.raises(SystemExit) as exc:
        pf_notify.main(argv, root=root)
    assert exc.value.code == 2
    assert _calls(root) == [] and not outbox_path(root).exists()


# Slow fake Host: starter and thread calls sleep and log their start/end so overlaps show.
SLOW_HOST = """
import json, sys, time
from pathlib import Path
base = Path(BASE)
action = sys.argv[1]
args = dict(zip(sys.argv[2::2], sys.argv[3::2]))
sys.stdin.read()
if action == "thread":
    kind = "thread"
elif args["--idempotency-key"].startswith("thread-start:"):
    kind = "starter"
else:
    kind = "notice"
def log(event):
    with (base / "timeline.jsonl").open("a") as fh:
        fh.write(json.dumps({"kind": kind, "event": event, "key": args.get("--idempotency-key") or args.get("--name"),
                             "t": time.monotonic()}) + "\\n")
log("start")
if kind != "notice":
    time.sleep(0.15)
log("end")
receipt = {"success": True, "error": None, "status": 200, "retry_after": None}
if kind == "thread":
    receipt.update(thread_id="9" + args["--message"], existing=False)
else:
    receipt.update(message_id=str(sum(args["--idempotency-key"].encode())))
print(json.dumps(receipt))
"""


def _slow_host(root: Path) -> Path:
    root = _fake_host(root)
    script = SLOW_HOST.replace("BASE", repr(str(root)))
    (notify_runtime_dir(root) / "notify.py").write_text(script, encoding="utf-8")
    return root


def _timeline(root: Path) -> list[dict]:
    path = root / "timeline.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []


def _creation_spans(root: Path) -> list[tuple[float, float]]:
    """(start, end) of every starter/thread call, in start order."""
    open_calls: dict[tuple[str, str], float] = {}
    spans = []
    for row in _timeline(root):
        if row["kind"] == "notice":
            continue
        ident = (row["kind"], row["key"])
        if row["event"] == "start":
            open_calls[ident] = row["t"]
        else:
            spans.append((open_calls.pop(ident), row["t"]))
    return sorted(spans)


def _hold_thread_lock(root: Path) -> int:
    path = pf_notify.thread_lock_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def _lock_is_free(root: Path) -> bool:
    fd = os.open(pf_notify.thread_lock_path(root), os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False
    finally:
        os.close(fd)


def _numbered(feature: str, number: int, cycle: int = 1) -> NotifyInput:
    notice = _feature_notice(feature=feature, cycle=cycle)
    return dataclasses.replace(notice, notice_id=f"{notice.notice_id}-{number}")


@pytest.mark.asyncio
async def test_parallel_notices_of_one_feature_create_its_thread_once(tmp_path: Path) -> None:
    root = _slow_host(tmp_path)
    results = await asyncio.gather(*(_send_to_host(root, _numbered("search", n)) for n in range(8)))

    assert [r["outcome"] for r in results] == ["delivered"] * 8
    kinds = [row["kind"] for row in _timeline(root) if row["event"] == "start"]
    assert kinds.count("starter") == 1 and kinds.count("thread") == 1 and kinds.count("notice") == 8
    thread = _threads(root)["atlas/1/search"]["thread"]
    assert {r["channel"] for r in results} == {thread}
    assert len(_creation_spans(root)) == 2
    assert [e["notice_id"] for e in _read_outbox(root) if e["kind"] == "intent"
            and e["notice_id"].startswith("thread-")] == ["thread-start:atlas:1:search", "thread-create:atlas:1:search"]

    c2_results = await asyncio.gather(*(_send_to_host(root, _numbered("search", n, cycle=2)) for n in range(4)))
    assert [r["outcome"] for r in c2_results] == ["delivered"] * 4
    c2_thread = _threads(root)["atlas/2/search"]["thread"]
    assert c2_thread != thread and {r["channel"] for r in c2_results} == {c2_thread}
    kinds = [row["kind"] for row in _timeline(root) if row["event"] == "start"]
    assert kinds.count("starter") == 2 and kinds.count("thread") == 2 and kinds.count("notice") == 12
    assert _lock_is_free(root)
    assert stat.S_IMODE(pf_notify.thread_lock_path(root).stat().st_mode) == 0o600


@pytest.mark.asyncio
async def test_parallel_first_notices_of_different_features_create_threads_one_at_a_time(tmp_path: Path) -> None:
    root = _slow_host(tmp_path)
    features = [f"feat{n}" for n in range(4)]
    results = await asyncio.gather(*(_send_to_host(root, _numbered(f, 0)) for f in features))

    assert [r["outcome"] for r in results] == ["delivered"] * 4
    assert set(_threads(root)) == {f"atlas/1/{f}" for f in features}
    assert len({entry["thread"] for entry in _threads(root).values()}) == 4
    spans = _creation_spans(root)
    assert len(spans) == 8
    assert all(prev_end <= start for (_, prev_end), (start, _) in zip(spans, spans[1:]))
    assert [(e["kind"], e["outcome"]) for e in _read_outbox(root) if e["notice_id"].startswith("thread-create:")
            and e["kind"] == "outcome"] == [("outcome", "created")] * 4
    assert _lock_is_free(root)


@pytest.mark.asyncio
async def test_thread_lock_wait_respects_the_delivery_budget(tmp_path: Path, monkeypatch) -> None:
    root = _slow_host(tmp_path)
    monkeypatch.setattr(pf_notify, "NOTIFY_DELIVERY_BUDGET_SECS", 5.5)
    holder = _hold_thread_lock(root)
    try:
        loop = asyncio.get_running_loop()
        started = loop.time()
        result = await _send_to_host(root, _feature_notice())
        waited = loop.time() - started
    finally:
        os.close(holder)

    assert result["outcome"] == "not_delivered" and "busy" in result["reason"]
    assert 0.3 <= waited < 3.0
    assert _timeline(root) == [] and not notify_threads_path(root).exists()
    assert [(e["kind"], e["notice_id"]) for e in _read_outbox(root) if e["kind"] == "outcome"] == [
        ("outcome", _feature_notice().notice_id)]

    # The retry after the lock is free sends the starter, thread and notice once each.
    monkeypatch.undo()
    retry = await _send_to_host(root, _feature_notice())
    assert retry["outcome"] == "delivered"
    assert [r["kind"] for r in _timeline(root) if r["event"] == "start"] == ["starter", "thread", "notice"]


@pytest.mark.asyncio
async def test_waiter_reuses_the_thread_created_while_it_waited(tmp_path: Path) -> None:
    root = _slow_host(tmp_path)
    holder = _hold_thread_lock(root)
    pending = asyncio.ensure_future(_send_to_host(root, _feature_notice()))
    await asyncio.sleep(0.3)
    assert not pending.done() and _timeline(root) == []
    # Another process finishes creating the thread, then releases the lock.
    notify_threads_path(root).write_text(json.dumps({"atlas/1/search": {"thread": "777", "starter": "5"}}), encoding="utf-8")
    os.close(holder)
    result = await pending

    assert result["outcome"] == "delivered" and result["channel"] == "777"
    assert [r["kind"] for r in _timeline(root) if r["event"] == "start"] == ["notice"]


@pytest.mark.asyncio
async def test_thread_lock_is_released_after_a_failed_creation(tmp_path: Path) -> None:
    root = _fake_host(tmp_path, thread=["refused"])
    result = await _send_to_host(root, _feature_notice())
    assert result["outcome"] == "not_delivered"
    assert _lock_is_free(root)


@pytest.mark.asyncio
async def test_unusable_thread_lock_path_sends_nothing(tmp_path: Path) -> None:
    root = _fake_host(tmp_path)
    pf_notify.thread_lock_path(root).mkdir()
    result = await _send_to_host(root, _feature_notice())
    assert result["outcome"] == "not_delivered" and "lock unavailable" in result["reason"]
    assert _calls(root) == []
