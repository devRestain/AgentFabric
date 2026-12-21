"""Standalone notice outbox and Host Discord notify delivery for ProductForge.

Manager notices that no workflow emits (spec PR, park, resume) use the same path:
`python -m productforge.notify event --project <p> --node pr|park|resume --status <s>
--notice-id <stable id> [--link <url>] [--summary <ko text>]`. It prints the outcome
record and exits 0 (delivered or muted), 1 (not delivered or unconfigured),
2 (usage) or 3 (unknown outcome; rerun with the same notice id).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import fcntl
import json
import logging
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from typing import Any

from operationkit import notify as ok_notify
from temporalio import activity

from productforge.config import (
    PROJECT_ID_RE,
    notify_route_path,
    notify_runtime_dir,
    notify_threads_path,
    outbox_path,
    state_root,
    validate_project_id,
)
from productforge.models import OPERATION_ID, NotifyInput
from productforge.notice_templates import (
    is_muted,
    render,
    render_thread_name,
    render_thread_starter,
)

logger = logging.getLogger("productforge.notify")

NOTIFY_SUBPROCESS_TIMEOUT_SECS = 20.0
# All Host calls of one delivery share this budget so a first feature notice (starter,
# thread, notice) still returns inside the workflow's 30 s Activity timeout.
NOTIFY_DELIVERY_BUDGET_SECS = 25.0
NOTIFY_MIN_CALL_SECS = 1.0
# Thread creation is serialized host-wide. A waiter stops waiting for the lock while this much
# of the delivery budget remains, so a lock it finally wins can still run the starter and thread
# calls; it then sends nothing and reports not_delivered (the Activity retry reuses the same ids).
NOTIFY_LOCK_RESERVE_SECS = 5.0
NOTIFY_LOCK_POLL_SECS = 0.05
THREAD_LOCK_NAME = "notify-threads.lock"
MANAGER_NODES = ("pr", "park", "resume")
MANAGER_WORKFLOW_ID = "manager"
# Outbox identities owned by feature thread creation and the Experience sender.
RESERVED_NOTICE_PREFIXES = ("thread-start:", "thread-create:", "experience.")
EVENT_EXIT_CODES = {"delivered": 0, "muted": 0, "not_delivered": 1, "unconfigured": 1, "unknown": 3}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _activity_attempt() -> int:
    return activity.info().attempt if activity.in_activity() else 1


def _append_outbox(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def _find_delivered_outcome(path: Path, notice_id: str, *, deadline: float | None = None) -> dict[str, Any] | None:
    """Scan outbox.jsonl for a prior delivered outcome with the exact notice_id."""
    if not path.is_file():
        return None
    try:
        with path.open(encoding="utf-8") as lines:
            for line in lines:
                if deadline is not None and monotonic() >= deadline:
                    break
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if (isinstance(rec, dict) and rec.get("kind") == "outcome"
                        and rec.get("notice_id") == notice_id and rec.get("outcome") == "delivered"):
                    return rec
    except OSError:
        pass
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


async def _run_host(argv: list[str], data: bytes, deadline: float, timeout: float) -> tuple[int, bytes, bytes]:
    """Run Host notify.py once within the delivery deadline; never leaves it running."""
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(
            proc.communicate(input=data),
            timeout=min(timeout, deadline - asyncio.get_running_loop().time()),
        )
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
    return proc.returncode if proc.returncode is not None else -1, stdout_b, stderr_b


def _has_time(deadline: float) -> bool:
    return deadline - asyncio.get_running_loop().time() >= NOTIFY_MIN_CALL_SECS


def _stderr_note(stderr_b: bytes) -> str:
    return stderr_b.decode("utf-8", errors="replace").strip()[:240]


async def _send(argv: list[str], text: str, deadline: float, timeout: float) -> dict[str, Any]:
    """One Host `send`; return the outcome fields of its outbox record."""
    if not _has_time(deadline):
        return {"outcome": "not_delivered", "error": "delivery time budget exhausted", "message_id": None}
    try:
        rc, stdout_b, stderr_b = await _run_host(argv, text.encode("utf-8"), deadline, timeout)
    except (OSError, TimeoutError) as exc:
        return {"outcome": "unknown", "error": str(exc)[:240] or type(exc).__name__, "message_id": None}
    classified = ok_notify.classify(rc, stdout_b)
    receipt = _parse_receipt_fields(stdout_b)
    stderr_note = _stderr_note(stderr_b)
    return {
        "outcome": classified,
        "returncode": rc,
        "message_id": receipt.get("message_id"),
        "http_status": receipt.get("http_status"),
        "error": receipt.get("error") or (stderr_note if classified != "delivered" and stderr_note else None),
        "retry_after": receipt.get("retry_after"),
    }


async def _create_thread(argv: list[str], deadline: float, timeout: float) -> dict[str, Any]:
    """One Host `thread`; outcome is created, existing, not_created or unknown."""
    if not _has_time(deadline):
        return {"outcome": "not_created", "error": "delivery time budget exhausted", "thread_id": None}
    try:
        rc, stdout_b, stderr_b = await _run_host(argv, b"", deadline, timeout)
    except (OSError, TimeoutError) as exc:
        return {"outcome": "unknown", "error": str(exc)[:240] or type(exc).__name__, "thread_id": None}
    classified, thread_id = ok_notify.classify_thread(rc, stdout_b)
    receipt = _parse_receipt_fields(stdout_b)
    return {
        "outcome": classified,
        "returncode": rc,
        "thread_id": thread_id,
        "http_status": receipt.get("http_status"),
        "error": receipt.get("error") or (None if thread_id else _stderr_note(stderr_b) or None),
        "retry_after": receipt.get("retry_after"),
    }


def _load_threads(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Read notify-threads.json -> (mapping, error_reason); a missing file is empty."""
    if path.is_symlink():
        return None, "notify thread map is a symlink"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError) as exc:
        return None, f"invalid notify thread map: {exc}"
    if not isinstance(data, dict):
        return None, "notify thread map must be a JSON object"
    return data, None


