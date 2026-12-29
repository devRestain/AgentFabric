"""Strict readers and writers for revision 2 Specs documents and records (SPEC section 4).

Documents live under <project>/spec/; records are brief.md, directions/,
cycles/, questions/ and decisions/. Malformed input raises ValueError (or is
reported as a failure string by the check functions), never silently skipped.

spec/ is one four-level document tree whose feature map is map.md. Callers get
its paths from the constants and functions below instead of spelling them.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
from hashlib import sha1
import json
import os
from pathlib import Path
import posixpath
import re
import sys
from typing import Iterable, Iterator, Literal, Mapping
from urllib.parse import unquote

from productforge.config import validate_project_id, validate_workflow_id
from productforge.gate import _REQ, _check_question, _check_specs, _files, _text_scalar, spec_digest
from productforge.integration_plan import DIRECTION_ID, DIRECTIVE_STATUSES, PREREQUISITE_FAILED, USAGE_LIMITED

_FEATURE_ID = r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*"
FEATURE_ID_RE = re.compile(rf"\A{_FEATURE_ID}\Z")

_ID = r"[1-9][0-9]*"
_TABLE_HEADER = ["기능", "파일", "REQ 대역", "설명"]
_AUTHORITY_HEADER = [*_TABLE_HEADER, "목표 권위"]
_BAND = re.compile(rf"REQ-({_ID})\s*(?:\.\.|–|—|-|~)\s*REQ-({_ID})")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_MALFORMED_REQ = re.compile(r"\s*#{1,6}\s*REQ-")
_INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
_INLINE_LINK = re.compile(
    r"""\]\(\s*(<[^<>]*>|(?:[^()\s]|\([^()\s]*\))*)(?:\s+(?:"[^"]*"|'[^']*'|\([^()]*\)))?\s*\)""")
_DEFINITION = re.compile(
    r""" {0,3}\[(?!\^)[^\]]+\]:\s*(<[^<>]*>|\S+)(?:\s+(?:"[^"]*"|'[^']*'|\([^()]*\)))?\s*""")
SPEC_PATH_RE = re.compile(
    rf"(?:Outline|map|choices|용어|external)\.md|(?:contracts|background)/{_FEATURE_ID}\.md|"
    rf"features/{_FEATURE_ID}/(?:index|requirements|facts|details/{_FEATURE_ID})\.md")

DIRECTION_STATUSES = {
    "outline_revise": ("draft", "confirmed", "applied"),
    "outline_approve": ("confirmed",),
    "outline_edit": ("draft", "confirmed"),
    "adjust": ("queued", "applied"),
    "park": ("confirmed",),
    "resume": ("confirmed",),
}
_EMPTY_DIRECTIVES_ALLOWED = {"outline_approve", "outline_edit", "park", "resume"}
_DIRECTION_FIELDS = {"kind", "status", "recorded_by", "date"}

FEATURE_RESULTS = ("pass", "budget_exhausted", "needs_human", "conflict", "scope_violation",
                   "outline_proposal", PREREQUISITE_FAILED, USAGE_LIMITED)
INTEGRATED_VERDICTS = ("pass", "fail", "skipped")
DECISIONS = ("continue", "converged", "stop")
STOP_REASONS = ("outline", "question", "no_progress", "cycle_budget", "error", "invalid_directions", "final_review", "slice_scope",
                USAGE_LIMITED)

RESULT_LABELS = {
    "pass": "통과", "budget_exhausted": "리뷰 횟수 소진", "needs_human": "답변 필요",
    "conflict": "병합 충돌", "scope_violation": "작업 범위 위반",
    "outline_proposal": "Outline 변경 제안", PREREQUISITE_FAILED: "선행 기능 미통과",
    USAGE_LIMITED: "사용량 한도",
}
VERDICT_LABELS = {"pass": "통과", "fail": "실패", "skipped": "건너뜀"}
DECISION_LABELS = {"continue": "다음 사이클 계속", "converged": "수렴", "stop": "중단"}
STOP_LABELS = {
    "outline": "Outline 수준의 변경 필요", "question": "답변이 필요한 질문",
    "no_progress": "진전 없음", "cycle_budget": "사이클 한도 소진", "error": "실행 오류", "slice_scope": "범위 재확인 필요",
    "invalid_directions": "통합 지시 검증 실패",
    "final_review": "최종 검토 미통과", USAGE_LIMITED: "사용량 한도",
}

_CYCLE_KEYS = ("cycle", "workflow_id", "base_commit", "outline_approval", "inputs", "detail",
               "features", "merged", "integrated", "gate", "questions", "decision",
               "stop_reason", "summary")
_CYCLE_OPTIONAL = ("final_commit", "adjustments_status", "shared_commit", "inbox", "inbox_rulings", "final", "terms")
_CYCLE_FRONT = ("cycle", "workflow_id", "date", "base_commit", "outline_approval", "decision",
                "stop_reason", "digest")
_CYCLE_MARKER = "\n## 기록\n```json\n"

_BRIEF_SECTIONS = ("사용자 원문", "합의된 요약", "범위 밖", "열린 질문", "대화 재개 지점")
_ADR_FIELDS = ("status", "context", "decision", "consequences", "source_question")
_NUMBERED = {"D": "directions", "Q": "questions", "ADR": "decisions", "C": "cycles"}


# --- Shared flat record grammar -------------------------------------------------


def _front_matter_text(name: str, text: str, required: set[str],
                       optional: frozenset[str] = frozenset()) -> tuple[dict, str]:
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        raise ValueError(f"{name}: missing front matter opening ---")
    try:
        end = lines.index("---", 1)
    except ValueError:
        raise ValueError(f"{name}: missing front matter closing ---") from None
    fields: dict = {}
    for line in lines[1:end]:
        if not line.strip():
            continue
        match = re.fullmatch(r"([a-z_]+):\s*(.*?)\s*", line)
        if not match:
            raise ValueError(f"{name}: expected flat 'key: value' front matter")
        key, value = match.groups()
        if key not in required | optional or key in fields:
            raise ValueError(f"{name}: unknown or duplicate field {key}")
        fields[key] = value
    if required - fields.keys():
        raise ValueError(f"{name}: missing fields {', '.join(sorted(required - fields.keys()))}")
    return fields, "\n".join(lines[end + 1:])


def _ordinary_text(path: Path) -> str:
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{path.name}: expected an ordinary file")
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{path.name}: must be UTF-8") from None


def _enum(fields: dict, key: str, choices: set[str]) -> str:
    # Same scalar grammar as gate.py: a JSON-quoted value equals its unquoted text.
    fields[key] = _text_scalar(fields[key])
    if fields[key] not in choices:
        raise ValueError(f"{key} must be one of {', '.join(sorted(choices))}")
    return fields[key]


def _utc(value: str) -> str:
    value = _text_scalar(value)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)", value):
        raise ValueError("date must be an ISO-8601 UTC datetime")
    if datetime.fromisoformat(value).utcoffset() != timedelta(0):
        raise ValueError("date must be UTC")
    return value


def _scalar(value: str) -> str:
    """Render one string as a flat front matter scalar that reads back unchanged."""
    try:
        if value == value.strip() and "\n" not in value and value.isprintable() and _text_scalar(value) == value:
            return value
    except ValueError:
        pass
    # Escape everything when the value holds characters that would split the line.
    return json.dumps(value, ensure_ascii=not value.isprintable())


def _project_dir(project_dir: Path) -> Path:
    project_dir = Path(project_dir)
    if project_dir.is_symlink():
        raise ValueError(f"{project_dir.name}: project directory must not be a symbolic link")
    return project_dir


def _write_atomic(path: Path, content: bytes) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_bytes(content)
    os.replace(temporary, path)


def _record_files(project_dir: Path, subdirectory: str, prefix: str) -> list[tuple[int, str, bytes]]:
    """Return (n, filename, bytes) of <subdirectory>/<prefix>-<n>.md in numeric order."""
    directory = _project_dir(project_dir) / subdirectory
    if not (directory.exists() or directory.is_symlink()):
        return []
    records = []
    for name, content in _files(directory):
        match = re.fullmatch(rf"{prefix}-({_ID})\.md", name)
        if not match:
            raise ValueError(f"{subdirectory}/{name}: expected {prefix}-<n>.md directly under {subdirectory}/")
        records.append((int(match[1]), name, content))
    return sorted(records)


def next_number(project_dir: Path, kind: Literal["D", "Q", "ADR", "C"]) -> int:
    """Return max existing record number of this kind plus one (1 when there is none)."""
    if kind not in _NUMBERED:
        raise ValueError(f"unknown record kind {kind!r}: expected D, Q, ADR or C")
    directory = _project_dir(project_dir) / _NUMBERED[kind]
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        raise ValueError(f"{directory.name}/: expected an ordinary directory")
    numbers = [0]
    if directory.exists():
        for path in directory.iterdir():
            match = re.fullmatch(rf"{kind}-({_ID})\.md", path.name)
            if match:
                numbers.append(int(match[1]))
    return max(numbers) + 1


# --- Spec paths -----------------------------------------------------------------

FEATURE_MAP_PATH = "map.md"
OUTLINE_PATH = "Outline.md"  # the owner-approved Outline
TERMS_PATH = "용어.md"
CONTRACTS_PATH = "contracts/index.md"  # holds '## 공유 계약'


def feature_doc_path(fid: str) -> str:
    """The overview, which the feature map links."""
    return f"features/{fid}/index.md"


def feature_requirements_path(fid: str) -> str:
    return f"features/{fid}/requirements.md"


def feature_paths_prefix(fid: str) -> str:
    return f"features/{fid}/"


def feature_of_spec_path(name: str) -> str | None:
    """Return the feature that owns a spec/-relative path, else None."""
    match = re.fullmatch(rf"features/({_FEATURE_ID})/.+", name)
    return match[1] if match else None


# --- Markdown documents ---------------------------------------------------------


def _markdown(lines: list[str], *, fences: list[tuple[int, int, str]] | None = None
              ) -> tuple[list[tuple[int, str]], bool]:
    """Return visible lines and whether a fence stayed open; optionally collect closed fences."""
    visible = []
    fence = None
    for number, line in enumerate(lines, 1):
        marker = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
        if fence is not None:
            if (marker and marker[1][0] == fence[0]
                    and len(marker[1]) >= len(fence) and not marker[2].strip()):
                if fences is not None:
                    fences.append((start, number, info))
                fence = None
            continue
        if marker:
            fence, info, start = marker[1], marker[2].strip(), number
            continue
        visible.append((number, line))
    return visible, fence is not None


