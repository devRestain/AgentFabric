"""Strict readers and writers for revision 2 Specs documents and records (SPEC section 4).

Documents live under <project>/spec/; records are brief.md, directions/,
cycles/, questions/ and decisions/. Malformed input raises ValueError (or is
reported as a failure string by the check functions), never silently skipped.

spec/ has one of three layouts: 'legacy' (shared contracts in index.md), 'split'
(contracts.md) or 'layered' (map.md marks the four-level document tree). Callers
get layout-dependent paths from the functions below instead of spelling them.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import posixpath
import re
import sys
from typing import Callable, Iterable, Iterator, Literal
from urllib.parse import unquote

from productforge.config import validate_project_id, validate_workflow_id
from productforge.gate import _REQ, _check_question, _check_specs, _files, _text_scalar, spec_digest
from productforge.integration_plan import DIRECTIVE_STATUSES, PREREQUISITE_FAILED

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
_LAYERED_PATH = re.compile(
    rf"(?:index|map|choices|ontology)\.md|(?:contracts|background)/{_FEATURE_ID}\.md|"
    rf"features/{_FEATURE_ID}/(?:index|requirements|details/{_FEATURE_ID})\.md")

Layout = Literal["legacy", "split", "layered"]

DIRECTION_STATUSES = {
    "outline_revise": ("draft", "confirmed", "applied"),
    "outline_approve": ("confirmed",),
    "adjust": ("queued", "applied"),
    "park": ("confirmed",),
    "resume": ("confirmed",),
}
_EMPTY_DIRECTIVES_ALLOWED = {"outline_approve", "park", "resume"}
_DIRECTION_FIELDS = {"kind", "status", "recorded_by", "date"}

FEATURE_RESULTS = ("pass", "budget_exhausted", "needs_human", "conflict", "scope_violation",
                   "outline_proposal", PREREQUISITE_FAILED)
INTEGRATED_VERDICTS = ("pass", "fail", "skipped")
DECISIONS = ("continue", "converged", "stop")
STOP_REASONS = ("outline", "question", "no_progress", "cycle_budget", "error", "invalid_directions")

RESULT_LABELS = {
    "pass": "통과", "budget_exhausted": "리뷰 횟수 소진", "needs_human": "답변 필요",
    "conflict": "병합 충돌", "scope_violation": "작업 범위 위반",
    "outline_proposal": "아웃라인 변경 제안", PREREQUISITE_FAILED: "선행 기능 미통과",
}
VERDICT_LABELS = {"pass": "통과", "fail": "실패", "skipped": "건너뜀"}
DECISION_LABELS = {"continue": "다음 사이클 계속", "converged": "수렴", "stop": "중단"}
STOP_LABELS = {
    "outline": "아웃라인 수준의 변경 필요", "question": "답변이 필요한 질문",
    "no_progress": "진전 없음", "cycle_budget": "사이클 한도 소진", "error": "실행 오류",
    "invalid_directions": "통합 지시 검증 실패",
}

_CYCLE_KEYS = ("cycle", "workflow_id", "base_commit", "outline_approval", "inputs", "detail",
               "features", "merged", "integrated", "gate", "questions", "decision",
               "stop_reason", "summary")
_CYCLE_OPTIONAL = ("final_commit", "adjustments_status")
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


# --- Spec layouts ---------------------------------------------------------------


def spec_layout_from_names(names: Iterable[str]) -> Layout:
    """Choose the layout from spec/-relative paths; mixing is reported by the outline check."""
    names = set(names)
    if "map.md" in names:
        return "layered"
    return "split" if "contracts.md" in names else "legacy"


def spec_layout(project_dir: Path) -> Layout:
    """Layout of <project>/spec/; a project without spec/ files reads as 'legacy'."""
    spec = _project_dir(project_dir) / "spec"
    return spec_layout_from_names(name for name in ("map.md", "contracts.md")
                                  if (spec / name).is_file() or (spec / name).is_symlink())


def feature_map_path(layout: Layout) -> str:
    return "map.md" if layout == "layered" else "index.md"


def feature_doc_path(layout: Layout, fid: str) -> str:
    """The document the feature map links: the overview when layered."""
    return f"features/{fid}/index.md" if layout == "layered" else f"features/{fid}.md"


def feature_requirements_path(layout: Layout, fid: str) -> str:
    return f"features/{fid}/requirements.md" if layout == "layered" else f"features/{fid}.md"


def feature_paths_prefix(layout: Layout, fid: str) -> str:
    """A directory prefix ending in '/' when layered, else the one exact file path."""
    return f"features/{fid}/" if layout == "layered" else f"features/{fid}.md"


def feature_of_spec_path(name: str) -> str | None:
    """Return the feature that owns a spec/-relative path of any layout, else None."""
    match = re.fullmatch(rf"features/({_FEATURE_ID})(?:\.md|/.+)", name)
    return match[1] if match else None


def contracts_path(layout: Layout) -> str:
    """The document holding '## 공유 계약'."""
    return {"legacy": "index.md", "split": "contracts.md", "layered": "contracts/index.md"}[layout]


# --- Markdown documents ---------------------------------------------------------


def _markdown(lines: list[str]) -> tuple[list[tuple[int, str]], bool]:
    """Return (line number, line) outside fenced code and whether a fence stayed open."""
    visible = []
    fence = None
    for number, line in enumerate(lines, 1):
        marker = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
        if fence is not None:
            if (marker and marker[1][0] == fence[0]
                    and len(marker[1]) >= len(fence) and not marker[2].strip()):
                fence = None
            continue
        if marker:
            fence = marker[1]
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


def _title(lines: list[str]) -> str | None:
    match = re.fullmatch(r"# (\S.*?)\s*", lines[0]) if lines else None
    return match[1] if match else None


def _cells(line: str, source: str) -> list[str]:
    line = line.strip()
    if len(line) < 2 or not line.endswith("|") or line.endswith("\\|"):
        raise ValueError(f"{source}: table row must start and end with '|': {line}")
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line[1:-1])]


def parse_feature_map_text(text: str, layout: Layout) -> dict:
    """Read the title and feature map of the layout's map document (feature_map_path)."""
    source = f"spec/{feature_map_path(layout)}"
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
    opted_in = layout == "layered" and rows[0] == _AUTHORITY_HEADER
    if rows[0] != _TABLE_HEADER and not opted_in:
        raise ValueError(f"{source}: table header must be '| {' | '.join(_TABLE_HEADER)} |'"
                         + (" (optionally append 목표 권위)" if layout == "layered" else ""))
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
        expected = feature_doc_path(layout, fid)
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
        if opted_in:
            if row[4] not in {"target", "specs"}:
                raise ValueError(f"{source}: feature {fid} 목표 권위 must be specs or target")
            feature["authority"] = row[4]
        features.append(feature)
    if not features:
        raise ValueError(f"{source}: feature table lists no feature")
    return {"title": title, "features": features, **({"slice": True} if opted_in else {})}


