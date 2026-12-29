"""Read acceptance criteria from immutable Specs revisions (stdlib only)."""

from __future__ import annotations

from collections.abc import Collection
import hashlib
import json
from pathlib import Path
import posixpath
import re
import subprocess
from typing import TypedDict
from urllib.parse import unquote

from productforge import spec_graph, spec_layout, specs
from productforge.config import validate_project_id
from productforge.specs import (
    _DEFINITION, _INLINE_CODE, _INLINE_LINK, _definitions, _link_targets, _markdown, _resolve_link,
)

_ID = r"[1-9][0-9]*"
_REQ = re.compile(rf"# (REQ-({_ID})): (\S.*)")
_AC = re.compile(rf"- (AC-({_ID})-({_ID})): (\S.*)")
_VERIFY = re.compile(r" {2,}- Verify: (.*)")
_REF_LABEL = re.compile(r"\[([^\[\]]+)\]")
# A backslash escape or a code span, whichever starts first (no escapes inside code).
_LITERAL = re.compile(r"\\[!-/:-@\[-`{-~]|" + _INLINE_CODE.pattern)


class Criterion(TypedDict):
    id: str
    req: str
    text: str
    verify: str
    command: str | None
    expected: str


def description(ac: Criterion) -> str:
    """Bind the exact parsed criterion and its verification in a bounded WorkSpec description."""
    pair = json.dumps([ac["id"], ac["text"], ac["verify"]], ensure_ascii=False, separators=(",", ":"))
    return f"{ac['id']}: sha256:{hashlib.sha256(pair.encode('utf-8')).hexdigest()}"


def _verification(value: str) -> tuple[str | None, str]:
    span = _INLINE_CODE.match(value)
    text = span[2] if span else ""
    if text[0:1] == text[-1:] == " ":  # Markdown's padding for a span that starts or ends with a backtick
        text = text[1:-1]
    if text.startswith("$ "):
        command = text[2:]
        if not command.strip():
            raise ValueError("Verify: empty marked command")
        return command, value[span.end():].strip() or "exit 0"
    return None, value


def authority_layout(files: list[tuple[str, bytes]]) -> spec_layout.SpecLayout | None:
    """Return the parsed layout when sliced (features carry authority), else None."""
    contents = dict(files)
    if spec_layout.OUTLINE_PATH not in contents:
        return None
    layout = spec_layout.parse(contents)
    return layout if layout.sliced else None


def acceptance_sources(files: list[tuple[str, bytes]]) -> list[tuple[str, bytes]]:
    """For a spec tree with Outline.md, only mapped feature REQ files define acceptance."""
    contents = dict(files)
    if spec_layout.OUTLINE_PATH not in contents:
        return files
    layout = spec_layout.parse(contents)
    sources: list[tuple[str, bytes]] = []
    for feat in layout.features:
        if feat.authority == "target" and not feat.req_files:
            # Untouched or pointer-only target feature: validate locator if not marked untouched.
            doc_text = contents[feat.document].decode("utf-8")
            if not spec_layout.is_untouched_feature_text(doc_text):
                authority = specs.feature_authority(contents, feat.id)
                if not authority or authority["authority"] != "target" or not authority.get("locator"):
                    raise ValueError(f"spec/{feat.document}: target feature requires a validated Target locator")
            continue
        if not feat.req_files and layout.sliced:
            raise ValueError(f"spec/{feat.document}: expected REQ files or target authority")
        for rpath in feat.req_files:
            sources.append((rpath, contents[rpath]))
    return sources