def _section_spans(lines: list[str], heading: str) -> list[tuple[int, int]]:
    """Return [start, end) line indexes of the bodies of every '## <heading>' section."""
    headings = [(number - 1, line.rstrip()) for number, line in _markdown(lines)[0]
                if re.match(r"#{1,2}\s", line)]
    spans = []
    for position, (index, line) in enumerate(headings):
        if line == f"## {heading}":
            end = headings[position + 1][0] if position + 1 < len(headings) else len(lines)
            spans.append((index + 1, end))
    return spans


def _has_section(lines: list[str], heading: str) -> bool:
    return any(any(line.strip() for line in lines[start:end])
               for start, end in _section_spans(lines, heading))


def _definitions(lines: list[str]) -> dict[str, str]:
    """Reference link definitions outside fences, by lowercase label."""
    found: dict[str, str] = {}
    for _, line in _markdown(lines)[0]:
        if _DEFINITION.fullmatch(line):
            found.setdefault(line.split("]:", 1)[0].strip()[1:].lower(), line)
    return found


def _title(lines: list[str]) -> str | None:
    match = re.fullmatch(r"# (\S.*?)\s*", lines[0]) if lines else None
    return match[1] if match else None


def _cells(line: str, source: str) -> list[str]:
    line = line.strip()
    if len(line) < 2 or not line.endswith("|") or line.endswith("\\|"):
        raise ValueError(f"{source}: table row must start and end with '|': {line}")
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line[1:-1])]


def parse_feature_map_text(text: str, *, link_cells: bool = False) -> dict:
    """Read spec/map.md; shared repair can retain the full protected link cells."""
    source = f"spec/{FEATURE_MAP_PATH}"
    lines = text.splitlines()
    title = _title(lines)
    if title is None:
        raise ValueError(f"{source}: first line must be '# <title>'")
    spans = _section_spans(lines, "기능 지도")
    if len(spans) != 1:
        raise ValueError(f"{source}: expected exactly one '## 기능 지도' section")
    start, end = spans[0]
    tables: list[list[str]] = []
    previous = None
    for number, line in _markdown(lines)[0]:
        if start < number <= end and line.lstrip().startswith("|"):
            if previous != number - 1:
                tables.append([])
            tables[-1].append(line)
            previous = number
    if len(tables) != 1:
        raise ValueError(f"{source}: '## 기능 지도' must contain exactly one table")
    rows = [_cells(line, source) for line in tables[0]]
    opted_in = rows[0] == _AUTHORITY_HEADER
    if rows[0] != _TABLE_HEADER and not opted_in:
        raise ValueError(f"{source}: table header must be '| {' | '.join(_TABLE_HEADER)} |' "
                         "(optionally append 목표 권위)")
    columns, count = (5, "five") if opted_in else (4, "four")
    if (len(rows) < 2 or len(rows[1]) != columns
            or not all(re.fullmatch(r":?-+:?", cell) for cell in rows[1])):
        raise ValueError(f"{source}: table header needs a {count}-column separator row")
    features: list[dict] = []
    for row in rows[2:]:
        if len(row) != columns:
            raise ValueError(f"{source}: feature row must have {count} cells: {' | '.join(row)}")
        identifier = re.fullmatch(r"`([^`]+)`", row[0])
        if not identifier or not FEATURE_ID_RE.fullmatch(identifier[1]):
            raise ValueError(f"{source}: feature id must be a kebab-case id in backticks: {row[0]}")
        fid = identifier[1]
        if any(feature["id"] == fid for feature in features):
            raise ValueError(f"{source}: duplicate feature id {fid}")
        link = re.fullmatch(r"\[[^\]]*\]\(([^()\s]+)\)", row[1])
        expected = feature_doc_path(fid)
        if not link or link[1] != expected:
            raise ValueError(f"{source}: file cell of {fid} must link to {expected}")
        band = _BAND.fullmatch(row[2])
        if not band or int(band[1]) > int(band[2]):
            raise ValueError(f"{source}: REQ band of {fid} must be REQ-<lo>..REQ-<hi> with lo <= hi")
        low, high = int(band[1]), int(band[2])
        for other in features:
            if low <= other["band"][1] and other["band"][0] <= high:
                raise ValueError(f"{source}: REQ bands of {other['id']} and {fid} overlap")
        if not row[3]:
            raise ValueError(f"{source}: feature {fid} needs a one-line description")
        feature = {"id": fid, "file": link[1], "band": [low, high], "summary": row[3]}
        if link_cells:
            feature["link"] = row[1]
        if opted_in:
            if row[4] not in {"target", "specs"}:
                raise ValueError(f"{source}: feature {fid} 목표 권위 must be specs or target")
            feature["authority"] = row[4]
        features.append(feature)
    if not features:
        raise ValueError(f"{source}: feature table lists no feature")
    return {"title": title, "features": features, **({"slice": True} if opted_in else {})}


def _spec_file(project_dir: Path, name: str) -> str:
    spec = _project_dir(project_dir) / "spec"
    path = spec / name
    parents = list(path.parents)
    if any(parent.is_symlink() for parent in parents[:parents.index(spec) + 1]):
        raise ValueError(f"spec/{name}: parent directory must not be a symbolic link")
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"spec/{name}: missing ordinary file")
    return _ordinary_text(path)


def parse_index(project_dir: Path) -> dict:
    """Read the title and feature map of the project."""
    return parse_feature_map_text(_spec_file(project_dir, FEATURE_MAP_PATH))


def _json_block(text: str, heading: str) -> object:
    from productforge.slice_plan import decode_json

    lines = text.splitlines()
    spans = _section_spans(lines, heading)
    if len(spans) != 1:
        raise ValueError(f"expected exactly one '## {heading}' section")
    start, end = spans[0]
    body = "\n".join(lines[start:end]).strip()
    match = re.fullmatch(r"```json\n(.+)\n```", body, flags=re.DOTALL)
    if not match:
        raise ValueError(f"## {heading} must contain exactly one fenced JSON block")
    return decode_json(match[1])


def _target_locator(text: str, *, required: bool) -> dict | None:
    from productforge.slice_plan import locator

    if not required and not _section_spans(text.splitlines(), "Target locator"):
        return None
    return locator(_json_block(text, "Target locator"))


def feature_authority(project_tree, fid: str) -> dict | None:
    """Read intent from a project directory, pinned tree, or spec-relative blob snapshot."""
    _check_feature_id(fid)
    if hasattr(project_tree, "blob"):
        def read(name):
            return _decode(f"spec/{name}", project_tree.blob(f"spec/{name}"))
    elif isinstance(project_tree, (Path, str)):
        def read(name):
            return _spec_file(Path(project_tree), name)
    else:
        items = list(project_tree.items() if isinstance(project_tree, dict) else project_tree)
        contents = dict(items)
        if len(contents) != len(items):
            raise ValueError("ambiguous Spec snapshot: duplicate paths")

        def read(name):
            if name not in contents or not isinstance(contents[name], bytes):
                raise ValueError(f"spec/{name}: missing ordinary blob in snapshot")
            return _decode(f"spec/{name}", contents[name])
    index = parse_feature_map_text(read(FEATURE_MAP_PATH))
    for row in index["features"]:
        if row["id"] == fid and "authority" in row:
            authority = row["authority"]
            return {"authority": authority,
                    "locator": _target_locator(read(row["file"]), required=authority == "target")}
    return None


def pointer_only_requirements(files: list[tuple[str, bytes]]) -> set[str]:
    """Recognize only exact target stubs on a valid opted-in map with a valid locator."""
    contents = dict(files)
    if FEATURE_MAP_PATH not in contents:
        return set()
    index = parse_feature_map_text(_decode(f"spec/{FEATURE_MAP_PATH}", contents[FEATURE_MAP_PATH]))
    stubs = set()
    for feature in index["features"]:
        if feature.get("authority") != "target":
            continue
        fid = feature["id"]
        path = feature_requirements_path(fid)
        if path not in contents or not _is_pointer_stub(_decode(path, contents[path]).splitlines()):
            continue
        overview = _decode(feature["file"], contents.get(feature["file"], b""))
        _target_locator(overview, required=True)
        stubs.add(path)
    return stubs


def _is_pointer_stub(lines: list[str]) -> bool:
    return _title(lines) is not None and [line for line in lines[1:] if line.strip()] == ["[대상 권위](index.md)"]


def feature_text_has_ac_gap(text: str) -> bool:
    """Check for missing ACs or Verify methods with the readiness gate's grammar."""
    return _check_specs([("feature.md", text.encode("utf-8"))], [])


def feature_ac_gaps(project_dir: Path) -> list[str]:
    """List features with incomplete AC/Verify coverage in feature map order."""
    return [feature["id"] for feature in parse_index(project_dir)["features"]
            if feature_text_has_ac_gap(_spec_file(project_dir, feature_requirements_path(feature["id"])))]


def _check_feature_id(fid: str) -> None:
    if not isinstance(fid, str) or not FEATURE_ID_RE.fullmatch(fid):
        raise ValueError(f"invalid feature id {fid!r}")


def feature_files(project_dir: Path, fid: str) -> list[tuple[str, bytes]]:
    """Return every file of one feature as sorted (spec/-relative path, bytes).

    A missing feature directory raises ValueError.
    """
    _check_feature_id(fid)
    prefix = feature_paths_prefix(fid)
    spec = Path(project_dir) / "spec"
    directory = spec / "features" / fid
    if any(path.is_symlink() for path in (spec, spec / "features", directory)) or not directory.is_dir():
        raise ValueError(f"spec/{prefix}: missing ordinary directory")
    return [(prefix + name, content) for name, content in _files(directory)]


def feature_requirements(project_dir: Path, fid: str) -> list[str]:
    """Return the REQ ids of the feature's requirements document in file order."""
    _check_feature_id(fid)
    name = feature_requirements_path(fid)
    lines = _spec_file(project_dir, name).splitlines()
    if _is_pointer_stub(lines):
        intent = feature_authority(project_dir, fid)
        if not intent or intent["authority"] != "target":
            raise ValueError(f"spec/{name}: pointer-only requirements need target intent and locator")
        return []
    visible, unclosed = _markdown(lines)
    if unclosed:
        raise ValueError(f"spec/{name}: unclosed code fence")
    requirements: list[str] = []
    for number, line in visible:
        match = _REQ.fullmatch(line)
        if match:
            if match[1] in requirements:
                raise ValueError(f"spec/{name}:{number}: duplicate {match[1]}")
            requirements.append(match[1])
        elif _MALFORMED_REQ.match(line):
            raise ValueError(f"spec/{name}:{number}: malformed REQ heading; use '## REQ-<n>: <title>'")
    return requirements