def _parse_index_text(text: str) -> dict:
    """Feature map of a legacy or split spec/index.md."""
    return parse_feature_map_text(text, "legacy")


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
    """Read the title and feature map from the layout's map document."""
    layout = spec_layout(project_dir)
    return parse_feature_map_text(_spec_file(project_dir, feature_map_path(layout)), layout)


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
        layout = spec_layout_from_names(name.removeprefix("spec/") for name in project_tree.files
                                        if name.startswith("spec/"))

        def read(name):
            return _decode(f"spec/{name}", project_tree.blob(f"spec/{name}"))
    elif isinstance(project_tree, (Path, str)):
        layout = spec_layout(Path(project_tree))

        def read(name):
            return _spec_file(Path(project_tree), name)
    else:
        items = list(project_tree.items() if isinstance(project_tree, dict) else project_tree)
        contents = dict(items)
        if len(contents) != len(items):
            raise ValueError("ambiguous Spec snapshot: duplicate paths")
        layout = spec_layout_from_names(contents)

        def read(name):
            if name not in contents or not isinstance(contents[name], bytes):
                raise ValueError(f"spec/{name}: missing ordinary blob in snapshot")
            return _decode(f"spec/{name}", contents[name])
    index = parse_feature_map_text(read(feature_map_path(layout)), layout)
    for row in index["features"]:
        if row["id"] == fid and "authority" in row:
            authority = row["authority"]
            return {"authority": authority,
                    "locator": _target_locator(read(row["file"]), required=authority == "target")}
    return None


def pointer_only_requirements(files: list[tuple[str, bytes]]) -> set[str]:
    """Recognize only exact target stubs on a valid opted-in map with a valid locator."""
    contents = dict(files)
    if "map.md" not in contents:
        return set()
    index = parse_feature_map_text(_decode("spec/map.md", contents["map.md"]), "layered")
    stubs = set()
    for feature in index["features"]:
        if feature.get("authority") != "target":
            continue
        fid = feature["id"]
        path = feature_requirements_path("layered", fid)
        if path not in contents or not _is_pointer_stub(_decode(path, contents[path]).splitlines()):
            continue
        overview = _decode(feature["file"], contents.get(feature["file"], b""))
        _target_locator(overview, required=True)
        stubs.add(path)
    return stubs


def _is_pointer_stub(lines: list[str]) -> bool:
    return _title(lines) is not None and [line for line in lines[1:] if line.strip()] == ["[대상 권위](index.md)"]


def _contract_section(index_lines: list[str], contracts_lines: list[str] | None) -> tuple[str, list[tuple[int, int]]]:
    """Select the sole layout, or report a missing, empty or duplicate placement."""
    heading = "공유 계약"
    legacy = _section_spans(index_lines, heading)
    split = _section_spans(contracts_lines, heading) if contracts_lines is not None else []
    if legacy and split:
        raise ValueError("spec/: '## 공유 계약' appears in both spec/index.md and spec/contracts.md")
    if not legacy and contracts_lines is None:
        raise ValueError("spec/: neither spec/index.md nor spec/contracts.md has a '## 공유 계약' section")
    if contracts_lines is not None:
        path, lines, spans = "spec/contracts.md", contracts_lines, split
    else:
        path, lines, spans = "spec/index.md", index_lines, legacy
    if not any(any(line.strip() for line in lines[start:end]) for start, end in spans):
        raise ValueError(f"{path}: missing non-empty '## 공유 계약' section")
    return path, spans