def parse_acceptance(files: list[tuple[str, bytes]]) -> dict[str, Criterion]:
    """Parse gate.py's Markdown grammar, rejecting ambiguous/incomplete records.

    File names are relative to spec/. Fenced examples cannot define criteria.
    Errors are reported together as ValueError; no criterion is silently lost.
    """
    criteria: dict[str, Criterion] = {}
    requirements: dict[str, list[str]] = {}
    problems: list[str] = []
    sources = acceptance_sources(files)
    for name, content in sources:
        if not name.endswith(".md"):
            continue
        try:
            lines = content.decode("utf-8").splitlines()
        except UnicodeDecodeError:
            problems.append(f"spec/{name}: Markdown must be UTF-8")
            continue
        requirement = criterion = None
        fence = None
        for number, line in enumerate(lines, 1):
            location = f"spec/{name}:{number}"
            marker = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
            if fence is not None:
                if (marker and marker[1][0] == fence[0]
                        and len(marker[1]) >= len(fence) and not marker[2].strip()):
                    fence = None
                continue
            if marker:
                fence = marker[1]
                continue
            match = _REQ.fullmatch(line)
            if match:
                requirement, criterion = match[1], None
                if requirement in requirements:
                    problems.append(f"{location}: duplicate {requirement}")
                else:
                    requirements[requirement] = []
                continue
            match = _AC.fullmatch(line)
            if match:
                criterion = match[1]
                if requirement != f"REQ-{match[2]}":
                    problems.append(f"{location}: {criterion} has no matching parent REQ")
                elif criterion in criteria:
                    problems.append(f"{location}: duplicate {criterion}")
                else:
                    requirements[requirement].append(criterion)
                    criteria[criterion] = Criterion(id=criterion, req=requirement, text=match[4],
                                                    verify="", command=None, expected="")
                continue
            match = _VERIFY.fullmatch(line)
            if match:
                if criterion not in criteria:
                    problems.append(f"{location}: Verify has no matching AC")
                elif criteria[criterion]["verify"]:
                    problems.append(f"{location}: duplicate Verify for {criterion}")
                elif not match[1].strip().strip("` "):
                    problems.append(f"{location}: empty Verify for {criterion}")
                else:
                    value = match[1].strip()
                    command, expected = _verification(value)
                    criteria[criterion].update(verify=value, command=command, expected=expected)
                continue
            if re.match(r"\s*#{1,6}\s*REQ-", line):
                problems.append(f"{location}: malformed REQ heading")
                requirement = criterion = None
            elif re.match(r"\s*[-*+]\s*AC-", line):
                problems.append(f"{location}: malformed AC")
                criterion = None
            elif re.match(r"\s*[-*+]\s*Verify\s*:", line):
                problems.append(f"{location}: malformed Verify")
            elif re.match(r"#\s", line):
                requirement = criterion = None
            elif line and not line[0].isspace():
                criterion = None
        if fence is not None:
            problems.append(f"spec/{name}: unclosed code fence")
    if not requirements and (sources or authority_layout(files) is None):
        problems.append("spec/: no requirements found")
    for requirement, children in requirements.items():
        if not children:
            problems.append(f"{requirement}: no acceptance criteria")
    for criterion, record in criteria.items():
        if not record["verify"]:
            problems.append(f"{criterion}: missing non-empty Verify")
    if problems:
        raise ValueError("\n".join(problems))
    return criteria


def _label(text: str) -> str:
    """Matching form of a reference label: case folded, Markdown whitespace collapsed."""
    return re.sub(r"[ \t\r\n]+", " ", text).strip(" ").casefold()


def _paragraphs(visible: list[tuple[int, str]]) -> list[str]:
    """Join adjacent non-blank lines, since a link label may wrap."""
    blocks: list[str] = []
    previous = None
    for number, line in visible:
        if not line.strip():
            continue
        if previous == number - 1:
            blocks[-1] += "\n" + line
        else:
            blocks.append(line)
        previous = number
    return blocks


