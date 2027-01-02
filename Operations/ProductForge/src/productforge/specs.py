"""Strict readers and writers for revision 2 Specs documents and records (SPEC section 4).

Documents live under <project>/spec/ in the four-level layout owned by spec_layout;
owner records are validated by records.py. Malformed
input raises ValueError (or is reported as a failure string by the check functions),
never silently skipped.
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
from typing import Iterable, Iterator, Mapping
from urllib.parse import unquote

from productforge import integration_plan, records, spec_layout
from productforge.config import validate_project_id, validate_workflow_id
from productforge.gate import _REQ, _check_specs, _files, _text_scalar, spec_digest
from productforge.integration_plan import DIRECTION_ID, DIRECTIVE_STATUSES, INTERRUPTED, PREREQUISITE_FAILED, USAGE_LIMITED

_FEATURE_ID = spec_layout.FEATURE_ID_PATTERN
FEATURE_ID_RE = spec_layout.FEATURE_ID_RE

_ID = r"[1-9][0-9]*"
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_MALFORMED_REQ = re.compile(r"\s*#{1,6}\s*REQ-")
_INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
_INLINE_LINK = re.compile(
    r"""\]\(\s*(<[^<>]*>|(?:[^()\s]|\([^()\s]*\))*)(?:\s+(?:"[^"]*"|'[^']*'|\([^()]*\)))?\s*\)""")
_DEFINITION = re.compile(
    r""" {0,3}\[(?!\^)[^\]]+\]:\s*(<[^<>]*>|\S+)(?:\s+(?:"[^"]*"|'[^']*'|\([^()]*\)))?\s*""")



FEATURE_RESULTS = ("pass", "budget_exhausted", "needs_human", "conflict", "scope_violation",
                   "outline_proposal", PREREQUISITE_FAILED, USAGE_LIMITED, INTERRUPTED)
INTEGRATED_VERDICTS = ("pass", "fail", "skipped")
DECISIONS = ("continue", "converged", "stop")
STOP_REASONS = ("outline", "question", "no_progress", "cycle_budget", "error", "invalid_directions", "final_review", "slice_scope",
                USAGE_LIMITED, INTERRUPTED)

RESULT_LABELS = {
    "pass": "통과", "budget_exhausted": "리뷰 횟수 소진", "needs_human": "답변 필요",
    "conflict": "병합 충돌", "scope_violation": "작업 범위 위반",
    "outline_proposal": "Outline 변경 제안", PREREQUISITE_FAILED: "선행 기능 미통과",
    USAGE_LIMITED: "사용량 한도", INTERRUPTED: "실행 끊김",
}
VERDICT_LABELS = {"pass": "통과", "fail": "실패", "skipped": "건너뜀"}
DECISION_LABELS = {"continue": "다음 사이클 계속", "converged": "수렴", "stop": "중단"}
STOP_LABELS = {
    "outline": "Outline 수준의 변경 필요", "question": "답변이 필요한 질문",
    "no_progress": "진전 없음", "cycle_budget": "사이클 한도 소진", "error": "실행 오류", "slice_scope": "범위 재확인 필요",
    "invalid_directions": "통합 지시 검증 실패",
    "final_review": "최종 검토 미통과", USAGE_LIMITED: "사용량 한도", INTERRUPTED: "실행 끊김",
}

_CYCLE_KEYS = ("cycle", "workflow_id", "base_commit", "outline_approval", "inputs", "detail",
               "features", "merged", "integrated", "gate", "questions", "decision",
               "stop_reason", "summary")
_CYCLE_OPTIONAL = ("final_commit", "adjustments_status", "shared_commit", "inbox", "inbox_rulings", "final", "terms")
_CYCLE_FRONT = ("cycle", "workflow_id", "date", "base_commit", "outline_approval", "decision",
                "stop_reason", "digest")
_CYCLE_TAGS = "[운영/회차]"
_CYCLE_MARKER = "\n## 기록\n```json\n"

OUTLINE_PATH = spec_layout.OUTLINE_PATH
TERMS_PATH = spec_layout.TERMS_PATH
EXTERNAL_PATH = spec_layout.EXTERNAL_PATH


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
        if marker and (marker[1][0] == "~" or "`" not in marker[2]):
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
    return spec_layout.h1_title("\n".join(lines)) if lines else None


_cells = spec_layout._cells


def _spec_file(project_dir: Path, name: str) -> str:
    spec = _project_dir(project_dir) / "spec"
    path = spec / name
    parents = list(path.parents)
    if any(parent.is_symlink() for parent in parents[:parents.index(spec) + 1]):
        raise ValueError(f"spec/{name}: parent directory must not be a symbolic link")
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"spec/{name}: missing ordinary file")
    return _ordinary_text(path)