def shared_contracts_from_texts(index_text: str, contracts_text: str | None, *,
                                layout: Layout | None = None) -> dict:
    """Extract only the shared-contract section(s), preserving their text verbatim.

    contracts_text is spec/contracts.md, or spec/contracts/index.md with
    layout="layered". Without that argument the texts choose legacy or split.
    """
    contracts_lines = None if contracts_text is None else contracts_text.splitlines()
    if layout == "layered":
        path = f"spec/{contracts_path(layout)}"
        if _section_spans(index_text.splitlines(), "공유 계약"):
            raise ValueError(f"spec/: '## 공유 계약' appears in both spec/index.md and {path}")
        spans = _section_spans(contracts_lines or [], "공유 계약")
        if not _has_section(contracts_lines or [], "공유 계약"):
            raise ValueError(f"{path}: missing non-empty '## 공유 계약' section")
        text = contracts_text
    else:
        path, spans = _contract_section(index_text.splitlines(), contracts_lines)
        layout, text = ("legacy", index_text) if path == "spec/index.md" else ("split", contracts_text)
    lines = text.splitlines(keepends=True)
    return {"layout": layout, "path": path,
            "text": "".join(line for start, end in spans for line in lines[start - 1:end])}


def shared_contracts(project_dir: Path) -> dict:
    """Extract the shared-contract text of the project's layout."""
    layout = spec_layout(project_dir)
    index_text = _spec_file(project_dir, "index.md")
    if layout == "layered":
        return shared_contracts_from_texts(
            index_text, _spec_file(project_dir, contracts_path(layout)), layout=layout)
    path = Path(project_dir) / "spec/contracts.md"
    contracts_text = _spec_file(project_dir, "contracts.md") if path.exists() or path.is_symlink() else None
    return shared_contracts_from_texts(index_text, contracts_text)


def feature_text_has_ac_gap(text: str) -> bool:
    """Check for missing ACs or Verify methods with the readiness gate's grammar."""
    return _check_specs([("feature.md", text.encode("utf-8"))], [])


def feature_ac_gaps(project_dir: Path) -> list[str]:
    """List features with incomplete AC/Verify coverage in feature map order."""
    layout = spec_layout(project_dir)
    return [feature["id"] for feature in parse_index(project_dir)["features"]
            if feature_text_has_ac_gap(_spec_file(project_dir, feature_requirements_path(layout, feature["id"])))]


def _check_feature_id(fid: str) -> None:
    if not isinstance(fid, str) or not FEATURE_ID_RE.fullmatch(fid):
        raise ValueError(f"invalid feature id {fid!r}")


def feature_files(project_dir: Path, fid: str) -> list[tuple[str, bytes]]:
    """Return every file of one feature as sorted (spec/-relative path, bytes).

    A missing feature file or directory raises ValueError.
    """
    _check_feature_id(fid)
    layout = spec_layout(project_dir)
    prefix = feature_paths_prefix(layout, fid)
    spec = Path(project_dir) / "spec"
    if layout != "layered":
        _spec_file(project_dir, prefix)
        return [(prefix, (spec / prefix).read_bytes())]
    directory = spec / "features" / fid
    if any(path.is_symlink() for path in (spec, spec / "features", directory)) or not directory.is_dir():
        raise ValueError(f"spec/{prefix}: missing ordinary directory")
    return [(prefix + name, content) for name, content in _files(directory)]


def feature_requirements(project_dir: Path, fid: str) -> list[str]:
    """Return the REQ ids of the feature's requirements document in file order."""
    _check_feature_id(fid)
    layout = spec_layout(project_dir)
    name = feature_requirements_path(layout, fid)
    lines = _spec_file(project_dir, name).splitlines()
    if layout == "layered" and _is_pointer_stub(lines):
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


def _scan_documents(documents: dict[str, list[str]], names: set[str], failures: list[str], *,
                    misplaced: Callable[[str, str, int], str | None],
                    needs_requirement: re.Pattern, expected_link: str | None = None,
                    pointer_stubs: frozenset[str] = frozenset()) -> dict[str, set[str]]:
    """Check fences, REQ headings and links of every document; return the link graph."""
    owners: dict[str, str] = {}
    graph: dict[str, set[str]] = {}
    for name, lines in sorted(documents.items()):
        visible, unclosed = _markdown(lines)
        if unclosed:
            failures.append(f"spec/{name}: unclosed code fence")
        for number, line in visible:
            location = f"spec/{name}:{number}"
            match = _REQ.fullmatch(line)
            if not match:
                if _MALFORMED_REQ.match(line):
                    failures.append(f"{location}: malformed REQ heading; use '## REQ-<n>: <title>'")
                continue
            requirement, n = match[1], int(match[2])
            if requirement in owners:
                failures.append(f"{location}: duplicate {requirement}, first defined at {owners[requirement]}")
            else:
                owners[requirement] = location
            problem = misplaced(name, requirement, n)
            if problem:
                failures.append(f"{location}: {problem}")
        if (needs_requirement.fullmatch(name) and name not in pointer_stubs
                and not any(_REQ.fullmatch(line) for _, line in visible)):
            failures.append(f"spec/{name}: needs at least one '## REQ-<n>: <title>' heading")
        graph[name] = set()
        for number, target in _link_targets(visible):
            location = f"spec/{name}:{number}"
            try:
                destination = _resolve_link(name, target)
            except ValueError as error:
                failures.append(f"{location}: {error}: {target}")
                continue
            if destination is None:
                continue
            if destination not in names:
                if name == "index.md" and destination == expected_link:
                    failures.append(f"spec/{destination}: missing (linked from {location})")
                else:
                    failures.append(f"{location}: broken link: {target}")
                continue
            graph[name].add(destination)
    return graph


