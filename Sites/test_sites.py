"""Operation-scoped publication must not rewrite a neighbor or the shared hub."""
import hashlib
import http.client
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import build_sites
from operationkit.exops import ExOpsServer
from operationkit.sites import PublishedSite


class ScopedBuildTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.fabric = self.base / "fabric"
        self.root = self.fabric / "Sites"
        source = self.root / "sample/_source"
        source.mkdir(parents=True)
        (source / "index.md").write_text("# 작은 Operation\n\n[[status]]\n")
        (source / "status.md").write_text("# 현재 범위\n\n소스를 읽은 설명입니다.\n")
        owner = self.fabric / "Operations/Sample"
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
            FABRIC_ROOT=self.fabric,
            MANIFEST=self.root / "sites.json",
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_scoped_build_reads_no_neighbor_and_emits_only_owned_namespace(self):
        outputs, owners, _ = build_sites.build(self.fabric, "sample")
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
            build_sites.build(self.fabric, "missing")

    def test_publication_paths_do_not_follow_symlinks(self):
        (self.root / "escape").symlink_to(self.fabric, target_is_directory=True)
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

        outputs, _, _ = build_sites.build(self.fabric, "sample")
        index_html = outputs["sample/wiki/index.html"].decode()
        self.assertIn('<figure class="diagram diagram-overview">', index_html)
        self.assertIn("<svg ", index_html)
        exported = json.loads(outputs["sample/export-manifest.json"])["files"]
        self.assertNotIn("sample/_diagrams.py", exported)

        (self.root / "sample/_source/index.md").write_text("# 작은 Operation\n\n{{svg:disabled}}\n")
        with self.assertRaisesRegex(build_sites.BuildError, "not enabled"):
            build_sites.build(self.fabric, "sample")

        metadata["wiki"]["diagrams"] = ["missing"]
        (self.root / "sample/site.json").write_text(json.dumps(metadata))
        with self.assertRaisesRegex(build_sites.BuildError, "unknown diagram"):
            build_sites.build(self.fabric, "sample")

    def test_diagram_module_missing_or_symlink_rejected(self):
        metadata = json.loads((self.root / "sample/site.json").read_text())
        metadata["wiki"]["diagrams"] = ["overview"]
        (self.root / "sample/site.json").write_text(json.dumps(metadata))
        with self.assertRaisesRegex(build_sites.BuildError, "_diagrams.py"):
            build_sites.build(self.fabric, "sample")

        outside = self.base / "outside_diagrams.py"
        outside.write_text("DIAGRAMS = {}\n")
        (self.root / "sample/_diagrams.py").symlink_to(outside)
        with self.assertRaisesRegex(build_sites.BuildError, "symlinks"):
            build_sites.build(self.fabric, "sample")

    def test_operation_adapter_extension_and_owner_check_loaded_generically(self):
        owner = self.fabric / "Operations/Sample"
        (owner / "capabilities.md").write_text(
            "# 기능\n\n## Capability summary\n\n"
            "| C1 | Receive | Owner | Receiver | Receipt |\n\n"
            "## C1 Receive\n\n- **RCV-1** A receipt is durable.\n"
        )
        (owner / "trace.md").write_text("| RCV-1 | `receiver.py` | `test_receive` |\n")
        (owner / "state.md").write_text("/goal id=g1 phase=development state=active action=접수 구현\n")
        (self.root / "sample/_source/status.md").write_text(
            "# 현재 범위\n\n{{acceptance:C1}}\n\n{{state:goals}}\n"
        )
        (self.root / "sample/_adapter.py").write_text(
            "from types import SimpleNamespace\n"
            "from operationkit.wiki import SpecificationExtension\n\n"
            "def build_extension(spec, operation_root):\n"
            "    return SpecificationExtension(\n"
            "        tuple(spec['capabilities']),\n"
            "        lambda line, number: SimpleNamespace(\n"
            "            name='goal',\n"
            "            fields={'id': 'g1', 'phase': 'development', 'state': 'active', 'action': '접수 구현'},\n"
            "            line=number,\n"
            "        ),\n"
            "    )\n\n"
            "def check_owner_root(operation_root):\n"
            "    return ['legacy file found'] if (operation_root / 'legacy.html').exists() else []\n"
        )
        metadata = json.loads((self.root / "sample/site.json").read_text())
        metadata["public_sources"] = ["README.md", "capabilities.md", "trace.md", "state.md"]
        metadata["wiki"]["documents"] = {
            "CAPABILITIES": {"path": "capabilities.md", "title": "기능"},
            "TRACE": {"path": "trace.md", "title": "추적"},
            "STATE": {"path": "state.md", "title": "상태"},
        }
        metadata["wiki"]["extension"] = {"kind": "sample-spec", "capabilities": ["C1"]}
        (self.root / "sample/site.json").write_text(json.dumps(metadata))

        outputs, _, configs = build_sites.build(self.fabric, "sample")
        status_html = outputs["sample/wiki/status.html"].decode()
        self.assertIn('id="RCV-1"', status_html)
        self.assertIn('id="g1"', status_html)
        exported = json.loads(outputs["sample/export-manifest.json"])["files"]
        self.assertNotIn("sample/_adapter.py", exported)

        (owner / "legacy.html").write_text("stale")
        self.assertIn("legacy file found", build_sites.check(outputs, configs))

        outside = self.base / "outside_adapter.py"
        outside.write_text("def build_extension(spec, root): return None\n")
        (self.root / "sample/_adapter.py").unlink()
        (self.root / "sample/_adapter.py").symlink_to(outside)
        with self.assertRaisesRegex(build_sites.BuildError, "symlinks"):
            build_sites.build(self.fabric, "sample")

    def test_check_verifies_published_files_when_operation_source_is_absent(self):
        (self.root / "sites.json").write_text(json.dumps({"schema_version": 1, "operations": ["sample"]}))
        (self.root / "content").mkdir()
        (self.root / "content/site.css").write_text("body { color: inherit; }\n")
        self.assertEqual(build_sites.main([]), 0)
        self.assertEqual(build_sites.main(["--check"]), 0)

        (self.fabric / "Operations/Sample/README.md").write_text("# 변경된 공개 근거\n")
        self.assertEqual(build_sites.main(["--check"]), 1)

        shutil.rmtree(self.fabric / "Operations/Sample")
        self.assertEqual(build_sites.main(["--check"]), 0)

        (self.root / "sample/wiki/index.html").write_text("tampered")
        self.assertEqual(build_sites.main(["--check"]), 1)

    def test_full_build_preserves_absent_source_operation_and_rebuilds_hub_and_present_operations(self):
        (self.root / "content").mkdir()
        (self.root / "content/site.css").write_text("body { color: inherit; }\n")
        neighbor_meta = {
            "id": "neighbor", "title": "Neighbor", "owner": "neighbor", "summary": "외부 Operation",
            "source_root": "Operations/Neighbor", "wiki_source": {"path": "neighbor/_source"},
            "surfaces": {"landing": "/neighbor/", "wiki": "/neighbor/wiki/"}, "availability": "게시본 유지",
            "public_sources": ["README.md"],
            "wiki": {"source_base": ".", "groups": [["시작", ["index"]]], "documents": {}},
        }
        (self.root / "neighbor/wiki").mkdir(parents=True)
        (self.root / "neighbor/site.json").write_text(json.dumps(neighbor_meta))
        neighbor_landing = b"<!doctype html><html lang='ko'><head><title>Neighbor</title></head><body><h1>Neighbor</h1><a href='wiki/index.html'>wiki</a></body></html>"
        neighbor_wiki = b"<!doctype html><html lang='ko'><head><title>Neighbor Wiki</title></head><body><h1>Neighbor Wiki</h1><a href='../index.html'>home</a></body></html>"
        (self.root / "neighbor/index.html").write_bytes(neighbor_landing)
        (self.root / "neighbor/wiki/index.html").write_bytes(neighbor_wiki)
        neighbor_manifest = json.dumps({
            "version": 1,
            "files": {
                "neighbor/index.html": {"owner": "neighbor", "sha256": hashlib.sha256(neighbor_landing).hexdigest()},
                "neighbor/wiki/index.html": {"owner": "neighbor", "sha256": hashlib.sha256(neighbor_wiki).hexdigest()},
            },
        }, indent=2) + "\n"
        (self.root / "neighbor/export-manifest.json").write_text(neighbor_manifest)

        self.assertEqual(build_sites.main([]), 0)
        self.assertEqual((self.root / "neighbor/index.html").read_bytes(), neighbor_landing)
        self.assertEqual((self.root / "neighbor/wiki/index.html").read_bytes(), neighbor_wiki)
        self.assertEqual((self.root / "neighbor/export-manifest.json").read_text(), neighbor_manifest)
        hub_html = (self.root / "index.html").read_text()
        self.assertIn('href="sample/index.html"', hub_html)
        self.assertIn('href="neighbor/index.html"', hub_html)
        self.assertTrue((self.root / "sample/wiki/index.html").is_file())
        self.assertEqual(build_sites.main(["--check"]), 0)

        with self.assertRaisesRegex(build_sites.BuildError, "owner source directory not found"):
            build_sites.build(self.fabric, "neighbor")


class PublishedSiteVerificationTests(unittest.TestCase):
    def test_published_site_passes_manifest_and_lint_check(self):
        failures, published_count, selected = build_sites.check_published()
        self.assertEqual(failures, [])
        self.assertGreater(published_count, 0)
        self.assertEqual(selected, build_sites.load_manifest()["operations"])

    def test_registered_operations_diagrams_match_published_svg(self):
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
        for op in build_sites.load_manifest()["operations"]:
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
