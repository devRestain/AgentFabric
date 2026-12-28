"""The specification graph and its deterministic review inputs (no repository access)."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
import hashlib
import posixpath
import re
from urllib.parse import unquote

from productforge.specs import decision_status

Files = Mapping[str, bytes]


@dataclass(frozen=True)
class Node:
    id: str
    kind: str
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
    name: str = ""  # the shared identifier that no fact defines yet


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
    name_cell: tuple[int, int] | None = None
    table: str = ""
    chapter: str = ""


@dataclass(frozen=True)
class Graph:
    nodes: Mapping[str, Node]
    _files: Files
    _content: Mapping[str, _Content]
    _page: tuple[PageItem, ...]
    _incoming: Mapping[str, tuple[str, ...]]
    defined_names: frozenset[str] = frozenset()  # titles and aliases claimed by facts
    anchors: Mapping[tuple[str, str], str | None] = field(default_factory=dict)
    pointers: Mapping[str, str] = field(default_factory=dict)

    def users(self, id: str) -> list[str]:
        return list(self._incoming.get(id, ()))


_FEATURE_PATH = re.compile(r"features/([a-z][a-z0-9]*(?:-[a-z0-9]+)*)/")
_NUMBER = r"[1-9][0-9]*"
_REQ = re.compile(rf"(REQ-({_NUMBER})): (\S.*)")
_FACT = re.compile(rf"F-{_NUMBER}")
_FACT_NAME = re.compile(r"\*\*(\S.*?)\.\*\*\s+(\S.*)")
_X = re.compile(rf"X-{_NUMBER}")
_ADR = re.compile(rf"(?<![A-Za-z0-9_-])ADR-{_NUMBER}(?![A-Za-z0-9_-])")
_HEADING = re.compile(r" {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
_FENCE = re.compile(r"(?:[ \t]*>[ \t]?)*[ \t]*(`{3,}|~{3,})(.*)")
_LABEL = re.compile(r"!?\[((?:\\.|[^\[\]\\]|\[[^\[\]]*\])*)\]\(")
_LIST = re.compile(r"^( *)(?:[-+*]|\d{1,9}[.)])[ \t]+")
_IDENTIFIER = re.compile(r"[^\W\d][\w./:-]*\Z")
_ORDINAL = re.compile(r"\d{1,3}[.)](?:[ \t]+|$)")
FEATURE, DECISION, SITUATION = "기능", "소유자가 정하는 것", "문제가 생기면"
OVERVIEW, SCOPE, NAMES, READING = "한눈에 보기", "이번 버전의 범위", "다른 곳에서 만나는 이름", "더 읽을거리"
SCOPE_COLUMNS = ("이번에 만듭니다", "소유자가 승인하면 켭니다", "다음에 합니다", "하지 않습니다")
_DETAILS = re.compile(r" {0,3}자세한 내용:[ \t]*")
_DECISION_HEADING = re.compile(rf"{DECISION}(?:[ \t]*:[ \t]*|$)")
_SITUATION = re.compile(r"( {0,3})(?:[-+*]|\d{1,3}[.)])[ \t]+(?:\*\*(.+?)\*\*)?")


def _feature(path: str) -> str:
    match = _FEATURE_PATH.match(path)
    return match[1] if match else ""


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
    """Cell spans, keeping escapes and original offsets for links and renames."""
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
    """An owner item, its own text on the first line, and the name's span in that text."""
    item: PageItem
    text: str
    span: tuple[int, int]
    valid: bool = True
    offset: int = 0  # where text starts on the page line
    chapter: int = 0  # heading line of the chapter that explains a feature


def _find_items(visible: _Lines, tables: _Tables | None = None) -> Iterator[_Found]:
    """Owner items in page order; pf-spec-author defines the four forms."""
    found = [*_chapter_items(visible), *_scope_items(visible, tables)]
    yield from sorted(found, key=lambda f: (f.item.line, f.offset))


def _chapter_items(visible: _Lines) -> Iterator[_Found]:
    chapter, block, indent = 0, "", None
    for n, line in visible:
        if heading := _HEADING.fullmatch(line):
            level, title = len(heading[1]), heading[2]
            if level <= 2:
                chapter, block = n if level == 2 and title not in (OVERVIEW, SCOPE, NAMES, READING) else 0, ""
            elif level == 3 and chapter:
                block, indent = title, None
                if match := _DECISION_HEADING.match(title):
                    span = (heading.start(2) + match.end(), heading.end(2))
                    name = _plain(line[slice(*span)])
                    yield _Found(PageItem(name, DECISION, name, "", "index.md", n), line, span)
        elif not chapter:
            continue
        elif not block and (details := _DETAILS.match(line)):
            yield from _feature_items(n, line, details.end(), chapter)
        elif block == SITUATION and (match := _SITUATION.match(line)):
            indent = len(match[1]) if indent is None else indent
            if len(match[1]) <= indent:  # A deeper list belongs to its situation.
                name = _plain(match[2] or "").rstrip(" ,.:")
                yield _Found(PageItem(name, SITUATION, name, "", "index.md", n), line, match.span(2) if match[2] else (0, 0))