def parse_index(project_dir: Path) -> spec_layout.SpecLayout:
    """Read the project's four-level SpecLayout from 개요.md and its feature documents."""
    return spec_layout.from_project_dir(project_dir)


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


def _snapshot_blobs(project_tree) -> dict[str, bytes]:
    if hasattr(project_tree, "blob") and hasattr(project_tree, "files"):
        return {
            path.removeprefix("spec/"): project_tree.blob(path)
            for path in sorted(project_tree.files)
            if path.startswith("spec/")
        }
    if isinstance(project_tree, (Path, str)):
        return dict(_snapshot(Path(project_tree)))
    items = list(project_tree.items() if isinstance(project_tree, dict) else project_tree)
    contents = dict(items)
    if len(contents) != len(items):
        raise ValueError("ambiguous Spec snapshot: duplicate paths")
    for name, raw in contents.items():
        if not isinstance(raw, bytes):
            raise ValueError(f"spec/{name}: missing ordinary blob in snapshot")
    return contents


def feature_authority(project_tree, fid: str) -> dict | None:
    """Read authority intent from a project directory, pinned tree, or spec-relative blob snapshot."""
    _check_feature_id(fid)
    contents = _snapshot_blobs(project_tree)
    layout = spec_layout.parse(contents)
    feat = layout.by_id.get(fid)
    if feat is None or feat.authority is None:
        return None
    doc_text = _decode(f"spec/{feat.document}", contents[feat.document])
    locator_required = feat.authority == "target" and (
        bool(feat.req_files) or not spec_layout.is_untouched_feature_text(doc_text)
    )
    return {"authority": feat.authority, "locator": _target_locator(doc_text, required=locator_required)}


def feature_text_has_ac_gap(text: str) -> bool:
    """Check for missing ACs or Verify methods with the readiness gate's grammar."""
    return _check_specs([("feature.md", text.encode("utf-8"))], [])


def feature_ac_gaps(project_dir: Path) -> list[str]:
    """List features with incomplete AC/Verify coverage in Outline table order."""
    layout = spec_layout.from_project_dir(project_dir)
    untouched = layout.untouched_target_features()
    gaps: list[str] = []
    for feat in layout.features:
        if feat.id in untouched:
            continue
        if not feat.req_files:
            gaps.append(feat.id)
            continue
        req_blobs = [(rpath, _spec_file(project_dir, rpath).encode("utf-8")) for rpath in feat.req_files]
        if _check_specs(req_blobs, []):
            gaps.append(feat.id)
    return gaps


def _check_feature_id(fid: str) -> None:
    if not isinstance(fid, str) or not FEATURE_ID_RE.fullmatch(fid):
        raise ValueError(f"invalid feature id {fid!r}")


def feature_files(project_dir: Path, fid: str) -> list[tuple[str, bytes]]:
    """Return every file of one feature as sorted (spec/-relative path, bytes)."""
    _check_feature_id(fid)
    layout = spec_layout.from_project_dir(project_dir)
    feat = layout.feature(fid)
    spec = Path(project_dir) / "spec"
    directory = spec / feat.directory
    if any(path.is_symlink() for path in (spec, spec / spec_layout.FEATURES_DIR, directory)) or not directory.is_dir():
        raise ValueError(f"spec/{feat.prefix}: missing ordinary directory")
    return [(feat.prefix + name, content) for name, content in _files(directory)]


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
    return [f"spec/{name}: not reachable from spec/개요.md" for name in sorted(documents.keys() - reached)]


