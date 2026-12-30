"""Per-harness provider slots: a lease per provider pane, counted within one project.

A lease is a file named after the pane under
`States/Operations/productforge/provider-slots/<project>/<harness>/` and is free when its pane is not live
(and not just being launched). `max_panes` 0 means the harness is not slot-limited.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import os
import time
from pathlib import Path
from typing import Any, AsyncIterator

from productforge.config import state_root, validate_project_id

SLOT_GRACE_SECS = 180.0  # a lease whose pane does not exist yet is still launching for this long
SLOT_POLL_SECS = 5.0


_project = ""  # set once by the furnace, which serves a single project


def use_project(project: str) -> None:
    """Count this process's slots separately from other projects' furnaces."""
    global _project
    _project = validate_project_id(project)


def slots_dir(root: Path | None = None) -> Path:
    return state_root(root) / "provider-slots" / _project


@contextlib.asynccontextmanager
async def _slot_lock(harness: str, root: Path | None, *, poll: float = 0.02, timeout: float = 30.0) -> AsyncIterator[None]:
    """Exclusive fcntl lock for one harness's leases in this project (never blocks the event loop)."""
    base = slots_dir(root)
    base.mkdir(parents=True, exist_ok=True)
    fd = os.open(base / f"{harness}.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"provider slot lock for {harness} is held too long")
                await asyncio.sleep(poll)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _lease_files(harness: str, root: Path | None) -> list[Path]:
    directory = slots_dir(root) / harness
    return sorted(directory.glob("*.json")) if directory.is_dir() else []


def _read_lease(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_lease(harness: str, pane: str, root: Path | None, extra: dict[str, Any]) -> Path:
    directory = slots_dir(root) / harness
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{pane}.json"
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"pane": pane, "harness": harness, "acquired_at": time.time(), **extra}, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)
    return path


async def _lease_live(hc: Any, lease: dict[str, Any], *, grace: float) -> bool:
    info = await hc.get(str(lease.get("pane")))
    if info is not None:
        return info.get("state") == "live"
    return time.time() - float(lease.get("acquired_at") or 0) < grace


async def try_acquire_slot(
    hc: Any,
    harness: str,
    max_panes: int,
    pane: str,
    *,
    root: Path | None = None,
    grace: float = SLOT_GRACE_SECS,
    owner: dict[str, Any] | None = None,
) -> bool:
    """One non-blocking attempt to hold a slot for `pane`; reclaims leases of panes that are gone.

    Returns True when `pane` holds a lease afterwards (already holding one counts). A harness
    with `max_panes` 0 is not slot-limited and never leases.
    """
    if max_panes <= 0:
        return True
    async with _slot_lock(harness, root):
        live = 0
        mine = False
        for path in _lease_files(harness, root):
            lease = _read_lease(path)
            if lease is None:
                path.unlink(missing_ok=True)
                continue
            if lease.get("pane") == pane:
                mine = True
                continue
            if await _lease_live(hc, lease, grace=grace):
                live += 1
            else:
                path.unlink(missing_ok=True)
        if mine:
            return True
        if live >= max_panes:
            return False
        _write_lease(harness, pane, root, owner or {})
        return True


async def adopt_slot(harness: str, max_panes: int, pane: str, *, root: Path | None = None) -> None:
    """Record a lease for an already-live pane found on reconcile (never waits, may exceed the cap)."""
    if max_panes <= 0:
        return
    async with _slot_lock(harness, root):
        if not (slots_dir(root) / harness / f"{pane}.json").exists():
            _write_lease(harness, pane, root, {"adopted": True})


def release_slot(harness: str, pane: str, *, root: Path | None = None) -> None:
    (slots_dir(root) / harness / f"{pane}.json").unlink(missing_ok=True)


def release_pane(pane: str, *, root: Path | None = None) -> None:
    """Free the lease of a closed pane whose harness the caller does not know."""
    for lease in slots_dir(root).glob(f"*/{pane}.json"):
        lease.unlink(missing_ok=True)


async def slots_ahead(hc: Any, harness: str, pane: str, *, root: Path | None = None, grace: float = SLOT_GRACE_SECS) -> int:
    """Count live leases taken before `pane`'s in every project; the projects share one provider account."""
    leases = [lease for path in slots_dir(root).parent.glob(f"*/{harness}/*.json") if (lease := _read_lease(path))]
    mine = next((float(lease["acquired_at"]) for lease in leases if lease.get("pane") == pane), time.time())
    return sum([lease.get("pane") != pane and float(lease.get("acquired_at") or 0) <= mine
                and await _lease_live(hc, lease, grace=grace) for lease in leases])


def slot_usage(harness: str, root: Path | None = None) -> list[str]:
    """Panes currently holding a lease (liveness is not checked)."""
    return [str(lease.get("pane")) for lease in (_read_lease(p) for p in _lease_files(harness, root)) if lease]