def _feature_items(n: int, line: str, start: int, chapter: int) -> Iterator[_Found]:
    """Comma-separated readable names; each is one overview link or, for existing behavior, plain text."""
    commas = [i for i, char in enumerate(_mask(line, ((a, b) for a, b, _, _ in _links(line)))) if char == "," and i >= start and not _escaped(line, i)]
    for left, right in zip([start, *(i + 1 for i in commas)], [*commas, len(line)]):
        text = line[left:right]
        left += len(text) - len(text.lstrip())
        text = text.strip()
        links = list(_links(text))
        paths = [posixpath.normpath(unquote(dest.partition("#")[0])) for _, _, dest, _ in links]
        feature = _feature(paths[0]) if paths else ""
        whole = not links or (len(links) == 1 and links[0][:2] == (0, len(text)) and feature != "")
        name = _plain(text)
        yield _Found(PageItem(feature or name, FEATURE, name, feature, "index.md", n), text, (0, len(text)),
                     bool(name) and whole, left, chapter)


def _scope_items(visible: _Lines, tables: _Tables | None) -> Iterator[_Found]:
    headings = [(n, m[2] if m[1] == "##" else "") for n, line in visible
                if (m := _HEADING.fullmatch(line)) and len(m[1]) <= 2]
    for number, header, rows in _read_rows(visible) if tables is None else tables:
        if next((title for n, title in reversed(headings) if n < number), "") != SCOPE:
            continue
        for n, row in rows:
            cells = _cells(row)
            for column, (start, end) in zip(header, cells):
                if column in SCOPE_COLUMNS and (cell := row[start:end].strip()):
                    name = _plain(cell)
                    text = f"{column}: {cell}"
                    yield _Found(PageItem(name, column, name, "", "index.md", n), text,
                                 (len(text) - len(cell), len(text)), len(cells) <= len(header), start)


def _visible(lines: list[str], *, fences: list[tuple[int, int, str]] | None = None) -> tuple[_Lines, bool]:
    from productforge.specs import _markdown

    # Keep locations and delegate matching fence lengths and closers to specs.
    # Indented examples and quoted fences also hide their contents from the graph.
    markers = []
    for line in lines:
        fence = _FENCE.fullmatch(line)
        markers.append(fence[1] + fence[2] if fence and (fence[1][0] == "~" or "`" not in fence[2]) else "")
    visible, unclosed = _markdown(markers, fences=fences)
    return [(n, lines[n - 1]) for n, _ in visible], unclosed


def page_unchanged(base: str, head: str, page_rows: Mapping[str, str]) -> bool:
    """Accept only exact link wrappers around the confirmed, previously unlinked feature names."""
    if not base or not head:
        return False
    before, after = base.splitlines(keepends=True), head.splitlines(keepends=True)
    if len(before) != len(after):
        return False
    edits = {n for n, (old, new) in enumerate(zip(before, after), 1) if old != new}
    if not edits:
        return True
    visible, _ = _visible(base.splitlines())
    unlinked = defaultdict(list)
    for found in _find_items(visible):
        if found.valid and found.item.table == FEATURE and not found.item.feature:
            unlinked[found.item.name].append(found)
    wraps = defaultdict(list)
    for fid, name in page_rows.items():
        if len(unlinked[name]) == 1:
            found = unlinked[name][0]
            link = f"[{found.text}](features/{fid}/index.md)"
            if link in after[found.item.line - 1]:
                wraps[found.item.line].append((found.offset, found.offset + len(found.text), link))
    for n, links in wraps.items():
        line = before[n - 1]
        for start, end, link in sorted(links, reverse=True):
            line = line[:start] + link + line[end:]
        if line == after[n - 1]:
            edits.discard(n)
    return not edits


def page_items(files: Files, *, markdown: tuple[_Lines, _Tables] | None = None) -> list[PageItem]:
    """List the judged owner items in page order, reusing Markdown tables if supplied."""
    if markdown is None:
        try:
            visible, _ = _visible(_decode(files.get("index.md", b"")).split("\n"))
        except UnicodeDecodeError:
            return []
        tables = None
    else:
        visible, tables = markdown
    return [found.item for found in _find_items(visible, tables)]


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
    """Resolve each heading anchor to its half-open line range, including subheadings."""
    visible, _ = _visible([line.rstrip("\r\n") for line in lines])
    sections: dict[str, tuple[int, int]] = {}
    headings = [(n, len(m[1]), _slug(m[2])) for n, line in visible if (m := _HEADING.fullmatch(line))]
    for idx, (start, level, slug) in enumerate(headings):
        end = next((n for n, other, _ in headings[idx + 1:] if other <= level), len(lines) + 1)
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


