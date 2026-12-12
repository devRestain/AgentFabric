"""Owner-side export fence and adapter for the materialized Host Notify CLI."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

from operationkit import notify as host_notify
from operationkit.canonical import digest, sha256

from . import OPERATION_ID
from .policy import approved, effective

ROUTE = "owner-notices"
AUDIENCE = "private-owner"
TTL = timedelta(minutes=1)
HOST_TIMEOUT = 20  # Host's one HTTP attempt has a 15 s timeout.
FILE_LIMIT = 64 * 1024


class NoticeEvidence:
    """Exact current bytes used to compose a notice, including linked inputs of outputs."""

    def __init__(self, owner):
        self.owner = owner
        self.observed_at = owner.clock.now()
        self.binding, self.unavailable = (None, None) if owner.notifier else owner.host_notify.binding()
        self.notes = {}
        self.links = {}

    def include(self, note, sources=()):
        self.notes.setdefault(note.path, set()).add(note.sha)
        for link, source in sources:
            self.notes.setdefault(source.path, set()).add(source.sha)
            self.links.setdefault(link, set()).add(source.path)

    def snapshot(self) -> dict:
        return {
            "observed_at": self.observed_at.isoformat(), "expires_at": (self.observed_at + TTL).isoformat(),
            "note_revisions": {path: sorted(revisions) for path, revisions in self.notes.items()},
            "link_targets": {link: sorted(paths) for link, paths in self.links.items()},
        }


def export_current(owner, evidence: dict) -> bool:
    try:
        for path, expected in evidence["note_revisions"].items():
            note = owner.vault.read(path)
            if note is None or not approved(effective(note)) or [note.sha] != expected:
                return False
        for link, paths in evidence["link_targets"].items():
            if [owner.vault.resolve_link(link)] != paths:
                return False
        return (datetime.fromisoformat(evidence["observed_at"]) <= owner.clock.now()
                < datetime.fromisoformat(evidence["expires_at"]))
    except (OSError, KeyError, TypeError, ValueError):
        return False


def _read_file(path: Path, *, private: bool = False) -> bytes:
    if any(part.is_symlink() for part in path.parents):
        raise ValueError("linked notice binding path")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or (
                private and (stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.geteuid())):
            raise ValueError("unsafe notice binding file")
        content = handle.read(FILE_LIMIT + 1)
    if not content or len(content) > FILE_LIMIT:
        raise ValueError("invalid notice binding file size")
    return content


class HostNotify:
    def __init__(self, owner):
        self.owner = owner
        self.repo = owner.config.root.parents[1]
        self.runtime = self.repo / "Runtimes/Notify-runtime"

    def binding(self) -> tuple[dict | None, str | None]:
        """Read current owner route and match the exact Host credential revision, without
        parsing, retaining or forwarding credentials. Only Host uses the token itself."""
        owner = self.owner
        if owner.setting("C8", "notifier_command") or owner.setting("C8", "discord_channel"):
            return None, "legacy_config"
        location = owner.setting("C8", "notify_route_file")
        if not location:
            return None, "unconfigured"
        try:
            path = Path(location).expanduser()
            if not path.is_absolute() or any(path.resolve().is_relative_to(base) for base in (
                    owner.config.vault, owner.config.root)):
                raise ValueError("route must be private owner configuration")
            raw = _read_file(path, private=True)
            route = json.loads(raw)
            if (not isinstance(route, dict) or route.get("route") != ROUTE
                    or route.get("audience") != AUDIENCE
                    or route.get("operation") != OPERATION_ID or owner.config.operation_id != OPERATION_ID
                    or type(route.get("generation")) is not int or route["generation"] < 1
                    or not isinstance(route.get("channel"), str)
                    or not host_notify.CHANNEL_ID_RE.fullmatch(route["channel"])
                    or not isinstance(route.get("credential_sha256"), str)
                    or not re.fullmatch(r"[0-9a-f]{64}", route["credential_sha256"])):
                raise ValueError("invalid private notice route")
        except (OSError, TypeError, ValueError, RuntimeError):
            return None, "route_unavailable"
        try:
            script = _read_file(self.runtime / "notify.py")
        except (OSError, ValueError):
            return None, "host_unavailable"
        try:
            credential = self.repo / f"States/System/Notify/bots/{OPERATION_ID}.json"
            if sha256(_read_file(credential, private=True)) != route["credential_sha256"]:
                raise ValueError("credential revision mismatch")
        except (OSError, ValueError):
            return None, "binding_unavailable"
        return {"operation": OPERATION_ID, "route": ROUTE, "audience": AUDIENCE, "destination": route["channel"],
                "generation": route["generation"], "route_revision": sha256(raw),
                "binding_revision": digest([OPERATION_ID, sha256(script), route["credential_sha256"]])}, None

    def send(self, binding: dict, notice_id: str, text: bytes) -> dict:
        argv = host_notify.notice_argv(self.runtime, binding["operation"], binding["destination"], notice_id)
        argv.insert(1, "-I")  # No caller PYTHONPATH, proxy settings or role credentials.
        try:
            process = subprocess.run(argv, input=text, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     timeout=HOST_TIMEOUT, check=False, env={})
        except subprocess.TimeoutExpired:
            return {"outcome": "unknown", "reason": "host_timeout"}
        except OSError:
            return {"outcome": "unknown", "reason": "host_io_error"}
        return classify_receipt(process.returncode, process.stdout)


def classify_receipt(returncode: int, stdout: bytes) -> dict:
    """Classify Host exit + receipt together; never retain free-form output or stderr."""
    if returncode == 2 and not stdout.strip():  # Host usage/ownership failure before send
        return {"outcome": "not_delivered", "reason": "host_refused", "returncode": returncode}
    result = {"outcome": "unknown", "reason": "unconfirmed_host_receipt", "returncode": returncode}
    try:
        payload = json.loads(stdout)
        if not isinstance(payload, dict) or payload.keys() != host_notify.RECEIPT_KEYS:
            return result
        outcome = host_notify.classify(returncode, stdout)
    except (ValueError, OverflowError):
        return result
    if outcome == "unknown" or (payload["retry_after"] is not None and payload["status"] != 429):
        return result
    status = payload["status"]
    result = {"outcome": outcome, "returncode": returncode, "http_status": status}
    if outcome == "delivered":
        if not host_notify.CHANNEL_ID_RE.fullmatch(payload["message_id"]):
            return {"outcome": "unknown", "reason": "invalid_message_id", "returncode": returncode}
        result["message_id"] = payload["message_id"]
    elif status == 429:
        result.update(reason="rate_limited", retry_after=payload["retry_after"])
    else:
        result["reason"] = "host_refused"
    return result
