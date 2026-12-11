"""Host-local BUILD branch and SPEC project locks; owned BUILD rollback."""

from contextlib import contextmanager
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import stat
import subprocess

from operationkit.canonical import canonical, sha256

from productforge import config, work_records
from productforge.git_ops import _parse_porcelain_z
from productforge.source_pin import _git


def _common(repo: str | Path) -> Path:
    return Path(os.fsdecode(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir",
                                 check=True).stdout.rstrip(b"\n"))).resolve()


@contextmanager
def _transaction(target: dict, root: Path | None):
    directory = config.work_root(root) / "branch-locks"
    if directory.resolve() != directory:
        raise ValueError("Branch-lock State must not traverse symlinks")
    branch = target["integration_branch"]
    identity = (["spec-project", config.validate_project_id(branch)] if target.get("kind") == "specs"
                else [str(_common(target["repo"])), branch])
    key = sha256(canonical(identity))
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


def _git_path(checkout: Path, name: str) -> Path:
    result = _git(checkout, "rev-parse", "--path-format=absolute", "--git-path", name, check=True)
    return Path(os.fsdecode(result.stdout.rstrip(b"\n")))


def _status(checkout: Path) -> bytes:
    return _git(checkout, "status", "--porcelain=v1", "-z", "-uall", "--no-renames",
                "--ignore-submodules=none", check=True).stdout


def _require_clean(checkout: Path) -> None:
    if os.path.lexists(_git_path(checkout, "MERGE_HEAD")):
        raise ValueError("Integration checkout has a merge in progress")
    if _status(checkout):
        raise ValueError("Integration checkout has uncommitted changes")


def _cleanup_blockers(lock: Path, owner: dict) -> Path:
    return lock.parent / "cleanup-blocked" / lock.stem / sha256(canonical(owner))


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
            if release and held == owner and not any(_cleanup_blockers(path, owner).glob("*.json")):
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


def _save_merge_files(checkout: Path, paths: set[str], snapshots: Path, binding: dict) -> None:
    def save(data: bytes) -> str:
        digest = sha256(data)
        work_records.publish_json(snapshots / "blobs" / digest, data)
        return digest

    files = {}
    for name in sorted(paths):
        source = checkout / name
        if source.parent.resolve() != source.parent:
            raise ValueError(f"Merge path traverses a symlink: {name!r}")
        try:
            mode = source.lstat().st_mode
        except FileNotFoundError:
            files[name] = None  # deleted from the working tree
            continue
        if stat.S_ISLNK(mode):
            data = os.fsencode(os.readlink(source))
        elif stat.S_ISREG(mode):
            data = source.read_bytes()
        else:
            raise ValueError(f"Cannot snapshot non-file merge path: {name!r}")
        files[name] = {"mode": mode, "blob": save(data)}
    # Preserve staged resolutions and conflict stages as well as the working files.
    index = {}
    for name in sorted(paths):
        entries = _git(checkout, "ls-files", "--stage", "-z", "--", name, check=True).stdout
        for entry in entries.split(b"\0"):
            if not entry:
                continue
            info, path = entry.split(b"\t", 1)
            mode, oid, stage = info.decode().split()
            if mode == "160000" or os.fsdecode(path) != name:
                raise ValueError(f"Cannot snapshot non-file index entry for {name!r}")
            blob = _git(checkout, "cat-file", "blob", oid, check=True).stdout
            index.setdefault(name, {})[stage] = {"mode": mode, "blob": save(blob)}
    _record(snapshots, {**binding, "files": files, "index": index})


