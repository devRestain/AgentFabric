"""Shared test doubles for ProductForge unit tests (no providers, no network)."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from operationkit.limits import Decision

from productforge.hc_client import HcClient, normalize_status


# Throwaway repositories need no durable writes; fsync dominates their setup time.
os.environ.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.fsync", GIT_CONFIG_VALUE_0="none")


class FakeHc(HcClient):
    """In-memory HcClient test double (no real hc daemon or provider panes)."""

    def __init__(
        self,
        *,
        initial_pane: dict[str, Any] | None = None,
        screen: str = "Do you trust this folder? Press Enter to continue.",
        boot_status: dict[str, Any] | None = None,
        on_wait=None,
        on_send=None,
    ) -> None:
        self.panes: dict[str, dict[str, Any]] = {}
        if initial_pane is not None:
            self.panes[initial_pane["name"]] = dict(initial_pane)
        self.screen = screen
        self.boot_status = boot_status or {
            "app": "antigravity",
            "state": "blocked",
            "kind": "permission",
            "msg": "Trust this folder?",
        }
        self.launched: list[tuple[str, Path, list[str]]] = []
        self.prepared: list[Any] = []
        self.sent: list[str] = []
        self.wait_timeouts: list[int] = []
        self.send_timeouts: list[int] = []
        self.keys_pressed: list[tuple[str, tuple[str, ...]]] = []
        self.reads: list[str] = []
        self.killed: list[str] = []
        self.removed: list[str] = []
        self._on_wait = on_wait
        self._on_send = on_send

    async def get(self, pane: str) -> dict[str, Any] | None:
        return dict(self.panes[pane]) if pane in self.panes else None

    async def prepare_launch(self, launch, cwd: Path) -> None:
        # Every tested caller must reach the harness with its project's terms, or their recorded absence.
        brief, text, _ = launch.files[0]
        assert "\n# 이 프로젝트의 용어\n" in text or brief.parent.name.endswith("-none"), brief
        self.prepared.append(launch)

    async def run_bg(self, name: str, cwd: Path, command: list[str]) -> dict[str, Any]:
        self.launched.append((name, cwd, list(command)))
        self.panes[name] = {
            "name": name,
            "address": "t901",
            "state": "live",
            "status": dict(self.boot_status),
            "status_ms": 1000,
            "turn": 0,
        }
        return dict(self.panes[name])

    async def wait(self, pane: str, timeout: int = 20) -> tuple[int, dict[str, Any]]:
        self.wait_timeouts.append(timeout)
        if self._on_wait:
            self._on_wait(self, pane)
        info = self.panes[pane]
        st = normalize_status(info)
        reason = "timeout" if st.state == "working" else "status"
        return 0, {"reason": reason, "status": info.get("status"), "turn": info.get("turn")}

    async def send(
        self, pane: str, text: str, *, wait: bool = False, timeout: int = 20
    ) -> tuple[int, dict[str, Any]]:
        self.sent.append(text)
        self.send_timeouts.append(timeout)
        if self._on_send:
            self._on_send(self, pane, text)
        info = self.panes[pane]
        info["turn"] = (info.get("turn") or 0) + 1
        info["status"] = {"app": "antigravity", "state": "idle"}
        info["status_ms"] = (info.get("status_ms") or 1000) + 100
        return 0, {"reason": "status", "status": info["status"], "turn": info["turn"]}

    async def read(self, pane: str, lines: int = 0) -> str:
        self.reads.append(pane)
        return self.screen

    async def keys(self, pane: str, *key_names: str) -> None:
        self.keys_pressed.append((pane, key_names))
        self.panes[pane]["status"] = {"app": "antigravity", "state": "idle"}
        self.panes[pane]["status_ms"] = (self.panes[pane].get("status_ms") or 1000) + 50

    async def kill(self, pane: str) -> None:
        self.killed.append(pane)
        if pane in self.panes:
            self.panes[pane]["state"] = "finished"

    async def rm(self, pane: str) -> None:
        self.removed.append(pane)
        self.panes.pop(pane, None)


@pytest.fixture
def fake_hc_cls() -> type[FakeHc]:
    return FakeHc


@pytest.fixture(autouse=True)
def _offline_turn_usage(monkeypatch):
    """Feature turns read live provider usage before a launch; tests must not."""
    from productforge import spec_feature_nodes

    async def allow(ref, ahead):
        return Decision("allow", ref, None, (), datetime.now(UTC))

    monkeypatch.setattr(spec_feature_nodes, "decide_turn", allow)