def _reference_labels(text: str, defined: Collection[str]) -> set[str]:
    """Reference link labels used by one Markdown paragraph outside inline code."""
    masked = _LITERAL.sub(lambda literal: "c" * len(literal[0]), text)
    used: set[str] = set()
    stack: list[tuple[int, bool, bool]] = []  # (open_index, is_image, active)

    def deactivate_links() -> None:
        stack[:] = [(pos, img, act and img) for pos, img, act in stack]

    def record(name: str, is_image: bool) -> bool:
        label = _label(name)
        if label not in defined:
            return False
        used.add(label)
        if not is_image:
            deactivate_links()
        return True

    index = 0
    while index < len(masked):
        char = masked[index]
        if char == "[":
            stack.append((index, index > 0 and masked[index - 1] == "!", True))
            index += 1
            continue
        if char != "]":
            index += 1
            continue
        inline = _INLINE_LINK.match(masked, index)
        if not stack:
            index = inline.end() if inline else index + 1
            continue
        open_pos, is_image, active = stack.pop()
        if inline:
            if active and not is_image:
                deactivate_links()
            index = inline.end()
            continue
        if not active:
            index += 1
            continue
        if masked.startswith("[]", index + 1):
            record(text[open_pos + 1:index], is_image)
            index += 3
            continue
        following = _REF_LABEL.match(masked, index + 1)
        if following:
            if record(text[following.start(1):following.end(1)], is_image):
                index = following.end()
            else:
                index += 1
            continue
        record(text[open_pos + 1:index], is_image)
        index += 1
    return used


def _section_targets(section: str, document: list[str]) -> list[str]:
    """Link targets of a chunk, including the reference definitions it uses."""
    visible = [item for item in _markdown(section.splitlines())[0]
               if not _DEFINITION.fullmatch(_INLINE_CODE.sub("code", item[1]))]
    defined: dict[str, str] = {}
    for label, line in _definitions(document).items():
        defined.setdefault(_label(label), line)
    used = ({label for block in _paragraphs(visible) for label in _reference_labels(block, defined)}
            if defined else set())
    definitions = [(0, line) for label, line in defined.items() if label in used]
    return [target for _, target in _link_targets(visible + definitions)]


def _linked_path(source: str, target: str) -> str | None:
    # Relative ADR links land beside spec/, not inside it.
    path = _resolve_link(f"spec/{source}", target)
    if path is None:
        return source if target.strip("<>").startswith("#") else None
    if not path.startswith("spec/") and not re.fullmatch(rf"decisions/ADR-{_ID}\.md", path):
        raise ValueError(f"spec/{source}: link leaves spec/: {target}")
    return path.removeprefix("spec/")


def mapped_sections(files: list[tuple[str, bytes]], req_ids: list[str]) -> dict[str, str]:
    """Exact mapped REQ Markdown (body after front matter), checking UTF-8 and fences."""
    contents = dict(files)
    layout = spec_layout.parse(contents)
    requested = dict.fromkeys(req_ids)
    sections: dict[str, str] = {}
    problems: list[str] = []
    for req in requested:
        rpath = layout.req_path(req)
        if rpath is None or rpath not in contents:
            problems.append(f"Missing cited requirement: {req}")
            continue
        try:
            text = contents[rpath].decode("utf-8")
        except UnicodeDecodeError:
            problems.append(f"spec/{rpath}: Markdown must be UTF-8")
            continue
        raw_lines = text.splitlines(keepends=True)
        if raw_lines and raw_lines[0].rstrip("\r\n") == "---":
            close = next((i for i in range(1, len(raw_lines)) if raw_lines[i].rstrip("\r\n") == "---"), None)
            body = "".join(raw_lines[close + 1:]) if close is not None else text
        else:
            body = text
        lines = body.splitlines()
        visible, unclosed = _markdown(lines)
        if unclosed:
            problems.append(f"spec/{rpath}: unclosed code fence")
        if not any((m := _REQ.fullmatch(line)) and m[1] == req for _, line in visible):
            problems.append(f"spec/{rpath}: missing '# {req}: <title>' heading")
        sections[req] = body.lstrip("\r\n")
    if problems:
        raise ValueError("\n".join(problems))
    return {req: sections[req] for req in requested}


