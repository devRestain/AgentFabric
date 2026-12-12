"""Owner-side export fence and adapter for the materialized Host Notify CLI."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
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
STATUS_TIMEOUT = 2  # Offline Host readiness check, not a delivery attempt.
FILE_LIMIT = 64 * 1024


class NoticeEvidence:
    """Exact current bytes used to compose a notice, including linked inputs of outputs."""

    def __init__(self, owner):
        self.owner = owner
        self.observed_at = owner.clock.now()
        self.binding, self.unavailable = ((None, None) if owner.notifier
                                          else owner.host_notify.binding(check_status=False))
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


def within_send_window(owner, evidence: dict) -> bool:
    now = owner.clock.now()
    return datetime.fromisoformat(evidence["observed_at"]) <= now < datetime.fromisoformat(evidence["expires_at"])


def export_current(owner, evidence: dict) -> bool:
    """Check retained evidence, independent of the send-only time window."""
    try:
        notes, links = evidence["note_revisions"], evidence["link_targets"]
        if not isinstance(notes, dict) or not isinstance(links, dict):
            return False
        for path, expected in notes.items():
            note = owner.vault.read(path)
            if note is None or not approved(effective(note)) or [note.sha] != expected:
                return False
        return all([owner.vault.resolve_link(link)] == paths for link, paths in links.items())
    except (OSError, KeyError, TypeError, ValueError):
        return False


def render_linked_notice(content: dict) -> str:
    """Keep the primary console link first, never slicing a line or link."""
    console, *links = content["links"]
    lines = [content["title"], *content["lines"]]
    limit = host_notify.MAX_MESSAGE_CHARS
    full = "\n".join([console, *lines, *links])
    if len(full) <= limit:
        return full

    parts = [console]
    size = len(console)
    omitted = len(links)
    line_limit = limit - (len(f"\n외 {omitted}건") if omitted else 0)
    summaries = []
    for line in lines:
        summary = line.partition(" — ")[0]
        if size + 1 + len(summary) <= line_limit:
            summaries.append((line, summary))
            size += 1 + len(summary)
    # Reserve the section counts first, then keep full titles and labels wherever they fit.
    for line, summary in summaries:
        extra = len(line) - len(summary)
        if size + extra <= line_limit:
            parts.append(line)
            size += extra
        else:
            parts.append(summary)
    for link in links:
        footer = f"\n외 {omitted - 1}건" if omitted > 1 else ""
        if size + 1 + len(link) + len(footer) <= limit:
            parts.append(link)
            size += 1 + len(link)
            omitted -= 1
    if omitted:
        parts.append(f"외 {omitted}건")
    return "\n".join(parts)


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
        self.runtime = owner.config.root.parents[1] / "Runtimes/Notify-runtime"

    def binding(self, *, check_status: bool = True) -> tuple[dict | None, str | None]:
        """Pin the route, script and declared bot revision; optionally check Host readiness."""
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
                    or not isinstance(route.get("bot_revision"), str)
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", route["bot_revision"])):
                raise ValueError("invalid private notice route")
        except (OSError, TypeError, ValueError, RuntimeError):
            return None, "route_unavailable"
        try:
            script_path = self.runtime / "notify.py"
            script = _read_file(script_path)
            if check_status:
                status = subprocess.run([sys.executable, "-I", "-B", str(script_path), "status"],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        timeout=STATUS_TIMEOUT, check=False, env={})
                if status.returncode != 0 or _read_file(script_path) != script:
                    return None, "host_unavailable"
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None, "host_unavailable"
        if check_status:
            try:
                # Do not use route bytes that changed while the offline subprocess ran.
                if _read_file(path, private=True) != raw:
                    return None, "route_unavailable"
            except (OSError, ValueError):
                return None, "route_unavailable"
            # Host status reports configured Operations, not bot identity or revision.
            if f"- {OPERATION_ID}".encode() not in status.stdout.splitlines():
                return None, "binding_unavailable"
        return {"operation": OPERATION_ID, "route": ROUTE, "audience": AUDIENCE, "destination": route["channel"],
                "generation": route["generation"], "route_revision": sha256(raw),
                "binding_revision": digest([OPERATION_ID, sha256(script), route["bot_revision"]])}, None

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
