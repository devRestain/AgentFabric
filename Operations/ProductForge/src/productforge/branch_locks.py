"""Host-local ownership of a BUILD integration branch and its rollback."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import subprocess

from operationkit.canonical import canonical, sha256

from productforge import config, work_records
from productforge.source_pin import _git


def _common(repo: str | Path) -> Path:
    return Path(os.fsdecode(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir",
                                 check=True).stdout.rstrip(b"\n"))).resolve()


@contextmanager
def _transaction(target: dict, root: Path | None):
    directory = config.work_root(root) / "branch-locks"
    if directory.resolve() != directory:
        raise ValueError("Branch-lock State must not traverse symlinks")
    key = sha256(canonical([str(_common(target["repo"])), target["integration_branch"]]))
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        path = directory / f"{key}.json"
        if path.is_symlink():
            raise ValueError("Branch-lock file must not be a symlink")
        held = json.loads(path.read_bytes()) if path.exists() else None
        yield fd, path, held
    finally:
        os.close(fd)


def change(target: dict, owner: dict, *, release: bool = False, stale: dict | None = None,
           root: Path | None = None) -> dict | None:
    """Acquire or release; return the contending owner if it was not acquired."""
    with _transaction(target, root) as (fd, path, held):
        if release:
            if held == owner:
                path.unlink()
                os.fsync(fd)
            return None
        if held not in (None, owner):
            # The Temporal describe ran outside the mutex. Reclaim only the
            # exact holder observed, not an intervening owner's lock.
            if stale is None or stale["holder"] != held:
                return held
            data = canonical(stale)
            work_records.publish_json(path.parent / "reclaimed" / path.stem / f"{sha256(data)}.json", data)
            path.unlink()
            os.fsync(fd)
        work_records.publish_json(path, canonical(owner))
        return None


def rollback(target: dict, owner: dict, before: str, failure_record: Path, *, root: Path | None = None) -> None:
    """Reset owned integrate output to its pre-merge commit, or record a refusal."""
    checkout, branch = Path(target["integration_worktree"]), target["integration_branch"]
    observed = None
    try:
        with _transaction(target, root) as (_, _, held):
            if held != owner:
                raise ValueError("WorkRun no longer holds the integration branch lock")
            top = _git(checkout, "rev-parse", "--show-toplevel", check=True).stdout.rstrip(b"\n")
            if (checkout.resolve() != checkout or os.fsdecode(top) != str(checkout)
                    or _common(checkout) != _common(target["repo"])):
                raise ValueError("Integration checkout no longer matches the admitted repository")
            ref = _git(checkout, "symbolic-ref", "HEAD", check=True).stdout.decode().strip()
            observed = _git(checkout, "rev-parse", "HEAD", check=True).stdout.decode().strip()
            if ref != f"refs/heads/{branch}":
                raise ValueError("Integration checkout is no longer on the admitted branch")
            if _git(checkout, "--no-replace-objects", "merge-base", "--is-ancestor", before, observed).returncode:
                raise ValueError("Integration head does not descend from the recorded pre-merge commit")
            # The checkout was clean before integration. This also clears an
            # unfinished conflict or tracked edits left by the integrator.
            _git(checkout, "--no-replace-objects", "reset", "--hard", before, check=True)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        data = canonical({"pre_merge": before, "observed_head": observed, "owner": owner, "reason": str(error)})
        work_records.publish_json(failure_record / f"{sha256(data)}.json", data)
        raise RuntimeError(f"Cannot roll back owned integration: {error}") from error
