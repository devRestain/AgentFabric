"""Host Discord notify transport. Single-attempt outbound delivery; never retries or prints tokens.

Discord HTTP API v10 references verified against official discord/discord-api-docs:
- Base URL & versioning: https://discord.com/developers/docs/reference#api-versioning
- Bot authentication & User-Agent: https://discord.com/developers/docs/reference#authentication
  and https://discord.com/developers/docs/reference#user-agent
- Create Message (POST /channels/{channel.id}/messages, content <= 2000 chars, nonce <= 25 chars,
  enforce_nonce, allowed_mentions {"parse": []}):
  https://discord.com/developers/docs/resources/message#create-message
  https://discord.com/developers/docs/resources/message#allowed-mentions-object
- Threads as channels: https://discord.com/developers/docs/topics/threads
- Rate limits (HTTP 429, retry_after float / Retry-After header):
  https://discord.com/developers/docs/topics/rate-limits#exceeding-a-rate-limit
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import math
import os
import re
import stat
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DIRECTORY = Path(__file__).absolute().parent
MARKER = ".host-provision.json"
OWNER = "AgentFabric Host provisioning"
DISCORD_API_BASE = "https://discord.com/api/v10"
USER_AGENT = "DiscordBot (https://github.com/AgentFabric, 1.0)"
MAX_CONTENT_LENGTH = 2000
MAX_STDIN_BYTES = 65536
MAX_TOKEN_BYTES = 16384
MAX_RESPONSE_BYTES = 65536
REQUEST_TIMEOUT = 15.0

OPERATION_ID_RE = re.compile(r"\A[a-z][a-z0-9]*(-[a-z0-9]+)*\Z")
CHANNEL_ID_RE = re.compile(r"\A[0-9]+\Z")

EXIT_DELIVERED = 0
EXIT_NOT_DELIVERED = 1
EXIT_USAGE_OR_OWNERSHIP = 2
EXIT_UNKNOWN = 3


class OwnershipError(ValueError):
    """Moved runtime, mismatched markers, symlink, or non-private permissions."""


class NotDeliveredError(ValueError):
    """Definite pre-send failure: invalid input or missing/malformed token."""


def safe(path: Path, directory: bool) -> None:
    for ancestor in (*reversed(path.parents), path):
        if ancestor.is_symlink():
            raise OwnershipError(f"Refuse symlink: {ancestor}")
    if not (path.is_dir() if directory else path.is_file()):
        raise OwnershipError(f"Required {'directory' if directory else 'file'} missing: {path}")


def validate_operation_id(value: str) -> str:
    if not isinstance(value, str) or not OPERATION_ID_RE.fullmatch(value):
        raise argparse.ArgumentTypeError(
            "operation id must match ^[a-z][a-z0-9]*(-[a-z0-9]+)*$"
        )
    return value


def validate_channel_id(value: str) -> str:
    if not isinstance(value, str) or not CHANNEL_ID_RE.fullmatch(value):
        raise argparse.ArgumentTypeError("channel id must be a numeric Discord channel or thread id")
    return value


def validate_idempotency_key(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or any(ch in value for ch in "\x00\r\n"):
        raise argparse.ArgumentTypeError("idempotency key must be a non-empty single-line string")
    return value


def derive_nonce(key: str) -> str:
    """Deterministic Discord nonce (<= 25 ASCII chars, prefixed so it stays a JSON string)."""
    if not isinstance(key, str) or not key.strip():
        raise ValueError("idempotency key must be a non-empty string")
    return "af-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:22]


def bots_directory(runtime_dir: Path | None = None) -> Path:
    """Validate runtime/state ownership markers and return the private 0700 bots directory."""
    directory = DIRECTORY if runtime_dir is None else runtime_dir
    safe(directory, True)
    for name in ("notify.py", MARKER):
        safe(directory / name, False)
    try:
        marker = json.loads((directory / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise OwnershipError(f"Unreadable ownership marker: {directory / MARKER}") from error
    if len(directory.parents) < 2:
        raise OwnershipError("Notify runtime was moved or has unrecognized ownership; rebind explicitly")
    root = directory.parents[1]
    if (
        not isinstance(marker, dict)
        or marker.get("owner") != OWNER
        or marker.get("root") != str(root)
        or marker.get("component") != "notify"
    ):
        raise OwnershipError("Notify runtime was moved or has unrecognized ownership; rebind explicitly")
    state = root / "States/System/Notify"
    safe(state, True)
    safe(state / MARKER, False)
    try:
        state_marker = json.loads((state / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise OwnershipError(f"Unreadable State ownership marker: {state / MARKER}") from error
    if state_marker != marker:
        raise OwnershipError("Notify runtime and durable State ownership differ")
    bots = state / "bots"
    safe(bots, True)
    if stat.S_IMODE(bots.stat().st_mode) != 0o700:
        raise OwnershipError(f"Notify bots directory must be private (chmod 700): {bots}")
    return bots


def _parse_token_bytes(raw: bytes, operation: str) -> str:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise NotDeliveredError(f"invalid bot token JSON for operation {operation}") from error
    if not isinstance(data, dict):
        raise NotDeliveredError(f"bot token file for operation {operation} must be a JSON object")
    token = data.get("token")
    if (
        not isinstance(token, str)
        or not token
        or token != token.strip()
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in token)
    ):
        raise NotDeliveredError(f"missing or invalid bot token for operation {operation}")
    return token


def load_bot_token(bots_dir: Path, operation: str) -> str:
    """Load States/System/Notify/bots/<operation>.json; refuse symlinks and non-0600 files."""
    if not OPERATION_ID_RE.fullmatch(operation):
        raise OwnershipError(f"Invalid operation id: {operation!r}")
    path = bots_dir / f"{operation}.json"
    if path.is_symlink():
        raise OwnershipError(f"Refuse symlink bot token file: {path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError as error:
        raise NotDeliveredError(f"missing bot token for operation {operation}") from error
    except OSError as error:
        raise OwnershipError(f"Cannot open bot token file {path}: {error.strerror or error}") from error
    try:
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise OwnershipError(f"Bot token path must be a regular file: {path}")
            if stat.S_IMODE(info.st_mode) != 0o600:
                raise OwnershipError(f"Bot token must be private (chmod 600): {path}")
            raw = handle.read(MAX_TOKEN_BYTES + 1)
    except OwnershipError:
        raise
    except OSError as error:
        raise OwnershipError(f"Cannot read bot token file {path}: {error.strerror or error}") from error
    if len(raw) > MAX_TOKEN_BYTES:
        raise NotDeliveredError(f"bot token file too large for operation {operation}")
    return _parse_token_bytes(raw, operation)


def configured_operations(bots_dir: Path) -> tuple[list[str], list[tuple[str, str]]]:
    """Offline scan of bots_dir; returns (valid_operations, skipped_name_and_reason)."""
    valid: list[str] = []
    skipped: list[tuple[str, str]] = []
    for entry in sorted(bots_dir.iterdir(), key=lambda p: p.name):
        name = entry.name
        if not name.endswith(".json"):
            skipped.append((name, "not a .json bot token file"))
            continue
        operation = name[:-5]
        if not OPERATION_ID_RE.fullmatch(operation):
            skipped.append((name, "invalid operation id"))
            continue
        try:
            load_bot_token(bots_dir, operation)
        except OwnershipError as error:
            skipped.append((name, str(error)))
        except NotDeliveredError as error:
            skipped.append((name, str(error)))
        else:
            valid.append(operation)
    return valid, skipped


def read_message_content(stream: Any) -> str:
    raw = stream.read(MAX_STDIN_BYTES + 1)
    if isinstance(raw, str):
        content = raw
    else:
        if len(raw) > MAX_STDIN_BYTES:
            raise NotDeliveredError(f"message content exceeds {MAX_CONTENT_LENGTH} characters")
        try:
            content = raw.decode("utf-8")
        except UnicodeDecodeError as error:
            raise NotDeliveredError("message content must be valid UTF-8") from error
    if not content or not content.strip():
        raise NotDeliveredError("message content must not be empty")
    if len(content) > MAX_CONTENT_LENGTH:
        raise NotDeliveredError(
            f"message content exceeds {MAX_CONTENT_LENGTH} characters ({len(content)})"
        )
    return content


def _sanitize_error(message: str, token: str | None = None) -> str:
    cleaned = message
    if token:
        cleaned = cleaned.replace(token, "[REDACTED]")
    cleaned = " ".join(cleaned.replace("\x00", "").split())
    return cleaned[:240] or "unknown error"


def _make_receipt(
    *,
    success: bool,
    error: str | None = None,
    status: int | None = None,
    message_id: str | None = None,
    retry_after: float | None = None,
) -> dict[str, Any]:
    return {
        "success": success,
        "error": error,
        "status": status,
        "message_id": message_id,
        "retry_after": retry_after,
    }


def _parse_retry_after(body_data: Any, headers: Any) -> float | None:
    candidates: list[Any] = []
    if isinstance(body_data, dict) and "retry_after" in body_data:
        candidates.append(body_data["retry_after"])
    if headers is not None:
        header_val = headers.get("Retry-After")
        if header_val is not None:
            candidates.append(header_val)
    for candidate in candidates:
        if isinstance(candidate, bool) or candidate is None:
            continue
        try:
            value = float(candidate)
        except (TypeError, ValueError):
            continue
        if math.isfinite(value) and value >= 0:
            return value
    return None


def send_message(
    *,
    token: str,
    channel: str,
    content: str,
    idempotency_key: str | None = None,
    timeout: float = REQUEST_TIMEOUT,
) -> tuple[int, dict[str, Any]]:
    """POST one message to Discord REST API v10. Never retries and never echoes the token."""
    payload: dict[str, Any] = {
        "content": content,
        "allowed_mentions": {"parse": []},
    }
    if idempotency_key is not None:
        payload["nonce"] = derive_nonce(idempotency_key)
        payload["enforce_nonce"] = True

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    url = f"{DISCORD_API_BASE}/channels/{channel}/messages"
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bot {token}",
            "User-Agent": USER_AGENT,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", None)
            if status is None:
                status = response.getcode()
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw_err = b""
        try:
            raw_err = exc.read(MAX_RESPONSE_BYTES)
        except OSError:
            pass
        finally:
            try:
                exc.close()
            except Exception:
                pass
        parsed_err: Any = None
        if raw_err:
            try:
                parsed_err = json.loads(raw_err.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                parsed_err = None
        retry_after = _parse_retry_after(parsed_err, exc.headers)
        if isinstance(parsed_err, dict) and isinstance(parsed_err.get("message"), str) and parsed_err["message"].strip():
            code_part = (
                f" (code {parsed_err['code']})"
                if isinstance(parsed_err.get("code"), int) and not isinstance(parsed_err.get("code"), bool)
                else ""
            )
            detail = f"HTTP {status}{code_part}: {parsed_err['message']}"
        else:
            detail = f"HTTP {status}: {exc.reason or 'request failed'}"
        error_text = _sanitize_error(detail, token)
        exit_code = EXIT_NOT_DELIVERED if 400 <= status < 500 else EXIT_UNKNOWN
        return exit_code, _make_receipt(
            success=False,
            error=error_text,
            status=status,
            message_id=None,
            retry_after=retry_after,
        )
    except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        error_text = _sanitize_error(f"transport error: {reason}", token)
        return EXIT_UNKNOWN, _make_receipt(
            success=False,
            error=error_text,
            status=None,
            message_id=None,
            retry_after=None,
        )

    if not isinstance(status, int) or isinstance(status, bool) or not 200 <= status < 300:
        return EXIT_UNKNOWN, _make_receipt(
            success=False,
            error=_sanitize_error(f"unexpected HTTP status: {status}", token),
            status=status if isinstance(status, int) and not isinstance(status, bool) else None,
            message_id=None,
            retry_after=None,
        )

    if len(raw) > MAX_RESPONSE_BYTES:
        return EXIT_UNKNOWN, _make_receipt(
            success=False,
            error="unparsable Discord response: response too large",
            status=status,
            message_id=None,
            retry_after=None,
        )

    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return EXIT_UNKNOWN, _make_receipt(
            success=False,
            error="unparsable Discord response",
            status=status,
            message_id=None,
            retry_after=None,
        )

    message_id = parsed.get("id") if isinstance(parsed, dict) else None
    if not isinstance(message_id, str) or not message_id.strip():
        return EXIT_UNKNOWN, _make_receipt(
            success=False,
            error="unparsable Discord response: missing message id",
            status=status,
            message_id=None,
            retry_after=None,
        )

    return EXIT_DELIVERED, _make_receipt(
        success=True,
        error=None,
        status=status,
        message_id=message_id,
        retry_after=None,
    )


def emit_receipt(receipt: dict[str, Any]) -> None:
    print(json.dumps(receipt, ensure_ascii=False))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Host Discord notify transport")
    subparsers = parser.add_subparsers(dest="action", required=True)

    send = subparsers.add_parser("send", help="Send UTF-8 stdin text to a Discord channel or thread")
    send.add_argument("--operation", required=True, type=validate_operation_id, help="Owning Operation id")
    send.add_argument("--channel", required=True, type=validate_channel_id, help="Discord channel or thread id")
    send.add_argument(
        "--idempotency-key",
        default=None,
        type=validate_idempotency_key,
        help="Optional idempotency key mapped to Discord nonce with enforce_nonce=true",
    )

    subparsers.add_parser("status", help="Offline list of Operations with a valid 0600 bot token file")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    bots = bots_directory()

    if args.action == "status":
        valid, skipped = configured_operations(bots)
        print(f"Bots directory: {bots}")
        if valid:
            print("Configured operations:")
            for operation in valid:
                print(f"- {operation}")
        else:
            print("Configured operations: none")
        for filename, reason in skipped:
            print(f"notify status: skipped {filename}: {reason}", file=sys.stderr)
        return EXIT_DELIVERED

    try:
        token = load_bot_token(bots, args.operation)
        content = read_message_content(sys.stdin.buffer)
    except NotDeliveredError as error:
        emit_receipt(_make_receipt(success=False, error=str(error)))
        return EXIT_NOT_DELIVERED

    exit_code, receipt = send_message(
        token=token,
        channel=args.channel,
        content=content,
        idempotency_key=args.idempotency_key,
    )
    emit_receipt(receipt)
    return exit_code


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except OwnershipError as error:
        print(f"notify: {error}", file=sys.stderr)
        raise SystemExit(EXIT_USAGE_OR_OWNERSHIP)
