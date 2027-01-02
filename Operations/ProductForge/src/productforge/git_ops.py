"""Git worktree helpers for Specs and build targets."""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
from typing import Any
from weakref import WeakKeyDictionary


class GitInputError(ValueError, RuntimeError):
    """Git state definitively does not match the admitted input."""


async def _run_git(worktree: Path, *args: str) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(
        "git",
        "--no-replace-objects",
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


async def current_branch(worktree: str | Path) -> str:
    """Return the current branch name (or 'HEAD' when detached) for a Git worktree."""
    wt = Path(worktree)
    code, out, err = await _run_git(wt, "rev-parse", "--abbrev-ref", "HEAD")
    if code != 0:
        raise RuntimeError(
            f"git rev-parse --abbrev-ref HEAD failed in {wt}: {_decode(err) or _decode(out)}"
        )
    return _decode(out)


async def resolve_commit(worktree: str | Path, rev: str) -> str | None:
    """Resolve a revision to a full 40-char commit SHA, or None if it does not exist."""
    wt = Path(worktree)
    code, out, _ = await _run_git(wt, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    if code != 0:
        return None
    sha = _decode(out)
    return sha if sha else None


async def resolve_reachable_commit_sha(worktree: str | Path, reported: str | None) -> str | None:
    """Resolve an unambiguous object prefix, not a same-named ref or a tag."""
    if not reported or not re.fullmatch(r"[0-9a-fA-F]{7,40}", reported):
        return None
    code, out, _ = await _run_git(Path(worktree), "rev-parse", f"--disambiguate={reported.lower()}")
    matches = _decode(out).splitlines()
    if code or len(matches) != 1 or not re.fullmatch(r"[0-9a-f]{40}", matches[0]):
        return None
    sha = matches[0]
    if await resolve_commit(worktree, sha) != sha or not await is_ancestor(worktree, sha):
        return None
    return sha


async def branch_exists(repo: str | Path, branch: str) -> bool:
    """Return True when refs/heads/<branch> exists in repo."""
    code, _, _ = await _run_git(Path(repo), "show-ref", "--verify", "--quiet", f"refs/heads/{branch}")
    return code == 0


async def is_ancestor(worktree: str | Path, ancestor: str, descendant: str = "HEAD") -> bool:
    """Return True when ancestor is reachable from descendant."""
    wt = Path(worktree)
    code, out, err = await _run_git(wt, "merge-base", "--is-ancestor", ancestor, descendant)
    if code == 0:
        return True
    if code == 1:
        return False
    raise RuntimeError(
        f"git merge-base --is-ancestor {ancestor} {descendant} failed in {wt}: {_decode(err) or _decode(out)}"
    )


async def merge_head(worktree: str | Path) -> str | None:
    """Return the MERGE_HEAD commit SHA if a merge is in progress, else None."""
    wt = Path(worktree)
    code, out, _ = await _run_git(wt, "rev-parse", "--verify", "--quiet", "MERGE_HEAD")
    if code != 0:
        return None
    sha = _decode(out)
    return sha if sha else None


async def has_merge_in_progress(worktree: str | Path) -> bool:
    """Return True when a Git merge is currently in progress in worktree."""
    return await merge_head(worktree) is not None


async def unmerged_files(worktree: str | Path) -> list[str]:
    """Return sorted repo-relative paths of currently conflicted (unmerged) files."""
    wt = Path(worktree)
    code, raw, err = await _run_git(wt, "diff", "--name-only", "--diff-filter=U", "-z")
    if code != 0:
        raise RuntimeError(f"git diff --diff-filter=U failed in {wt}: {_decode(err)}")
    return sorted(
        tok.decode("utf-8", errors="surrogateescape")
        for tok in raw.split(b"\x00")
        if tok
    )


async def is_worktree_clean(worktree: str | Path) -> bool:
    """Return True when worktree has no staged, unstaged, or untracked changes."""
    wt = Path(worktree)
    code, raw, err = await _run_git(wt, "status", "--porcelain=v1", "-z", "-uall")
    if code != 0:
        raise RuntimeError(f"git status failed in {wt}: {_decode(err)}")
    return not _parse_porcelain_z(raw)


async def _reach_base(wt: Path, branch: str, base: str) -> None:
    if await is_ancestor(wt, base, "HEAD"):
        return
    if not await is_ancestor(wt, "HEAD", base) or not await is_worktree_clean(wt):
        raise RuntimeError(f"Task worktree {wt} (branch {branch!r}) does not descend from base commit {base}")
    code, out, err = await _run_git(wt, "merge", "--ff-only", base)
    if code != 0:
        raise RuntimeError(f"git merge --ff-only {base} failed in {wt}: {_decode(err) or _decode(out)}")


async def set_aside_task_branch(repo: str | Path, branch: str, worktree: str | Path, base: str) -> str:
    """Keep a clean leftover branch with commits outside `base` under another name, so a new run starts fresh.

    Call this only before the current run's writers start. Return the kept branch name, or "" if nothing moved.
    """
    repo_p, wt = Path(repo), Path(worktree)
    if not await branch_exists(repo_p, branch):
        return ""
    # Reusing a branch at base must not turn an earlier Work's dirty files into this Work's draft.
    if wt.exists() and (await current_branch(wt) != branch or not await is_worktree_clean(wt)):
        raise RuntimeError(f"Task worktree {wt} is not a clean checkout of {branch!r}; its work cannot be set aside")
    if await is_ancestor(repo_p, f"refs/heads/{branch}", base):
        return ""
    if wt.exists():
        code, out, err = await _run_git(repo_p, "worktree", "remove", str(wt))
        if code != 0:
            raise RuntimeError(f"git worktree remove {wt} failed: {_decode(err) or _decode(out)}")
    tip = await resolve_commit(repo_p, f"refs/heads/{branch}")
    kept = f"{branch}-kept-{tip[:12]}"
    code, out, err = await _run_git(repo_p, "branch", "-m", branch, kept)
    if code != 0:
        raise RuntimeError(f"git branch -m {branch} {kept} failed: {_decode(err) or _decode(out)}")
    return kept


_worktree_locks: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[Path, asyncio.Lock]] = WeakKeyDictionary()


async def ensure_task_worktree(
    repo: str | Path,
    branch: str,
    worktree: str | Path,
    base_commit: str,
) -> dict[str, Any]:
    """Create or reconcile one task worktree at a time per repository.

    Git reads every linked worktree while it adds one, and fails on a neighbour that is only half written.
    """
    locks = _worktree_locks.setdefault(asyncio.get_running_loop(), {})
    async with locks.setdefault(Path(repo).resolve(), asyncio.Lock()):
        return await _ensure_task_worktree(repo, branch, worktree, base_commit)


async def _ensure_task_worktree(
    repo: str | Path,
    branch: str,
    worktree: str | Path,
    base_commit: str,
) -> dict[str, Any]:
    """Create or reconcile a task branch and linked worktree from base_commit.

    Never destroys existing work on the expected branch; fails if an unrelated
    directory or branch occupies the target worktree path. A clean branch whose
    commits are all in base_commit holds no work of its own, for example after a
    run that stopped once it had merged; it moves forward to base_commit.
    """
    repo_p = Path(repo)
    wt = Path(worktree)
    if not repo_p.is_dir():
        raise GitInputError(f"Target repository does not exist: {repo_p}")
    base_full = await resolve_commit(repo_p, base_commit)
    if base_full is None:
        raise GitInputError(f"Base commit {base_commit!r} does not exist in {repo_p}")

    if wt.exists():
        if not (wt / ".git").exists():
            raise GitInputError(f"Task worktree path exists but is not a Git worktree: {wt}")
        code, top_out, err = await _run_git(wt, "rev-parse", "--show-toplevel")
        if code != 0:
            raise RuntimeError(f"Not a valid Git worktree at {wt}: {_decode(err) or _decode(top_out)}")
        if Path(_decode(top_out)).resolve() != wt.resolve():
            raise RuntimeError(
                f"Existing directory {wt} is nested inside another worktree ({_decode(top_out)})"
            )
        actual_branch = await current_branch(wt)
        if actual_branch != branch:
            raise GitInputError(
                f"Task worktree {wt} is on branch {actual_branch!r}, expected {branch!r}"
            )
        await _reach_base(wt, branch, base_full)
        return {
            "created": False,
            "reconciled": True,
            "branch": branch,
            "worktree": str(wt.resolve()),
            "head": await head_commit(wt),
        }

    wt.parent.mkdir(parents=True, exist_ok=True)
    if await branch_exists(repo_p, branch):
        if not (await is_ancestor(repo_p, base_full, f"refs/heads/{branch}")
                or await is_ancestor(repo_p, f"refs/heads/{branch}", base_full)):
            raise RuntimeError(
                f"Existing branch {branch!r} does not descend from base commit {base_full}"
            )
        code, out, err = await _run_git(repo_p, "worktree", "add", str(wt), branch)
        if code != 0:
            raise RuntimeError(
                f"git worktree add {wt} {branch} failed: {_decode(err) or _decode(out)}"
            )
        await _reach_base(wt, branch, base_full)
        return {
            "created": False,
            "reconciled": True,
            "branch": branch,
            "worktree": str(wt.resolve()),
            "head": await head_commit(wt),
        }

    code, out, err = await _run_git(repo_p, "worktree", "add", "-b", branch, str(wt), base_full)
    if code != 0:
        raise RuntimeError(
            f"git worktree add -b {branch} {wt} {base_full} failed: {_decode(err) or _decode(out)}"
        )
    return {
        "created": True,
        "reconciled": False,
        "branch": branch,
        "worktree": str(wt.resolve()),
        "head": await head_commit(wt),
    }


async def prepare_task_dependencies(
    worktree: str | Path,
    base_commit: str,
    dependency_branches: list[str],
    *,
    expected_heads: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Merge dependencies once and derive the worker's start from first-parent history.

    Before the worker starts, first-parent commits can only be our dependency
    merges. This also identifies partially completed preparation after a crash;
    once every dependency is reachable, later commits belong to the worker.
    """
    wt = Path(worktree)
    base = await resolve_commit(wt, base_commit)
    if base is None:
        raise RuntimeError(f"Base commit {base_commit!r} not found in {wt}")
    dependencies: list[tuple[str, str]] = []
    for branch in dependency_branches:
        sha = await resolve_commit(wt, f"refs/heads/{branch}")
        if sha is None or (expected_heads is not None and expected_heads.get(branch) != sha):
            raise GitInputError(f"Dependency branch {branch!r} is missing or differs from the reviewed head")
        dependencies.append((branch, sha))

    if not dependencies:
        return {"ok": True, "start_commit": base}

    dependency_heads = {sha for _, sha in dependencies}
    pending = await merge_head(wt)
    if pending is not None:
        if pending not in dependency_heads:
            raise RuntimeError(f"Unexpected merge in progress in task worktree {wt}")
        await abort_merge(wt)

    code, out, err = await _run_git(
        wt, "rev-list", "--first-parent", "--reverse", "--parents", f"{base}..HEAD"
    )
    if code != 0:
        raise RuntimeError(f"Cannot read task preparation history in {wt}: {_decode(err)}")

    cursor = base
    for line in [*_decode(out).splitlines(), ""]:
        contains_all = True
        for sha in dependency_heads:
            if not await is_ancestor(wt, sha, cursor):
                contains_all = False
                break
        if contains_all:
            return {"ok": True, "start_commit": cursor}
        if not line:
            break
        commit, *parents = line.split()
        if len(parents) != 2 or parents[0] != cursor or parents[1] not in dependency_heads:
            raise RuntimeError(f"Cannot reconcile dependency preparation with existing task work in {wt}")
        cursor = commit

    if not await is_worktree_clean(wt):
        raise GitInputError(f"Cannot merge dependencies into dirty task worktree {wt}")
    for branch, sha in dependencies:
        if await is_ancestor(wt, sha):
            continue
        code, out, err = await _run_git(wt, "merge", "--no-ff", "--no-edit", sha)
        if code != 0:
            if not await has_merge_in_progress(wt):
                raise RuntimeError(f"Dependency merge failed in {wt}: {_decode(err) or _decode(out)}")
            conflicts = await unmerged_files(wt)
            await abort_merge(wt)
            return {
                "ok": False,
                "start_commit": None,
                "conflicted_files": conflicts,
                "error": f"Dependency branch {branch!r} conflicts: {', '.join(conflicts)}",
            }
    return {"ok": True, "start_commit": await head_commit(wt)}


def _strip_dot_slash(raw: str) -> str:
    while raw.startswith("./"):
        raw = raw[2:]
    return raw


def _path_in_scope(path: str, scope_entry: str) -> bool:
    norm_path = _strip_dot_slash(path)
    if not norm_path or norm_path.startswith("/") or ".." in Path(norm_path).parts:
        return False
    norm_scope = _strip_dot_slash(scope_entry)
    if norm_scope.endswith("/"):
        return norm_path.startswith(norm_scope)
    return norm_path == norm_scope


def find_scope_violations(changed_paths: list[str], scope: list[str]) -> list[str]:
    """Return sorted changed paths not covered by any entry in scope.

    Directory scope entries end with '/'; all other entries match exact relative file paths.
    """
    violations: list[str] = []
    for raw_path in changed_paths:
        if not any(_path_in_scope(raw_path, entry) for entry in scope):
            violations.append(raw_path)
    return sorted(set(violations))


async def verify_task_branch(
    worktree: str | Path,
    *,
    base_commit: str,
    claimed_commits: list[str],
    scope: list[str],
    exact: bool = False,
) -> dict[str, Any]:
    """Verify claimed commits exist on the task branch after base_commit and check path scope."""
    wt = Path(worktree)
    branch_head = await head_commit(wt)
    base_full = await resolve_commit(wt, base_commit)
    if base_full is None:
        raise RuntimeError(f"Base commit {base_commit!r} not found in {wt}")

    verified_commits: list[str] = []
    missing_commits: list[str] = []
    for sha in claimed_commits:
        full = await resolve_commit(wt, sha)
        if full is None:
            missing_commits.append(sha)
            continue
        if (
            full != base_full
            and await is_ancestor(wt, base_full, full)
            and await is_ancestor(wt, full, branch_head)
        ):
            verified_commits.append(full)
        else:
            missing_commits.append(sha)

    code, diff_raw, err = await _run_git(wt, "diff", "--no-renames", "--name-only", "-z", f"{base_full}..{branch_head}")
    if code != 0:
        raise RuntimeError(f"git diff --name-only failed in {wt}: {_decode(err)}")
    changed_paths = sorted(
        {
            tok.decode("utf-8", errors="surrogateescape")
            for tok in diff_raw.split(b"\x00")
            if tok
        }
    )
    audited_paths = changed_paths
    if exact:
        code, history, err = await _run_git(wt, "rev-list", "--reverse", "--parents", f"{base_full}..{branch_head}")
        if code:
            raise RuntimeError(f"Cannot audit implementation commits in {wt}: {_decode(err)}")
        parent = base_full
        audited = set(changed_paths)
        for line in _decode(history).splitlines():
            commit, *parents = line.split()
            if parents != [parent] or commit not in verified_commits:
                missing_commits.append(commit)
            parent = commit
            code, paths, err = await _run_git(wt, "diff-tree", "--no-commit-id", "--no-renames", "--name-only", "-r", "-z", commit)
            if code:
                raise RuntimeError(f"Cannot audit paths of {commit}: {_decode(err)}")
            audited.update(path.decode("utf-8", errors="replace") for path in paths.split(b"\0") if path)
        audited_paths = sorted(audited)
    scope_violations = find_scope_violations(audited_paths, scope)
    return {
        "branch_head": branch_head,
        "verified_commits": verified_commits,
        "missing_commits": missing_commits,
        "changed_paths": changed_paths,
        "scope_violations": scope_violations,
    }


async def merge_task_branch(
    integration_worktree: str | Path,
    branch: str,
    *,
    message: str,
    expected_head: str | None = None,
) -> dict[str, Any]:
    """Merge an exact task commit with --no-ff; leave conflicts in progress."""
    wt = Path(integration_worktree)
    branch_head = await resolve_commit(wt, f"refs/heads/{branch}" if expected_head is not None else branch)
    if branch_head is None or (expected_head is not None and branch_head != expected_head):
        raise GitInputError(f"Task branch {branch!r} is missing or differs from the reviewed head")

    if await is_ancestor(wt, branch_head, "HEAD"):
        return {
            "merged": True,
            "already_merged": True,
            "conflicted": False,
            "resumed": False,
            "conflicted_files": [],
            "commit": await head_commit(wt),
            "branch_head": branch_head,
        }

    in_progress = await merge_head(wt)
    if in_progress is not None:
        if in_progress == branch_head:
            return {
                "merged": False,
                "already_merged": False,
                "conflicted": True,
                "resumed": True,
                "conflicted_files": await unmerged_files(wt),
                "commit": await head_commit(wt),
                "branch_head": branch_head,
            }
        raise RuntimeError(
            f"Unexpected merge already in progress in {wt} (MERGE_HEAD={in_progress}, expected {branch_head})"
        )

    code, out, err = await _run_git(wt, "merge", "--no-ff", "-m", message, branch_head)
    if code == 0:
        return {
            "merged": True,
            "already_merged": False,
            "conflicted": False,
            "resumed": False,
            "conflicted_files": [],
            "commit": await head_commit(wt),
            "branch_head": branch_head,
        }

    if await has_merge_in_progress(wt):
        return {
            "merged": False,
            "already_merged": False,
            "conflicted": True,
            "resumed": False,
            "conflicted_files": await unmerged_files(wt),
            "commit": await head_commit(wt),
            "branch_head": branch_head,
            "stderr": _decode(err) or _decode(out),
        }

    raise RuntimeError(
        f"git merge --no-ff {branch} failed in {wt}: {_decode(err) or _decode(out)}"
    )


async def has_merge_parents(worktree: str | Path, commit: str, first: str, second: str) -> bool:
    code, out, _ = await _run_git(Path(worktree), "rev-list", "--parents", "-n", "1", commit)
    return not code and _decode(out).split() == [commit, first, second]


async def verify_merge_resolution(worktree: str | Path, commit: str, first: str, second: str, files: list[str]) -> None:
    wt = Path(worktree)
    if not await has_merge_parents(wt, commit, first, second):
        raise RuntimeError("Conflict resolution must be the merge of the exact reviewed commit into the prior head")
    code, out, err = await _run_git(wt, "show", "--remerge-diff", "--no-renames", "--format=", "--name-only", "-z", commit)
    if code:
        raise RuntimeError(f"Cannot verify conflict resolution: {_decode(err)}")
    changed = {path.decode("utf-8", errors="replace") for path in out.split(b"\0") if path}
    if changed - set(files):
        raise RuntimeError("Integrator changed files outside the recorded conflict set")


async def abort_merge(integration_worktree: str | Path) -> bool:
    """Abort an in-progress merge in integration_worktree if MERGE_HEAD exists."""
    wt = Path(integration_worktree)
    if not await has_merge_in_progress(wt):
        return False
    code, out, err = await _run_git(wt, "merge", "--abort")
    if code != 0:
        raise RuntimeError(f"git merge --abort failed in {wt}: {_decode(err) or _decode(out)}")
    return True


async def diff_between(
    worktree: str | Path,
    base_commit: str,
    head_ref: str = "HEAD",
    *,
    max_chars: int = 0,
) -> str:
    """Return unified diff between base_commit and head_ref in worktree."""
    wt = Path(worktree)
    code, out, err = await _run_git(wt, "-c", "core.quotePath=false", "diff", f"{base_commit}..{head_ref}")
    if code != 0:
        raise RuntimeError(
            f"git diff {base_commit}..{head_ref} failed in {wt}: {_decode(err) or _decode(out)}"
        )
    text = out.decode("utf-8", errors="replace")
    if max_chars > 0 and len(text) > max_chars:
        return text[:max_chars] + "\n...[diff truncated]\n"
    return text
