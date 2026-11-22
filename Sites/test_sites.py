"""Operation-scoped publication must not rewrite a neighbor or the shared hub."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import build_sites


class ScopedBuildTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.root = self.base / "independent-sites-worktree"
        self.fabric = self.base / "owner-checkout"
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
            "source_root": "Operations/Sample", "wiki_source": {"root": "sites", "path": "sample/_source"},
            "surfaces": {"landing": "/sample/", "wiki": "/sample/wiki/"}, "availability": "소스 설명",
            "public_sources": ["README.md"],
            "wiki": {"source_base": ".", "groups": [["시작", ["index", "status"]]], "documents": {}},
        }
        (self.root / "sample/site.json").write_text(json.dumps(metadata))
        patcher = patch.multiple(build_sites, ROOT=self.root, MANIFEST=self.root / "sites.json")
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
        result = build_sites.main(["--fabric-root", str(self.fabric), "--operation", "sample"])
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


if __name__ == "__main__":
    unittest.main()