def external_pointers(files: Files) -> set[str]:
    """Second-cell pointers in X rows, using the same Markdown grammar as check."""
    try:
        visible, _ = _visible(_decode(files.get("external.md", b"")).split("\n"))
    except UnicodeDecodeError:
        return set()
    return {pointer for _, _, pointer in _external_rows(visible) if pointer}


def _external_rows(visible: _Lines) -> Iterator[tuple[int, str, str]]:
    for _, _, rows in _read_rows(visible):
        for n, row in rows:
            cells = [_plain(row[a:b]) for a, b in _cells(row)]
            if cells and _X.fullmatch(cells[0]):
                yield n, cells[0], cells[1] if len(cells) > 1 else ""


def _analyse(files: Files, adrs: Files, contracts: Files, *, sliced: bool = False,
             contract_names: Iterable[str] = (), detail_headings: bool = False) -> tuple[Graph, list[Problem], list[Note]]:
    # Lazy import: specs uses gate's record helpers; gate also consumes this graph.
    from productforge.specs import (_DEFINITION, _MALFORMED_REQ, _REQ as strict_req, _title, feature_of_spec_path,
                                   parse_feature_map_text, pointer_only_requirements)

    problems: list[Problem] = []
    notes: list[Note] = []
    nodes: dict[str, Node] = {}
    content: dict[str, _Content] = {}
    documents: dict[str, _Lines] = {}
    landings: dict[str, str | None] = {}
    anchors: dict[tuple[str, str], str | None] = {}
    page: list[PageItem] = []
    pointers: dict[str, str] = {}
    reqs: dict[str, int] = {}
    bands: dict[str, list[int]] = {}
    known = set(contract_names)

    def add(id: str, kind: str, path: str, line: int, title: str, *, feature: str = "") -> str:
        if id in nodes:
            problems.append(Problem("a", id, path, line, f"duplicate {id}. Give this node a unique ID."))
            return ""
        nodes[id] = Node(id, kind, feature or _feature(path), path, line, title, "", frozenset())
        content[id] = _Content()
        return id

    def read(path: str, data: bytes) -> list[str]:
        try:
            return _decode(data).split("\n")
        except UnicodeDecodeError as error:
            line = data.count(b"\n", 0, error.start) + 1
            problems.append(Problem("a", "", path, line, "Save this document as UTF-8."))
            return []

    def assign(lines: list[str], owners: dict[int, str], hidden: set[int]) -> None:
        owner = ""
        for n, line in enumerate(lines, 1):
            owner = owners.get(n, owner)
            if owner and n not in hidden:
                content[owner].lines.append((n, line))

    # Register every node and anchor before resolving links between documents.
    for path, data in sorted(files.items()):
        if not path.endswith(".md"):
            continue
        lines = read(path, data)
        visible, unclosed = _visible(lines)
        documents[path] = visible
        if unclosed:
            problems.append(Problem("a", "", path, len(lines), "unclosed code fence; close it before the end of the file."))
        if path == "map.md" and lines:
            try:
                parsed = parse_feature_map_text("\n".join(lines))
                bands = {item["id"]: item["band"] for item in parsed["features"]}
                known.update(bands)
            except ValueError:
                problems.append(Problem("a", "", path, 1, "Give each mapped feature a valid, disjoint REQ band in the feature map."))
        known.add(_feature(path))
        headings = {n: m for n, line in visible if (m := _HEADING.fullmatch(line))}
        owners: dict[int, str] = {}
        hidden: set[int] = set()
        split_detail = detail_headings and "/details/" in path
        if lines and (1 not in headings or (not split_detail and len(headings[1][1]) != 2)):
            owners[1] = add(f"{path}#", "section", path, 1, _title(lines) or path)
        current = owners.get(1, "")
        enclosing = current
        slugs: set[str] = set()
        slug_at: dict[int, str] = {}
        section_at: dict[int, str] = {}
        fact_file = path == "contracts/index.md" or path == f"features/{_feature(path)}/facts.md"
        for n, heading in headings.items():
            level, title = len(heading[1]), heading[2]
            slug = _slug(title)
            physical = slug
            suffix = 0
            while physical in slugs:
                suffix += 1
                physical = f"{slug}-{suffix}"
            slugs.add(physical)
            slug_at[n] = physical
            req = _REQ.fullmatch(title)
            if title.startswith("REQ-"):
                if not req or level != 2 or not strict_req.fullmatch(lines[n - 1]):
                    problems.append(Problem("a", "", path, n, "malformed REQ heading; use '## REQ-<n>: <title>'"))
                elif path != f"features/{_feature(path)}/requirements.md":
                    problems.append(Problem("a", "", path, n, f"{req[1]} must live in a feature's requirements.md"))
            if split_detail:
                # BUILD can cite any depth; keep each heading's own body disjoint.
                current = add(f"{path}#{physical}", "section", path, n, title)
                owners[n] = enclosing = current
            elif level == 2:
                if req:
                    current = add(req[1], "req", path, n, req[3])
                    if current:
                        try:
                            reqs[current] = int(req[2])
                        except ValueError:
                            reqs[current] = 0  # cannot be in any parsed band
                        anchors[path, req[1].lower()] = current
                else:
                    # Chapter numbers show the order; renumbering keeps the node.
                    ordinal = _ORDINAL.match(title) if path == "index.md" else None
                    current = add(f"{path}#{_slug(title[ordinal.end():]) if ordinal else slug}", "section", path, n, title)
                owners[n] = enclosing = current
            elif fact_file and level <= 3 and current != enclosing:
                owners[n] = current = enclosing
            if fact_file and title.startswith("F-"):
                if level != 3 or not _FACT.fullmatch(title):
                    problems.append(Problem("a", "", path, n, "Use only the fact ID in a fact heading, such as '### F-1'."))
                    continue
                first = next((lines[i] for i in range(n, len(lines)) if lines[i].strip()), "")
                name = _FACT_NAME.fullmatch(first.strip())
                current = add(f"{_feature(path) or 'shared'}/{title}", "fact", path, n,
                              name[1] if name else title)
                owners[n] = current
                if current and not name:
                    problems.append(Problem("a", current, path, n, "Start this fact with a bold name ending in a period and its first sentence."))
            anchors[path, physical] = current or None
            section_at[n] = enclosing
        landings[path] = owners.get(1) or None
        extras: list[tuple[str, int, str]] = []
        if path == "index.md":
            starts: dict[int, str] = {}
            for found in _find_items(visible):
                item = found.item
                page.append(item)
                if not item.name or not found.valid:
                    problems.append(Problem("a", f"page:{item.key}", path, item.line,
                                            "Name this owner item in one of the forms in pf-spec-author."))
                id = add(f"page:{item.key}", "page", path, item.line, item.name, feature=item.feature)
                if id:
                    content[id].name_cell, content[id].table = found.span, item.table
                    content[id].chapter = section_at.get(found.chapter, "")
                if item.table in (DECISION, SITUATION):  # The item runs to the next item or heading of its level.
                    starts[item.line] = id
                    continue
                if id:
                    extras.append((id, item.line, found.text))
                hidden.add(item.line)
            owner = owners.get(1, "")
            for n in sorted(headings.keys() | starts.keys()):
                if n in starts:
                    owner = starts[n] or section_at.get(n, owner)
                elif len(headings[n][1]) <= 3:
                    owner = section_at[n]
                owners[n] = owner
                if n in headings:
                    anchors[path, slug_at[n]] = owner or None
        elif path == "external.md":
            for n, xid, pointer in _external_rows(visible):
                row = lines[n - 1]
                cells = _cells(row)
                start, end = cells[2] if len(cells) > 2 else (0, 0)
                name = _plain(row[start:end])
                id = add(xid, "external", path, n, name or xid)
                if id:
                    pointers[id] = pointer
                    extras.append((id, n, row))
                    anchors[path, xid.lower()] = id
                hidden.add(n)
        for n, line in visible:
            if _MALFORMED_REQ.match(line) and not (n in headings and headings[n][2].startswith("REQ-")):
                problems.append(Problem("a", "", path, n, "malformed REQ heading; use '## REQ-<n>: <title>'"))
        assign(lines, owners, hidden)
        for id, n, row in extras:
            content[id].lines.append((n, row))

    known_adrs: set[str] = set()
    for key, data in sorted(adrs.items()):
        id = posixpath.basename(key).removesuffix(".md")
        if not _ADR.fullmatch(id):
            continue
        known_adrs.add(id)
        path = f"decisions/{id}.md"
        if decision_status(f"{id}.md", data) != "accepted":
            continue
        lines = _decode(data).splitlines()
        body = lines.index("---", 1) + 1
        title = next((line for line in lines[body:] if line.strip()), "")
        if add(id, "adr", path, 1, _title([title]) or id):
            assign(lines, {1: id}, set())
            landings[path] = id
            visible, _ = _visible(lines)  # Only index headings that spec links can target.
            for _, line in visible:
                if m := _HEADING.fullmatch(line):
                    anchors[path, _slug(m[2])] = id

    visible_numbers = {path: {n for n, _ in lines} for path, lines in documents.items()}
    table_rows = {path: {n for start, _, rows in _read_rows(lines)
                         for n in (start, start + 1, *(n for n, _ in rows))}
                  for path, lines in documents.items()}
    owners_by_name: dict[str, list[PageItem]] = defaultdict(list)
    for item in page:
        owners_by_name[item.name].append(item)
    aliases: dict[str, set[str]] = defaultdict(set)
    names: dict[str, str] = {}
    uncovered = {item.key: item for item in page}
    code_by_name: dict[str, dict[str, Node]] = defaultdict(dict)

    def problem(rule: str, node: Node, message: str, line: int | None = None) -> None:
        problems.append(Problem(rule, node.id, node.path, line or node.line, message))

    def visible_lines(node: Node) -> _Lines:
        return [(n, line) for n, line in content[node.id].lines if n in visible_numbers[node.path]]

    # Collect the single-definition namespace before looking at uses.
    for node in nodes.values():
        if node.kind != "fact":
            continue
        claims = {node.title: (node.line, False)}
        for n, line in visible_lines(node):
            if line.lstrip().startswith("별명:"):
                value = line.split(":", 1)[1]
                codes = list(_code(value))
                for alias, _ in codes:
                    if alias:
                        claims[alias] = (n, True)
                rest = _mask(value, (span for _, span in codes))
                for part in rest.split(","):
                    if alias := _plain(part):
                        claims[alias] = (n, True)
        for name, (n, alias) in sorted(claims.items()):
            first = names.setdefault(name, node.id)
            if first != node.id:
                problem("c", node, f"Give {name!r} one definition by removing the duplicate claim from {node.id} or {first}.", n)
            if alias:
                aliases[name].add(node.id)

    def destination(source: Node, target: str, line: int) -> tuple[str, ...] | None:
        if re.match(r"(?i)(https?|mailto):|//", target):
            return ()
        raw, mark, fragment = target.partition("#")
        if raw.startswith("/") or re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", raw):
            problem("a", source, f"link must be relative and stay inside spec/: {target}", line)
            return None
        if raw:
            # ADRs are project records, not children of spec/.
            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(f"spec/{source.path}"), unquote(raw)))
            if resolved.startswith("spec/"):
                resolved = resolved.removeprefix("spec/")
                exists = resolved in files
            elif resolved.startswith("decisions/"):
                exists = resolved in landings
            else:
                problem("a", source, f"link leaves spec/: {target}. Point it to an existing file or heading.", line)
                return None
        else:
            resolved, exists = source.path, bool(mark)
        if not exists or (mark and (resolved, unquote(fragment)) not in anchors):
            problem("a", source, f"broken link: {target}. Point it to an existing file or heading.", line)
            return None
        id = anchors[resolved, unquote(fragment)] if mark else landings.get(resolved)
        return (id,) if id else ()

    # Resolve each block once for structural checks and neighbour excerpts.
    for id, node in nodes.items():
        record = content[id]
        if node.kind == "adr":
            nodes[id] = replace(node, text=_text(record.lines))
            continue
        links: set[str] = set()
        has_ground = False
        external_target = False
        if id in reqs:
            band = bands.get(node.feature)
            if not band or not band[0] <= reqs[id] <= band[1]:
                message = (f"{id} is outside the band REQ-{band[0]}..REQ-{band[1]}" if band
                           else f"{id} is outside the listed feature files")
                problem("a", node, f"{message}. Place it inside the REQ band for its feature in map.md.")
        if node.kind == "external":
            pointer = pointers[id]
            if not re.fullmatch(r"[a-z][a-z0-9-]*/.*", pointer) or pointer not in contracts:
                problem("f", node, f"Give {id} a resolvable pinned contract-id/pointer in the second cell.")
            else:
                record.pinned = contracts[pointer]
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
                    if (targets := destination(node, target, n)):
                        # The page's visible captions can be owner-selected values.
                        block_refs.append(_Ref(n, start, end, targets, label if node.path == "index.md" else ""))
                        if node.kind == "external" and any(nodes[t].path in files and nodes[t].path != "external.md"
                                                           for t in targets):
                            external_target = True
                labels_only = _mask(line, ((start + len(label) + 2 + (line[start] == "!"), end)
                                           for start, end, _, label in inline))
                codes = list(_code(labels_only))
                masked = _mask(line, [*(span for _, span in codes),
                                      *((start, end) for start, end, _, _ in inline)])
                for match in _ADR.finditer(masked):
                    target = match[0]
                    if target not in known_adrs:
                        problem("a", node, f"Unknown ADR: {target}. Cite an existing decision record.", n)
                    elif target in nodes:
                        block_refs.append(_Ref(n, match.start(), match.end(), (target,)))
                if node.kind == "req" and (ground := re.fullmatch(r"\s*근거:\s*(.*?)\s*", line)):
                    has_ground = True
                    items = owners_by_name[ground[1]]
                    if len(items) == 1 and ground[1]:
                        item = items[0]
                        if not item.feature or item.feature == node.feature:
                            uncovered.pop(item.key, None)
                        block_refs.append(_Ref(n, *ground.span(1), (f"page:{item.key}",)))
                    else:
                        problem("b", node, "Put one exact, unambiguous owner item name on this 근거 line.", n)
                if not (node.kind == "fact" and line.lstrip().startswith("별명:")):
                    tokens.extend((n, token) for token, _ in codes)
            block_links = frozenset(t for ref in block_refs for t in ref.targets)
            links.update(block_links)
            record.refs.extend(block_refs)
            if block_links:
                record.excerpts.append((block_links, _text(block)))
            for n, token in sorted(set(tokens)):
                if token in aliases:
                    owners = aliases[token]
                    if len(owners) == 1 and id not in owners and not owners & block_links:
                        owner, = owners
                        problem("d", node, f"Link to {owner} beside the use of {token!r} in this item, row or paragraph.", n)
                elif (node.feature and (node.kind == "req" or "/details/" in node.path)
                      and token not in known and token not in {"true", "false", "null"}
                      and _IDENTIFIER.fullmatch(token)):
                    code_by_name[token].setdefault(node.feature, replace(node, line=n))
        if node.kind == "req" and not has_ground:
            problem("b", node, "Write `근거: <이름>` on its own plain line.")
        if node.kind == "external" and not external_target:
            problem("f", node, f"Link {id} to the specification node that acts on the external rule.")
        if record.chapter:  # A change to the chapter reopens the features it explains.
            links.add(record.chapter)
        text = _text(record.lines)
        if record.pinned is not None:
            text += "\n" + record.pinned.decode("utf-8", errors="replace")
        nodes[id] = replace(node, text=text, links=frozenset(links))

    stubs = set()
    if sliced and bands and any(item.feature for item in uncovered.values()):
        try:
            stubs = {feature_of_spec_path(path) for path in pointer_only_requirements(list(files.items()))}
        except ValueError:
            pass  # The layout check reports malformed authority or locators.
    for key, item in uncovered.items():
        node = nodes[f"page:{key}"]
        if (item.feature and item.feature not in stubs) or (not sliced and item.table in (DECISION, SITUATION)):
            problem("b", node, "Name this owner item in a requirement's 근거 line.")
        else:
            notes.append(Note("b", node.id, node.path, node.line, "Review this owner item without requirement coverage."))
    for token, uses in sorted(code_by_name.items()):
        if len(uses) > 1:
            for node in uses.values():
                problems.append(Problem("e", node.id, node.path, node.line, undefined_name(token), token))

    incoming: dict[str, list[str]] = defaultdict(list)
    for id, node in sorted(nodes.items()):
        for target in node.links:
            incoming[target].append(id)
    for id, node in nodes.items():
        if node.kind == "fact":
            users = [nodes[user] for user in incoming[id] if nodes[user].kind == "req"]
            if len(users) < 2 and not any(node.feature and user.feature != node.feature for user in users):
                notes.append(Note("c", id, node.path, node.line,
                                  "Keep this fact in its requirement unless it has two users or a cross-feature hand-off."))
    graph = Graph(dict(sorted(nodes.items())), dict(sorted(files.items())), content, tuple(page),
                  {id: tuple(users) for id, users in sorted(incoming.items())}, frozenset(names), anchors, pointers)
    order = lambda finding: (finding.path, finding.line, finding.rule, finding.node, finding.message)
    return graph, sorted(problems, key=order), sorted(notes, key=order)