def _link_targets(visible: list[tuple[int, str]]) -> Iterator[tuple[int, str]]:
    for number, line in visible:
        # Links quoted as inline code are examples, not relations.
        line = _INLINE_CODE.sub("code", line)
        for match in _INLINE_LINK.finditer(line):
            yield number, match[1]
        definition = _DEFINITION.fullmatch(line)
        if definition:
            yield number, definition[1]


def _resolve_link(source: str, target: str) -> str | None:
    """Return the spec/-relative destination, None for external or same-file links."""
    if target.startswith("<"):
        target = target[1:-1]
    if re.match(r"(?i)(https?|mailto):", target):
        return None
    path = target.split("#", 1)[0]
    if not path:
        if target.startswith("#"):
            return None
        raise ValueError("empty link target")
    if re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", path) or path.startswith("/"):
        raise ValueError("link must be relative and stay inside spec/")
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(source), unquote(path)))
    if resolved == ".." or resolved.startswith(("../", "/")):
        raise ValueError("link leaves spec/")
    return resolved


def _snapshot(project_dir: Path) -> list[tuple[str, bytes]]:
    """Snapshot spec/ rejecting links and special files anywhere inside it."""
    return _files(_project_dir(project_dir) / "spec")


def _file_links(name: str, visible: list[tuple[int, str]], names: set[str]) -> set[str]:
    """File-level reachability; node and fragment validity are checked by spec_graph."""
    from productforge.spec_graph import _links

    targets = {target for _, line in visible for _, _, target, _ in _links(line)}
    targets.update(match[1] for _, line in visible if (match := _DEFINITION.fullmatch(line)))
    links = set()
    for target in targets:
        try:
            destination = _resolve_link(name, target)
        except ValueError:
            continue
        if destination in names:
            links.add(destination)
    return links


def _unreachable(documents: dict[str, list[str]], graph: dict[str, set[str]]) -> list[str]:
    reached = {OUTLINE_PATH}
    pending = [OUTLINE_PATH]
    while pending:
        for destination in graph.get(pending.pop(), ()):
            if destination not in reached:
                reached.add(destination)
                pending.append(destination)
    return [f"spec/{name}: not reachable from spec/Outline.md" for name in sorted(documents.keys() - reached)]


def _sliced_map(files: dict[str, bytes]) -> bool:
    try:
        return bool(parse_feature_map_text(files[FEATURE_MAP_PATH].decode("utf-8")).get("slice"))
    except (KeyError, ValueError):
        return False  # The map check reports missing or malformed input.


def _outline_failures(files: list[tuple[str, bytes]]) -> list[str]:
    """Mechanical structure checks over one in-memory spec/ snapshot."""
    failures: list[str] = []
    names = {name for name, _ in files}
    documents: dict[str, list[str]] = {}
    for name, content in files:
        if name.endswith(".md"):
            try:
                documents[name] = content.decode("utf-8").splitlines()
            except UnicodeDecodeError:
                failures.append(f"spec/{name}: Markdown must be UTF-8")
    for name in sorted(names):
        if not SPEC_PATH_RE.fullmatch(name):
            failures.append(f"spec/{name}: not an allowed path")
    for name in (OUTLINE_PATH, FEATURE_MAP_PATH, "choices.md", TERMS_PATH, CONTRACTS_PATH):
        if name not in names:
            failures.append(f"spec/{name}: missing")
    if TERMS_PATH in documents:
        from productforge import terms

        failures += terms.failures(dict(files)[TERMS_PATH])

    for name, lines in sorted(documents.items()):
        # The feature map reader reports map.md's own title.
        if name != FEATURE_MAP_PATH and _title(lines) is None:
            failures.append(f"spec/{name}: first line must be '# <title>'")
    for heading, home in (("기능 지도", FEATURE_MAP_PATH), ("공유 계약", CONTRACTS_PATH)):
        if _section_spans(documents.get(OUTLINE_PATH, []), heading):
            failures.append(f"spec/Outline.md: '## {heading}' belongs in spec/{home}")
    for name, heading in (("choices.md", "설계 선택"), (CONTRACTS_PATH, "공유 계약")):
        if name in documents and not _has_section(documents[name], heading):
            failures.append(f"spec/{name}: missing non-empty '## {heading}' section")

    index = None
    if FEATURE_MAP_PATH in documents:
        try:
            index = parse_feature_map_text("\n".join(documents[FEATURE_MAP_PATH]))
        except ValueError as error:
            failures.append(str(error))
    pointer_stubs = set()
    if index is not None:
        listed = set()
        for feature in index["features"]:
            fid = feature["id"]
            listed.add(fid)
            overview, requirements = feature_doc_path(fid), feature_requirements_path(fid)
            for name in (overview, requirements):
                if name not in names:
                    failures.append(f"spec/{name}: listed in the feature map but missing")
            if "authority" in feature and overview in documents:
                try:
                    _target_locator("\n".join(documents[overview]), required=feature["authority"] == "target")
                    if requirements in documents:
                        req_lines = documents[requirements]
                        if feature["authority"] == "target" and _is_pointer_stub(req_lines):
                            pointer_stubs.add(requirements)
                        elif feature["authority"] == "target" and not _has_section(req_lines, "Change contract"):
                            failures.append(f"spec/{requirements}: target-owned requirements need a labelled Change contract or pointer stub")
                except ValueError as error:
                    failures.append(f"spec/{overview}: {error}")
        directories = {name.split("/")[1] for name in names
                       if name.startswith("features/") and name.count("/") > 1}
        for fid in sorted(directories - listed):
            failures.append(f"spec/features/{fid}/: not listed in the feature map")

    from productforge.spec_graph import _visible

    graph = {}
    for name, lines in sorted(documents.items()):
        visible, _ = _visible(lines)
        if (re.fullmatch(r"features/[^/]+/requirements\.md", name) and name not in pointer_stubs
                and not any(_REQ.fullmatch(line) for _, line in visible)):
            failures.append(f"spec/{name}: needs at least one '## REQ-<n>: <title>' heading")
        graph[name] = _file_links(name, visible, names)

    for name in sorted(documents):
        overview = re.fullmatch(r"features/([^/]+)/index\.md", name)
        if overview:
            target = feature_requirements_path(overview[1])
            if target not in graph[name]:
                failures.append(f"spec/{name}: must link to requirements.md")
    if OUTLINE_PATH in documents:
        for target in (FEATURE_MAP_PATH, "choices.md", TERMS_PATH, CONTRACTS_PATH):
            if target in names and target not in graph[OUTLINE_PATH]:
                failures.append(f"spec/Outline.md: must link to {target}")
        failures += _unreachable(documents, graph)
    return failures


def outline_check(project_dir: Path) -> list[str]:
    """Return mechanical outline failures of <project>/spec/; an empty list passes."""
    try:
        files = _snapshot(project_dir)
        from productforge import spec_graph_inputs
        problems, _ = spec_graph_inputs.inputs(dict(files), spec_graph_inputs.decisions(project_dir), project_dir.name).check()
    except (OSError, ValueError) as error:
        return [str(error)]
    return [*_outline_failures(files), *(spec_graph_inputs.location(problem) for problem in problems if problem.rule == "a")]


# --- Outline --------------------------------------------------------------------

_OWNER_IDS = re.compile(r"(?<![A-Za-z0-9_-])(?:REQ|AC|ADR|D|Q|C|I|F|X)-[0-9]+(?:-[0-9]+)?(?![A-Za-z0-9_-])")
_DEFINED_ID = re.compile(r"(?m)^(?:#{2,3} |- |\| *)((?:REQ|AC|F|X)-[0-9]+(?:-[0-9]+)?)(?=[ :|]|$)")
_OWNER_CIRCLED = re.compile(r"[\u2460-\u249b\u24ea-\u24ff\u2776-\u2793\u3251-\u325f\u32b1-\u32bf]")
_OWNER_EMOJI = re.compile(r"[\U0001f000-\U0001faff\u2600-\u26ff\u2700-\u27bf\ufe0f\u20e3]")
_OWNER_HTML = re.compile(r"<!--|<![A-Z]|<\?|<(?!br\s*/?>)/?[A-Za-z][A-Za-z0-9-]*(?=[\s/>])", re.IGNORECASE)
_OWNER_IMAGE = re.compile(r"(?<!\\)!\[[^\]]*\]")
_FLOWCHART = re.compile(r"(?m)^\s*(?:%%[^\n]*\n\s*)*(?:flowchart|graph)\b")


def _owner_markdown(text: str):
    from productforge import spec_graph

    lines = text.splitlines()
    fences: list[tuple[int, int, str]] = []
    visible, unclosed = spec_graph._visible(lines, fences=fences)
    headings = [(n, match[2] if match[1] == "##" else "") for n, line in visible
                if (match := spec_graph._HEADING.fullmatch(line)) and len(match[1]) <= 2]
    diagrams = [(start, "\n".join(lines[start:end - 1])) for start, end, info in fences
                if info.lower() == "mermaid"]
    return visible, headings, diagrams, unclosed


def _in_owner_section(line: int, headings: list[tuple[int, str]], section: str) -> bool:
    return next((name for n, name in reversed(headings) if n < line), "") == section


def owner_flowchart(page: str) -> str:
    """Return the source of the first flowchart in the owner's overview section."""
    from productforge import spec_graph

    _, headings, diagrams, _ = _owner_markdown(page)
    return next((diagram for start, diagram in diagrams if _FLOWCHART.match(diagram)
                 and _in_owner_section(start, headings, spec_graph.OVERVIEW)), "")


def record_ids(names: Iterable[str], spec: Iterable[bytes], cycles: Iterable[bytes]) -> set[str]:
    """IDs that exist in this project; a lookalike product name such as F-16 is ordinary text."""
    ids = {Path(name).stem for name in names}
    for raw in spec:
        ids.update(_DEFINED_ID.findall(raw.decode("utf-8", errors="replace")))
    for raw in cycles:
        ids.update(re.findall(rf'"id": "({DIRECTION_ID})"', raw.decode("utf-8", errors="replace")))
    return ids


