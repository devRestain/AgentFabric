"""ArchGraph v1 contracts, static discovery boundaries, queries and CLI behavior."""

import ast
import contextlib
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from operationkit.arch_graph import (
    ArchEdge, ArchGraph, ArchGraphBuilder, ArchNode, EdgeKindSpec, LaneSpec,
    NodeKindSpec, _discover, _statement_imports, build_operation_graph, impact_radius, js_assignment,
    main, neighbors, parse_js_assignment, scan_python_sources, shortest_path, summary,
)
from operationkit.wiki import BuildError, WikiConfig, source_href


class GraphFixture(unittest.TestCase):
    def temp_root(self):
        temporary = tempfile.TemporaryDirectory(prefix="operationkit-graph-")
        self.addCleanup(temporary.cleanup)
        return Path(temporary.name)

    def put(self, root, relative, text=""):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def graph(self, cyclic=False):
        builder = ArchGraphBuilder("test", "Test")
        builder.add_lane(LaneSpec("code", "Code", 0))
        builder.add_node_kind(NodeKindSpec("module", "Module"))
        builder.add_edge_kind(EdgeKindSpec("imports", "Imports"))
        for name in "abcdez":
            builder.add_node(ArchNode(name, name.upper(), "code", "module", "implemented"))
        # A diamond plus an isolated node; edges point consumer -> dependency.
        for source, target in ("ab", "ac", "bd", "cd", "de"):
            builder.add_edge(ArchEdge(source + target, source, target, "imports"))
        if cyclic:
            builder.add_edge(ArchEdge("db", "d", "b", "imports"))
        return builder.build()