def _unreachable(documents: dict[str, list[str]], graph: dict[str, set[str]]) -> list[str]:
    reached = {"index.md"}
    pending = ["index.md"]
    while pending:
        for destination in graph.get(pending.pop(), ()):
            if destination not in reached:
                reached.add(destination)
                pending.append(destination)
    return [f"spec/{name}: not reachable from spec/index.md" for name in sorted(documents.keys() - reached)]


def _band_problem(name: str, requirement: str, n: int, bands: dict[str, list[int]]) -> str | None:
    if name not in bands:
        return f"{requirement} is outside the listed feature files"
    low, high = bands[name]
    return None if low <= n <= high else f"{requirement} is outside the band REQ-{low}..REQ-{high}"


def _ontology_failures(documents: dict[str, list[str]], names: set[str]) -> list[str]:
    if "ontology.md" not in names:
        return ["spec/ontology.md: missing"]
    if "ontology.md" not in documents:
        return []
    return [f"spec/ontology.md: missing non-empty '## {heading}' section"
            for heading in ("용어", "관계") if not _has_section(documents["ontology.md"], heading)]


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
    check = _layered_failures if spec_layout_from_names(names) == "layered" else _flat_failures
    return failures + check(documents, names)


def _flat_failures(documents: dict[str, list[str]], names: set[str]) -> list[str]:
    """Rules of the legacy and split layouts."""
    failures: list[str] = []
    index = None
    if "index.md" not in names:
        failures.append("spec/index.md: missing")
    elif "index.md" in documents:
        lines = documents["index.md"]
        try:
            index = _parse_index_text("\n".join(lines))
        except ValueError as error:
            failures.append(str(error))
        if "contracts.md" not in names or "contracts.md" in documents:
            try:
                _contract_section(lines, documents.get("contracts.md"))
            except ValueError as error:
                failures.append(str(error))
    if "contracts.md" in documents and _title(documents["contracts.md"]) is None:
        failures.append("spec/contracts.md: first line must be '# <title>'")
    failures += _ontology_failures(documents, names)

    bands = {}
    if index is not None:
        bands = {feature["file"]: feature["band"] for feature in index["features"]}
        for name in bands:
            if name not in names:
                failures.append(f"spec/{name}: listed in the feature map but missing")
            elif name in documents and _title(documents[name]) is None:
                failures.append(f"spec/{name}: first line must be '# <title>'")
        for name in sorted(documents):
            if re.fullmatch(r"features/[^/]+\.md", name) and name not in bands:
                failures.append(f"spec/{name}: not listed in the feature map")

    def misplaced(name: str, requirement: str, n: int) -> str | None:
        if name in ("index.md", "ontology.md", "contracts.md"):
            return f"{requirement} must live in a feature file"
        return None if index is None else _band_problem(name, requirement, n, bands)

    graph = _scan_documents(documents, names, failures, misplaced=misplaced,
                            needs_requirement=re.compile(r"features/[^/]+\.md"), expected_link="contracts.md")

    if "index.md" in documents:
        if "ontology.md" in names and "ontology.md" not in graph["index.md"]:
            failures.append("spec/index.md: must link to ontology.md")
        if "contracts.md" in names and "contracts.md" not in graph["index.md"]:
            failures.append("spec/index.md: must link to contracts.md")
        failures += _unreachable(documents, graph)
    return failures


