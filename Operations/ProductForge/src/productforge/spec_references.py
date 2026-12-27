"""Config and admitted packets for read-only AgentFabric contract references."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import subprocess
from tempfile import NamedTemporaryFile
from typing import NotRequired, TypedDict

from productforge import source_pin
from productforge.config import validate_project_id
from productforge.integration_plan import FEATURE_ID
from productforge.slice_plan import relative_path

CONFIG_PATH = "Operations/ProductForge/config/spec-references.json"
SOURCE_REF = "refs/heads/main"
MAX_ITEM_BYTES, MAX_TOTAL_BYTES = source_pin.MAX_ITEM_BYTES, source_pin.MAX_TOTAL_BYTES
_MAX_SOURCE_BYTES = 4 * 1024 * 1024  # bound Git reads before parsing/extracting an excerpt


class ContractReference(TypedDict):
    id: str
    path: str
    pointer: NotRequired[str]  # RFC 6901 string form (not a URI fragment)


class ContractReferences(TypedDict):
    commit: str  # AgentFabric main; the entries and their source files are read at this same pin
    items: list[ContractReference]


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _parse_config(config_text: str) -> dict[str, list[ContractReference]]:
    try:
        value = json.loads(config_text, object_pairs_hook=_unique)
    except (ValueError, RecursionError) as error:
        raise ValueError(f"spec-references.json: {error}") from None
    if not isinstance(value, dict):
        raise ValueError("spec-references.json: expected a project map")
    for owner, items in value.items():
        validate_project_id(owner)
        if not isinstance(items, list):
            raise ValueError(f"spec-references.json: {owner} must have a list of references")
        ids: set[str] = set()
        for item in items:
            if (not isinstance(item, dict) or not {"id", "path"} <= item.keys() <= {"id", "path", "pointer"}
                    or not isinstance(item["id"], str) or not re.fullmatch(FEATURE_ID, item["id"])
                    or not relative_path(item["path"])):
                raise ValueError(f"spec-references.json: {owner} entries require an id and a safe relative path")
            if item["id"] in ids:
                raise ValueError(f"spec-references.json: {owner} has duplicate reference id {item['id']}")
            ids.add(item["id"])
            if "pointer" in item and (not isinstance(item["pointer"], str)
                                       or not re.fullmatch(r"(?:/(?:[^/~]|~[01])*)*", item["pointer"])):
                raise ValueError(f"spec-references.json: {owner}/{item['id']} has an invalid JSON pointer")
    return value


def load_contract_references(config_text: str, *, project: str) -> list[ContractReference]:
    """Validate the config blob read at Admission's source pin; return the named project's ordered entries."""
    validate_project_id(project)
    return _parse_config(config_text).get(project, [])


def _git(repository: Path, *args: str) -> bytes:
    try:
        return source_pin._git(repository, *args, check=True).stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f"Contract references: git {args[0]} failed: {error}") from error


def _blob(repository: Path, commit: str, path: str, *, limit: int = _MAX_SOURCE_BYTES) -> bytes | None:
    entry = _git(repository, "ls-tree", "-z", "--full-tree", commit, "--", path)
    if not entry:
        return None
    info, _, name = entry.removesuffix(b"\0").partition(b"\t")
    mode, kind, oid = info.decode("ascii").split()
    if name != path.encode() or kind != "blob" or mode not in source_pin.REGULAR_FILE_MODES:
        raise ValueError(f"{path}: expected a regular blob at {commit}")
    if int(_git(repository, "cat-file", "-s", oid)) > limit:
        raise ValueError(f"{path}: reference exceeds {limit} bytes")
    return _git(repository, "cat-file", "blob", oid)


def _extract(data: str, pointer: str) -> bytes:
    def invalid_constant(token: str) -> None:
        raise ValueError(f"non-JSON value {token}")

    value = json.loads(data, object_pairs_hook=_unique, parse_constant=invalid_constant)
    for segment in pointer.split("/")[1:]:
        key = segment.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict) and key in value:
            value = value[key]
        elif (isinstance(value, list) and len(key) <= len(str(len(value)))
              and re.fullmatch(r"0|[1-9][0-9]*", key) and int(key) < len(value)):
            value = value[int(key)]
        else:
            raise ValueError(f"JSON pointer {pointer!r} does not resolve at token {key!r}")
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _reference_files(repository: Path, references: ContractReferences) -> dict[str, tuple[str, bytes]]:
    files = {}
    total = 0
    for item in references["items"]:
        ref_id, path = item["id"], item["path"]
        try:
            excerpt = "pointer" in item
            data = _blob(repository, references["commit"], path, limit=_MAX_SOURCE_BYTES if excerpt else MAX_ITEM_BYTES)
            if data is None:
                raise ValueError(f"missing pinned path {path!r}")
            text = data.decode("utf-8")
            if "\0" in text:
                raise ValueError(f"{path}: reference must be text, not binary")
            if excerpt:
                data = _extract(text, item["pointer"])
            if len(data) > MAX_ITEM_BYTES:
                raise ValueError(f"reference exceeds {MAX_ITEM_BYTES} bytes: {path}")
            total += len(data)
            if total > MAX_TOTAL_BYTES:
                raise ValueError(f"references exceed {MAX_TOTAL_BYTES} total bytes")
        except (ValueError, RecursionError) as error:
            raise ValueError(f"Contract reference {ref_id}: {error}") from error
        suffix = ".json" if excerpt else Path(path).suffix
        files[ref_id] = (ref_id + suffix, data)
    return files


def _selections(repository: Path, project: str, commit: str) -> list[ContractReference]:
    config = _blob(repository, commit, CONFIG_PATH)
    return load_contract_references(config.decode("utf-8"), project=project) if config is not None else []


def pin_contract_references(repository: Path, project: str, *, commit: str = "") -> ContractReferences | None:
    """Read and verify selections at the given AgentFabric commit or admitted main."""
    commit = commit or _git(repository, "rev-parse", "--verify", f"{SOURCE_REF}^{{commit}}").decode("ascii").strip()
    if not (items := _selections(repository, project, commit)):
        return None
    references: ContractReferences = {"commit": commit, "items": items}
    _reference_files(repository, references)
    return references


def _publish_reference(path: Path, data: bytes) -> None:
    if not path.exists():
        # A crash may leave a pending file, but never in the validated evidence directory.
        with NamedTemporaryFile(prefix=".contract-pending-", dir=path.parent.parent) as pending:
            pending.write(data)
            pending.flush()
            os.fchmod(pending.fileno(), 0o444)
            os.fsync(pending.fileno())
            try:
                os.link(pending.name, path)
            except FileExistsError:
                pass  # A concurrent retry may have published the same evidence.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as published:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o222
                or info.st_size != len(data) or published.read(len(data) + 1) != data):
            raise ValueError(f"Changed contract reference evidence: {path.name}")


def _pinned_files(repository: Path, references: ContractReferences, *, project: str | None = None) -> dict[str, tuple[str, bytes]]:
    if (not isinstance(references, dict) or set(references) != {"commit", "items"}
            or not isinstance(references["commit"], str) or not source_pin.COMMIT_RE.fullmatch(references["commit"])
            or not isinstance(references["items"], list)):
        raise ValueError("Invalid contract reference pin")
    commit = references["commit"]
    if _git(repository, "cat-file", "-t", commit).strip() != b"commit":
        raise ValueError(f"Contract reference pin is not a commit: {commit}")
    config = _blob(repository, commit, CONFIG_PATH)
    if config is None:
        raise ValueError(f"Missing {CONFIG_PATH} at contract reference pin {commit}")
    configured = _parse_config(config.decode("utf-8"))
    items = references["items"]
    matches = (items == configured.get(project) if project is not None else
               any(all(item in allowed for item in items) for allowed in configured.values()))
    if not matches or len({item["id"] for item in items}) != len(items):
        raise ValueError("Contract reference items do not match the pinned config")
    return _reference_files(repository, references)


def _resolve_pointers(files: dict[str, tuple[str, bytes]], pointers: set[str]) -> dict[str, bytes]:
    from productforge.spec_graph import markdown_sections

    texts = {id: (name, raw.decode("utf-8")) for id, (name, raw) in files.items()}
    resolved = {}
    sections: dict[str, dict[str, bytes]] = {}
    for key in sorted(pointers):
        id, _, pointer = key.partition("/")
        if id not in texts or not pointer:
            continue
        name, text = texts[id]
        if name.endswith(".json") and re.fullmatch(r"(?:/(?:[^/~]|~[01])*)+", "/" + pointer):
            try:
                resolved[key] = _extract(text, "/" + pointer)
            except (ValueError, RecursionError):
                continue
        elif name.endswith(".md"):
            if id not in sections:
                sections[id] = markdown_sections(text)
            if pointer in sections[id]:
                resolved[key] = sections[id][pointer]
    return resolved


def graph_contracts(repository: Path, project: str, references: ContractReferences | None,
                    pointers: set[str]) -> tuple[dict[str, bytes], set[str]]:
    """Resolve X pointers for rule f and collect name exceptions from shared contracts only."""
    if not references:
        return {}, set()
    files = _pinned_files(repository, references, project=project)
    shared = {item["id"] for item in references["items"] if not item["path"].startswith("Operations/")}
    names = {token.rstrip(".:/") for id in shared
             for token in re.findall(r"[^\W\d][\w./:-]*", files[id][1].decode("utf-8"))}
    return _resolve_pointers(files, pointers), names


def cited_excerpts(repository: Path, project: str, commit: str, pointers: set[str]) -> dict[str, bytes]:
    """Resolve only excerpts used by current X rows, without reopening unrelated reference files."""
    ids = {pointer.partition("/")[0] for pointer in pointers}
    items = [item for item in _selections(repository, project, commit) if item["id"] in ids] if commit else []
    return _resolve_pointers(_reference_files(repository, {"commit": commit, "items": items}), pointers)


def stage_contract_references(repository: Path, references: ContractReferences, destination: Path) -> dict[str, Path]:
    """Stage exactly the admitted (or assigned subset of) references, retaining identical files on retry."""
    files = _pinned_files(repository, references)
    try:
        if destination.resolve() != destination.absolute():
            raise ValueError("Contract reference destination cannot traverse symlinks")
        destination.mkdir(parents=True, exist_ok=True)
        names = {name for name, _ in files.values()}
        for path in destination.iterdir():
            mode = path.lstat().st_mode
            if path.name not in names or not stat.S_ISREG(mode) or mode & 0o222:
                raise ValueError(f"Unexpected contract reference evidence: {path.name}")
        for name, data in files.values():
            _publish_reference(destination / name, data)
    except (OSError, RuntimeError) as error:
        raise ValueError(f"Could not stage contract references: {error}") from error
    return {ref_id: destination / name for ref_id, (name, _) in files.items()}
