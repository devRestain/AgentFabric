"""Offline checks for the explicitly opted-in Temporal user service."""
from __future__ import annotations

import configparser
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

TEMPLATE = Path(__file__).parent / "temporal/agentfabric-temporal.service.in"


class TemporalSystemdTest(unittest.TestCase):
    def setUp(self):
        self.text = TEMPLATE.read_text(encoding="utf-8")
        self.unit = configparser.ConfigParser(interpolation=None)
        self.unit.read_string(self.text)

    def test_user_boot_opt_in_and_docker_readiness_retry(self):
        self.assertEqual(self.unit["Install"]["WantedBy"], "default.target")
        self.assertEqual(self.unit["Unit"]["StartLimitIntervalSec"], "0")
        # System docker.service is not visible to a user manager.
        self.assertNotIn("Requires", self.unit["Unit"])
        self.assertNotIn("After", self.unit["Unit"])
        service = self.unit["Service"]
        self.assertEqual(service["Type"], "oneshot")
        self.assertEqual(service["RemainAfterExit"], "yes")
        self.assertEqual(service["Restart"], "on-failure")
        self.assertEqual(service["RestartSec"], "15s")
        self.assertEqual(service["TimeoutStartSec"], "10min")

    def test_only_existing_root_scoped_controller_manages_both_containers(self):
        service = self.unit["Service"]
        prefix = ':/usr/bin/python3 -B "@REPO_ROOT@/Runtimes/Temporal-runtime/service.py" '
        self.assertEqual(service["ExecStart"], prefix + "start")
        self.assertEqual(service["ExecStop"], prefix + "stop")
        self.assertEqual(service["WorkingDirectory"], "@REPO_ROOT@")
        for forbidden in ("productforge.worker", "knowledgeos", "credentials.json",
                          "docker compose", "start-dev", "--port", "sudo"):
            self.assertNotIn(forbidden, self.text)
        recipe = (TEMPLATE.parent / "compose.yaml").read_text()
        self.assertEqual(recipe.count('restart: "no"'), 3)
        self.assertIn('"127.0.0.1:${AF_TEMPORAL_PORT:', recipe)
        postgres = recipe.split("  postgres:", 1)[1].split("  schema:", 1)[0]
        self.assertNotIn("ports:", postgres)

    @unittest.skipUnless(shutil.which("systemd-analyze"), "requires systemd-analyze")
    def test_rendered_unit_passes_systemd_verification(self):
        with tempfile.TemporaryDirectory(prefix="af-systemd-") as directory:
            root = Path(directory) / 'space 한글 %root $LITERAL "quote"'
            root.mkdir()
            controller = root / "Runtimes/Temporal-runtime/service.py"
            controller.parent.mkdir(parents=True)
            controller.touch()
            # systemd quoted strings escape backslashes/quotes; % is a specifier.
            escaped = str(root).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
            rendered = self.text.replace("@REPO_ROOT@", escaped)
            self.assertNotIn("@REPO_ROOT@", rendered)
            unit = Path(directory) / "agentfabric-temporal.service"
            unit.write_text(rendered)
            result = subprocess.run(
                ["systemd-analyze", "--user", "verify", str(unit)],
                text=True, capture_output=True, timeout=15,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
