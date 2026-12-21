"""Opt-in, read-only impact planning from exact Markdown and Git snapshots."""

from __future__ import annotations

import ast
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from hashlib import sha256
import json
import keyword
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tomllib

from productforge import acceptance, gate, specs
from productforge.config import validate_project_id

_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_OVERINDENTED_FENCE = re.compile(r"(?: {4,}| *\t[ \t]*)(`{3,}|~{3,})(.*)")
_HEADING = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*")
_MALFORMED_REQ = re.compile(r"\s*#{1,6}\s*REQ-")
_MALFORMED_AC = re.compile(r"\s*[-*+]\s*AC-")
_MALFORMED_VERIFY = re.compile(r"\s*[-*+]\s*Verify\s*:")
_FEATURE_FILE = re.compile(r"features/[^/]+\.md")
_ID = re.compile(r"(?:TERM|RULE)-[a-z0-9]+(?:-[a-z0-9]+)*")
_SHA40 = re.compile(r"[0-9a-fA-F]{40}")
_DOMAIN = frozenset({"is_a", "derived_from", "distinct_from"})
_MARKER_TOKENS = ("toml", "spec-graph")
_DYNAMIC_NAMES = frozenset({
    "globals", "locals", "eval", "exec", "getattr", "setattr", "delattr",
    "__import__", "vars", "__builtins__", "import_module",
})
_DYNAMIC_ATTRS = frozenset({
    "globals", "locals", "eval", "exec", "getattr", "setattr", "delattr",
    "__import__", "vars", "__globals__", "__dict__", "__builtins__",
    "__code__", "__closure__", "import_module",
})


@dataclass
class Node:
    kind: str
    location: str
    text: list[str] = field(default_factory=list)
    parents: set[str] = field(default_factory=set)
    dependencies: set[str] = field(default_factory=set)
    files: set[str] = field(default_factory=set)
    domain: dict[str, set[str]] = field(default_factory=dict)
    declared: bool = False
    complete: bool = False
    verify: bool = False

    def basis(self) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
        return ("".join(self.text).strip(), tuple(sorted(self.parents | self.dependencies)), tuple(sorted(self.files)))


@dataclass
class Graph:
    nodes: dict[str, Node] = field(default_factory=dict)
    unstructured_shared: dict[str, str] = field(default_factory=dict)
    unstructured_features: dict[str, str] = field(default_factory=dict)

    def add(self, name: str, kind: str, location: str) -> Node:
        if name in self.nodes:
            raise ValueError(f"{location}: duplicate {name}; first at {self.nodes[name].location}")
        node = Node(kind, location)
        self.nodes[name] = node
        return node

    def export(self) -> dict:
        """Return a deterministic typed graph without copying the spec or source body."""
        nodes: dict[str, dict] = {}
        for name, node in sorted(self.nodes.items()):
            entry: dict[str, object] = {"kind": node.kind, "location": node.location}
            if node.kind == "ac":
                entry["inputs_complete"] = node.complete
            nodes[name] = entry
        edges = []
        for name, node in sorted(self.nodes.items()):
            for kind, targets in sorted({"belongs_to": node.parents, "depends_on": node.dependencies,
                                         "source_input": {f"source:{path}" for path in node.files},
                                         **node.domain}.items()):
                for target in sorted(targets):
                    edges.append({"from": name, "kind": kind, "to": target})
                    if kind == "source_input":
                        nodes.setdefault(target, {"kind": "source_input", "selector": target.removeprefix("source:")})
        return {"nodes": dict(sorted(nodes.items())), "edges": edges}


