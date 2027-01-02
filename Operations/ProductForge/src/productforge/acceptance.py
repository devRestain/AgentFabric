"""Read acceptance criteria from immutable Specs revisions (stdlib only)."""

from __future__ import annotations

from collections.abc import Collection, Iterable
import hashlib
import json
from pathlib import Path
import re
import subprocess
from typing import NotRequired, TypedDict
from urllib.parse import unquote

from productforge import records, spec_graph, spec_layout, specs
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
    live: NotRequired[str]  # the part of Verify that only the real environment shows; `verify` is then the test part


# The heading, or the opening words, of the part of a Verify that waits for the real environment.
_LIVE_PART = re.compile(r"(?:\*\*)?운영 승인 뒤 실제 (?:(?:운영 )?환경|확인)(?:(?:\*\*)?:(?:\*\*)?|에서는(?:\*\*)?)")
_QUOTED = re.compile(r'"[^"]*"|“[^”]*”|‘[^’]*’|\([^()]*\)')
_TEST_LABEL = re.compile(r"(?:\*\*)?시험 환경(?: 확인)?(?:\*\*)?:(?:\*\*)?")
LIVE_RULE = ("A Verify can end with a part for the real environment, which starts with `운영 승인 뒤 실제`. That part is checked with the "
             "owner after rollout and is outside this BUILD: build, test and judge the part before it, and report no finding or "
             "missing evidence for the real part. Never use real accounts, keys, services or devices for it.\n\n")


def live_part(verify: str) -> tuple[str, str]:
    """Split a Verify into what the test environment shows and what waits for the real one, if it has both.

    The heading follows the end of a sentence or a whole leading command. The same words inside a sentence, a code span,
    quotes or parentheses are ordinary text.
    """
    visible = _QUOTED.sub(lambda span: "_" * len(span[0]), _LITERAL.sub(lambda span: "_" * len(span[0]), verify))
    for match in _LIVE_PART.finditer(visible):
        test, live = verify[:match.start()].strip(), verify[match.end():].strip()
        ended = visible[:match.start()].rstrip().removesuffix("**").endswith((".", "!", "?")) or (
            (span := _INLINE_CODE.match(test)) is not None and span.end() == len(test))
        if ended and _TEST_LABEL.sub("", test, count=1).strip("* ") and live.strip("* "):
            return test, live
    return verify, ""


def live_rule(texts: Iterable[str]) -> str:
    """The rule for a prompt whose requirement text holds such a part."""
    return LIVE_RULE if any((match := _VERIFY.fullmatch(line)) and live_part(match[1].strip())[1]
                            for text in texts for line in text.splitlines()) else ""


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
    """For a spec tree with 개요.md, only mapped feature REQ files define acceptance."""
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
                    value, live = live_part(match[1].strip())
                    command, expected = _verification(value)
                    criteria[criterion].update(verify=value, command=command, expected=expected, **({"live": live} if live else {}))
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
    # Story links land beside spec/, not inside it.
    path = _resolve_link(f"spec/{source}", target)
    if path is None:
        return source if target.strip("<>").startswith("#") else None
    if not path.startswith("spec/") and not (path.startswith(f"{records.DIRECTORY}/") and records.STORY_FILE.fullmatch(Path(path).name)):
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


_INLINE_LIMIT = 16 * 1024


def _requirement_parts(text: str) -> tuple[str, dict[str, tuple[int, int]]]:
    """Return the core and the spans inside the (last) `## 세부` section."""
    lines = text.splitlines(keepends=True)
    spans = spec_graph.markdown_spans(lines)
    detail = next(((start, end) for start, end in spans.values()
                   if lines[start].rstrip() == "## 세부"), None)
    if detail is None:
        return text, {}
    start, end = detail
    return "".join(lines[:start]).rstrip("\r\n") + "\n", {
        anchor: span for anchor, span in spans.items() if start <= span[0] < end
    }