def undefined_name(name: str) -> str:
    return (f"Define {name!r} once as a fact alias and link its uses in each feature, "
            "or drop the backticks if it is an ordinary word or tool name.")


def feature_links(graph: Graph) -> dict[str, list[str]]:
    """Map each feature to the other features whose nodes it links."""
    links: dict[str, set[str]] = defaultdict(set)
    for node in graph.nodes.values():
        if node.feature and node.kind != "page":
            links[node.feature].update(other.feature for id in node.links if (other := graph.nodes.get(id))
                                       and other.kind != "page" and other.feature not in ("", node.feature))
    return {fid: sorted(users) for fid, users in sorted(links.items()) if users}


def build(files: Files, *, adrs: Files = {}, contracts: Files = {}) -> Graph:
    return _analyse(files, adrs, contracts)[0]


def check(files: Files, *, sliced: bool = False, contract_names: Iterable[str] = (),
          adrs: Files = {}, contracts: Files = {}) -> tuple[list[Problem], list[Note]]:
    return _analyse(files, adrs, contracts, sliced=sliced, contract_names=contract_names)[1:]


def _comparison(graph: Graph, id: str, targets: Mapping[str, str], *, rename: bool = False) -> tuple:
    record = graph._content[id]
    refs: dict[int, list[_Ref]] = defaultdict(list)
    for ref in record.refs:
        refs[ref.line].append(ref)
    result = []
    node = graph.nodes[id]
    for n, line in record.lines:
        edits = refs[n]
        named = record.name_cell if n == node.line else None
        if rename and named:
            start, end = named
            contained = [ref for ref in edits if start <= ref.start and ref.end <= end]
            edits = [ref for ref in edits if ref not in contained]
            edits.append(_Ref(n, start, end, tuple(t for ref in contained for t in ref.targets)))
        # Keep prose and target IDs in separate fields, not ambiguous string markers.
        heading = _HEADING.fullmatch(line) if node.path == "index.md" else None
        ordinal = _ORDINAL.match(line, heading.start(2)) if heading else None
        last = ordinal.end() if ordinal else 0  # Renumbering is not a change.
        parts = []
        for ref in sorted(edits, key=lambda r: (r.start, -r.end)):
            if ref.start >= last:
                parts.extend((line[last:ref.start], ref.label, tuple(targets.get(t, t) for t in ref.targets)))
                last = ref.end
        result.append((*parts, line[last:]))
    while result and result[-1] == ("",):
        result.pop()
    return node.kind, node.feature, record.table, record.chapter, result, record.pinned


