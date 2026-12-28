"""Read acceptance criteria from immutable Specs revisions (stdlib only)."""

from __future__ import annotations

from collections.abc import Collection
import hashlib
import json
from pathlib import Path
import re
import subprocess
from typing import TypedDict
from urllib.parse import unquote

from productforge import spec_graph, specs
from productforge.config import validate_project_id
from productforge.specs import (
    _DEFINITION, _INLINE_CODE, _INLINE_LINK, _definitions, _link_targets, _markdown, _resolve_link,
    FEATURE_MAP_PATH, feature_requirements_path,
)

_ID = r"[1-9][0-9]*"
_REQ = re.compile(rf"## (REQ-({_ID})): (\S.*)")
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


def authority_map(files: list[tuple[str, bytes]]) -> dict | None:
    """Return the opted-in feature map, without tightening other map readers."""
    content = dict(files).get(FEATURE_MAP_PATH)
    if content is None or "목표 권위".encode() not in content:
        return None
    text = content.decode("utf-8")
    if not any(re.match(r"\s*\|\s*기능\s*\|", line) and "목표 권위" in [cell.strip() for cell in line.split("|")]
               for _, line in _markdown(text.splitlines())[0]):
        return None
    return specs.parse_feature_map_text(text)


def pointer_stub(text: str) -> bool:
    """A stub points back to its feature index, where the target locator lives."""
    lines = [line for line in text.splitlines() if line.strip()]
    return (len(lines) == 2 and re.fullmatch(r"# \S.*", lines[0]) is not None
            and re.fullmatch(r"\[[^\[\]]+\]\(index\.md\)", lines[1]) is not None)


class _MarkdownTree:
    """Project-tree reader over the ordinary Markdown blobs already loaded at a pin."""

    def __init__(self, contents: dict[str, bytes]):
        self.files = {f"spec/{path}": data for path, data in contents.items()}

    def blob(self, path: str) -> bytes:
        if path not in self.files:
            raise ValueError(f"{path}: missing ordinary Markdown blob")
        return self.files[path]


def acceptance_sources(files: list[tuple[str, bytes]]) -> list[tuple[str, bytes]]:
    """For an opted-in map, only mapped requirements can define acceptance."""
    index = authority_map(files)
    if index is None:
        return files
    contents = dict(files)
    sources = []
    for row in index["features"]:
        name = feature_requirements_path(row["id"])
        content = contents.get(name)
        if content is None:
            raise ValueError(f"spec/{name}: missing ordinary requirements file")
        if pointer_stub(content.decode("utf-8")):
            authority = specs.feature_authority(_MarkdownTree(contents), row["id"])
            if not authority or authority["authority"] != "target" or not authority.get("locator"):
                raise ValueError(f"spec/{name}: pointer requires a validated target locator")
            continue
        if not any(_REQ.fullmatch(line) for _, line in _markdown(content.decode("utf-8").splitlines())[0]):
            raise ValueError(f"spec/{name}: expected requirements or a validated target pointer")
        sources.append((name, content))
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
            elif re.match(r"#{1,2}\s", line):
                requirement = criterion = None
            elif line and not line[0].isspace():
                criterion = None
        if fence is not None:
            problems.append(f"spec/{name}: unclosed code fence")
    if not requirements and (sources or authority_map(files) is None):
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
    """Link targets of a chunk, including the reference definitions it uses.

    Definitions may sit anywhere in the document, so one counts only when the
    chunk names its label, not merely because it falls inside the chunk.
    """
    visible = [item for item in _markdown(section.splitlines())[0]
               if not _DEFINITION.fullmatch(_INLINE_CODE.sub("code", item[1]))]
    defined: dict[str, str] = {}
    for label, line in _definitions(document).items():
        defined.setdefault(_label(label), line)  # the first definition wins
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