def _mapped_thread(threads: dict[str, Any], key: str) -> tuple[str | None, str | None]:
    if key not in threads:
        return None, None
    entry = threads[key]
    thread_id = entry.get("thread") if isinstance(entry, dict) else None
    if not isinstance(thread_id, str) or not ok_notify.CHANNEL_ID_RE.fullmatch(thread_id):
        return None, f"notify thread map entry {key} lacks a numeric 'thread'"
    return thread_id, None


def _write_private_json(path: Path, data: dict[str, Any]) -> None:
    """Atomically replace path with a 0600 JSON file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            os.fchmod(fh.fileno(), 0o600)
            fh.write(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp_name, path)
    finally:
        Path(temp_name).unlink(missing_ok=True)


class _ThreadLockUnavailable(Exception):
    """The host-wide thread creation lock could not be taken; nothing was sent."""


def thread_lock_path(root: Path | None = None) -> Path:
    """Return States/Operations/productforge/notify-threads.lock."""
    return state_root(root) / THREAD_LOCK_NAME


async def _acquire_thread_lock(path: Path, deadline: float) -> int:
    """Take the exclusive host-wide thread lock without blocking the event loop.

    Returns the open file descriptor that holds the flock; closing it releases the lock,
    also when the process dies. Raises _ThreadLockUnavailable when the lock stays held until
    the delivery budget (minus the reserve for the work that follows) is used up.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as exc:
        raise _ThreadLockUnavailable(f"feature thread lock unavailable: {exc}"[:240]) from exc
    try:
        loop = asyncio.get_running_loop()
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except BlockingIOError:
                pass
            except OSError as exc:
                raise _ThreadLockUnavailable(f"feature thread lock unavailable: {exc}"[:240]) from exc
            remaining = deadline - loop.time() - NOTIFY_LOCK_RESERVE_SECS
            if remaining <= 0:
                raise _ThreadLockUnavailable("feature thread creation is busy; delivery time budget exhausted")
            await asyncio.sleep(min(NOTIFY_LOCK_POLL_SECS, remaining))
    except BaseException:
        os.close(fd)
        raise


async def _feature_thread(
    notice: NotifyInput,
    *,
    root: Path | None,
    channel: str,
    python: str,
    deadline: float,
    timeout: float,
    attempt: int,
) -> tuple[str | None, str, str]:
    """Resolve the (project, cycle, feature) thread, creating it once.

    Returns (thread_id, "", "") or (None, notice outcome, reason). Each call makes at
    most one starter send and one thread request. A later call reconciles through the
    same stable identities: a delivered starter is read back from the outbox, an
    unconfirmed one is sent again with the same idempotency key, and the Host returns
    the existing thread of an already threaded message.
    """
    feature = notice.thread
    try:
        project = validate_project_id(notice.project)
    except ValueError as exc:
        return None, "unconfigured", str(exc)
    if not isinstance(feature, str) or not PROJECT_ID_RE.fullmatch(feature):
        return None, "unconfigured", f"invalid feature id for thread routing: {feature!r}"
    cycle = notice.facts.get("cycle") if isinstance(notice.facts, dict) else None
    if type(cycle) is not int or cycle < 1:
        return None, "unconfigured", f"invalid cycle for thread routing: {cycle!r}"

    key = f"{project}/{cycle}/{feature}"
    threads_file = notify_threads_path(root)
    threads, error = _load_threads(threads_file)
    if threads is not None:
        thread_id, error = _mapped_thread(threads, key)
        if thread_id is not None:
            return thread_id, "", ""
    if error is not None:
        return None, "unconfigured", error

    # Only one thread creation runs host-wide (all workflows, the Manager CLI). Waiters
    # re-read the map under the lock, so a feature whose thread appeared meanwhile is reused.
    try:
        lock_fd = await _acquire_thread_lock(thread_lock_path(root), deadline)
    except _ThreadLockUnavailable as exc:
        return None, "not_delivered", str(exc)
    try:
        return await _create_feature_thread(
            notice, project=project, cycle=cycle, feature=feature, key=key, root=root, channel=channel,
            python=python, deadline=deadline, timeout=timeout, attempt=attempt,
        )
    finally:
        os.close(lock_fd)


