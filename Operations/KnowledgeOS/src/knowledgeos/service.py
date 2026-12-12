"""Owner LaunchAgent (``knowledgeos install service``; Blueprint §3.3, capability C11).

The on-demand macOS user service loads into ``gui/<uid>`` but neither runs at load
nor restarts (``RunAtLoad`` and ``KeepAlive`` false). Obsidian starts and stops it with
``launchctl kickstart`` / ``kill``. Pi uses the absolute Node/CLI paths in the Owner config;
the plist carries no harness environment or credentials.
"""

from __future__ import annotations

import contextlib
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from .config import OwnerConfig

LABEL = "com.agentfabric.knowledgeos.owner"
LABEL_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SYSTEM_PATH = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
LAUNCHCTL_TIMEOUT = 60.0
# ``launchctl bootout`` of a service that is not loaded: 3 (no such process) or 113 (service not found).
NOT_LOADED = (3, 113)


class ServiceError(Exception):
    pass


def default_plist(label: str) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"


def build_plist(config: OwnerConfig, config_path: Path, label: str) -> dict[str, Any]:
    logs = config.runtime / "logs"
    # Keep host recipe discovery (e.g. colima/docker); pi launch has a separate environment.
    paths = (*os.environ.get("PATH", "").split(os.pathsep), *SYSTEM_PATH)
    environment = {"PATH": os.pathsep.join(dict.fromkeys(path for path in paths if os.path.isabs(path)))}
    return {
        "Label": label,
        "ProgramArguments": [
            os.path.abspath(sys.executable), "-m", "knowledgeos.cli", "serve", "--config", str(config_path),
            "--start-host-temporal",
        ],
        "RunAtLoad": False,
        "KeepAlive": False,
        "ProcessType": "Interactive",
        "StandardOutPath": str(logs / "owner.out.log"),
        "StandardErrorPath": str(logs / "owner.err.log"),
        "EnvironmentVariables": environment,
    }


def _write_plist(path: Path, document: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(plistlib.dumps(document))
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def _launchctl(argv: list[str]) -> dict[str, Any]:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=LAUNCHCTL_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        return {"argv": argv, "returncode": None, "output": f"{type(error).__name__}: {error}"}
    return {"argv": argv, "returncode": done.returncode, "output": (done.stdout + done.stderr).strip()}


def install(
    config: OwnerConfig,
    config_path: Path,
    *,
    label: str = LABEL,
    plist: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Write the plist, then replace any loaded service of this label with the new definition.

    The service ends loaded and not running. ``dry_run`` reports the plist and ``launchctl``
    argv without writing or invoking anything.
    """
    if not LABEL_PATTERN.fullmatch(label):
        raise ServiceError(f"invalid launchd label {label!r}")
    document = build_plist(config, config_path, label)
    path = Path(plist).expanduser().resolve() if plist else default_plist(label)
    domain = f"gui/{os.getuid()}"
    steps = [["launchctl", "bootout", f"{domain}/{label}"], ["launchctl", "bootstrap", domain, str(path)]]
    report: dict[str, Any] = {
        "target": "service", "dry_run": dry_run, "ok": True, "label": label,
        "plist_path": str(path), "plist": document, "launchctl": [{"argv": argv} for argv in steps],
    }
    if dry_run:
        return report
    if shutil.which("launchctl") is None:
        raise ServiceError("installing the Owner service needs launchctl on PATH (macOS)")
    os.makedirs(config.runtime / "logs", mode=0o700, exist_ok=True)
    _write_plist(path, document)
    bootout = _launchctl(steps[0])
    report["launchctl"] = [bootout]
    report["was_loaded"] = bootout["returncode"] == 0
    if bootout["returncode"] != 0 and bootout["returncode"] not in NOT_LOADED:
        report["ok"] = False
        return report
    bootstrap = _launchctl(steps[1])
    report["launchctl"].append(bootstrap)
    report["loaded"] = report["ok"] = bootstrap["returncode"] == 0
    return report
