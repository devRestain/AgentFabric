"""Pinned target source for spec workflows (#38 change 4).

An optional ``source = {repo, commit, paths}`` pins the program a spec describes to one
Git commit. This module holds the trusted, synchronous building blocks that Activities call:

- ``validate_source``: fail closed on a missing commit or path.
- ``ensure_source_snapshot``: a detached Git worktree at the pinned commit for the
  whole-repo nodes (Outline, integrated review). It is read-only by contract; an existing
  one is only reused when it is exactly that commit and clean, and is never forced or removed.
- the per-feature source map under ProductForge State, ``cited_source_paths`` and
  ``allowed_evidence``: which pinned files a feature node may be given.
- ``materialize_evidence``: copy those files out of Git objects (never the working tree) for a
  per-feature node's working folder; regular files only.

Every function is pure Git/file I/O with no Temporal and no provider calls. All paths in
``source.paths`` and in evidence lists are repo-relative POSIX paths.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from productforge.config import PROJECT_ID_RE, state_root, validate_project_id

SOURCE_KEYS = ("repo", "commit", "paths")
SOURCE_MAP_LIMIT = 30
# Limits for pinned slice evidence and contract references (SPEC.md section 5).
MAX_ITEM_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 512 * 1024
GIT_TIMEOUT_SECS = 120.0
SNAPSHOT_DIR = ("Tmp", "worktrees", "pf-source")
COMMIT_RE = re.compile(r"\A[0-9a-f]{40}\Z")
# ls-tree modes of a regular file; 120000 (symlink) and 160000 (submodule) are never evidence.
REGULAR_FILE_MODES = frozenset({"100644", "100755"})

_LINE_SUFFIX_RE = re.compile(r"(?:[:#]L?\d+(?:[-:]L?\d+)*)+\Z")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.@+/-]+")
_BACKTICK_RE = re.compile(r"`([^`\n]+)`")


class SourceSnapshotError(RuntimeError):
    """The source snapshot cannot be created or reused safely (fail closed, non-retryable)."""


# --------------------------------------------------------------------------- Git helpers


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    env["GIT_NO_LAZY_FETCH"] = "1"
    return env


def _git(repo: str | Path, *args: str, check: bool = False, data: bytes | None = None,
         index: Path | None = None) -> subprocess.CompletedProcess[bytes]:
    env = _git_env()
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    proc = subprocess.run(
        ["git", "--literal-pathspecs", "-C", str(repo), *args],
        **({"stdin": subprocess.DEVNULL} if data is None else {"input": data}),
        capture_output=True,
        env=env,
        timeout=GIT_TIMEOUT_SECS,
        check=False,
    )
    if check and proc.returncode != 0:
        raise ValueError(f"git {args[0]} failed in {repo}: {_text(proc.stderr) or _text(proc.stdout)}"[:300])
    return proc


def changed_at(repo: str | Path, commit: str, path: str) -> str:
    """Return the last commit up to ``commit`` that changed ``path``."""
    return _text(_git(repo, "log", "-1", "--format=%H", commit, "--", path, check=True).stdout)


def _text(data: bytes) -> str:
    return data.decode("utf-8", errors="replace").strip()


# --------------------------------------------------------------------------- paths


def clean_relpath(value: Any) -> str | None:
    """Return a normalized repo-relative POSIX path, or None when it is not one.

    Rejects absolute paths, ``..`` and ``.`` components, empty components, backslashes and
    control characters; a leading ``./`` and a trailing ``/`` are dropped.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    while text.startswith("./"):
        text = text[2:]
    text = text.rstrip("/")
    if not text or text.startswith("/") or "\\" in text or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return None
    if any(part in ("", ".", "..") for part in text.split("/")):
        return None
    return text


def _under(path: str, roots: Iterable[str]) -> bool:
    return any(path == root or path.startswith(root + "/") for root in roots)


