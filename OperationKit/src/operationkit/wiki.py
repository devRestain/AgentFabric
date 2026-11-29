#!/usr/bin/env python3
"""Render Operation-owned Markdown wikis with optional specification/state directives.

Stdlib only and deterministic: the same inputs always produce the same bytes.
"""

from __future__ import annotations

import hashlib
import html
import json
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

from collections.abc import Callable, Mapping
from typing import Any

from .arch_graph import ArchGraph, js_assignment

ASSETS = Path(__file__).with_name("wiki_assets")
GRAPH_ASSETS = Path(__file__).with_name("graph_assets")

DiagramRenderer = Callable[[dict[str, Any]], str]
GraphBuilder = Callable[["WikiConfig", "Data"], ArchGraph]


@dataclass(frozen=True)
class StateColumn:
    header: str
    field: str = ""
    kind: str = "text"


@dataclass(frozen=True)
class StateTable:
    record_name: str
    columns: tuple[StateColumn, ...]


@dataclass(frozen=True)
class SpecificationExtension:
    """Optional Operation-owned acceptance/trace/state adapter; generic wikis need none."""
    capabilities: tuple[str, ...]
    parse_state: Callable[[str, int], Any]
    acceptance_document: str
    trace_document: str
    state_document: str
    capability_heading_pattern: re.Pattern[str]
    acceptance_pattern: re.Pattern[str]
    state_tables: Mapping[str, StateTable]
    summary_heading: str | None = None
    summary_columns: tuple[str, ...] = ()
    wikilink_label: Callable[[str, str], str] | None = None


@dataclass(frozen=True)
class WikiConfig:
    operation_id: str
    title: str
    operation_root: Path
    source: Path
    groups: tuple[tuple[str, tuple[str, ...]], ...]
    documents: dict[str, tuple[str, str]] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    public_sources: tuple[str, ...] = ()
    source_base: str = "."
    extension: SpecificationExtension | None = None
    diagrams: Mapping[str, DiagramRenderer] = field(default_factory=dict)
    purpose_map: tuple[dict[str, str], ...] = ()
    graphs: Mapping[str, GraphBuilder] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.diagrams, Mapping) or any(
            not isinstance(name, str) or not name or not callable(renderer)
            for name, renderer in self.diagrams.items()
        ):
            raise TypeError("diagrams must map nonempty diagram names to callable renderers")
        if not isinstance(self.graphs, Mapping) or any(
            not isinstance(name, str) or not name.strip() or not callable(builder)
            for name, builder in self.graphs.items()
        ):
            raise TypeError("graphs must map nonempty graph names to callable builders")

    def nav_order(self) -> list[str]:
        return [slug for _, slugs in self.groups for slug in slugs]


def public_file(config: WikiConfig, relative: str) -> Path:
    """Read only explicitly admitted regular files, never links or parent paths."""
    path = Path(relative)
    if relative not in config.public_sources or path.is_absolute() or ".." in path.parts:
        raise BuildError(f"source is not approved for export: {relative}")
    target = config.operation_root
    for part in path.parts:
        target = target / part
        if target.is_symlink():
            raise BuildError(f"source symlinks are not exportable: {relative}")
    if not target.is_file():
        raise BuildError(f"source is not a regular file: {relative}")
    return target


def source_href(relative: str) -> str:
    return "../source/" + relative + ".html"