class ModelTest(GraphFixture):
    def test_canonical_serialization_survives_shuffled_input(self):
        original = self.graph(True)
        expected = original.to_js_assignment("GRAPH")
        rng = random.Random(527)
        for _ in range(12):
            values = {}
            for name in ("lanes", "nodes", "edges", "node_kinds", "edge_kinds"):
                items = list(getattr(original, name))
                rng.shuffle(items)
                values[name] = tuple(items)
            graph = replace(original, **values)
            self.assertEqual(graph.to_js_assignment("GRAPH"), expected)
        self.assertTrue(expected.startswith("window.GRAPH = {"))
        self.assertTrue(expected.endswith(";\n"))
        self.assertNotIn("\n", expected[:-1])
        self.assertEqual(parse_js_assignment(expected, "GRAPH"), original.to_dict())
        self.assertEqual(ArchGraph.from_dict(original.to_dict()), original)

    def test_full_canonical_order_and_nested_mapping_order(self):
        node = replace(self.graph().nodes[0], metrics={"z": 1, "a": 2}, detail={"z": {"b": 2, "a": 1}, "a": []})
        graph = replace(self.graph(), nodes=(node, *self.graph().nodes[1:]),
                        lanes=(LaneSpec("unused-z", "Z", 0), LaneSpec("code", "Code", 1), LaneSpec("unused-a", "A", 0)),
                        notices=("z", "a", "z"))
        payload = graph.to_dict()
        self.assertEqual([item["id"] for item in payload["lanes"]], ["unused-a", "unused-z", "code"])
        self.assertEqual(payload["notices"], ["a", "z"])
        self.assertEqual(payload["edges"], sorted(payload["edges"], key=lambda e: (e["source"], e["target"], e["kind"], e["id"])))
        reordered = replace(node, metrics={"a": 2, "z": 1}, detail={"a": [], "z": {"a": 1, "b": 2}})
        self.assertEqual(graph.to_js_assignment("G"), replace(graph, nodes=(reordered, *graph.nodes[1:])).to_js_assignment("G"))

    def test_builder_additive_idempotent_and_conflicting_records(self):
        original = self.graph()
        builder = ArchGraphBuilder(original)
        for method, record in ((builder.add_lane, original.lanes[0]),
                               (builder.add_node_kind, original.node_kinds[0]),
                               (builder.add_edge_kind, original.edge_kinds[0]),
                               (builder.add_node, original.nodes[0]),
                               (builder.add_edge, original.edges[0])):
            self.assertEqual(method(record), record)
            with self.assertRaisesRegex(ValueError, "duplicate"):
                method(replace(record, label="Different"))
        builder.add_notice("new")
        builder.add_notice("new")
        self.assertEqual(builder.build().notices, ("new",))
        builder.add_node(id="extra", label="Extra", lane="code", kind="module", status="planned")
        self.assertEqual(len(builder.build().nodes), 7)
        self.assertEqual(len(original.nodes), 6)

    def test_duplicate_ids_dangling_edges_and_invalid_declarations(self):
        graph = self.graph()
        cases = [
            replace(graph, nodes=(*graph.nodes, graph.nodes[0])),
            replace(graph, lanes=(*graph.lanes, graph.lanes[0])),
            replace(graph, node_kinds=(*graph.node_kinds, graph.node_kinds[0])),
            replace(graph, edge_kinds=(*graph.edge_kinds, graph.edge_kinds[0])),
            replace(graph, edges=(*graph.edges, graph.edges[0])),
            replace(graph, edges=(replace(graph.edges[0], target="missing"),)),
            replace(graph, edges=(replace(graph.edges[0], kind="missing"),)),
            replace(graph, lanes=(LaneSpec("code", "Code", True),)),
            replace(graph, node_kinds=(NodeKindSpec("module", "Module", "red"),)),
            replace(graph, edge_kinds=(EdgeKindSpec("imports", "Imports", "wavy"),)),
            replace(graph, schema_version=2), replace(graph, schema_version=True),
        ]
        for invalid in cases:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                invalid.to_dict()
        for change in ({"id": ""}, {"lane": "missing"}, {"kind": "missing"}, {"status": "running"},
                       {"status": []}, {"metrics": {"count": True}}, {"metrics": {1: "bad"}},
                       {"links": {"other": "index.html"}}, {"detail": {"bad": object()}},
                       {"detail": {"bad": float("nan")}}, {"detail": []}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                replace(graph, nodes=(replace(graph.nodes[0], **change), *graph.nodes[1:])).validate()

    def test_relative_links_only_and_json_metadata(self):
        graph = self.graph()
        for link in ("https://example.com/a", "//example.com/a", "/etc/passwd", "../../private", "../other/a",
                     "javascript:alert(1)", "index.html?token=x", "index.html\n", "a\\b", "%2f%2fevil/a"):
            with self.subTest(link=link), self.assertRaises(ValueError):
                replace(graph, nodes=(replace(graph.nodes[0], links={"source": link}), *graph.nodes[1:])).validate()
        node = replace(graph.nodes[0], links={"wiki": "index.html#part", "source": "../source/src/pkg/a.py.html"},
                       detail={"unicode": "한글", "score": 0.5, "nested": [None, True, 7]})
        self.assertEqual(ArchGraph.from_dict(replace(graph, nodes=(node, *graph.nodes[1:])).to_dict()).nodes[0], node)

    def test_malformed_graph_payload_is_not_partially_accepted(self):
        payload = self.graph().to_dict()
        for change in ({"schema_version": "1"}, {"nodes": {}}, {"notices": "notice"},
                       {"extra": 3}, {"nodes": [{"id": "incomplete"}]}, {"edges": [None]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                ArchGraph.from_dict({**payload, **change})
        del payload["schema_version"]
        with self.assertRaises(ValueError):
            ArchGraph.from_dict(payload)

    def test_assignment_parser_rejects_executable_and_non_json_envelopes(self):
        for text in (
            ' window.G = {};\n', 'window.X = {};\n', 'window.G={};\n',
            'window.G = {};\nalert(1);\n', 'window.G = {};;\n', 'window.G = {};\n\n',
            'window.G = {x:1};\n', 'window.G = undefined;', 'window.G = (() => ({}))();',
            'window.G = [];', 'window.G = {"a":NaN};', 'window.G = {"a":Infinity};',
            'window.G = {"a":1,"a":2};', 'window.G = {"nested":{"a":1,"a":2}};',
            'window.G = {"overflow":1e999};',
            'window.G = {}; /* code */', 'window.G = {"x":1}; window.G={};',
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_js_assignment(text, "G")
        self.assertEqual(parse_js_assignment('window.G = {};', "G"), {})
        self.assertEqual(parse_js_assignment(js_assignment({"auto": self.graph().to_dict()}, "GRAPHS"), "GRAPHS")["auto"], self.graph().to_dict())
        for name in ("G;evil()", "a.b", "", "1invalid"):
            with self.assertRaises(ValueError):
                self.graph().to_js_assignment(name)
            with self.assertRaises(ValueError):
                parse_js_assignment("window.G = {};", name)


class PythonScanTest(GraphFixture):
    def sources(self, root):
        sources = {
            "src/pkg/__init__.py": "from . import a\n",
            "src/pkg/a.py": (
                "from . import b\nfrom pkg.b import work\nimport pkg.b as alias\n"
                "from operationkit.canonical import digest\nimport operationkit.exops\n"
                "class Public:\n    def method(self):\n        pass\n"
                "def top():\n    import pkg.b\nasync def async_top():\n    pass\n"
            ),
            "src/pkg/b.py": "from .sub import c\ndef work():\n    return 1\n",
            "src/pkg/sub/__init__.py": "",
            "src/pkg/sub/c.py": "from ..a import top\nfrom .. import b\n",
        }
        for relative, text in sources.items():
            self.put(root, relative, text)
        return sources

    def test_metrics_relative_absolute_nested_and_external_imports(self):
        root = self.temp_root()
        sources = self.sources(root)
        scan = scan_python_sources(root, sources, external_prefixes=("operationkit",))
        modules = {module.path: module for module in scan.modules}
        a = modules["src/pkg/a.py"]
        self.assertEqual(a.module, "pkg.a")
        self.assertEqual(a.metrics, {"lines": 12, "classes": 1, "functions": 2})
        self.assertEqual(a.symbols, ("Public", "async_top", "top"))
        a_b = [e.evidence for e in scan.edges if e.source == "src/pkg/a.py" and e.target == "src/pkg/b.py"]
        self.assertEqual(set(a_b), {"src/pkg/a.py:1", "src/pkg/a.py:2", "src/pkg/a.py:3", "src/pkg/a.py:10"})
        self.assertIn(("src/pkg/sub/c.py", "src/pkg/a.py", "src/pkg/sub/c.py:1"),
                      {(e.source, e.target, e.evidence) for e in scan.edges})
        self.assertIn(("src/pkg/sub/c.py", "src/pkg/b.py", "src/pkg/sub/c.py:2"),
                      {(e.source, e.target, e.evidence) for e in scan.edges})
        self.assertIn(("operationkit.canonical", "src/pkg/a.py:4"), {(e.module, e.evidence) for e in scan.external_imports})
        self.assertIn(("operationkit.exops", "src/pkg/a.py:5"), {(e.module, e.evidence) for e in scan.external_imports})
        self.assertEqual(scan.notices, ())
        self.assertFalse(scan_python_sources(root, sources, external_prefixes=("operation",)).external_imports)

    def test_statement_traversal_matches_full_ast_for_every_suite(self):
        source = '''
import outer
class C:
    import in_class
    def method(self):
        import in_method
async def run():
    async with context():
        import in_async_with
    async for item in source():
        import in_async_for
    else:
        import async_else
if condition:
    import in_if
else:
    import if_else
for item in source:
    import in_for
else:
    import for_else
while condition:
    import in_while
else:
    import while_else
with context():
    import in_with
try:
    import in_try
except Exception:
    import in_except
else:
    import try_else
finally:
    import in_finally
try:
    import in_try_star
except* Exception:
    import in_except_star
match value:
    case [item] if condition:
        import in_match
'''
        tree = ast.parse(source)
        expected = {ast.dump(node, include_attributes=True) for node in ast.walk(tree)
                    if isinstance(node, (ast.Import, ast.ImportFrom))}
        actual = {ast.dump(node, include_attributes=True) for node in _statement_imports(tree.body)}
        self.assertEqual(actual, expected)
        self.assertEqual(len(actual), 20)

    def test_absolute_dotted_imports_include_all_admitted_package_initializers(self):
        root = self.temp_root()
        paths = ["src/pkg/__init__.py", "src/pkg/sub/__init__.py", "src/pkg/sub/leaf.py", "src/pkg/user.py"]
        for relative in paths:
            self.put(root, relative, "")
        self.put(root, paths[-1], "import pkg.sub.leaf\nfrom pkg.sub.leaf import work\nfrom pkg.sub import leaf\n")
        scan = scan_python_sources(root, paths)
        self.assertEqual({(edge.target, edge.evidence) for edge in scan.edges},
                         {(target, f"src/pkg/user.py:{line}") for target in paths[:-1] for line in (1, 2, 3)})
        # Only explicitly admitted files may become dependency endpoints.
        filtered = scan_python_sources(root, paths[2:])
        self.assertEqual({edge.target for edge in filtered.edges}, {"src/pkg/sub/leaf.py"})

    def test_scan_input_order_does_not_change_bytes(self):
        root = self.temp_root()
        sources = self.sources(root)
        expected = scan_python_sources(root, sources)
        self.assertEqual(expected, scan_python_sources(root, reversed(sources)))
        config = WikiConfig("sample", "Sample", root, root / "wiki", (), public_sources=tuple(sources))
        first = build_operation_graph(config).to_js_assignment("G")
        self.assertEqual(first, build_operation_graph(replace(config, public_sources=tuple(reversed(sources)))).to_js_assignment("G"))

    def test_root_package_and_sibling_script_imports(self):
        root = self.temp_root()
        for relative, text in {"__init__.py": "", "a.py": "from . import b\n", "b.py": "",
                               "tools/one.py": "import two\n", "tools/two.py": ""}.items():
            self.put(root, relative, text)
        scan = scan_python_sources(root, ["__init__.py", "a.py", "b.py", "tools/one.py", "tools/two.py"])
        self.assertIn(("a.py", "b.py"), {(e.source, e.target) for e in scan.edges})
        self.assertIn(("tools/one.py", "tools/two.py"), {(e.source, e.target) for e in scan.edges})

    def test_namespace_package_and_no_execution(self):
        root = self.temp_root()
        self.put(root, "src/pkg/a.py", "from .b import useful\nraise RuntimeError('never execute')\n")
        self.put(root, "src/pkg/b.py", "def useful(): pass\n")
        scan = scan_python_sources(root, ["src/pkg/a.py", "src/pkg/b.py"])
        self.assertEqual([(e.source, e.target) for e in scan.edges], [("src/pkg/a.py", "src/pkg/b.py")])

    def test_ambiguous_packages_resolve_only_in_own_source_root(self):
        root = self.temp_root()
        files = ["ops/one/src/pkg/a.py", "ops/one/src/pkg/b.py", "ops/two/src/pkg/a.py", "ops/two/src/pkg/b.py"]
        for relative in files:
            self.put(root, relative, "from pkg import b\n" if relative.endswith("a.py") else "")
        scan = scan_python_sources(root, files)
        self.assertEqual({(e.source, e.target) for e in scan.edges},
                         {(files[0], files[1]), (files[2], files[3])})

    def test_missing_empty_syntax_and_unicode_degrade_to_notices(self):
        root = self.temp_root()
        self.put(root, "bad.py", "def incomplete(\n")
        (root / "unicode.py").write_bytes(b"\xff\xfe")
        self.put(root, "good.py", "value = 1\n")
        scan = scan_python_sources(root, ["missing.py", "bad.py", "unicode.py", "good.py"])
        self.assertEqual([module.path for module in scan.modules], ["good.py"])
        self.assertIn("SyntaxError: bad.py:1", scan.notices)
        self.assertIn("UnicodeDecodeError: unicode.py", scan.notices)
        self.assertIn("missing Python source: missing.py", scan.notices)
        self.assertTrue(scan_python_sources(root, []).notices)
        self.assertTrue(scan_python_sources(root / "absent", []).notices)
        self.assertTrue(scan_python_sources(root, ["."]).notices)
        self.assertNotIn(str(root), repr(scan))

    def test_scanner_refuses_traversal_private_areas_and_symlinks(self):
        root = self.temp_root()
        target = self.put(root, "good.py", "secret = 1\n")
        (root / "link.py").symlink_to(target)
        (root / "linked-dir").symlink_to(root, target_is_directory=True)
        for relative in ("../outside.py", "/absolute.py", "a/../good.py", "./good.py", "a\\b.py",
                         "States/a.py", "credentials/key.py", "Tmp/a.py", ".env.py", "link.py", "linked-dir/good.py"):
            with self.subTest(relative=relative), self.assertRaises(ValueError):
                scan_python_sources(root, [relative])
        # Check all inputs before any content read, even when a good path sorts first.
        with patch.object(Path, "read_text", side_effect=AssertionError("unexpected read")):
            with self.assertRaises(ValueError):
                scan_python_sources(root, ["good.py", "link.py"])
        with self.assertRaises(ValueError):
            scan_python_sources(root / "linked-dir", ["good.py"])
        with self.assertRaises(ValueError):
            scan_python_sources(root / "States", [])
        # Selecting a private descendant cannot bypass a repository's boundary;
        # a worktree's own location under an ancestor scratch folder is harmless.
        self.put(root, ".git", "gitdir: metadata is never read\n")
        self.put(root, "States/owner/secret.py", "")
        with self.assertRaises(ValueError):
            scan_python_sources(root / "States/owner", ["secret.py"])


class OperationGraphTest(GraphFixture):
    def config(self):
        root = self.temp_root()
        self.put(root, "README.md", "# Guide\n")
        self.put(root, "src/example/a.py", "from .b import work\n")
        self.put(root, "src/example/b.py", "def work(): pass\n")
        return WikiConfig("sample", "Sample", root, root / "wiki",
                          (("Start", ("index", "feature")),), labels={"index": "Overview"},
                          documents={"GUIDE": ("README.md", "Guide")},
                          public_sources=("README.md", "src/example/a.py", "src/example/b.py"),
                          purpose_map=({"page": "feature", "source": "src/example/a.py", "purpose": "Do work", "explanation": "How"},))

    def test_zero_code_default_has_only_nonempty_lanes_and_no_adapter(self):
        config = self.config()
        config = replace(config, public_sources=("README.md",), purpose_map=())
        graph = build_operation_graph(config)
        self.assertEqual({lane.id for lane in graph.lanes}, {"wiki", "docs"})
        self.assertTrue(graph.notices)
        self.assertEqual({edge.kind for edge in graph.edges}, {"documents"})
        empty = build_operation_graph(replace(config, groups=(), documents={}, public_sources=()))
        self.assertEqual(empty.nodes, ())
        self.assertEqual(empty.lanes, ())
        self.assertTrue(empty.notices)

    def test_dynamic_modules_documents_and_purpose_map(self):
        config = self.config()
        graph = build_operation_graph(config)
        nodes = {node.id: node for node in graph.nodes}
        self.assertEqual(set(nodes), {"wiki:index", "wiki:feature", "doc:GUIDE", "mod:src/example/a.py", "mod:src/example/b.py"})
        self.assertEqual(nodes["wiki:index"].links, {"wiki": "index.html"})
        self.assertEqual(nodes["doc:GUIDE"].links, {"source": source_href("README.md")})
        self.assertEqual({edge.kind for edge in graph.edges}, {"documents", "purpose_map", "imports"})
        for lane in graph.lanes:
            self.assertTrue(any(node.lane == lane.id for node in graph.nodes))
        self.put(config.operation_root, "src/new/extra.py", "")
        changed = build_operation_graph(replace(config, public_sources=(*config.public_sources, "src/new/extra.py")))
        after = {node.id: node for node in changed.nodes}
        self.assertIn("mod:src/new/extra.py", after)
        for node_id, node in nodes.items():
            self.assertEqual(node, after[node_id])

    def test_non_python_purpose_source_and_traces_preserve_private_refs_as_text(self):
        config = self.config()
        self.put(config.operation_root, "frontend.js", "// public source\n")
        config = replace(config, public_sources=(*config.public_sources, "frontend.js"),
                         purpose_map=({"page": "feature", "source": "frontend.js", "purpose": "UI"},))
        data = SimpleNamespace(
            acceptance={"FEATURE": [("REQ-1", "A works")]},
            trace={"REQ-1": (["src/example/a.py::first", "src/example/a.py::second", "internal/private.py::hidden"],
                             ["tests/private.py::test_hidden"]), "ORPHAN": (["unknown.py::entry"], [])},
        )
        # No private/test source is opened; only the admitted Python files are parsed.
        reads = []
        original = Path.read_text

        def record_read(path, *args, **kwargs):
            reads.append(path.relative_to(config.operation_root).as_posix())
            return original(path, *args, **kwargs)

        with patch.object(Path, "read_text", record_read):
            graph = build_operation_graph(config, data)
        self.assertEqual(set(reads), {"src/example/a.py", "src/example/b.py"})
        nodes = {node.id: node for node in graph.nodes}
        self.assertIn("source:frontend.js", nodes)
        self.assertIn("internal/private.py::hidden", str(nodes["wiki:feature"].detail))
        self.assertIn("ORPHAN", nodes["wiki:index"].detail["unmapped_trace"])
        traces = [edge for edge in graph.edges if edge.kind == "traces"]
        self.assertEqual(len(traces), 1)
        self.assertEqual(traces[0].evidence,
                         "code: src/example/a.py::first [REQ-1]; code: src/example/a.py::second [REQ-1]")
        self.assertEqual(nodes["wiki:feature"].detail["acceptance"], ["REQ-1"])
        self.assertEqual(nodes["wiki:feature"].detail["non_public_trace"], {
            "code": {"internal/private.py::hidden": ["REQ-1"]},
            "tests": {"tests/private.py::test_hidden": ["REQ-1"]},
        })
        self.assertFalse(any("private" in node.links.get("source", "") for node in graph.nodes))
        self.assertFalse(any("private" in node.id for node in graph.nodes))

    def test_trace_compaction_preserves_associations_imports_and_stable_endpoint_ids(self):
        config = self.config()
        entries = [("REQ-2", "long optional prose " * 100), ("REQ-1", "other canonical prose")]
        data = SimpleNamespace(acceptance={"FEATURE": entries}, trace={
            "REQ-2": (["src/example/a.py::shared", "src/example/a.py::second"],
                      ["tests/private.py::test_shared"]),
            "REQ-1": (["src/example/a.py::shared", "internal/private.py::hidden"],
                      ["tests/private.py::test_shared"]),
        })
        graph = build_operation_graph(config, data)
        traces = [edge for edge in graph.edges if edge.kind == "traces"]
        self.assertEqual(len(traces), 1)
        self.assertEqual(traces[0].id, "traces:wiki:feature->mod:src/example/a.py")
        self.assertEqual(traces[0].label, "REQ-1, REQ-2")
        self.assertEqual(traces[0].evidence,
                         "code: src/example/a.py::second [REQ-2]; code: src/example/a.py::shared [REQ-1, REQ-2]")
        page = next(node for node in graph.nodes if node.id == "wiki:feature")
        self.assertEqual(page.detail, {
            "acceptance": ["REQ-1", "REQ-2"],
            "non_public_trace": {"code": {"internal/private.py::hidden": ["REQ-1"]},
                                 "tests": {"tests/private.py::test_shared": ["REQ-1", "REQ-2"]}},
        })
        self.assertNotIn("canonical prose", graph.to_js_assignment("G"))
        self.assertEqual([edge for edge in graph.edges if edge.kind == "imports"],
                         [edge for edge in build_operation_graph(config).edges if edge.kind == "imports"])
        reordered = SimpleNamespace(acceptance={"FEATURE": list(reversed(entries))}, trace={
            key: (list(reversed(code)), list(reversed(tests))) for key, (code, tests) in reversed(list(data.trace.items()))
        })
        self.assertEqual(graph.to_js_assignment("G"), build_operation_graph(config, reordered).to_js_assignment("G"))
        extended = SimpleNamespace(acceptance=data.acceptance, trace={
            **data.trace, "REQ-1": ([*data.trace["REQ-1"][0], "src/example/a.py::third"], data.trace["REQ-1"][1])
        })
        self.assertEqual([edge.id for edge in traces],
                         [edge.id for edge in build_operation_graph(config, extended).edges if edge.kind == "traces"])

    def test_links_outside_allowlists_missing_sources_and_symlinks_fail_closed(self):
        config = self.config()
        for changed in (
            replace(config, documents={"BAD": ("private.md", "Private")}),
            replace(config, documents={"BAD": ("missing.md", "Missing")}, public_sources=(*config.public_sources, "missing.md")),
            replace(config, purpose_map=({"page": "unknown", "source": "README.md"},)),
            replace(config, purpose_map=({"page": "feature", "source": "private.py"},)),
            replace(config, public_sources=(*config.public_sources, "../outside.py")),
            replace(config, groups=(("Start", ("index", "index")),)),
        ):
            with self.subTest(config=changed), self.assertRaises(BuildError):
                build_operation_graph(changed)
        self.put(config.operation_root, "secret.py", "")
        (config.operation_root / "src/example/a.py").unlink()
        (config.operation_root / "src/example/a.py").symlink_to(config.operation_root / "secret.py")
        with self.assertRaises(BuildError):
            build_operation_graph(config)


class QueryTest(GraphFixture):
    def test_exact_acyclic_neighbors_and_impact(self):
        graph = self.graph()
        self.assertEqual(neighbors(graph, "b"), {"a": 1, "d": 1})
        self.assertEqual(neighbors(graph, "b", depth=2), {"a": 1, "d": 1, "c": 2, "e": 2})
        self.assertEqual(neighbors(graph, "b", direction="in", depth=3), {"a": 1})
        self.assertEqual(neighbors(graph, "b", direction="out", depth=3), {"d": 1, "e": 2})
        self.assertEqual(impact_radius(graph, "e"), {"d": 1, "b": 2, "c": 2})
        self.assertEqual(impact_radius(graph, "e", depth=3), {"d": 1, "b": 2, "c": 2, "a": 3})
        self.assertEqual(neighbors(graph, "z", depth=10), {})
        self.assertEqual(neighbors(graph, "a", depth=0), {})

    def test_cycles_self_loops_parallel_edges_and_paths(self):
        graph = self.graph(True)
        graph = replace(graph, edges=(*graph.edges, ArchEdge("aa", "a", "a", "imports"),
                                      ArchEdge("ab2", "a", "b", "imports")))
        self.assertEqual(neighbors(graph, "b", direction="out", depth=10), {"d": 1, "e": 2})
        self.assertEqual(impact_radius(graph, "d", depth=10), {"b": 1, "c": 1, "a": 2})
        self.assertEqual(shortest_path(graph, "a", "e"), ("a", "b", "d", "e"))
        self.assertEqual(shortest_path(graph, "e", "a"), ("e", "d", "b", "a"))
        self.assertEqual(shortest_path(graph, "e", "a", directed=True), ())
        self.assertEqual(shortest_path(graph, "d", "b", directed=True), ("d", "b"))
        self.assertEqual(shortest_path(graph, "a", "a"), ("a",))
        self.assertEqual(shortest_path(graph, "a", "z"), ())

    def test_query_arguments_and_unknown_nodes_rejected(self):
        for arguments in ({"direction": "invalid"}, {"depth": -1}, {"depth": True}, {"depth": 1.2}):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                neighbors(self.graph(), "a", **arguments)
        with self.assertRaises(ValueError):
            neighbors(self.graph(), "missing")
        with self.assertRaises(ValueError):
            impact_radius(self.graph(), "missing")
        with self.assertRaises(ValueError):
            shortest_path(self.graph(), "a", "missing")

    def test_summary_exact_counts_and_degree_ties(self):
        value = summary(self.graph())
        self.assertEqual(value, {
            "scope": "test", "nodes": 6, "edges": 5, "by_lane": {"code": 6},
            "by_kind": {"module": 6}, "by_status": {"implemented": 6},
            "hubs": [{"id": "d", "degree": 3}, {"id": "a", "degree": 2},
                     {"id": "b", "degree": 2}, {"id": "c", "degree": 2},
                     {"id": "e", "degree": 1}, {"id": "z", "degree": 0}], "notices": [],
        })
        self.assertEqual(summary(ArchGraph("empty", "Empty"))["nodes"], 0)


class CliTest(GraphFixture):
    def invoke(self, arguments):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(arguments)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_all_cli_commands_and_explicit_output(self):
        root = self.temp_root()
        self.put(root, "src/pkg/a.py", "from . import b\n")
        self.put(root, "src/pkg/b.py", "")
        suffix = ["--root", str(root), "--json"]
        cases = [
            (["scan"], lambda result: len(result["nodes"]) == 2),
            (["summary"], lambda result: result["nodes"] == 2),
            (["neighbors", "src/pkg/a.py", "--direction", "out"], lambda result: result == {"src/pkg/b.py": 1}),
            (["impact", "src/pkg/b.py"], lambda result: result == {"src/pkg/a.py": 1}),
            (["path", "src/pkg/a.py", "src/pkg/b.py", "--directed"], lambda result: result == ["src/pkg/a.py", "src/pkg/b.py"]),
        ]
        for prefix, check in cases:
            with self.subTest(prefix=prefix):
                code, out, error = self.invoke(prefix + suffix)
                self.assertEqual((code, error), (0, ""))
                self.assertTrue(check(json.loads(out)))
        target = root / "result.json"
        code, out, error = self.invoke(["summary", *suffix, "--out", str(target)])
        self.assertEqual((code, out, error), (0, "", ""))
        self.assertEqual(json.loads(target.read_text())["nodes"], 2)
        code, _, error = self.invoke(["impact", "missing", *suffix])
        self.assertEqual(code, 2)
        self.assertIn("unknown node", error)

    def test_default_root_prunes_ignored_and_private_before_traversal(self):
        root = self.temp_root()
        self.put(root, "visible/a.py", "x = 1\n")
        self.put(root, ".gitignore", "ignored/\ncustom*\n*.egg-info/\n")
        excluded = (".git", "States", "Vaults", "Runtimes", "Tmp", "credentials", "secrets",
                    "__pycache__", ".venv", "node_modules", ".pytest_cache", ".mypy_cache", ".ruff_cache",
                    "dist", "ignored", "custom-output", "pkg.egg-info", ".hidden")
        for name in excluded:
            self.put(root, name + "/do_not_read.py", "private = True\n")
        original = os.scandir
        scanned = []

        def guarded(path):
            scanned.append(Path(path).relative_to(root).as_posix())
            if Path(path).name in excluded:
                raise AssertionError("traversed ignored/private directory")
            return original(path)

        with patch("operationkit.arch_graph.os.scandir", side_effect=guarded):
            paths, notices = _discover(root, [])
            code, out, error = self.invoke(["summary", "--root", str(root), "--json"])
        self.assertEqual(paths, ["visible/a.py"])
        self.assertEqual(notices, [])
        self.assertEqual(set(scanned), {".", "visible"})
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(json.loads(out)["nodes"], 1)
        for relative in ("States", "credentials", "ignored", "custom-output", "../outside", "/absolute"):
            with self.subTest(relative=relative):
                code, _, _ = self.invoke(["scan", "--root", str(root), "--include", relative, "--json"])
                self.assertEqual(code, 2)

    def test_symlink_scan_root_include_file_directory_and_output_rejected(self):
        root = self.temp_root()
        self.put(root, "visible/a.py", "")
        (root / "linked").symlink_to(root / "visible", target_is_directory=True)
        for include in ([], ["--include", "linked"], ["--include", "linked/a.py"]):
            code, _, error = self.invoke(["scan", "--root", str(root), *include, "--json"])
            self.assertEqual(code, 2)
            self.assertIn("symlink", error)
        (root / "linked").unlink()
        (root / "alias.py").symlink_to(root / "visible/a.py")
        self.assertEqual(self.invoke(["scan", "--root", str(root), "--json"])[0], 2)
        (root / "alias.py").unlink()
        target = self.put(root, "untouched.json", "original")
        (root / "out.json").symlink_to(target)
        code, _, error = self.invoke(["summary", "--root", str(root), "--out", str(root / "out.json")])
        self.assertEqual(code, 2)
        self.assertIn("symlink", error)
        self.assertEqual(target.read_text(), "original")
        (root / "root-link").symlink_to(root / "visible", target_is_directory=True)
        self.assertEqual(self.invoke(["summary", "--root", str(root / "root-link"), "--json"])[0], 2)

    def test_include_isolation_missing_and_empty_trees(self):
        root = self.temp_root()
        self.put(root, "one/a.py", "")
        self.put(root, "two/b.py", "")
        code, out, error = self.invoke(["scan", "--root", str(root), "--include", "one", "--json"])
        self.assertEqual((code, error), (0, ""))
        self.assertEqual([node["id"] for node in json.loads(out)["nodes"]], ["one/a.py"])
        code, out, _ = self.invoke(["summary", "--root", str(root / "absent"), "--json"])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["notices"])
        empty = self.temp_root()
        code, out, _ = self.invoke(["summary", "--root", str(empty), "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["nodes"], 0)

    def test_subprocess_cli_live_updates_without_bytecode_or_other_writes(self):
        root = self.temp_root()
        self.put(root, "a.py", "class A: pass\n")
        source_root = Path(__file__).resolve().parents[1] / "src"
        environment = {**os.environ, "PYTHONPATH": str(source_root), "PYTHONDONTWRITEBYTECODE": "1"}
        command = [sys.executable, "-B", "-m", "operationkit.arch_graph", "summary", "--json"]
        before = {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}
        completed = subprocess.run(command, cwd=root, env=environment, text=True, capture_output=True, check=False)
        self.assertEqual((completed.returncode, completed.stderr), (0, ""))
        self.assertEqual(json.loads(completed.stdout)["nodes"], 1)
        after = {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}
        self.assertEqual(before, after)
        self.assertFalse(list(root.rglob("__pycache__")))
        self.put(root, "b.py", "")
        changed = subprocess.run(command, cwd=root, env=environment, text=True, capture_output=True, check=False)
        self.assertEqual(changed.returncode, 0)
        self.assertEqual(json.loads(changed.stdout)["nodes"], 2)


if __name__ == "__main__":
    unittest.main()
