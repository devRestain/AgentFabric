"""Operation-scoped publication must not rewrite a neighbor or the shared hub."""
from contextlib import redirect_stderr
import hashlib
import http.client
import io
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import build_sites
from operationkit.exops import ExOpsServer
from operationkit.sites import PublishedSite
from operationkit.arch_graph import ArchGraph, ArchNode, LaneSpec, NodeKindSpec, js_assignment, parse_js_assignment


class ScopedBuildTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.repo = self.base / "repo"
        self.root = self.repo / "Sites"
        source = self.root / "sample/_source"
        source.mkdir(parents=True)
        (source / "index.md").write_text("# 작은 Operation\n\n[[status]]\n")
        (source / "status.md").write_text("# 현재 범위\n\n소스를 읽은 설명입니다.\n")
        owner = self.repo / "Operations/Sample"
        owner.mkdir(parents=True)
        (owner / "README.md").write_text("# 공개 근거\n")
        (self.root / "sites.json").write_text(json.dumps({"schema_version": 1, "operations": ["sample", "neighbor"]}))
        metadata = {
            "id": "sample", "title": "Sample", "owner": "sample", "summary": "작은 예시",
            "source_root": "Operations/Sample", "wiki_source": {"path": "sample/_source"},
            "surfaces": {"landing": "/sample/", "wiki": "/sample/wiki/"}, "availability": "소스 설명",
            "public_sources": ["README.md"],
            "wiki": {"source_base": ".", "groups": [["시작", ["index", "status"]]], "documents": {}},
        }
        (self.root / "sample/site.json").write_text(json.dumps(metadata))
        patcher = patch.multiple(
            build_sites,
            ROOT=self.root,
            REPO_ROOT=self.repo,
            MANIFEST=self.root / "sites.json",
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_scoped_build_reads_no_neighbor_and_emits_only_owned_namespace(self):
        outputs, owners, _ = build_sites.build(self.repo, "sample")
        self.assertTrue(all(path.startswith("sample/") for path in outputs))
        self.assertEqual(set(owners.values()), {"sample"})
        self.assertIn("sample/export-manifest.json", outputs)
        exported = json.loads(outputs["sample/export-manifest.json"])["files"]
        self.assertEqual(set(exported), set(owners))
        self.assertNotIn("sample/_source/index.md", exported)
        self.assertNotIn("sample/site.json", exported)

    def test_scoped_write_preserves_shared_and_neighbor_files(self):
        (self.root / "index.html").write_text("shared hub untouched")
        neighbor = self.root / "neighbor"
        neighbor.mkdir()
        (neighbor / "index.html").write_text("neighbor untouched")
        result = build_sites.main(["--operation", "sample"])
        self.assertEqual(result, 0)
        self.assertEqual((self.root / "index.html").read_text(), "shared hub untouched")
        self.assertEqual((neighbor / "index.html").read_text(), "neighbor untouched")
        self.assertFalse((self.root / "export-manifest.json").exists())

    def test_unregistered_operation_is_rejected(self):
        with self.assertRaisesRegex(build_sites.BuildError, "not registered"):
            build_sites.build(self.repo, "missing")

    def test_publication_paths_do_not_follow_symlinks(self):
        (self.root / "escape").symlink_to(self.repo, target_is_directory=True)
        with self.assertRaisesRegex(build_sites.BuildError, "symlinks"):
            build_sites.bounded(self.root, "escape/README.md")

    def test_operation_diagrams_injected_from_owner_module_and_allowlist_enforced(self):
        (self.root / "sample/_diagrams.py").write_text(
            "from operationkit.wiki_svg import SvgCanvas\n\n"
            "def _overview(data):\n"
            "    canvas = SvgCanvas('overview', 240, 100, '개요')\n"
            "    canvas.box(20, 20, 200, 50, ['상태 보기'], href='status.html')\n"
            "    return canvas.render()\n\n"
            "DIAGRAMS = {'overview': _overview, 'disabled': _overview}\n"
        )
        metadata = json.loads((self.root / "sample/site.json").read_text())
        metadata["wiki"]["diagrams"] = ["overview"]
        (self.root / "sample/site.json").write_text(json.dumps(metadata))
        (self.root / "sample/_source/index.md").write_text("# 작은 Operation\n\n[[status]]\n\n{{svg:overview}}\n")

        outputs, _, _ = build_sites.build(self.repo, "sample")
        index_html = outputs["sample/wiki/index.html"].decode()
        self.assertIn('<figure class="diagram diagram-overview">', index_html)
        self.assertIn("<svg ", index_html)
        exported = json.loads(outputs["sample/export-manifest.json"])["files"]
        self.assertNotIn("sample/_diagrams.py", exported)

        (self.root / "sample/_source/index.md").write_text("# 작은 Operation\n\n{{svg:disabled}}\n")
        with self.assertRaisesRegex(build_sites.BuildError, "not enabled"):
            build_sites.build(self.repo, "sample")

        metadata["wiki"]["diagrams"] = ["missing"]
        (self.root / "sample/site.json").write_text(json.dumps(metadata))
        with self.assertRaisesRegex(build_sites.BuildError, "unknown diagram"):
            build_sites.build(self.repo, "sample")

    def test_diagram_module_missing_or_symlink_rejected(self):
        metadata = json.loads((self.root / "sample/site.json").read_text())
        metadata["wiki"]["diagrams"] = ["overview"]
        (self.root / "sample/site.json").write_text(json.dumps(metadata))
        with self.assertRaisesRegex(build_sites.BuildError, "_diagrams.py"):
            build_sites.build(self.repo, "sample")

        outside = self.base / "outside_diagrams.py"
        outside.write_text("DIAGRAMS = {}\n")
        (self.root / "sample/_diagrams.py").symlink_to(outside)
        with self.assertRaisesRegex(build_sites.BuildError, "symlinks"):
            build_sites.build(self.repo, "sample")

    def test_operation_adapter_extension_and_publication_check_loaded_generically(self):
        owner = self.repo / "Operations/Sample"
        (owner / "specs.md").write_text(
            "# 명세\n\n## Feature overview\n\n"
            "| FEAT-A | Receive | Owner |\n\n"
            "## FEAT-A Receive\n\n- **REQ-1** A receipt is durable.\n"
        )
        (owner / "links.md").write_text("| REQ-1 | `receiver.py` | `test_receive` |\n")
        (owner / "ledger.md").write_text("/task id=t1 status=active summary=접수 구현\n")
        (self.root / "sample/_source/status.md").write_text(
            "# 현재 범위\n\n{{acceptance:FEAT-A}}\n\n{{state:tasks}}\n"
        )
        (self.root / "sample/_adapter.py").write_text(
            "import re\n"
            "from types import SimpleNamespace\n"
            "from operationkit.wiki import SpecificationExtension, StateColumn, StateTable\n\n"
            "def build_extension(spec, operation_root):\n"
            "    return SpecificationExtension(\n"
            "        capabilities=tuple(spec['capabilities']),\n"
            "        parse_state=lambda line, number: SimpleNamespace(\n"
            "            name='task',\n"
            "            fields={'id': 't1', 'status': 'active', 'summary': '접수 구현'},\n"
            "            line=number,\n"
            "        ),\n"
            "        acceptance_document='SPECS',\n"
            "        trace_document='LINKS',\n"
            "        state_document='LEDGER',\n"
            "        capability_heading_pattern=re.compile(r'^## (FEAT-[A-Z]+) '),\n"
            "        acceptance_pattern=re.compile(r'^- \\*\\*([A-Z]+-\\d+)\\*\\* (.*)$'),\n"
            "        state_tables={'tasks': StateTable('task', (\n"
            "            StateColumn('ID', 'id', 'id'),\n"
            "            StateColumn('상태', 'status', 'badge'),\n"
            "            StateColumn('요약', 'summary', 'text'),\n"
            "        ))},\n"
            "    )\n\n"
            "def check_publication(config, data, parsed):\n"
            "    return ['missing custom check'] if 'sample/wiki/missing.html' not in parsed else []\n"
        )
        metadata = json.loads((self.root / "sample/site.json").read_text())
        metadata["public_sources"] = ["README.md", "specs.md", "links.md", "ledger.md"]
        metadata["wiki"]["documents"] = {
            "SPECS": {"path": "specs.md", "title": "명세"},
            "LINKS": {"path": "links.md", "title": "추적"},
            "LEDGER": {"path": "ledger.md", "title": "원장"},
        }
        metadata["wiki"]["extension"] = {"kind": "sample-spec", "capabilities": ["FEAT-A"]}
        (self.root / "sample/site.json").write_text(json.dumps(metadata))

        outputs, _, configs = build_sites.build(self.repo, "sample")
        status_html = outputs["sample/wiki/status.html"].decode()
        self.assertIn('id="REQ-1"', status_html)
        self.assertIn('id="t1"', status_html)
        exported = json.loads(outputs["sample/export-manifest.json"])["files"]
        self.assertNotIn("sample/_adapter.py", exported)
        self.assertIn("missing custom check", build_sites.check(outputs, configs))

        outside = self.base / "outside_adapter.py"
        outside.write_text("def build_extension(spec, root): return None\n")
        (self.root / "sample/_adapter.py").unlink()
        (self.root / "sample/_adapter.py").symlink_to(outside)
        with self.assertRaisesRegex(build_sites.BuildError, "symlinks"):
            build_sites.build(self.repo, "sample")

    def metadata(self, **wiki):
        path = self.root / "sample/site.json"
        entry = json.loads(path.read_text())
        entry["wiki"].update(wiki)
        path.write_text(json.dumps(entry))
        return entry

    def enable_graph(self, name="auto"):
        self.metadata(graphs=[name])
        (self.root / "sample/_source/index.md").write_text(f"# 작은 Operation\n\n{{{{graph:{name}}}}}\n")

    def registration(self, *operations, frozen=()):
        (self.root / "sites.json").write_text(json.dumps({
            "schema_version": 1, "operations": list(operations), "frozen": list(frozen),
        }))

    def full_fixture(self, *, neighbor=False):
        if neighbor:
            self.registration("sample", "neighbor")
            shutil.copytree(self.root / "sample/_source", self.root / "neighbor/_source")
            shutil.copytree(self.repo / "Operations/Sample", self.repo / "Operations/Neighbor")
            metadata = json.loads((self.root / "sample/site.json").read_text())
            metadata.update(id="neighbor", owner="neighbor", title="Neighbor", source_root="Operations/Neighbor",
                            wiki_source={"path": "neighbor/_source"},
                            surfaces={"landing": "/neighbor/", "wiki": "/neighbor/wiki/"})
            (self.root / "neighbor/site.json").write_text(json.dumps(metadata))
        else:
            self.registration("sample")
        files = {
            "Sites/content/site.css": "body { color: inherit; }\n",
            "Core/contracts/catalog.json": json.dumps({
                "core_release_version": "1.0.0", "types": {"Message": {}},
                "profiles": {"kernel": {"version": "1.0.0", "status": "required"}},
                "semantic_bundle": {"terms": [{"id": "sample.term", "dimension": "D1"}], "relations": []},
                "generated_sources": [
                    {"path": "schemas/<type>.schema.json"}, {"path": "ontology/common.generated.json"},
                    {"path": "contracts/source_ownership.json"},
                ],
            }),
            "Core/release/manifest.json": json.dumps({
                "manifest_version": 2, "core_release_version": "1.0.0", "release_digest": "sha256:sample", "files": [],
                "profiles": {
                    "kernel": {"version": "1.0.0", "status": "required", "digest": "sha256:kernel"},
                    "sites": {"version": "1.1.0", "status": "legacy", "digest": "sha256:sites"},
                },
            }),
            "Core/tools/verify.py": "def verify(): pass\n",
            "OperationKit/src/operationkit/__init__.py": "",
            "OperationKit/src/operationkit/alpha.py": "from . import beta\n",
            "OperationKit/src/operationkit/beta.py": "def beta(): pass\n",
        }
        for relative, text in files.items():
            path = self.repo / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def graph_payload(self, url="sample/wiki/status.html"):
        return ArchGraph("test", "Test", lanes=(LaneSpec("one", "One", 0),),
            node_kinds=(NodeKindSpec("item", "Item"),),
            nodes=(ArchNode("item", "Item", "one", "item", "implemented", links={"page": url}),)).to_dict()

    def test_graph_allowlist_rejects_malformed_falseish_duplicate_and_empty_names(self):
        for names in (None, False, 0, "", {}, "auto", [""], [" "], [None], [["auto"]], ["auto", "auto"]):
            with self.subTest(names=names):
                self.metadata(graphs=names)
                with self.assertRaisesRegex(build_sites.BuildError, "invalid graph list"):
                    build_sites.build(self.repo, "sample")
        self.enable_graph("custom")
        with self.assertRaisesRegex(build_sites.BuildError, "unknown graph"):
            build_sites.build(self.repo, "sample")
        self.metadata(graphs=[])
        with self.assertRaisesRegex(build_sites.BuildError, "not enabled"):
            build_sites.build(self.repo, "sample")

    def test_unused_graph_allowlist_leaves_non_graph_bytes_identical(self):
        before, owners, _ = build_sites.build(self.repo, "sample")
        self.metadata(graphs=["auto"])
        after, after_owners, _ = build_sites.build(self.repo, "sample")
        self.assertEqual(before, after)
        self.assertEqual(owners, after_owners)
        self.assertFalse(any("arch-graph" in path for path in after))

    def test_auto_graph_is_scoped_without_importing_collector_or_reading_neighbors(self):
        self.enable_graph()
        sentinels = {"architecture.html": b"hub untouched", "export-manifest.json": b"manifest untouched"}
        for relative, content in sentinels.items():
            (self.root / relative).write_bytes(content)
        original = Path.read_text

        def guarded(path, *args, **kwargs):
            self.assertNotIn("neighbor", path.parts)
            self.assertNotEqual(path, self.root / "export-manifest.json")
            return original(path, *args, **kwargs)

        with patch.dict(sys.modules, {"_hub_graph": None}), patch.object(Path, "read_text", guarded):
            outputs, owners, _ = build_sites.build(self.repo, "sample")
            self.assertEqual(build_sites.main(["--operation", "sample"]), 0)
        for relative, content in sentinels.items():
            self.assertEqual((self.root / relative).read_bytes(), content)
        self.assertTrue(all(path.startswith("sample/") for path in outputs))
        self.assertEqual(set(owners.values()), {"sample"})
        self.assertIn("sample/wiki/assets/arch-graph-data.js", outputs)
        self.assertIn(b'arch-graph-fallback', outputs["sample/wiki/index.html"])
        self.assertIn(b'href="status.html"', outputs["sample/wiki/index.html"])
        self.assertNotIn(b"arch-graph.js", outputs["sample/wiki/status.html"])
        self.assertEqual(outputs, build_sites.build(self.repo, "sample")[0])

    def test_additive_hook_and_registered_builder_integration(self):
        adapter = self.root / "sample/_adapter.py"
        adapter.write_text(
            "from operationkit.arch_graph import ArchGraphBuilder\n"
            "def enrich_graph(graph, config, data):\n"
            "    b = ArchGraphBuilder(graph)\n"
            "    b.add_node(id='extra', label='Extra', lane='wiki', kind='wiki', status='planned', links={'wiki': 'status.html'})\n"
            "    return b.build()\n"
        )
        for name in ("auto", "custom"):
            with self.subTest(name=name):
                self.enable_graph(name)
                outputs = build_sites.build(self.repo, "sample")[0]
                payload = parse_js_assignment(outputs["sample/wiki/assets/arch-graph-data.js"].decode(), "OPERATION_ARCH_GRAPHS")
                self.assertIn("extra", {node["id"] for node in payload[name]["nodes"]})
        adapter.write_text(
            "from operationkit.arch_graph import build_operation_graph\n"
            "def custom(config, data): return build_operation_graph(config, data, graph_id='registered')\n"
            "GRAPHS = {'custom': custom}\n"
        )
        self.enable_graph("custom")
        self.assertIn(b"registered", build_sites.build(self.repo, "sample")[0]["sample/wiki/assets/arch-graph-data.js"])

    def test_graph_adapter_security_and_integrity_fail_closed(self):
        self.enable_graph()
        adapter = self.root / "sample/_adapter.py"
        for link in ({"source": "../source/private.py.html"}, {"wiki": "missing.html"},
                     {"wiki": "status.html#absent"}, {"page": "missing.html"},
                     {"page": "status.html#absent"}):
            with self.subTest(link=link):
                adapter.write_text(
                    "from operationkit.arch_graph import ArchGraphBuilder\n"
                    "def enrich_graph(graph, config, data):\n"
                    "    b = ArchGraphBuilder(graph)\n"
                    f"    b.add_node(id='bad', label='Bad', lane='wiki', kind='wiki', status='planned', links={link!r})\n"
                    "    return b.build()\n"
                )
                with self.assertRaises(build_sites.BuildError):
                    build_sites.build(self.repo, "sample")
        adapter.unlink()
        adapter.symlink_to(self.base / "outside.py")
        with self.assertRaisesRegex(build_sites.BuildError, "symlinks"):
            build_sites.build(self.repo, "sample")

    def test_non_additive_hook_rejected(self):
        self.enable_graph()
        (self.root / "sample/_adapter.py").write_text(
            "from dataclasses import replace\n"
            "def enrich_graph(graph, config, data): return replace(graph, nodes=())\n"
        )
        with self.assertRaisesRegex(build_sites.BuildError, "additive"):
            build_sites.build(self.repo, "sample")

    def test_graph_data_strict_envelope_and_schema_checks(self):
        valid = js_assignment(self.graph_payload(), "AGENTFABRIC_ARCH_GRAPH").encode()
        self.assertEqual(build_sites._inspect_asset("assets/arch-graph-data.js", valid, {}), [])
        malformed = [b"alert(1);", valid + b"fetch('https://example.invalid');", valid.replace(b" = ", b"="), b"\xff"]
        duplicate = self.graph_payload()
        duplicate["nodes"].append(duplicate["nodes"][0])
        dangling = self.graph_payload()
        dangling["edge_kinds"] = [{"id": "uses", "label": "Uses", "style": "solid"}]
        dangling["edges"] = [{"id": "bad", "source": "item", "target": "missing", "kind": "uses"}]
        malformed += [js_assignment(payload, "AGENTFABRIC_ARCH_GRAPH").encode() for payload in (duplicate, dangling)]
        for content in malformed:
            with self.subTest(content=content[:90]):
                self.assertTrue(build_sites._inspect_asset("assets/arch-graph-data.js", content, {}))
        for names in ({}, {"": self.graph_payload()}, {" ": self.graph_payload()}):
            content = js_assignment(names, "OPERATION_ARCH_GRAPHS").encode()
            self.assertTrue(build_sites._inspect_asset("sample/wiki/assets/arch-graph-data.js", content, {}))

    def test_graph_links_use_page_base_exact_entries_and_validate_fragments(self):
        for relative, variable, url, target in (
            ("assets/arch-graph-data.js", "AGENTFABRIC_ARCH_GRAPH", "sample/wiki/status.html#present", "sample/wiki/status.html"),
            ("sample/wiki/assets/arch-graph-data.js", "OPERATION_ARCH_GRAPHS", "status.html#present", "sample/wiki/status.html"),
            ("sample/wiki/assets/arch-graph-data.js", "OPERATION_ARCH_GRAPHS", "../source/README.md.html#present", "sample/source/README.md.html"),
        ):
            with self.subTest(relative=relative, url=url):
                graph = self.graph_payload(url)
                payload = graph if variable == "AGENTFABRIC_ARCH_GRAPH" else {"auto": graph}
                content = js_assignment(payload, variable).encode()
                graphs = {}
                self.assertEqual(build_sites._inspect_asset(relative, content, {}, graphs), [])
                available = {target: b'<h1 id="present">Present</h1>'}
                self.assertEqual(build_sites._validate_html_documents({}, available, graphs), [])
                self.assertTrue(any("missing anchor" in f for f in build_sites._validate_html_documents({}, {target: b"<h1>No anchor</h1>"}, graphs)))
                self.assertTrue(any("unpublished target" in f for f in build_sites._validate_html_documents({}, {"assets/" + target: b""}, graphs)))
        graph = self.graph_payload("export-manifest.json")
        self.assertTrue(build_sites._validate_graph_links({"assets/arch-graph-data.js": [ArchGraph.from_dict(graph)]}, {}, {"export-manifest.json": b"{}"}))

    def test_hub_is_compact_dynamic_resilient_and_manifest_served(self):
        self.full_fixture()
        self.assertEqual(build_sites.main([]), 0)
        outputs, owners, _ = build_sites.build(self.repo)
        self.assertEqual(build_sites.main(["--check"]), 0)
        required = {"architecture.html", "assets/arch-graph.css", "assets/arch-graph.js", "assets/arch-graph-data.js"}
        manifest = json.loads(outputs["export-manifest.json"])["files"]
        site = PublishedSite(self.root)
        for relative in required:
            self.assertIn(relative, site.files)
            self.assertEqual(owners[relative], "agentfabric")
            self.assertEqual(manifest[relative]["sha256"], hashlib.sha256(outputs[relative]).hexdigest())
        raw = outputs["assets/arch-graph-data.js"]
        self.assertLess(len(raw), 100000)
        self.assertNotIn(str(self.repo).encode(), raw)
        payload = parse_js_assignment(raw.decode(), "AGENTFABRIC_ARCH_GRAPH")
        self.assertFalse(any(key in node for node in payload["nodes"] for key in ("x", "y")))
        nodes = {node["id"]: node for node in payload["nodes"]}
        self.assertFalse(any("__init__.py" in node_id for node_id in nodes))
        self.assertTrue(all(edge["source"] in nodes and edge["target"] in nodes for edge in payload["edges"]))
        self.assertTrue(any(edge["kind"] == "imports"
                            and edge["source"].endswith("/alpha.py") and edge["target"].endswith("/beta.py")
                            and edge["evidence"] == "OperationKit/src/operationkit/alpha.py:1"
                            for edge in payload["edges"]))
        self.assertEqual(nodes["op:sample"]["status"], "planned")
        self.assertEqual(nodes["core:ontology"]["metrics"]["dimensions"], 1)
        self.assertTrue(any("Host" in notice for notice in payload["notices"]))
        self.assertIn(b'href="sample/wiki/index.html"', outputs["architecture.html"])
        self.assertIn(b'href="architecture.html"', outputs["index.html"])
        # Adding modules needs no metadata/config inventory edits.
        source = self.repo / "Operations/Sample/src/example.py"
        source.parent.mkdir()
        source.write_text("from operationkit.alpha import run\n")
        changed = parse_js_assignment(build_sites.build(self.repo)[0]["assets/arch-graph-data.js"].decode(), "AGENTFABRIC_ARCH_GRAPH")
        new_nodes = {node["id"]: node for node in changed["nodes"]}
        self.assertEqual(new_nodes["op:sample"]["metrics"]["modules"], 1)
        self.assertEqual(new_nodes["op:sample"]["status"], "implemented")
        self.assertEqual({key: value for key, value in nodes.items() if key != "op:sample"},
                         {key: value for key, value in new_nodes.items() if key != "op:sample"})
        self.assertEqual([edge["evidence"] for edge in changed["edges"]
                          if edge["kind"] == "uses_kit" and edge["target"].endswith("/alpha.py")],
                         ["Operations/Sample/src/example.py:1"])
        self.assertTrue(all(edge["source"] in new_nodes and edge["target"] in new_nodes for edge in changed["edges"]))
        source.unlink()
        self.assertEqual(raw, build_sites.build(self.repo)[0]["assets/arch-graph-data.js"])

    def test_hub_reads_manifest_v2_and_both_adoption_formats(self):
        self.full_fixture(neighbor=True)
        for name, record in (
            ("Sample", {"core_release_version": "0.25.0"}),
            ("Neighbor", {"format": 2, "kernel": "^1.0", "profiles": {
                "interop": {"range": "^1.1", "roles": ["envelope.sender"]},
                "exops": {"range": "^1.0", "roles": ["health"]},
            }}),
        ):
            path = self.repo / f"Operations/{name}/config/core-adoption.json"
            path.parent.mkdir()
            path.write_text(json.dumps(record))
        outputs = build_sites.build(self.repo)[0]
        payload = parse_js_assignment(outputs["assets/arch-graph-data.js"].decode(), "AGENTFABRIC_ARCH_GRAPH")
        catalog = next(node for node in payload["nodes"] if node["id"] == "core:catalog")
        self.assertEqual(catalog["metrics"]["version"], "1.0.0")
        self.assertEqual(catalog["detail"]["digest"], "sha256:sample")
        self.assertNotIn("catalog_version", catalog["detail"])
        self.assertEqual(catalog["detail"]["profiles"], {
            "kernel": {"version": "1.0.0", "status": "required", "digest": "sha256:kernel"},
            "sites": {"version": "1.1.0", "status": "legacy", "digest": "sha256:sites"},
        })
        self.assertEqual({edge["source"]: edge["label"] for edge in payload["edges"] if edge["kind"] == "adopts_core"}, {
            "op:sample": "0.25.0", "op:neighbor": "kernel ^1.0 · exops ^1.0 · interop ^1.1",
        })

    def test_hub_missing_optional_catalog_sections_adoption_and_host(self):
        self.full_fixture()
        (self.repo / "Core/contracts/catalog.json").write_text("{}")
        outputs = build_sites.build(self.repo)[0]
        payload = parse_js_assignment(outputs["assets/arch-graph-data.js"].decode(), "AGENTFABRIC_ARCH_GRAPH")
        for name in ("types", "semantic_bundle", "generated_sources", "core-adoption.json", "Host"):
            self.assertTrue(any(name in notice for notice in payload["notices"]), name)
        self.assertNotIn("host", {lane["id"] for lane in payload["lanes"]})

    def test_hub_rejects_symlink_and_private_discovery_inputs(self):
        self.full_fixture()
        for relative in ("Core/contracts/catalog.json", "Core/release/manifest.json", "Core/tools",
                         "OperationKit/src/operationkit", "Operations/Sample"):
            with self.subTest(relative=relative):
                original = self.repo / relative
                saved = original.with_name(original.name + "-saved")
                original.rename(saved)
                original.symlink_to(saved, target_is_directory=saved.is_dir())
                try:
                    with self.assertRaises(build_sites.BuildError):
                        build_sites.build(self.repo)
                finally:
                    original.unlink()
                    saved.rename(original)
        path = self.repo / "Core/contracts/catalog.json"
        catalog = json.loads(path.read_text())
        for relative in ("../States/private", "States/private", "/etc/passwd", ".git/config"):
            catalog["generated_sources"] = [{"path": relative}]
            path.write_text(json.dumps(catalog))
            with self.assertRaises(build_sites.BuildError):
                build_sites.build(self.repo)

    def test_check_uses_published_hub_after_topology_changes(self):
        self.full_fixture()
        self.assertEqual(build_sites.main([]), 0)
        graph_asset = "assets/arch-graph-data.js"
        graph_path = self.root / graph_asset
        snapshot = rebuilt = graph_path.read_bytes()

        for relative, text in (
            ("Operations/Sample/src/new.py", "def sample(): pass\n"),
            ("OperationKit/src/operationkit/new.py", "def shared(): pass\n"),
            ("Core/contracts/catalog.json", '{"types": {"Message": {}, "NewMessage": {}}}'),
        ):
            with self.subTest(relative=relative):
                path = self.repo / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
                with patch("_hub_graph.build_hub_graph", side_effect=AssertionError("hub rebuilt during check")):
                    self.assertEqual(build_sites.main(["--check"]), 0)
                self.assertEqual(graph_path.read_bytes(), snapshot)
                previous = rebuilt
                rebuilt = build_sites.build(self.repo)[0][graph_asset]
                self.assertNotEqual(rebuilt, previous)
        self.assertEqual(build_sites.main([]), 0)
        self.assertEqual(graph_path.read_bytes(), rebuilt)

    def test_published_graph_tamper_rejected_even_with_updated_digest(self):
        self.full_fixture()
        self.assertEqual(build_sites.main([]), 0)
        data_path = self.root / "assets/arch-graph-data.js"
        payload = parse_js_assignment(data_path.read_text(), "AGENTFABRIC_ARCH_GRAPH")
        next(node for node in payload["nodes"] if node["id"] == "op:sample")["links"]["page"] = "sample/missing.html"
        data_path.write_text(js_assignment(payload, "AGENTFABRIC_ARCH_GRAPH"))
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            self.assertEqual(build_sites.main(["--check"]), 1)
        self.assertIn("assets/arch-graph-data.js: sha256 mismatch", stderr.getvalue())

        manifest_path = self.root / "export-manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["files"]["assets/arch-graph-data.js"]["sha256"] = hashlib.sha256(data_path.read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(manifest))
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            self.assertEqual(build_sites.main(["--check"]), 1)
        self.assertIn("graph op:sample: unpublished target", stderr.getvalue())
        self.assertNotIn("sha256 mismatch", stderr.getvalue())

    def test_check_requires_hub_surfaces_in_manifest(self):
        self.full_fixture()
        self.assertEqual(build_sites.main([]), 0)
        manifest_path = self.root / "export-manifest.json"
        manifest = json.loads(manifest_path.read_text())
        del manifest["files"]["index.html"]
        manifest_path.write_text(json.dumps(manifest))
        self.assertIn("hub: missing required published surface index.html", build_sites.check_published()[0])

    def test_full_build_and_check_require_in_repo_operation_source(self):
        self.full_fixture()
        self.assertEqual(build_sites.main([]), 0)
        self.assertEqual(build_sites.main(["--check"]), 0)

        (self.repo / "Operations/Sample/README.md").write_text("# 변경된 공개 근거\n")
        self.assertEqual(build_sites.main(["--check"]), 1)

        shutil.rmtree(self.repo / "Operations/Sample")
        self.assertEqual(build_sites.main(["--check"]), 1)
        self.assertEqual(build_sites.main([]), 1)

    def freeze_fixture(self):
        self.full_fixture(neighbor=True)
        self.assertEqual(build_sites.main([]), 0)
        self.registration("sample", "neighbor", frozen=["sample"])

    def test_default_build_leaves_entire_frozen_namespace_untouched_and_labels_it(self):
        self.freeze_fixture()
        (self.repo / "Operations/Sample/README.md").write_text("# 새 원고\n")
        (self.repo / "Operations/Neighbor/README.md").write_text("# 이웃 갱신\n")
        # A stale hub manifest must not prune a frozen namespace's files.
        manifest_path = self.root / "export-manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["files"]["sample/index.html"] = {"owner": "sample"}
        manifest_path.write_text(json.dumps(manifest))

        def snapshot():
            return {path: (path.read_bytes(), path.stat().st_mtime_ns)
                    for path in (self.root / "sample").rglob("*") if path.is_file()}

        before = snapshot()
        self.assertEqual(build_sites.main([]), 0)
        self.assertEqual(build_sites.main(["--operation", "sample"]), 0)
        self.assertEqual(snapshot(), before)
        self.assertIn("이웃 갱신", (self.root / "neighbor/source/README.md.html").read_text())
        label = "레거시 자료 — 갱신 중단, 추후 조정 예정"
        hub = (self.root / "index.html").read_text()
        self.assertIn(label, hub.split('href="sample/index.html"')[1].split("</tr>")[0])
        self.assertNotIn(label, hub.split('href="neighbor/index.html"')[1].split("</tr>")[0])

    def test_refreeze_rebuilds_and_labels_only_selected_frozen_namespace(self):
        self.freeze_fixture()
        self.registration("sample", "neighbor", frozen=["sample", "neighbor"])
        sample = self.root / "sample/index.html"
        label = "레거시 자료 — 갱신 중단, 추후 조정 예정"
        self.assertNotIn(label, sample.read_text())
        untouched = {path: path.read_bytes() for path in (
            self.root / "export-manifest.json", self.root / "index.html",
            self.root / "neighbor/index.html", self.root / "neighbor/export-manifest.json",
        )}
        (self.repo / "Operations/Sample/README.md").write_text("# 범위 지정 갱신\n")
        self.assertEqual(build_sites.main(["--refreeze", "--operation", "sample"]), 0)
        self.assertIn(label, sample.read_text())
        self.assertIn("범위 지정 갱신", (self.root / "sample/source/README.md.html").read_text())
        self.assertEqual({path: path.read_bytes() for path in untouched}, untouched)
        self.assertEqual(build_sites.main(["--check", "--operation", "sample"]), 0)
        self.assertEqual(build_sites.load_manifest()["frozen"], ["sample", "neighbor"])

    def test_refreeze_requires_one_frozen_operation(self):
        self.freeze_fixture()
        for args in ([], ["--operation", "neighbor"]):
            with self.subTest(args=args):
                stderr = io.StringIO()
                with redirect_stderr(stderr):
                    self.assertEqual(build_sites.main(["--refreeze", *args]), 1)
                self.assertIn("--refreeze requires --operation <id> naming one frozen Operation", stderr.getvalue())

    def test_checks_skip_only_frozen_source_freshness(self):
        self.freeze_fixture()
        self.assertEqual(build_sites.main([]), 0)
        (self.repo / "Operations/Sample/README.md").unlink()
        self.assertEqual(build_sites.main(["--check", "--operation", "sample"]), 0)
        self.assertEqual(build_sites.main(["--check"]), 0)

        (self.repo / "Operations/Neighbor/README.md").write_text("# 바뀐 이웃 원고\n")
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            self.assertEqual(build_sites.main(["--check"]), 1)
        self.assertIn("neighbor/source/README.md.html: missing or stale", stderr.getvalue())
        self.assertNotIn("sample/", stderr.getvalue())

    def test_frozen_checks_still_verify_manifest_digest_and_links(self):
        self.freeze_fixture()
        page = self.root / "sample/index.html"
        page.write_text('<a href="missing.html">Broken link</a>')
        failures, _, _ = build_sites.check_published("sample")
        self.assertTrue(any("sha256 mismatch" in failure for failure in failures))
        manifest_path = self.root / "sample/export-manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["files"]["sample/index.html"]["sha256"] = hashlib.sha256(page.read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(manifest))
        failures, _, _ = build_sites.check_published("sample")
        self.assertFalse(any("sha256 mismatch" in failure for failure in failures))
        self.assertTrue(any("unpublished target missing.html" in failure for failure in failures))
        manifest["version"] = 2
        manifest_path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "invalid export manifest"):
            build_sites.check_published("sample")

    def test_frozen_id_must_be_registered(self):
        self.registration("sample", frozen=["neighbor"])
        with self.assertRaisesRegex(build_sites.BuildError, "frozen must contain unique registered"):
            build_sites.build(self.repo, "sample")