def _layered_failures(documents: dict[str, list[str]], names: set[str]) -> list[str]:
    """Rules of the layered layout (map.md present)."""
    failures: list[str] = []
    for name in sorted(names):
        if name == "contracts.md":
            failures.append("spec/contracts.md: mixed layout; a layered spec/ keeps shared contracts "
                            "in spec/contracts/index.md")
        elif re.fullmatch(r"features/[^/]+\.md", name):
            failures.append(f"spec/{name}: mixed layout; a layered feature is a directory "
                            "spec/features/<fid>/")
        elif not _LAYERED_PATH.fullmatch(name):
            failures.append(f"spec/{name}: not an allowed path in the layered layout")
    for name in ("index.md", "choices.md", "contracts/index.md"):
        if name not in names:
            failures.append(f"spec/{name}: missing")
    failures += _ontology_failures(documents, names)

    for name, lines in sorted(documents.items()):
        # The feature map reader reports map.md's own title.
        if name != "map.md" and _title(lines) is None:
            failures.append(f"spec/{name}: first line must be '# <title>'")
    for heading, home in (("기능 지도", "map.md"), ("공유 계약", "contracts/index.md")):
        if _section_spans(documents.get("index.md", []), heading):
            failures.append(f"spec/index.md: mixed layout; '## {heading}' belongs in spec/{home}")
    for name, heading in (("choices.md", "설계 선택"), ("contracts/index.md", "공유 계약")):
        if name in documents and not _has_section(documents[name], heading):
            failures.append(f"spec/{name}: missing non-empty '## {heading}' section")

    index = None
    if "map.md" in documents:
        try:
            index = parse_feature_map_text("\n".join(documents["map.md"]), "layered")
        except ValueError as error:
            failures.append(str(error))
    bands = {}
    pointer_stubs = set()
    if index is not None:
        listed = set()
        for feature in index["features"]:
            fid = feature["id"]
            listed.add(fid)
            bands[feature_requirements_path("layered", fid)] = feature["band"]
            overview, requirements = feature_doc_path("layered", fid), feature_requirements_path("layered", fid)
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

    requirements_files = re.compile(r"features/[^/]+/requirements\.md")

    def misplaced(name: str, requirement: str, n: int) -> str | None:
        if not requirements_files.fullmatch(name):
            return f"{requirement} must live in a feature's requirements.md"
        return None if index is None else _band_problem(name, requirement, n, bands)

    graph = _scan_documents(documents, names, failures, misplaced=misplaced,
                            needs_requirement=requirements_files, pointer_stubs=frozenset(pointer_stubs))

    for name in sorted(documents):
        overview = re.fullmatch(r"features/([^/]+)/index\.md", name)
        if overview:
            target = feature_requirements_path("layered", overview[1])
            if target not in graph[name]:
                failures.append(f"spec/{name}: must link to requirements.md")
    if "index.md" in documents:
        for target in ("map.md", "choices.md", "ontology.md", "contracts/index.md"):
            if target in names and target not in graph["index.md"]:
                failures.append(f"spec/index.md: must link to {target}")
        failures += _unreachable(documents, graph)
    return failures


def outline_check(project_dir: Path) -> list[str]:
    """Return mechanical outline failures of <project>/spec/; an empty list passes."""
    try:
        files = _snapshot(project_dir)
    except (OSError, ValueError) as error:
        return [str(error)]
    return _outline_failures(files)


# --- Migration to the layered layout --------------------------------------------


def _bare(line: str) -> str:
    return line.splitlines()[0] if line else ""


def _terminated(line: str) -> str:
    return line if _bare(line) != line else line + "\n"


def _anchors(lines: list[str]) -> dict[int, str]:
    """Map the line index of each heading to its GitHub-style anchor."""
    anchors: dict[int, str] = {}
    seen: dict[str, int] = {}
    for number, line in _markdown(lines)[0]:
        heading = re.match(r" {0,3}#{1,6}\s+(.*?)(?:\s+#+)?\s*$", line)
        if heading:
            text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading[1]).lower()
            slug = re.sub(r"[^\w\- ]", "", text).replace(" ", "-")
            count = seen.get(slug, 0)
            seen[slug] = count + 1
            anchors[number - 1] = f"{slug}-{count}" if count else slug
    return anchors


def _retarget(target: str, old_source: str, new_source: str, moved: dict[str, str],
              sections: dict[str, tuple[str, str]]) -> str:
    """Return the link target that reaches the same content after the move."""
    bracketed = target.startswith("<")
    inner = target[1:-1] if bracketed else target
    if not inner or re.match(r"(?i)(https?|mailto):", inner):
        return target
    path, mark, fragment = inner.partition("#")
    destination = _resolve_link(old_source, target) if path else old_source
    anchor = fragment
    wanted = unquote(fragment).lower()
    if destination == "index.md" and wanted in sections:
        # A heading of the old index.md may now live in another document.
        destination, slug = sections[wanted]
        if slug != wanted:
            anchor = slug
    else:
        destination = moved.get(destination, destination)
    if anchor == fragment:
        reached = (posixpath.normpath(posixpath.join(posixpath.dirname(new_source), unquote(path)))
                   if path else new_source)
        if reached == destination:
            return target
    relative = ("" if not path and destination == new_source
                else posixpath.relpath(destination, posixpath.dirname(new_source) or "."))
    result = relative + (f"#{anchor}" if mark else "")
    return f"<{result}>" if bracketed else result


def _relink(lines: list[str], old_source: str, new_source: str, moved: dict[str, str],
            sections: dict[str, tuple[str, str]]) -> str:
    """Join lines, retargeting links outside fenced blocks and inline code only."""
    visible = {number for number, _ in _markdown([_bare(line) for line in lines])[0]}
    result = []
    for number, line in enumerate(lines, 1):
        if number in visible:
            masked = _INLINE_CODE.sub(lambda code: "c" * len(code[0]), _bare(line))
            spans = {match.span(1) for match in _INLINE_LINK.finditer(masked)}
            definition = _DEFINITION.fullmatch(masked)
            if definition:
                spans.add(definition.span(1))
            for start, end in sorted(spans, reverse=True):
                target = _retarget(line[start:end], old_source, new_source, moved, sections)
                line = line[:start] + target + line[end:]
        result.append(line)
    return "".join(result)