def owner_page_failures(page: bytes, mapped_features: Iterable[str] | None, existing_ids: Iterable[str]) -> list[str]:
    """Check a new or revised Outline; missing Mermaid tooling is an operational error."""
    from productforge import mermaid, spec_graph

    try:
        text = page.decode("utf-8")
    except UnicodeDecodeError as error:
        line = page[:error.start].count(b"\n") + 1
        return [f"spec/Outline.md:{line}: Save the Outline as UTF-8."]
    visible, headings, diagrams, unclosed = _owner_markdown(text)
    tables = list(spec_graph._read_rows(visible))
    failures: list[tuple[int, str]] = []

    def fail(line: int, message: str) -> None:
        failures.append((line, message))

    g = spec_graph
    order = (g.OVERVIEW, "", g.SCOPE, g.NAMES, g.READING)  # "" stands for the freely named chapters.
    sections: dict[str, int] = {}
    chapters: list[tuple[int, int]] = []
    last = 0
    ends = [n for n, _ in headings[1:]] + [len(text.splitlines()) + 1]
    for (n, name), end in zip(headings, ends):
        if not name:
            continue
        if name in sections:
            fail(n, f"Combine this duplicate '## {name}' with line {sections[name]}.")
            continue
        sections[name] = n
        position = order.index(name) if name in order else 1
        if position == 1:
            chapters.append((n, end))
        if position < last:
            fail(n, f"Move '## {name}': the order is '{g.OVERVIEW}', the chapters, '{g.SCOPE}', '{g.NAMES}', '{g.READING}'.")
        last = max(last, position)
    first = min(sections.values(), default=1)
    for name in (g.OVERVIEW, g.SCOPE, g.READING):
        if name not in sections:
            fail(first, f"Add the '## {name}' section in the order in pf-spec-author.")
    if not chapters:
        fail(first, f"Explain the product in chapters between '## {g.OVERVIEW}' and '## {g.SCOPE}'.")
    if (flow := sections.get(g.OVERVIEW)) and not owner_flowchart(text):
        fail(flow, f"Add a ```mermaid block that starts with 'flowchart' or 'graph' to '## {g.OVERVIEW}'.")
    if unclosed:
        fail(len(text.splitlines()), "Close the last fenced block.")

    found = list(g._find_items(visible, tables))
    names: dict[str, int] = {}
    linked: set[str] = set()
    mapped = None if mapped_features is None else set(mapped_features)
    existing = set(existing_ids)
    for one in found:
        item = one.item
        if not item.name:
            fail(item.line, "Start this situation with its name in bold, such as '- **받는 도중에 끊겼다면,** ...'."
                 if item.table == g.SITUATION else "Give this item a name; see the item forms in pf-spec-author.")
        elif item.name in names:
            fail(item.line, f"Use a different item name from '{item.name}' on line {names[item.name]}; "
                            "add the situation or result that tells them apart.")
        else:
            names[item.name] = item.line
        if item.table != g.FEATURE:
            continue
        links = list(g._links(one.text))
        if not links and one.valid:
            continue  # An unlinked feature name means the existing behavior stays.
        if not one.valid or posixpath.normpath(unquote(links[0][2])) != feature_doc_path(item.feature):
            fail(item.line, "After '자세한 내용:' write only feature names separated by commas, each linked to its "
                            "overview (features/<fid>/index.md).")
        elif mapped is not None and item.feature not in mapped:
            fail(item.line, "Link only features listed in map.md; leave unchanged, unmapped features unlinked.")
        elif item.feature in linked:
            fail(item.line, "Give this mapped feature one '자세한 내용:' link, in the chapter that explains it.")
        else:
            linked.add(item.feature)
    explained = {one.chapter for one in found if one.item.table == g.FEATURE}
    for n, _ in chapters:
        if n not in explained:
            fail(n, "End this chapter's explanation with a '자세한 내용:' line naming its features, before the first '###'.")
    if mapped is not None and chapters:  # Otherwise the missing chapters are the one error.
        for missing in sorted(mapped - linked):
            fail(chapters[0][0], f"Link the mapped feature '{missing}' in the '자세한 내용:' line of its chapter.")

    for n, line in visible:
        if ((heading := g._HEADING.fullmatch(line)) and len(heading[1]) == 3 and re.match("소유자가|문제가", heading[2])
                and heading[2] != g.SITUATION and not g._DECISION_HEADING.match(heading[2])
                and any(start < n < end for start, end in chapters)):
            fail(n, f"Write this heading as '### {g.DECISION}: <이름>' or '### {g.SITUATION}', or give it another title.")
    scope_columns = set()
    for n, header, rows in tables:
        if len(header) > 4:
            fail(n, "Use at most four columns in this table.")
        for line, row in rows:
            if len(g._cells(row)) > 4 and len(header) <= 4:
                fail(line, "Use at most four cells in this row; escape a literal pipe as '\\|'.")
        if _in_owner_section(n, headings, g.SCOPE):
            scope_columns.update(header)
            for name in header:
                if name not in g.SCOPE_COLUMNS:
                    fail(n, f"Use only these columns here: {', '.join(g.SCOPE_COLUMNS)}.")
        elif _in_owner_section(n, headings, g.NAMES):
            body = re.sub(r"\s+", " ", " ".join(g._plain(t) for m, t in visible if m < sections[g.NAMES]))
            for line, row in rows:
                cells = g._cells(row)
                for term in g._plain(row[slice(*cells[0])]).split(",") if cells else ():
                    if term.strip() and term.strip() not in body:
                        fail(line, f"Remove '{term.strip()}'; the Outline never uses this name.")
    if g.SCOPE in sections:
        for name in (g.SCOPE_COLUMNS[0], g.SCOPE_COLUMNS[-1]):
            if name not in scope_columns:
                fail(sections[g.SCOPE], f"Add a table here with a '{name}' column.")

    for n, line in visible:
        if _DEFINITION.fullmatch(line):
            continue
        markup = spec_graph._mask(line, (span for _, span in spec_graph._code(line)))
        if _OWNER_IMAGE.search(markup):
            fail(n, "Replace the image with text or a Mermaid diagram.")
        if re.match(r" {0,3}(?:>[ \t]*)+\[!", markup):
            fail(n, "Replace the callout with plain text.")
        # Link destinations are not displayed; do not flag IDs, HTML delimiters or emoji there.
        for start, end, _, label in reversed(list(spec_graph._links(markup))):
            markup = markup[:start] + label + markup[end:]
        if _OWNER_HTML.search(markup):
            fail(n, "Use Markdown instead of HTML; only <br> is allowed. Write a placeholder as plain words "
                    "and delete comments.")
        shown = spec_graph._plain(line)
        if found := sorted({match[0] for match in _OWNER_IDS.finditer(shown)} & existing):
            fail(n, f"Replace the record ID {', '.join(found)} with its readable name.")
        if _OWNER_CIRCLED.search(shown):
            fail(n, "Use ordinary numbers instead of circled numbers.")
        if _OWNER_EMOJI.search(_OWNER_CIRCLED.sub("", shown)):
            fail(n, "Write the meaning in words instead of emoji or symbols, such as '가능' or '주의'.")

    if diagrams:
        for (start, _), error in zip(diagrams, mermaid.check_syntax([diagram for _, diagram in diagrams]), strict=True):
            if error:
                fail(start + error["line"], f"Fix the Mermaid syntax: {error['message']}")
    return [f"spec/Outline.md:{line}: {message}" for line, message in sorted(failures)]


# --- Directions -----------------------------------------------------------------


def _outline_edits(lines: list[str]) -> list[tuple[str, str]]:
    """Read the exact old and new text of each pair; the fences alternate `old` and `new`."""
    texts, rest = [], iter(lines)
    for line in rest:
        if not line.strip():
            continue
        wanted = "new" if len(texts) % 2 else "old"
        fence = re.fullmatch(rf"(`{{3,}}){wanted}\s*", line)
        if not fence:
            raise ValueError(f"Outline edits: expected a fenced `{wanted}` block, found {line!r}")
        block = []
        for inner in rest:
            if inner.rstrip() == fence[1]:
                break
            block.append(inner)
        else:
            raise ValueError("Outline edits: unclosed fence")
        texts.append("\n".join(block))
    pairs = list(zip(texts[::2], texts[1::2]))
    if not pairs or len(texts) % 2 or any(not old or old == new for old, new in pairs):
        raise ValueError("Outline edits need pairs of a non-empty old text and a different new text")
    return pairs


def _parse_direction(name: str, n: int, text: str) -> dict:
    try:
        fields, body = _front_matter_text(name, text, _DIRECTION_FIELDS, frozenset({"replaces"}))
        kind = _enum(fields, "kind", set(DIRECTION_STATUSES))
        status = _enum(fields, "status", set(DIRECTION_STATUSES[kind]))
        replaces = fields.get("replaces")
        if replaces is not None:
            target = re.fullmatch(rf"D-({_ID})", replaces)
            if kind != "adjust" or not target or int(target[1]) >= n:
                raise ValueError("replaces is only for adjust and must name one earlier D-<n>")
        _enum(fields, "recorded_by", {"blacksmith"})
        date = _utc(fields["date"])
        lines = body.split("\n")
        while lines and not lines[0].strip():
            lines.pop(0)
        # The user's words are verbatim and may hold headings: the last marker splits.
        markers = [index for index, line in enumerate(lines) if line.rstrip() == "## Directives"]
        if not lines or lines[0].rstrip() != "## User words" or not markers:
            raise ValueError("expected '## User words' followed by '## Directives'")
        words = "\n".join(lines[1:markers[-1]]).strip("\n")
        if not words.strip():
            raise ValueError("User words must be non-empty")
        directives: list[str] = []
        seen: set[str] = set()
        trailing = lines[markers[-1] + 1:]
        plan = abandon = edits = None
        if kind == "outline_edit":
            marker = next((i for i, line in enumerate(trailing) if line.rstrip() == "## Outline edits"), None)
            if marker is None:
                raise ValueError("outline_edit needs an '## Outline edits' section")
            edits, trailing = _outline_edits(trailing[marker + 1:]), trailing[:marker]
        plan_markers = [index for index, line in enumerate(trailing) if line.rstrip() == "## Slice plan"]
        if plan_markers:
            from productforge.slice_plan import FID, validate_plan

            plan_text = "\n".join(trailing[plan_markers[0]:])
            if kind != "outline_revise":
                raise ValueError("only outline_revise can carry a Slice plan")
            plan = validate_plan(_json_block(plan_text, "Slice plan"))
            if _section_spans(plan_text.splitlines(), "Slice abandonment"):
                marker = _json_block(plan_text, "Slice abandonment")
                if (not isinstance(marker, list) or not marker or len(marker) != len(plan["transfers"])
                        or any(not isinstance(fid, str) or not FID.fullmatch(fid) for fid in marker)
                        or set(marker) != plan["transfers"].keys() or plan["slice_id"] == f"D-{n}"):
                    raise ValueError("Slice abandonment must name the original slice and restored features")
                abandon = marker
            headings = [line for _, line in _markdown(plan_text.splitlines())[0] if line.startswith("## ")]
            if headings != ["## Slice plan", *(["## Slice abandonment"] if abandon else [])]:
                raise ValueError("unexpected slice direction section")
            trailing = trailing[:plan_markers[0]]
        for line in trailing:
            if not line.strip():
                continue
            match = re.fullmatch(rf"- (D{_ID}): (\S.*?)\s*", line)
            if not match or match[1] in seen:
                raise ValueError("expected unique '- D<k>: <restatement>' directives")
            seen.add(match[1])
            directives.append(f"{match[1]}: {match[2]}")
        if not directives and kind not in _EMPTY_DIRECTIVES_ALLOWED:
            raise ValueError(f"{kind} needs at least one directive")
    except ValueError as error:
        message = str(error).removeprefix(f"{name}: ")
        raise ValueError(f"directions/{name}: {message}") from None
    return {"id": f"D-{n}", "n": n, "kind": kind, "status": status, "recorded_by": "blacksmith",
            "date": date, "user_words": words, "directives": directives,
            **({"replaces": replaces} if replaces else {}),
            **({"outline_edits": edits} if edits else {}),
            **({"slice_plan": plan} if plan is not None else {}), **({"abandoned": abandon} if abandon else {})}