def _split_req_body(text: str) -> tuple[str, str, dict[str, str], dict[str, tuple[int, int, bool]]]:
    """Split a REQ document into (core_above_detail, detail_intro, {anchor: section_text}, {anchor: (start, end, is_container)}).

    If `## 세부` has heading subsections (`### ...` / `#### ...`), each subsection is keyed by
    its heading anchor so BUILD inlines only sections actually linked by the task and indexes
    the rest on demand without duplicating nested `###`/`####` text.
    """
    lines = text.splitlines(keepends=True)
    spans = spec_graph.markdown_spans(lines)
    visible, _ = spec_graph._visible([l.rstrip("\r\n") for l in lines])
    detail_idx = next((n - 1 for n, line in visible if re.fullmatch(r"## 세부\s*", line.rstrip())), None)
    if detail_idx is None:
        return text, "", {}, {}
    core = "".join(lines[:detail_idx]).rstrip("\n") + "\n"
    sub_spans: list[tuple[int, int, str]] = []
    for anchor, (start, end) in spans.items():
        if start > detail_idx:
            sub_spans.append((start, end, anchor))
    sub_spans.sort()
    if not sub_spans:
        return text, "", {}, {}
    intro = "".join(lines[detail_idx + 1:sub_spans[0][0]]).strip()
    subsections = {anchor: "".join(lines[start:end]).strip() + "\n" for start, end, anchor in sub_spans}
    meta: dict[str, tuple[int, int, bool]] = {}
    for start, end, anchor in sub_spans:
        has_child = any(s > start and e <= end for s, e, _ in sub_spans)
        meta[anchor] = (start, end, has_child)
    return core, intro, subsections, meta