def _outline_failures(files: list[tuple[str, bytes]]) -> list[str]:
    """Mechanical structure checks over one in-memory spec/ snapshot."""
    failures: list[str] = list(spec_layout.layout_failures(files))
    contents = dict(files)
    names = set(contents)
    documents: dict[str, list[str]] = {}
    for name, content in files:
        if name.endswith(".md"):
            try:
                documents[name] = content.decode("utf-8").splitlines()
            except UnicodeDecodeError:
                pass  # layout_failures already reports invalid UTF-8
    if TERMS_PATH in documents:
        from productforge import terms

        failures += terms.failures(contents[TERMS_PATH])

    layout: spec_layout.SpecLayout | None = None
    try:
        layout = spec_layout.parse(contents)
    except ValueError:
        pass  # layout_failures already reports Outline/feature errors

    from productforge.spec_graph import _visible

    graph: dict[str, set[str]] = {}
    for name, lines in sorted(documents.items()):
        visible, _ = _visible(lines)
        graph[name] = _file_links(name, visible, names)

    if layout is not None:
        for feat in layout.features:
            if feat.document in documents:
                doc_lines = documents[feat.document]
                doc_text = "\n".join(doc_lines)
                for rpath in feat.req_files:
                    if rpath not in graph.get(feat.document, set()):
                        failures.append(f"spec/{feat.document}: must link to {posixpath.basename(rpath)}")
                if feat.authority is not None:
                    try:
                        locator_required = feat.authority == "target" and (
                            bool(feat.req_files) or not spec_layout.is_untouched_feature_text(doc_text)
                        )
                        _target_locator(doc_text, required=locator_required)
                        if feat.authority == "target" and feat.req_files:
                            has_contract = _has_section(doc_lines, "Change contract") or any(
                                _has_section(documents.get(rpath, []), "Change contract") for rpath in feat.req_files
                            )
                            if not has_contract:
                                failures.append(
                                    f"spec/{feat.document}: target-owned feature with requirements needs a labelled Change contract"
                                )
                    except ValueError as error:
                        failures.append(f"spec/{feat.document}: {error}")

    if OUTLINE_PATH in documents:
        for target in (TERMS_PATH, EXTERNAL_PATH):
            if target in names and target not in graph[OUTLINE_PATH]:
                failures.append(f"spec/개요.md: must link to {target}")
        failures += _unreachable(documents, graph)
    return list(dict.fromkeys(failures))


def outline_check(project_dir: Path) -> list[str]:
    """Return mechanical outline failures of <project>/spec/; an empty list passes."""
    from productforge import spec_graph_inputs

    try:
        files = _snapshot(project_dir)
    except (OSError, ValueError) as error:
        return [str(error)]
    failures = _outline_failures(files)
    try:
        stories = spec_graph_inputs.stories(project_dir)
        records.Records(stories)
    except (OSError, ValueError) as error:
        failures.append(str(error))
        stories = {}
        records_invalid = True
    else:
        records_invalid = False
    try:
        problems, _ = spec_graph_inputs.inputs(dict(files), stories, project_dir.name).check()
    except (OSError, ValueError) as error:
        failures.append(str(error))
    else:
        failures.extend(spec_graph_inputs.location(problem) for problem in problems if problem.rule == "a" and not (
            records_invalid and (problem.message.startswith("Unknown story:") or f"{records.DIRECTORY}/" in problem.message)
        ))
    return failures


# --- Outline --------------------------------------------------------------------

_OWNER_IDS = re.compile(r"(?<![A-Za-z0-9_가-힣-])(?:(?:REQ|AC|ADR|D|Q|C|I|X)-[0-9]+(?:-[0-9]+)?|기준-[0-9]+-[0-9]+|결정-[0-9]{3,}|승인-[0-9]+)(?![A-Za-z0-9_-])")
_DEFINED_ID = re.compile(r"(?m)^(?:#{1,3} |- |\| *)((?:REQ|AC|X)-[0-9]+(?:-[0-9]+)?|기준-[0-9]+-[0-9]+)(?=[ :|]|$)")
_OWNER_CIRCLED = re.compile(r"[\u2460-\u249b\u24ea-\u24ff\u2776-\u2793\u3251-\u325f\u32b1-\u32bf]")
_OWNER_EMOJI = re.compile(r"[\U0001f000-\U0001faff\u2600-\u26ff\u2700-\u27bf\ufe0f\u20e3]")
_OWNER_HTML = re.compile(r"<!--|<![A-Z]|<\?|<(?!br\s*/?>)/?[A-Za-z][A-Za-z0-9-]*(?=[\s/>])", re.IGNORECASE)
_OWNER_IMAGE = re.compile(r"(?<!\\)!\[[^\]]*\]")
_FLOWCHART = re.compile(r"(?m)^\s*(?:%%[^\n]*\n\s*)*(?:flowchart|graph)\b")