def _definitions(lines: list[str]) -> dict[str, str]:
    """Reference link definitions outside fences, by lowercase label."""
    found: dict[str, str] = {}
    for number, line in _markdown([_bare(line) for line in lines])[0]:
        if _DEFINITION.fullmatch(line):
            found.setdefault(line.split("]:", 1)[0].strip()[1:].lower(), _terminated(lines[number - 1]))
    return found


def _borrowed_definitions(lines: list[str], available: dict[str, str]) -> list[str]:
    """Definitions these lines refer to but left behind in the old index.md."""
    used = {label.lower() for _, line in _markdown([_bare(line) for line in lines])[0]
            for label in re.findall(r"\[([^\[\]]+)\]", _INLINE_CODE.sub("code", line))}
    missing = [line for label, line in available.items()
               if label in used and label not in _definitions(lines)]
    return ["\n", *missing] if missing else []


def _layered_tree(files: dict[str, bytes]) -> dict[str, bytes]:
    """Build the layered spec/ of a valid legacy or split snapshot in memory."""
    layout = spec_layout_from_names(files)
    index_lines = files["index.md"].decode("utf-8").splitlines(keepends=True)
    plain = [_bare(line) for line in index_lines]
    features = parse_feature_map_text("\n".join(plain), layout)["features"]
    moved = {feature["file"]: feature_requirements_path("layered", feature["id"]) for feature in features}
    if layout == "split":
        moved["contracts.md"] = contracts_path("layered")
    created = {"map.md", "choices.md", contracts_path("layered"), *moved.values(),
               *(feature_doc_path("layered", feature["id"]) for feature in features)}
    collisions = sorted(created & files.keys())
    if collisions:
        raise ValueError("migration would overwrite existing files: "
                         + ", ".join(f"spec/{name}" for name in collisions))

    def trimmed(numbers: list[int]) -> list[int]:
        while numbers and not plain[numbers[-1]].strip():
            numbers = numbers[:-1]
        return numbers

    def section(heading: str) -> list[int]:
        return [index for start, end in _section_spans(plain, heading) for index in range(start - 1, end)]

    parts = {"map.md": ("기능 지도", section("기능 지도")), "choices.md": ("설계 선택", section("설계 선택"))}
    if layout == "legacy":
        parts[contracts_path("layered")] = ("공유 계약", section("공유 계약"))
    taken = {index for _, numbers in parts.values() for index in numbers}

    # Each document is a list of (old index.md line index or None, line).
    def copied(numbers: list[int]) -> list[tuple[int | None, str]]:
        return [(index, _terminated(index_lines[index])) for index in trimmed(numbers)]

    def written(*lines: str) -> list[tuple[int | None, str]]:
        return [(None, line + "\n") for line in lines]

    outputs = {name: written(f"# {heading}", "") + copied(numbers)
               for name, (heading, numbers) in parts.items()}
    if not any(plain[index].strip() and not re.fullmatch(r"## 설계 선택\s*", plain[index])
               for index in parts["choices.md"][1]):
        outputs["choices.md"] = written("# 설계 선택", "", "## 설계 선택", "", "없음")

    # Only the file cells of the map's one table change; fenced examples stay.
    for number, row in _markdown([_bare(line) for _, line in outputs["map.md"]])[0]:
        if not row.lstrip().startswith("|"):
            continue
        index, line = outputs["map.md"][number - 1]
        cells = re.split(r"(?<!\\)\|", line)
        for feature in features:
            if cells[1].strip() == f"`{feature['id']}`":
                overview = feature_doc_path("layered", feature["id"])
                cells[2] = cells[2].replace(cells[2].strip(), f"[{overview}]({overview})")
                outputs["map.md"][number - 1] = (index, "|".join(cells))

    titles = {feature["id"]: _title(files[feature["file"]].decode("utf-8").splitlines()) for feature in features}
    guide = ["- [기능 지도](map.md)", "- [설계 선택](choices.md)", "- [공유 계약](contracts/index.md)",
             "- [용어와 관계](ontology.md)"]
    for fid, title in titles.items():
        label = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title).replace("[", "").replace("]", "")
        guide.append(f"- [{label}]({feature_doc_path('layered', fid)})")
    kept = copied([index for index in range(len(plain)) if index not in taken])
    outputs["index.md"] = kept + written("", "## 문서 안내", "", *guide)

    # Where each heading anchor of the old index.md went.
    old_anchors = _anchors(plain)
    sections: dict[str, tuple[str, str]] = {}
    for name, document in outputs.items():
        for position, slug in _anchors([_bare(line) for _, line in document]).items():
            index = document[position][0]
            if index in old_anchors:
                sections[old_anchors[index]] = (name, slug)

    available = _definitions(index_lines)
    tree = dict(files)
    for name, content in files.items():
        if name != "index.md" and name.endswith(".md"):
            destination = moved.get(name, name)
            del tree[name]
            tree[destination] = _relink(content.decode("utf-8").splitlines(keepends=True),
                                        name, destination, moved, sections).encode("utf-8")
    for name, document in outputs.items():
        lines = [line for _, line in document]
        lines += _borrowed_definitions(lines, available)
        tree[name] = _relink(lines, "index.md", name, moved, sections).encode("utf-8")
    for feature in features:
        fid = feature["id"]
        overview = feature_doc_path("layered", fid)
        summary = [feature["summary"] + "\n"]
        summary += _borrowed_definitions(summary, available)
        tree[overview] = (_relink([f"# {titles[fid]}\n"], feature["file"], overview, moved, sections) + "\n"
                          + _relink(summary, "index.md", overview, moved, sections)
                          + "\n- [요구사항과 인수 기준](requirements.md)\n").encode("utf-8")
    return tree