def changed(base: Graph, head: Graph, *, renamed: Mapping[str, str] = {}) -> dict[str, str]:
    def page_id(graph: Graph, name: str) -> str:
        if name.startswith("page:") and name in graph.nodes:
            return name
        items = [item for item in graph._page if name in {item.name, item.key}]
        return f"page:{items[0].key}" if len(items) == 1 else ""

    row_moves = {}
    for old, new in sorted(renamed.items()):
        old_id, new_id = page_id(base, old), page_id(head, new)
        if old_id and new_id and new_id not in row_moves.values() and (old_id == new_id or (
                old_id not in head.nodes and new_id not in base.nodes)):
            row_moves[old_id] = new_id
    def absent_facts(graph: Graph, other: Graph) -> dict[str, list[str]]:
        absent = defaultdict(list)
        for id in graph.nodes.keys() - other.nodes.keys():
            node = graph.nodes[id]
            if node.kind == "fact":
                absent[node.title].append(id)
        return absent

    removed, added = absent_facts(base, head), absent_facts(head, base)
    # Moving a uniquely named fact changes its qualified ID, not the prose of its users.
    fact_moves = {removed[name][0]: ids[0] for name, ids in added.items()
                  if len(ids) == 1 and len(removed.get(name, [])) == 1}
    replacements = {**row_moves, **fact_moves}
    old_rows = {new: old for old, new in row_moves.items()}
    changes = {}
    for id in sorted(base.nodes.keys() | head.nodes.keys()):
        if id not in head.nodes:
            if id not in row_moves:
                changes[id] = "deleted"
            continue
        old = old_rows.get(id, id)
        if old not in base.nodes:
            changes[id] = "added"
        elif (_comparison(base, old, replacements, rename=id in old_rows)
              != _comparison(head, id, {}, rename=id in old_rows)):
            changes[id] = "changed"
    return changes


