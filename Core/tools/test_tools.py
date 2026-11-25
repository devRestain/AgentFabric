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
        # Freeze the copy so these tests do not depend on the checkout's manifest.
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

    def test_new_creates_the_seeded_structure_and_registration(self):
        before = set(self.files())
        self.seed_demo()
        self.assertEqual(set(self.files()) - before, SEEDED)
        registry = json.loads((self.root / "Sites/sites.json").read_text("utf-8"))
        self.assertEqual(registry["operations"], ["demo"])
        self.assert_passes(self.tool("seed.py", "check"))

    def test_new_refuses_duplicates_without_writing(self):
        self.seed_demo()
        before = self.files()
        self.assert_fails(self.tool("seed.py", "new", "Demo", "--id", "other"), "already exists")
        self.assert_fails(self.tool("seed.py", "new", "Other", "--id", "demo"), "already belongs")
        self.assertEqual(self.files(), before)
        self.assertFalse((self.root / "Operations/Other").exists())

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
                          "registered without its source Operations/Demo")

    def test_ledger_sources_must_be_durable(self):
        self.seed_demo()
        # The scratch file exists, so it is rejected for its area and not for absence.
        (self.root / "Tmp").mkdir()
        (self.root / "Tmp/proof.log").write_text("proof\n", encoding="utf-8")
        ledger = self.root / LEDGER
        lines = ledger.read_text("utf-8").splitlines()
        cases = [
            ("../../Tmp/proof.log", "is scratch or removed space"),
            ("docs/missing.md", "does not exist"),
            ("../../Vaults/Notes/Home.md", None),
        ]
        for source, failure in cases:
            with self.subTest(source=source):
                evidence = (f"/evidence id=E_SOURCE class=static result=pass source={source} "
                            'observed="Observe the cited file"')
                ledger.write_text("\n".join([*lines[:-1], evidence, lines[-1]]) + "\n",
                                  encoding="utf-8")
                result = self.tool("project_state.py", str(ledger))
                if failure is None:
                    self.assert_passes(result)
                else:
                    self.assert_fails(result, failure)


if __name__ == "__main__":
    unittest.main()