def _decode(location: str, content: bytes) -> str:
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{location}: must be UTF-8") from None


def parse_directions(project_dir: Path) -> list[dict]:
    """Read directions/D-<n>.md in numeric order; each directive is 'D<k>: <text>'."""
    return validate_replacements([_parse_direction(name, n, _decode(f"directions/{name}", content))
                                  for n, name, content in _record_files(project_dir, "directions", "D")])


def validate_replacements(directions: list[dict]) -> list[dict]:
    by_id = {d["id"]: d for d in directions}
    used = set()
    for direction in directions:
        if replaces := direction.get("replaces"):
            target = by_id.get(replaces, {})
            if target.get("kind") != "adjust" or target.get("status") != direction["status"]:
                raise ValueError(f"directions/{direction['id']}.md: {replaces} must be a queued adjust, "
                                 "and both records must be marked applied together")
            if replaces in used or "replaces" in target:
                raise ValueError(f"directions/{direction['id']}.md: {replaces} is already part of a replacement")
            used.add(replaces)
    return directions


def queued_adjustments(directions: Iterable[dict]) -> list[dict]:
    """Schedule only the new direction; the replaced record stays queued until application."""
    queued = [d for d in directions if d["kind"] == "adjust" and d["status"] == "queued"]
    replaced = {d.get("replaces") for d in queued}
    return [d for d in queued if d["id"] not in replaced]


def last_outline_approval(directions: Iterable[dict]) -> dict | None:
    """Return the latest approval: of the whole Outline, or of one exact sentence change."""
    return max((row for row in directions
                if row["kind"] in ("outline_approve", "outline_edit") and row["status"] == "confirmed"),
               key=lambda row: row["n"], default=None)


def outline_locked(directions: Iterable[dict]) -> bool:
    """After an approval no model writes the Outline until a confirmed outline_revise reopens it.

    A slice plan reopens it only when the plan itself names the Outline.
    """
    def reopens(row: dict) -> bool:
        if row["kind"] != "outline_revise" or row["status"] == "draft":
            return False
        plan = row.get("slice_plan")
        return plan is None or f"spec/{OUTLINE_PATH}" in {*plan["spec_adds"], *(e["path"] for e in plan["spec_scope"]["edits"])}

    records = list(directions)
    last = last_outline_approval(records)
    return last is not None and not any(row["n"] > last["n"] and reopens(row) for row in records)


def current_outline_approval(directions: Iterable[dict]) -> dict | None:
    """Return the latest confirmed approval unless a later revision supersedes it."""
    records = list(directions)
    latest = last_outline_approval(records)
    if latest and not any(row["kind"] == "outline_revise" and row["n"] > latest["n"] for row in records):
        return latest
    return None


def update_direction_statuses(project_dir: Path, ids: Iterable[str], status: str) -> list[str]:
    """Apply replacements and their targets in the same cycle record step (retry-safe)."""
    directory = project_dir / "directions"
    updates = {}
    for did in ids:
        path = directory / f"{did}.md"
        match = re.fullmatch(rf"D-({_ID})", did)
        if not match:
            raise ValueError("Expected D-<n> direction ID")
        direction = _parse_direction(path.name, int(match[1]), _ordinary_text(path))
        if status == "applied" and (replaces := direction.get("replaces")):
            updates[replaces] = directory / f"{replaces}.md"
        updates[did] = path
    for path in updates.values():
        set_direction_status(path, status)
    return list(updates)


def set_direction_status(path: Path, status: str) -> None:
    """Rewrite only the status field of one valid direction record."""
    path = Path(path)
    match = re.fullmatch(rf"D-({_ID})\.md", path.name)
    if not match:
        raise ValueError(f"{path.name}: expected D-<n>.md")
    text = _ordinary_text(path)
    record = _parse_direction(path.name, int(match[1]), text)
    if status not in DIRECTION_STATUSES[record["kind"]]:
        raise ValueError(f"{path.name}: status {status!r} is not valid for {record['kind']}")
    if status == record["status"]:
        return
    lines = text.splitlines(keepends=True)
    for index in range(1, len(lines)):
        content = lines[index].splitlines()[0]
        if content == "---":
            break
        if content.startswith("status:"):
            lines[index] = f"status: {status}" + lines[index][len(content):]
            break
    _write_atomic(path, "".join(lines).encode("utf-8"))


# --- Questions, decisions and brief ---------------------------------------------


def _parse_question(name: str, n: int, content: bytes) -> dict:
    failures: list[str] = []
    _check_question(name, content, failures)
    # gate reports a well-formed open blocking question as a failure too.
    malformed = [failure for failure in failures
                 if not failure.startswith(f"questions/{name}: open blocking question (")]
    if malformed:
        raise ValueError("; ".join(malformed))
    fields, body = _front_matter_text(name, content.decode("utf-8"),
                                      {"blocking", "requirement", "raised_by", "status", "answer"})
    return {"id": f"Q-{n}", "n": n, "blocking": fields["blocking"] == "true",
            "requirement": _text_scalar(fields["requirement"]),
            "raised_by": _text_scalar(fields["raised_by"]), "status": fields["status"],
            "answer": None if fields["answer"] == "null" else _text_scalar(fields["answer"]),
            "text": body.strip()}


def parse_questions(project_dir: Path) -> list[dict]:
    """Read questions/Q-<n>.md in numeric order."""
    return [_parse_question(name, n, content)
            for n, name, content in _record_files(project_dir, "questions", "Q")]


def write_question(project_dir: Path, question: dict, n: int) -> Path:
    """Create questions/Q-<n>.md as an open question; an identical retry is a no-op.

    question holds requirement (REQ-<n> or 'none'), raised_by, text and boolean blocking.
    An existing file with other content raises ValueError and stays unchanged.
    """
    if type(n) is not int or n < 1:
        raise ValueError("question number must be a positive integer")
    if not isinstance(question, dict) or type(question.get("blocking")) is not bool:
        raise ValueError("question needs a boolean blocking field")
    for key in ("requirement", "raised_by", "text"):
        if not isinstance(question.get(key), str) or not question[key].strip():
            raise ValueError(f"question needs a non-empty {key}")
    requirement = question["requirement"].strip()
    if not re.fullmatch(rf"REQ-{_ID}|none", requirement):
        raise ValueError(f"question requirement must be REQ-<n> or none, got {requirement!r}")
    content = (
        "---\n"
        f"blocking: {'true' if question['blocking'] else 'false'}\n"
        f"requirement: {requirement}\n"
        f"raised_by: {_scalar(question['raised_by'].strip())}\n"
        "status: open\n"
        "answer: null\n"
        "---\n"
        f"{question['text'].strip()}\n"
    ).encode("utf-8")
    name = f"Q-{n}.md"
    _parse_question(name, n, content)
    directory = _project_dir(project_dir) / "questions"
    if directory.is_symlink():
        raise ValueError("questions/: must not be a symbolic link")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    if path.exists() or path.is_symlink():
        if not path.is_symlink() and path.read_bytes() == content:
            return path
        raise ValueError(f"questions/{name}: already exists with different content")
    _write_atomic(path, content)
    return path


def _plain(value: str) -> str:
    """Drop YAML quoting; prose that merely starts with a quote stays as it is."""
    try:
        return _text_scalar(value)
    except ValueError:
        return value


def _decision_frontmatter(name: str, content: bytes) -> tuple[list[str], int, dict[str, str], str]:
    """Parse the ADR fields and normalize status, including indented block scalars."""
    location = f"decisions/{name}"
    lines = _decode(location, content).splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError(f"{location}: missing front matter delimiters")
    end = lines.index("---", 1)
    fields: dict[str, list[str]] = {}
    key = None
    for line in lines[1:end]:
        if not line.strip():
            continue
        if line[0].isspace() and key is not None:
            fields[key].append(line.strip())
            continue
        match = re.fullmatch(r"([a-z_]+):\s*(.*?)\s*", line)
        if not match or match[1] in fields:
            raise ValueError(f"{location}: expected unique 'key: value' front matter")
        key = match[1]
        fields[key] = [match[2]]
    values = {}
    text = ""
    for field, parts in fields.items():
        block = bool(re.fullmatch(r"[|>][+-]?", parts[0]))
        value = " ".join(part for part in (parts[1:] if block else parts) if part).strip()
        if field == "decision":
            text = value if block else _plain(value)
        values[field] = value
    status = values.get("status", "").strip("\"'")
    if status in ("", "null", "~"):
        raise ValueError(f"{location}: missing non-empty status")
    if status not in ("proposed", "accepted", "superseded"):
        raise ValueError(f"{location}: status must be proposed, accepted or superseded")
    return lines, end, {**values, "status": status}, text


def decision_status(name: str, content: bytes) -> str | None:
    """Read status without validating the rest of the record or its question link."""
    try:
        return _decision_frontmatter(name, content)[2]["status"]
    except ValueError:
        return None  # Record validation owns malformed ADRs.


def _parse_decision(project_dir: Path, n: int, name: str, content: bytes) -> dict:
    location = f"decisions/{name}"
    lines, end, values, text = _decision_frontmatter(name, content)
    for field in _ADR_FIELDS:
        if values.get(field, "").strip("\"' ") in ("", "null", "~"):
            raise ValueError(f"{location}: missing non-empty {field}")
    source = values["source_question"].strip("\"'")
    question = re.fullmatch(rf"(?:\.\./)?questions/(Q-{_ID}\.md)", source)
    if not question or not (Path(project_dir) / "questions" / question[1]).is_file():
        raise ValueError(f"{location}: source_question must point to an existing questions/Q-<n>.md")
    title = next((match[1] for line in lines[end + 1:]
                  if (match := re.fullmatch(r"# (\S.*?)\s*", line))), "")
    return {"id": f"ADR-{n}", "n": n, "status": values["status"], "source_question": question[1][:-3],
            "title": re.sub(rf"\AADR-{n}\s*[:—-]\s*", "", title),
            "context": values["context"], "decision": values["decision"], "text": text,
            "consequences": values["consequences"]}