def _owner_markdown(text: str):
    from productforge import spec_graph

    raw = text.replace("\r\n", "\n")
    offset = 0
    body = raw
    if raw.startswith("---\n"):
        try:
            _, body, start = spec_layout.split_front_matter(f"spec/{OUTLINE_PATH}", raw)
            offset = start - 1
        except ValueError:
            pass
    lines = body.split("\n")
    fences: list[tuple[int, int, str]] = []
    visible_body, unclosed = spec_graph._visible(lines, fences=fences)
    visible = [(n + offset, line) for n, line in visible_body]
    headings = [(n, match[2] if match[1] == "##" else "") for n, line in visible
                if (match := spec_graph._HEADING.fullmatch(line)) and len(match[1]) <= 2]
    diagrams = [(start + offset, "\n".join(lines[start:end - 1])) for start, end, info in fences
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
    ids = {match[1] if (match := records.STORY_FILE.fullmatch(Path(name).name)) else Path(name).stem for name in names}
    for raw in spec:
        ids.update(_DEFINED_ID.findall(raw.decode("utf-8", errors="replace")))
    for raw in cycles:
        ids.update(re.findall(rf'"id": "({DIRECTION_ID})"', raw.decode("utf-8", errors="replace")))
    return ids


def owner_page_failures(
    page: bytes,
    existing_ids: Iterable[str],
    *,
    files: Mapping[str, bytes] | None = None,
) -> list[str]:
    """Check a new or revised Outline against the agreed four-level format; missing Mermaid tooling raises RuntimeError."""
    from productforge import mermaid, spec_graph

    try:
        text = page.decode("utf-8")
    except UnicodeDecodeError as error:
        line = page[:error.start].count(b"\n") + 1
        return [f"spec/개요.md:{line}: Save the Outline as UTF-8."]
    failures: list[tuple[int, str]] = []

    def fail(line: int, message: str) -> None:
        failures.append((line, message))

    try:
        raw_fm, _, _ = spec_layout.split_front_matter(f"spec/{OUTLINE_PATH}", text)
        spec_layout.validate_front_matter(f"spec/{OUTLINE_PATH}", "outline", raw_fm)
    except ValueError as error:
        fail(1, str(error).removeprefix(f"spec/{OUTLINE_PATH}: "))

    visible, headings, diagrams, unclosed = _owner_markdown(text)
    tables = list(spec_graph._read_rows(visible))
    g = spec_graph
    order = (g.OVERVIEW, g.FEATURE, "", g.SCOPE, g.READING)  # "" stands for numbered chapters
    sections: dict[str, int] = {}
    chapters: list[tuple[int, int, int]] = []
    seen_chapter_nums: dict[int, int] = {}
    last = 0
    total_lines = len(text.replace("\r\n", "\n").split("\n"))
    ends = [n for n, _ in headings[1:]] + [total_lines + 1]
    for (n, name), end in zip(headings, ends):
        if not name:
            continue
        if name in sections:
            fail(n, f"Combine this duplicate '## {name}' with line {sections[name]}.")
            continue
        sections[name] = n
        if name in order:
            position = order.index(name)
        else:
            position = 2
            ch_match = re.fullmatch(r"([1-9][0-9]*)\.\s+\S.*", name)
            if not ch_match:
                fail(n, f"Number this chapter heading as '## <n>. <제목>' between '## {g.FEATURE}' and '## {g.SCOPE}'.")
            else:
                cnum = int(ch_match[1])
                if cnum in seen_chapter_nums:
                    fail(n, f"Duplicate chapter number {cnum} (already on line {seen_chapter_nums[cnum]}).")
                else:
                    seen_chapter_nums[cnum] = n
                chapters.append((cnum, n, end))
        if position < last:
            fail(n, f"Move '## {name}': the order is '{g.OVERVIEW}', '{g.FEATURE}', numbered chapters, '{g.SCOPE}', '{g.READING}'.")
        last = max(last, position)
    first = min(sections.values(), default=1)
    for name in (g.OVERVIEW, g.FEATURE, g.SCOPE, g.READING):
        if name not in sections:
            fail(first, f"Add the '## {name}' section in the order in pf-spec-author.")
    if not chapters:
        fail(first, f"Explain the product in numbered chapters between '## {g.FEATURE}' and '## {g.SCOPE}'.")
    if (flow := sections.get(g.OVERVIEW)) and not owner_flowchart(text):
        fail(flow, f"Add a ```mermaid block that starts with 'flowchart' or 'graph' to '## {g.OVERVIEW}'.")
    if unclosed:
        fail(total_lines, "Close the last fenced block.")

    feature_rows: list[spec_layout.OutlineFeatureRow] = []
    if g.FEATURE in sections:
        try:
            feature_rows = spec_layout.parse_outline_features(text)
        except ValueError as error:
            fail(sections[g.FEATURE], str(error).removeprefix(f"spec/{OUTLINE_PATH}: "))
    feature_numbers = {row.number for row in feature_rows}
    if files is not None:
        for row in feature_rows:
            if row.link not in files:
                fail(row.line, f"broken link: {row.link}. The feature document must exist.")

    # Check every `기능 <n>` mention in Outline text and verify every feature is named in a chapter.
    mentioned_in_chapters: set[int] = set()
    for line_no, fnum in spec_layout.outline_feature_mentions(text):
        if feature_numbers and fnum not in feature_numbers:
            fail(line_no, f"기능 {fnum} is not in the '## {g.FEATURE}' table.")
        if any(start <= line_no < end for _, start, end in chapters):
            mentioned_in_chapters.add(fnum)
    if feature_rows and chapters:
        for row in feature_rows:
            if row.number not in mentioned_in_chapters:
                fail(row.line, f"기능 {row.number} ({row.title}) must be named as '기능 {row.number}' in a numbered chapter.")

    found = list(g._find_items(visible, tables))
    names: dict[str, int] = {}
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

    for n, line in visible:
        if ((heading := g._HEADING.fullmatch(line)) and len(heading[1]) == 3 and re.match("소유자가|문제가", heading[2])
                and heading[2] != g.SITUATION and not g._DECISION_HEADING.match(heading[2])
                and any(start < n < end for _, start, end in chapters)):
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
    if g.SCOPE in sections:
        for name in (g.SCOPE_COLUMNS[0], g.SCOPE_COLUMNS[-1]):
            if name not in scope_columns:
                fail(sections[g.SCOPE], f"Add a table here with a '{name}' column.")

    for n, line in visible:
        if definition := _DEFINITION.fullmatch(line):
            try:
                dest = _resolve_link(OUTLINE_PATH, definition[1])
            except ValueError:
                dest = None
            if dest and (parsed := spec_layout.classify(dest)) and parsed.kind in ("req", "rule"):
                fail(n, f"개요.md must not link to a requirement or 기준: {definition[1]}")
            continue
        markup = spec_graph._mask(line, (span for _, span in spec_graph._code(line)))
        if _OWNER_IMAGE.search(markup):
            fail(n, "Replace the image with text or a Mermaid diagram.")
        if re.match(r" {0,3}(?:>[ \t]*)+\[!", markup):
            fail(n, "Replace the callout with plain text.")
        for start, end, target, label in reversed(list(spec_graph._links(markup))):
            try:
                dest = _resolve_link(OUTLINE_PATH, target)
            except ValueError:
                dest = None
            if dest and (parsed := spec_layout.classify(dest)) and parsed.kind in ("req", "rule"):
                fail(n, f"개요.md must not link to a requirement or 기준: {target}")
            elif dest and files is not None and dest not in files and _in_owner_section(n, headings, g.READING):
                fail(n, f"broken link: {target}")
            markup = markup[:start] + label + markup[end:]
        if _OWNER_HTML.search(markup):
            fail(n, "Use Markdown instead of HTML; only <br> is allowed. Write a placeholder as plain words "
                    "and delete comments.")
        shown = spec_graph._plain(line)
        if matched_ids := sorted({match[0] for match in _OWNER_IDS.finditer(shown)} & existing):
            fail(n, f"Replace the record ID {', '.join(matched_ids)} with its readable name.")
        if _OWNER_CIRCLED.search(shown):
            fail(n, "Use ordinary numbers instead of circled numbers.")
        if _OWNER_EMOJI.search(_OWNER_CIRCLED.sub("", shown)):
            fail(n, "Write the meaning in words instead of emoji or symbols, such as '가능' or '주의'.")

    if diagrams:
        for (start, _), error in zip(diagrams, mermaid.check_syntax([diagram for _, diagram in diagrams]), strict=True):
            if error:
                fail(start + error["line"], f"Fix the Mermaid syntax: {error['message']}")
    return [f"spec/개요.md:{line}: {message}" for line, message in sorted(failures)]


def _decode(location: str, content: bytes) -> str:
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{location}: must be UTF-8") from None


def final_review_gap(cycle: dict, digest: str, stories: Mapping[str, str]) -> str:
    """Say why the final review no longer covers the spec or current decision text."""
    label = f"C-{cycle['cycle']}"
    if cycle["digest"] != digest:
        return f"{label} 뒤에 명세가 바뀌었습니다."
    if not cycle["gate"]["ready"] or cycle.get("final", {}).get("verdict") != "pass":
        return f"{label}에 현재 명세의 최종 검토 통과 기록이 없습니다."
    pins = cycle["integrated"].get("pins", {})
    reviewed = pins.get("stories")
    tasks = pins.get("tasks", {})
    if (reviewed is None or any(stories.get(sid) != expected for sid, expected in reviewed.items())
            or any((reviewed | tasks).get(sid) != expected for sid, expected in stories.items())):
        return f"{label} 뒤에 결정 이야기가 바뀌었거나 이전 기록으로 검토했습니다."
    return ""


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
    plan = _mapping(value, ("summary", "assignments", "deferred", "order", "predecessors", "references"), where,
                    optional=("waves", "same_cause"))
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
        validate_plan_shape({"summary": plan["summary"], "assignments": plan["assignments"], "deferred": deferred,
                             **({"same_cause": plan["same_cause"]} if "same_cause" in plan else {})})
    except ValueError as error:
        raise ValueError(f"cycle record: {where}: {error}") from None
    _require(not (errors := integration_plan.same_cause_errors(plan)), f"{where}: {'; '.join(errors)}")
    order = _strings(plan["order"], f"{where}.order", _FEATURE_ID)
    assigned = {row["feature"] for row in plan["assignments"]}
    _require(set(order) == assigned and len(order) == len(assigned) == len(plan["assignments"]),
             f"{where}.order must list exactly the assigned features once")
    if "waves" in plan:
        _require(isinstance(plan["waves"], list) and all(isinstance(wave, list) and wave for wave in plan["waves"])
                 and [fid for wave in plan["waves"] for fid in wave] == order, f"{where}.waves must group the order")
    for name in ("predecessors", "references"):
        _require(_keyed(plan[name], f"{where}.{name}", _FEATURE_ID).keys() == assigned,
                 f"{where}.{name} must contain exactly the assigned features")
    for group in plan.get("same_cause", ()):
        for row in plan["assignments"]:
            _require(row["feature"] == group["feature"] or not set(row["directions"]) & set(group["directions"])
                     or group["feature"] in plan["predecessors"][row["feature"]],
                     f"{where}.{row['feature']}: the writer of a same_cause group must come first")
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
        _strings(inputs["carry_source_questions"], "inputs.carry_source_questions", rf"(?:Q-{_ID}|{records.STORY_ID})")
    if "excluded_findings" in inputs:
        count = inputs["excluded_findings"]
        _require(type(count) is int and count >= 0, "inputs.excluded_findings must be a non-negative integer")
    if "answered" in inputs:
        where = "inputs.answered"
        _require(isinstance(inputs["answered"], list), f"{where} must be a list")
        patterns = {"question": rf"(?:Q-{_ID}|{records.STORY_ID})", "requirement": rf"REQ-{_ID}|none",
                    "feature": rf"(?:{_FEATURE_ID})?", "adr": rf"(?:ADR-{_ID}|{records.STORY_ID})?"}
        for item in inputs["answered"]:
            answer = _mapping(item, tuple(patterns), where + " entry")
            _string_fields(answer, tuple(patterns), where + " entry")
            for key, pattern in patterns.items():
                _require(bool(re.fullmatch(pattern, answer[key])), f"{where}.{key} must match {pattern}")
    if "slice" in inputs:
        from productforge.slice_plan import REPO, SHA, relative_path

        _HISTORICAL_STORY = re.compile(rf"(?:D-{_ID}|{records.STORY_ID})")

        where = "inputs.slice"
        binding = _mapping(inputs["slice"], ("slice_id", "direction_id", "plan_blob", "specs_commit",
                                             "source", "evidence"), where)
        for key, pattern in (("slice_id", _HISTORICAL_STORY), ("direction_id", _HISTORICAL_STORY), ("specs_commit", SHA), ("plan_blob", re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}"))):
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
        for status in _keyed(feature["adjustments"], f"{where}.adjustments", rf"(?:D-{_ID}|{records.STORY_ID})").values():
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
    scalars = ("outline_approval", "outline_commit", "outline_digest")
    if isinstance(value, dict) and "stories" in value:
        pins = _mapping(value, scalars + ("stories", "tasks"), where)
        _string_fields(pins, scalars, where)
        for key in ("stories", "tasks"):
            values = _keyed(pins[key], f"{where}.{key}", records.STORY_ID)
            _require(all(isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) for digest in values.values()),
                     f"{where}.{key} must hold authored story digests")
    else:
        historical = (*scalars, "brief")
        pins = _mapping(value, historical + ("directions", "decisions"), where)
        _string_fields(pins, historical, where)
        for key, prefix in (("directions", "D"), ("decisions", "ADR")):
            blobs = _keyed(pins[key], f"{where}.{key}", rf"{prefix}-{_ID}")
            _string_fields(blobs, tuple(blobs), f"{where}.{key}")


def _validate_adjustments_status(value: object) -> None:
    for did, item in _keyed(value, "adjustments_status", rf"(?:D-{_ID}|{records.STORY_ID})").items():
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
                                       "findings", "directions"), "final", optional=("preservation", "carried"))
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
    if "carried" in final:  # items taken over from an earlier final review, with its Cycle number
        carried = final["carried"]
        _require(isinstance(carried, dict) and carried.keys() <= items
                 and all(type(n) is int and 0 < n < record["cycle"] for n in carried.values()), "invalid final.carried")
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
             and bool(re.fullmatch(rf"(?:D-{_ID}|{records.STORY_ID}|{records.APPROVAL_ID})", record["outline_approval"])),
             "outline_approval must identify the approval")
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
    _strings(inputs["adjustments"], "inputs.adjustments", rf"(?:D-{_ID}|{records.STORY_ID})")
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
                          optional=("pins", "directions", "previous", "preservation", "confirmed"))
    for fid, basis in _keyed(integrated.get("confirmed", {}), "integrated.confirmed", _FEATURE_ID).items():
        _digest_or_empty(basis, f"integrated.confirmed.{fid}")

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
    _strings(record["questions"], "questions", rf"(?:Q-{_ID}|{records.STORY_ID})")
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
    return f"---\ntags: {_CYCLE_TAGS}\n{header}---\n## 요약\n{_cycle_overview(record)}\n{_CYCLE_MARKER}{body}\n```\n"


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    _require(len(result) == len(pairs), "duplicate JSON key")
    return result


