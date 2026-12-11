"""Host-local ownership of a BUILD integration branch and its rollback."""

from contextlib import contextmanager
from datetime import datetime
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


def _record(path: Path, content: dict) -> None:
    data = canonical(content)
    work_records.publish_json(path / f"{sha256(data)}.json", data)


def _checkout(target: dict) -> Path:
    checkout = Path(target["integration_worktree"])
    top = _git(checkout, "rev-parse", "--show-toplevel", check=True).stdout.rstrip(b"\n")
    if (checkout.resolve() != checkout or os.fsdecode(top) != str(checkout)
            or _common(checkout) != _common(target["repo"])):
        raise ValueError("Integration checkout no longer matches the admitted repository")
    ref = _git(checkout, "symbolic-ref", "-q", "HEAD").stdout.decode().strip()
    if ref != f"refs/heads/{target['integration_branch']}":
        raise ValueError("Integration checkout is no longer on the admitted branch")
    return checkout


def _require_clean(checkout: Path) -> None:
    merge_path = _git(checkout, "rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD", check=True)
    if os.path.lexists(os.fsdecode(merge_path.stdout.rstrip(b"\n"))):
        raise ValueError("Integration checkout has a merge in progress")
    if _git(checkout, "status", "--porcelain=v1", "-z", "-uall", "--ignore-submodules=none", check=True).stdout:
        raise ValueError("Integration checkout has uncommitted changes")


def change(target: dict, owner: dict, *, release: bool = False, admitted_at: str | None = None,
           stale: dict | None = None, blocked: str | None = None, root: Path | None = None) -> dict | None:
    """Acquire or release; return the exact lock or queue entry blocking acquisition."""
    with _transaction(target, root) as (fd, path, held):
        queue = path.parent / "waiting" / path.stem
        ticket = queue / f"{sha256(canonical(owner))}.json"
        if queue.resolve() != queue:
            raise ValueError("Branch wait queue must not traverse symlinks")
        if release or held == owner:
            ticket.unlink(missing_ok=True)
            if release and held == owner:
                path.unlink()
                os.fsync(fd)
            return None
        if admitted_at is not None:
            work_records.publish_json(ticket, canonical({"holder": owner, "admitted_at": admitted_at}))

        # Only the earliest eligible waiter may reclaim a lock. Otherwise a
        # later waiter could clear a stale lock without acquiring it, and the
        # next acquirer would bypass the checks for the old integrator.
        waiting = []
        for waiting_path in queue.glob("*.json"):
            if waiting_path.is_symlink():
                raise ValueError("Branch wait ticket must not be a symlink")
            row = json.loads(waiting_path.read_bytes())
            waiting.append((datetime.fromisoformat(row["admitted_at"]), row["holder"]["work_id"],
                            waiting_path, row["holder"]))
        for _, _, waiting_path, waiter in sorted(waiting):
            if waiter == owner:
                break
            contender = {"holder": waiter, "kind": "waiter"}
            if stale is None or stale["contender"] != contender:
                return contender
            _record(path.parent / "reclaimed" / path.stem, stale)
            waiting_path.unlink()

        if held is not None:
            contender = {"holder": held, "kind": "lock"}
            if stale is None or stale["contender"] != contender:
                return contender
            reason = blocked
            if reason is None:
                try:
                    _require_clean(_checkout(target))
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    reason = str(error)
            if reason is not None:
                _record(path.parent / "reclaim-blocked" / path.stem, {**stale, "reason": reason})
                return contender
            _record(path.parent / "reclaimed" / path.stem, stale)
            path.unlink()
            os.fsync(fd)
        work_records.publish_json(path, canonical(owner))
        ticket.unlink(missing_ok=True)
        return None


class RollbackRefused(RuntimeError):
    """A recorded integration failure that could not safely be rolled back."""


def rollback(target: dict, owner: dict, before: str, output: str | None, record: Path,
             *, refusal: str | None = None, root: Path | None = None) -> None:
    """Keep the exact discarded commit recoverable; never reset unowned or dirty state."""
    failures = record.with_name(f"{record.stem}-failed")
    observed = None
    try:
        with _transaction(target, root) as (_, _, held):
            prior = next(failures.glob("*.json"), None)
            if prior is not None:
                raise RollbackRefused(f"Cannot roll back owned integration: {json.loads(prior.read_bytes())['reason']}")
            checkout = Path(target["integration_worktree"])
            observed = _git(checkout, "rev-parse", "--verify", "HEAD").stdout.decode().strip() or None
            if refusal is not None:
                raise ValueError(refusal)
            if held != owner:
                raise ValueError("WorkRun no longer holds the integration branch lock")
            _checkout(target)
            _require_clean(checkout)
            if record.exists():
                saved = json.loads(record.read_bytes())
                if (saved["discarded_head"] != output or saved["pre_merge"] != before or saved["owner"] != owner
                        or _git(checkout, "rev-parse", "--verify", saved["backup_ref"], check=True).stdout.decode().strip() != output):
                    raise ValueError("Rollback backup does not match the recorded integration output")
                if observed == before:
                    return  # reset completed before its Activity response was recorded
            if output is None or observed != output or output == before:
                raise ValueError("Integration head is not exactly the recorded merge output")
            branch_ref = f"refs/heads/{target['integration_branch']}"
            if not record.exists():
                prefix = f"refs/productforge/rollback/{owner['work_id']}/"
                n = 1
                while not _git(checkout, "show-ref", "--verify", "--quiet", f"{prefix}{n}").returncode:
                    n += 1
                backup = f"{prefix}{n}"
                _git(checkout, "update-ref", backup, output, "0" * len(output), check=True)
                work_records.publish_json(record, canonical({"pre_merge": before, "discarded_head": output,
                                                            "backup_ref": backup, "owner": owner}))
            _require_clean(_checkout(target))
            observed = _git(checkout, "rev-parse", "--verify", branch_ref, check=True).stdout.decode().strip()
            if observed != output:
                raise ValueError("Integration head changed before reset")
            _git(checkout, "--no-replace-objects", "reset", "--keep", before, check=True)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        _record(failures, {"pre_merge": before, "recorded_output": output, "observed_head": observed,
                           "owner": owner, "reason": str(error)})
        raise RollbackRefused(f"Cannot roll back owned integration: {error}") from error