def parse_decisions(project_dir: Path) -> list[dict]:
    """Read decisions/ADR-<n>.md in numeric order."""
    return [_parse_decision(project_dir, n, name, content)
            for n, name, content in _record_files(project_dir, "decisions", "ADR")]


def git_blob_id(raw: bytes) -> str:
    return sha1(b"blob %d\0" % len(raw) + raw, usedforsecurity=False).hexdigest()


def final_review_gap(cycle: dict, digest: str, adrs: Mapping[str, bytes], *, brief: str) -> str:
    """Say why the final review no longer covers the spec or its pinned owner records, or return ''."""
    label = f"C-{cycle['cycle']}"
    if cycle["digest"] != digest:
        return f"{label} 뒤에 명세가 바뀌었습니다."
    if not cycle["gate"]["ready"] or cycle.get("final", {}).get("verdict") != "pass":
        return f"{label}에 현재 명세의 최종 검토 통과 기록이 없습니다."
    pins = cycle["integrated"].get("pins", {})
    if pins.get("brief", "") != brief:
        return f"{label} 뒤에 프로젝트 브리프가 바뀌었습니다. 상세 검증을 다시 실행해 주세요."
    blobs = {Path(name).stem: git_blob_id(raw) for name, raw in adrs.items()
             if decision_status(Path(name).name, raw) == "accepted"}
    if pins.get("decisions", {}) != blobs:
        return f"{label} 뒤에 승인된 결정 기록이 바뀌었습니다."
    return ""


def _check_brief(text: str) -> None:
    lines = text.splitlines()
    headings = {line.rstrip()[3:] for _, line in _markdown(lines)[0] if line.startswith("## ")}
    if headings.intersection(_BRIEF_SECTIONS):
        missing = [name for name in _BRIEF_SECTIONS if name not in headings]
        if missing:
            raise ValueError("brief.md: missing sections " + ", ".join(f"'## {name}'" for name in missing))
    elif not re.search(r"https?://\S+", text):
        raise ValueError("brief.md: expected the intake sections or an issue URL with its snapshot")


# --- Cycle records --------------------------------------------------------------


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(f"cycle record: {message}")


def _mapping(value: object, keys: tuple[str, ...], where: str, *, optional: tuple[str, ...] = ()) -> dict:
    message = f"{where} must be an object with keys {', '.join(keys)}"
    if optional:
        message += f" (optional: {', '.join(optional)})"
    _require(isinstance(value, dict) and set(keys) <= value.keys() <= set(keys) | set(optional), message)
    return value


def _keyed(value: object, where: str, pattern: str) -> dict:
    _require(isinstance(value, dict) and all(isinstance(key, str) and re.fullmatch(pattern, key)
                                             for key in value),
             f"{where} must be an object with keys matching {pattern}")
    return value


def _string_fields(value: dict, keys: tuple[str, ...], where: str) -> None:
    for key in keys:
        _require(isinstance(value[key], str), f"{where}.{key} must be a string")


def _strings(value: object, where: str, pattern: str | None = None) -> list:
    _require(isinstance(value, list)
             and all(isinstance(item, str) and (pattern is None or re.fullmatch(pattern, item))
                     for item in value),
             f"{where} must be a list of {'strings matching ' + pattern if pattern else 'strings'}")
    return value


def _findings(value: object, where: str, *, integrated: bool = False) -> None:
    _require(isinstance(value, list), f"{where} must be a list")
    keys = ("severity", "requirement", "text") + (("level", "feature") if integrated else ())
    for item in value:
        _require(isinstance(item, dict) and all(isinstance(item.get(key), str) for key in keys),
                 f"{where} entries need string fields {', '.join(keys)}")
        _require(bool(item["severity"].strip() and item["text"].strip()),
                 f"{where} entries need non-empty severity and text")
        _require(not integrated or item["level"] in ("detail", "outline"),
                 f"{where} level must be detail or outline")


def _digest_or_empty(value: object, where: str) -> None:
    _require(value == "" or (isinstance(value, str) and bool(_DIGEST.fullmatch(value))),
             f"{where} must be sha256:<64 hex> or empty")


def _validate_recorded_plan(value: object) -> None:
    from productforge.schemas import validate_plan_shape
    from productforge.slice_plan import relative_path

    where = "inputs.plan"
    plan = _mapping(value, ("summary", "assignments", "deferred", "order", "predecessors", "references"), where)
    _require(isinstance(plan["deferred"], list), f"{where}.deferred must be a list")
    deferred = []
    for item in plan["deferred"]:
        row = _mapping(item, ("item", "reason"), f"{where}.deferred entry", optional=("findings", "cause"))
        _string_fields(row, ("item", "reason"), f"{where}.deferred entry")
        feature = FEATURE_ID_RE.fullmatch(row["item"])
        _require(bool(feature) == ("findings" in row), f"{where}.deferred: only a feature id requires findings")
        if feature:
            _findings(row["findings"], f"{where}.deferred.findings")
            _require(row["findings"] and all(f.get("feature") == row["item"] for f in row["findings"]),
                     f"{where}.deferred.findings must contain the deferred feature's own items")
        deferred.append({key: value for key, value in row.items() if key != "findings"})
    try:
        validate_plan_shape({"summary": plan["summary"], "assignments": plan["assignments"], "deferred": deferred})
    except ValueError as error:
        raise ValueError(f"cycle record: {where}: {error}") from None
    order = _strings(plan["order"], f"{where}.order", _FEATURE_ID)
    assigned = {row["feature"] for row in plan["assignments"]}
    _require(set(order) == assigned and len(order) == len(assigned) == len(plan["assignments"]),
             f"{where}.order must list exactly the assigned features once")
    for name in ("predecessors", "references"):
        _require(_keyed(plan[name], f"{where}.{name}", _FEATURE_ID).keys() == assigned,
                 f"{where}.{name} must contain exactly the assigned features")
    for pos, fid in enumerate(order):
        earlier = set(order[:pos])
        deps = _strings(plan["predecessors"][fid], f"{where}.predecessors.{fid}", _FEATURE_ID)
        _require(set(deps) <= earlier and len(set(deps)) == len(deps), f"{where}.{fid}: invalid predecessors")
        refs = plan["references"][fid]
        _require(isinstance(refs, list), f"{where}.references.{fid} must be a list")
        selectors = set()
        for ref in refs:
            row = _mapping(ref, ("kind",), f"{where}.references.{fid}", optional=("path", "feature"))
            kind = row["kind"]
            fid_ref = row.get("feature")
            _require("feature" not in row or (isinstance(fid_ref, str) and fid_ref in earlier),
                     f"{where}.references.{fid}: reference feature must be earlier")
            if kind == "feature":
                _require(row.keys() == {"kind", "feature"}, f"{where}.references.{fid}: invalid feature selector")
                selectors.add(fid_ref)
            elif kind == "spec":
                _require(relative_path(row.get("path")), f"{where}.references.{fid}: invalid project path")
            else:
                _require(kind == "contract" and row.keys() == {"kind", "path"} and isinstance(row["path"], str)
                         and FEATURE_ID_RE.fullmatch(row["path"]), f"{where}.references.{fid}: invalid contract selector")
        _require(set(deps) <= selectors, f"{where}.references.{fid}: every blocker needs its feature selector")


def _validate_input_extensions(inputs: dict) -> None:
    if "bootstrap" in inputs:
        _require(inputs["bootstrap"] is True and not inputs["adjustments"] and "plan" not in inputs,
                 "inputs.bootstrap must be true and excludes adjustments and plan")
    if "plan" in inputs:
        _validate_recorded_plan(inputs["plan"])
    if "carry_source_questions" in inputs:
        _strings(inputs["carry_source_questions"], "inputs.carry_source_questions", rf"Q-{_ID}")
    if "excluded_findings" in inputs:
        count = inputs["excluded_findings"]
        _require(type(count) is int and count >= 0, "inputs.excluded_findings must be a non-negative integer")
    if "answered" in inputs:
        where = "inputs.answered"
        _require(isinstance(inputs["answered"], list), f"{where} must be a list")
        patterns = {"question": rf"Q-{_ID}", "requirement": rf"REQ-{_ID}|none",
                    "feature": rf"(?:{_FEATURE_ID})?", "adr": rf"(?:ADR-{_ID})?"}
        for item in inputs["answered"]:
            answer = _mapping(item, tuple(patterns), where + " entry")
            _string_fields(answer, tuple(patterns), where + " entry")
            for key, pattern in patterns.items():
                _require(bool(re.fullmatch(pattern, answer[key])), f"{where}.{key} must match {pattern}")
    if "slice" in inputs:
        from productforge.slice_plan import D_ID, REPO, SHA, relative_path

        where = "inputs.slice"
        binding = _mapping(inputs["slice"], ("slice_id", "direction_id", "plan_blob", "specs_commit",
                                             "source", "evidence"), where)
        for key, pattern in (("slice_id", D_ID), ("direction_id", D_ID), ("specs_commit", SHA), ("plan_blob", SHA)):
            _require(isinstance(binding[key], str) and bool(pattern.fullmatch(binding[key])), f"{where}.{key} is invalid")
        source = _mapping(binding["source"], ("repo", "component_root", "commit", "read_roots"), f"{where}.source")
        _string_fields(source, ("repo", "component_root", "commit"), f"{where}.source")
        _strings(source["read_roots"], f"{where}.source.read_roots")
        _require(REPO.fullmatch(source["repo"]) and SHA.fullmatch(source["commit"])
                 and all(map(relative_path, [source["component_root"], *source["read_roots"]])), f"{where}.source is invalid")
        for fid, paths in _keyed(binding["evidence"], f"{where}.evidence", _FEATURE_ID).items():
            _require(isinstance(paths, dict), f"{where}.evidence.{fid} must map paths to blobs")
            for path, entry in paths.items():
                row = _mapping(entry, ("blob", "lines"), f"{where}.evidence.{fid}")
                _require(relative_path(path) and isinstance(row["blob"], str) and SHA.fullmatch(row["blob"])
                         and type(row["lines"]) is int and row["lines"] >= 0, f"{where}.evidence.{fid} has an invalid blob entry")
    if "source" in inputs:
        source = _mapping(inputs["source"], ("repo", "commit", "paths"), "inputs.source")
        _string_fields(source, ("repo", "commit"), "inputs.source")
        _strings(source["paths"], "inputs.source.paths")


