"""Opt-in Host Temporal startup for the Owner's LaunchAgent path."""

from __future__ import annotations

import shlex
import shutil
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit

from .config import OwnerConfig


def _report(message: str) -> None:
    print(f"knowledgeos host temporal: {message}", file=sys.stderr, flush=True)


def _run(argv: list[str], timeout: float) -> bool:
    try:
        subprocess.run(argv, check=True, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as error:
        detail = str(error)
        if isinstance(error, subprocess.CalledProcessError):
            detail += ": " + (error.stderr or error.stdout or "").strip()
        _report(f"{shlex.join(argv)}: {detail}")
        return False
    return True


def _listening(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.25):
            return True
    except OSError:
        return False


def start_host_temporal(config: OwnerConfig) -> None:
    """Best effort only: failures remain visible and never replace Owner diagnostics."""
    address = config.settings.get("runtime", {}).get("address", "127.0.0.1:7233")
    try:
        target = urlsplit("//" + address)
        host, port = target.hostname, target.port or 7233
        if host not in ("127.0.0.1", "localhost", "::1"):
            return
    except (TypeError, ValueError) as error:
        _report(f"cannot parse runtime address {address!r}: {error}")
        return
    if _listening(host, port):
        return
    service = config.root.parents[1] / "Runtimes" / "Temporal-runtime" / "service.py"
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