def requirement_material(files: list[tuple[str, bytes]], req_ids: list[str], *,
                         adrs: dict[str, bytes], contracts: dict[str, bytes]) -> dict:
    """Keep one copy of each reachable rule and the edges needed by individual BUILD tasks.

    Target REQs inline their core AC/Verify, directly linked `## 세부` subsections (or whole
    `## 세부` when unsplit/unlinked), linked `기준` (and transitive `기준`), external `X-<n>`
    rows (+ `위임:`), and cited accepted ADR decisions. Cross-REQ `#anchor` links inline leaf
    sections directly and index whole container chapters (`###` with `####` children) on demand
    alongside remaining sections and contract excerpts.
    """
    contents = dict(files)
    sections = mapped_sections(files, req_ids)
    graph, problems, _ = spec_graph._analyse(contents, adrs, contracts)
    delegations = spec_graph._external_delegations(contents)

    req_parts: dict[str, tuple[str, str, dict[str, str], dict[str, tuple[int, int, bool]]]] = {}
    for id, node in graph.nodes.items():
        if node.kind == "req" and node.path in contents:
            raw = contents[node.path].decode("utf-8", errors="replace")
            try:
                _, body, _ = spec_layout.split_front_matter(node.path, raw)
            except ValueError:
                body = raw
            req_parts[id] = _split_req_body(body.lstrip("\n"))

    texts: dict[str, str] = {}
    links: dict[str, list[str]] = {}
    direct: dict[str, list[str]] = {}
    node_path_by_key: dict[str, str] = {}

    def _source_doc_lines(path: str) -> list[str]:
        return contents[path].decode("utf-8").splitlines()

    def _resolve_chunk_deps(source_path: str, chunk_text: str, source_key: str) -> list[tuple[str, bool]]:
        deps: list[tuple[str, bool]] = []
        seen_local: set[tuple[str, bool]] = set()
        source_req = source_key.partition("#")[0]

        def emit(dep_key: str, inline_flag: bool) -> None:
            if dep_key == source_key:
                return
            pair = (dep_key, inline_flag)
            if pair not in seen_local:
                seen_local.add(pair)
                deps.append(pair)

        for target in _section_targets(chunk_text, _source_doc_lines(source_path)):
            path = _linked_path(source_path, target)
            if path is None:
                continue
            _, mark, fragment = target.strip("<>").partition("#")
            anchor = unquote(fragment)
            if path.startswith("decisions/"):
                adr_id = posixpath.basename(path).removesuffix(".md")
                if adr_id in graph.nodes:
                    emit(adr_id, True)
                continue
            if path not in contents:
                raise ValueError(f"spec/{source_path}: broken link: {target}")
            if mark and (path, anchor) not in graph.anchors:
                raise ValueError(f"spec/{source_path}: broken link: {target}")
            target_node_id = graph.anchors[path, anchor] if mark else next(
                (nid for nid, n in graph.nodes.items() if n.path == path and n.kind != "external"), None,
            )
            if target_node_id is None:
                continue
            tnode = graph.nodes[target_node_id]
            if tnode.kind in ("outline", "feature"):
                continue
            if tnode.kind == "rule":
                emit(target_node_id, True)
            elif tnode.kind == "external":
                emit(target_node_id, True)
            elif tnode.kind == "req":
                _, _, subs, meta = req_parts[target_node_id]
                if mark and anchor in subs:
                    _, _, is_container = meta[anchor]
                    # Specific leaf subsections inline directly; whole container chapters
                    # (### with #### children) are indexed on demand like separate detail docs.
                    emit(f"{target_node_id}#{anchor}", not is_container)
                else:
                    is_foreign = (
                        source_req in graph.nodes
                        and tnode.feature != graph.nodes[source_req].feature
                    )
                    emit(target_node_id, is_foreign)
            else:
                emit(target_node_id, False)

        # Plain ADR citations in the chunk.
        for _, line in _markdown(chunk_text.splitlines())[0]:
            codes = [span for _, span in spec_graph._code(line)]
            inlines = [(s, e) for s, e, _, _ in spec_graph._links(line)]
            masked = spec_graph._mask(line, [*codes, *inlines])
            for m in spec_graph._ADR.finditer(masked):
                if m[0] in graph.nodes:
                    emit(m[0], True)
        return deps

    def _top_level_anchors(meta: dict[str, tuple[int, int, bool]]) -> list[str]:
        """Anchors in `## 세부` not contained inside another subsection (avoids duplicating ###/####)."""
        ordered = sorted(meta.items(), key=lambda item: (item[1][0], -item[1][1]))
        top: list[str] = []
        max_end = -1
        for anc, (start, end, _) in ordered:
            if start >= max_end:
                top.append(anc)
                max_end = end
        return top

    pending: list[str] = list(sections)
    for key in pending:
        if key in texts:
            continue
        links[key] = []
        direct[key] = []
        if "#" in key and key.partition("#")[0] in req_parts:
            rid, _, anchor = key.partition("#")
            node = graph.nodes[rid]
            node_path_by_key[key] = node.path
            _, _, subs, _ = req_parts[rid]
            sec_text = subs[anchor]
            texts[key] = f"### spec/{node.path}#{anchor}\n\n{sec_text}"
            for dep, named in _resolve_chunk_deps(node.path, sec_text, key):
                if dep not in links[key]:
                    links[key].append(dep)
                    pending.append(dep)
                if named and dep in graph.nodes and graph.nodes[dep].kind == "rule":
                    direct[key].append(dep)
            continue

        node = graph.nodes[key]
        node_path_by_key[key] = node.path
        path = node.path if node.kind == "adr" else f"spec/{node.path}"
        if node.kind == "req":
            core, intro, subs, meta = req_parts[key]
            core_deps = _resolve_chunk_deps(node.path, core, key)
            own_linked_subs = [dep for dep, _ in core_deps if dep.startswith(f"{key}#")]
            if not subs or (key in sections and not own_linked_subs):
                texts[key] = sections.get(key, node.text)
                chunk_deps = _resolve_chunk_deps(node.path, texts[key], key)
            else:
                texts[key] = (core.rstrip() + "\n\n## 세부\n\n" + intro + "\n") if intro else core
                chunk_deps = core_deps
                # Expose top-level unlinked subsections via index.tsv without duplicating nested children.
                for anc in _top_level_anchors(meta):
                    sub_key = f"{key}#{anc}"
                    if sub_key not in links[key]:
                        links[key].append(sub_key)
                        pending.append(sub_key)
            for dep, named in chunk_deps:
                if dep not in links[key]:
                    links[key].append(dep)
                    pending.append(dep)
                dep_base = dep.partition("#")[0]
                dep_node = graph.nodes.get(dep_base)
                if named and (
                    (dep_node is not None and dep_node.kind == "rule")
                    or (key in sections and (
                        "#" in dep
                        or (dep_node is not None and (
                            dep_node.kind in ("external", "adr")
                            or (dep_node.kind == "req" and dep_node.feature != node.feature)
                        ))
                    ))
                ):
                    direct[key].append(dep)
        elif node.kind == "external":
            pointer = graph.pointers[key]
            if pointer not in contracts:
                raise ValueError(f"{path}: {key} has no pinned excerpt for {pointer}")
            row = contents[node.path].decode("utf-8").splitlines()[node.line - 1]
            texts[key] = f"### {path} ({key})\n\n{row}"
            excerpt = f"contract:{pointer}"
            texts[excerpt] = f"### {pointer}\n\n{contracts[pointer].decode('utf-8')}"
            links[excerpt] = []
            links[key].append(excerpt)
            contract = pointer.partition("/")[0]
            if contract in delegations:
                rest = f"delegation:{contract}"
                texts[rest] = f"### {path} ({contract})\n\n" + "\n".join(delegations[contract])
                links[rest] = []
                links[key].append(rest)
                direct[key].append(rest)
            for dep in sorted(node.links):
                if graph.nodes[dep].kind == "adr":
                    links[key].append(dep)
                    pending.append(dep)
        elif node.kind == "adr":
            lines, end, fields, _ = specs._decision_frontmatter(f"{key}.md", node.text.encode("utf-8"))
            if "decision" in fields:
                start = next(i for i, line in enumerate(lines) if line.startswith("decision:"))
                stop = next(i for i in range(start + 1, end + 1) if lines[i] and not lines[i][0].isspace())
                texts[key] = f"### {key}\n\n" + "\n".join(lines[start:stop])
                record = f"{key}:record"
                texts[record] = "\n".join(lines[:start] + lines[stop:])
                links[record] = []
                links[key].append(record)
            else:
                texts[key] = f"### {key}\n\n{node.text}"
        elif node.kind == "rule":
            rule_bytes = len(node.text.encode("utf-8"))
            if rule_bytes > 16 * 1024:
                # Oversize rule: keep off-prompt in references/ (split by `## ` when multi-section).
                rlines = node.text.splitlines(keepends=True)
                rvis, _ = spec_graph._visible([l.rstrip("\r\n") for l in rlines])
                h2_starts = [n - 1 for n, line in rvis if line.startswith("## ")]
                if h2_starts:
                    texts[key] = "".join(rlines[:h2_starts[0]]).strip() + "\n"
                    for idx, s in enumerate(h2_starts):
                        e = h2_starts[idx + 1] if idx + 1 < len(h2_starts) else len(rlines)
                        sec = "".join(rlines[s:e]).strip() + "\n"
                        sec_title = rlines[s].lstrip("#").strip()
                        sec_key = f"{key}#{spec_graph._slug(sec_title) or idx + 1}"
                        texts[sec_key] = sec
                        links[sec_key] = []
                        if sec_key not in links[key]:
                            links[key].append(sec_key)
                else:
                    texts[key] = node.text
            else:
                texts[key] = node.text
            for dep, named in _resolve_chunk_deps(node.path, node.text, key):
                if dep not in links[key]:
                    links[key].append(dep)
                    pending.append(dep)
        else:
            texts[key] = f"### {path} ({key})\n\n{node.text}"

    paths = set(node_path_by_key.values())
    for problem in problems:
        if problem.rule in ("a", "f") and (problem.node in texts or (not problem.node and problem.path in paths)):
            raise ValueError(f"spec/{problem.path}: {problem.message}")

    def _dedup_inline(items: list[str]) -> list[str]:
        """Drop `#anchor` subsections whose line span is already covered by an enclosing inline `#anchor`."""
        spans_by_req: dict[str, list[tuple[int, int, str]]] = {}
        for item in items:
            if "#" in item:
                rid, _, anc = item.partition("#")
                if rid in req_parts and anc in req_parts[rid][3]:
                    s, e, _ = req_parts[rid][3][anc]
                    spans_by_req.setdefault(rid, []).append((s, e, item))
        drop: set[str] = set()
        for entries in spans_by_req.values():
            for s1, e1, k1 in entries:
                for s2, e2, k2 in entries:
                    if k1 != k2 and s1 <= s2 and e2 <= e1:
                        drop.add(k2)
        return [item for item in items if item not in drop]

    inline: dict[str, list[str]] = {}
    for req in sections:
        rules: dict[str, None] = {}
        for dep in direct[req]:
            base_id = dep.partition("#")[0]
            if base_id in graph.nodes and graph.nodes[base_id].kind == "rule" and len(graph.nodes[base_id].text.encode("utf-8")) > 16 * 1024:
                continue
            rules[dep] = None
        queue = list(rules)
        while queue:
            item = queue.pop(0)
            base_id = item.partition("#")[0]
            kind = graph.nodes[base_id].kind if base_id in graph.nodes else ""
            if "#" in item or kind == "req":
                for dep in direct.get(item, ()):
                    if dep not in rules and dep in graph.nodes and graph.nodes[dep].kind == "rule":
                        if len(graph.nodes[dep].text.encode("utf-8")) <= 16 * 1024:
                            rules[dep] = None
                            queue.append(dep)
            elif kind == "external":
                for dep in direct.get(item, ()):
                    if dep not in rules:
                        rules[dep] = None
                        queue.append(dep)
        inline[req] = _dedup_inline(list(rules))
    return {"texts": texts, "links": links, "inline": inline}