CALLOUT_TITLES = {"note": "참고", "tip": "도움말", "warning": "주의", "status": "상태"}
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
LIST_RE = re.compile(r"^( *)([-*+]|\d+[.)])\s+(.*)$")
FENCE_RE = re.compile(r"^ {0,3}(`{3,})\s*([\w-]*)\s*$")
DIRECTIVE_RE = re.compile(r"^\{\{(include|acceptance|state|svg|graph|sources|map)(?::(.*))?\}\}$")
TABLE_SEP_RE = re.compile(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
CHROME_IDS = {"content", "sidebar", "wiki-search", "search-results", "backlinks"}


class BuildError(Exception):
    pass


def esc(text: str) -> str:
    return html.escape(text, quote=True)


def slugify(text: str) -> str:
    plain = html.unescape(re.sub(r"<[^>]+>", "", text)).strip().lower()
    plain = re.sub(r"[^\w\s-]", "", plain)
    return re.sub(r"\s+", "-", plain).strip("-") or "section"


def indentation(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


# ---------------------------------------------------------------- source data


@dataclass
class Data:
    texts: dict[str, str]
    digests: dict[str, str]
    acceptance: dict[str, list[tuple[str, str]]]
    acc_cap: dict[str, str]
    trace: dict[str, tuple[list[str], list[str]]]
    records: list[Any]
    summary: list[dict[str, str]]


def split_cells(row: str) -> list[str]:
    row = row.strip()
    if row.startswith("|"):
        row = row[1:]
    if row.endswith("|") and not row.endswith("\\|"):
        row = row[:-1]
    cells, current, in_code, depth, i = [], [], False, 0, 0
    while i < len(row):
        char = row[i]
        if char == "\\" and i + 1 < len(row) and row[i + 1] == "|":
            current.append("|")
            i += 2
            continue
        if char == "`":
            in_code = not in_code
        elif not in_code and row.startswith("[[", i):
            depth += 1
            current.append("[[")
            i += 2
            continue
        elif not in_code and depth and row.startswith("]]", i):
            depth -= 1
            current.append("]]")
            i += 2
            continue
        elif char == "|" and not in_code and not depth:
            cells.append("".join(current).strip())
            current = []
            i += 1
            continue
        current.append(char)
        i += 1
    cells.append("".join(current).strip())
    return cells


def heading_lines(lines: list[str]) -> list[tuple[int, int, str]]:
    found, fence = [], None
    for index, line in enumerate(lines):
        match = FENCE_RE.match(line)
        if match and (fence is None or match.group(1).startswith(fence)):
            fence = None if fence else match.group(1)
            continue
        if fence:
            continue
        heading = HEADING_RE.match(line)
        if heading:
            found.append((index, len(heading.group(1)), heading.group(2)))
    return found


def markdown_ids(text: str) -> set[str]:
    """Source-document heading fragments, with the same slugs and suffixes as the wiki."""
    ids: set[str] = set()
    for _, _, raw in heading_lines(text.splitlines()):
        raw = re.sub(r"\[\[([^]|]+)(?:\|([^]]+))?\]\]", lambda m: m[2] or m[1], raw)
        raw = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", raw)
        wanted = slugify(esc(raw))
        anchor, number = wanted, 2
        while anchor in ids:
            anchor = f"{wanted}-{number}"
            number += 1
        ids.add(anchor)
    return ids


def section(text: str, key: str, doc: str) -> tuple[str, int, list[str]]:
    lines = text.split("\n")
    heads = heading_lines(lines)
    matches = [h for h in heads if h[2] == key or h[2].startswith(key + " ")]
    if not matches:
        matches = [h for h in heads if h[2].startswith(key)]
    if len(matches) != 1:
        raise BuildError(f"include {doc}#{key}: {len(matches)} matching headings")
    start, level, title = matches[0]
    end = len(lines)
    for index, other_level, _ in heads:
        if index > start and other_level <= level:
            end = index
            break
    return title, level, lines[start:end]


def load_data(config: WikiConfig) -> Data:
    texts, digests = {}, {}
    for key, (rel, _) in config.documents.items():
        raw = public_file(config, rel).read_bytes()
        texts[key] = raw.decode("utf-8")
        digests[key] = hashlib.sha256(raw).hexdigest()

    extension = config.extension
    if extension is None:
        return Data(texts, digests, {}, {}, {}, [], [])
    acceptance: dict[str, list[tuple[str, str]]] = {}
    acc_cap: dict[str, str] = {}
    current = None
    for line in texts[extension.acceptance_document].split("\n"):
        heading = extension.capability_heading_pattern.match(line)
        if heading:
            current = heading.group(1)
            acceptance[current] = []
            continue
        if line.startswith("## "):
            current = None
        match = extension.acceptance_pattern.match(line)
        if match:
            if current is None:
                raise BuildError(f"acceptance ID {match.group(1)} outside a capability section")
            acceptance[current].append((match.group(1), match.group(2)))
            acc_cap[match.group(1)] = current
    if set(acceptance) != set(extension.capabilities):
        raise BuildError(
            f"{extension.acceptance_document} sections {sorted(acceptance)} differ from the Operation adapter"
        )

    trace: dict[str, tuple[list[str], list[str]]] = {}
    for line in texts[extension.trace_document].split("\n"):
        if not line.startswith("| ") or line.startswith("| ID ") or TABLE_SEP_RE.match(line):
            continue
        cells = split_cells(line)
        if len(cells) == 3:
            trace[cells[0]] = (re.findall(r"`([^`]+)`", cells[1]), re.findall(r"`([^`]+)`", cells[2]))

    records = []
    state_doc = config.documents[extension.state_document][0]
    for number, line in enumerate(texts[extension.state_document].split("\n"), 1):
        if line.startswith("/"):
            try:
                records.append(extension.parse_state(line, number))
            except ValueError as error:
                raise BuildError(f"{state_doc}: {error}") from error

    summary = []
    if extension.summary_heading:
        _, _, lines = section(
            texts[extension.acceptance_document], extension.summary_heading, extension.acceptance_document
        )
        known_caps = set(extension.capabilities)
        for line in lines:
            if not line.startswith("| ") or TABLE_SEP_RE.match(line):
                continue
            cells = split_cells(line)
            if cells and cells[0] in known_caps:
                summary.append(dict(zip(extension.summary_columns, cells)))
    return Data(texts, digests, acceptance, acc_cap, trace, records, summary)


def svg_data(data: Data, extension: SpecificationExtension | None = None) -> dict:
    allowed_names = {table.record_name for table in extension.state_tables.values()} if extension else set()
    records = []
    for record in data.records:
        if record.name in allowed_names:
            fields = record.fields
            records.append({
                "kind": record.name,
                "id": fields.get("id"),
                "state": fields.get("state"),
                "result": fields.get("result"),
                "class": fields.get("class"),
                "phase": fields.get("phase"),
            })
    return {
        "caps": data.summary,
        "acceptance": {cap: [acc for acc, _ in rows] for cap, rows in data.acceptance.items()},
        "records": records,
    }


# ---------------------------------------------------------------- pages


@dataclass
class Page:
    slug: str
    text: str
    title: str
    label: str
    group: str
    state_kinds: set[str] = field(default_factory=set)
    acc_caps: set[str] = field(default_factory=set)
    body: str = ""
    ids: set[str] = field(default_factory=lambda: set(CHROME_IDS))
    headings: list[tuple[str, str]] = field(default_factory=list)
    links_to: set[str] = field(default_factory=set)
    refs: list[tuple[str, str, str]] = field(default_factory=list)
    graph_keys: set[str] = field(default_factory=set)


class Site:
    def __init__(self, config: WikiConfig, data: Data, pages: dict[str, Page]):
        self.config = config
        self.data = data
        self.pages = pages
        self.svg_data = svg_data(data, config.extension)
        self.graphs: dict[str, ArchGraph] = {}
        self.state_page: dict[str, str] = {}
        self.acc_page: dict[str, str] = {}
        for slug in config.nav_order():
            page = pages[slug]
            for kind in sorted(page.state_kinds):
                self.state_page.setdefault(kind, slug)
            if page.acc_caps and config.extension is None:
                raise BuildError(f"{slug}: acceptance directive requires an Operation specification extension")
            for cap in sorted(page.acc_caps):
                if cap not in data.acceptance:
                    raise BuildError(f"{slug}: unknown capability {cap} in specification extension")
                for acc, _ in data.acceptance[cap]:
                    self.acc_page.setdefault(acc, slug)
        self.record_page: dict[str, str] = {}
        record_kind = (
            {table.record_name: kind for kind, table in config.extension.state_tables.items()}
            if config.extension is not None
            else {}
        )
        for record in data.records:
            record_id = record.fields.get("id")
            kind = record_kind.get(record.name)
            if record_id and kind in self.state_page:
                self.record_page.setdefault(record_id, self.state_page[kind])


class Renderer:
    def __init__(self, site: Site, page: Page):
        self.site = site
        self.page = page
        self.heading_level = 1
        self.tokens: list[str] = []

    # ------------------------------------------------------------ ids and links

    def new_id(self, wanted: str) -> str:
        candidate, number = wanted, 2
        while candidate in self.page.ids:
            candidate = f"{wanted}-{number}"
            number += 1
        self.page.ids.add(candidate)
        return candidate

    def page_href(self, slug: str, anchor: str = "") -> str:
        self.page.refs.append((slug, anchor, f"{slug}#{anchor}"))
        if slug != self.page.slug:
            self.page.links_to.add(slug)
            base = f"{slug}.html"
        else:
            base = ""
        return f"{base}#{anchor}" if anchor else (base or "#")

    def wikilink(self, inner: str) -> str:
        target, _, label = inner.partition("|")
        target, _, anchor = target.strip().partition("#")
        label = label.strip()
        pages = self.site.pages
        if target.lower() in pages:
            slug = target.lower()
            ext = self.site.config.extension
            default = ext.wikilink_label(slug, pages[slug].label) if (ext and ext.wikilink_label) else pages[slug].label
        elif target in self.site.data.acc_cap:
            slug = self.site.acc_page.get(target, self.site.data.acc_cap[target].lower())
            anchor, default = anchor or target, target
        elif target in self.site.record_page:
            slug = self.site.record_page[target]
            anchor, default = anchor or target, target
        else:
            raise BuildError(f"{self.page.slug}: unknown wiki link target [[{inner}]]")
        href = self.page_href(slug, anchor)
        return f'<a class="wikilink" href="{esc(href)}">{self.inline(label) if label else esc(default)}</a>'

    def link(self, label: str, url: str, base: str) -> str:
        label_html = self.inline(label, links=False)
        if SCHEME_RE.match(url) or url.startswith("//"):
            if not re.match(r"^(https?://|mailto:)", url):
                raise BuildError(f"{self.page.slug}: unsupported URL scheme {url}")
            return f'<a class="external" href="{esc(url)}" rel="noopener noreferrer">{label_html}</a>'
        if url.startswith("#"):
            self.page.refs.append((self.page.slug, unquote(url[1:]), url))
            return f'<a href="{esc(url)}">{label_html}</a>'
        path, _, anchor = url.partition("#")
        resolved = posixpath.normpath(posixpath.join(base, path))
        if resolved.startswith("../") or resolved == "..":
            return f'<span class="offsite" title="소유 Operation 밖의 비공개 근거">{label_html}</span>'
        if posixpath.dirname(resolved) == self.site.config.source_base and resolved.endswith(".html"):
            slug = posixpath.basename(resolved)[:-5]
            if slug not in self.site.pages:
                raise BuildError(f"{self.page.slug}: link to unknown wiki page {url}")
            return f'<a href="{esc(self.page_href(slug, anchor))}">{label_html}</a>'
        target = public_file(self.site.config, resolved)
        if anchor and resolved.endswith(".md"):
            if unquote(anchor) not in markdown_ids(target.read_text(encoding="utf-8")):
                raise BuildError(f"{self.page.slug}: link {url} has no anchor")
        href = source_href(resolved) + (f"#{anchor}" if anchor else "")
        return f'<a class="repo" href="{esc(href)}">{label_html}</a>'

    # ------------------------------------------------------------ inline

    def hold(self, html_text: str) -> str:
        self.tokens.append(html_text)
        return f"\x00{len(self.tokens) - 1}\x00"

    def inline(self, text: str, links: bool = True, base: str | None = None) -> str:
        base = self.site.config.source_base if base is None else base
        text = re.sub(r"`([^`]+)`", lambda m: self.hold(f"<code>{esc(m.group(1))}</code>"), text)
        if links:
            text = re.sub(r"\[\[([^\]]+)\]\]", lambda m: self.hold(self.wikilink(m.group(1))), text)
            text = re.sub(
                r"\[([^\]]+)\]\(([^)\s]+)\)",
                lambda m: self.hold(self.link(m.group(1), m.group(2), base)),
                text,
            )
        text = esc(text)
        text = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<strong>\1</strong>", text)
        text = re.sub(r"(?<!\*)\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?!\*)", r"<em>\1</em>", text)
        while "\x00" in text:
            text = re.sub(r"\x00(\d+)\x00", lambda m: self.tokens[int(m.group(1))], text)
        return text

    # ------------------------------------------------------------ blocks

    def blocks(self, lines: list[str], base: str | None = None, shift: int = 0, tight: bool = False) -> str:
        base = self.site.config.source_base if base is None else base
        out: list[str] = []
        i, n = 0, len(lines)
        while i < n:
            line = lines[i]
            stripped = line.strip()
            if not stripped:
                i += 1
                continue
            fence = FENCE_RE.match(line)
            if fence:
                marker, lang = fence.group(1), fence.group(2)
                body = []
                i += 1
                while i < n and not (lines[i].strip().startswith(marker) and lines[i].strip().strip("`") == ""):
                    body.append(lines[i])
                    i += 1
                i += 1
                cls = f' class="language-{esc(lang)}"' if lang else ""
                out.append(f"<pre><code{cls}>{esc(chr(10).join(body))}</code></pre>")
                continue
            heading = HEADING_RE.match(line)
            if heading:
                out.append(self.heading(min(len(heading.group(1)) + shift, 6), heading.group(2), base, track=shift == 0))
                i += 1
                continue
            directive = DIRECTIVE_RE.match(stripped)
            if directive and shift == 0 and base == self.site.config.source_base:
                out.append(self.directive(directive.group(1), (directive.group(2) or "").strip()))
                i += 1
                continue
            if re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", stripped):
                out.append("<hr>")
                i += 1
                continue
            if stripped.startswith("|") and i + 1 < n and TABLE_SEP_RE.match(lines[i + 1].strip()):
                rows = [line]
                i += 2
                while i < n and lines[i].strip().startswith("|"):
                    rows.append(lines[i])
                    i += 1
                out.append(self.table(rows, base))
                continue
            if stripped.startswith(">"):
                quote = []
                while i < n and lines[i].strip().startswith(">"):
                    quote.append(re.sub(r"^\s*> ?", "", lines[i]))
                    i += 1
                out.append(self.quote(quote, base, shift))
                continue
            if LIST_RE.match(line):
                html_text, i = self.list_block(lines, i, base, shift)
                out.append(html_text)
                continue
            para = [stripped]
            i += 1
            while i < n and lines[i].strip() and not self.starts_block(lines, i):
                para.append(lines[i].strip())
                i += 1
            content = self.inline("\n".join(para), base=base)
            out.append(content if tight else f"<p>{content}</p>")
        return "\n".join(out)

    def starts_block(self, lines: list[str], i: int) -> bool:
        line = lines[i]
        stripped = line.strip()
        return bool(
            FENCE_RE.match(line)
            or HEADING_RE.match(line)
            or LIST_RE.match(line)
            or stripped.startswith(">")
            or DIRECTIVE_RE.match(stripped)
            or (stripped.startswith("|") and i + 1 < len(lines) and TABLE_SEP_RE.match(lines[i + 1].strip()))
        )

    def heading(self, level: int, raw: str, base: str, track: bool) -> str:
        content = self.inline(raw, base=base)
        if level == 1:
            anchor = self.new_id("top")
            return f'<h1 id="{anchor}">{content}</h1>'
        anchor = self.new_id(slugify(content))
        if track:
            self.heading_level = level
        if level <= 3:
            self.page.headings.append((anchor, html.unescape(re.sub(r"<[^>]+>", "", content))))
        return f'<h{level} id="{anchor}">{content}<a class="anchor" href="#{anchor}" aria-label="이 제목 링크">#</a></h{level}>'

    def table(self, rows: list[str], base: str) -> str:
        head = split_cells(rows[0])
        out = ['<div class="table-wrap"><table>', "<thead><tr>"]
        out += [f"<th>{self.inline(cell, base=base)}</th>" for cell in head]
        out.append("</tr></thead><tbody>")
        for row in rows[1:]:
            cells = split_cells(row)
            cells += [""] * (len(head) - len(cells))
            out.append("<tr>" + "".join(f"<td>{self.inline(cell, base=base)}</td>" for cell in cells[: len(head)]) + "</tr>")
        out.append("</tbody></table></div>")
        return "\n".join(out)

    def quote(self, lines: list[str], base: str, shift: int) -> str:
        callout = re.match(r"^\[!(note|tip|warning|status)\]\s*(.*)$", lines[0].strip()) if lines else None
        if not callout:
            return f"<blockquote>\n{self.blocks(lines, base, shift)}\n</blockquote>"
        kind, title = callout.group(1), callout.group(2) or CALLOUT_TITLES[callout.group(1)]
        return (
            f'<div class="callout callout-{kind}">\n<p class="callout-title">{self.inline(title, base=base)}</p>\n'
            f"{self.blocks(lines[1:], base, shift)}\n</div>"
        )

    def list_block(self, lines: list[str], i: int, base: str, shift: int) -> tuple[str, int]:
        first = LIST_RE.match(lines[i])
        indent, ordered = len(first.group(1)), first.group(2)[0].isdigit()
        start = int(first.group(2)[:-1]) if ordered else 1
        items: list[str] = []
        n = len(lines)
        while i < n:
            match = LIST_RE.match(lines[i])
            if not match or len(match.group(1)) != indent or match.group(2)[0].isdigit() != ordered:
                break
            content_indent = match.start(3)
            body = [match.group(3)]
            i += 1
            while i < n:
                line = lines[i]
                if not line.strip():
                    j = i
                    while j < n and not lines[j].strip():
                        j += 1
                    if j < n and indentation(lines[j]) > indent:
                        body.append("")
                        i += 1
                        continue
                    break
                level = indentation(line)
                if level > indent:
                    body.append(line[min(level, content_indent):])
                    i += 1
                    continue
                if body[-1].strip() and not self.starts_block(lines, i):
                    body.append(line.strip())
                    i += 1
                    continue
                break
            while body and not body[-1].strip():
                body.pop()
            items.append(f"<li>{self.blocks(body, base, shift, tight='' not in body)}</li>")
            j = i
            while j < n and not lines[j].strip():
                j += 1
            sibling = LIST_RE.match(lines[j]) if j < n else None
            if sibling and len(sibling.group(1)) == indent and sibling.group(2)[0].isdigit() == ordered:
                i = j
        tag = "ol" if ordered else "ul"
        start_attr = f' start="{start}"' if ordered and start != 1 else ""
        return f"<{tag}{start_attr}>\n" + "\n".join(items) + f"\n</{tag}>", i

    # ------------------------------------------------------------ directives

    def directive(self, name: str, arg: str) -> str:
        if name == "include":
            return self.include(arg)
        if name == "acceptance" and self.site.config.extension is not None:
            return self.acceptance(arg)
        if name == "state" and self.site.config.extension is not None:
            return self.state(arg)
        if name == "map":
            return self.purpose_map()
        if name == "graph":
            return self.graph(arg)
        if name == "svg":
            renderer = self.site.config.diagrams.get(arg)
            if renderer is None:
                raise BuildError(f"diagram is not enabled for this Operation: {arg}")
            svg = renderer(self.site.svg_data)
            if not isinstance(svg, str):
                raise BuildError(f"{self.page.slug}: diagram {arg} did not return SVG text")
            for href in re.findall(r'href="([a-z][a-z0-9-]*)\.html"', svg):
                if href not in self.site.pages:
                    raise BuildError(f"svg {arg}: link to unknown page {href}")
                if href != self.page.slug:
                    self.page.links_to.add(href)
            return f'<figure class="diagram diagram-{esc(arg)}">\n{svg}\n</figure>'
        if name == "sources":
            return self.sources()
        raise BuildError(f"{self.page.slug}: unknown directive {name}")

    def graph(self, key: str) -> str:
        builder = self.site.config.graphs.get(key)
        if builder is None:
            raise BuildError(f"graph is not enabled for this Operation: {key}")
        if key not in self.site.graphs:
            try:
                graph = builder(self.site.config, self.site.data)
                if not isinstance(graph, ArchGraph):
                    raise ValueError("graph builder must return ArchGraph")
                graph.validate()
                validate_graph_links(graph, self.site.config, self.site.pages)
            except ValueError as error:
                raise BuildError(f"graph {key}: {error}") from error
            self.site.graphs[key] = graph
        graph = self.site.graphs[key]
        # Register anchors now and validate after *all* pages have rendered, just
        # like authored wikilinks. This also makes backlinks and search honest.
        for node in graph.nodes:
            href = node.links.get("wiki")
            if href:
                target = urlsplit(href)
                self.page_href(unquote(target.path)[:-5], unquote(target.fragment))
        self.page.graph_keys.add(key)
        wanted = "graph-" + re.sub(r"[^a-zA-Z0-9_-]", "-", key)
        prefix, number = wanted, 2
        while prefix in self.page.ids or any(f"{prefix}-node-{i}" in self.page.ids for i in range(len(graph.nodes))):
            prefix, number = f"{wanted}-{number}", number + 1
        self.page.ids.add(prefix)
        self.page.ids.update(f"{prefix}-node-{i}" for i in range(len(graph.nodes)))
        return (
            f'<section class="arch-graph-host" id="{esc(prefix)}" data-graph-key="{esc(key)}" '
            f'aria-label="{esc(graph.title)}">\n{graph_fallback(graph, id_prefix=prefix)}\n</section>'
        )

    def include(self, arg: str) -> str:
        doc, _, key = arg.partition("#")
        ext = self.site.config.extension
        blocked = {ext.trace_document, ext.state_document} if ext is not None else set()
        if doc not in self.site.config.documents or doc in blocked or not key:
            raise BuildError(f"{self.page.slug}: bad include {arg}")
        title, level, lines = section(self.site.data.texts[doc], key.strip(), doc)
        if ext is not None and doc == ext.acceptance_document:
            lines = [ext.acceptance_pattern.sub(lambda m: f"- **[[{m.group(1)}]]** {m.group(2)}", line) for line in lines]
        rel = self.site.config.documents[doc][0]
        authored_level = self.heading_level
        target = min(authored_level + 1, 6)
        body = self.blocks(lines, base=posixpath.dirname(rel) or ".", shift=target - level)
        self.heading_level = authored_level
        href = source_href(rel)
        return (
            f'<section class="source-include">\n<header class="source-label">원본: '
            f'<a class="repo" href="{esc(href)}">{esc(rel)}</a> · {self.inline(title, links=False)}</header>\n{body}\n</section>'
        )

    def acceptance(self, cap: str) -> str:
        rows = self.site.data.acceptance.get(cap)
        if rows is None:
            raise BuildError(f"{self.page.slug}: unknown capability {cap}")
        ext = self.site.config.extension
        acc_rel = self.site.config.documents[ext.acceptance_document][0] if ext is not None else ""
        acc_base = posixpath.dirname(acc_rel) or "."
        out = [
            '<div class="table-wrap"><table class="acceptance">',
            "<thead><tr><th>ID</th><th>인수 예시 (원문)</th><th>구현</th><th>테스트</th></tr></thead><tbody>",
        ]
        for acc, example in rows:
            anchor = self.new_id(acc)
            if anchor != acc:
                raise BuildError(f"{self.page.slug}: duplicate acceptance anchor {acc}")
            impl, tests = self.site.data.trace.get(acc, ([], []))
            impl_html = "<br>".join(f"<code>{esc(item)}</code>" for item in impl) or "추적 없음"
            if tests:
                items = "".join(f"<li><code>{esc(test)}</code></li>" for test in tests)
                tests_html = f"<details><summary>테스트 {len(tests)}개</summary><ul>{items}</ul></details>"
            else:
                tests_html = "추적 없음"
            out.append(
                f'<tr><td class="acc-id"><a class="acc-id" id="{acc}" href="#{acc}">{acc}</a></td>'
                f'<td class="acc-example">{self.inline(example, base=acc_base)}</td>'
                f'<td class="acc-impl">{impl_html}</td><td class="acc-tests">{tests_html}</td></tr>'
            )
        out.append("</tbody></table></div>")
        return "\n".join(out)

    def badge(self, value: str | None) -> str:
        if not value:
            return ""
        return f'<span class="badge badge-{esc(re.sub(r"[^a-z_]", "", value.lower()))}">{esc(value)}</span>'

    def record_link(self, record_id: str) -> str:
        page = self.site.record_page.get(record_id)
        if not page:
            return f"<code>{esc(record_id)}</code>"
        return f'<a class="record-ref" href="{esc(self.page_href(page, record_id))}"><code>{esc(record_id)}</code></a>'

    def state(self, kind: str) -> str:
        ext = self.site.config.extension
        table = ext.state_tables.get(kind) if ext is not None else None
        if table is None:
            raise BuildError(f"{self.page.slug}: unknown state table {kind}")
        records = [r for r in self.site.data.records if r.name == table.record_name]
        out = [f'<div class="table-wrap"><table class="state state-{kind}">', "<thead><tr>"]
        out += [f"<th>{esc(col.header)}</th>" for col in table.columns]
        out.append("</tr></thead><tbody>")
        for number, record in enumerate(records, 1):
            fields = record.fields
            record_id = fields.get("id") or f"{kind}-{number}"
            anchor = self.new_id(record_id)
            if anchor != record_id:
                raise BuildError(f"{self.page.slug}: duplicate state anchor {record_id}")
            cells = []
            for col in table.columns:
                if col.kind == "id":
                    cells.append(f"<code>{esc(record_id)}</code>")
                elif col.kind == "index":
                    cells.append(str(number))
                elif col.kind == "badge":
                    cells.append(self.badge(fields.get(col.field)))
                elif col.kind == "code":
                    cells.append(f'<code>{esc(fields.get(col.field, ""))}</code>')
                elif col.kind == "refs":
                    refs = [self.record_link(e) for e in fields.get(col.field, "").split(",") if e]
                    cells.append(" ".join(refs))
                else:
                    cells.append(esc(fields.get(col.field, "")))
            out.append(f'<tr id="{esc(record_id)}">' + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
        out.append("</tbody></table></div>")
        return "\n".join(out)

    def purpose_map(self) -> str:
        rows = []
        for number, entry in enumerate(self.site.config.purpose_map):
            slug, relative = entry["page"], entry["source"]
            if slug not in self.site.pages:
                raise BuildError(f"purpose map page is missing: {slug}")
            public_file(self.site.config, relative)
            rows.append(
                f'<details class="purpose-step" id="purpose-{number}"><summary>{esc(entry["purpose"])}</summary>'
                f'<p>{esc(entry["explanation"])}</p><p><a href="{esc(self.page_href(slug))}">처리 흐름 읽기</a>'
                f' · <a href="{esc(source_href(relative))}">근거 코드: {esc(relative)}</a></p></details>'
            )
        return '<section class="purpose-map" aria-label="목적에서 코드로 이어지는 지도">' + "".join(rows) + '</section>'

    def sources(self) -> str:
        out = ['<div class="table-wrap"><table class="sources">', "<thead><tr><th>문서</th><th>경로</th><th>SHA-256</th></tr></thead><tbody>"]
        for key, (rel, title) in self.site.config.documents.items():
            href = source_href(rel)
            out.append(
                f'<tr><td>{esc(title)}</td><td><a class="repo" href="{esc(href)}"><code>{esc(rel)}</code></a></td>'
                f"<td><code>{self.site.data.digests[key][:16]}</code></td></tr>"
            )
        out.append("</tbody></table></div>")
        return "\n".join(out)


# ---------------------------------------------------------------- graph publication


def validate_graph_links(graph: ArchGraph, config: WikiConfig, pages: Mapping[str, Page]) -> None:
    """Fail closed on wiki/source links; wiki fragments resolve after rendering.

    Source URLs use the same wiki-relative viewer convention as source_href().
    The Sites publisher additionally checks every link against its full manifest.
    """
    for node in graph.nodes:
        if href := node.links.get("wiki"):
            target = urlsplit(href)
            path = unquote(target.path)
            if not path.endswith(".html") or path[:-5] not in pages:
                raise BuildError(f"graph {node.id}: link to unknown wiki page {href}")
        if href := node.links.get("source"):
            target = urlsplit(href)
            path = unquote(target.path)
            prefix = "../source/"
            if not path.startswith(prefix) or not path.endswith(".html"):
                raise BuildError(f"graph {node.id}: source link is not an approved viewer URL: {href}")
            relative = path[len(prefix):-5]
            public = public_file(config, relative)
            if target.fragment and (
                not relative.endswith(".md")
                or unquote(target.fragment) not in markdown_ids(public.read_text(encoding="utf-8"))
            ):
                raise BuildError(f"graph {node.id}: source link {href} has no anchor")


def graph_fallback(graph: ArchGraph, *, id_prefix: str = "arch-graph") -> str:
    """Accessible, deterministic node/edge tables with real publication links.

    Shared by wiki and hub shells. Give each mount a unique URL-safe id_prefix;
    the viewer uses this existing details element for its table-mode toggle.
    """
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", id_prefix):
        raise BuildError("graph fallback requires a URL-safe id prefix")
    payload = graph.to_dict()
    node_ids = {node["id"]: f"{id_prefix}-node-{i}" for i, node in enumerate(payload["nodes"])}
    labels = {node["id"]: node["label"] for node in payload["nodes"]}
    lanes = {lane.id: lane.label for lane in graph.lanes}
    kinds = {kind.id: kind.label for kind in graph.node_kinds}
    edge_kinds = {kind.id: kind.label for kind in graph.edge_kinds}
    out = [
        '<details class="arch-graph-fallback" open><summary>구조 지도: 표로 읽기</summary>',
        f'<p>{esc(graph.title)} · 노드 {len(graph.nodes)}개 · 관계 {len(graph.edges)}개</p>',
        '<div class="table-wrap"><table><caption>노드와 공개 근거</caption>',
        '<thead><tr><th scope="col">노드</th><th scope="col">분류</th><th scope="col">상태</th>'
        '<th scope="col">설명·근거</th></tr></thead><tbody>',
    ]
    for node in payload["nodes"]:
        links = " · ".join(
            f'<a href="{esc(href)}">{esc({"wiki": "위키", "source": "근거", "page": "페이지"}[key])}</a>'
            for key, href in sorted(node["links"].items())
        )
        out.append(
            f'<tr id="{node_ids[node["id"]]}"><th scope="row">{esc(node["label"])}</th>'
            f'<td>{esc(lanes[node["lane"]])} · {esc(kinds[node["kind"]])}</td>'
            f'<td>{esc(node["status"])}</td><td>{esc(node["subtitle"])} {links}</td></tr>'
        )
    out += [
        '</tbody></table></div>',
        '<div class="table-wrap"><table><caption>연결 관계와 추출 근거</caption>',
        '<thead><tr><th scope="col">출발</th><th scope="col">도착</th><th scope="col">관계</th>'
        '<th scope="col">근거</th></tr></thead><tbody>',
    ]
    for edge in payload["edges"]:
        out.append(
            f'<tr><td><a href="#{node_ids[edge["source"]]}">{esc(labels[edge["source"]])}</a></td>'
            f'<td><a href="#{node_ids[edge["target"]]}">{esc(labels[edge["target"]])}</a></td>'
            f'<td>{esc(edge_kinds[edge["kind"]])} {esc(edge["label"])}</td><td>{esc(edge["evidence"])}</td></tr>'
        )
    out.append('</tbody></table></div>')
    if graph.notices:
        out.append('<ul class="arch-graph-notices">' + ''.join(f'<li>{esc(n)}</li>' for n in payload["notices"]) + '</ul>')
    out.append('</details>')
    return '\n'.join(out)


# ---------------------------------------------------------------- site assembly


def load_pages(config: WikiConfig) -> dict[str, Page]:
    group_of = {slug: group for group, slugs in config.groups for slug in slugs}
    order = config.nav_order()
    if "index" not in order:
        raise BuildError("wiki navigation requires an index page")
    if len(order) != len(set(order)) or any(not re.fullmatch(r"[a-z][a-z0-9-]*", slug) for slug in order):
        raise BuildError("navigation requires unique, URL-safe page slugs")
    if config.source.is_symlink() or any(path.is_symlink() for path in config.source.rglob("*")):
        raise BuildError("wiki source symlinks are not supported")
    found = sorted(p.stem for p in config.source.glob("*.md"))
    missing = [slug for slug in config.nav_order() if slug not in found]
    extra = [slug for slug in found if slug not in group_of]
    if missing or extra:
        raise BuildError(f"page sources missing {missing} or not in navigation {extra}")
    pages = {}
    for slug in config.nav_order():
        text = (config.source / f"{slug}.md").read_text(encoding="utf-8").replace("\r\n", "\n")
        first = next((line for line in text.split("\n") if line.startswith("# ")), None)
        if first is None:
            raise BuildError(f"{slug}: no '# ' title")
        title = first[2:].strip()
        label = config.labels.get(slug) or re.sub(r"\s*\([^)]*\)\s*$", "", title)
        page = Page(slug, text, title, label, group_of[slug])
        page.state_kinds = set(re.findall(r"^\{\{state:(\w+)\}\}$", text, re.M))
        page.acc_caps = {cap.strip() for cap in re.findall(r"^\{\{acceptance:([^}]+)\}\}$", text, re.M) if cap.strip()}
        pages[slug] = page
    return pages


def plain_text(fragment: str) -> str:
    text = re.sub(r"<(script|style|svg)\b.*?</\1>", " ", fragment, flags=re.S)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return re.sub(r"\s+", " ", text).strip()


def chrome(config: WikiConfig, page: Page, pages: dict[str, Page], digest: str) -> str:
    nav = []
    for group, slugs in config.groups:
        items = []
        for slug in slugs:
            current = ' aria-current="page"' if slug == page.slug else ""
            items.append(f'<li><a href="{slug}.html"{current}>{esc(pages[slug].label)}</a></li>')
        nav.append(f'<div class="nav-group"><h2>{esc(group)}</h2><ul>{"".join(items)}</ul></div>')
    crumbs = f'<a href="../../index.html">AgentFabric</a> › <a href="../index.html">{esc(config.title)}</a> › <a href="index.html">위키</a>'
    if page.slug != "index":
        crumbs += f" › <span>{esc(page.group)}</span> › <span aria-current=\"page\">{esc(page.label)}</span>"
    backlinks = sorted(
        (slug for slug in pages if page.slug in pages[slug].links_to and slug != page.slug),
        key=config.nav_order().index,
    )
    related = ""
    if backlinks:
        chips = "".join(f'<li><a href="{slug}.html">{esc(pages[slug].label)}</a></li>' for slug in backlinks)
        related = f'\n<section class="related"><h2 id="backlinks">이 페이지를 가리키는 문서</h2><ul class="chips">{chips}</ul></section>'
    graph_css = '\n<link rel="stylesheet" href="assets/arch-graph.css">' if page.graph_keys else ""
    graph_scripts = (
        '\n<script src="assets/arch-graph-data.js"></script><script src="assets/arch-graph.js"></script>'
        if page.graph_keys else ""
    )
    return f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<meta name="theme-color" content="#f5f6f3">
<title>{esc(page.label)} · {esc(config.title)} 위키</title>
<link rel="stylesheet" href="assets/wiki.css">{graph_css}
</head>
<body class="wiki" data-slug="{page.slug}">
<a class="skip" href="#content">본문으로</a>
<header class="topbar"><button class="nav-toggle" type="button" aria-label="메뉴" aria-expanded="false" aria-controls="sidebar">☰</button><a class="brand" href="index.html">{esc(config.title)} 위키</a>
<div class="search"><input id="wiki-search" name="wiki-search" type="search" placeholder="위키 검색… (/)" aria-label="위키 검색" autocomplete="off"><ol id="search-results" hidden></ol></div></header>
<div class="layout">
<nav class="sidebar" id="sidebar" aria-label="위키 목차">{"".join(nav)}</nav>
<main id="content" class="content"><nav class="breadcrumb" aria-label="위치">{crumbs}</nav>
<article class="page">
{page.body}{related}
</article>
<footer class="meta">정적 원본 digest <code>{digest}</code> · 런타임 관찰 시각: 이 페이지는 수집하지 않음</footer></main></div>
<script src="assets/search-index.js"></script><script src="assets/wiki.js"></script>{graph_scripts}
</body>
</html>
"""


def build(config: WikiConfig) -> dict[str, bytes]:
    """Return every generated file as {path relative to the wiki output directory: bytes}."""
    data = load_data(config)
    pages = load_pages(config)
    site = Site(config, data, pages)
    for slug in config.nav_order():
        page = pages[slug]
        renderer = Renderer(site, page)
        page.body = renderer.blocks(page.text.split("\n"))
    errors = []
    for page in pages.values():
        for slug, anchor, shown in page.refs:
            if anchor and unquote(anchor) not in pages[slug].ids:
                errors.append(f"{page.slug}: link {shown} has no anchor")
    if errors:
        raise BuildError("\n".join(sorted(set(errors))))

    hasher = hashlib.sha256()
    for key in config.documents:
        hasher.update(data.digests[key].encode())
    for path in sorted(config.source.rglob("*")):
        if path.is_file():
            hasher.update(path.relative_to(config.source).as_posix().encode())
            hasher.update(hashlib.sha256(path.read_bytes()).digest())
    digest = hasher.hexdigest()[:16]

    outputs: dict[str, bytes] = {}
    index = []
    for slug in config.nav_order():
        page = pages[slug]
        outputs[f"{slug}.html"] = chrome(config, page, pages, digest).encode("utf-8")
        index.append({
            "slug": slug,
            "title": page.label,
            "group": page.group,
            "headings": [{"id": anchor, "text": text} for anchor, text in page.headings],
            "text": plain_text(page.body),
        })
    script = "window.OPERATION_WIKI_INDEX = " + json.dumps(index, ensure_ascii=False, separators=(",", ":")) + ";\n"
    outputs["assets/search-index.js"] = script.encode("utf-8")
    for path in sorted(ASSETS.iterdir()):
        if path.is_file():
            outputs[f"assets/{path.name}"] = path.read_bytes()
    if site.graphs:
        payload = {key: graph.to_dict() for key, graph in sorted(site.graphs.items())}
        outputs["assets/arch-graph-data.js"] = js_assignment(payload, "OPERATION_ARCH_GRAPHS").encode("utf-8")
        for name in ("arch-graph.css", "arch-graph.js"):
            outputs[f"assets/{name}"] = (GRAPH_ASSETS / name).read_bytes()
    return outputs


def export_sources(config: WikiConfig) -> dict[str, bytes]:
    """Publish approved source as escaped text, not executable or transitive links."""
    outputs = {}
    for relative in config.public_sources:
        raw = public_file(config, relative).read_bytes()
        text = raw.decode("utf-8")
        ids: dict[int, str] = {}
        seen = set()
        if relative.endswith(".md"):
            for index, _, heading in heading_lines(text.splitlines()):
                heading = re.sub(r"\[\[([^]|]+)(?:\|([^]]+))?\]\]", lambda m: m[2] or m[1], heading)
                heading = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", heading)
                wanted = slugify(esc(heading))
                anchor, number = wanted, 2
                while anchor in seen:
                    anchor = f"{wanted}-{number}"
                    number += 1
                seen.add(anchor)
                ids[index] = anchor
        lines = [f'<span id="{ids[i]}"></span>' + esc(line) if i in ids else esc(line)
                 for i, line in enumerate(text.splitlines())]
        prefix = "../" * (len(Path(relative).parts))
        body = "\n".join(lines)
        page = f'''<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{esc(relative)} · {esc(config.title)} 근거</title>
<link rel="stylesheet" href="{prefix}wiki/assets/wiki.css"></head><body class="wiki">
<a class="skip" href="#content">본문으로</a><main id="content" class="source-document">
<nav aria-label="위치"><a href="{prefix}../index.html">AgentFabric</a> › <a href="{prefix}index.html">{esc(config.title)}</a> › <a href="{prefix}wiki/index.html">위키</a></nav>
<h1>{esc(relative)}</h1><p>이 파일만 명시적으로 선별한 공개 근거 사본입니다. 아래 경로와 링크 문법은 원문 텍스트이며 다른 파일을 자동 공개하지 않습니다.</p>
<p>SHA-256 <code>{hashlib.sha256(raw).hexdigest()}</code></p><pre><code>{body}</code></pre></main></body></html>
'''
        outputs[relative + ".html"] = page.encode("utf-8")
    return outputs