def _normalize_shape(source: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the shape of a non-empty source without touching Git."""
    unknown = sorted(set(source) - set(SOURCE_KEYS))
    if unknown:
        raise ValueError(f"source has unknown keys: {unknown}")
    repo = source.get("repo")
    if not isinstance(repo, str) or not repo.strip():
        raise ValueError("source.repo must be a non-empty string")
    repo_path = Path(repo)
    if not repo_path.is_absolute():
        raise ValueError(f"source.repo must be an absolute path: {repo!r}")
    commit = source.get("commit")
    if not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit.strip().lower()):
        raise ValueError(f"source.commit must be a full 40-hex commit id: {commit!r}")
    raw_paths = source.get("paths")
    if not isinstance(raw_paths, list) or not raw_paths:
        raise ValueError("source.paths must be a non-empty list of repo-relative paths")
    paths: list[str] = []
    for raw in raw_paths:
        cleaned = clean_relpath(raw)
        if cleaned is None:
            raise ValueError(f"source.paths entry is not a clean repo-relative path: {raw!r}")
        if cleaned not in paths:
            paths.append(cleaned)
    return {"repo": os.path.normpath(repo), "commit": commit.strip().lower(), "paths": paths}


def validate_source(source: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate a pinned source; ``{}`` (or None) stays ``{}``.

    Returns ``{repo, commit, paths}`` normalized. Raises ValueError when the repo is relative
    or not a Git repository, the commit is not a 40-hex id of a commit in it, or any path is
    missing at that commit. Callers turn the error into a non-retryable workflow failure.
    """
    if not source:
        return {}
    if not isinstance(source, Mapping):
        raise ValueError("source must be an object")
    normalized = _normalize_shape(source)
    repo, commit = normalized["repo"], normalized["commit"]
    if not Path(repo).is_dir():
        raise ValueError(f"source.repo is not a directory: {repo}")
    if _git(repo, "cat-file", "-e", f"{commit}^{{commit}}").returncode != 0:
        raise ValueError(f"source.commit {commit} does not exist as a commit in {repo}")
    for path in normalized["paths"]:
        if _git(repo, "cat-file", "-e", f"{commit}:{path}").returncode != 0:
            raise ValueError(f"source.paths entry {path!r} does not exist at commit {commit[:12]}")
    return normalized


def _pinned_files(source: Mapping[str, Any]) -> dict[str, tuple[str, str]]:
    """Return ``{path: (mode, blob id)}`` of every entry under source.paths at the commit."""
    src = _normalize_shape(source)
    proc = _git(src["repo"], "ls-tree", "-r", "-z", "--full-tree", src["commit"], "--", *src["paths"], check=True)
    files: dict[str, tuple[str, str]] = {}
    for record in proc.stdout.split(b"\x00"):
        if not record:
            continue
        meta, _, name = record.partition(b"\t")
        parts = meta.decode("ascii", errors="replace").split()
        if len(parts) != 3:
            continue
        files[name.decode("utf-8", errors="surrogateescape")] = (parts[0], parts[2])
    return files


def _regular_files(source: Mapping[str, Any]) -> set[str]:
    return {path for path, (mode, _) in _pinned_files(source).items() if mode in REGULAR_FILE_MODES}


# --------------------------------------------------------------------------- snapshot


def snapshot_path(source: Mapping[str, Any], *, project: str, root: Path) -> Path:
    """Return ``<root>/Tmp/worktrees/pf-source/<project>-<sha12>``."""
    commit = _normalize_shape(source)["commit"]
    return Path(root).joinpath(*SNAPSHOT_DIR, f"{validate_project_id(project)}-{commit[:12]}")


def _resolved(path: str | Path) -> Path | None:
    try:
        return Path(path).resolve(strict=True)
    except OSError:
        return None


def _check_snapshot(path: Path, repo: str, commit: str) -> None:
    """Fail closed unless path is a clean detached linked worktree of repo at commit."""
    if path.is_symlink() or not path.is_dir():
        raise SourceSnapshotError(f"source snapshot path is not a plain directory: {path}")
    if not (path / ".git").is_file():
        raise SourceSnapshotError(f"source snapshot path is not a linked Git worktree: {path}")
    top = _git(path, "rev-parse", "--show-toplevel")
    if top.returncode != 0 or _resolved(_text(top.stdout)) != _resolved(path):
        raise SourceSnapshotError(f"source snapshot path is not the root of its own worktree: {path}")
    ours = _git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    theirs = _git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if (
        ours.returncode != 0
        or theirs.returncode != 0
        or _resolved(_text(ours.stdout)) is None
        or _resolved(_text(ours.stdout)) != _resolved(_text(theirs.stdout))
    ):
        raise SourceSnapshotError(f"source snapshot {path} belongs to a different repository than {repo}")
    head = _git(path, "rev-parse", "HEAD")
    if head.returncode != 0 or _text(head.stdout) != commit:
        raise SourceSnapshotError(
            f"source snapshot {path} is at {_text(head.stdout)[:12] or 'unknown'}, expected {commit[:12]}"
        )
    if _git(path, "symbolic-ref", "-q", "HEAD").returncode == 0:
        raise SourceSnapshotError(f"source snapshot {path} is on a branch, expected a detached HEAD")
    status = _git(path, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if status.returncode != 0:
        raise SourceSnapshotError(f"source snapshot {path} status failed: {_text(status.stderr)[:200]}")
    if status.stdout:
        raise SourceSnapshotError(f"source snapshot {path} has local changes; refusing to reuse it")


def ensure_source_snapshot(source: Mapping[str, Any], *, project: str, root: Path) -> Path:
    """Create or reconcile the read-only detached worktree of the pinned commit.

    The path is ``<root>/Tmp/worktrees/pf-source/<project>-<sha12>``. A missing path (or an
    empty directory) gets ``git worktree add --detach``; an existing one must already be a
    clean detached worktree of the same repository at exactly that commit. Anything else
    raises SourceSnapshotError: nothing is forced, reset, cleaned or removed. Blocking; call
    it through a thread from async code.
    """
    src = validate_source(source)
    if not src:
        raise ValueError("source is empty; there is no snapshot to ensure")
    path = snapshot_path(src, project=project, root=root)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(path.parent / f".{path.name}.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        if path.is_symlink():
            raise SourceSnapshotError(f"source snapshot path is a symlink: {path}")
        if path.exists() and not (path.is_dir() and not any(path.iterdir())):
            _check_snapshot(path, src["repo"], src["commit"])
            return path
        proc = _git(
            src["repo"], "-c", "core.hooksPath=/dev/null",
            "worktree", "add", "--detach", str(path), src["commit"],
        )
        if proc.returncode != 0:
            raise SourceSnapshotError(
                f"cannot create source snapshot {path}: {_text(proc.stderr) or _text(proc.stdout)}"[:300]
            )
        _check_snapshot(path, src["repo"], src["commit"])
        return path
    finally:
        os.close(lock_fd)


# --------------------------------------------------------------------------- citations


def cited_source_paths(text: str, source: Mapping[str, Any]) -> list[str]:
    """Return pinned files that ``text`` cites, in order of first appearance.

    A citation is a repo-relative path in backticks, or a plain path-looking token (it has a
    ``/`` or ``.``), optionally followed by ``:line``. Only regular files that exist at the
    pinned commit under ``source.paths`` count; anything else is ignored.
    """
    if not source or not text:
        return []
    files = _regular_files(source)
    return _cited(text, files)


def _cited(text: str, files: set[str]) -> list[str]:
    found: list[str] = []

    def consider(token: str, *, bare_ok: bool) -> None:
        if not bare_ok and "/" not in token and "." not in token:
            return
        for candidate in (token, token.rstrip(".,;")):
            cleaned = clean_relpath(candidate)
            if cleaned is not None and cleaned in files:
                if cleaned not in found:
                    found.append(cleaned)
                return

    pieces: list[tuple[str, bool]] = []
    cursor = 0
    for match in _BACKTICK_RE.finditer(text):
        pieces.append((text[cursor : match.start()], False))
        pieces.append((match.group(1), True))
        cursor = match.end()
    pieces.append((text[cursor:], False))
    for piece, bare_ok in pieces:
        for match in _TOKEN_RE.finditer(piece):
            consider(match.group(0), bare_ok=bare_ok)
    return found


def _evidence_paths(findings: Iterable[Any], fid: str) -> list[str]:
    """Paths named by the ``evidence`` of findings that belong to ``fid``."""
    paths: list[str] = []
    for finding in findings or []:
        if not isinstance(finding, Mapping):
            continue
        owner = finding.get("feature")
        if isinstance(owner, str) and owner and owner != fid:
            continue
        evidence = finding.get("evidence")
        entries = [evidence] if isinstance(evidence, str) else evidence if isinstance(evidence, list) else []
        for entry in entries:
            if isinstance(entry, str):
                cleaned = clean_relpath(_LINE_SUFFIX_RE.sub("", entry.strip()))
                if cleaned is not None and cleaned not in paths:
                    paths.append(cleaned)
    return paths


# --------------------------------------------------------------------------- source map


def source_map_path(project: str, fid: str, *, root: Path | None = None) -> Path:
    """Return States/Operations/productforge/source-maps/<project>/<fid>.json."""
    if not isinstance(fid, str) or not PROJECT_ID_RE.fullmatch(fid):
        raise ValueError(f"Invalid feature id for a source map: {fid!r}")
    return state_root(root) / "source-maps" / validate_project_id(project) / f"{fid}.json"


def load_source_map(project: str, fid: str, *, root: Path | None = None) -> dict[str, Any]:
    """Return the stored map ``{repo, commit, paths, updated_by, updated_at}`` or ``{}``.

    A missing, unreadable, symlinked or malformed map is empty: the map is advisory.
    """
    path = source_map_path(project, fid, root=root)
    if path.is_symlink():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("repo"), str)
        or not isinstance(data.get("commit"), str)
        or not isinstance(data.get("paths"), list)
    ):
        return {}
    return {**data, "paths": [p for p in data["paths"] if isinstance(p, str)]}


def _map_matches(stored: Mapping[str, Any], src: Mapping[str, Any]) -> bool:
    return bool(stored) and stored.get("repo") == src["repo"] and stored.get("commit") == src["commit"]


def _write_json_atomic(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            os.fchmod(fh.fileno(), 0o600)
            fh.write(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp_name, path)
    finally:
        Path(temp_name).unlink(missing_ok=True)


def update_source_map(
    project: str,
    fid: str,
    source: Mapping[str, Any],
    used_paths: Iterable[str],
    *,
    updated_by: str,
    root: Path | None = None,
    limit: int = SOURCE_MAP_LIMIT,
) -> dict[str, Any]:
    """Merge ``used_paths`` into the feature's map and write it atomically; return it.

    Only regular files that exist at the pinned commit under ``source.paths`` are accepted.
    Newly used paths come first (most recent), older ones follow, and the list is capped at
    ``limit``. A map recorded for another repo or commit is discarded, not merged. Each
    feature has its own file, so parallel feature children never share a write.
    """
    src = _normalize_shape(source)
    existing = load_source_map(project, fid, root=root)
    files = _regular_files(src)
    merged: list[str] = []
    candidates = [*(used_paths or []), *(existing.get("paths", []) if _map_matches(existing, src) else [])]
    for raw in candidates:
        cleaned = clean_relpath(raw)
        if cleaned is not None and cleaned in files and cleaned not in merged:
            merged.append(cleaned)
    record = {
        "repo": src["repo"],
        "commit": src["commit"],
        "paths": merged[: max(int(limit), 0)],
        "updated_by": updated_by,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    _write_json_atomic(source_map_path(project, fid, root=root), record)
    return record


def allowed_evidence(
    project: str,
    fid: str,
    source: Mapping[str, Any],
    *,
    feature_text: str,
    carried_findings: Iterable[Any] = (),
    root: Path | None = None,
    limit: int = SOURCE_MAP_LIMIT,
) -> list[str]:
    """Return the pinned files a per-feature node of feature ``fid`` may receive.

    Union of the files the feature text cites, the ``evidence`` of carried findings for the
    feature and the feature's source map (when it matches the pinned commit), each kept only
    when it is a regular file at the commit under ``source.paths``. Priority when capping:
    cited, then carried, then map by recency.
    """
    if not source:
        return []
    src = _normalize_shape(source)
    files = _regular_files(src)
    stored = load_source_map(project, fid, root=root)
    ordered = [
        *_cited(feature_text or "", files),
        *_evidence_paths(carried_findings, fid),
        *(stored.get("paths", []) if _map_matches(stored, src) else []),
    ]
    result: list[str] = []
    for path in ordered:
        if path in files and path not in result:
            result.append(path)
    return result[: max(int(limit), 0)]


# --------------------------------------------------------------------------- slice evidence


def slice_source(plan: Mapping[str, Any], source: Mapping[str, Any]) -> dict[str, Any]:
    """Join the immutable public envelope to Admission's local Git binding."""
    envelope = plan["source"]
    roots = list(dict.fromkeys([envelope["component_root"], *envelope["read_roots"]]))
    src = validate_source(source)
    if (not src or src["commit"] != envelope["commit"] or set(src["paths"]) != set(roots)
            or _text(_git(src["repo"], "cat-file", "-t", src["commit"], check=True).stdout) != "commit"):
        raise ValueError("Local source does not match the admitted slice source envelope")
    return src


def evidence_manifest(source: Mapping[str, Any], paths: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Resolve only explicitly requested, bounded UTF-8 regular blobs; never silently omit one."""
    src = _normalize_shape(source)
    wanted = list(dict.fromkeys(paths))
    if len(wanted) > SOURCE_MAP_LIMIT:
        raise ValueError("Slice evidence exceeds the file bound")
    manifest = {}
    total = 0
    for path in wanted:
        if clean_relpath(path) != path or not _under(path, src["paths"]):
            raise ValueError(f"Evidence path is outside the admitted envelope: {path!r}")
        raw = _git(src["repo"], "ls-tree", "-z", "--full-tree", src["commit"], "--", path, check=True).stdout
        metadata, _, name = raw.removesuffix(b"\0").partition(b"\t")
        fields = metadata.split()
        if name != path.encode() or len(fields) != 3 or fields[0].decode() not in REGULAR_FILE_MODES:
            raise ValueError(f"Missing regular evidence blob at the admitted pin: {path}")
        oid = fields[2].decode()
        size = int(_git(src["repo"], "cat-file", "-s", oid, check=True).stdout)
        total += size
        if size > MAX_ITEM_BYTES or total > MAX_TOTAL_BYTES:
            raise ValueError("Slice evidence exceeds the byte bound")
        data = _git(src["repo"], "cat-file", "blob", oid, check=True).stdout
        text = data.decode("utf-8")
        if "\0" in text:
            raise ValueError(f"Binary slice evidence is not allowed: {path}")
        manifest[path] = {"blob": oid, "lines": len(text.splitlines())}
    return manifest


def stage_slice_evidence(source: Mapping[str, Any], manifest: Mapping[str, Mapping], dest: Path) -> None:
    """Write exactly the retained manifest into a provider context without Git metadata."""
    if evidence_manifest(source, manifest) != manifest:
        raise ValueError("Slice evidence no longer matches the retained manifest")
    if dest.resolve() != dest.absolute():
        raise ValueError("Slice evidence context cannot traverse symlinks")
    dest.mkdir(parents=True, exist_ok=True)
    expected = set(manifest)
    for entry in dest.rglob("*"):
        relative = entry.relative_to(dest).as_posix()
        if entry.is_symlink() or not ((relative in expected and entry.is_file()) or (
            entry.is_dir() and any(path.startswith(relative + "/") for path in expected)
        )):
            raise ValueError(f"Unexpected entry in slice evidence context: {relative}")
    for path, entry in manifest.items():
        target = dest / path
        data = _git(source["repo"], "cat-file", "blob", entry["blob"], check=True).stdout
        if target.exists():
            if not target.is_file() or target.read_bytes() != data or target.stat().st_mode & 0o222:
                raise ValueError(f"Changed slice evidence context: {path}")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as fh:
                fh.write(data)
            target.chmod(0o444)


# --------------------------------------------------------------------------- evidence copy


def materialize_evidence(source: Mapping[str, Any], paths: Iterable[str], dest_dir: Path) -> list[str]:
    """Write pinned files from Git objects at the commit into ``dest_dir/<path>``.

    Content comes from the blob at the pinned commit, never from a working tree. Regular
    files only: a path that is missing, a directory, a symlink or a submodule is skipped.
    Returns the paths written, in input order. Raises ValueError (before writing anything)
    for an absolute path, a ``..`` component or a path outside ``source.paths``.
    """
    src = _normalize_shape(source)
    wanted: list[str] = []
    for raw in paths:
        cleaned = clean_relpath(raw)
        if cleaned is None:
            raise ValueError(f"unsafe evidence path: {raw!r}")
        if not _under(cleaned, src["paths"]):
            raise ValueError(f"evidence path is outside source.paths: {cleaned!r}")
        if cleaned not in wanted:
            wanted.append(cleaned)
    entries = _pinned_files(src)
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    dest_real = dest.resolve()
    written: list[str] = []
    for path in wanted:
        entry = entries.get(path)
        if entry is None or entry[0] not in REGULAR_FILE_MODES:
            continue
        blob = _git(src["repo"], "cat-file", "blob", entry[1])
        if blob.returncode != 0:
            continue
        target = dest.joinpath(*path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.parent.resolve() != dest_real and dest_real not in target.parent.resolve().parents:
            raise ValueError(f"evidence path escapes the destination: {path!r}")
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob.stdout)
        written.append(path)
    return written