def _source_path(value: str) -> bool:
    path = PurePosixPath(value)
    return bool(path.parts and not path.is_absolute() and ".." not in path.parts
                and path.as_posix() == value and "\\" not in value
                and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def _strings(data: dict, key: str, location: str) -> set[str]:
    values = data.get(key, [])
    if not isinstance(values, list) or any(not isinstance(v, str) or not v for v in values):
        raise ValueError(f"{location}: {key} must be a list of nonempty strings")
    if len(set(values)) != len(values):
        raise ValueError(f"{location}: duplicate {key} entry")
    return set(values)


def _declaration(lines: list[str], location: str, kind: str) -> dict:
    try:
        data = tomllib.loads("".join(lines))
    except ValueError as exc:
        raise ValueError(f"{location}: invalid spec-graph TOML: {exc}") from exc
    allowed = {"depends_on", "source_files", "source_symbols"}
    if kind == "ac":
        allowed.add("inputs_complete")
    else:
        allowed.add("id")
        if kind == "term":
            allowed.update(_DOMAIN)
    if not data or data.keys() - allowed:
        raise ValueError(f"{location}: empty declaration or unsupported fields {sorted(data.keys() - allowed)}")
    return data


def _bind(node: Node, data: dict, location: str) -> None:
    if node.declared:
        raise ValueError(f"{location}: duplicate spec-graph declaration for {node.location}")
    node.declared = True
    node.dependencies = _strings(data, "depends_on", location)
    node.files = _strings(data, "source_files", location)
    for path in node.files:
        if not _source_path(path) or "::" in path:
            raise ValueError(f"{location}: invalid repo-relative source file {path!r}")
    for selector in _strings(data, "source_symbols", location):
        path, delim, symbol = selector.partition("::")
        if (not delim or not _source_path(path) or not path.endswith(".py")
                or not symbol.isidentifier() or keyword.iskeyword(symbol)):
            raise ValueError(f"{location}: expected a Python path::top_level_function, received {selector!r}")
        node.files.add(selector)
    node.domain = {kind: _strings(data, kind, location) for kind in _DOMAIN if kind in data}
    if type(complete := data.get("inputs_complete", False)) is not bool:
        raise ValueError(f"{location}: inputs_complete must be a boolean")
    node.complete = complete


def _feature_owner(name: str, layout: specs.Layout) -> str | None:
    if layout == "layered":
        return specs.feature_of_spec_path(name)
    if _FEATURE_FILE.fullmatch(name):
        return specs.feature_of_spec_path(name) or f"path:{name}"
    return None


def _feature_owner_key(spec_path: str) -> str:
    rel = spec_path.removeprefix("spec/")
    return specs.feature_of_spec_path(rel) or spec_path


def _read_document(graph: Graph, name: str, raw: bytes, contract_files: set[str],
                   *, layout: specs.Layout) -> None:
    feature_owner = _feature_owner(name, layout)
    if not name.endswith(".md"):
        digest = "sha256:" + sha256(raw).hexdigest()
        if feature_owner is not None:
            graph.unstructured_features[f"spec/{name}"] = digest
        else:
            graph.unstructured_shared[name] = digest
        return
    is_requirements = (
        feature_owner is not None
        and (layout != "layered" or name == specs.feature_requirements_path("layered", feature_owner))
    )
    is_shared = feature_owner is None
    contract_docs = {specs.contracts_path("layered")} if layout == "layered" else {"index.md", "contracts.md"}
    req_target_msg = "a feature's requirements.md" if layout == "layered" else "a feature file"
    rows = raw.decode("utf-8").splitlines(keepends=True)
    remaining: list[str] = []
    req: Node | None = None
    req_id = ""
    ac: Node | None = None
    ac_id = ""
    shared_section = ""
    # Keep an undeclared subsection as unstructured text until its closing boundary.
    heading_line: str | None = None
    heading_title = ""
    section: list[str] = []
    declared: Node | None = None

    def finish_section() -> None:
        nonlocal heading_line, heading_title, section, declared
        if heading_line is not None:
            if declared is None:
                remaining.extend([heading_line, *section])
            else:
                declared.text = section
                if not "".join(section).strip():
                    raise ValueError(f"{declared.location}: declared term or rule has no definition text")
        heading_line, heading_title, section, declared = None, "", [], None

    def keep(lines: list[str]) -> None:
        if is_requirements:
            node = ac or req
            if node is not None:
                node.text.extend(lines)
            else:
                remaining.extend(lines)
        elif heading_line is not None:
            section.extend(lines)
        else:
            remaining.extend(lines)

    i = 0
    while i < len(rows):
        line = rows[i]
        text = line.rstrip("\r\n")
        location = f"spec/{name}:{i + 1}"
        if (opening := _FENCE.fullmatch(text)) and not (opening[1][0] == "`" and "`" in opening[2]):
            mark, info = opening.groups()
            closing = re.compile(rf" {{0,3}}{re.escape(mark[0])}{{{len(mark)},}}[ \t]*")
            end = i + 1
            while end < len(rows) and not closing.fullmatch(rows[end].rstrip("\r\n")):
                end += 1
            if end == len(rows):
                raise ValueError(f"{location}: unclosed Markdown fence")
            tokens = tuple(info.split())
            if tokens == _MARKER_TOKENS:
                if is_requirements and ac is not None and ac.verify:
                    _bind(ac, _declaration(rows[i + 1:end], location, "ac"), location)
                elif (heading_line is not None and heading_title and is_shared
                      and (name == "ontology.md" and shared_section in {"용어", "관계"}
                           or name in contract_docs and shared_section == "공유 계약")):
                    if declared is not None:
                        raise ValueError(f"{location}: duplicate declaration in shared subsection")
                    kind = "term" if name == "ontology.md" else "rule"
                    data = _declaration(rows[i + 1:end], location, kind)
                    key = data.get("id")
                    prefix = "TERM-" if kind == "term" else "RULE-"
                    if not isinstance(key, str) or not key.startswith(prefix) or not _ID.fullmatch(key):
                        raise ValueError(f"{location}: expected a stable {prefix} identifier")
                    declared = graph.add(key, kind, location)
                    _bind(declared, data, location)
                else:
                    raise ValueError(f"{location}: place the declaration after Verify or in a shared level-three subsection")
            elif any("spec-graph" in tok.lower() for tok in tokens):
                raise ValueError(f"{location}: malformed spec-graph fence; use 'toml spec-graph'")
            else:
                keep(rows[i:end + 1])
            i = end + 1
            continue
        if (over := _OVERINDENTED_FENCE.fullmatch(text)) and not (over[1][0] == "`" and "`" in over[2]):
            if "spec-graph" in over[2].lower():
                raise ValueError(f"{location}: spec-graph fence must be indented by at most 3 spaces")
        i += 1
        if item := acceptance._REQ.fullmatch(text):
            if not is_requirements:
                raise ValueError(f"{location}: {item[1]} must live in {req_target_msg}")
            req_id = item[1]
            req = graph.add(req_id, "req", location)
            ac = None
            ac_id = ""
            keep([line])
            continue
        if _MALFORMED_REQ.match(text):
            raise ValueError(f"{location}: malformed REQ heading; use '## REQ-<n>: <title>'")
        if item := acceptance._AC.fullmatch(text):
            if not is_requirements:
                raise ValueError(f"{location}: {item[1]} must live in {req_target_msg}")
            if req is None or req_id != f"REQ-{item[2]}":
                raise ValueError(f"{location}: {item[1]} has no matching parent REQ")
            ac_id = item[1]
            ac = graph.add(ac_id, "ac", location)
            ac.parents.add(req_id)
            keep([line])
            continue
        if _MALFORMED_AC.match(text):
            raise ValueError(f"{location}: malformed AC; use '- AC-<n>-<m>: <criterion>'")
        if item := acceptance._VERIFY.fullmatch(text):
            if not is_requirements or ac is None:
                raise ValueError(f"{location}: Verify has no matching AC")
            if ac.verify:
                raise ValueError(f"{location}: duplicate Verify for {ac_id}")
            if not item[1].strip().strip("` "):
                raise ValueError(f"{location}: empty Verify for {ac_id}")
            ac.verify = True
            keep([line])
            continue
        if _MALFORMED_VERIFY.match(text):
            raise ValueError(f"{location}: malformed Verify; indent '  - Verify: <method>'")
        if head := _HEADING.fullmatch(text):
            level = len(head[1])
            title = (head[2] or "").strip()
            if is_requirements and level <= 2:
                req = ac = None
                req_id = ac_id = ""
            elif is_shared and level <= 3:
                finish_section()
                if level <= 2:
                    if layout == "layered" and name == "index.md" and level == 2 and title in {"기능 지도", "공유 계약"}:
                        home = specs.feature_map_path("layered") if title == "기능 지도" else specs.contracts_path("layered")
                        raise ValueError(f"spec/index.md: mixed layout; '## {title}' belongs in spec/{home}")
                    shared_section = title if level == 2 else ""
                    if level == 2 and title == "공유 계약" and name in contract_docs:
                        contract_files.add(name)
                else:
                    heading_line = line
                    heading_title = title
                    continue
        if is_requirements and ac is not None and text and not text[0].isspace():
            ac = None
            ac_id = ""
        keep([line])
    finish_section()
    if is_shared:
        graph.unstructured_shared[name] = "".join(remaining).strip()
    else:
        graph.unstructured_features[f"spec/{name}"] = "".join(remaining).strip()


def compile_graph(files: list[tuple[str, bytes]]) -> Graph:
    """Compile declarations without rewriting their Markdown or filling missing relations."""
    graph = Graph()
    seen: set[str] = set()
    ordered = sorted(files)
    for name, _ in ordered:
        if name in seen:
            raise ValueError(f"spec/{name}: duplicate file entry")
        seen.add(name)
    layout = specs.spec_layout_from_names(seen)
    if layout == "layered":
        contents = dict(ordered)
        if "map.md" in contents and "목표 권위".encode() in contents["map.md"]:
            # Opted-in snapshots must not turn malformed target stubs into an empty impact graph.
            if failures := specs._outline_failures(ordered):
                raise ValueError("\n".join(failures))
        for name in sorted(seen):
            if name == "contracts.md":
                raise ValueError(
                    "spec/contracts.md: mixed layout; a layered spec/ keeps shared contracts "
                    "in spec/contracts/index.md"
                )
            if _FEATURE_FILE.fullmatch(name):
                raise ValueError(
                    f"spec/{name}: mixed layout; a layered feature is a directory spec/features/<fid>/"
                )
    contract_files: set[str] = set()
    for name, raw in ordered:
        try:
            _read_document(graph, name, raw, contract_files, layout=layout)
        except UnicodeDecodeError as exc:
            raise ValueError(f"spec/{name}: Markdown must be UTF-8") from exc
    if layout != "layered" and {"index.md", "contracts.md"} <= contract_files:
        raise ValueError("spec/: '## 공유 계약' appears in both spec/index.md and spec/contracts.md")
    for name, node in graph.nodes.items():
        for target in sorted(node.dependencies):
            if target == name or target not in graph.nodes or graph.nodes[target].kind not in {"term", "rule"}:
                raise ValueError(f"{node.location}: {name} depends_on {target!r}, not a distinct declared TERM or RULE")
        for kind, targets in sorted(node.domain.items()):
            for target in sorted(targets):
                if target == name or target not in graph.nodes or graph.nodes[target].kind != "term":
                    raise ValueError(f"{node.location}: {kind} target {target!r} must be a distinct declared TERM")
    return graph


# File content identity at a fixed revision. No source code or Verify command is executed.
FileIdentity = Callable[[str], str | None]


def _git(repo: Path, *args: str, label: str = "Git") -> bytes:
    env = {key: val for key, val in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    try:
        result = subprocess.run(
            ["git", "--literal-pathspecs", "-C", str(repo), *args], stdin=subprocess.DEVNULL,
            capture_output=True, timeout=30, check=False, env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"cannot read {label} Git snapshot: git command timed out") from exc
    if result.returncode:
        detail = result.stderr.decode("utf-8", "replace").strip() or result.stdout.decode("utf-8", "replace").strip()
        raise ValueError(f"cannot read {label} Git snapshot: {detail}")
    return result.stdout


def _verify_repo(repo: Path, label: str) -> Path:
    path = Path(repo)
    if not path.is_dir():
        raise ValueError(f"{label} repository is not a directory: {repo}")
    resolved = path.resolve()
    is_bare = _git(resolved, "rev-parse", "--is-bare-repository", label=label).strip()
    if is_bare == b"true":
        root_bytes = _git(resolved, "rev-parse", "--absolute-git-dir", label=label).strip()
    else:
        root_bytes = _git(resolved, "rev-parse", "--show-toplevel", label=label).strip()
    if Path(root_bytes.decode("utf-8")).resolve() != resolved:
        raise ValueError(f"{label} repository must be a Git repository root: {repo}")
    return resolved


def _verify_commit(repo: Path, sha: str, label: str) -> str:
    if not isinstance(sha, str) or not _SHA40.fullmatch(sha):
        raise ValueError(f"{label} must be pinned to a full Git commit SHA")
    canonical = sha.lower()
    if _git(repo, "cat-file", "-t", canonical, label=label).strip() != b"commit":
        raise ValueError(f"{label} must be pinned to a full Git commit SHA")
    resolved = _git(repo, "rev-parse", "--verify", f"{canonical}^{{commit}}", label=label).strip()
    if resolved != canonical.encode("ascii"):
        raise ValueError(f"{label} must be pinned to a full Git commit SHA")
    return canonical


def _load_spec_snapshot(repo: Path, sha: str, project: str) -> tuple[str, str, list[tuple[str, bytes]]]:
    """Read all regular files under <project>/spec/ at one exact commit SHA."""
    validate_project_id(project)
    canonical = _verify_commit(repo, sha, "Specs revision")
    prefix = f"{project}/spec/"
    entries = _git(repo, "ls-tree", "-r", "-z", "--full-tree", canonical, "--", prefix, label="Specs")
    files: list[tuple[str, bytes]] = []
    has_markdown = False
    for entry in entries.split(b"\x00"):
        if not entry:
            continue
        metadata, raw_name = entry.split(b"\t", 1)
        name = raw_name.decode("utf-8")
        if not name.startswith(prefix):
            raise ValueError(f"{name}: unexpected tree entry outside {prefix}")
        mode, kind, oid = metadata.split()
        if mode not in {b"100644", b"100755"} or kind != b"blob":
            raise ValueError(f"{name}: expected an ordinary file")
        rel = name.removeprefix(prefix)
        if rel.endswith(".md"):
            has_markdown = True
        files.append((rel, _git(repo, "cat-file", "blob", oid.decode("ascii"), label="Specs")))
    if not has_markdown:
        raise ValueError(f"{prefix}: no Markdown files at {canonical}")
    files.sort(key=lambda item: item[0])
    return canonical, gate._digest(files), files


def _def_time_exprs(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.AST]:
    exprs: list[ast.AST] = []
    exprs.extend(node.type_params)
    exprs.extend(node.args.defaults)
    exprs.extend(d for d in node.args.kw_defaults if d is not None)
    for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs,
                *(a for a in (node.args.vararg, node.args.kwarg) if a is not None)):
        if arg.annotation is not None:
            exprs.append(arg.annotation)
    if node.returns is not None:
        exprs.append(node.returns)
    return exprs


def _has_dynamic_access(node: ast.AST) -> bool:
    for item in ast.walk(node):
        if isinstance(item, ast.Name) and item.id in _DYNAMIC_NAMES:
            return True
        if isinstance(item, ast.Attribute):
            if item.attr in _DYNAMIC_ATTRS:
                return True
            if item.attr == "modules" and isinstance(item.value, ast.Name) and item.value.id == "sys":
                return True
        if isinstance(item, ast.ImportFrom):
            if item.module == "sys" and any(alias.name == "modules" for alias in item.names):
                return True
            if any(alias.name in _DYNAMIC_NAMES or alias.name in _DYNAMIC_ATTRS for alias in item.names):
                return True
    return False


def _module_bindings(stmts: list[ast.stmt]) -> tuple[set[str], bool]:
    """Collect module-scope rebindings and star imports without entering class/function bodies."""
    bound: set[str] = set()
    star = False

    def walk_pattern(pattern: ast.pattern) -> None:
        if isinstance(pattern, ast.MatchAs):
            if pattern.name:
                bound.add(pattern.name)
            if pattern.pattern is not None:
                walk_pattern(pattern.pattern)
        elif isinstance(pattern, ast.MatchStar):
            if pattern.name:
                bound.add(pattern.name)
        elif isinstance(pattern, ast.MatchMapping):
            if pattern.rest:
                bound.add(pattern.rest)
            for sub in pattern.patterns:
                walk_pattern(sub)
        elif isinstance(pattern, (ast.MatchSequence, ast.MatchOr)):
            for sub in pattern.patterns:
                walk_pattern(sub)
        elif isinstance(pattern, ast.MatchClass):
            for sub in (*pattern.patterns, *pattern.kwd_patterns):
                walk_pattern(sub)

    def walk_block(block: list[ast.stmt]) -> None:
        nonlocal star
        for stmt in block:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bound.add(stmt.name)
            elif isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    bound.add(alias.asname or alias.name.split(".", 1)[0])
            elif isinstance(stmt, ast.ImportFrom):
                for alias in stmt.names:
                    if alias.name == "*":
                        star = True
                    else:
                        bound.add(alias.asname or alias.name)
            elif isinstance(stmt, ast.If):
                walk_block(stmt.body)
                walk_block(stmt.orelse)
            elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
                walk_block(stmt.body)
                walk_block(stmt.orelse)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                walk_block(stmt.body)
            elif isinstance(stmt, (ast.Try, ast.TryStar)):
                walk_block(stmt.body)
                walk_block(stmt.orelse)
                walk_block(stmt.finalbody)
                for handler in stmt.handlers:
                    if handler.name:
                        bound.add(handler.name)
                    walk_block(handler.body)
            elif isinstance(stmt, ast.Match):
                for case in stmt.cases:
                    walk_pattern(case.pattern)
                    walk_block(case.body)

    walk_block(stmts)
    return bound, star


def _python_function(tree: ast.Module, target: str) -> str | None:
    """Resolve a bounded local closure; opaque cross-module inputs still need declarations."""
    functions: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    shared: list[ast.stmt] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name in functions:
                return None
            functions[node.name] = node
        else:
            shared.append(node)
    if target not in functions or tree.type_ignores:
        return None
    bound, star = _module_bindings(shared)
    if star or (bound & functions.keys()):
        return None
    for node in shared:
        if _has_dynamic_access(node):
            return None
        names = {item.id for item in ast.walk(node) if isinstance(item, ast.Name)}
        if names & functions.keys():
            # Shared code could call, register or rebind a function at import time.
            return None
    closure: set[str] = set()
    pending = [target]
    while pending:
        name = pending.pop()
        if name in closure:
            continue
        closure.add(name)
        fn_node = functions[name]
        if _has_dynamic_access(fn_node):
            return None
        uses: set[str] = set()
        for item in ast.walk(fn_node):
            if isinstance(item, ast.Name):
                uses.add(item.id)
            elif isinstance(item, ast.Global):
                uses.update(item.names)
            elif isinstance(item, ast.ImportFrom):
                if item.level > 0 or any(alias.name == "*" for alias in item.names):
                    return None
        pending.extend(uses & functions.keys() - closure)
    extra_shared: list[ast.AST] = []
    for fn_name, fn_node in functions.items():
        if fn_name in closure:
            continue
        if fn_node.decorator_list:
            # A decorator on another function runs at import time and may register it dynamically.
            return None
        for expr in _def_time_exprs(fn_node):
            if _has_dynamic_access(expr):
                return None
            names = {item.id for item in ast.walk(expr) if isinstance(item, ast.Name)}
            if names & functions.keys():
                return None
            if not isinstance(expr, ast.Constant):
                extra_shared.append(expr)
    basis = (
        [ast.dump(node) for node in shared],
        [ast.dump(expr) for expr in extra_shared],
        [[name, ast.dump(functions[name])] for name in sorted(closure)],
    )
    return sha256(json.dumps(basis, separators=(",", ":")).encode()).hexdigest()


def _source_reader(root: Path, canonical_sha: str) -> FileIdentity:
    @lru_cache(maxsize=None)
    def blob(path: str) -> tuple[str, str] | None:
        entry = _git(root, "ls-tree", "-z", "--full-tree", canonical_sha, "--", path, label="source")
        records = [record for record in entry.split(b"\x00") if record]
        if len(records) != 1:
            return None
        meta, _, name = records[0].partition(b"\t")
        parts = meta.split()
        if len(parts) != 3:
            return None
        mode, kind, oid = parts
        if name != path.encode("utf-8") or kind != b"blob" or mode not in {b"100644", b"100755"}:
            return None
        return mode.decode("ascii"), oid.decode("ascii")

    @lru_cache(maxsize=None)
    def module(oid: str) -> ast.Module | None:
        try:
            return ast.parse(_git(root, "cat-file", "blob", oid, label="source"), type_comments=True)
        except (SyntaxError, ValueError, RecursionError):
            return None

    def get(selector: str) -> str | None:
        path, _, symbol = selector.partition("::")
        match = blob(path)
        if match is None:
            return None
        mode, oid = match
        if not symbol:
            return f"{mode}:{oid}"
        tree = module(oid)
        identity = _python_function(tree, symbol) if tree is not None else None
        return f"{mode}:{identity}" if identity is not None else None

    return get


def at_source(repo: Path, sha: str) -> FileIdentity:
    root = _verify_repo(repo, "source")
    canonical = _verify_commit(root, sha, "source")
    return _source_reader(root, canonical)


def _walk(start: str, edges: dict[str, set[str]]) -> dict[str, tuple[str, ...]]:
    paths = {start: (start,)}
    queue = deque([start])
    while queue:
        child = queue.popleft()
        for parent in sorted(edges.get(child, ())):
            if parent not in paths:
                paths[parent] = (*paths[child], parent)
                queue.append(parent)
    return paths


def compare(base: Graph, current: Graph, *, base_source: FileIdentity | None = None,
            current_source: FileIdentity | None = None) -> dict[str, list[dict]]:
    """Find affected criteria using both edge sets; no coverage claim means unknown.

    Nodes are matched by ID across layouts so unchanged criteria in moved files
    are not misreported as removed/added, while any file-location change or
    unstructured shared/feature change leaves results unknown rather than
    silently reusable unless a declared dependency also requires reverify.
    """
    if (base_source is None) != (current_source is None):
        raise ValueError("provide both source snapshots or neither")
    report: dict[str, list[dict]] = {k: [] for k in ("reverify", "reuse_candidate", "unknown", "removed")}
    nodes = base.nodes.keys() | current.nodes.keys()
    edges: dict[str, set[str]] = {}
    changed: dict[str, str] = {}
    missing: set[str] = set()
    shared_unknown = sorted(k for k in base.unstructured_shared.keys() | current.unstructured_shared.keys()
                            if base.unstructured_shared.get(k) != current.unstructured_shared.get(k))
    feature_unknown_by_owner: dict[str, list[str]] = {}
    for feat_path in sorted(base.unstructured_features.keys() | current.unstructured_features.keys()):
        if base.unstructured_features.get(feat_path) != current.unstructured_features.get(feat_path):
            feature_unknown_by_owner.setdefault(_feature_owner_key(feat_path), []).append(feat_path)
    source_identity: dict[str, tuple[str | None, str | None]] = {}
    for name in sorted(nodes):
        old, new = base.nodes.get(name), current.nodes.get(name)
        for graph_node in (old, new):
            if graph_node is None:
                continue
            edges.setdefault(name, set()).update(graph_node.parents | graph_node.dependencies)
            edges[name].update(f"source:{path}" for path in graph_node.files)
            for path in sorted(graph_node.files):
                if path not in source_identity:
                    source_identity[path] = (base_source(path) if base_source else None,
                                             current_source(path) if current_source else None)
                a, b = source_identity[path]
                if a is None or b is None:
                    missing.add(f"source:{path}")
                elif a != b:
                    changed[f"source:{path}"] = "source_content_changed"
        if old is None:
            changed[name] = "added_node"
        elif new is None:
            changed[name] = "removed_node"
        elif old.basis() != new.basis():
            changed[name] = "text_or_inputs_changed"

    for name in sorted(n for n in nodes if (current.nodes.get(n) or base.nodes[n]).kind == "ac"):
        old, new = base.nodes.get(name), current.nodes.get(name)
        if new is None:
            assert old is not None
            report["removed"].append({"ac": name, "location": old.location})
            continue
        paths = _walk(name, edges)
        # Output direction is changed input -> dependent AC, explaining the request.
        reasons = [{"reason": changed[key], "path": list(reversed(paths[key]))} for key in sorted(paths.keys() & changed.keys())]
        unresolved: list[str] = []
        if not (old and old.complete and old.verify and new.complete and new.verify):
            unresolved.append("inputs_not_declared_complete_in_both_versions")
        unresolved.extend(f"unresolved:{key}" for key in sorted(paths.keys() & missing))
        unresolved.extend(f"unstructured_shared_change:spec/{path}" for path in shared_unknown)
        new_path = new.location.rsplit(":", 1)[0]
        old_path = old.location.rsplit(":", 1)[0] if old is not None else new_path
        if old_path != new_path:
            unresolved.append(f"feature_file_changed:{old_path}->{new_path}")
        owners = dict.fromkeys((_feature_owner_key(old_path), _feature_owner_key(new_path)))
        changed_feat_paths = sorted({
            feat_path
            for owner in owners
            for feat_path in feature_unknown_by_owner.get(owner, ())
        })
        unresolved.extend(f"unstructured_feature_change:{feat_path}" for feat_path in changed_feat_paths)
        status = "reverify" if reasons else "unknown" if unresolved else "reuse_candidate"
        report[status].append({"ac": name, "location": new.location, "reasons": reasons, "unresolved": unresolved})
    return report


def compare_revisions(repo: Path, project: str, base: str, head: str, *,
                      source_repo: Path | None = None, source_base: str | None = None,
                      source_head: str | None = None, include_graph: bool = False) -> dict:
    if any(x is not None for x in (source_repo, source_base, source_head)) and not (source_repo and source_base and source_head):
        raise ValueError("--source-repo, --source-base and --source-head are required together")
    specs_root = _verify_repo(repo, "Specs")
    base_sha, base_digest, old_files = _load_spec_snapshot(specs_root, base, project)
    head_sha, head_digest, new_files = _load_spec_snapshot(specs_root, head, project)
    old = compile_graph(old_files)
    new = compile_graph(new_files)
    source_root: Path | None = None
    src_base_sha: str | None = None
    src_head_sha: str | None = None
    base_source: FileIdentity | None = None
    current_source: FileIdentity | None = None
    if source_repo is not None:
        assert source_base is not None and source_head is not None
        source_root = _verify_repo(source_repo, "source")
        src_base_sha = _verify_commit(source_root, source_base, "source")
        src_head_sha = _verify_commit(source_root, source_head, "source")
        base_source = _source_reader(source_root, src_base_sha)
        current_source = _source_reader(source_root, src_head_sha)
    return {
        "project": project,
        "specs_repo": str(specs_root),
        "spec_base": base_sha,
        "spec_head": head_sha,
        "spec_base_digest": base_digest,
        "spec_head_digest": head_digest,
        "source_repo": str(source_root) if source_root is not None else None,
        "source_base": src_base_sha,
        "source_head": src_head_sha,
        **compare(old, new, base_source=base_source, current_source=current_source),
        **({"graph": new.export()} if include_graph else {}),
    }
