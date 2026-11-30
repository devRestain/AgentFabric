"""Tests for ProductForge notice outbox, unconfigured handling, and idempotency."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from productforge.config import notify_route_path, notify_runtime_dir, outbox_path
from productforge.models import NotifyInput
from productforge.notify import format_notice_text, deliver_notice


def _read_outbox(root: Path) -> list[dict]:
    path = outbox_path(root)
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.mark.asyncio
async def test_notify_missing_route_records_unconfigured_without_failing(tmp_path: Path) -> None:
    notice = NotifyInput(
        notice_id="wf-1:draft:1:end",
        workflow_id="wf-1",
        project="demo",
        node="draft",
        round=1,
        phase="end",
    )
    res = await deliver_notice(notice, root=tmp_path)
    assert res["outcome"] == "unconfigured"
    assert res["notice_id"] == "wf-1:draft:1:end"

    entries = _read_outbox(tmp_path)
    assert [e["kind"] for e in entries] == ["intent", "outcome"]
    assert entries[0]["notice_id"] == "wf-1:draft:1:end"
    assert entries[0]["text"] == format_notice_text(notice)
    assert entries[0]["summary"] == ""
    assert entries[1]["outcome"] == "unconfigured"


@pytest.mark.asyncio
async def test_notify_missing_runtime_records_unconfigured_without_failing(tmp_path: Path) -> None:
    route = notify_route_path(tmp_path)
    route.parent.mkdir(parents=True)
    route.write_text(json.dumps({"channel": "1234567890"}), encoding="utf-8")

    notice = NotifyInput(
        notice_id="wf-2:draft:1:end",
        workflow_id="wf-2",
        project="demo",
        node="draft",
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
        notice_id="wf-3:review:1:end",
        workflow_id="wf-3",
        project="demo",
        node="review",
        round=1,
        phase="end",
        status="ready",
        verdict="pass",
        detail="Spec passed round review.",
        task="core",
        facts={"open_high_issues": 0, "round": 1, "budget": 2, "step": 4, "steps": 4, "elapsed_min": 5},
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
        "wf-3:review:1:end",
    ]
    assert invocations[0]["stdin"] == "🧐 demo/core 라운드 1 검토 결과: 통과\n▰▰▰▰ 라운드 1/2 · 4/4단계 · 5분 경과\n└ 명세가 검토를 통과했습니다."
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
        notice_id="wf-4:revise:1:end",
        workflow_id="wf-4",
        node="revise",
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
        notice_id="wf-4:draft:1:end",
        workflow_id="wf-4",
        node="draft",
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
    notice = NotifyInput(notice_id="wf-m:draft:1:start", workflow_id="wf-m", project="demo",
                         task="core", node="draft", round=1, phase="start")
    res = await deliver_notice(notice, root=tmp_path, python="/nonexistent/python")
    assert res["outcome"] == "muted"
    entries = _read_outbox(tmp_path)
    assert [e["kind"] for e in entries] == ["intent", "outcome"]
    assert entries[0]["text"] is None and entries[1]["outcome"] == "muted"