def _check_details(contents: dict[str, bytes], source: str, fid: str, section: str,
                   problems: list[str]) -> None:
    """Validate local files at a historical authority pin, without loading a BUILD context."""
    prefix = f"features/{fid}/details/"
    pending = [(source, section)]
    details: dict[str, str] = {}
    for name, text in pending:  # grows while details link further details
        for target in _section_targets(text, contents[name].decode("utf-8").splitlines()):
            try:
                linked = _linked_path(name, target)
            except ValueError as error:
                problems.append(f"spec/{name}: {error}: {target}")
                continue
            if linked is None or not linked.startswith(prefix) or linked in details:
                continue
            try:
                details[linked] = contents[linked].decode("utf-8")
            except KeyError:
                problems.append(f"spec/{name}: broken link: {target}")
                continue
            except UnicodeDecodeError:
                problems.append(f"spec/{linked}: Markdown must be UTF-8")
                continue
            if _markdown(details[linked].splitlines())[1]:
                problems.append(f"spec/{linked}: unclosed code fence")
            pending.append((linked, details[linked]))


def mapped_sections(files: list[tuple[str, bytes]], req_ids: list[str], *, check_details: bool = False) -> dict[str, str]:
    """Exact mapped REQ Markdown, including original line endings and fenced examples."""
    contents = dict(files)
    if FEATURE_MAP_PATH not in contents:
        raise ValueError(f"spec/{FEATURE_MAP_PATH}: missing feature map")
    feature_map = specs.parse_feature_map_text(contents[FEATURE_MAP_PATH].decode("utf-8"))
    features = {feature_requirements_path(item["id"]): item["id"] for item in feature_map["features"]}
    sources: dict[str, str] = {}
    sections: dict[str, str] = {}
    requested = dict.fromkeys(req_ids)
    problems: list[str] = []
    for name, content in files:
        if name not in features:
            continue
        try:
            lines = content.decode("utf-8").splitlines(keepends=True)
        except UnicodeDecodeError:
            problems.append(f"spec/{name}: Markdown must be UTF-8")
            continue
        requirement = None
        start = 0
        visible, unclosed = _markdown([line.rstrip("\r\n") for line in lines])
        for number, line in visible:
            index = number - 1
            if re.match(r"#{1,2}\s", line):
                if requirement is not None:
                    sections[requirement] = "".join(lines[start:index])
                    requirement = None
                match = _REQ.fullmatch(line)
                if match and match[1] in requested:
                    requirement, start = match[1], index
                    sources[requirement] = name
                    if requirement in sections:
                        problems.append(f"spec/{name}:{index + 1}: duplicate {requirement}")
        if requirement is not None:
            sections[requirement] = "".join(lines[start:])
        if unclosed:
            problems.append(f"spec/{name}: unclosed code fence")
    missing = [req for req in requested if req not in sections]
    if missing:
        problems.append("Missing cited requirements: " + ", ".join(missing))
    if check_details:
        for req, section in sections.items():
            _check_details(contents, sources[req], features[sources[req]], section, problems)
    if problems:
        raise ValueError("\n".join(problems))
    return {req: sections[req] for req in requested}


