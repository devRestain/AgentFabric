"""Pure helpers for the Host Discord notify transport; no subprocess, network, or state."""

from __future__ import annotations

import json
import math
import os
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

MAX_MESSAGE_CHARS = 2000
TRUNCATION_MARKER = "\n...[truncated]"
OPERATION_ID_RE = re.compile(r"\A[a-z][a-z0-9]*(-[a-z0-9]+)*\Z")
CHANNEL_ID_RE = re.compile(r"\A[0-9]+\Z")
RECEIPT_KEYS = frozenset({"success", "error", "status", "message_id", "retry_after"})

Outcome = Literal["delivered", "not_delivered", "unknown"]


def _reject_control_chars(value: str, label: str) -> None:
    if any(ch in value for ch in "\x00\r\n"):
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


def notice_argv(
    runtime_dir: str | os.PathLike[str],
    operation: str,
    channel: str,
    key: str | None = None,
    *,
    python: str = sys.executable,
) -> list[str]:
    """Build the argv to invoke Host's materialized Runtimes/Notify-runtime/notify.py."""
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
    if key is not None:
        if not isinstance(key, str) or not key.strip():
            raise ValueError("idempotency key must be a non-empty string when provided")
        _reject_control_chars(key, "idempotency key")
    if not isinstance(python, str) or not python.strip():
        raise ValueError("python must be a non-empty executable path")
    _reject_control_chars(python, "python")

    argv = [
        python,
        "-B",
        str(Path(runtime_raw) / "notify.py"),
        "send",
        "--operation",
        operation,
        "--channel",
        channel,
    ]
    if key is not None:
        argv.extend(["--idempotency-key", key])
    return argv


def classify(returncode: int, stdout: bytes | str) -> Outcome:
    """Classify a Host notify.py send outcome; malformed or contradictory receipts are unknown."""
    if type(returncode) is not int or returncode not in (0, 1):
        return "unknown"
    if isinstance(stdout, bytes):
        try:
            text = stdout.decode("utf-8")
        except UnicodeDecodeError:
            return "unknown"
    elif isinstance(stdout, str):
        text = stdout
    else:
        return "unknown"

    text = text.strip()
    if not text:
        return "unknown"
    try:
        payload = json.loads(text)
    except ValueError:
        return "unknown"
    if not isinstance(payload, dict) or not RECEIPT_KEYS.issubset(payload):
        return "unknown"

    success = payload["success"]
    error = payload["error"]
    status = payload["status"]
    message_id = payload["message_id"]
    retry_after = payload["retry_after"]

    if type(success) is not bool:
        return "unknown"
    if error is not None and not isinstance(error, str):
        return "unknown"
    if status is not None and type(status) is not int:
        return "unknown"
    if message_id is not None and not isinstance(message_id, str):
        return "unknown"
    if retry_after is not None:
        if type(retry_after) not in (int, float) or not math.isfinite(retry_after) or retry_after < 0:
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
