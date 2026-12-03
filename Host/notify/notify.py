"""Host Discord notify transport. Single-attempt outbound delivery and thread creation; never retries or prints tokens.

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

References for `thread` (not re-verified against the live documentation):
- Start Thread from Message (POST /channels/{channel.id}/messages/{message.id}/threads):
  https://discord.com/developers/docs/resources/channel#start-thread-from-message
- Get Channel Message (message.thread): https://discord.com/developers/docs/resources/message#get-channel-message
- JSON error code 160004 (thread already created for this message):
  https://discord.com/developers/docs/topics/opcodes-and-status-codes#json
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
import unicodedata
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
MAX_THREAD_NAME_LENGTH = 100
AUTO_ARCHIVE_MINUTES = (60, 1440, 4320, 10080)
DEFAULT_AUTO_ARCHIVE_MINUTES = 10080
THREAD_EXISTS_ERROR_CODE = 160004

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


def validate_message_id(value: str) -> str:
    if not isinstance(value, str) or not CHANNEL_ID_RE.fullmatch(value):
        raise argparse.ArgumentTypeError("message id must be a numeric Discord message id")
    return value


def validate_thread_name(value: str) -> str:
    # Cs rejects undecodable argv bytes (surrogate escapes), which cannot be sent as UTF-8.
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > MAX_THREAD_NAME_LENGTH
        or any(unicodedata.category(ch) in ("Cc", "Cs") for ch in value)
    ):
        raise argparse.ArgumentTypeError(
            f"thread name must be non-empty, at most {MAX_THREAD_NAME_LENGTH} characters, "
            "without control characters"
        )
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


def _build_request(
    token: str,
    url: str,
    *,
    method: str,
    payload: dict[str, Any] | None = None,
) -> urllib.request.Request:
    headers = {
        "Authorization": f"Bot {token}",
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return urllib.request.Request(url, data=body, method=method, headers=headers)


def _call_discord(
    request: urllib.request.Request,
    *,
    token: str,
    timeout: float,
) -> tuple[int | None, int | None, Any, str | None, float | None]:
    """Perform exactly one request.

    Returns (failure_exit, status, body, error, retry_after). failure_exit is None only for a
    2xx response with parsable JSON; body is that JSON, or the parsed HTTP error body if any.
    """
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
        return exit_code, status, parsed_err, error_text, retry_after
    except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return EXIT_UNKNOWN, None, None, _sanitize_error(f"transport error: {reason}", token), None

    if not isinstance(status, int) or isinstance(status, bool) or not 200 <= status < 300:
        return (
            EXIT_UNKNOWN,
            status if isinstance(status, int) and not isinstance(status, bool) else None,
            None,
            _sanitize_error(f"unexpected HTTP status: {status}", token),
            None,
        )

    if len(raw) > MAX_RESPONSE_BYTES:
        return EXIT_UNKNOWN, status, None, "unparsable Discord response: response too large", None

    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return EXIT_UNKNOWN, status, None, "unparsable Discord response", None

    return None, status, parsed, None, None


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

    url = f"{DISCORD_API_BASE}/channels/{channel}/messages"
    request = _build_request(token, url, method="POST", payload=payload)
    failure, status, parsed, error, retry_after = _call_discord(request, token=token, timeout=timeout)
    if failure is not None:
        return failure, _make_receipt(
            success=False,
            error=error,
            status=status,
            message_id=None,
            retry_after=retry_after,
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


def _make_thread_receipt(
    *,
    success: bool,
    error: str | None = None,
    status: int | None = None,
    thread_id: str | None = None,
    existing: bool = False,
    retry_after: float | None = None,
) -> dict[str, Any]:
    return {
        "success": success,
        "error": error,
        "status": status,
        "thread_id": thread_id,
        "existing": existing,
        "retry_after": retry_after,
    }


def _snowflake(data: Any) -> str | None:
    value = data.get("id") if isinstance(data, dict) else None
    return value if isinstance(value, str) and CHANNEL_ID_RE.fullmatch(value) else None


def _call_discord_for_thread(
    request: urllib.request.Request,
    *,
    token: str,
    timeout: float,
) -> tuple[int | None, int | None, Any, str | None, float | None]:
    try:
        return _call_discord(request, token=token, timeout=timeout)
    except http.client.HTTPException as exc:
        # Connection lost while reading an HTTP error body.
        return EXIT_UNKNOWN, None, None, _sanitize_error(f"transport error: {exc}", token), None


def _read_existing_thread(
    *,
    token: str,
    message_url: str,
    timeout: float,
) -> tuple[int, dict[str, Any]]:
    """Reconcile an already-threaded message with ONE read; any shortfall is an unknown outcome."""
    request = _build_request(token, message_url, method="GET")
    failure, status, parsed, error, retry_after = _call_discord_for_thread(request, token=token, timeout=timeout)
    if failure is None:
        thread_id = _snowflake(parsed.get("thread") if isinstance(parsed, dict) else None)
        if thread_id is not None:
            return EXIT_DELIVERED, _make_thread_receipt(
                success=True,
                status=status,
                thread_id=thread_id,
                existing=True,
            )
        error = "message response lacks thread.id"
    return EXIT_UNKNOWN, _make_thread_receipt(
        success=False,
        error=_sanitize_error(
            f"thread already exists (code {THREAD_EXISTS_ERROR_CODE}) but reconciliation read failed: {error}",
            token,
        ),
        status=status,
        retry_after=retry_after,
    )


def create_thread(
    *,
    token: str,
    channel: str,
    message: str,
    name: str,
    auto_archive: int = DEFAULT_AUTO_ARCHIVE_MINUTES,
    timeout: float = REQUEST_TIMEOUT,
) -> tuple[int, dict[str, Any]]:
    """POST one public thread from an existing message. Never repeats the POST or echoes the token."""
    message_url = f"{DISCORD_API_BASE}/channels/{channel}/messages/{message}"
    request = _build_request(
        token,
        f"{message_url}/threads",
        method="POST",
        payload={"name": name, "auto_archive_duration": auto_archive},
    )
    failure, status, parsed, error, retry_after = _call_discord_for_thread(request, token=token, timeout=timeout)
    if failure is None:
        thread_id = _snowflake(parsed)
        if thread_id is not None:
            return EXIT_DELIVERED, _make_thread_receipt(success=True, status=status, thread_id=thread_id)
        failure, error = EXIT_UNKNOWN, "unparsable Discord response: missing thread id"
    elif status == 400 and isinstance(parsed, dict) and parsed.get("code") == THREAD_EXISTS_ERROR_CODE:
        return _read_existing_thread(token=token, message_url=message_url, timeout=timeout)
    return failure, _make_thread_receipt(success=False, error=error, status=status, retry_after=retry_after)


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

    thread = subparsers.add_parser("thread", help="Create a public Discord thread from an existing message")
    thread.add_argument("--operation", required=True, type=validate_operation_id, help="Owning Operation id")
    thread.add_argument("--channel", required=True, type=validate_channel_id, help="Discord channel id")
    thread.add_argument("--message", required=True, type=validate_message_id, help="Discord message id")
    thread.add_argument("--name", required=True, type=validate_thread_name, help="Thread name (1-100 characters)")
    thread.add_argument(
        "--auto-archive",
        default=DEFAULT_AUTO_ARCHIVE_MINUTES,
        type=int,
        choices=AUTO_ARCHIVE_MINUTES,
        help="Inactivity minutes before Discord archives the thread (default: %(default)s)",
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

    if args.action == "thread":
        try:
            token = load_bot_token(bots, args.operation)
        except NotDeliveredError as error:
            emit_receipt(_make_thread_receipt(success=False, error=str(error)))
            return EXIT_NOT_DELIVERED
        exit_code, receipt = create_thread(
            token=token,
            channel=args.channel,
            message=args.message,
            name=args.name,
            auto_archive=args.auto_archive,
        )
        emit_receipt(receipt)
        return exit_code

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