def migrate_to_layered(project_dir: Path) -> list[str]:
    """Move a legacy or split spec/ to the layered layout without a writer.

    Requirement text and spec-graph blocks keep their bytes; only relative link
    targets change so they still reach the same content. Returns the sorted
    spec/-relative paths created, rewritten or removed. ValueError (already
    layered, or an outline check failing before or after) leaves spec/ untouched.
    """
    files = dict(_snapshot(project_dir))
    if spec_layout_from_names(files) == "layered":
        raise ValueError("spec/ is already layered")
    failures = _outline_failures(sorted(files.items()))
    if failures:
        raise ValueError("outline check fails before migration:\n" + "\n".join(failures))
    tree = _layered_tree(files)
    failures = _outline_failures(sorted(tree.items()))
    if failures:
        raise ValueError("layered outline check fails after migration; nothing was written:\n"
                         + "\n".join(failures))
    changed = sorted(name for name in files.keys() | tree.keys() if files.get(name) != tree.get(name))
    spec = Path(project_dir) / "spec"
    for name in changed:
        if name in tree:
            (spec / name).parent.mkdir(parents=True, exist_ok=True)
            _write_atomic(spec / name, tree[name])
    for name in changed:
        if name not in tree:
            (spec / name).unlink()
    return changed


# --- Directions -----------------------------------------------------------------


def _parse_direction(name: str, n: int, text: str) -> dict:
    try:
        fields, body = _front_matter_text(name, text, _DIRECTION_FIELDS)
        kind = _enum(fields, "kind", set(DIRECTION_STATUSES))
        status = _enum(fields, "status", set(DIRECTION_STATUSES[kind]))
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
        plan = abandon = None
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
            **({"slice_plan": plan} if plan is not None else {}), **({"abandoned": abandon} if abandon else {})}


def _decode(location: str, content: bytes) -> str:
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{location}: must be UTF-8") from None


def parse_directions(project_dir: Path) -> list[dict]:
    """Read directions/D-<n>.md in numeric order; each directive is 'D<k>: <text>'."""
    return [_parse_direction(name, n, _decode(f"directions/{name}", content))
            for n, name, content in _record_files(project_dir, "directions", "D")]


def current_outline_approval(directions: Iterable[dict]) -> dict | None:
    """Return the latest confirmed approval unless a later revision supersedes it."""
    records = list(directions)
    latest = max((row for row in records if row["kind"] == "outline_approve" and row["status"] == "confirmed"),
                 key=lambda row: row["n"], default=None)
    if latest and not any(row["kind"] == "outline_revise" and row["n"] > latest["n"] for row in records):
        return latest
    return None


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


def _parse_decision(project_dir: Path, n: int, name: str, content: bytes) -> dict:
    """Read an ADR's front matter, which may use indented block scalars."""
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
    for field in _ADR_FIELDS:
        parts = fields.get(field, [])
        block = bool(parts and re.fullmatch(r"[|>][+-]?", parts[0]))
        if block:
            parts = parts[1:]
        value = " ".join(part for part in parts if part).strip()
        if field == "decision":
            text = value if block else _plain(value)
        if value.strip("\"' ") in ("", "null", "~"):
            raise ValueError(f"{location}: missing non-empty {field}")
        values[field] = value
    status = values["status"].strip("\"'")
    if status not in ("proposed", "accepted", "superseded"):
        raise ValueError(f"{location}: status must be proposed, accepted or superseded")
    source = values["source_question"].strip("\"'")
    question = re.fullmatch(rf"(?:\.\./)?questions/(Q-{_ID}\.md)", source)
    if not question or not (Path(project_dir) / "questions" / question[1]).is_file():
        raise ValueError(f"{location}: source_question must point to an existing questions/Q-<n>.md")
    title = next((match[1] for line in lines[end + 1:]
                  if (match := re.fullmatch(r"# (\S.*?)\s*", line))), "")
    return {"id": f"ADR-{n}", "n": n, "status": status, "source_question": question[1][:-3],
            "title": re.sub(rf"\AADR-{n}\s*[:—-]\s*", "", title),
            "context": values["context"], "decision": values["decision"], "text": text,
            "consequences": values["consequences"]}


