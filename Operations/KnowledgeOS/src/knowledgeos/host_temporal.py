"""Opt-in Host Temporal startup and clock alignment for the Owner's LaunchAgent path."""

from __future__ import annotations

import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from . import runtime_clock
from .config import OwnerConfig

# A host suspend longer than this since the last alignment triggers a new one before the next Work.
SUSPEND_RESYNC_SECONDS = 1.0
CLOCK_SYNC_TIMEOUT_SECONDS = 60.0


def _report(message: str) -> None:
    print(f"knowledgeos host temporal: {message}", file=sys.stderr, flush=True)


def _run(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(argv, check=True, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as error:
        detail = str(error)
        if isinstance(error, subprocess.CalledProcessError):
            detail += ": " + (error.stderr or error.stdout or "").strip()
        _report(f"{shlex.join(argv)}: {detail}")
        return None


def _listening(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.25):
            return True
    except OSError:
        return False


def _loopback(config: OwnerConfig) -> tuple[str, int] | None:
    address = config.settings.get("runtime", {}).get("address", "127.0.0.1:7233")
    try:
        target = urlsplit("//" + address)
        host, port = target.hostname, target.port or 7233
    except (TypeError, ValueError) as error:
        _report(f"cannot parse runtime address {address!r}: {error}")
        return None
    return (host, port) if host in ("127.0.0.1", "localhost", "::1") else None


def _service(config: OwnerConfig) -> Path:
    return config.root.parents[1] / "Runtimes" / "Temporal-runtime" / "service.py"


def start_host_temporal(config: OwnerConfig) -> None:
    """Best effort only: failures remain visible and never replace Owner diagnostics."""
    loopback = _loopback(config)
    if loopback is None:
        return
    host, port = loopback
    address = f"{host}:{port}"
    if _listening(host, port):
        return
    service = _service(config)
    if not service.is_file():
        _report(f"{service} is not installed; continuing without Host Temporal startup")
        return
    if not _run(["docker", "info"], timeout=10):
        colima = shutil.which("colima")
        if colima is None:
            _report("Docker is unavailable and colima is not on PATH; start your Docker engine manually")
            return
        if not _run([colima, "start"], timeout=90):
            return
    if not _run([sys.executable, str(service), "start", "--port", str(port)], timeout=60):
        return
    deadline = time.monotonic() + 5
    while not _listening(host, port):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _report(f"{address} is still not listening after Host Temporal start; continuing to Owner")
            return
        time.sleep(min(0.1, remaining))


class HostClockSync:
    """Align the Host Temporal VM clock before the first Work after each host suspend.

    A Docker VM pauses with host sleep and resumes behind; Temporal would stamp a new Work's
    Activities with that stale clock and time them out when the VM's own NTP later catches up.
    Failures are logged and the Work still starts; runtime recovery settles any resulting timeout.
    """

    def __init__(self, service: Path, suspended: Callable[[], float] = runtime_clock.suspended_seconds):
        self.service = service
        self.suspended = suspended
        self._lock = threading.Lock()
        self._aligned_at: float | None = None

    def __call__(self) -> None:
        with self._lock:
            suspended = self.suspended()
            if self._aligned_at is not None and suspended - self._aligned_at < SUSPEND_RESYNC_SECONDS:
                return
            result = _run([sys.executable, str(self.service), "sync-clock"], timeout=CLOCK_SYNC_TIMEOUT_SECONDS)
            if result is None:
                return  # not aligned: the next Work tries again
            if result.stdout.strip():
                _report(result.stdout.strip())
            self._aligned_at = suspended


def host_clock_sync(config: OwnerConfig) -> HostClockSync | None:
    """The pre-Work clock alignment for a loopback Host Temporal, if its service is installed."""
    service = _service(config)
    if _loopback(config) is None or not service.is_file():
        return None
    return HostClockSync(service)
