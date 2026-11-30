"""Git worktree helpers for committing <project>/spec changes inside Specs worktrees."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

from productforge.config import validate_project_id


async def _run_git(worktree: Path, *args: str) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(
        "git",
        "-C",
        str(worktree),
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout_b, stderr_b = await proc.communicate()
    return proc.returncode or 0, stdout_b, stderr_b


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace").strip()


def _parse_porcelain_z(raw: bytes) -> list[str]:
    """Parse `git status --porcelain=v1 -z -uall` output into affected repo-relative paths."""
    if not raw:
        return []
    tokens = raw.split(b"\x00")
    paths: list[str] = []
    idx = 0
    while idx < len(tokens):
        entry = tokens[idx]
        idx += 1
        if not entry:
            continue
        if len(entry) < 4:
            continue
        status_xy = entry[:2].decode("ascii", errors="replace")
        path_one = entry[3:].decode("utf-8", errors="surrogateescape")
        paths.append(path_one)
        # Renames and copies carry the original path in the next NUL-delimited token.
        if "R" in status_xy or "C" in status_xy:
            if idx < len(tokens) and tokens[idx]:
                path_two = tokens[idx].decode("utf-8", errors="surrogateescape")
                paths.append(path_two)
            idx += 1
    return paths


async def head_commit(worktree: str | Path) -> str:
    """Return the full HEAD commit SHA for a Git worktree."""
    wt = Path(worktree)
    code, out, err = await _run_git(wt, "rev-parse", "HEAD")
    if code != 0:
        raise RuntimeError(f"git rev-parse HEAD failed in {wt}: {_decode(err) or _decode(out)}")
    return _decode(out)


async def commit_spec_changes(
    worktree: str | Path,
    project: str,
    node: str,
    round_num: int,
    *,
    level: int | None = None,
    change: str = "",
) -> dict[str, Any]:
    """Verify writer scope and commit changes under <project>/spec, skipping if unchanged.

    Uses explicit file paths (never `git add -A`, `git add .`, `git add -u`, or `git commit -a`).
    """
    validate_project_id(project)
    wt = Path(worktree)
    if not wt.is_dir():
        raise RuntimeError(f"Specs worktree does not exist: {wt}")

    code, out, err = await _run_git(wt, "rev-parse", "--show-toplevel")
    if code != 0:
        raise RuntimeError(f"Not a Git worktree: {wt}: {_decode(err) or _decode(out)}")

    code, status_raw, err = await _run_git(wt, "status", "--porcelain=v1", "-z", "-uall")
    if code != 0:
        raise RuntimeError(f"git status failed in {wt}: {_decode(err)}")

    allowed_prefix = f"{project}/spec/"
    extra_paths: list[str] = []
    if level is not None:
        if type(level) is not int or level not in (0, 1, 2):
            raise ValueError("level must be 0, 1 or 2")
        extra_paths.append(f"{project}/levels/L{level}.md")
    if change:
        if not re.fullmatch(r"CR-[1-9][0-9]*", change):
            raise ValueError("change must be CR-<n>")
        extra_paths.append(f"{project}/changes/{change}.md")
    changed_paths = _parse_porcelain_z(status_raw)
    out_of_scope = [p for p in changed_paths if not p.startswith(allowed_prefix) and p not in extra_paths]
    if out_of_scope:
        raise RuntimeError(
            f"Writer node {node} modified paths outside {allowed_prefix}: {sorted(set(out_of_scope))}"
        )

    spec_paths = sorted(set(changed_paths))
    if not spec_paths:
        return {
            "committed": False,
            "commit": await head_commit(wt),
            "files": [],
        }

    # Stage only explicit changed/untracked/deleted paths under <project>/spec/.
    code, out, err = await _run_git(wt, "add", "--", *spec_paths)
    if code != 0:
        raise RuntimeError(f"git add failed in {wt}: {_decode(err) or _decode(out)}")

    code, staged_raw, err = await _run_git(
        wt, "diff", "--cached", "--name-only", "-z", "--", f"{project}/spec", *extra_paths
    )
    if code != 0:
        raise RuntimeError(f"git diff --cached failed in {wt}: {_decode(err)}")

    staged_files = sorted(
        tok.decode("utf-8", errors="surrogateescape")
        for tok in staged_raw.split(b"\x00")
        if tok
    )
    if not staged_files:
        return {
            "committed": False,
            "commit": await head_commit(wt),
            "files": [],
        }

    message = f"spec({project}): {node} r{round_num}"
    code, out, err = await _run_git(wt, "commit", "-m", message)
    if code != 0:
        raise RuntimeError(f"git commit failed in {wt}: {_decode(err) or _decode(out)}")

    return {
        "committed": True,
        "commit": await head_commit(wt),
        "files": staged_files,
    }