def _validate_detail_extensions(detail: dict) -> None:
    if "scope" in detail:
        _strings(detail["scope"], "detail.scope", _FEATURE_ID)
    if "reasons" in detail:
        for fid, reasons in _keyed(detail["reasons"], "detail.reasons", _FEATURE_ID).items():
            _strings(reasons, f"detail.reasons.{fid}")
    if "skipped" in detail:
        _require(type(detail["skipped"]) is bool, "detail.skipped must be a boolean")
    if "findings_status" in detail:
        for fid, items in _keyed(detail["findings_status"], "detail.findings_status", _FEATURE_ID).items():
            where = f"detail.findings_status.{fid}"
            _require(isinstance(items, list), f"{where} must be a list")
            for item in items:
                fields = ("feature", "requirement", "status", "note")
                finding = _mapping(item, fields, where + " entry")
                _string_fields(finding, fields, where + " entry")
                _require(finding["status"] in ("applied", "already_resolved", "obsolete", "deferred"),
                         f"{where}.status must be applied, already_resolved, obsolete or deferred")


def _validate_feature_extensions(feature: dict, where: str) -> None:
    if "detail_ran" in feature:
        _require(type(feature["detail_ran"]) is bool, f"{where}.detail_ran must be a boolean")
    if "verified_commit" in feature:
        _string_fields(feature, ("verified_commit",), where)
    if "basis" in feature:
        _digest_or_empty(feature["basis"], f"{where}.basis")
    if "review_modes" in feature:
        _strings(feature["review_modes"], f"{where}.review_modes", r"full|diff")
    if "adjustments" in feature:
        for status in _keyed(feature["adjustments"], f"{where}.adjustments", rf"D-{_ID}").values():
            _require(status in ("applied", "not_needed", "not_applied"),
                     f"{where}.adjustments values must be applied, not_needed or not_applied")
    if "evidence_requests" in feature:
        _strings(feature["evidence_requests"], f"{where}.evidence_requests")
    if "references" in feature:
        from productforge.slice_plan import SHA, relative_path

        refs = feature["references"]
        _require(isinstance(refs, list), f"{where}.references must be a list")
        for item in refs:
            row = _mapping(item, ("commit", "path", "blob"), f"{where}.references entry")
            _string_fields(row, ("commit", "path", "blob"), f"{where}.references entry")
            _require(SHA.fullmatch(row["commit"]) and SHA.fullmatch(row["blob"]) and relative_path(row["path"]),
                     f"{where}.references must pin a relative path at a commit and blob")


def _validate_integrated_pins(value: object) -> None:
    where = "integrated.pins"
    scalars = ("outline_approval", "outline_commit", "outline_digest", "brief")
    pins = _mapping(value, scalars + ("directions", "decisions"), where)
    _string_fields(pins, scalars, where)
    for key, prefix in (("directions", "D"), ("decisions", "ADR")):
        blobs = _keyed(pins[key], f"{where}.{key}", rf"{prefix}-{_ID}")
        _string_fields(blobs, tuple(blobs), f"{where}.{key}")


def _validate_adjustments_status(value: object) -> None:
    for did, item in _keyed(value, "adjustments_status", rf"D-{_ID}").items():
        where = f"adjustments_status.{did}"
        state = _mapping(item, ("status", "features"), where, optional=("directives",))
        _require(state["status"] in ("applied", "queued"), f"{where}.status must be applied or queued")
        features = _keyed(state["features"], f"{where}.features", _FEATURE_ID)
        _string_fields(features, tuple(features), f"{where}.features")
        if "directives" in state:
            directives = _keyed(state["directives"], f"{where}.directives", rf"D{_ID}")
            _require(all(status in DIRECTIVE_STATUSES for status in directives.values()),
                     f"{where}.directives must use {', '.join(DIRECTIVE_STATUSES)}")


def _validate_cycle_reviews(record: dict) -> None:
    from productforge.schemas import validate_recorded_preservation, validate_recorded_review

    inbox = record.get("inbox", [])
    rulings = record.get("inbox_rulings", [])
    _require(isinstance(inbox, list) and isinstance(rulings, list), "inbox and inbox_rulings must be lists")
    ids = set()
    for row in inbox:
        _mapping(row, ("id", "feature", "kind", "text"), "inbox row")
        _string_fields(row, tuple(row), "inbox row")
        _require(bool(row["id"].strip() and row["text"].strip()) and row["id"] not in ids
                 and bool(FEATURE_ID_RE.fullmatch(row["feature"]))
                 and row["kind"] in ("question", "outline_proposal"), "invalid or duplicate inbox row")
        ids.add(row["id"])
    integrated = record["integrated"]
    if "preservation" in integrated:
        validate_recorded_preservation(integrated["preservation"])
    directions = integrated.get("directions", [])
    direction_ids = {row["id"] for row in directions}
    ruled = set()
    for row in rulings:
        _mapping(row, ("id", "direction", "reason"), "inbox ruling")
        _string_fields(row, tuple(row), "inbox ruling")
        _require(row["id"] in ids - ruled and (row["direction"] in direction_ids and row["reason"] == ""
                 or row["direction"] == "" and bool(row["reason"].strip())), "invalid or duplicate inbox ruling")
        ruled.add(row["id"])
    if "inbox_rulings" in record:
        _require(ruled == ids, "inbox_rulings must rule on every inbox entry")
    if "final" not in record:
        return
    final = _mapping(record["final"], ("base_commit", "changed_nodes", "verdict", "digest", "summary", "items",
                                       "findings", "directions"), "final", optional=("preservation",))
    if "preservation" in final:
        validate_recorded_preservation(final["preservation"])
    _string_fields(final, ("base_commit", "summary"), "final")
    _require(bool(re.fullmatch(r"(?:[0-9a-f]{40})?", final["base_commit"])), "final.base_commit must be a commit or empty")
    _strings(final["changed_nodes"], "final.changed_nodes")
    _require(final["verdict"] in ("pass", "fail"), "final.verdict must be pass or fail")
    _digest_or_empty(final["digest"], "final.digest")
    _require(bool(final["digest"]) and final["digest"] == integrated["digest"], "final must review the integrated digest")
    _findings(final["findings"], "final.findings", integrated=True)
    _require(isinstance(final["items"], list), "final.items must be a list")
    items = set()
    for item in final["items"]:
        _mapping(item, ("id", "status", "evidence", "note"), "final item")
        _string_fields(item, ("id", "status", "note"), "final item")
        _strings(item["evidence"], "final item evidence")
        _require(item["id"].startswith("page:") and item["id"] not in items
                 and item["status"] in ("met", "partial", "missing"), "invalid or duplicate final item")
        items.add(item["id"])
    validate_recorded_review(final, record["cycle"], direction_offset=len(directions))
    if final["verdict"] == "pass":
        _require(not final["directions"] and all(row["status"] == "met" for row in final["items"])
                 and all(row["severity"] == "low" for row in final["findings"]), "final pass has unresolved items")


def _validate_cycle(record: object) -> dict:
    record = _mapping(record, _CYCLE_KEYS, "record", optional=_CYCLE_OPTIONAL)
    for key in ("final_commit", "shared_commit"):
        if key in record:
            _require(isinstance(record[key], str) and bool(re.fullmatch(r"[0-9a-f]{40}", record[key])),
                     f"{key} must be 40 lowercase hex digits")
    if "terms" in record:  # every version of the terms that a turn of this Cycle received
        _strings(record["terms"], "terms", _DIGEST.pattern)
    _require(type(record["cycle"]) is int and record["cycle"] >= 1, "cycle must be a positive integer")
    validate_workflow_id(record["workflow_id"])
    _require(isinstance(record["base_commit"], str)
             and bool(re.fullmatch(r"[0-9a-f]{40}", record["base_commit"])),
             "base_commit must be 40 lowercase hex digits")
    _require(isinstance(record["outline_approval"], str)
             and bool(re.fullmatch(rf"D-{_ID}", record["outline_approval"])),
             "outline_approval must be D-<n>")
    inputs = _mapping(record["inputs"], ("carried_from", "findings", "adjustments"), "inputs",
                      optional=("carry_source_questions", "excluded_findings", "answered", "source", "slice", "plan", "bootstrap",
                                "contract_commit"))
    if "contract_commit" in inputs:
        _require(isinstance(inputs["contract_commit"], str) and bool(re.fullmatch(r"[0-9a-f]{40}", inputs["contract_commit"])),
                 "inputs.contract_commit must be 40 lowercase hex digits")
    _require(isinstance(inputs["carried_from"], str)
             and bool(re.fullmatch(rf"(C-{_ID})?", inputs["carried_from"])),
             "inputs.carried_from must be C-<n> or empty")
    _findings(inputs["findings"], "inputs.findings")
    _strings(inputs["adjustments"], "inputs.adjustments", rf"D-{_ID}")
    _validate_input_extensions(inputs)
    detail = _mapping(record["detail"], ("commit", "changed_features", "outline_proposals"), "detail",
                      optional=("scope", "reasons", "skipped", "findings_status"))
    _require(isinstance(detail["commit"], str), "detail.commit must be a string")
    _strings(detail["changed_features"], "detail.changed_features", _FEATURE_ID)
    _strings(detail["outline_proposals"], "detail.outline_proposals")
    _validate_detail_extensions(detail)
    _require(isinstance(record["features"], dict), "features must be an object")
    for fid, feature in record["features"].items():
        _require(isinstance(fid, str) and bool(FEATURE_ID_RE.fullmatch(fid)), f"invalid feature id {fid!r}")
        where = f"features.{fid}"
        _mapping(feature, ("result", "reviews", "findings", "branch", "commit", "workflow_id"), where,
                 optional=("detail_ran", "verified_commit", "basis", "review_modes", "adjustments",
                           "evidence_requests", "references"))
        _require(feature["result"] in FEATURE_RESULTS,
                 f"features.{fid}.result must be one of {', '.join(FEATURE_RESULTS)}")
        _require(type(feature["reviews"]) is int and feature["reviews"] >= 0,
                 f"features.{fid}.reviews must be a non-negative integer")
        _findings(feature["findings"], f"features.{fid}.findings")
        _string_fields(feature, ("branch", "commit", "workflow_id"), where)
        _validate_feature_extensions(feature, where)
    _strings(record["merged"], "merged", _FEATURE_ID)
    integrated = _mapping(record["integrated"], ("verdict", "digest", "findings"), "integrated",
                          optional=("pins", "directions", "previous", "preservation"))
    _require(integrated["verdict"] in INTEGRATED_VERDICTS,
             f"integrated.verdict must be one of {', '.join(INTEGRATED_VERDICTS)}")
    _digest_or_empty(integrated["digest"], "integrated.digest")
    _findings(integrated["findings"], "integrated.findings", integrated=True)
    if "pins" in integrated:
        _validate_integrated_pins(integrated["pins"])
    if "directions" in integrated or "previous" in integrated:
        from productforge.schemas import validate_recorded_review

        try:
            validate_recorded_review(integrated, record["cycle"])
        except ValueError as error:
            raise ValueError(f"cycle record: integrated: {error}") from None
    _validate_cycle_reviews(record)
    if inputs.get("bootstrap"):
        _require("directions" in integrated and integrated["verdict"] != "skipped",
                 "a bootstrap must record a full integrated review with directions")
    if record["stop_reason"] == "invalid_directions":
        _require(integrated.get("directions") == [] and integrated["verdict"] == "fail",
                 "invalid_directions requires a failed review with directions: []")
    if "adjustments_status" in record:
        _validate_adjustments_status(record["adjustments_status"])
    gate = _mapping(record["gate"], ("ready", "failures"), "gate")
    _require(type(gate["ready"]) is bool, "gate.ready must be a boolean")
    _strings(gate["failures"], "gate.failures")
    _strings(record["questions"], "questions", rf"Q-{_ID}")
    _require(record["decision"] in DECISIONS, f"decision must be one of {', '.join(DECISIONS)}")
    if record["decision"] == "stop":
        _require(record["stop_reason"] in STOP_REASONS,
                 f"stop_reason must be one of {', '.join(STOP_REASONS)}")
    else:
        _require(record["stop_reason"] == "", "stop_reason must be empty unless decision is stop")
    _require(isinstance(record["summary"], str), "summary must be a string")
    return record


