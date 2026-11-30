"""Tests for the <project>/spec Git commit Activity helper."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from productforge.git_ops import commit_spec_changes, head_commit


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def _init_specs_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test Author")
    _git(path, "config", "user.email", "test@example.invalid")
    (path / "AGENTS.md").write_text("# Specs\n", encoding="utf-8")
    _git(path, "add", "--", "AGENTS.md")
    _git(path, "commit", "-m", "init specs")
    return path


@pytest.mark.asyncio
async def test_commit_spec_changes_commits_and_skips_when_unchanged(tmp_path: Path) -> None:
    repo = _init_specs_repo(tmp_path / "specs-wt")
    initial_sha = await head_commit(repo)

    # Unchanged tree -> skip commit.
    skipped = await commit_spec_changes(repo, "demo", "draft", 1)
    assert skipped == {"committed": False, "commit": initial_sha, "files": []}
    assert _git(repo, "rev-list", "--count", "HEAD") == "1"

    # Writer creates a spec file -> commits with exact conventional message.
    spec_file = repo / "demo" / "spec" / "core.md"
    spec_file.parent.mkdir(parents=True)
    spec_file.write_text("## REQ-1: Core\n- AC-1-1: Works\n  - Verify: `true`\n", encoding="utf-8")

    committed = await commit_spec_changes(repo, "demo", "draft", 1)
    assert committed["committed"] is True
    assert committed["commit"] != initial_sha
    assert committed["files"] == ["demo/spec/core.md"]
    assert _git(repo, "log", "-1", "--pretty=%s") == "spec(demo): draft r1"
    assert _git(repo, "status", "--porcelain") == ""

    # Idempotent retry right after commit -> skips and returns the same SHA.
    retry = await commit_spec_changes(repo, "demo", "draft", 1)
    assert retry == {"committed": False, "commit": committed["commit"], "files": []}
    assert _git(repo, "rev-list", "--count", "HEAD") == "2"

    # Writer deletes a spec file and adds another -> commits both cleanly.
    spec_file.unlink()
    spec_two = repo / "demo" / "spec" / "v2.md"
    spec_two.write_text("## REQ-1: V2\n", encoding="utf-8")
    revised = await commit_spec_changes(repo, "demo", "revise", 2)
    assert revised["committed"] is True
    assert revised["files"] == ["demo/spec/core.md", "demo/spec/v2.md"]
    assert _git(repo, "log", "-1", "--pretty=%s") == "spec(demo): revise r2"
    assert _git(repo, "status", "--porcelain") == ""


@pytest.mark.asyncio
async def test_commit_spec_changes_rejects_out_of_scope_files(tmp_path: Path) -> None:
    repo = _init_specs_repo(tmp_path / "specs-wt")
    initial_sha = await head_commit(repo)

    spec_file = repo / "demo" / "spec" / "core.md"
    spec_file.parent.mkdir(parents=True)
    spec_file.write_text("## REQ-1: Core\n", encoding="utf-8")

    bad_file = repo / "demo" / "questions" / "Q-1.md"
    bad_file.parent.mkdir(parents=True)
    bad_file.write_text("writer must not write question files\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="outside demo/spec/"):
        await commit_spec_changes(repo, "demo", "draft", 1)

    # No commit was made.
    assert await head_commit(repo) == initial_sha
    assert _git(repo, "rev-list", "--count", "HEAD") == "1"