def neighbours(base: Graph, head: Graph, ids: Iterable[str]) -> list[str]:
    selected = set(ids)
    adjacent = set()
    for graph in (base, head):
        for id in selected:
            if id in graph.nodes:
                adjacent.update(graph.nodes[id].links)
                adjacent.update(graph.users(id))
    return sorted(adjacent - selected)


def _first_line(record: _Content) -> str:
    return next((line.strip() for _, line in record.lines[1:] if line.strip()), "")


def outline(graph: Graph) -> str:
    lines = [graph._files.get("index.md", b"").decode("utf-8", errors="replace").replace("\r\n", "\n").rstrip(),
             "", "## 요구사항"]
    for id, node in sorted(graph.nodes.items(), key=lambda item: (item[1].path, item[1].line)):
        if node.kind == "req":
            intent = _first_line(graph._content[id])
            if intent.startswith(("근거:", "- AC-", "```", "~~~")):
                intent = ""
            lines.append(f"- {id}: {node.title}" + (f" — {intent}" if intent else ""))
    lines += ["", "## 사실"]
    for id, node in graph.nodes.items():
        if node.kind == "fact":
            features = {graph.nodes[user].feature for user in graph.users(id)
                        if graph.nodes[user].kind != "page"} - {""}
            first = _FACT_NAME.fullmatch(_first_line(graph._content[id]))
            sentence = re.split(r"(?<=[.!?])\s+", first[2], maxsplit=1)[0] if len(features) >= 2 and first else ""
            lines.append(f"- {id}: {node.title}" + (f" — {sentence}" if sentence else ""))
    external = [f"- {id}: {node.title}" for id, node in graph.nodes.items() if node.kind == "external"]
    if external:
        lines += ["", "## 외부 규칙", *external]
    return "\n".join(lines).strip() + "\n"


