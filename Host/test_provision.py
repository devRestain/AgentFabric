"""Offline unit tests for Host/provision.py (--plan and --prepare only)."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOST_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(HOST_DIR))
import provision  # noqa: E402


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HostProvisionTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory(prefix="af-host-unit-")
        self.root = Path(self._temp.name).resolve()
        shutil.copytree(HOST_DIR, self.root / "Host")
        self.script = self.root / "Host/provision.py"

    def tearDown(self):
        self._temp.cleanup()

    def _run_provision(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(self.script), *args],
            cwd=self.root,
            text=True,
            capture_output=True,
        )

    def test_plan_derives_repo_root_and_creates_nothing(self):
        result = self._run_provision("--plan")
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn(f"temporal: {self.root / 'Runtimes/Temporal-runtime'}; install; no automatic startup", result.stdout)
        self.assertIn(f"hermes: {self.root / 'Runtimes/Hermes-runtime'}; install; no automatic startup", result.stdout)
        self.assertFalse((self.root / "Runtimes").exists())
        self.assertFalse((self.root / "States").exists())
        self.assertFalse((self.root / "Services").exists())

    def test_prepare_materializes_assets_and_is_idempotent(self):
        first = self._run_provision("--prepare")
        self.assertEqual(first.returncode, 0, msg=first.stderr)
        self.assertFalse((self.root / "Services").exists())

        temporal_runtime = self.root / "Runtimes/Temporal-runtime"
        temporal_state = self.root / "States/System/Temporal"
        hermes_runtime = self.root / "Runtimes/Hermes-runtime"
        hermes_state = self.root / "States/System/Hermes"

        for name in ("compose.yaml", "setup-postgres.sh", "dynamicconfig.yaml", "service.py", ".host-provision.json"):
            self.assertTrue((temporal_runtime / name).is_file(), msg=name)
        for name in ("setup-postgres.sh", "dynamicconfig.yaml"):
            mode = stat.S_IMODE((temporal_runtime / name).stat().st_mode)
            self.assertEqual(mode, 0o644, msg=name)

        credentials = temporal_state / "credentials.json"
        self.assertTrue(credentials.is_file())
        self.assertEqual(stat.S_IMODE(credentials.stat().st_mode), 0o600)
        self.assertTrue((temporal_state / "postgres").is_dir())
        creds_bytes = credentials.read_bytes()

        marker = json.loads((temporal_runtime / ".host-provision.json").read_text())
        self.assertEqual(marker["owner"], "AgentFabric Host provisioning")
        self.assertEqual(marker["component"], "temporal")
        self.assertEqual(marker["root"], str(self.root))
        self.assertEqual(json.loads((temporal_state / ".host-provision.json").read_text()), marker)

        for name in ("hermes_env.py", "launch.py", "bin/hermes", "no-system-packages/sudo", ".host-provision.json"):
            self.assertTrue((hermes_runtime / name).is_file(), msg=name)
        self.assertEqual(stat.S_IMODE((hermes_runtime / "bin/hermes").stat().st_mode), 0o700)
        self.assertEqual((hermes_state / "config.yaml").read_text(), "cli:\n  expose_on_path: false\n")

        # Repeat --prepare: must be idempotent and keep credentials unchanged.
        second = self._run_provision("--prepare")
        self.assertEqual(second.returncode, 0, msg=second.stderr)
        self.assertEqual(credentials.read_bytes(), creds_bytes)

        # Materialized Temporal service.py must validate ownership and build compose command offline.
        service_mod = _load_module("materialized_temporal_service", temporal_runtime / "service.py")
        command, env, project = service_mod.configuration()
        self.assertTrue(project.startswith("af-temporal-"))
        self.assertEqual(env["AF_TEMPORAL_STATE"], str(temporal_state))
        self.assertIn(str(temporal_runtime / "compose.yaml"), command)

    def test_no_root_flag_accepted(self):
        result = self._run_provision("--root", str(self.root), "--plan")
        self.assertNotEqual(result.returncode, 0)

    def test_validate_repo_root_guards(self):
        self.assertEqual(provision.validate_repo_root(self.root), self.root)

        with self.assertRaises(ValueError):
            provision.validate_repo_root(Path("/"))
        with self.assertRaises(ValueError):
            provision.validate_repo_root(Path("relative/path"))
        with self.assertRaises(ValueError):
            provision.validate_repo_root(Path(str(self.root) + "\nnewline"))
        with self.assertRaises(ValueError):
            provision.validate_repo_root(Path(str(self.root) + "\x00nul"))

        link = self.root / "symlink-root"
        os.symlink(self.root / "Host", link)
        with self.assertRaises(ValueError):
            provision.validate_repo_root(link)

    def test_receipt_hashes_only_generated_files(self):
        files = {"a.txt": b"alpha", "b.txt": b"beta"}
        first = provision.receipt("temporal", self.root, files)
        self.assertEqual(first["owner"], "AgentFabric Host provisioning")
        # Same files -> deterministic digest without hashing provision.py.
        second = provision.receipt("temporal", self.root, {"b.txt": b"beta", "a.txt": b"alpha"})
        self.assertEqual(first["recipe_sha256"], second["recipe_sha256"])


if __name__ == "__main__":
    unittest.main()