def parse_cycle_text(text: str) -> dict:
    """Return the record JSON of a cycle file plus its front matter 'date' and 'digest'."""
    text = text.replace("\r\n", "\n")
    fields, _ = _front_matter_text("cycle record", text, set(_CYCLE_FRONT), frozenset({"tags"}))
    _require(fields.get("tags", _CYCLE_TAGS) == _CYCLE_TAGS, f"cycle record tags must be {_CYCLE_TAGS}")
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
    try:
        records.Records.from_dir(project_dir).work_items()
    except (OSError, ValueError) as error:
        errors.append(str(error))
    try:
        parse_cycles(project_dir)
    except (OSError, ValueError) as error:
        errors.append(str(error))
    spec = project_dir / "spec"
    if not records_only and (spec.is_symlink() or (spec / OUTLINE_PATH).exists() or (spec / OUTLINE_PATH).is_symlink()):
        errors.extend(outline_check(project_dir))
    return list(dict.fromkeys(errors))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m productforge.specs", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="validate every record of one project directory")
    check.add_argument("project_dir", type=Path)
    check.add_argument("--records-only", action="store_true", help="skip Outline checks when committing owner records")
    digest = commands.add_parser("digest", help="print the digest of a project's spec/ directory")
    digest.add_argument("project_dir", type=Path)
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
                spec_admission.require_approved_outline(tree)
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
        else:
            print(spec_digest(args.project_dir))
    except (OSError, ValueError) as error:
        print(f"specs {args.command} failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
