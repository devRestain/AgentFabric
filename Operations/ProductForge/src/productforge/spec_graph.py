"""The four-level specification graph and its deterministic review inputs (no repository access).

One file is one node (`개요.md`, `용어.md`, feature docs, `REQ-*.md`, `기준-*.md`,
valid `결정-*.md` stories), except `외부-규칙.md` where each `X-<n>` table row is its own node.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
import difflib
import hashlib
import posixpath
import re
from urllib.parse import unquote

from productforge import spec_layout
from productforge import records

Files = Mapping[str, bytes]


@dataclass(frozen=True)
class Node:
    id: str
    kind: str  # "outline" | "terms" | "external_doc" | "external" | "feature" | "req" | "rule" | "story"
    feature: str
    path: str
    line: int
    title: str
    text: str
    links: frozenset[str]


@dataclass(frozen=True)
class Problem:
    rule: str
    node: str
    path: str
    line: int
    message: str
    name: str = ""  # the shared identifier that no 기준 defines yet


@dataclass(frozen=True)
class Note:
    rule: str
    node: str
    path: str
    line: int
    message: str


@dataclass(frozen=True)
class PageItem:
    key: str
    table: str
    name: str
    feature: str
    path: str
    line: int
    chapter: int = 0


@dataclass(frozen=True)
class Bundle:
    features: tuple[str, ...]
    files: dict[str, str]
    chars: int
    ids: tuple[str, ...]


@dataclass(frozen=True)
class _Ref:
    line: int
    start: int
    end: int
    targets: tuple[str, ...]
    label: str = ""


_Lines = list[tuple[int, str]]
_Tables = list[tuple[int, list[str], _Lines]]


@dataclass
class _Content:
    lines: _Lines = field(default_factory=list)
    refs: list[_Ref] = field(default_factory=list)
    excerpts: list[tuple[frozenset[str], str]] = field(default_factory=list)
    pinned: bytes | None = None
    delegation: bytes = b""
    chapters: tuple[int, ...] = ()


@dataclass(frozen=True)
class Graph:
    nodes: Mapping[str, Node]
    _files: Files
    _content: Mapping[str, _Content]
    _page: tuple[PageItem, ...]
    _incoming: Mapping[str, tuple[str, ...]]
    defined_names: frozenset[str] = frozenset()  # code names claimed by 기준 or 용어.md
    anchors: Mapping[tuple[str, str], str | None] = field(default_factory=dict)
    pointers: Mapping[str, str] = field(default_factory=dict)
    layout: spec_layout.SpecLayout | None = None
    req_chapters: Mapping[str, tuple[int, ...]] = field(default_factory=dict)
    chapters: Mapping[int, spec_layout.OutlineChapter] = field(default_factory=dict)
    stories: Mapping[str, records.Story] = field(default_factory=dict)

    def users(self, id: str) -> list[str]:
        return list(self._incoming.get(id, ()))


_NUMBER = r"[1-9][0-9]*"
_REQ_H1 = re.compile(rf"(REQ-({_NUMBER})):\s+(\S.*)")
_RULE_H1 = re.compile(rf"(기준-({_NUMBER})-(0[1-9]|[1-9][0-9]+)):\s+(\S.*)")
_X = re.compile(rf"X-{_NUMBER}")
_STORY = re.compile(rf"(?<![A-Za-z0-9_-]){records.STORY_ID}(?![A-Za-z0-9_-])")
_GROUND_CHAPTER = re.compile(rf"\A개요\s+({_NUMBER})장\Z")
_HEADING = re.compile(r" {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
_FENCE = re.compile(r"(?:[ \t]*>[ \t]?)*[ \t]*(`{3,}|~{3,})(.*)")
_LABEL = re.compile(r"!?\[((?:\\.|[^\[\]\\]|\[[^\[\]]*\])*)\]\(")
_LIST = re.compile(r"^( *)(?:[-+*]|\d{1,9}[.)])[ \t]+")
_IDENTIFIER = re.compile(r"[^\W\d][\w./:-]*\Z")
FEATURE, DECISION, SITUATION = "기능", "소유자가 정하는 것", "문제가 생기면"
OVERVIEW, SCOPE, READING = "한눈에 보기", "이번 버전의 범위", "더 읽을거리"
SCOPE_COLUMNS = ("이번에 만듭니다", "소유자가 승인하면 켭니다", "다음에 합니다", "하지 않습니다")
_DECISION_HEADING = re.compile(rf"{DECISION}(?:[ \t]*:[ \t]*|$)")
_SITUATION = re.compile(r"( {0,3})(?:[-+*]|\d{1,3}[.)])[ \t]+(?:\*\*(.+?)\*\*)?")
_CHAPTER_H2 = re.compile(rf"\A({_NUMBER})\.\s+\S.*")
_DETAIL_H2 = re.compile(r"\A## 세부\s*\Z")


def _mask(line: str, spans: Iterable[tuple[int, int]]) -> str:
    for start, end in sorted(spans, reverse=True):
        line = line[:start] + " " * (end - start) + line[end:]
    return line


def _code(line: str) -> Iterator[tuple[str, tuple[int, int]]]:
    from productforge.specs import _INLINE_CODE

    for match in _INLINE_CODE.finditer(line):
        if not _escaped(line, match.start()):
            yield match[2].strip(), match.span()


def _escaped(line: str, index: int) -> bool:
    end = index
    while index and line[index - 1] == "\\":
        index -= 1
    return (end - index) % 2 == 1


def _links(line: str) -> Iterator[tuple[int, int, str, str]]:
    """Inline links, with balanced destinations, escapes and optional titles."""
    masked = _mask(line, (span for _, span in _code(line)))
    end = 0
    for label in _LABEL.finditer(masked):
        if label.start() < end or _escaped(line, label.start()):
            continue
        pos = label.end()
        while pos < len(line) and line[pos] in " \t":
            pos += 1
        start = pos
        if line[pos:pos + 1] == "<":
            pos = line.find(">", pos + 1) + 1
            if not pos:
                continue
        else:
            depth = 0
            while pos < len(line):
                char = line[pos]
                if char == "\\" and pos + 1 < len(line):
                    pos += 2
                    continue
                if char.isspace() or (char == ")" and not depth):
                    break
                depth += (char == "(") - (char == ")")
                pos += 1
            if depth:
                continue
        close = re.match(r'''(?:[ \t]+(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\([^()]*\)))?[ \t]*\)''',
                         line[pos:])
        if close:
            end = pos + close.end()
            target = re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", line[start:pos])
            if target.startswith("<") and target.endswith(">"):
                target = target[1:-1]
            yield label.start(), end, target, line[slice(*label.span(1))]


def _plain(text: str) -> str:
    for start, end, _, label in reversed(list(_links(text))):
        text = text[:start] + label + text[end:]
    text = re.sub(r"\s*<br\s*/?>\s*", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"(\*{1,3}|(?<!\w)_{1,3}|~~|`+)(\S(?:.*?\S)?)\1(?!\w)", r"\2", text.strip())
    return re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", text).strip()


def _slug(title: str) -> str:
    return re.sub(r"[^\w\- ]", "", _plain(title).lower()).replace(" ", "-")


def _cells(line: str) -> list[tuple[int, int]]:
    """Cell spans, keeping escapes and original offsets for links."""
    pipes = [i for i, char in enumerate(line) if char == "|" and not _escaped(line, i)]
    if not pipes:
        return []
    if line[:pipes[0]].strip():
        pipes.insert(0, -1)
    if line[pipes[-1] + 1:].strip():
        pipes.append(len(line))
    return [(left + 1, right) for left, right in zip(pipes, pipes[1:])]


def _read_rows(visible: _Lines) -> Iterator[tuple[int, list[str], _Lines]]:
    """Find table headers and their contiguous body rows, outside fenced code."""
    cursor = 1
    while cursor < len(visible):
        (number, heading), (divider_line, divider) = visible[cursor - 1:cursor + 1]
        header = [_plain(heading[a:b]) for a, b in _cells(heading)]
        marks = [divider[a:b].strip() for a, b in _cells(divider)]
        if (number + 1 != divider_line or not header or len(header) != len(marks)
                or not all(re.fullmatch(r":?-+:?", mark) for mark in marks)):
            cursor += 1
            continue
        start = cursor = cursor + 1
        previous = divider_line
        while (cursor < len(visible) and visible[cursor][0] == previous + 1
               and _cells(visible[cursor][1]) and not _HEADING.fullmatch(visible[cursor][1])):
            previous = visible[cursor][0]
            cursor += 1
        yield number, header, visible[start:cursor]


@dataclass(frozen=True)
class _Found:
    """An owner item on 개요.md, its display text, and its name span."""
    item: PageItem
    text: str
    span: tuple[int, int]
    valid: bool = True
    offset: int = 0


def _find_items(
    visible: _Lines,
    tables: _Tables | None = None,
    *,
    feature_ids: Mapping[int, str] | None = None,
) -> Iterator[_Found]:
    """Owner items in Outline order: feature rows, decisions, situations and scope cells."""
    all_tables = list(_read_rows(visible)) if tables is None else tables
    found = [
        *_feature_table_items(visible, all_tables, feature_ids=feature_ids or {}),
        *_chapter_items(visible),
        *_scope_items(visible, all_tables),
    ]
    yield from sorted(found, key=lambda f: (f.item.line, f.offset))


def _feature_table_items(
    visible: _Lines,
    tables: _Tables,
    *,
    feature_ids: Mapping[int, str],
) -> Iterator[_Found]:
    headings = [(n, m[2] if m[1] == "##" else "") for n, line in visible
                if (m := _HEADING.fullmatch(line)) and len(m[1]) <= 2]
    for number, header, rows in tables:
        if next((title for n, title in reversed(headings) if n < number), "") != FEATURE:
            continue
        if tuple(header) != spec_layout.OUTLINE_FEATURE_HEADER:
            continue
        for n, row in rows:
            cells = _cells(row)
            if not cells:
                continue
            cell = row[slice(*cells[0])].strip()
            name = _plain(cell)
            num_match = re.match(rf"({_NUMBER})\.\s+", name)
            fnum = int(num_match[1]) if num_match else 0
            fid = feature_ids.get(fnum, "")
            key = fid or (f"feature-{fnum}" if fnum else name)
            yield _Found(
                PageItem(key, FEATURE, name, fid, spec_layout.OUTLINE_PATH, n, 0),
                row, cells[0], bool(name), cells[0][0],
            )


def _chapter_items(visible: _Lines) -> Iterator[_Found]:
    chapter, block, indent = 0, "", None
    for n, line in visible:
        if heading := _HEADING.fullmatch(line):
            level, title = len(heading[1]), heading[2]
            if level <= 2:
                m = _CHAPTER_H2.fullmatch(title) if level == 2 else None
                chapter, block = (int(m[1]) if m else 0), ""
            elif level == 3 and chapter:
                block, indent = title, None
                if match := _DECISION_HEADING.match(title):
                    span = (heading.start(2) + match.end(), heading.end(2))
                    name = _plain(line[slice(*span)])
                    yield _Found(PageItem(name, DECISION, name, "", spec_layout.OUTLINE_PATH, n, chapter), line, span)
        elif not chapter:
            continue
        elif block == SITUATION and (match := _SITUATION.match(line)):
            indent = len(match[1]) if indent is None else indent
            if len(match[1]) <= indent:  # A deeper list belongs to its situation.
                name = _plain(match[2] or "").rstrip(" ,.:")
                yield _Found(
                    PageItem(name, SITUATION, name, "", spec_layout.OUTLINE_PATH, n, chapter),
                    line, match.span(2) if match[2] else (0, 0),
                )


def _scope_items(visible: _Lines, tables: _Tables) -> Iterator[_Found]:
    headings = [(n, m[2] if m[1] == "##" else "") for n, line in visible
                if (m := _HEADING.fullmatch(line)) and len(m[1]) <= 2]
    for number, header, rows in tables:
        if next((title for n, title in reversed(headings) if n < number), "") != SCOPE:
            continue
        for n, row in rows:
            cells = _cells(row)
            for column, (start, end) in zip(header, cells):
                if column in SCOPE_COLUMNS and (cell := row[start:end].strip()):
                    name = _plain(cell)
                    text = f"{column}: {cell}"
                    yield _Found(
                        PageItem(name, column, name, "", spec_layout.OUTLINE_PATH, n, 0),
                        text, (len(text) - len(cell), len(text)), len(cells) <= len(header), start,
                    )


def _visible(lines: list[str], *, fences: list[tuple[int, int, str]] | None = None) -> tuple[_Lines, bool]:
    from productforge.specs import _markdown

    markers = []
    for line in lines:
        fence = _FENCE.fullmatch(line)
        markers.append(fence[1] + fence[2] if fence and (fence[1][0] == "~" or "`" not in fence[2]) else "")
    visible, unclosed = _markdown(markers, fences=fences)
    return [(n, lines[n - 1]) for n, _ in visible], unclosed


def _body_visible(path: str, text: str) -> tuple[list[str], _Lines, bool, int]:
    """Return (all_file_lines, visible body (1-based file line, text), unclosed, body_start_line)."""
    raw = text.replace("\r\n", "\n")
    all_lines = raw.split("\n")
    body = raw
    offset = 0
    if raw.startswith("---\n"):
        try:
            _, body, start = spec_layout.split_front_matter(f"spec/{path}", raw)
            offset = start - 1
        except ValueError:
            pass
    vis_body, unclosed = _visible(body.split("\n"))
    return all_lines, [(n + offset, line) for n, line in vis_body], unclosed, offset + 1


def page_items(files: Files, *, markdown: tuple[_Lines, _Tables] | None = None) -> list[PageItem]:
    """List the judged Outline items in page order."""
    feature_ids: dict[int, str] = {}
    try:
        layout = spec_layout.parse(files)
        feature_ids = {f.number: f.id for f in layout.features}
    except ValueError:
        pass
    if markdown is None:
        raw = files.get(spec_layout.OUTLINE_PATH, b"")
        if not raw:
            return []
        try:
            _, visible, _, _ = _body_visible(spec_layout.OUTLINE_PATH, raw.decode("utf-8"))
        except UnicodeDecodeError:
            return []
        tables = None
    else:
        visible, tables = markdown
    return [found.item for found in _find_items(visible, tables, feature_ids=feature_ids)]


def _blocks(visible: _Lines, table_rows: set[int]) -> Iterator[_Lines]:
    """Visible paragraphs, list items and table rows (not whole sections)."""
    blocks: list[_Lines] = []
    items: list[tuple[int, _Lines]] = []
    paragraph: _Lines = []
    previous = 0
    for n, line in visible:
        if n != previous + 1 or not line.strip():
            paragraph = []
        previous = n
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        marker = _LIST.match(line)
        while items and indent < items[-1][0] and (marker or not paragraph):
            items.pop()
        is_row = n in table_rows or line.lstrip().startswith("|")
        if marker or _HEADING.fullmatch(line) or is_row:
            paragraph = block = [(n, line)]
            blocks.append(block)
            if marker:
                items.append((marker.end(), block))
            else:
                paragraph = []
                if not is_row:
                    items.clear()
        elif items:
            items[-1][1].append((n, line))
        else:
            if not paragraph:
                paragraph = []
                blocks.append(paragraph)
            paragraph.append((n, line))
    yield from blocks


def _text(lines: _Lines) -> str:
    return "\n".join(text for _, text in lines).strip("\n") + "\n"


def _decode(data: bytes) -> str:
    return data.decode("utf-8").replace("\r\n", "\n")


def markdown_spans(lines: list[str]) -> dict[str, tuple[int, int]]:
    """Resolve each heading anchor to its half-open 0-based line range, including subheadings."""
    raw_lines = [line.rstrip("\r\n") for line in lines]
    offset = 0
    body_lines = raw_lines
    if raw_lines and raw_lines[0] == "---" and "---" in raw_lines[1:]:
        end_fm = raw_lines.index("---", 1)
        offset = end_fm + 1
        body_lines = raw_lines[offset:]
    visible, _ = _visible(body_lines)
    sections: dict[str, tuple[int, int]] = {}
    headings = [
        (n + offset, len(m[1]), _slug(m[2]))
        for n, line in visible
        if (m := _HEADING.fullmatch(line))
    ]
    for idx, (start, level, slug) in enumerate(headings):
        end = next((n for n, other, _ in headings[idx + 1:] if other <= level), len(raw_lines) + 1)
        anchor = slug
        suffix = 0
        while anchor in sections:
            suffix += 1
            anchor = f"{slug}-{suffix}"
        sections[anchor] = start - 1, end - 1
    return sections


def markdown_sections(text: str) -> dict[str, bytes]:
    lines = text.splitlines(keepends=True)
    return {anchor: "".join(lines[start:end]).encode() for anchor, (start, end) in markdown_spans(lines).items()}


def req_core_text(text: str) -> str:
    """Return the requirement text above `## 세부` (without YAML front matter)."""
    raw = text.replace("\r\n", "\n")
    body = raw
    if raw.startswith("---\n"):
        try:
            _, body, _ = spec_layout.split_front_matter("req", raw)
        except ValueError:
            pass
    lines = body.split("\n")
    visible, _ = _visible(lines)
    for n, line in visible:
        if _DETAIL_H2.fullmatch(line.rstrip()):
            return "\n".join(lines[:n - 1]).strip() + "\n"
    return body.strip() + "\n"


def external_pointers(files: Files) -> set[str]:
    """Second-cell pointers in X rows of 외부-규칙.md, using the same Markdown grammar as check."""
    raw = files.get(spec_layout.EXTERNAL_PATH, b"")
    if not raw:
        return set()
    try:
        _, visible, _, _ = _body_visible(spec_layout.EXTERNAL_PATH, raw.decode("utf-8"))
    except UnicodeDecodeError:
        return set()
    return {pointer for _, _, pointer in _external_rows(visible) if pointer}


def _external_rows(visible: _Lines) -> Iterator[tuple[int, str, str]]:
    for _, _, rows in _read_rows(visible):
        for n, row in rows:
            cells = [_plain(row[a:b]) for a, b in _cells(row)]
            if cells:
                cells[0] = re.sub(r'\s+<a name="x-[1-9][0-9]*"></a>$', '', cells[0])
            if cells and _X.fullmatch(cells[0]):
                yield n, cells[0], cells[1] if len(cells) > 1 else ""


def _external_delegations(files: Files) -> dict[str, list[str]]:
    raw = files.get(spec_layout.EXTERNAL_PATH, b"")
    if not raw:
        return {}
    try:
        _, visible, _, _ = _body_visible(spec_layout.EXTERNAL_PATH, raw.decode("utf-8"))
    except UnicodeDecodeError:
        return {}
    delegations: dict[str, list[str]] = {}
    for _, line in visible:
        if match := re.match(r"\s*위임:\s*([a-z][a-z0-9-]*)", line):
            delegations.setdefault(match[1], []).append(line)
    return delegations


def _analyse(
    files: Files,
    story_files: Files,
    contracts: Files,
    *,
    sliced: bool = False,
    contract_names: Iterable[str] = (),
) -> tuple[Graph, list[Problem], list[Note]]:
    from productforge import terms as project_terms
    from productforge.specs import _DEFINITION, _MALFORMED_REQ, _REQ as strict_req

    problems: list[Problem] = []
    notes: list[Note] = []
    nodes: dict[str, Node] = {}
    content: dict[str, _Content] = {}
    documents: dict[str, _Lines] = {}
    landings: dict[str, str | None] = {}
    anchors: dict[tuple[str, str], str | None] = {}
    pointers: dict[str, str] = {}
    reqs: dict[str, int] = {}
    known = set(contract_names)

    layout: spec_layout.SpecLayout | None = None
    try:
        layout = spec_layout.parse(files)
        known.update(layout.by_id)
    except ValueError:
        layout = None

    chapters: dict[int, spec_layout.OutlineChapter] = {}
    if spec_layout.OUTLINE_PATH in files:
        try:
            chapters = spec_layout.parse_outline_chapters(files[spec_layout.OUTLINE_PATH].decode("utf-8"))
        except UnicodeDecodeError:
            chapters = {}

    delegations = _external_delegations(files)

    def add(id: str, kind: str, path: str, line: int, title: str, *, feature: str = "") -> str:
        if id in nodes:
            problems.append(Problem("a", id, path, line, f"duplicate {id}. Give this node a unique ID."))
            return ""
        nodes[id] = Node(id, kind, feature, path, line, title, "", frozenset())
        content[id] = _Content()
        return id

    def fid_for(path: str, parsed: spec_layout.ParsedPath | None) -> str:
        if layout is not None:
            if fid := layout.feature_of_path(path):
                return fid
            if parsed and parsed.feature_number is not None and parsed.feature_number in layout.by_number:
                return layout.by_number[parsed.feature_number].id
        return ""

    # Register one node per file (and one node per X-<n> row in 외부-규칙.md).
    for path, data in sorted(files.items()):
        if not path.endswith(".md"):
            continue
        try:
            text = _decode(data)
        except UnicodeDecodeError as error:
            line = data.count(b"\n", 0, error.start) + 1
            problems.append(Problem("a", "", path, line, "Save this document as UTF-8."))
            continue
        all_lines, visible, unclosed, body_start = _body_visible(path, text)
        documents[path] = visible
        if unclosed:
            problems.append(Problem("a", "", path, len(all_lines), "unclosed code fence; close it before the end of the file."))

        parsed = spec_layout.classify(path)
        fid = fid_for(path, parsed)
        if fid:
            known.add(fid)
        h1_tuple = spec_layout.body_h1("\n".join(all_lines[body_start - 1:]), body_start)
        h1_line, h1_text = h1_tuple if h1_tuple else (body_start, path)

        if path == spec_layout.OUTLINE_PATH:
            nid = add(spec_layout.OUTLINE_PATH, "outline", path, h1_line, h1_text)
        elif path == spec_layout.TERMS_PATH:
            nid = add(spec_layout.TERMS_PATH, "terms", path, h1_line, h1_text)
        elif path == spec_layout.EXTERNAL_PATH:
            nid = add(spec_layout.EXTERNAL_PATH, "external_doc", path, h1_line, h1_text)
        elif parsed is not None and parsed.kind == "feature":
            nid = add(f"feature:{fid}" if fid else path, "feature", path, h1_line, h1_text, feature=fid)
        elif parsed is not None and parsed.kind == "req":
            req_m = _REQ_H1.fullmatch(h1_text)
            rid = req_m[1] if req_m else (parsed.req_id or path)
            title = req_m[3] if req_m else h1_text
            if not req_m or not strict_req.fullmatch(all_lines[h1_line - 1]):
                problems.append(Problem("a", "", path, h1_line, "malformed REQ heading; use '# REQ-<n>: <title>'"))
            elif parsed.req_id and req_m[1] != parsed.req_id:
                problems.append(Problem("a", "", path, h1_line, f"{req_m[1]} does not match filename {parsed.req_id}"))
            nid = add(rid, "req", path, h1_line, title, feature=fid)
            if nid:
                reqs[nid] = int(req_m[2]) if req_m else (parsed.req_number or 0)
                anchors[path, rid.lower()] = nid
                if len(data) > spec_layout.SOFT_REQ_LIMIT_BYTES:
                    kb = len(data) / 1024
                    notes.append(Note(
                        "size", nid, path, 1,
                        f"{nid} is {kb:.1f} KB (over 30 KB); consider splitting at the next Outline adjustment.",
                    ))
        elif parsed is not None and parsed.kind == "rule":
            rule_m = _RULE_H1.fullmatch(h1_text)
            gid = rule_m[1] if rule_m else (parsed.rule_id or path)
            title = rule_m[4] if rule_m else h1_text
            if not rule_m:
                problems.append(Problem("a", "", path, h1_line, "malformed 기준 heading; use '# 기준-<n>-<nn>: <title>'"))
            elif parsed.rule_id and rule_m[1] != parsed.rule_id:
                problems.append(Problem("a", "", path, h1_line, f"{rule_m[1]} does not match filename {parsed.rule_id}"))
            nid = add(gid, "rule", path, h1_line, title, feature=fid)
            if nid:
                anchors[path, gid.lower()] = nid
        else:
            # Unclassified paths are already rejected by layout_failures; register a fallback node so link checks finish.
            nid = add(path, "section", path, h1_line, h1_text, feature=fid)

        landings[path] = nid or None
        hidden: set[int] = set()
        if path == spec_layout.EXTERNAL_PATH:
            for n, xid, pointer in _external_rows(visible):
                row = all_lines[n - 1]
                cells = _cells(row)
                start, end = cells[2] if len(cells) > 2 else (0, 0)
                xtitle = _plain(row[start:end])
                xnode = add(xid, "external", path, n, xtitle or xid)
                if xnode:
                    pointers[xnode] = pointer
                    content[xnode].lines.append((n, row))
                    anchors[path, xid.lower()] = xnode
                hidden.add(n)

        if nid:
            for n, line in enumerate(all_lines[body_start - 1:], body_start):
                if n not in hidden:
                    content[nid].lines.append((n, line))

        # Index every heading anchor in the file for strict #anchor validation.
        slugs: set[str] = set()
        for n, line in visible:
            if m := _HEADING.fullmatch(line):
                slug = _slug(m[2])
                physical = slug
                suffix = 0
                while physical in slugs:
                    suffix += 1
                    physical = f"{slug}-{suffix}"
                slugs.add(physical)
                anchors[path, physical] = nid or None
            if _MALFORMED_REQ.match(line) and not (parsed and parsed.kind == "req" and n == h1_line and strict_req.fullmatch(line)):
                problems.append(Problem("a", "", path, n, "malformed REQ heading; use '# REQ-<n>: <title>'"))

    # A superseded story is still a link target but is not a feature input.
    known_stories = records.Records(story_files).stories
    for story in known_stories.values():
        path, id = story.path, story.id
        landings[path] = None
        if story.valid and add(id, "story", path, 1, story.title):
            content[id].lines = list(enumerate(story.authored.splitlines(), 1))
            landings[path] = id
        for heading in story.sections:
            anchors[path, _slug(heading)] = landings[path]

    visible_numbers = {path: {n for n, _ in lines} for path, lines in documents.items()}
    table_rows = {path: {n for start, _, rows in _read_rows(lines)
                         for n in (start, start + 1, *(n for n, _ in rows))}
                  for path, lines in documents.items()}

    # Code-name namespace: 용어.md `코드` column + 기준 `코드 이름:` lines.
    code_owners: dict[str, str] = {}
    rule_code_owners: dict[str, set[str]] = defaultdict(set)

    def problem(rule: str, node: Node, message: str, line: int | None = None) -> None:
        problems.append(Problem(rule, node.id, node.path, line or node.line, message))

    def visible_lines(node: Node) -> _Lines:
        return [(n, line) for n, line in content[node.id].lines if n in visible_numbers[node.path]]

    if spec_layout.TERMS_PATH in files:
        try:
            terms_text = files[spec_layout.TERMS_PATH].decode("utf-8")
            for name, line_no in project_terms.code_names(terms_text).items():
                code_owners[name] = spec_layout.TERMS_PATH
        except UnicodeDecodeError:
            pass

    for node in nodes.values():
        if node.kind != "rule":
            continue
        claims: dict[str, int] = {}
        for n, line in visible_lines(node):
            if line.lstrip().startswith("코드 이름:"):
                value = line.split(":", 1)[1]
                for alias, _ in _code(value):
                    if alias:
                        claims.setdefault(alias, n)
        for name, n in sorted(claims.items()):
            first = code_owners.setdefault(name, node.id)
            if first != node.id:
                problem("c", node, f"Give code name {name!r} one definition by removing the duplicate claim from {node.id} or {first}.", n)
            rule_code_owners[name].add(node.id)

    def destination(source: Node, target: str, line: int) -> tuple[str, ...] | None:
        if re.match(r"(?i)(https?|mailto):|//", target):
            return ()
        raw, mark, fragment = target.partition("#")
        if raw.startswith("/") or re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", raw):
            problem("a", source, f"link must be relative and stay inside spec/: {target}", line)
            return None
        if raw:
            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(f"spec/{source.path}"), unquote(raw)))
            if resolved.startswith("spec/"):
                resolved = resolved.removeprefix("spec/")
                exists = resolved in files
            elif resolved.startswith(f"{records.DIRECTORY}/"):
                exists = resolved in landings
            else:
                problem("a", source, f"link leaves spec/: {target}. Point it to an existing file or heading.", line)
                return None
        else:
            resolved, exists = source.path, bool(mark)
        if not exists or (mark and (resolved, unquote(fragment)) not in anchors):
            problem("a", source, f"broken link: {target}. Point it to an existing file or heading.", line)
            return None
        if source.kind == "outline":
            parsed_dest = spec_layout.classify(resolved)
            if parsed_dest is not None and parsed_dest.kind in ("req", "rule"):
                problem("a", source, f"개요.md must not link to a requirement or 기준: {target}", line)
                return None
        target_id = anchors[resolved, unquote(fragment)] if mark else landings.get(resolved)
        return (target_id,) if target_id else ()

    req_chapters: dict[str, tuple[int, ...]] = {}
    chapter_users: dict[int, set[str]] = defaultdict(set)
    code_by_name: dict[str, dict[str, Node]] = defaultdict(dict)

    # Resolve every block for structural checks and neighbour excerpts.
    for id, node in nodes.items():
        record = content[id]
        if node.kind == "story":
            nodes[id] = replace(node, text=_text(record.lines))
            continue
        links: set[str] = set()
        has_ground = False
        cited_chapters: list[int] = []
        external_target = False

        if id in reqs and layout is not None:
            feat = layout.by_id.get(node.feature)
            if not feat or not feat.band[0] <= reqs[id] <= feat.band[1]:
                message = (f"{id} is outside the band REQ-{feat.band[0]}..REQ-{feat.band[1]}" if feat
                           else f"{id} is outside the listed features")
                problem("a", node, f"{message}. Place it inside its feature's reqs band.")

        if node.kind == "external":
            pointer = pointers[id]
            if not re.fullmatch(r"[a-z][a-z0-9-]*/.*", pointer) or pointer not in contracts:
                problem("f", node, f"Give {id} a resolvable pinned contract-id/pointer in the second cell.")
            else:
                record.pinned = contracts[pointer]
                contract_id = pointer.partition("/")[0]
                if contract_id in delegations:
                    record.delegation = ("\n".join(delegations[contract_id]) + "\n").encode("utf-8")
                try:
                    _decode(record.pinned)
                except UnicodeDecodeError:
                    problem("a", node, f"Supply the resolved contract text for {id} as UTF-8.")

        for block in _blocks(visible_lines(node), table_rows[node.path]):
            block_refs: list[_Ref] = []
            tokens: list[tuple[int, str]] = []
            for n, line in block:
                if definition := _DEFINITION.fullmatch(line):
                    destination(node, definition[1].strip("<>"), n)
                inline = list(_links(line))
                for start, end, target, label in inline:
                    if targets := destination(node, target, n):
                        block_refs.append(_Ref(n, start, end, targets, label))
                        if node.kind == "external" and any(
                            nodes[t].path in files and nodes[t].path != spec_layout.EXTERNAL_PATH for t in targets
                        ):
                            external_target = True
                labels_only = _mask(line, ((start + len(label) + 2 + (line[start] == "!"), end)
                                           for start, end, _, label in inline))
                codes = list(_code(labels_only))
                masked = _mask(line, [*(span for _, span in codes),
                                      *((start, end) for start, end, _, _ in inline)])

                if node.kind == "req" and (ground := re.fullmatch(r"\s*근거:\s*(.*?)\s*", line)):
                    has_ground = True
                    raw_tokens = [tok.strip() for tok in ground[1].split(",") if tok.strip()]
                    if not raw_tokens:
                        problem("b", node, "List at least one '개요 <n>장' or decision number on this 근거: line.", n)
                    for tok in raw_tokens:
                        if ch_m := _GROUND_CHAPTER.fullmatch(tok):
                            cnum = int(ch_m[1])
                            if cnum not in chapters:
                                problem("b", node, f"Unknown chapter {tok!r} on 근거: line.", n)
                            else:
                                if cnum not in cited_chapters:
                                    cited_chapters.append(cnum)
                                chapter_users[cnum].add(id)
                        elif _STORY.fullmatch(tok):
                            if tok not in known_stories:
                                problem("a", node, f"Unknown story: {tok}. Cite an existing decision story.", n)
                            elif tok in nodes:
                                links.add(tok)
                        else:
                            problem("b", node, f"Invalid 근거: reference {tok!r}; use '개요 <n>장' or an existing decision number.", n)
                    continue

                for match in _STORY.finditer(masked):
                    target = match[0]
                    if target not in known_stories:
                        problem("a", node, f"Unknown story: {target}. Cite an existing decision story.", n)
                    elif target in nodes:
                        block_refs.append(_Ref(n, match.start(), match.end(), (target,)))

                if not (node.kind == "rule" and line.lstrip().startswith("코드 이름:")):
                    tokens.extend((n, token) for token, _ in codes)

            block_links = frozenset(t for ref in block_refs for t in ref.targets)
            links.update(block_links)
            record.refs.extend(block_refs)
            if block_links:
                record.excerpts.append((block_links, _text(block)))
            for n, token in sorted(set(tokens)):
                if token in rule_code_owners:
                    owners = rule_code_owners[token]
                    if len(owners) == 1 and id not in owners and not owners & block_links:
                        owner, = owners
                        problem("d", node, f"Link to {owner} beside the use of {token!r} in this item, row or paragraph.", n)
                elif (node.feature and node.kind == "req"
                      and token not in code_owners and token not in known
                      and token not in {"true", "false", "null"}
                      and _IDENTIFIER.fullmatch(token)):
                    code_by_name[token].setdefault(node.feature, replace(node, line=n))

        if node.kind == "req":
            req_chapters[id] = tuple(cited_chapters)
            record.chapters = tuple(cited_chapters)
            if not has_ground:
                problem("b", node, "Write `근거: 개요 <n>장` (and any decision numbers) on its own plain line.")
        if node.kind == "external" and not external_target:
            problem("f", node, f"Link {id} to the specification node that acts on the external rule.")

        text_out = _text(record.lines)
        if record.pinned is not None:
            text_out += "\n" + record.pinned.decode("utf-8", errors="replace")
        nodes[id] = replace(node, text=text_out, links=frozenset(links))

    # Outline chapter coverage: every chapter must be cited by at least one requirement (when requirements exist).
    has_reqs = any(node.kind == "req" for node in nodes.values())
    untouched_nums = (
        {feat.number for feat in layout.features if feat.authority == "target" and not feat.req_files}
        if layout is not None and sliced else set()
    )
    if has_reqs and chapters:
        for cnum, chapter in sorted(chapters.items()):
            if chapter_users.get(cnum):
                continue
            if sliced and chapter.features_mentioned and chapter.features_mentioned <= untouched_nums:
                notes.append(Note("b", spec_layout.OUTLINE_PATH, spec_layout.OUTLINE_PATH, chapter.line,
                                  f"Outline {cnum}장 has no citing requirement (untouched target features only)."))
            else:
                problems.append(Problem("chapter-coverage", spec_layout.OUTLINE_PATH, spec_layout.OUTLINE_PATH, chapter.line,
                                        f"Outline {cnum}장 is not cited by any requirement's 근거: line."))

    for token, uses in sorted(code_by_name.items()):
        if len(uses) > 1:
            for node in uses.values():
                problems.append(Problem("e", node.id, node.path, node.line, undefined_name(token), token))

    incoming: dict[str, list[str]] = defaultdict(list)
    for id, node in sorted(nodes.items()):
        for target in node.links:
            incoming[target].append(id)

    for id, node in nodes.items():
        if node.kind == "rule":
            users = [nodes[user] for user in incoming[id] if nodes[user].kind == "req"]
            if len(users) < 2:
                notes.append(Note("c", id, node.path, node.line,
                                  "Keep this 기준 in its requirement unless at least two requirements use it."))

    items = tuple(page_items(files))
    graph = Graph(
        dict(sorted(nodes.items())),
        dict(sorted(files.items())),
        content,
        items,
        {id: tuple(users) for id, users in sorted(incoming.items())},
        frozenset(code_owners),
        anchors,
        pointers,
        layout,
        req_chapters,
        chapters,
        known_stories,
    )
    order = lambda finding: (finding.path, finding.line, finding.rule, finding.node, finding.message)
    return graph, sorted(problems, key=order), sorted(notes, key=order)


def undefined_name(name: str) -> str:
    return (f"Define {name!r} once as a 기준 `코드 이름:` and link its uses in each feature, "
            "or drop the backticks if it is an ordinary word or tool name.")


def feature_links(graph: Graph) -> dict[str, list[str]]:
    """Map each feature to the other features whose nodes it links."""
    links: dict[str, set[str]] = defaultdict(set)
    for node in graph.nodes.values():
        if node.feature:
            links[node.feature].update(
                other.feature for id in node.links
                if (other := graph.nodes.get(id)) and other.feature not in ("", node.feature)
            )
    return {fid: sorted(users) for fid, users in sorted(links.items()) if users}


def build(files: Files, *, story_files: Files = {}, contracts: Files = {}) -> Graph:
    return _analyse(files, story_files, contracts)[0]


def check(files: Files, *, sliced: bool = False, contract_names: Iterable[str] = (),
          story_files: Files = {}, contracts: Files = {}) -> tuple[list[Problem], list[Note]]:
    return _analyse(files, story_files, contracts, sliced=sliced, contract_names=contract_names)[1:]


def _comparison(graph: Graph, id: str, targets: Mapping[str, str]) -> tuple:
    record = graph._content[id]
    refs: dict[int, list[_Ref]] = defaultdict(list)
    for ref in record.refs:
        refs[ref.line].append(ref)
    result = []
    node = graph.nodes[id]
    for n, line in record.lines:
        edits = refs[n]
        last = 0
        parts = []
        for ref in sorted(edits, key=lambda r: (r.start, -r.end)):
            if ref.start >= last:
                titles = {name for t in ref.targets if t in graph.nodes
                          for name in (graph.nodes[t].title, f"{t}: {graph.nodes[t].title}")}
                label = "" if node.kind != "outline" and ref.label in titles else ref.label  # a renamed title is no edit
                parts.extend((line[last:ref.start], label, tuple(targets.get(t, t) for t in ref.targets)))
                last = ref.end
        result.append((*parts, line[last:]))
    while result and result[-1] == ("",):
        result.pop()
    return node.kind, node.feature, record.chapters, result, record.pinned, record.delegation


def _authored(node: Node) -> str:
    return records.authored_spec(node.path, node.text.encode("utf-8")).decode("utf-8")


def changed(base: Graph, head: Graph) -> dict[str, str]:
    """Nodes whose authored text or pinned contract differs; the decision list that code writes into a feature is no edit."""
    changes: dict[str, str] = {}
    for id in sorted(base.nodes.keys() | head.nodes.keys()):
        if id not in head.nodes:
            changes[id] = "deleted"
        elif id not in base.nodes:
            changes[id] = "added"
        elif base.nodes[id].path != head.nodes[id].path:
            changes[id] = "changed"
        elif _comparison(base, id, {}) != _comparison(head, id, {}):
            if head.nodes[id].kind == "feature" and _authored(base.nodes[id]) == _authored(head.nodes[id]):
                continue
            changes[id] = "changed"
    return changes


def neighbours(base: Graph, head: Graph, ids: Iterable[str]) -> list[str]:
    selected = set(ids)
    adjacent: set[str] = set()
    for graph in (base, head):
        for id in selected:
            if id in graph.nodes:
                adjacent.update(graph.nodes[id].links)
                adjacent.update(graph.users(id))
    return sorted(adjacent - selected)


def outline(graph: Graph) -> str:
    outline_raw = graph._files.get(spec_layout.OUTLINE_PATH, b"").decode("utf-8", errors="replace").replace("\r\n", "\n")
    if outline_raw.startswith("---\n"):
        try:
            _, outline_raw, _ = spec_layout.split_front_matter(spec_layout.OUTLINE_PATH, outline_raw)
        except ValueError:
            pass
    lines = [outline_raw.strip(), "", "## 요구사항"]
    for id, node in sorted(graph.nodes.items(), key=lambda item: (item[1].path, item[1].line)):
        if node.kind == "req":
            lines.append(f"- {id}: {node.title}")
    lines += ["", "## 기준"]
    lines.extend(f"- {id}: {node.title}" for id, node in sorted(graph.nodes.items()) if node.kind == "rule")
    external = [f"- {id}: {pointer}" for id, pointer in sorted(graph.pointers.items())]
    if external:
        lines += ["", "## 외부 규칙", *external]
    return "\n".join(lines).strip() + "\n"


def node_document(node: Node) -> tuple[str, str]:
    """A short file name and the text of a staged node; the first line identifies it."""
    name = node.id.replace("/", "-").replace(":", "-")
    if not re.fullmatch(r"[A-Za-z0-9가-힣._-]{1,80}", name):
        name = f"{node.kind}-{hashlib.sha256(node.id.encode()).hexdigest()[:12]}"
    path = node.path if node.kind == "story" else f"spec/{node.path}"
    return f"{name}.md", f"<!-- {node.id} — {path}:{node.line} -->\n\n{node.text}"


def bundle(base: Graph | None, head: Graph, ids: Iterable[str], *, max_chars: int) -> list[Bundle]:
    old = base or Graph({}, {}, {}, (), {})
    selected = set(ids) & (old.nodes.keys() | head.nodes.keys())
    summary = outline(head)

    def stage(group_ids: set[str]) -> Bundle:
        features = tuple(sorted({(head.nodes.get(id) or old.nodes[id]).feature for id in group_ids} - {""}))
        files = {"outline.md": summary}
        index: dict[str, list[str]] = defaultdict(list)

        def add_file(folder: str, node: Node) -> None:
            name, text = node_document(node)
            path = f"{folder}/{name}"
            files[path] = text
            index[node.id].append(path)

        nbrs = neighbours(old, head, group_ids)
        context = []
        for id in nbrs:
            node = head.nodes.get(id) or old.nodes[id]
            context.append(f"## {id}: {node.title} ({node.path}:{node.line})\n")
            excerpts = set()
            for graph, side in ((head, "Current"), (old, "Before")):
                if id in graph.nodes:
                    for targets, text in graph._content[id].excerpts:
                        if targets & group_ids and text not in excerpts:
                            excerpts.add(text)
                            context.append(f"{side}:\n\n{text}")
        if context:
            files["neighbours.md"] = "\n".join(context)
        edits = []
        for id in sorted(group_ids):
            if id not in head.nodes:
                add_file("before", old.nodes[id])
                continue
            add_file("changed", head.nodes[id])
            if id in old.nodes:
                edits.extend(difflib.unified_diff(_authored(old.nodes[id]).splitlines(), _authored(head.nodes[id]).splitlines(),
                                                  f"{id} (before)", id, lineterm="", n=0))
        if edits:
            files["changes.diff"] = "\n".join(edits) + "\n"
        # Stage only linked neighbours and on-demand index; full node copies stay under nodes/.
        for id in sorted((head.nodes.keys() | old.nodes.keys()) - group_ids):
            add_file("nodes" if id in head.nodes else "before", head.nodes.get(id) or old.nodes[id])

        def rows(target_ids: Iterable[str]) -> str:
            return "".join("\t".join((id, *sorted(index[id]), ", ".join(neighbours(old, head, (id,))))) + "\n"
                           for id in sorted(target_ids))

        files["nodes.tsv"] = rows(group_ids | set(nbrs))
        chars = sum(len(text) for path, text in files.items() if not path.startswith("nodes/"))
        files["all-nodes.tsv"] = rows(index)
        return Bundle(features, files, chars, tuple(sorted(group_ids)))

    whole = stage(selected)
    if whole.chars <= max_chars:
        return [whole]
    groups: dict[str, set[str]] = defaultdict(set)
    for id in selected:
        groups[(head.nodes.get(id) or old.nodes[id]).feature].add(id)
    if len(groups) > 1:
        return [stage(group) for _, group in sorted(groups.items())]
    return [whole]


def feature_dependencies(
    graph: Graph,
    feature: str,
    *,
    req_ids: Iterable[str] | None = None,
) -> list[Node]:
    """Direct dependencies outside the feature; optionally restricted to specific REQs."""
    req_set = set(req_ids) if req_ids is not None else None
    own = [
        node for node in graph.nodes.values()
        if node.feature == feature and (
            req_set is None or node.id in req_set
        )
    ]
    if req_set is not None:
        # Include feature's own 기준 linked by the targeted REQs so their external links are seen too.
        own_rule_ids = {t for node in own for t in node.links if t in graph.nodes and graph.nodes[t].feature == feature and graph.nodes[t].kind == "rule"}
        own.extend(graph.nodes[rid] for rid in sorted(own_rule_ids))
    targets = {target for node in own for target in node.links}
    targets.update(user for node in own for user in graph.users(node.id) if graph.nodes[user].kind == "external")
    return [
        node for node in (graph.nodes[id] for id in sorted(targets))
        if node.feature != feature and node.kind in {"rule", "external", "story", "req"}
    ]


def stage_feature_dependency(graph: Graph, feature: str, node: Node, *, source_paths: Iterable[str] | None = None) -> tuple[str, str]:
    """Render one external dependency for a feature's ctx/nodes/, keeping foreign REQs compact."""
    name, full_doc = node_document(node)
    if node.kind != "req":
        return name, full_doc
    # For a foreign REQ, stage only the linked #anchor section(s) (merged without duplication)
    # or its core above `## 세부`.
    raw_target = graph._files.get(node.path, b"").decode("utf-8", errors="replace")
    spans = markdown_spans(raw_target.splitlines(keepends=True))
    selected_spans: list[tuple[int, int]] = []
    whole_link = False
    scan_paths = list(source_paths) if source_paths is not None else [
        n.path for n in graph.nodes.values() if n.feature == feature and n.path in graph._files
    ]
    for spath in scan_paths:
        raw_src = graph._files.get(spath, b"").decode("utf-8", errors="replace")
        for _, line in _body_visible(spath, raw_src)[1]:
            for _, _, target, _ in _links(line):
                raw_dest, mark, frag = target.partition("#")
                if not raw_dest:
                    continue
                resolved = posixpath.normpath(posixpath.join(posixpath.dirname(spath), unquote(raw_dest)))
                if resolved == node.path:
                    if mark:
                        anc = unquote(frag)
                        if anc in spans:
                            selected_spans.append(spans[anc])
                    else:
                        whole_link = True
    header = f"<!-- {node.id} — spec/{node.path}:{node.line} -->\n\n"
    if selected_spans:
        merged: list[tuple[int, int]] = []
        for start, end in sorted(selected_spans):
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        lines = raw_target.splitlines(keepends=True)
        chunks: list[str] = []
        if whole_link:
            core = req_core_text(raw_target).strip()
            if core:
                chunks.append(core)
        for start, end in merged:
            chunks.append("".join(lines[start:end]).strip())
        staged = header + "\n\n".join(chunks) + "\n"
        return (name, full_doc) if len(staged) >= len(full_doc) else (name, staged)
    return name, header + req_core_text(raw_target)