def parse_decisions(project_dir: Path) -> list[dict]:
    """Read decisions/ADR-<n>.md in numeric order."""
    return [_parse_decision(project_dir, n, name, content)
            for n, name, content in _record_files(project_dir, "decisions", "ADR")]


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
        row = _mapping(item, ("item", "reason"), f"{where}.deferred entry", optional=("findings",))
        _string_fields(row, ("item", "reason"), f"{where}.deferred entry")
        feature = FEATURE_ID_RE.fullmatch(row["item"])
        _require(bool(feature) == ("findings" in row), f"{where}.deferred: only a feature id requires findings")
        if feature:
            _findings(row["findings"], f"{where}.deferred.findings")
            _require(row["findings"] and all(f.get("feature") == row["item"] for f in row["findings"]),
                     f"{where}.deferred.findings must contain the deferred feature's own items")
        deferred.append({"item": row["item"], "reason": row["reason"]})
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
        _require(inputs["bootstrap"] is True and not inputs["adjustments"] and "slice" not in inputs and "plan" not in inputs,
                 "inputs.bootstrap must be true and excludes adjustments, slice and plan")
    if "plan" in inputs:
        _require("slice" not in inputs, "inputs.plan cannot be used with slice")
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


def _validate_cycle(record: object) -> dict:
    record = _mapping(record, _CYCLE_KEYS, "record", optional=_CYCLE_OPTIONAL)
    if "final_commit" in record:
        _require(isinstance(record["final_commit"], str)
                 and bool(re.fullmatch(r"[0-9a-f]{40}", record["final_commit"])),
                 "final_commit must be 40 lowercase hex digits")
    _require(type(record["cycle"]) is int and record["cycle"] >= 1, "cycle must be a positive integer")
    validate_workflow_id(record["workflow_id"])
    _require(isinstance(record["base_commit"], str)
             and bool(re.fullmatch(r"[0-9a-f]{40}", record["base_commit"])),
             "base_commit must be 40 lowercase hex digits")
    _require(isinstance(record["outline_approval"], str)
             and bool(re.fullmatch(rf"D-{_ID}", record["outline_approval"])),
             "outline_approval must be D-<n>")
    inputs = _mapping(record["inputs"], ("carried_from", "findings", "adjustments"), "inputs",
                      optional=("carry_source_questions", "excluded_findings", "answered", "source", "slice", "plan", "bootstrap"))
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
                          optional=("pins", "directions", "previous"))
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


def check_project(project_dir: Path) -> list[str]:
    """Return every malformed record and, once an outline exists, its failures."""
    project_dir = Path(project_dir)
    if project_dir.is_symlink() or not project_dir.is_dir():
        return [f"{project_dir}: expected an ordinary project directory"]
    errors: list[str] = []
    kinds = (
        ("directions", "D", lambda n, name, content: _parse_direction(name, n, _decode(f"directions/{name}", content))),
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
    brief = project_dir / "brief.md"
    if brief.exists() or brief.is_symlink():
        try:
            _check_brief(_ordinary_text(brief))
        except (OSError, ValueError) as error:
            errors.append(str(error))
    spec = project_dir / "spec"
    if spec.is_symlink() or any((spec / name).exists() or (spec / name).is_symlink()
                                for name in ("index.md", "map.md")):
        errors.extend(outline_check(project_dir))
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m productforge.specs", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="validate every record of one project directory")
    check.add_argument("project_dir", type=Path)
    digest = commands.add_parser("digest", help="print the digest of a project's spec/ directory")
    digest.add_argument("project_dir", type=Path)
    following = commands.add_parser("next", help="print the next free record number")
    following.add_argument("project_dir", type=Path)
    following.add_argument("kind", choices=["D", "Q", "ADR"])
    impact = commands.add_parser("impact", help="compare two pinned Specs revisions without dispatching verification")
    impact.add_argument("specs_repo", type=Path)
    impact.add_argument("project")
    impact.add_argument("base", help="full old Specs commit SHA")
    impact.add_argument("head", help="full current Specs commit SHA")
    impact.add_argument("--source-repo")
    impact.add_argument("--source-base")
    impact.add_argument("--source-head")
    impact.add_argument("--graph", action="store_true", help="include the current typed graph in the report")
    migrate = commands.add_parser("migrate-layered", help="move one project's spec/ to the layered layout")
    migrate.add_argument("specs_repo", type=Path)
    migrate.add_argument("project")
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            validate_project_id(Path(os.path.abspath(args.project_dir)).name)
            errors = check_project(args.project_dir)
            if errors:
                print("\n".join(errors), file=sys.stderr)
                return 1
            print("OK")
        elif args.command == "digest":
            print(spec_digest(args.project_dir))
        elif args.command == "migrate-layered":
            project_dir = args.specs_repo / validate_project_id(args.project)
            print(json.dumps(migrate_to_layered(project_dir), ensure_ascii=False))
        elif args.command == "impact":
            from productforge.spec_impact import compare_revisions

            source_repo = None
            if args.source_repo is not None:
                if not args.source_repo.strip():
                    raise ValueError("--source-repo must be a non-empty path")
                source_repo = Path(args.source_repo)
            report = compare_revisions(args.specs_repo, args.project, args.base, args.head,
                                       source_repo=source_repo, source_base=args.source_base,
                                       source_head=args.source_head, include_graph=args.graph)
            print(json.dumps(report, ensure_ascii=False, indent=2))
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