async def _create_feature_thread(
    notice: NotifyInput,
    *,
    project: str,
    cycle: int,
    feature: str,
    key: str,
    root: Path | None,
    channel: str,
    python: str,
    deadline: float,
    timeout: float,
    attempt: int,
) -> tuple[str | None, str, str]:
    """Create the (project, cycle, feature) thread while holding the host-wide thread lock."""
    threads_file = notify_threads_path(root)
    threads, error = _load_threads(threads_file)
    if threads is not None:
        thread_id, error = _mapped_thread(threads, key)
        if thread_id is not None:
            return thread_id, "", ""
    if error is not None:
        return None, "unconfigured", error

    outbox = outbox_path(root)
    runtime_dir = notify_runtime_dir(root)

    def record(kind: str, op_id: str, **fields: Any) -> None:
        _append_outbox(outbox, {
            "kind": kind,
            "notice_id": op_id,
            "workflow_id": notice.workflow_id,
            "project": project,
            "cycle": cycle,
            "thread": feature,
            "channel": channel,
            **fields,
            "attempt": attempt,
            "ts": _utc_now(),
        })

    starter_id = f"thread-start:{project}:{cycle}:{feature}"
    prior = _find_delivered_outcome(outbox, starter_id)
    if prior is not None and prior.get("channel") == channel and isinstance(prior.get("message_id"), str) and prior.get("message_id"):
        message_id = prior["message_id"]
    else:
        text = render_thread_starter(project, cycle, feature)
        try:
            argv = ok_notify.notice_argv(
                runtime_dir=runtime_dir, operation=OPERATION_ID, channel=channel,
                key=starter_id, python=python,
            )
        except ValueError as exc:
            return None, "unconfigured", str(exc)
        record("intent", starter_id, text=text)
        sent = await _send(argv, text, deadline, timeout)
        record("outcome", starter_id, **sent)
        if sent["outcome"] != "delivered":
            return None, "not_delivered", f"feature thread starter outcome: {sent['outcome']}"
        message_id = sent["message_id"]

    create_id = f"thread-create:{project}:{cycle}:{feature}"
    name = render_thread_name(project, cycle, feature)
    try:
        argv = ok_notify.thread_argv(
            runtime_dir, OPERATION_ID, channel, message_id, name, python=python,
        )
    except ValueError as exc:
        return None, "unconfigured", str(exc)
    record("intent", create_id, message_id=message_id, name=name)
    created = await _create_thread(argv, deadline, timeout)
    record("outcome", create_id, message_id=message_id, **created)
    thread_id = created["thread_id"]
    if thread_id is None:
        return None, "not_delivered", f"feature thread creation outcome: {created['outcome']}"

    # Re-read and replace under the lock, so features created by other processes keep their entries.
    threads, error = _load_threads(threads_file)
    if threads is None:
        return None, "unconfigured", str(error)
    threads[key] = {"thread": thread_id, "starter": message_id}
    try:
        _write_private_json(threads_file, threads)
    except OSError as exc:
        return None, "not_delivered", f"feature thread map not persisted: {exc}"[:240]
    return thread_id, "", ""


