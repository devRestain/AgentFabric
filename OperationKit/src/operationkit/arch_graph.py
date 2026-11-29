"""Canonical architecture topology, safe static Python discovery and read-only queries.

Edges point from a consumer to its dependency. Queries return stable node IDs:
``neighbors`` and ``impact_radius`` return {id: minimum_distance}, excluding the
seed; ``shortest_path`` returns an ID tuple (empty when unreachable). No Python
source is imported or executed. Run the live CLI with ``python3 -B -m ...``.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import math
import os
import re
import stat
import sys
from collections import Counter, deque
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlsplit

if TYPE_CHECKING:
    from .wiki import Data, WikiConfig

TONES = frozenset({"accent", "default", "muted", "ok", "warn"})
STYLES = frozenset({"solid", "dashed"})
STATUSES = frozenset({"implemented", "contract", "planned", "generated", "unknown"})
IGNORE_DIRECTORIES = frozenset({
    ".git", "__pycache__", ".venv", "node_modules", "States", "Vaults",
    "Runtimes", "Tmp", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    "dist", ".idea", ".vscode", "credentials", "secrets", ".ssh", ".aws",
})
_VAR = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*\Z")


def _text(value: Any, name: str, *, nonempty: bool = False) -> None:
    if not isinstance(value, str) or (nonempty and not value.strip()):
        raise ValueError(f"{name} must be {'nonempty ' if nonempty else ''}text")


def _json_value(value: Any) -> None:
    """Reject non-JSON values, non-finite floats and non-string object keys."""
    if value is None or type(value) in (str, int, bool):
        return
    if type(value) is float and math.isfinite(value):
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _json_value(item)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _text(key, "JSON key")
            _json_value(item)
        return
    # Detail metadata is deliberately JSON-only; coordinates/layout are not added.
    raise ValueError("graph metadata must contain only finite JSON values")


def _relative_url(value: str) -> None:
    _text(value, "link", nonempty=True)
    decoded = unquote(value)
    parsed = urlsplit(decoded)
    if (parsed.scheme or parsed.netloc or parsed.query or not parsed.path
            or decoded.startswith(("/", "\\")) or "\\" in decoded
            or any(ord(c) < 32 or ord(c) == 127 for c in decoded)):
        raise ValueError(f"link must be a relative publication URL: {value}")
    # Wiki source viewers live one level up. Other traversal is never needed.
    parts = PurePosixPath(parsed.path).parts
    if ".." in parts and not (parts[:2] == ("..", "source") and ".." not in parts[1:]):
        raise ValueError(f"link traverses outside publication: {value}")


@dataclass(frozen=True)
class LaneSpec:
    id: str
    label: str
    order: int


@dataclass(frozen=True)
class NodeKindSpec:
    id: str
    label: str
    tone: str = "default"


@dataclass(frozen=True)
class EdgeKindSpec:
    id: str
    label: str
    style: str = "solid"


@dataclass(frozen=True)
class ArchNode:
    id: str
    label: str
    lane: str
    kind: str
    status: str
    subtitle: str = ""
    owner: str = ""
    metrics: dict[str, int | str] = field(default_factory=dict)
    links: dict[str, str] = field(default_factory=dict)
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ArchEdge:
    id: str
    source: str
    target: str
    kind: str
    label: str = ""
    evidence: str = ""


@dataclass(frozen=True)
class ArchGraph:
    scope: str
    title: str
    subtitle: str = ""
    lanes: tuple[LaneSpec, ...] = ()
    node_kinds: tuple[NodeKindSpec, ...] = ()
    edge_kinds: tuple[EdgeKindSpec, ...] = ()
    nodes: tuple[ArchNode, ...] = ()
    edges: tuple[ArchEdge, ...] = ()
    notices: tuple[str, ...] = ()
    schema_version: int = 1

    def validate(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("unsupported ArchGraph schema_version")
        _text(self.scope, "scope", nonempty=True)
        _text(self.title, "title", nonempty=True)
        _text(self.subtitle, "subtitle")
        groups = (
            (self.lanes, LaneSpec), (self.node_kinds, NodeKindSpec),
            (self.edge_kinds, EdgeKindSpec), (self.nodes, ArchNode), (self.edges, ArchEdge),
        )
        if not isinstance(self.notices, (tuple, list)):
            raise ValueError("notices must be an array")
        for records, cls in groups:
            if not isinstance(records, (tuple, list)):
                raise ValueError(f"{cls.__name__} records must be an array")
            ids = set()
            for record in records:
                if not isinstance(record, cls):
                    raise ValueError(f"expected {cls.__name__}")
                _text(record.id, "id", nonempty=True)
                if record.id in ids:
                    raise ValueError(f"duplicate {cls.__name__} id: {record.id}")
                ids.add(record.id)
                _text(record.label, "label")
        for lane in self.lanes:
            if type(lane.order) is not int:
                raise ValueError("lane order must be an integer")
        for kind in self.node_kinds:
            _text(kind.tone, "tone")
            if kind.tone not in TONES:
                raise ValueError(f"invalid node tone: {kind.tone}")
        for kind in self.edge_kinds:
            _text(kind.style, "style")
            if kind.style not in STYLES:
                raise ValueError(f"invalid edge style: {kind.style}")
        lanes = {lane.id for lane in self.lanes}
        kinds = {kind.id for kind in self.node_kinds}
        edge_kinds = {kind.id for kind in self.edge_kinds}
        nodes = {node.id for node in self.nodes}
        for node in self.nodes:
            for name in ("lane", "kind", "status"):
                _text(getattr(node, name), name)
            if node.lane not in lanes or node.kind not in kinds or node.status not in STATUSES:
                raise ValueError(f"invalid lane, kind or status on node: {node.id}")
            _text(node.subtitle, "subtitle")
            _text(node.owner, "owner")
            if not isinstance(node.metrics, dict) or any(
                not isinstance(k, str) or type(v) not in (int, str) for k, v in node.metrics.items()
            ):
                raise ValueError("metrics must map strings to integers or strings")
            if not isinstance(node.links, dict) or set(node.links) - {"wiki", "source", "page"}:
                raise ValueError("unknown node link kind")
            for link in node.links.values():
                _relative_url(link)
            if not isinstance(node.detail, dict):
                raise ValueError("detail must be an object")
            _json_value(node.detail)
        for edge in self.edges:
            for name in ("source", "target", "kind"):
                _text(getattr(edge, name), name)
            if edge.source not in nodes or edge.target not in nodes:
                raise ValueError(f"dangling edge: {edge.id}")
            if edge.kind not in edge_kinds:
                raise ValueError(f"undeclared edge kind: {edge.kind}")
            _text(edge.evidence, "evidence")
        for notice in self.notices:
            _text(notice, "notice")

    def to_dict(self) -> dict[str, Any]:
        self.validate()
        return {
            "schema_version": self.schema_version,
            "scope": self.scope, "title": self.title, "subtitle": self.subtitle,
            "lanes": [asdict(x) for x in sorted(self.lanes, key=lambda x: (x.order, x.id))],
            "node_kinds": [asdict(x) for x in sorted(self.node_kinds, key=lambda x: x.id)],
            "edge_kinds": [asdict(x) for x in sorted(self.edge_kinds, key=lambda x: x.id)],
            "nodes": [asdict(x) for x in sorted(self.nodes, key=lambda x: x.id)],
            "edges": [asdict(x) for x in sorted(self.edges, key=lambda x: (x.source, x.target, x.kind, x.id))],
            "notices": sorted(set(self.notices)),
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> ArchGraph:
        """Decode and validate an untrusted v1 payload (no ignored extra fields)."""
        try:
            values = dict(payload)
            for key, kind in (("lanes", LaneSpec), ("node_kinds", NodeKindSpec),
                              ("edge_kinds", EdgeKindSpec), ("nodes", ArchNode), ("edges", ArchEdge)):
                if not isinstance(values[key], list):
                    raise ValueError(f"{key} must be an array")
                values[key] = tuple(kind(**record) for record in values[key])
            if not isinstance(values.get("notices", []), list):
                raise ValueError("notices must be an array")
            values["notices"] = tuple(values.get("notices", ()))
            if "schema_version" not in values:
                raise ValueError("schema_version is required")
            graph = cls(**values)
            graph.validate()
            return graph
        except (KeyError, TypeError, AttributeError) as error:
            raise ValueError("malformed ArchGraph v1 payload") from error

    def to_js_assignment(self, var_name: str) -> str:
        return js_assignment(self.to_dict(), var_name)


def js_assignment(payload: dict[str, Any], var_name: str) -> str:
    """Serialize a graph or graph-name mapping in the same canonical envelope."""
    if not isinstance(var_name, str) or not _VAR.fullmatch(var_name):
        raise ValueError("invalid JavaScript variable name")
    _json_value(payload)
    text = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return f"window.{var_name} = {text};\n"


def parse_js_assignment(text: str, expected_var: str) -> dict:
    if not isinstance(expected_var, str) or not _VAR.fullmatch(expected_var):
        raise ValueError("invalid JavaScript variable name")
    prefix = f"window.{expected_var} = "
    if not isinstance(text, str) or not text.startswith(prefix) or not text.endswith((";\n", ";")):
        raise ValueError("malformed graph JavaScript envelope")
    end = -2 if text.endswith(";\n") else -1

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError(f"non-JSON constant: {value}")

    try:
        result = json.loads(text[len(prefix):end], object_pairs_hook=unique_object,
                            parse_constant=invalid_constant)
    except (TypeError, json.JSONDecodeError) as error:
        raise ValueError("graph assignment must contain only JSON") from error
    if not isinstance(result, dict):
        raise ValueError("graph assignment must contain a JSON object")
    _json_value(result)
    return result


class ArchGraphBuilder:
    """Additive builder. Identical repeated records are no-ops; conflicts fail.

    Seed with an ArchGraph to enrich a generic graph without reimplementing it.
    Each add method accepts a spec instance or its constructor's keyword fields.
    """

    def __init__(self, scope: str | ArchGraph, title: str = "", subtitle: str = ""):
        graph = scope if isinstance(scope, ArchGraph) else ArchGraph(scope, title, subtitle)
        self.scope, self.title, self.subtitle = graph.scope, graph.title, graph.subtitle
        self._lanes: dict[str, LaneSpec] = {}
        self._node_kinds: dict[str, NodeKindSpec] = {}
        self._edge_kinds: dict[str, EdgeKindSpec] = {}
        self._nodes: dict[str, ArchNode] = {}
        self._edges: dict[str, ArchEdge] = {}
        self._notices: set[str] = set()
        if isinstance(scope, ArchGraph):
            graph.validate()
            for records, store in ((graph.lanes, self._lanes), (graph.node_kinds, self._node_kinds),
                                   (graph.edge_kinds, self._edge_kinds), (graph.nodes, self._nodes),
                                   (graph.edges, self._edges)):
                store.update((record.id, record) for record in records)
            self._notices.update(graph.notices)

    @staticmethod
    def _add(store, cls, record, fields):
        value = cls(**fields) if record is None else record
        if not isinstance(value, cls) or (record is not None and fields):
            raise ValueError(f"expected {cls.__name__} or its keyword fields")
        if value.id in store and store[value.id] != value:
            raise ValueError(f"conflicting duplicate {cls.__name__} id: {value.id}")
        store[value.id] = value
        return value

    def add_lane(self, record: LaneSpec | None = None, **fields) -> LaneSpec:
        return self._add(self._lanes, LaneSpec, record, fields)

    def add_node_kind(self, record: NodeKindSpec | None = None, **fields) -> NodeKindSpec:
        return self._add(self._node_kinds, NodeKindSpec, record, fields)

    def add_edge_kind(self, record: EdgeKindSpec | None = None, **fields) -> EdgeKindSpec:
        return self._add(self._edge_kinds, EdgeKindSpec, record, fields)

    def add_node(self, record: ArchNode | None = None, **fields) -> ArchNode:
        return self._add(self._nodes, ArchNode, record, fields)

    def add_edge(self, record: ArchEdge | None = None, **fields) -> ArchEdge:
        return self._add(self._edges, ArchEdge, record, fields)

    def add_notice(self, notice: str) -> None:
        _text(notice, "notice")
        self._notices.add(notice)

    def build(self) -> ArchGraph:
        graph = ArchGraph(self.scope, self.title, self.subtitle,
                          tuple(sorted(self._lanes.values(), key=lambda x: (x.order, x.id))),
                          tuple(sorted(self._node_kinds.values(), key=lambda x: x.id)),
                          tuple(sorted(self._edge_kinds.values(), key=lambda x: x.id)),
                          tuple(sorted(self._nodes.values(), key=lambda x: x.id)),
                          tuple(sorted(self._edges.values(), key=lambda x: (x.source, x.target, x.kind, x.id))),
                          tuple(sorted(self._notices)))
        graph.validate()
        return graph


# ---------------------------------------------------------------- safe discovery


def _relative_path(relative: str) -> PurePosixPath:
    if (not isinstance(relative, str) or not relative or "\\" in relative
            or ":" in relative or any(ord(c) < 32 for c in relative)):
        raise ValueError("source path must be a nonempty relative POSIX path")
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts or str(path) != relative:
        raise ValueError(f"unsafe source path: {relative}")
    return path


def _root_path(root: Path) -> Path:
    # abspath normalizes '.' but does not resolve/dereference links. Ancestors
    # of a selected workspace are not source traversal (worktrees may be nested).
    root = Path(os.path.abspath(root))
    for parent in (*reversed(root.parents), root):
        if parent.is_symlink():
            raise ValueError("source root must not traverse a symlink")
    if root.name in IGNORE_DIRECTORIES or root.name.endswith(".egg-info"):
        raise ValueError("source root is an ignored/private directory")
    # A selected worktree may itself live in scratch space, but selecting a
    # private descendant of that worktree must not bypass pruning. Inspect only
    # marker metadata, never git contents/config or a parent source tree.
    for ancestor in (root, *root.parents):
        marker = ancestor / ".git"
        if marker.exists() or marker.is_symlink():
            if any(part in IGNORE_DIRECTORIES or part.endswith(".egg-info")
                   for part in root.relative_to(ancestor).parts):
                raise ValueError("source root is inside an ignored/private directory")
            break
    return root


def _safe_path(root: Path, relative: str) -> Path:
    path = _relative_path(relative)
    if any(part in IGNORE_DIRECTORIES or part.endswith(".egg-info") for part in path.parts):
        raise ValueError(f"ignored/private source path: {relative}")
    if any(part.startswith(".env") or part.endswith((".pem", ".key")) for part in path.parts):
        raise ValueError(f"credential source path: {relative}")
    target = root
    for part in path.parts:
        target = target / part
        if target.is_symlink():
            raise ValueError(f"source symlinks are forbidden: {relative}")
    return target


@dataclass(frozen=True)
class PythonModule:
    path: str
    module: str
    metrics: dict[str, int]
    symbols: tuple[str, ...]


@dataclass(frozen=True)
class ExternalImport:
    source: str
    module: str
    evidence: str


@dataclass(frozen=True)
class PythonScan:
    """Paths (not ``mod:`` IDs) are used for module paths and edge endpoints."""
    modules: tuple[PythonModule, ...] = ()
    edges: tuple[ArchEdge, ...] = ()
    external_imports: tuple[ExternalImport, ...] = ()
    notices: tuple[str, ...] = ()


def _module_name(relative: str) -> str:
    parts = list(PurePosixPath(relative).with_suffix("").parts)
    # src-layout packages remain identifiable even when __init__.py is not public.
    if "src" in parts[:-1]:
        src_index = max(index for index, part in enumerate(parts[:-1]) if part == "src")
        parts = parts[src_index + 1:]
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


_STATEMENT_SUITES = {
    ast.FunctionDef: ("body",), ast.AsyncFunctionDef: ("body",), ast.ClassDef: ("body",),
    ast.For: ("body", "orelse"), ast.AsyncFor: ("body", "orelse"),
    ast.While: ("body", "orelse"), ast.If: ("body", "orelse"),
    ast.With: ("body",), ast.AsyncWith: ("body",),
    ast.Try: ("body", "orelse", "finalbody"), ast.TryStar: ("body", "orelse", "finalbody"),
}


def _statement_imports(body: list[ast.stmt]) -> list[ast.Import | ast.ImportFrom]:
    """Visit every statement suite, without walking irrelevant expression ASTs.

    Imports are statements: expressions, annotations, decorators and patterns
    cannot contain one. Exception handlers and match cases hold suites outside
    the usual body/orelse/finalbody fields and are included explicitly.
    """
    found = []
    pending = list(body)
    while pending:
        statement = pending.pop()
        kind = type(statement)
        if kind is ast.Import or kind is ast.ImportFrom:
            found.append(statement)
            continue
        for name in _STATEMENT_SUITES.get(kind, ()):
            pending.extend(getattr(statement, name))
        if kind is ast.Try or kind is ast.TryStar:
            for handler in statement.handlers:
                pending.extend(handler.body)
        elif kind is ast.Match:
            for case in statement.cases:
                pending.extend(case.body)
    return found


def scan_python_sources(root: Path, relative_paths: Iterable[str], *,
                        external_prefixes: Iterable[str] = ()) -> PythonScan:
    """Parse exactly the admitted files; never recurse or import source code.

    Missing/non-file inputs and undecodable/unparseable modules produce notices.
    All input paths are checked before reading any source. Import evidence is
    retained per statement (distinct statements may yield parallel edges).
    """
    root = _root_path(root)
    paths = sorted(set(relative_paths))
    targets = [(relative, _safe_path(root, relative)) for relative in paths]
    prefixes = tuple(sorted(set(external_prefixes)))
    notices: set[str] = set()
    modules: list[PythonModule] = []
    imports: dict[str, list[ast.Import | ast.ImportFrom]] = {}
    for relative, target in targets:
        if target.suffix != ".py":
            continue
        if not target.is_file():
            notices.add(f"missing Python source: {relative}")
            continue
        try:
            text = target.read_text(encoding="utf-8")
            tree = ast.parse(text, filename=relative)
        except (SyntaxError, UnicodeDecodeError) as error:
            line = getattr(error, "lineno", None)
            notices.add(f"{type(error).__name__}: {relative}" + (f":{line}" if line else ""))
            continue
        classes = [node.name for node in tree.body if isinstance(node, ast.ClassDef)]
        functions = [node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
        modules.append(PythonModule(relative, _module_name(relative),
                                    {"lines": len(text.splitlines()), "classes": len(classes),
                                     "functions": len(functions)}, tuple(sorted(classes + functions))))
        imports[relative] = _statement_imports(tree.body)
        # Retain only small import records, not a previous module's full AST
        # while allocating the next one (important for large test expressions).
        del tree
    if not modules:
        notices.add("no Python modules discovered")
    # A name can occur in multiple source roots. Resolve locally first and never
    # guess across ambiguous roots (common for tests and multiple Operations).
    index: dict[str, list[str]] = {}
    for module in modules:
        index.setdefault(module.module, []).append(module.path)
    edges: dict[str, ArchEdge] = {}
    external: set[ExternalImport] = set()
    for module in modules:
        is_package = PurePosixPath(module.path).name == "__init__.py"
        package = module.module if is_package else module.module.rpartition(".")[0]
        own_prefix = module.path.split("/src/", 1)[0] if "/src/" in module.path else None
        directory = module.path.rpartition("/")[0]
        sibling_prefix = directory + "/" if directory else ""

        def resolve(name: str) -> str | None:
            candidates = index.get(name, [])
            if len(candidates) == 1:
                return candidates[0]
            if len(candidates) > 1:
                local = [p for p in candidates if own_prefix and p.startswith(own_prefix + "/src/")]
                if len(local) == 1:
                    return local[0]
            # Non-package scripts commonly import a sibling by its bare name.
            sibling = sibling_prefix + name.replace(".", "/") + ".py"
            return sibling if sibling in imports else None

        for node in imports[module.path]:
            evidence = f"{module.path}:{node.lineno}"
            names: list[str]
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
                bases = []
            else:
                if node.level:
                    package_parts = package.split(".")
                    if node.level > len(package_parts):
                        notices.add(f"unresolved relative import: {evidence}")
                        continue
                    base_parts = package_parts[:len(package_parts) - node.level + 1]
                    base = ".".join(p for p in base_parts + ([node.module] if node.module else []) if p)
                else:
                    base = node.module or ""
                names = [f"{base}.{alias.name}" if base else alias.name
                         for alias in node.names if alias.name != "*"]
                bases = [base] if base else []
            for name in sorted(set(names + bases)):
                if any(name == prefix or name.startswith(prefix + ".") for prefix in prefixes):
                    external.add(ExternalImport(module.path, name, evidence))
            targets_found = {target for name in names if (target := resolve(name))}
            # from pkg import symbol depends on pkg; from pkg import child also
            # depends on the package initializer, if it is in the admitted set.
            targets_found.update(target for name in bases if (target := resolve(name)))
            # Absolute dotted imports execute each admitted package initializer,
            # not just the leaf module. Do not mistake an ordinary prefix .py
            # module for a package or invent links to unscanned initializers.
            if isinstance(node, ast.Import) or node.level == 0:
                for name in names + bases:
                    parts = name.split(".")
                    for length in range(1, len(parts)):
                        target = resolve(".".join(parts[:length]))
                        if target and (target == "__init__.py" or target.endswith("/__init__.py")):
                            targets_found.add(target)
            for target in sorted(targets_found):
                if target == module.path:
                    continue
                edge_id = f"imports:{module.path}->{target}@{node.lineno}"
                edges[edge_id] = ArchEdge(edge_id, module.path, target, "imports", evidence=evidence)
    return PythonScan(tuple(modules), tuple(sorted(edges.values(), key=lambda e: (e.source, e.target, e.id))),
                      tuple(sorted(external, key=lambda e: (e.source, e.module, e.evidence))), tuple(sorted(notices)))


# ---------------------------------------------------------------- Operation topology


def build_operation_graph(config: WikiConfig, data: Data | None = None, *, graph_id: str = "auto") -> ArchGraph:
    """Derive a public Operation graph from WikiConfig without an adapter.

    IDs: ``wiki:<slug>``, ``doc:<document-key>``, ``mod:<public-path>``,
    ``source:<other-public-path>``. Source links use wiki-relative viewer URLs.
    Trace details preserve non-public references as text, never source links.
    Acceptance IDs live on their wiki page; canonical prose stays in documents.
    Public traces share one edge per wiki/source endpoint with combined exact
    symbol/acceptance evidence. Non-public trace detail maps role -> reference ->
    acceptance IDs, preserving associations without repeated reference inventories.
    """
    from .wiki import BuildError, source_href

    try:
        root = _root_path(config.operation_root)
        public = set(config.public_sources)
        # Check every admitted path, including non-Python sources and documents.
        for relative in sorted(public):
            _safe_path(root, relative)
        nav = config.nav_order()
        if len(nav) != len(set(nav)) or any(not re.fullmatch(r"[a-z][a-z0-9-]*", s) for s in nav):
            raise ValueError("wiki navigation must contain unique safe slugs")
        builder = ArchGraphBuilder(f"operation:{config.operation_id}", config.title, f"Static source topology ({graph_id})")
        for kind, label in (("wiki", "Wiki"), ("document", "Document"), ("module", "Python module"), ("source", "Source")):
            builder.add_node_kind(id=kind, label=label)
        for kind in ("documents", "purpose_map", "imports", "traces"):
            builder.add_edge_kind(id=kind, label=kind.replace("_", " "))
        if nav:
            builder.add_lane(id="wiki", label="Wiki", order=0)
        page_nodes = {}
        for group, slugs in config.groups:
            for slug in slugs:
                page_nodes[slug] = ArchNode(f"wiki:{slug}", config.labels.get(slug, slug), "wiki", "wiki", "implemented",
                                            subtitle=group, owner=config.operation_id, links={"wiki": f"{slug}.html"})
        source_nodes: dict[str, str] = {}
        if config.documents:
            builder.add_lane(id="docs", label="Documents", order=1)
        for key, (relative, title) in sorted(config.documents.items()):
            if relative not in public:
                raise ValueError(f"document is not in public_sources: {relative}")
            if not _safe_path(root, relative).is_file():
                raise ValueError(f"document is not a regular public source: {relative}")
            source_nodes.setdefault(relative, f"doc:{key}")
            builder.add_node(id=f"doc:{key}", label=title, lane="docs", kind="document", status="contract",
                             owner=config.operation_id, links={"source": source_href(relative)}, subtitle=relative)
            # The documents table is a source inventory shared by the wiki pages.
            for slug in nav:
                builder.add_edge(id=f"documents:wiki:{slug}->doc:{key}", source=f"wiki:{slug}", target=f"doc:{key}",
                                 kind="documents", evidence=f"documents:{key}")
        scan = scan_python_sources(root, (p for p in public if p.endswith(".py")))
        folders = sorted({str(PurePosixPath(module.path).parent) for module in scan.modules})
        for order, folder in enumerate(folders, 2):
            builder.add_lane(id=f"python:{folder}", label=folder, order=order)
        for module in scan.modules:
            source_nodes[module.path] = f"mod:{module.path}"
            builder.add_node(id=f"mod:{module.path}", label=PurePosixPath(module.path).name,
                             lane=f"python:{PurePosixPath(module.path).parent}", kind="module", status="implemented",
                             subtitle=module.path, owner=config.operation_id, metrics=module.metrics,
                             links={"source": source_href(module.path)}, detail={"symbols": list(module.symbols)})
        for edge in scan.edges:
            builder.add_edge(replace(edge, source=f"mod:{edge.source}", target=f"mod:{edge.target}"))
        for notice in scan.notices:
            builder.add_notice(notice)

        def source_node(relative: str) -> str:
            if relative not in public:
                raise ValueError(f"source is not in public_sources: {relative}")
            if not _safe_path(root, relative).is_file():
                raise ValueError(f"source is not a regular public source: {relative}")
            if relative not in source_nodes:
                builder.add_lane(id="sources", label="Sources", order=2 + len(folders))
                source_nodes[relative] = f"source:{relative}"
                builder.add_node(id=source_nodes[relative], label=PurePosixPath(relative).name, lane="sources",
                                 kind="source", status="unknown", subtitle=relative, owner=config.operation_id,
                                 links={"source": source_href(relative)})
            return source_nodes[relative]

        for entry in config.purpose_map:
            slug, relative = entry["page"], entry["source"]
            if slug not in page_nodes:
                raise ValueError(f"purpose_map references missing wiki page: {slug}")
            target = source_node(relative)
            purpose = entry.get("purpose", "")
            # Include purpose in the ID to preserve distinct mappings to one file.
            builder.add_edge(id=f"purpose_map:wiki:{slug}->{target}:{purpose}", source=f"wiki:{slug}", target=target,
                             kind="purpose_map", label=purpose, evidence="purpose_map")
        if data is not None:
            acceptance = getattr(data, "acceptance", {})
            trace = getattr(data, "trace", {})
            for capability, entries in sorted(acceptance.items()):
                slug = capability.lower()
                if slug not in page_nodes:
                    builder.add_notice(f"acceptance page not in navigation: {capability}")
                    continue
                # The canonical acceptance prose is already linked through the
                # documents inventory. Keep IDs here, not a second copy of that
                # prose or of public symbols also present in edge evidence.
                grouped: dict[str, dict[tuple[str, str], set[str]]] = {}
                non_public: dict[str, dict[str, set[str]]] = {}
                acceptance_ids = sorted({acceptance_id for acceptance_id, _ in entries})
                for acceptance_id in acceptance_ids:
                    code, tests = trace.get(acceptance_id, ([], []))
                    for role, references in (("code", code), ("tests", tests)):
                        for reference in sorted(set(references)):
                            # Preserve exact file::symbol strings and role/ID
                            # associations. No non-public reference is read.
                            relative = reference.split(":", 1)[0]
                            if relative in public:
                                target = source_node(relative)
                                grouped.setdefault(target, {}).setdefault((role, reference), set()).add(acceptance_id)
                            else:
                                non_public.setdefault(role, {}).setdefault(reference, set()).add(acceptance_id)
                for target, references in sorted(grouped.items()):
                    linked_ids = sorted({item for ids in references.values() for item in ids})
                    evidence = "; ".join(
                        f"{role}: {reference} [{', '.join(sorted(ids))}]"
                        for (role, reference), ids in sorted(references.items())
                    )
                    builder.add_edge(id=f"traces:wiki:{slug}->{target}", source=f"wiki:{slug}", target=target,
                                     kind="traces", label=", ".join(linked_ids), evidence=evidence)
                detail: dict[str, Any] = {"acceptance": acceptance_ids}
                if non_public:
                    detail["non_public_trace"] = {
                        role: {reference: sorted(ids) for reference, ids in sorted(references.items())}
                        for role, references in sorted(non_public.items())
                    }
                page_nodes[slug] = replace(page_nodes[slug], detail=detail)
            # Preserve orphan trace entries as unlinked metadata rather than lose provenance.
            known = {entry[0] for entries in acceptance.values() for entry in entries}
            orphan = {key: {"code": sorted(code), "tests": sorted(tests)}
                      for key, (code, tests) in sorted(trace.items()) if key not in known}
            if orphan and nav:
                first = nav[0]
                page_nodes[first] = replace(page_nodes[first], detail={**page_nodes[first].detail, "unmapped_trace": orphan})
        for node in page_nodes.values():
            builder.add_node(node)
        return builder.build()
    except (ValueError, KeyError, TypeError) as error:
        raise BuildError(str(error)) from error


# ---------------------------------------------------------------- exact queries


def _adjacency(graph: ArchGraph, direction: str) -> dict[str, set[str]]:
    graph.validate()
    if direction not in {"in", "out", "both"}:
        raise ValueError("direction must be in, out or both")
    adjacent = {node.id: set() for node in graph.nodes}
    for edge in graph.edges:
        if direction in {"out", "both"}:
            adjacent[edge.source].add(edge.target)
        if direction in {"in", "both"}:
            adjacent[edge.target].add(edge.source)
    return adjacent


def neighbors(graph: ArchGraph, node_id: str, *, direction: str = "both", depth: int = 1) -> dict[str, int]:
    """ID -> minimum hop distance, excluding the seed, ordered by (distance, ID)."""
    if type(depth) is not int or depth < 0:
        raise ValueError("depth must be a nonnegative integer")
    adjacent = _adjacency(graph, direction)
    if node_id not in adjacent:
        raise ValueError(f"unknown node: {node_id}")
    distances = {node_id: 0}
    queue = deque([node_id])
    while queue:
        current = queue.popleft()
        if distances[current] >= depth:
            continue
        for target in sorted(adjacent[current]):
            if target not in distances:
                distances[target] = distances[current] + 1
                queue.append(target)
    del distances[node_id]
    return dict(sorted(distances.items(), key=lambda item: (item[1], item[0])))


def impact_radius(graph: ArchGraph, node_id: str, *, depth: int = 2) -> dict[str, int]:
    """Reverse dependency traversal: downstream consumers affected by this node."""
    return neighbors(graph, node_id, direction="in", depth=depth)


def shortest_path(graph: ArchGraph, source_id: str, target_id: str, *, directed: bool = False) -> tuple[str, ...]:
    """Shortest ID path; lexicographic tie breaking; () when disconnected."""
    adjacent = _adjacency(graph, "out" if directed else "both")
    for node_id in (source_id, target_id):
        if node_id not in adjacent:
            raise ValueError(f"unknown node: {node_id}")
    previous: dict[str, str | None] = {source_id: None}
    queue = deque([source_id])
    while queue:
        current = queue.popleft()
        if current == target_id:
            result = [current]
            while previous[current] is not None:
                current = previous[current]
                result.append(current)
            return tuple(reversed(result))
        for target in sorted(adjacent[current]):
            if target not in previous:
                previous[target] = current
                queue.append(target)
    return ()


def summary(graph: ArchGraph) -> dict[str, Any]:
    graph.validate()
    degree = Counter({node.id: 0 for node in graph.nodes})
    for edge in graph.edges:
        degree[edge.source] += 1
        degree[edge.target] += 1
    return {
        "scope": graph.scope, "nodes": len(graph.nodes), "edges": len(graph.edges),
        "by_lane": dict(sorted(Counter(n.lane for n in graph.nodes).items())),
        "by_kind": dict(sorted(Counter(n.kind for n in graph.nodes).items())),
        "by_status": dict(sorted(Counter(n.status for n in graph.nodes).items())),
        "hubs": [{"id": node_id, "degree": count} for node_id, count in
                 sorted(degree.items(), key=lambda item: (-item[1], item[0]))[:10]],
        "notices": sorted(set(graph.notices)),
    }


# ---------------------------------------------------------------- ephemeral CLI


def _ignored_name(name: str) -> bool:
    return (name in IGNORE_DIRECTORIES or name.startswith(".") or name.endswith(".egg-info")
            or name.endswith((".pem", ".key", ".log", "~")))


def _ignore_rules(root: Path) -> list[tuple[str, bool, bool]]:
    """Read the sole root ignore policy, without invoking git or entering .git.

    Rules are relative POSIX globs; directory matches prune before scandir. The
    hard private/ignored names above cannot be re-included by a negation.
    """
    policy = root / ".gitignore"
    if policy.is_symlink():
        raise ValueError("ignore policy must not be a symlink")
    if not policy.is_file():
        return []
    result = []
    for raw in policy.read_text(encoding="utf-8").splitlines():
        raw = raw.strip()
        if not raw or raw.startswith("#"):
            continue
        include = raw.startswith("!")
        pattern = raw[1:] if include else raw
        directory = pattern.endswith("/")
        anchored = pattern.startswith("/")
        pattern = pattern.strip("/")
        # Preserve anchoring for single-component patterns.
        result.append((("/" if anchored else "") + pattern, include, directory))
    return result


def _policy_ignored(relative: str, is_dir: bool, rules: list[tuple[str, bool, bool]]) -> bool:
    ignored = False
    for pattern, include, directory in rules:
        if directory and not is_dir:
            continue
        anchored = pattern.startswith("/")
        pattern = pattern.lstrip("/")
        value = relative if anchored or "/" in pattern else relative.rsplit("/", 1)[-1]
        if fnmatch.fnmatchcase(value, pattern):
            ignored = not include
    return ignored


def _discover(root: Path, includes: Iterable[str]) -> tuple[list[str], list[str]]:
    root = _root_path(root)
    rules = _ignore_rules(root)
    paths: set[str] = set()
    notices: set[str] = set()

    def walk(directory: Path) -> None:
        with os.scandir(directory) as entries:
            for entry in sorted(entries, key=lambda e: e.name):
                # Prune by name *before* metadata or recursion, including .git files.
                if _ignored_name(entry.name):
                    continue
                relative = (directory / entry.name).relative_to(root).as_posix()
                if entry.is_symlink():
                    raise ValueError(f"source symlinks are forbidden: {relative}")
                is_dir = entry.is_dir(follow_symlinks=False)
                if _policy_ignored(relative, is_dir, rules):
                    continue
                if is_dir:
                    walk(directory / entry.name)
                elif entry.is_file(follow_symlinks=False) and entry.name.endswith(".py"):
                    paths.add(relative)

    for relative in sorted(set(includes) or {"."}):
        if relative == ".":
            target = root
        else:
            target = _safe_path(root, relative)
            # Explicit includes cannot bypass the default/ignore policy.
            accumulated = []
            for part in PurePosixPath(relative).parts:
                accumulated.append(part)
                prefix = "/".join(accumulated)
                if _ignored_name(part) or _policy_ignored(prefix, True, rules):
                    raise ValueError(f"include is ignored/private: {relative}")
        if target.is_dir():
            walk(target)
        elif target.is_file() and target.suffix == ".py":
            paths.add(relative)
        else:
            notices.add(f"missing or empty include: {relative}")
    return sorted(paths), sorted(notices)


def _cli_graph(root: Path, includes: Iterable[str]) -> ArchGraph:
    root = _root_path(root)
    paths, notices = _discover(root, includes)
    scan = scan_python_sources(root, paths)
    builder = ArchGraphBuilder("cli:repo", "Python source topology")
    builder.add_node_kind(id="module", label="Python module")
    builder.add_edge_kind(id="imports", label="imports")
    lanes = sorted({p.path.split("/", 1)[0] if "/" in p.path else "." for p in scan.modules})
    for order, lane in enumerate(lanes):
        builder.add_lane(id=lane, label=lane, order=order)
    for module in scan.modules:
        lane = module.path.split("/", 1)[0] if "/" in module.path else "."
        builder.add_node(id=module.path, label=PurePosixPath(module.path).name, lane=lane,
                         kind="module", status="implemented", subtitle=module.path,
                         metrics=module.metrics, detail={"symbols": list(module.symbols)})
    for edge in scan.edges:
        builder.add_edge(edge)
    for notice in notices + list(scan.notices):
        builder.add_notice(notice)
    return builder.build()


def main(argv: list[str] | None = None) -> int:
    # Prevent late imports from emitting bytecode even when called without -B.
    sys.dont_write_bytecode = True
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("scan", "summary", "neighbors", "impact", "path"):
        sub = subparsers.add_parser(command)
        sub.add_argument("--root", type=Path, default=Path("."))
        sub.add_argument("--include", nargs="+", action="extend", default=[])
        sub.add_argument("--json", action="store_true", help="emit compact JSON")
        sub.add_argument("--out", type=Path, help="explicitly write output instead of stdout")
        if command in {"neighbors", "impact"}:
            sub.add_argument("node_id")
            sub.add_argument("--depth", type=int, default=2 if command == "impact" else 1)
        if command == "neighbors":
            sub.add_argument("--direction", choices=("in", "out", "both"), default="both")
        if command == "path":
            sub.add_argument("source_id")
            sub.add_argument("target_id")
            sub.add_argument("--directed", action="store_true")
    args = parser.parse_args(argv)
    try:
        graph = _cli_graph(args.root, args.include)
        if args.command == "scan":
            result = graph.to_dict()
        elif args.command == "summary":
            result = summary(graph)
        elif args.command == "neighbors":
            result = neighbors(graph, args.node_id, direction=args.direction, depth=args.depth)
        elif args.command == "impact":
            result = impact_radius(graph, args.node_id, depth=args.depth)
        else:
            result = shortest_path(graph, args.source_id, args.target_id, directed=args.directed)
        output = json.dumps(result, ensure_ascii=True, sort_keys=True,
                            **({"separators": (",", ":")} if args.json else {"indent": 2})) + "\n"
        if args.out is None:
            print(output, end="")
        else:
            # Explicit output is the only write. Do not follow a symlink target
            # or parent, nor truncate non-regular files such as a FIFO/device.
            target = Path(os.path.abspath(args.out))
            for path in (*reversed(target.parents), target):
                if path.is_symlink():
                    raise ValueError("output must not traverse a symlink")
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NONBLOCK | os.O_NOFOLLOW
            if target.exists() and not target.is_file():
                raise ValueError("output must be a regular file")
            descriptor = os.open(target, flags, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ValueError("output must be a regular file")
                stream.write(output)
        return 0
    except (ValueError, OSError) as error:
        # OSError text may contain absolute host paths; report only its class.
        message = type(error).__name__ if isinstance(error, OSError) else str(error)
        print(f"arch_graph: {message}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
