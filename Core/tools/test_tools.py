"""Consumer-visible behavior of the Core tools, run against temporary repositories.

Run from the repository root:
  python3 -B -m unittest discover -s Core/tools -v
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from release import encode
from schema import generate

CORE = Path(__file__).resolve().parents[1]
ADOPTION = "Operations/Demo/config/core-adoption.json"
LEDGER = "Operations/Demo/PROJECT_STATE.md"
SEEDED = {
    "Operations/Demo/README.md",
    "Operations/Demo/AGENTS.md",
    LEDGER,
    ADOPTION,
    "Sites/demo/site.json",
    "Sites/demo/_source/index.md",
    "Sites/demo/_source/status.md",
}


class ToolsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        shutil.copytree(CORE, self.root / "Core", ignore=shutil.ignore_patterns("__pycache__"))
        (self.root / "Operations").mkdir()
        (self.root / "Sites").mkdir()
        (self.root / "Sites/sites.json").write_text(
            '{\n  "schema_version": 1,\n  "operations": []\n}\n', encoding="utf-8")
        # Regenerate and freeze the copy independently of the checkout's release.
        self.assert_passes(self.tool("release.py", "generate"))
        (self.root / "Core/release/manifest.json").unlink()
        self.assert_passes(self.tool("release.py", "--write"))

    def tool(self, name: str, *arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(self.root / "Core/tools" / name), *arguments],
            cwd=self.root, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
            capture_output=True, text=True, timeout=60)

    def assert_passes(self, result: subprocess.CompletedProcess):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def assert_fails(self, result: subprocess.CompletedProcess, message: str):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(message, result.stderr)

    def seed_demo(self):
        self.assert_passes(self.tool("seed.py", "new", "Demo", "--id", "demo"))

    def files(self) -> dict[str, bytes]:
        return {path.relative_to(self.root).as_posix(): path.read_bytes()
                for path in self.root.rglob("*") if path.is_file()}

    def tree(self) -> dict[str, bytes | None]:
        """Every file and directory, so leaked empty directories show up too."""
        return {path.relative_to(self.root).as_posix(): path.read_bytes() if path.is_file() else None
                for path in self.root.rglob("*")}

    def register(self, *ids: str):
        (self.root / "Sites/sites.json").write_text(
            json.dumps({"schema_version": 1, "operations": list(ids)}), encoding="utf-8")

    def check_source(self, source: str) -> subprocess.CompletedProcess:
        """Validate the seeded ledger with one extra evidence record citing source."""
        ledger = self.root / LEDGER
        lines = ledger.read_text("utf-8").splitlines()
        evidence = (f"/evidence id=E_SOURCE class=static result=pass source={source} "
                    'observed="Observe the cited file"')
        ledger.write_text("\n".join([*lines[:-1], evidence, lines[-1]]) + "\n", encoding="utf-8")
        result = self.tool("project_state.py", str(ledger))
        ledger.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return result

    def test_new_creates_the_seeded_structure_and_registration(self):
        before = set(self.files())
        self.seed_demo()
        self.assertEqual(set(self.files()) - before, SEEDED)
        registry = json.loads((self.root / "Sites/sites.json").read_text("utf-8"))
        self.assertEqual(registry["operations"], ["demo"])
        self.assert_passes(self.tool("seed.py", "check"))

    def test_new_refuses_duplicates_without_writing(self):
        self.seed_demo()
        before = self.tree()
        self.assert_fails(self.tool("seed.py", "new", "Demo", "--id", "other"), "already exists")
        self.assert_fails(self.tool("seed.py", "new", "Other", "--id", "demo"), "already belongs")
        self.assertEqual(self.tree(), before)

    def test_new_refuses_invalid_names_and_ids_without_writing(self):
        before = self.tree()
        for name in ("demo", "Two Words", "../Demo", ""):
            with self.subTest(name=name):
                self.assert_fails(self.tool("seed.py", "new", name), "OperationName")
        for operation_id in ("", "Demo", "demo-", "de--mo", "1demo", "de_mo"):
            with self.subTest(operation_id=operation_id):
                self.assert_fails(self.tool("seed.py", "new", "Demo", f"--id={operation_id}"),
                                  "operation id")
        self.assertEqual(self.tree(), before)

    @unittest.skipIf(os.name != "posix" or os.geteuid() == 0, "needs an enforced read-only directory")
    def test_new_leaves_nothing_behind_when_a_write_fails(self):
        # The Operation files are written before the unwritable Sites directory is reached.
        sites = self.root / "Sites"
        before = self.tree()
        sites.chmod(0o500)
        self.addCleanup(sites.chmod, 0o755)
        self.assert_fails(self.tool("seed.py", "new", "Demo"), "PermissionError")
        self.assertEqual(self.tree(), before)

    def test_new_keeps_the_registry_file_mode(self):
        registry = self.root / "Sites/sites.json"
        registry.chmod(0o644)
        self.seed_demo()
        self.assertEqual(registry.stat().st_mode & 0o777, 0o644)

    def test_check_reports_a_stale_pin_and_pin_repairs_it(self):
        self.seed_demo()
        path = self.root / ADOPTION
        current = path.read_bytes()
        adoption = json.loads(current)
        adoption["core_digest"] = "sha256:" + "0" * 64
        path.write_text(json.dumps(adoption), encoding="utf-8")
        self.assert_fails(self.tool("seed.py", "check", "Demo"), "core_digest differ")
        self.assert_passes(self.tool("seed.py", "pin", "Demo"))
        self.assertEqual(path.read_bytes(), current)
        self.assert_passes(self.tool("seed.py", "check", "Demo"))

    def test_check_reports_a_missing_required_file(self):
        self.seed_demo()
        (self.root / "Operations/Demo/README.md").unlink()
        self.assert_fails(self.tool("seed.py", "check", "Demo"), "Demo: missing README.md")

    def test_check_reports_a_registration_without_source(self):
        self.seed_demo()
        shutil.rmtree(self.root / "Operations/Demo")
        self.assert_fails(self.tool("seed.py", "check"),
                          "Sites demo: registered without its source")

    def test_check_ties_each_registration_to_its_owning_operation(self):
        self.seed_demo()
        self.register("demo", "demo")
        self.assert_fails(self.tool("seed.py", "check"), "id demo is registered 2 times")
        # A second Site borrowing Demo's source has no Operation of its own.
        shutil.copytree(self.root / "Sites/demo", self.root / "Sites/other")
        site = self.root / "Sites/other/site.json"
        entry = json.loads(site.read_text("utf-8"))
        site.write_text(json.dumps(dict(entry, id="other", owner="other")), encoding="utf-8")
        self.register("demo", "other")
        self.assert_fails(self.tool("seed.py", "check"),
                          "Sites other: registered without its source")
        # Demo's own Site must name Demo as its source.
        self.register("demo")
        site = self.root / "Sites/demo/site.json"
        entry = json.loads(site.read_text("utf-8"))
        site.write_text(json.dumps(dict(entry, source_root="Operations/Other")), encoding="utf-8")
        self.assert_fails(self.tool("seed.py", "check"), "source_root must be 'Operations/Demo'")

    def test_unseeded_directories_are_violations_and_cannot_be_pinned(self):
        self.seed_demo()
        (self.root / "Operations/Stray").mkdir()
        self.assert_fails(self.tool("seed.py", "check"), "Stray: not a seeded Operation")
        self.assert_fails(self.tool("seed.py", "pin", "Stray"), "not a seeded Operation")
        self.assert_fails(self.tool("seed.py", "pin", "../Sites"), "OperationName")
        self.assertEqual(list((self.root / "Operations/Stray").iterdir()), [])

    def test_broken_repository_files_fail_without_a_traceback(self):
        registry = self.root / "Sites/sites.json"
        manifest = self.root / "Core/release/manifest.json"
        frozen = manifest.read_bytes()
        cases = [(registry, content, "sites.json") for content in
                 (b"{", b"[]", b'{"operations": "demo"}', b'{"operations": null}')]
        cases += [(manifest, content, "not a release manifest") for content in (b"", b"[]")]
        for path, content, message in cases:
            with self.subTest(path=path.name, content=content):
                original = path.read_bytes()
                path.write_bytes(content)
                result = self.tool("seed.py", "check")
                path.write_bytes(original)
                self.assert_fails(result, message)
                self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(manifest.read_bytes(), frozen)
        (self.root / "Operations").rmdir()
        result = self.tool("seed.py", "check")
        self.assert_fails(result, "Operations/ is missing")
        self.assertNotIn("Traceback", result.stderr)

    def test_generator_matches_committed_outputs(self):
        catalog = json.loads((CORE / "contracts/catalog.json").read_bytes())
        outputs = generate(catalog)
        paths = {path.relative_to(CORE).as_posix() for path in (CORE / "schemas").glob("*.schema.json")}
        paths.update(("ontology/common.generated.json", "contracts/source_ownership.json"))
        self.assertEqual(set(outputs), paths)
        for name, content in outputs.items():
            with self.subTest(path=name):
                committed = (CORE / name).read_bytes()
                # The legacy SemanticTerm rules are not declared in the catalog.
                if (name == "schemas/SemanticTerm.schema.json"
                        and "constraints" not in catalog["types"]["SemanticTerm"]):
                    schema = json.loads(committed)
                    self.assertEqual(committed, encode(schema))
                    schema.pop("allOf", None)
                    committed = encode(schema)
                self.assertEqual(content, committed)

    def test_verify_reports_generated_drift_and_stale_schemas(self):
        core = self.root / "Core"
        changed = "schemas/ResourceReference.schema.json"
        stale = "schemas/Retired.schema.json"
        original = (core / changed).read_bytes()
        (core / changed).write_bytes(original + b"\n")
        (core / stale).write_bytes(original)
        diagnosis = f"generated files differ: {changed}, {stale}"
        result = self.tool("release.py")
        self.assert_fails(result, "manifest mismatch")
        self.assert_fails(result, diagnosis)

        # Catalog drift must still be detected when the manifest matches the files.
        (core / "release/manifest.json").unlink()
        self.assert_passes(self.tool("release.py", "--write"))
        result = self.tool("release.py")
        self.assert_fails(result, diagnosis)
        self.assertNotIn("manifest mismatch", result.stderr)

    def test_generate_only_rewrites_different_outputs(self):
        core = self.root / "Core"
        before = self.files()
        changed = core / "ontology/common.generated.json"
        changed.write_bytes(changed.read_bytes() + b"\n")
        (core / "contracts/source_ownership.json").unlink()
        untouched = core / "schemas/ResourceReference.schema.json"
        os.utime(untouched, (1, 1))
        mtime = untouched.stat().st_mtime_ns
        result = self.tool("release.py", "generate")
        self.assert_passes(result)
        self.assertIn("rewrote 2 generated files", result.stdout)
        self.assertEqual(untouched.stat().st_mtime_ns, mtime)
        self.assertEqual(self.files(), before)
        self.assert_passes(self.tool("release.py"))

    def test_hidden_files_and_caches_do_not_change_the_release(self):
        core = self.root / "Core"
        for name in ("docs/.DS_Store", "docs/.cache/note.md", "tools/__pycache__/seed.pyc"):
            (core / name).parent.mkdir(exist_ok=True)
            (core / name).write_bytes(b"local")
        self.assert_passes(self.tool("release.py"))
        (core / "docs/extra.md").write_text("payload\n", encoding="utf-8")
        self.assert_fails(self.tool("release.py"), "docs/extra.md")
        self.assert_fails(self.tool("release.py", "--write"), "already frozen")

    def test_bump_then_write_produces_a_verifiable_release(self):
        self.seed_demo()
        catalog = self.root / "Core/contracts/catalog.json"
        current = json.loads(catalog.read_text("utf-8"))["core_release_version"]
        for version in (current, "0.0.1", "99.0"):
            with self.subTest(version=version):
                self.assert_fails(self.tool("release.py", "bump", version), "version")
        self.assert_passes(self.tool("release.py", "bump", "99.0.0"))
        stale = [path.name for path in (self.root / "Core").rglob("*")
                 if path.suffix in {".json", ".md"} and path.name != "manifest.json"
                 and any(pin in path.read_text("utf-8")
                         for pin in (f'"{current}"', f':{current}"', f"`{current}`"))]
        self.assertEqual(stale, [])
        self.assert_passes(self.tool("release.py", "--write"))
        self.assert_passes(self.tool("release.py"))
        self.assert_fails(self.tool("seed.py", "check"), "core_release_version")
        self.assert_passes(self.tool("seed.py", "pin", "Demo"))
        self.assert_passes(self.tool("seed.py", "check"))

    def test_ledger_sources_must_be_durable(self):
        self.seed_demo()
        # The scratch file exists, so it is rejected for its area and not for absence.
        (self.root / "Tmp").mkdir()
        (self.root / "Tmp/proof.log").write_text("proof\n", encoding="utf-8")
        (self.root / "Operations/Demo/scratch").symlink_to("../../Tmp")
        cases = [
            ("../../Tmp/proof.log", "is scratch space"),
            ("../../tmp/proof.log", "is scratch space"),
            ("scratch/proof.log", "is scratch space"),
            ("docs/missing.md", "does not exist"),
            ("../../Vaults/Notes/Home.md", None),
        ]
        for source, failure in cases:
            with self.subTest(source=source):
                result = self.check_source(source)
                if failure is None:
                    self.assert_passes(result)
                else:
                    self.assert_fails(result, failure)

if __name__ == "__main__":
    unittest.main()