def node_document(node: Node) -> tuple[str, str]:
    """A short file name and the text of a staged node; the first line identifies it."""
    name = node.id.replace("/", "-")
    if not re.fullmatch(r"[A-Za-z0-9.-]{1,80}", name):  # page rows and headings can exceed the file name limit
        name = f"{node.kind}-{hashlib.sha256(node.id.encode()).hexdigest()[:12]}"
    path = node.path if node.kind == "adr" else f"spec/{node.path}"
    return f"{name}.md", f"<!-- {node.id} — {path}:{node.line} -->\n\n{node.text}"


def bundle(base: Graph | None, head: Graph, ids: Iterable[str], *, max_chars: int) -> list[Bundle]:
    old = base or Graph({}, {}, {}, (), {})
    selected = set(ids) & (old.nodes.keys() | head.nodes.keys())
    summary = outline(head)

    def stage(ids: set[str]) -> Bundle:
        features = tuple(sorted({(head.nodes.get(id) or old.nodes[id]).feature for id in ids} - {""}))
        files = {"outline.md": summary}

        index: dict[str, list[str]] = defaultdict(list)

        def add_file(folder: str, node: Node) -> None:
            name, text = node_document(node)
            path = f"{folder}/{name}"
            files[path] = text
            index[node.id].append(path)

        context = []
        for id in neighbours(old, head, ids):
            node = head.nodes.get(id) or old.nodes[id]
            context.append(f"## {id}: {node.title} ({node.path}:{node.line})\n")
            excerpts = set()
            for graph, side in ((head, "Current"), (old, "Before")):
                if id in graph.nodes:
                    for targets, text in graph._content[id].excerpts:
                        if targets & ids and text not in excerpts:
                            excerpts.add(text)
                            context.append(f"{side}:\n\n{text}")
        if context:
            files["neighbours.md"] = "\n".join(context)
        for id in sorted(ids):
            if id in old.nodes:
                add_file("before", old.nodes[id])
            if id in head.nodes:
                add_file("changed", head.nodes[id])
        for id in sorted((head.nodes.keys() | old.nodes.keys()) - ids):
            add_file("nodes" if id in head.nodes else "before", head.nodes.get(id) or old.nodes[id])
        def rows(ids: Iterable[str]) -> str:
            return "".join("\t".join((id, *sorted(index[id]), ", ".join(neighbours(old, head, (id,))))) + "\n"
                           for id in sorted(ids))

        files["nodes.tsv"] = rows(ids | set(neighbours(old, head, ids)))
        chars = sum(len(text) for path, text in files.items() if not path.startswith("nodes/"))
        files["all-nodes.tsv"] = rows(index)  # Searched for one node, not read, so it does not count.
        return Bundle(features, files, chars, tuple(sorted(ids)))

    whole = stage(selected)
    if whole.chars <= max_chars:
        return [whole]
    groups: dict[str, set[str]] = defaultdict(set)
    for id in selected:
        groups[(head.nodes.get(id) or old.nodes[id]).feature].add(id)
    return [stage(group) for _, group in sorted(groups.items())] if len(groups) > 1 else [whole]


