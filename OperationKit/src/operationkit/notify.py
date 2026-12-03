"""Pure helpers for the Host Discord notify transport; no subprocess, network, or state."""

from __future__ import annotations

import json
import math
import os
import re
import sys
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

MAX_MESSAGE_CHARS = 2000
MAX_THREAD_NAME_CHARS = 100
TRUNCATION_MARKER = "\n...[truncated]"
OPERATION_ID_RE = re.compile(r"\A[a-z][a-z0-9]*(-[a-z0-9]+)*\Z")
CHANNEL_ID_RE = re.compile(r"\A[0-9]+\Z")
THREAD_AUTO_ARCHIVE_DURATIONS = frozenset({60, 1440, 4320, 10080})
RECEIPT_KEYS = frozenset({"success", "error", "status", "message_id", "retry_after"})
THREAD_RECEIPT_KEYS = frozenset({"success", "error", "status", "thread_id", "existing", "retry_after"})

Outcome = Literal["delivered", "not_delivered", "unknown"]
ThreadOutcome = tuple[Literal["created", "existing", "not_created", "unknown"], str | None]


def _reject_control_chars(value: str, label: str) -> None:
    if any(ch in value for ch in "\x00\r\n"):
        raise ValueError(f"{label} must not contain control characters")


def _reject_any_control_chars(value: str, label: str) -> None:
    if any(unicodedata.category(ch) == "Cc" for ch in value):
        raise ValueError(f"{label} must not contain control characters")


def render_notice(notice: Mapping[str, Any], *, max_length: int = MAX_MESSAGE_CHARS) -> str:
    """Render title, lines, and links to plain text bounded to <=2000 chars with truncation marked."""
    if not isinstance(notice, Mapping):
        raise ValueError("notice must be a mapping")
    if type(max_length) is not int or max_length < len(TRUNCATION_MARKER):
        raise ValueError(f"max_length must be an integer of at least {len(TRUNCATION_MARKER)}")

    parts: list[str] = []
    title = notice.get("title")
    if title is not None:
        text = str(title)
        if text:
            parts.append(text)
    for field in ("lines", "links"):
        values = notice.get(field)
        if values is None:
            continue
        if isinstance(values, (str, bytes, bytearray)) or not isinstance(values, Sequence):
            raise ValueError(f"notice {field} must be a sequence")
        for item in values:
            if item is not None:
                text = str(item)
                if text:
                    parts.append(text)

    rendered = "\n".join(parts)
    if len(rendered) <= max_length:
        return rendered
    cutoff = max_length - len(TRUNCATION_MARKER)
    prefix = rendered[:cutoff].rstrip("\n")
    if not prefix:
        return TRUNCATION_MARKER.lstrip("\n")
    return prefix + TRUNCATION_MARKER