def feature_basis(graph: Graph, feature: str, stories: Iterable[str] = ()) -> bytes:
    """Hash everything a feature's pass rests on:
    1. Its own directory files (exact bytes, without the generated decision list)
    2. Directly linked 기준, external rules (+ pinned contract excerpts & 위임), and decision stories
    3. Terms rows whose preferred word, forbidden word or code name occurs in its own files
    4. Outline chapters cited by its requirements in `근거:`
    5. Its own row of the Outline `## 기능` table
    6. The `stories` its turns read (`Records.for_feature`)
    """
    from productforge import terms

    if graph.layout is not None and feature in graph.layout.by_id:
        feat = graph.layout.by_id[feature]
        prefix = feat.prefix
        row_bytes = feat.outline_row.encode("utf-8")
    else:
        prefix = ""
        row_bytes = b""
    own = [(path, records.authored_spec(path, data)) for path, data in sorted(graph._files.items())
           if (prefix and path.startswith(prefix)) or (not prefix and path in {
               n.path for n in graph.nodes.values() if n.feature == feature
           })]
    covered = sorted(set(stories))
    linked = [
        (node.id, (stage_feature_dependency(graph, feature, node)[1].partition("\n\n")[2] if node.kind == "req"
                   else _text(graph._content[node.id].lines)).encode("utf-8"),
         graph._content[node.id].pinned or b"", graph._content[node.id].delegation)
        for node in feature_dependencies(graph, feature) if node.id not in covered
    ]
    terms_bytes = terms.used_rows(graph._files.get(spec_layout.TERMS_PATH, b""), (data for _, data in own))
    cited_chapters = sorted({
        cnum
        for node in graph.nodes.values()
        if node.feature == feature and node.kind == "req"
        for cnum in graph.req_chapters.get(node.id, ())
    })
    chapter_blobs = [
        (cnum, graph.chapters[cnum].text.encode("utf-8"))
        for cnum in cited_chapters if cnum in graph.chapters
    ]
    parts = [b"spec-graph-feature-v3", b"stories", str(len(covered)).encode()]
    for sid in covered:
        parts.extend((sid.encode(), graph.stories[sid].digest.encode()))
    parts.extend((b"directory", str(len(own)).encode()))
    for path, data in own:
        parts.extend((path.encode("utf-8"), data))
    parts.extend((b"links", str(len(linked)).encode()))
    for id, text, pinned, delegation in linked:
        parts.extend((id.encode("utf-8"), text, pinned, delegation))
    parts.extend((b"terms", terms_bytes))
    parts.extend((b"chapters", str(len(chapter_blobs)).encode()))
    for cnum, blob in chapter_blobs:
        parts.extend((str(cnum).encode(), blob))
    parts.extend((b"feature_row", row_bytes))
    return b"".join(len(part).to_bytes(8, "big") + part for part in parts)