def abort_pending_merge(target: dict, owner: dict, before: str, reviewed: str, conflicts: list[str], record: Path,
                        *, limit: str | None = None, root: Path | None = None) -> bool | None:
    """Abort only the recorded unfinished merge; None means no pending merge to clean up."""
    snapshots = record.with_name(f"{record.stem}.abort")
    refused = record.with_name(f"{record.stem}.abort-failed.json")
    binding = {"owner": owner, "pre_merge": before, "reviewed_head": reviewed}
    with _transaction(target, root) as (_, lock, held):
        observed = None
        checkout = Path(target["integration_worktree"])
        try:
            if refused.exists():
                return False
            merge = _git_path(checkout, "MERGE_HEAD")
            pending = os.path.lexists(merge)
            if not pending and not any(snapshots.glob("*.json")):
                return None
            if held != owner:
                raise ValueError("WorkRun no longer holds the integration branch lock")
            _checkout(target)
            observed = _git(checkout, "rev-parse", "--verify", "HEAD", check=True).stdout.decode().strip()
            if not pending:
                if observed != before:
                    return None  # a later attempt may have committed this merge
                _require_clean(checkout)
                return True  # the saved merge was already aborted
            if observed != before:
                raise ValueError("HEAD differs from the recorded pre-merge commit")

            def verify_merge() -> None:
                if merge.read_bytes().splitlines() != [reviewed.encode()]:
                    raise ValueError("MERGE_HEAD differs from the reviewed commit")
                if os.path.lexists(_git_path(checkout, "MERGE_AUTOSTASH")):
                    raise ValueError("Merge abort could apply an autostash")

            verify_merge()
            # ort's original merge tree identifies cleanly merged paths too, without
            # treating later staged or working-tree edits as part of the merge.
            baseline = _git(checkout, "--no-replace-objects", "diff", "--no-renames", "--name-only", "-z",
                            before, "AUTO_MERGE^{tree}", "--", check=True).stdout
            paths = set(conflicts) | {os.fsdecode(path) for path in baseline.split(b"\0") if path}
            status = _status(checkout)
            if set(_parse_porcelain_z(status)) - paths:
                raise ValueError("Integration checkout has changes outside the merge paths")
            _save_merge_files(checkout, paths, snapshots, binding)
            verify_merge()
            observed = _git(_checkout(target), "rev-parse", "--verify", "HEAD", check=True).stdout.decode().strip()
            if observed != before or _status(checkout) != status:
                raise ValueError("Integration checkout changed while saving the merge files")
            _git(checkout, "merge", "--abort", check=True)
            _require_clean(checkout)
            return True
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            failure = {**binding, "observed_head": observed, "reason": str(error), "provider_limit": limit}
            if held == owner:
                _record(_cleanup_blockers(lock, owner), failure)
            work_records.publish_json(refused, canonical(failure))
            return False


class RollbackRefused(RuntimeError):
    """A recorded integration failure that could not safely be rolled back."""


def rollback(target: dict, owner: dict, before: str, output: str | None, record: Path,
             *, refusal: str | None = None, root: Path | None = None) -> None:
    """Keep the exact discarded commit recoverable; never reset unowned or dirty state."""
    failures = record.with_name(f"{record.stem}-failed")
    observed = None
    try:
        with _transaction(target, root) as (_, lock, held):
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
                raise ValueError("Integration head changed before rollback")
            try:
                _git(checkout, "update-ref", branch_ref, before, output, check=True)
            except ValueError:
                observed = _git(checkout, "rev-parse", "--verify", branch_ref).stdout.decode().strip() or None
                raise
            try:
                observed = _git(_checkout(target), "rev-parse", "--verify", "HEAD", check=True).stdout.decode().strip()
                if observed != before:
                    raise ValueError("Integration head changed after rollback CAS")
                # Two-tree checkout updates the index and files, not HEAD, and keeps
                # intervening edits. Git may overwrite an ignored untracked file.
                _git(checkout, "--no-replace-objects", "read-tree", "-m", "-u", output, before, check=True)
                _require_clean(_checkout(target))
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                _record(_cleanup_blockers(lock, owner), {"owner": owner, "reason": str(error),
                                                        "pre_merge": before, "discarded_head": output})
                raise
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        _record(failures, {"pre_merge": before, "recorded_output": output, "observed_head": observed,
                           "owner": owner, "reason": str(error)})
        raise RollbackRefused(f"Cannot roll back owned integration: {error}") from error