def requirement_material(files: list[tuple[str, bytes]], req_ids: list[str], *,
                         story_files: dict[str, bytes], contracts: dict[str, bytes]) -> dict:
    """Build a bounded reference packet per assigned REQ, without expanding linked REQs."""
    contents = dict(files)
    sections = mapped_sections(files, req_ids)
    graph, problems, _ = spec_graph._analyse(contents, story_files, contracts)
    by_path = {node.path: key for key, node in graph.nodes.items() if node.kind != "external"}
    delegations = spec_graph._external_delegations(contents)
    documents = {path: data.decode("utf-8", errors="replace").splitlines() for path, data in files}
    bodies = {key: sections.get(key, node.text) for key, node in graph.nodes.items() if node.kind == "req"}
    parts = {key: _requirement_parts(body) for key, body in bodies.items()}
    texts: dict[str, str] = {}
    refs: dict[str, dict[str, str]] = {}
    inline: dict[str, list[str]] = {}
    used_nodes: set[str] = set()

    def citations(key: str, text: str):
        path = graph.nodes[key].path
        for target in _section_targets(text, documents[path]):
            resolved = _linked_path(path, target)
            if resolved is None:
                continue
            _, mark, fragment = target.strip("<>").partition("#")
            anchor = unquote(fragment)
            if resolved.startswith(f"{records.DIRECTORY}/"):
                adr = by_path.get(resolved)
                if adr:
                    yield adr, ""
                continue
            if resolved not in contents or (mark and (resolved, anchor) not in graph.anchors):
                raise ValueError(f"spec/{path}: broken link: {target}")
            other = graph.anchors[resolved, anchor] if mark else by_path.get(resolved)
            if other:
                yield other, anchor
        for _, line in _markdown(text.splitlines())[0]:
            spans = [span for _, span in spec_graph._code(line)]
            spans += [(start, end) for start, end, _, _ in spec_graph._links(line)]
            for m in spec_graph._STORY.finditer(spec_graph._mask(line, spans)):
                if m[0] in graph.nodes:
                    yield m[0], ""

    for req in sections:
        via: dict[str, str] = {}
        inline_keys: list[str] = []
        refs[req], inline[req] = via, inline_keys
        visited: set[tuple[str, str, str, bool]] = set()

        def add(key: str, text: str, source: str, *, named: bool = True):
            texts[key] = text
            if key != req:
                via.setdefault(key, source)
                if named and len(text.encode("utf-8")) <= _INLINE_LIMIT and key not in inline_keys:
                    inline_keys.append(key)

        def include(key: str, anchor: str, source: str, *, scope: str, named: bool = True):
            state = (key, anchor, scope, named)
            if state in visited:
                return
            visited.add(state)
            used_nodes.add(key)
            node = graph.nodes[key]
            if node.kind == "req":
                core, detail = parts[key]
                if not anchor:
                    add(key, core, source, named=named)
                    for dep, fragment in citations(key, core):
                        follow(dep, fragment, key, scope)
                else:
                    include(key, "", source, scope=scope, named=named)
                if anchor in detail:
                    start, end = detail[anchor]
                    section_key = f"{key}#{anchor}"
                    section = "".join(bodies[key].splitlines(keepends=True)[start:end])
                    add(section_key, f"### spec/{node.path}#{anchor}\n\n{section}", source)
                    for dep, fragment in citations(key, section):
                        follow(dep, fragment, section_key, scope)
            elif node.kind == "rule":
                # Large rules stay on disk, split at H2s so a single activity result stays bounded.
                path = f"spec/{node.path}"
                text = node.text
                if len(text.encode("utf-8")) > _INLINE_LIMIT:
                    lines = text.splitlines(keepends=True)
                    starts = [(start, anchor) for anchor, (start, _) in spec_graph.markdown_spans(lines).items()
                              if lines[start].startswith("## ")]
                    if starts:
                        text = "".join(lines[:starts[0][0]])
                        for (start, sub), (end, _) in zip(starts, starts[1:] + [(len(lines), "")]):
                            add(f"{key}#{sub}", "".join(lines[start:end]), key, named=False)
                add(key, f"### {path}\n\n{text}", source, named=named and text == node.text)
                if scope == "assigned":
                    for dep, _ in citations(key, node.text):
                        if graph.nodes[dep].kind in ("rule", "external", "story"):
                            include(dep, "", key, scope=scope, named=False)
            elif node.kind == "external":
                pointer = graph.pointers[key]
                path = f"spec/{node.path}"
                if pointer not in contracts:
                    raise ValueError(f"{path}: {key} has no pinned excerpt for {pointer}")
                row = documents[node.path][node.line - 1]
                add(key, f"### {path} ({key})\n\n{row}", source, named=named)
                add(f"contract:{pointer}", f"### {pointer}\n\n{contracts[pointer].decode()}", key, named=False)
                contract = pointer.partition("/")[0]
                if contract in delegations:
                    add(f"delegation:{contract}", f"### {path} ({contract})\n\n" + "\n".join(delegations[contract]),
                        key, named=named)
                for dep in sorted(node.links):
                    if graph.nodes[dep].kind == "story":
                        include(dep, "", key, scope=scope, named=False)
            elif node.kind == "story":
                story = graph.stories[key]
                decision = story.sections.get("결정", "")
                if decision:
                    add(key, f"### {key}: {story.title}\n\n{decision.strip()}", source, named=named)
                    context = "".join(f"## {heading}\n{text}" for heading, text in story.sections.items()
                                      if heading not in {"결정", "바뀐 것"})
                    add(f"{key}:record", context, key, named=False)
                else:
                    add(key, f"### {key}\n\n{node.text}", source, named=named)

        def follow(key: str, anchor: str, source: str, scope: str):
            kind = graph.nodes[key].kind
            if kind == "req" and scope == "assigned":
                include(key, anchor, source, scope=scope if key == req else "reference")
            elif kind == "rule" or (scope == "assigned" and kind in ("external", "story")):
                include(key, "", source, scope=scope)

        include(req, "", req, scope="assigned")
        # A linked parent section already contains its linked subsections.
        for key in list(via):
            rid, _, anchor = key.partition("#")
            if rid not in parts or anchor not in parts[rid][1]:
                continue
            start, end = parts[rid][1][anchor]
            if home := next((f"{rid}#{parent}" for parent, (s, e) in parts[rid][1].items()
                             if s < start and end <= e and f"{rid}#{parent}" in via), None):
                del via[key]
                for child, source in via.items():
                    if source == key:
                        via[child] = home
        inline[req] = [key for key in inline_keys if key in via]

    paths = {graph.nodes[key].path for key in used_nodes}
    for problem in problems:
        if problem.rule in ("a", "f") and (problem.node in used_nodes or (not problem.node and problem.path in paths)):
            raise ValueError(f"spec/{problem.path}: {problem.message}")
    return {"texts": texts, "links": refs, "inline": inline}


def select_requirements(material: dict, req_ids: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    """Partition one copy of each linked passage into inline and on-disk material."""
    texts = material["texts"]
    selected = {req: texts[req] for req in req_ids}
    via: dict[str, str] = {}
    seen = set(selected)
    for req, core in selected.items():
        for key, source in material["links"][req].items():
            via.setdefault(key, source)
        chunks = [core]
        remaining = _INLINE_LIMIT
        for key in material["inline"][req]:
            if key in seen:
                continue
            text = texts[key]
            if key.startswith("REQ-") and "#" not in key:
                text = "### Reference only; does not expand the assignment or write scope\n\n" + text
            size = len(text.encode()) + 2
            if size <= remaining:
                remaining -= size
                seen.add(key)
                chunks.append(text)
        selected[req] = "\n\n".join(text.rstrip("\r\n") for text in chunks)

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
