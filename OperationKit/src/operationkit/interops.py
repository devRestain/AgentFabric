"""Bounded authenticated Unix framing and owner-supplied sender grants.

Transport success is not owner admission. Callers retain their own receipts, policy and
unknown-outcome handling; this module never retries a request.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import socket
import stat
import struct
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from ._json import strict_loads
from .canonical import digest

MAX_FRAME = 32768


class Unavailable(OSError):
    """Connection failed before a request could be sent."""


def request_digest(envelope: Mapping[str, Any], fields: Iterable[str]) -> str:
    return "sha256:" + digest({name: envelope[name] for name in fields})


def sender_grant(grants: Any, sender: str, action: str, purpose: str) -> tuple[dict | None, str | None]:
    """Check only explicit owner grants, never a fixed set of privileged Operations."""
    grant = grants.get(sender) if isinstance(grants, dict) else None
    if not isinstance(grant, dict) or grant.get(action) is not True:
        return None, "FORBIDDEN"
    purposes = grant.get("purposes")
    if not isinstance(purposes, (list, tuple)) or purpose not in purposes:
        return None, "SCOPE_DENIED"
    return grant, None


def load_secret(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("InterOps credential must be a private 0600 regular file")
        value = handle.read(33)
    if len(value) != 32:
        raise ValueError("InterOps credential must contain exactly 32 bytes")
    return value


def _read_exact(connection: socket.socket, count: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < count:
        chunk = connection.recv(count - len(chunks))
        if not chunk:
            raise ValueError("incomplete InterOps frame")
        chunks.extend(chunk)
    return bytes(chunks)


class StrictDecodeError(ValueError):
    """An authenticated frame failed strict decoding; carries no frame content."""


def _strict_object(body: bytes) -> dict[str, Any]:
    try:
        value = strict_loads(body)
    except (ValueError, RecursionError):
        value = None
    # Raised outside the handler so no payload-bearing exception is chained.
    if not isinstance(value, dict):
        raise StrictDecodeError("InterOps frame must contain an object with unique keys and finite numbers")
    return value


def send_frame(connection: socket.socket, secret: bytes, body: bytes) -> None:
    if not 2 <= len(body) <= MAX_FRAME:
        raise ValueError("invalid InterOps frame length")
    signature = hmac.new(secret, body, hashlib.sha256).digest()
    connection.sendall(struct.pack("!I", len(body)) + signature + body)


def receive_frame(connection: socket.socket, secret: bytes, *, strict: bool = False) -> dict[str, Any]:
    """Authenticate and decode one object; strict mode rejects duplicate keys and non-finite numbers."""
    length = struct.unpack("!I", _read_exact(connection, 4))[0]
    if not 2 <= length <= MAX_FRAME:
        raise ValueError("invalid InterOps frame length")
    signature = _read_exact(connection, 32)
    body = _read_exact(connection, length)
    if not hmac.compare_digest(signature, hmac.new(secret, body, hashlib.sha256).digest()):
        raise ValueError("invalid InterOps frame signature")
    if strict:
        return _strict_object(body)
    value = json.loads(body)
    if not isinstance(value, dict):
        raise ValueError("InterOps frame must contain an object")
    return value


def exchange(
    socket_path: Path, secret: bytes, body: bytes, *, timeout: float = 5.0, strict: bool = False,
) -> dict[str, Any]:
    """Send once and decode the reply (strictly if requested); only ``Unavailable`` proves nothing was sent."""
    if not 2 <= len(body) <= MAX_FRAME:
        raise ValueError("invalid InterOps frame length")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(timeout)
        try:
            connection.connect(str(socket_path))
        except OSError as error:
            raise Unavailable(str(error)) from error
        send_frame(connection, secret, body)
        return receive_frame(connection, secret, strict=strict)