def select_requirements(material: dict, req_ids: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    """Partition the reachable rules into inline sections and an indexed reference packet."""
    texts = material["texts"]
    selected = {req: texts[req] for req in req_ids}
    via = dict.fromkeys(selected)
    pending = list(selected)
    for source in pending:
        for key in material["links"][source]:
            if key not in via:
                via[key] = source
                pending.append(key)

    seen = set(selected)
    for req in selected:
        parts = [selected[req]]
        for key in material["inline"][req]:
            if key in seen:
                continue
            seen.add(key)
            text = texts[key]
            if key.startswith("REQ-") and "#" not in key:
                text = "### Reference only; does not expand the assignment or write scope\n\n" + text
            parts[-1] = parts[-1].rstrip("\r\n")
            parts.append(text)
        selected[req] = "\n\n".join(parts)

    files, index = {}, []
    for key, source in via.items():
        if key in seen:
            continue
        name = f"{len(files) + 1:03}.md"
        files[name] = texts[key]
        index.append(f"{key}\t{name}\t{source}\n")
    if index:
        files["index.tsv"] = "item\tfile\tvia\n" + "".join(index)
    return selected, files


def load_spec_files(specs_repo: Path, sha: str, project: str) -> list[tuple[str, bytes]]:
    """Read Markdown blobs at an exact commit without consulting the checkout."""
    validate_project_id(project)
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
        raise ValueError("sha: expected a full 40-hex commit SHA")

    def git(*args: str) -> bytes:
        result = subprocess.run(["git", "--no-replace-objects", "-C", str(specs_repo), *args],
                                stdin=subprocess.DEVNULL, capture_output=True, check=False)
        if result.returncode:
            raise ValueError("Cannot read Specs commit: " + result.stderr.decode("utf-8", errors="replace").strip())
        return result.stdout

    prefix = f"{project}/spec/"
    if git("show", "--no-patch", "--format=%H", sha).strip() != sha.lower().encode("ascii"):
        raise ValueError("sha: expected a commit object")
    entries = git("ls-tree", "-r", "-z", "--full-tree", sha, "--", prefix)
    files = []
    for entry in entries.split(b"\x00"):
        if not entry:
            continue
        metadata, raw_name = entry.split(b"\t", 1)
        name = raw_name.decode("utf-8")
        if not name.endswith(".md"):
            continue
        mode, kind, _oid = metadata.split()
        if mode not in {b"100644", b"100755"} or kind != b"blob":
            raise ValueError(f"{name}: expected an ordinary Markdown file")
        files.append((name.removeprefix(prefix), git("show", f"{sha}:{name}")))
    if not files:
        raise ValueError(f"{prefix}: no Markdown files at {sha}")
    return sorted(files)
