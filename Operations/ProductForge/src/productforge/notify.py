"""Standalone notice outbox and Host Discord notify delivery for ProductForge."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from operationkit import notify as ok_notify
from temporalio import activity

from productforge.config import (
    notify_route_path,
    notify_runtime_dir,
    outbox_path,
)
from productforge.models import OPERATION_ID, NotifyInput
from productforge.notice_templates import is_muted, render

logger = logging.getLogger("productforge.notify")

NOTIFY_SUBPROCESS_TIMEOUT_SECS = 20.0


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _activity_attempt() -> int:
    return activity.info().attempt if activity.in_activity() else 1


def _append_outbox(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def _find_delivered_outcome(path: Path, notice_id: str) -> dict[str, Any] | None:
    """Scan outbox.jsonl for a prior delivered outcome with the exact notice_id."""
    if not path.is_file():
        return None
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if (
            isinstance(rec, dict)
            and rec.get("kind") == "outcome"
            and rec.get("notice_id") == notice_id
            and rec.get("outcome") == "delivered"
        ):
            return rec
    return None


def _load_route_channel(route_file: Path) -> tuple[str | None, str | None]:
    """Read States/Operations/productforge/notify.json -> (channel, error_reason)."""
    if route_file.is_symlink():
        return None, "notify route file is a symlink"
    if not route_file.is_file():
        return None, f"notify route missing: {route_file}"
    try:
        data = json.loads(route_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"invalid notify route file: {exc}"
    if not isinstance(data, dict):
        return None, "notify route file must be a JSON object"
    channel = data.get("channel")
    if not isinstance(channel, str) or not ok_notify.CHANNEL_ID_RE.fullmatch(channel):
        return None, "notify route missing valid numeric 'channel'"
    return channel, None


def format_notice_text(notice: NotifyInput) -> str:
    """Render a bounded Korean template with the node’s Korean summary."""
    return render(notice)


def _parse_receipt_fields(stdout: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(stdout.decode("utf-8", errors="replace").strip())
    except ValueError:
        return {}
    if not isinstance(payload, dict):
        return {}
    return {
        "message_id": payload.get("message_id")
        if isinstance(payload.get("message_id"), str)
        else None,
        "http_status": payload.get("status")
        if isinstance(payload.get("status"), int) and not isinstance(payload.get("status"), bool)
        else None,
        "error": payload.get("error") if isinstance(payload.get("error"), str) else None,
        "retry_after": payload.get("retry_after")
        if isinstance(payload.get("retry_after"), (int, float))
        and not isinstance(payload.get("retry_after"), bool)
        else None,
    }


async def deliver_notice(
    notice: NotifyInput,
    *,
    root: Path | None = None,
    python: str = sys.executable,
    timeout: float = NOTIFY_SUBPROCESS_TIMEOUT_SECS,
) -> dict[str, Any]:
    """Append intent and outcome to outbox.jsonl and deliver via Host notify.py.

    A missing route file or Host notify runtime records `unconfigured` and never
    raises. A previously delivered notice_id is deduplicated without resending.
    """
    attempt = _activity_attempt()
    outbox = outbox_path(root)
    route_file = notify_route_path(root)
    runtime_dir = notify_runtime_dir(root)

    # Idempotent reconciliation: skip resend if this notice_id is already delivered.
    existing = _find_delivered_outcome(outbox, notice.notice_id)
    if existing is not None:
        logger.info("notify already delivered notice_id=%s", notice.notice_id)
        return {
            "notice_id": notice.notice_id,
            "workflow_id": notice.workflow_id,
            "outcome": "delivered",
            "deduplicated": True,
            "message_id": existing.get("message_id"),
            "attempt": attempt,
        }

    muted = is_muted(notice)
    rendered = None if muted else format_notice_text(notice)
    intent_record: dict[str, Any] = {
        "kind": "intent",
        "notice_id": notice.notice_id,
        "workflow_id": notice.workflow_id,
        "project": notice.project,
        "task": notice.task,
        "facts": notice.facts,
        "node": notice.node,
        "round": notice.round,
        "phase": notice.phase,
        "status": notice.status,
        "verdict": notice.verdict,
        "detail": notice.detail,
        "summary": notice.summary,
        "text": rendered,
        "attempt": attempt,
        "ts": _utc_now(),
    }
    _append_outbox(outbox, intent_record)

    if muted:
        muted_record: dict[str, Any] = {
            "kind": "outcome",
            "notice_id": notice.notice_id,
            "workflow_id": notice.workflow_id,
            "outcome": "muted",
            "reason": "event listed under muted in the notice templates",
            "message_id": None,
            "attempt": attempt,
            "ts": _utc_now(),
        }
        _append_outbox(outbox, muted_record)
        return muted_record

    channel, route_err = _load_route_channel(route_file)
    notify_script = runtime_dir / "notify.py"
    if route_err is not None or notify_script.is_symlink() or not notify_script.is_file():
        reason = route_err or f"notify runtime missing: {notify_script}"
        outcome_record: dict[str, Any] = {
            "kind": "outcome",
            "notice_id": notice.notice_id,
            "workflow_id": notice.workflow_id,
            "outcome": "unconfigured",
            "reason": reason,
            "message_id": None,
            "attempt": attempt,
            "ts": _utc_now(),
        }
        _append_outbox(outbox, outcome_record)
        logger.info("notify unconfigured notice_id=%s reason=%s", notice.notice_id, reason)
        return outcome_record

    try:
        argv = ok_notify.notice_argv(
            runtime_dir=runtime_dir,
            operation=OPERATION_ID,
            channel=channel,
            key=notice.notice_id,
            python=python,
        )
    except ValueError as exc:
        outcome_record = {
            "kind": "outcome",
            "notice_id": notice.notice_id,
            "workflow_id": notice.workflow_id,
            "outcome": "unconfigured",
            "reason": str(exc),
            "message_id": None,
            "attempt": attempt,
            "ts": _utc_now(),
        }
        _append_outbox(outbox, outcome_record)
        return outcome_record

    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_b, stderr_b = await asyncio.wait_for(
            proc.communicate(input=rendered.encode("utf-8")),
            timeout=timeout,
        )
        rc = proc.returncode if proc.returncode is not None else -1
        classified = ok_notify.classify(rc, stdout_b)
        receipt = _parse_receipt_fields(stdout_b)
        stderr_note = stderr_b.decode("utf-8", errors="replace").strip()[:240]
        outcome_record = {
            "kind": "outcome",
            "notice_id": notice.notice_id,
            "workflow_id": notice.workflow_id,
            "outcome": classified,
            "returncode": rc,
            "message_id": receipt.get("message_id"),
            "http_status": receipt.get("http_status"),
            "error": receipt.get("error") or (stderr_note if classified != "delivered" and stderr_note else None),
            "retry_after": receipt.get("retry_after"),
            "attempt": attempt,
            "ts": _utc_now(),
        }
    except (OSError, TimeoutError) as exc:
        outcome_record = {
            "kind": "outcome",
            "notice_id": notice.notice_id,
            "workflow_id": notice.workflow_id,
            "outcome": "unknown",
            "error": str(exc)[:240],
            "message_id": None,
            "attempt": attempt,
            "ts": _utc_now(),
        }

    _append_outbox(outbox, outcome_record)
    logger.info(
        "notify completed notice_id=%s outcome=%s attempt=%d",
        notice.notice_id,
        outcome_record["outcome"],
        attempt,
    )
    return outcome_record


@activity.defn(name="notify")
async def notify_activity(notice: NotifyInput) -> dict[str, Any]:
    """Temporal Activity entrypoint for recording and delivering notices."""
    return await deliver_notice(notice)
