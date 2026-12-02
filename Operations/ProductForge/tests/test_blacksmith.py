"""Tests for the tracked blacksmith Hermes profile settings tool (no real Hermes)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from productforge import blacksmith as bs


def test_overlay_is_complete_and_substitutes_the_live_root() -> None:
    profile, opt_out, settings = bs.load_overlay(Path("/srv/AgentFabric"))
    assert profile == "blacksmith" and opt_out
    by_key = {s.key: s.value for s in settings}
    assert by_key["model.default"] == "gpt-6.2-sol"
    assert by_key["skills.external_dirs"] == [
        "/srv/AgentFabric/Operations/ProductForge/.agents/skills", "~/.agents/skills"]
    assert by_key["skills.auto_load"] == ["herdr-core", "productforge-mode"]
    assert by_key["memory.memory_enabled"] is False
    assert "delegation" in by_key["agent.disabled_toolsets"]
    assert all(s.why.strip() for s in settings)


def test_worktree_roots_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="task worktree"):
        bs.live_root(tmp_path / "Tmp" / "worktrees" / "Operations" / "ProductForge")
    assert bs.live_root(tmp_path) == tmp_path.resolve()


@pytest.fixture
def fake_profile(tmp_path: Path, monkeypatch):
    store: dict[str, object] = {"model.default": "gpt-6.1-sol"}
    calls: list[tuple[str, ...]] = []
    home = tmp_path / "profiles" / "blacksmith"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text("model: {}\n")

    def hermes(profile: str, *args: str):
        calls.append(args)
        if args[:2] == ("config", "get"):
            if args[2] not in store:
                return subprocess.CompletedProcess(args, 0, f"Config key not set: {args[2]}\n", "")
            return subprocess.CompletedProcess(args, 0, yaml.safe_dump(store[args[2]]), "")
        if args[:2] == ("config", "set"):
            value = args[3]
            try:
                value = json.loads(value)
            except ValueError:
                pass
            store[args[2]] = value
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[:2] == ("skills", "opt-out"):
            (home / ".no-bundled-skills").write_text("")
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(args)

    src = tmp_path / "src"
    src.mkdir()
    (src / "SOUL.md").write_text("soul")
    (src / "blacksmith").write_text("#!/bin/sh\n")
    sources = {
        "SOUL.md": (src / "SOUL.md", home / "SOUL.md", 0o600),
        "launcher": (src / "blacksmith", tmp_path / "bin" / "blacksmith", 0o755),
    }
    monkeypatch.setattr(bs, "_hermes", hermes)
    monkeypatch.setattr(bs, "profile_dir", lambda profile: home)
    monkeypatch.setattr(bs, "_sources", lambda: sources)
    return store, calls, home, tmp_path


def test_check_apply_check(fake_profile) -> None:
    store, calls, home, root = fake_profile
    problems = bs.check(root)
    assert "model.default: 'gpt-6.1-sol' != 'gpt-6.2-sol'" in problems
    assert "bundled skills: not opted out" in problems
    assert any(p.startswith("SOUL.md:") for p in problems)

    done = bs.apply(root)
    assert done[0].startswith("backup ")
    backup = Path(done[0].split(" ", 1)[1])
    assert (backup / "config.yaml").read_text() == "model: {}\n"
    assert "set model.default" in done and "bundled skills opted out" in done
    assert "installed SOUL.md" in done and "installed launcher" in done
    assert (home / "SOUL.md").stat().st_mode & 0o777 == 0o600
    assert bs.check(root) == []

    calls.clear()
    assert bs.apply(root)[1:] == []  # nothing left to change
    assert not [c for c in calls if c[:2] == ("config", "set")]


def test_refused_key_stops_apply(fake_profile, monkeypatch) -> None:
    store, calls, home, root = fake_profile
    original = bs._hermes

    def refusing(profile: str, *args: str):
        if args[:2] == ("config", "set") and args[2] == "agent.reasoning_effort":
            return subprocess.CompletedProcess(args, 1, "", "unknown key")
        return original(profile, *args)

    monkeypatch.setattr(bs, "_hermes", refusing)
    with pytest.raises(RuntimeError, match="agent.reasoning_effort failed: unknown key"):
        bs.apply(root)