def requirement_material(files: list[tuple[str, bytes]], req_ids: list[str], *,
                         adrs: dict[str, bytes], contracts: dict[str, bytes]) -> dict:
    """Keep one copy of each reachable rule and the edges needed by individual tasks."""
    contents = dict(files)
    sections = mapped_sections(files, req_ids)
    graph, problems, _ = spec_graph._analyse(contents, adrs, contracts, detail_headings=True)
    by_path: dict[str, list[str]] = {}
    for node in sorted(graph.nodes.values(), key=lambda node: node.line):
        by_path.setdefault(node.path, []).append(node.id)

    # Keep named edges separate from whole-file edges, even if they lead
    # to the same graph node. Only named edges can bring rules inline.
    direct: dict[str, list[str]] = {}
    spans = {}

    def dependencies(node: spec_graph.Node):
        if node.kind == "adr":
            return
        # An X row's user links point back to its consumers, not to rules it needs.
        if node.kind == "external":
            for key in sorted(node.links):
                if graph.nodes[key].kind == "adr":
                    yield key, False
            return
        for target in _section_targets(node.text, contents[node.path].decode().splitlines()):
            path = _linked_path(node.path, target)
            if path is None:
                continue
            _, mark, fragment = target.strip("<>").partition("#")
            anchor = unquote(fragment)
            linked = graph.anchors.get((path, anchor))
            if path not in by_path or (mark and not linked):
                raise ValueError(f"spec/{node.path}: broken link: {target}")
            if not mark:
                for key in by_path[path]:
                    yield key, False
            elif "/details/" in path:
                if path not in spans:
                    spans[path] = spec_graph.markdown_spans(contents[path].decode().splitlines())
                start, end = spans[path][anchor]
                for key in by_path[path]:  # The rest of the file is indexed, so no neighbouring rule goes missing.
                    yield key, start < graph.nodes[key].line <= end
            else:
                yield linked, True
        # Includes plain ADR citations. Coverage edges from 근거 to the owner
        # page are not rule links, and file landings are not named sections.
        for key in sorted(node.links):
            kind = graph.nodes[key].kind
            if kind != "page":
                yield key, kind == "adr"

    delegations: dict[str, list[str]] = {}  # The contract's remaining rules, which no X row states.
    for _, line in specs._markdown(contents.get("external.md", b"").decode().splitlines())[0]:
        if match := re.match(r"\s*위임:\s*([a-z][a-z0-9-]*)", line):
            delegations.setdefault(match[1], []).append(line)

    texts, links = {}, {}
    pending = list(sections)
    for key in pending:
        if key in texts:
            continue
        node = graph.nodes[key]
        path = node.path if node.kind == "adr" else f"spec/{node.path}"
        links[key] = []
        direct[key] = []
        if node.kind == "req":
            texts[key] = sections.get(key, node.text)
        elif node.kind == "external":
            pointer = graph.pointers[key]
            if pointer not in contracts:
                raise ValueError(f"{path}: {key} has no pinned excerpt for {pointer}")
            row = contents[node.path].decode().splitlines()[node.line - 1]
            texts[key] = f"### {path} ({key})\n\n{row}"
            excerpt = f"contract:{pointer}"
            texts[excerpt] = f"### {pointer}\n\n{contracts[pointer].decode()}"
            links[excerpt] = []
            links[key].append(excerpt)
            contract = pointer.partition("/")[0]
            if contract in delegations:
                rest = f"delegation:{contract}"
                texts[rest] = f"### {path} ({contract})\n\n" + "\n".join(delegations[contract])
                links[rest] = []
                links[key].append(rest)
                direct[key].append(rest)
        elif "/details/" in path:
            texts[key] = f"### spec/{key.rstrip('#')}\n\n{node.text}"
        elif node.kind == "adr":
            # Only the decision is needed up front. Retain its provenance and
            # consequences alongside the other on-demand material.
            lines, end, fields, _ = specs._decision_frontmatter(f"{key}.md", node.text.encode())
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
        else:
            texts[key] = f"### {path} ({key})\n\n{node.text}"
        for dep, named in dependencies(node):
            if dep not in links[key]:
                links[key].append(dep)
                pending.append(dep)
            other = graph.nodes[dep]
            neighbour = other.kind == "req" and other.feature != node.feature
            rule = neighbour or other.kind in ("external", "adr") or "/details/" in other.path
            if named and (other.kind == "fact" or (node.kind == "req" and rule)):
                direct[key].append(dep)
    paths = {graph.nodes[key].path for key in pending}
    for problem in problems:
        if problem.rule in ("a", "f") and (problem.node in texts or (not problem.node and problem.path in paths)):
            raise ValueError(f"spec/{problem.path}: {problem.message}")
    inline = {}
    for req in sections:
        rules = dict.fromkeys(direct[req])
        # Only the target's facts carry their transitive fact dependencies.
        facts = [key for key in rules if graph.nodes[key].kind == "fact"]
        for fact in facts:
            for dep in direct[fact]:
                if dep not in rules:
                    rules[dep] = None
                    facts.append(dep)
        for key in direct[req]:
            if graph.nodes[key].kind == "req":
                rules.update(dict.fromkeys(dep for dep in direct[key] if graph.nodes[dep].kind == "fact"))
        for key in list(rules):
            if graph.nodes[key].kind == "external":
                rules.update(dict.fromkeys(direct[key]))
        inline[req] = list(rules)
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
            if key.startswith("REQ-"):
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