def feature_dependencies(graph: Graph, feature: str, *, for_basis: bool = True) -> list[Node]:
    """Direct dependencies outside the feature; staging also includes non-basis links."""
    prefix = f"features/{feature}/"
    own = [node for node in graph.nodes.values() if node.path.startswith(prefix)]
    targets = {target for node in own for target in node.links}
    targets.update(user for node in own for user in graph.users(node.id) if graph.nodes[user].kind == "external")
    return [node for node in (graph.nodes[id] for id in sorted(targets))
            if not node.path.startswith(prefix)
            and (not for_basis or node.kind in {"fact", "external", "adr"} or node.path == "ontology.md"
                 or node.path.startswith("contracts/"))]


def feature_basis(graph: Graph, feature: str) -> bytes:
    """Exact feature files and direct fact, X, contract, ontology and ADR dependencies."""
    prefix = f"features/{feature}/"
    own = [(path, data) for path, data in sorted(graph._files.items()) if path.startswith(prefix)]
    linked = [(node.id, _text(graph._content[node.id].lines).encode(), graph._content[node.id].pinned or b"")
              for node in feature_dependencies(graph, feature)]
    parts = [b"spec-graph-feature-v1", b"directory", str(len(own)).encode()]
    for path, data in own:
        parts.extend((path.encode(), data))
    parts.extend((b"links", str(len(linked)).encode()))
    for id, text, pinned in linked:
        parts.extend((id.encode(), text, pinned))
    return b"".join(len(part).to_bytes(8, "big") + part for part in parts)