class PublishedSiteVerificationTests(unittest.TestCase):
    def test_published_site_passes_manifest_and_lint_check(self):
        failures, published_count, selected = build_sites.check_published()
        self.assertEqual(failures, [])
        self.assertGreater(published_count, 0)
        self.assertEqual(selected, build_sites.load_manifest()["operations"])

    def test_unfrozen_operations_diagrams_match_published_svg(self):
        sample_data = {
            "caps": [
                {"id": "C1", "name": "Organize", "target": "Vault", "roles": "Manager", "writes": "Proposal"},
                {"id": "C7", "name": "Jobs", "target": "C1, C3", "roles": "Scheduler", "writes": "Receipt"},
                {"id": "C11", "name": "Surface", "target": "Owner", "roles": "Client", "writes": "Request"},
            ],
            "acceptance": {"C1": ["ORG-1"], "C7": ["JOB-1"]},
            "records": [
                {"kind": "accept", "id": "A1", "state": "pass"},
                {"kind": "evidence", "id": "E1", "result": "pass"},
                {"kind": "blocker", "id": "B1", "state": "open"},
            ],
        }
        manifest = build_sites.load_manifest()
        for op in manifest["operations"]:
            if op in manifest["frozen"]:
                continue
            entry = build_sites.load_entry(op)
            requested = entry["wiki"].get("diagrams", [])
            if not requested:
                continue
            renderers = build_sites.load_diagrams(op, requested)
            rendered_by_name = {name: renderer({}) for name, renderer in renderers.items()}
            for page in sorted((build_sites.ROOT / op / "wiki").glob("*.html")):
                text = page.read_text(encoding="utf-8")
                for match in re.finditer(
                    r'<figure class="diagram diagram-([a-z0-9-]+)">\s*(<svg\b.*?</svg>)\s*</figure>',
                    text,
                    flags=re.S,
                ):
                    name, svg = match.group(1), match.group(2)
                    with self.subTest(operation=op, page=page.name, diagram=name):
                        self.assertIn(name, rendered_by_name)
                        self.assertEqual(svg, rendered_by_name[name])
            module = build_sites._load_module(op, "_diagrams.py", "diagrams")
            for name, renderer in module.DIAGRAMS.items():
                with self.subTest(operation=op, diagram=name):
                    svg = renderer(sample_data)
                    self.assertTrue(svg.startswith("<svg "))
                    self.assertTrue(svg.endswith("</svg>"))
                    self.assertEqual(svg, renderer(sample_data))

    def test_published_site_serves_via_operationkit_exops(self):
        server = ExOpsServer(site=PublishedSite(build_sites.ROOT)).start()
        self.addCleanup(server.stop)

        def status_of(path: str) -> int:
            connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
            try:
                connection.request("GET", path)
                response = connection.getresponse()
                response.read()
                return response.status
            finally:
                connection.close()

        self.assertEqual(status_of("/"), 200)
        for path in ("architecture.html", "assets/arch-graph-data.js", "assets/arch-graph.js", "assets/arch-graph.css"):
            self.assertEqual(status_of("/" + path), 200)
        for op in build_sites.load_manifest()["operations"]:
            with self.subTest(operation=op):
                self.assertEqual(status_of(f"/{op}/"), 200)
                self.assertEqual(status_of(f"/{op}/wiki/"), 200)
                self.assertEqual(status_of(f"/{op}/site.json"), 404)
                self.assertEqual(status_of(f"/{op}/_diagrams.py"), 404)
                self.assertEqual(status_of(f"/{op}/_adapter.py"), 404)
        self.assertEqual(status_of("/export-manifest.json"), 404)


if __name__ == "__main__":
    unittest.main()