def _validate_argv_target(
    runtime_dir: str | os.PathLike[str],
    operation: str,
    channel: str,
    python: str,
) -> str:
    try:
        runtime_raw = os.fspath(runtime_dir)
    except TypeError as error:
        raise ValueError("runtime_dir must be a path") from error
    if not isinstance(runtime_raw, str) or not runtime_raw.strip():
        raise ValueError("runtime_dir must be a non-empty path string")
    _reject_control_chars(runtime_raw, "runtime_dir")

    if not isinstance(operation, str) or not OPERATION_ID_RE.fullmatch(operation):
        raise ValueError("operation must match ^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
    if not isinstance(channel, str) or not CHANNEL_ID_RE.fullmatch(channel):
        raise ValueError("channel must be a numeric Discord channel or thread id")
    if not isinstance(python, str) or not python.strip():
        raise ValueError("python must be a non-empty executable path")
    _reject_control_chars(python, "python")
    return str(Path(runtime_raw) / "notify.py")


def notice_argv(
    runtime_dir: str | os.PathLike[str],
    operation: str,
    channel: str,
    key: str | None = None,
    *,
    python: str = sys.executable,
) -> list[str]:
    """Build the argv to invoke Host's materialized Runtimes/Notify-runtime/notify.py."""
    script_path = _validate_argv_target(runtime_dir, operation, channel, python)
    if key is not None:
        if not isinstance(key, str) or not key.strip():
            raise ValueError("idempotency key must be a non-empty string when provided")
        _reject_control_chars(key, "idempotency key")

    argv = [
        python,
        "-B",
        script_path,
        "send",
        "--operation",
        operation,
        "--channel",
        channel,
    ]
    if key is not None:
        argv.extend(["--idempotency-key", key])
    return argv


def thread_argv(
    runtime_dir: str | os.PathLike[str],
    operation: str,
    channel: str,
    message: str,
    name: str,
    auto_archive: int | None = None,
    *,
    python: str = sys.executable,
) -> list[str]:
    """Build the argv to invoke Host's materialized notify.py thread subcommand."""
    script_path = _validate_argv_target(runtime_dir, operation, channel, python)
    if not isinstance(message, str) or not CHANNEL_ID_RE.fullmatch(message):
        raise ValueError("message must be a numeric Discord message id")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name must be a non-empty string")
    if len(name) > MAX_THREAD_NAME_CHARS:
        raise ValueError(f"name must be at most {MAX_THREAD_NAME_CHARS} characters")
    _reject_any_control_chars(name, "name")
    if auto_archive is not None:
        if type(auto_archive) is not int or auto_archive not in THREAD_AUTO_ARCHIVE_DURATIONS:
            raise ValueError("auto_archive must be one of {60, 1440, 4320, 10080}")

    argv = [
        python,
        "-B",
        script_path,
        "thread",
        "--operation",
        operation,
        "--channel",
        channel,
        "--message",
        message,
        "--name",
        name,
    ]
    if auto_archive is not None:
        argv.extend(["--auto-archive", str(auto_archive)])
    return argv


def _parse_receipt_payload(
    returncode: int,
    stdout: bytes | str,
    required_keys: frozenset[str],
) -> dict[str, Any] | None:
    if type(returncode) is not int or returncode not in (0, 1):
        return None
    if isinstance(stdout, bytes):
        try:
            text = stdout.decode("utf-8")
        except UnicodeDecodeError:
            return None
    elif isinstance(stdout, str):
        text = stdout
    else:
        return None

    text = text.strip()
    if not text:
        return None
    try:
        payload = json.loads(text)
    except ValueError:
        return None
    if not isinstance(payload, dict) or not required_keys.issubset(payload):
        return None

    success = payload["success"]
    error = payload["error"]
    status = payload["status"]
    retry_after = payload["retry_after"]

    if type(success) is not bool:
        return None
    if error is not None and not isinstance(error, str):
        return None
    if status is not None and type(status) is not int:
        return None
    if retry_after is not None:
        if type(retry_after) not in (int, float) or not math.isfinite(retry_after) or retry_after < 0:
            return None
    return payload


def classify(returncode: int, stdout: bytes | str) -> Outcome:
    """Classify a Host notify.py send outcome; malformed or contradictory receipts are unknown."""
    payload = _parse_receipt_payload(returncode, stdout, RECEIPT_KEYS)
    if payload is None:
        return "unknown"

    success = payload["success"]
    error = payload["error"]
    status = payload["status"]
    message_id = payload["message_id"]
    retry_after = payload["retry_after"]

    if message_id is not None and not isinstance(message_id, str):
        return "unknown"

    if returncode == 0:
        if (
            success is True
            and error is None
            and status is not None
            and 200 <= status < 300
            and isinstance(message_id, str)
            and bool(message_id.strip())
            and retry_after is None
        ):
            return "delivered"
        return "unknown"

    # returncode == 1
    if (
        success is False
        and isinstance(error, str)
        and bool(error.strip())
        and message_id is None
        and (status is None or 400 <= status < 500)
    ):
        return "not_delivered"
    return "unknown"


def classify_thread(returncode: int, stdout: bytes | str) -> ThreadOutcome:
    """Classify a Host notify.py thread outcome; malformed or contradictory receipts are unknown."""
    payload = _parse_receipt_payload(returncode, stdout, THREAD_RECEIPT_KEYS)
    if payload is None:
        return ("unknown", None)

    success = payload["success"]
    error = payload["error"]
    status = payload["status"]
    thread_id = payload["thread_id"]
    existing = payload["existing"]
    retry_after = payload["retry_after"]

    if thread_id is not None and not isinstance(thread_id, str):
        return ("unknown", None)
    if type(existing) is not bool:
        return ("unknown", None)

    if returncode == 0:
        if (
            success is True
            and error is None
            and status is not None
            and 200 <= status < 300
            and isinstance(thread_id, str)
            and bool(CHANNEL_ID_RE.fullmatch(thread_id))
            and retry_after is None
        ):
            return ("existing" if existing else "created", thread_id)
        return ("unknown", None)

    # returncode == 1
    if (
        success is False
        and isinstance(error, str)
        and bool(error.strip())
        and thread_id is None
        and existing is False
        and (status is None or 400 <= status < 500)
    ):
        return ("not_created", None)
    return ("unknown", None)