def _inline(value: str) -> str:
    return " ".join(value.split()).replace("|", "\\|")


def _cycle_overview(record: dict) -> str:
    decision = DECISION_LABELS[record["decision"]]
    if record["stop_reason"]:
        decision += f" ({STOP_LABELS[record['stop_reason']]})"
    gate = record["gate"]
    lines = [
        _inline(record["summary"]) or "요약이 없습니다.",
        "",
        "| 항목 | 내용 |",
        "|---|---|",
        f"| 사이클 | C-{record['cycle']} |",
        f"| 결정 | {decision} |",
        f"| 통합 검토 | {VERDICT_LABELS[record['integrated']['verdict']]} "
        f"(지적 {len(record['integrated']['findings'])}건) |",
        f"| 승인 요청 조건 | {'충족' if gate['ready'] else '미충족 ' + str(len(gate['failures'])) + '건'} |",
        f"| 병합한 기능 | {', '.join(record['merged']) or '없음'} |",
        f"| 새 질문 | {', '.join(record['questions']) or '없음'} |",
    ]
    if record["features"]:
        lines += ["", "| 기능 | 결과 | 리뷰 횟수 | 남은 지적 | 작업 브랜치 |", "|---|---|---|---|---|"]
        for fid, feature in sorted(record["features"].items()):
            lines.append(f"| `{fid}` | {RESULT_LABELS[feature['result']]} | {feature['reviews']} | "
                         f"{len(feature['findings'])}건 | {_inline(feature['branch']) or '-'} |")
    return "\n".join(lines)


def render_cycle_record(record: dict, *, date: str) -> str:
    """Render cycles/C-<n>.md. 'date' and 'digest' keys of a parsed record are ignored."""
    _require(isinstance(record, dict), "record must be an object")
    record = _validate_cycle({key: value for key, value in record.items()
                              if key not in ("date", "digest")})
    front = {**{key: record[key] for key in _CYCLE_FRONT if key in record},
             "date": _utc(date), "digest": record["integrated"]["digest"]}
    header = "".join(
        f"{key}: {front[key] if key == 'cycle' else _scalar(front[key])}\n" for key in _CYCLE_FRONT)
    body = json.dumps(
        {key: record[key] for key in (*_CYCLE_KEYS, *_CYCLE_OPTIONAL) if key in record},
        ensure_ascii=False, indent=2, allow_nan=False,
    )
    return f"---\n{header}---\n## 요약\n{_cycle_overview(record)}\n{_CYCLE_MARKER}{body}\n```\n"


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    _require(len(result) == len(pairs), "duplicate JSON key")
    return result


def parse_cycle_text(text: str) -> dict:
    """Return the record JSON of a cycle file plus its front matter 'date' and 'digest'."""
    text = text.replace("\r\n", "\n")
    fields, _ = _front_matter_text("cycle record", text, set(_CYCLE_FRONT))
    # JSON strings may hold characters str.splitlines() treats as line breaks.
    start = text.rfind(_CYCLE_MARKER)
    _require(start >= 0 and "\n## 요약\n" in text[:start + 1], "expected '## 요약' and '## 기록' with a json block")
    block = text[start + len(_CYCLE_MARKER):]
    end = block.find("\n```")
    _require(end >= 0 and not block[end + 4:].strip(), "unterminated or trailing content after the json block")
    record = _validate_cycle(json.loads(block[:end], object_pairs_hook=_unique_object))
    date = _utc(fields["date"])
    _require(fields["cycle"] == str(record["cycle"]), "front matter cycle differs from the record")
    for key in ("workflow_id", "base_commit", "outline_approval", "decision", "stop_reason", "digest"):
        expected = record["integrated"]["digest"] if key == "digest" else record[key]
        value = fields[key]
        value = "" if value in ('""', "''") else _text_scalar(value)
        _require(value == expected, f"front matter {key} differs from the record")
    return {**record, "date": date, "digest": record["integrated"]["digest"]}


def _parse_cycle_file(n: int, name: str, content: bytes) -> dict:
    location = f"cycles/{name}"
    try:
        record = parse_cycle_text(_decode(location, content))
        _require(record["cycle"] == n, "cycle must match the C-<n>.md filename")
    except ValueError as error:
        raise ValueError(f"{location}: {str(error).removeprefix(location + ': ')}") from None
    return record


def parse_cycles(project_dir: Path) -> list[dict]:
    """Read cycles/C-<n>.md in numeric order."""
    return [_parse_cycle_file(n, name, content)
            for n, name, content in _record_files(project_dir, "cycles", "C")]


# --- CLI ------------------------------------------------------------------------


def check_project(project_dir: Path, *, records_only: bool = False) -> list[str]:
    """Check project records and, unless committing only records, the existing Outline."""
    project_dir = Path(project_dir)
    if project_dir.is_symlink() or not project_dir.is_dir():
        return [f"{project_dir}: expected an ordinary project directory"]
    errors: list[str] = []
    directions = []

    def collect_direction(n, name, content):
        directions.append(_parse_direction(name, n, _decode(f"directions/{name}", content)))

    kinds = (
        ("directions", "D", collect_direction),
        ("cycles", "C", _parse_cycle_file),
        ("questions", "Q", lambda n, name, content: _parse_question(name, n, content)),
        ("decisions", "ADR", lambda n, name, content: _parse_decision(project_dir, n, name, content)),
    )
    for subdirectory, prefix, parse in kinds:
        try:
            records = _record_files(project_dir, subdirectory, prefix)
        except (OSError, ValueError) as error:
            errors.append(str(error))
            continue
        for record in records:
            try:
                parse(*record)
            except ValueError as error:
                errors.append(str(error))
        if prefix == "D" and not errors:
            try:
                validate_replacements(directions)
            except ValueError as error:
                errors.append(str(error))
    brief = project_dir / "brief.md"
    if brief.exists() or brief.is_symlink():
        try:
            _check_brief(_ordinary_text(brief))
        except (OSError, ValueError) as error:
            errors.append(str(error))
    spec = project_dir / "spec"
    if not records_only and (spec.is_symlink() or any((spec / name).exists() or (spec / name).is_symlink()
                                                     for name in (OUTLINE_PATH, "map.md"))):
        errors.extend(outline_check(project_dir))
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m productforge.specs", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="validate every record of one project directory")
    check.add_argument("project_dir", type=Path)
    check.add_argument("--records-only", action="store_true", help="skip Outline checks when committing owner records")
    digest = commands.add_parser("digest", help="print the digest of a project's spec/ directory")
    digest.add_argument("project_dir", type=Path)
    following = commands.add_parser("next", help="print the next free record number")
    following.add_argument("project_dir", type=Path)
    following.add_argument("kind", choices=["D", "Q", "ADR"])
    neutral = commands.add_parser("outline-unchanged", help="check that the Outline equals the last approved one")
    neutral.add_argument("head")
    neutral.add_argument("--project-dir", type=Path, default=Path.cwd())
    slice_check = commands.add_parser("check-slice-cycle", help="check the complete committed slice Cycle diff")
    slice_check.add_argument("project_dir", type=Path)
    slice_check.add_argument("head")
    slice_check.add_argument("--admission-pin", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command in {"outline-unchanged", "check-slice-cycle"}:
            from productforge import slice_plan, spec_admission

            project_dir = Path(os.path.abspath(args.project_dir))
            project = validate_project_id(project_dir.name)
            repo = project_dir.parent
            if not slice_plan.SHA.fullmatch(args.head):
                raise ValueError("head must be an exact Specs commit")
            tree = spec_admission._ProjectTree(repo, project, args.head)
            if args.command == "outline-unchanged":
                if spec_admission.approved_outline(tree) != tree.blob(f"spec/{OUTLINE_PATH}"):
                    raise ValueError("the Outline differs from the last approved one, or none was approved: "
                                     "ask the owner to approve it")
            else:
                cycles = [_parse_cycle_file(n, name, raw) for n, name, raw in tree.records("cycles", "C")]
                latest = max(cycles, key=lambda rec: rec["cycle"], default={})
                binding = latest.get("inputs", {}).get("slice", {})
                if binding.get("specs_commit") != args.admission_pin:
                    raise ValueError("no slice Cycle result for the supplied admission pin")
                plan = slice_plan.load_plan(repo, project, args.admission_pin, scope_ref=binding["direction_id"])
                slice_plan.check_cycle_diff(tree, args.head, latest, cycles, plan)
            print("OK")
        elif args.command == "check":
            validate_project_id(Path(os.path.abspath(args.project_dir)).name)
            errors = check_project(args.project_dir, records_only=args.records_only)
            if errors:
                print("\n".join(errors), file=sys.stderr)
                return 1
            print("OK")
        elif args.command == "digest":
            print(spec_digest(args.project_dir))
        else:
            if not args.project_dir.is_dir():
                raise ValueError(f"{args.project_dir}: expected a project directory")
            print(next_number(args.project_dir, args.kind))
    except (OSError, ValueError) as error:
        print(f"specs {args.command} failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