async def deliver_notice(
    notice: NotifyInput,
    *,
    root: Path | None = None,
    python: str = sys.executable,
    timeout: float = NOTIFY_SUBPROCESS_TIMEOUT_SECS,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Append intent and outcome to outbox.jsonl and deliver via Host notify.py.

    A notice with `thread` set goes to that (project, cycle, feature) Discord thread,
    which is created on first use; it never falls back to the main channel. A missing route
    file or Host notify runtime records `unconfigured` and never raises. A previously
    delivered notice_id is deduplicated without resending. An optional absolute
    monotonic deadline can shorten the default delivery budget for all Host calls.
    """
    attempt = _activity_attempt()
    budget = NOTIFY_DELIVERY_BUDGET_SECS
    if deadline is not None:
        budget = min(budget, deadline - monotonic())
    host_deadline = asyncio.get_running_loop().time() + budget
    outbox = outbox_path(root)
    route_file = notify_route_path(root)
    runtime_dir = notify_runtime_dir(root)

    # Idempotent reconciliation: skip resend if this notice_id is already delivered.
    existing = _find_delivered_outcome(outbox, notice.notice_id, deadline=deadline)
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

    if deadline is not None and not _has_time(host_deadline):
        return {"notice_id": notice.notice_id, "workflow_id": notice.workflow_id, "outcome": "not_delivered",
                "reason": "delivery time budget exhausted", "message_id": None, "attempt": attempt}

    muted = is_muted(notice)
    rendered = None if muted else format_notice_text(notice)
    intent_record: dict[str, Any] = {
        "kind": "intent",
        "notice_id": notice.notice_id,
        "workflow_id": notice.workflow_id,
        "project": notice.project,
        "task": notice.task,
        "thread": notice.thread,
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

    def finish(**fields: Any) -> dict[str, Any]:
        outcome_record: dict[str, Any] = {
            "kind": "outcome",
            "notice_id": notice.notice_id,
            "workflow_id": notice.workflow_id,
            "message_id": None,
            **fields,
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

    if muted:
        return finish(outcome="muted", reason="event listed under muted in the notice templates")

    channel, route_err = _load_route_channel(route_file)
    notify_script = runtime_dir / "notify.py"
    if route_err is not None or notify_script.is_symlink() or not notify_script.is_file():
        return finish(outcome="unconfigured", reason=route_err or f"notify runtime missing: {notify_script}")

    target = channel
    if notice.thread:
        target, outcome, reason = await _feature_thread(
            notice, root=root, channel=channel, python=python,
            deadline=host_deadline, timeout=timeout, attempt=attempt,
        )
        if target is None:
            return finish(outcome=outcome, reason=reason)

    try:
        argv = ok_notify.notice_argv(
            runtime_dir=runtime_dir,
            operation=OPERATION_ID,
            channel=target,
            key=notice.notice_id,
            python=python,
        )
    except ValueError as exc:
        return finish(outcome="unconfigured", reason=str(exc))

    return finish(channel=target, **await _send(argv, rendered, host_deadline, timeout))


@activity.defn(name="notify")
async def notify_activity(notice: NotifyInput) -> dict[str, Any]:
    """Temporal Activity entrypoint for recording and delivering notices."""
    return await deliver_notice(notice)


def _single_line(value: str) -> str:
    if not value.strip() or not value.isprintable():
        raise argparse.ArgumentTypeError("must be non-empty single-line text")
    return value


def _notice_id(value: str) -> str:
    _single_line(value)
    if value.startswith(RESERVED_NOTICE_PREFIXES):
        raise argparse.ArgumentTypeError(f"must not start with {' or '.join(RESERVED_NOTICE_PREFIXES)}")
    return value


def _project(value: str) -> str:
    try:
        return validate_project_id(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _link(value: str) -> str:
    if not value.startswith(("https://", "http://")) or not value.isprintable() or " " in value:
        raise argparse.ArgumentTypeError("must be an http(s) URL without spaces")
    return value


def main(argv: list[str] | None = None, *, root: Path | None = None) -> int:
    """Record and deliver one main-channel Manager notice."""
    parser = argparse.ArgumentParser(prog="python -m productforge.notify", description=main.__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    event = commands.add_parser("event", help=main.__doc__)
    event.add_argument("--project", required=True, type=_project)
    event.add_argument("--node", required=True, choices=MANAGER_NODES)
    event.add_argument("--status", required=True, type=_single_line)
    event.add_argument("--notice-id", required=True, type=_notice_id, help="stable id; reuse it to retry")
    event.add_argument("--link", type=_link)
    event.add_argument("--summary", default="", help="short Korean text")
    args = parser.parse_args(argv)
    notice = NotifyInput(
        notice_id=args.notice_id,
        workflow_id=MANAGER_WORKFLOW_ID,
        project=args.project,
        node=args.node,
        round=0,
        phase="end",
        status=args.status,
        links=[args.link] if args.link else [],
        summary=args.summary,
    )
    result = asyncio.run(deliver_notice(notice, root=root))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return EVENT_EXIT_CODES.get(result["outcome"], 3)


if __name__ == "__main__":
    raise SystemExit(main())
