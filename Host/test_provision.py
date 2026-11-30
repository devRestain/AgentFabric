"""Offline tests for Host provisioning and Temporal controls; no live Docker."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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
        self.assertIn(f"notify: {self.root / 'Runtimes/Notify-runtime'}; install; no automatic startup", result.stdout)
        self.assertFalse((self.root / "Runtimes").exists())
        self.assertFalse((self.root / "States").exists())

    def test_prepare_materializes_assets_and_is_idempotent(self):
        first = self._run_provision("--prepare")
        self.assertEqual(first.returncode, 0, msg=first.stderr)

        temporal_runtime = self.root / "Runtimes/Temporal-runtime"
        temporal_state = self.root / "States/System/Temporal"
        hermes_runtime = self.root / "Runtimes/Hermes-runtime"
        hermes_state = self.root / "States/System/Hermes"
        notify_runtime = self.root / "Runtimes/Notify-runtime"
        notify_state = self.root / "States/System/Notify"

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

        for name in ("notify.py", ".host-provision.json"):
            self.assertTrue((notify_runtime / name).is_file(), msg=name)
            self.assertEqual(stat.S_IMODE((notify_runtime / name).stat().st_mode), 0o600, msg=name)
        self.assertFalse((notify_runtime / ".installed").exists())
        notify_marker = json.loads((notify_runtime / ".host-provision.json").read_text())
        self.assertEqual(notify_marker["owner"], "AgentFabric Host provisioning")
        self.assertEqual(notify_marker["component"], "notify")
        self.assertEqual(notify_marker["root"], str(self.root))
        self.assertEqual(json.loads((notify_state / ".host-provision.json").read_text()), notify_marker)
        bots_dir = notify_state / "bots"
        self.assertTrue(bots_dir.is_dir())
        self.assertEqual(stat.S_IMODE(bots_dir.stat().st_mode), 0o700)
        self.assertEqual(list(bots_dir.iterdir()), [])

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

    def test_notify_install_is_offline_idempotent_and_refuses_changes_or_loose_bots_dir(self):
        planned = self._run_provision("--plan", "--component", "notify")
        self.assertEqual(planned.returncode, 0, msg=planned.stderr)
        self.assertIn("notify:", planned.stdout)
        self.assertNotIn("temporal:", planned.stdout)
        self.assertNotIn("hermes:", planned.stdout)
        self.assertFalse((self.root / "Runtimes").exists())

        installed = self._run_provision("--component", "notify")
        self.assertEqual(installed.returncode, 0, msg=installed.stderr)
        notify_runtime = self.root / "Runtimes/Notify-runtime"
        notify_state = self.root / "States/System/Notify"
        self.assertTrue((notify_runtime / ".installed").is_file())
        self.assertEqual(stat.S_IMODE((notify_state / "bots").stat().st_mode), 0o700)
        self.assertEqual(list((notify_state / "bots").iterdir()), [])

        after_plan = self._run_provision("--plan", "--component", "notify")
        self.assertEqual(after_plan.returncode, 0, msg=after_plan.stderr)
        self.assertIn(f"notify: {notify_runtime}; already installed; no automatic startup", after_plan.stdout)

        # Owner-placed bot token survives idempotent re-runs.
        token_file = notify_state / "bots/knowledgeos.json"
        token_file.write_text('{"token": "example-secret"}\n', encoding="utf-8")
        os.chmod(token_file, 0o600)
        repeat = self._run_provision("--component", "notify")
        self.assertEqual(repeat.returncode, 0, msg=repeat.stderr)
        self.assertEqual(token_file.read_text(encoding="utf-8"), '{"token": "example-secret"}\n')

        # Non-private bots directory is refused before writing.
        os.chmod(notify_state / "bots", 0o755)
        loose = self._run_provision("--plan", "--component", "notify")
        self.assertEqual(loose.returncode, 2)
        self.assertIn("chmod 700", loose.stderr)
        os.chmod(notify_state / "bots", 0o700)

        # Modified notify recipe is refused without overwriting.
        recipe = self.root / "Host/notify/notify.py"
        recipe.write_text(recipe.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
        changed = self._run_provision("--prepare", "--component", "notify")
        self.assertEqual(changed.returncode, 2)
        self.assertIn("Different host provisioning ownership/root/recipe", changed.stderr)

    def test_temporal_environment_ignores_ambient_compose_schema_and_binding(self):
        result = self._run_provision("--prepare", "--component", "temporal")
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        service = _load_module("temporal_environment", self.root / "Runtimes/Temporal-runtime/service.py")
        ambient = {"AF_TEMPORAL_PORT": "9999", "AF_TEMPORAL_STATE": "/unowned",
                   "AF_TEMPORAL_DB_PASSWORD": "ambient", "AF_TEMPORAL_OTHER": "ambient",
                   "AF_SCHEMA_INITIALIZE": "yes", "COMPOSE_FILE": "/unowned.yaml"}
        with mock.patch.dict(os.environ, ambient):
            _, env, _ = service.configuration()
            self.assertEqual(env["AF_TEMPORAL_PORT"], "7233")
            self.assertEqual(env["AF_TEMPORAL_STATE"], str(self.root / "States/System/Temporal"))
            self.assertNotEqual(env["AF_TEMPORAL_DB_PASSWORD"], "ambient")
            for key in ("AF_TEMPORAL_OTHER", "AF_SCHEMA_INITIALIZE", "COMPOSE_FILE"):
                self.assertNotIn(key, env)
            _, env, _ = service.configuration(17233)
            self.assertEqual(env["AF_TEMPORAL_PORT"], "17233")

    def test_temporal_start_passes_custom_port_to_every_compose_call(self):
        service = _load_module("temporal_start", HOST_DIR / "temporal/service.py")
        configured = mock.Mock(return_value=(["docker", "compose"], {"AF_TEMPORAL_PORT": "17233"}, "test"))
        output = io.StringIO()
        # Existing databases with initialized schemas need only their migration checked.
        results = ["linux/x86_64", "", "1", "t", "1.0", "", "1", "t", "1.0", "", ""]
        with mock.patch.object(sys, "argv", ["service.py", "start", "--port", "17233"]), \
                mock.patch.object(service, "configuration", configured), \
                mock.patch.object(service.subprocess, "run", side_effect=[
                    subprocess.CompletedProcess([], 0, stdout=value) for value in results
                ]) as run, contextlib.redirect_stdout(output):
            service.main()
        configured.assert_called_once_with(17233)
        self.assertEqual(run.call_count, 11)
        self.assertEqual(run.call_args_list[0].args[0][:2], ["docker", "info"])
        self.assertTrue(all(call.kwargs["env"]["AF_TEMPORAL_PLATFORM"] == "linux/amd64"
                            for call in run.call_args_list[1:]))
        self.assertTrue(all(call.kwargs["env"]["AF_TEMPORAL_PORT"] == "17233" for call in run.call_args_list))
        self.assertIn("127.0.0.1:17233", output.getvalue())
        self.assertIn("no Operation namespaces are created", output.getvalue())

    def test_docker_platform_maps_daemon_architecture_or_refuses(self):
        service = _load_module("temporal_platform", HOST_DIR / "temporal/service.py")
        cases = {"linux/x86_64": "linux/amd64", "linux/amd64": "linux/amd64",
                 "linux/aarch64": "linux/arm64", "linux/arm64": "linux/arm64"}
        for reported, expected in cases.items():
            with self.subTest(reported=reported), mock.patch.object(
                    service.subprocess, "run",
                    return_value=subprocess.CompletedProcess([], 0, stdout=reported + "\n")) as run:
                self.assertEqual(service.docker_platform({"PATH": "/bin"}), expected)
                self.assertEqual(run.call_args.args[0],
                                 ["docker", "info", "--format", "{{.OSType}}/{{.Architecture}}"])
        for reported in ("linux/s390x", "windows/x86_64", ""):
            with self.subTest(reported=reported), mock.patch.object(
                    service.subprocess, "run",
                    return_value=subprocess.CompletedProcess([], 0, stdout=reported)), \
                    self.assertRaises(ValueError):
                service.docker_platform({})

    def test_compose_recipe_takes_its_platform_from_the_controller(self):
        recipe = (HOST_DIR / "temporal/compose.yaml").read_text()
        self.assertNotIn("platform: linux/", recipe)
        self.assertEqual(recipe.count("platform: ${AF_TEMPORAL_PLATFORM:?Docker platform required}"), 3)

    def test_temporal_port_rejects_invalid_values_and_non_start_option(self):
        service = _load_module("temporal_arguments", HOST_DIR / "temporal/service.py")
        for args in (["start", "--port", "0"], ["start", "--port", "65536"],
                     ["start", "--port", "invalid"], ["status", "--port", "17233"]):
            with self.subTest(args=args), mock.patch.object(sys, "argv", ["service.py", *args]), \
                    mock.patch.object(service, "configuration") as configure, \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                service.main()
            self.assertEqual(error.exception.code, 2)
            configure.assert_not_called()
        self.assertEqual(service.frontend_port("1"), 1)
        self.assertEqual(service.frontend_port("65535"), 65535)

    def test_temporal_status_reports_actual_binding_or_stopped(self):
        service = _load_module("temporal_status", HOST_DIR / "temporal/service.py")
        for running in (True, False):
            with self.subTest(running=running):
                output = io.StringIO()
                results = ["linux/aarch64", *(["server-id", "127.0.0.1:17233", ""] if running else ["", ""])]
                with mock.patch.object(sys, "argv", ["service.py", "status"]), \
                        mock.patch.object(service, "configuration", return_value=(
                            ["docker", "compose"], {"AF_TEMPORAL_PORT": "7233"}, "test")) as configure, \
                        mock.patch.object(service.subprocess, "run", side_effect=[
                            subprocess.CompletedProcess([], 0, stdout=value) for value in results
                        ]) as run, contextlib.redirect_stdout(output):
                    service.main()
                configure.assert_called_once_with(7233)
                port_calls = [c for c in run.call_args_list if "port" in c.args[0]]
                self.assertEqual(len(port_calls), int(running))
                if running:
                    self.assertEqual(port_calls[0].args[0][-3:], ["port", "server", "7233"])
                self.assertIn("127.0.0.1:17233" if running else "not running", output.getvalue())
                self.assertIn("private network: test_private; platform: linux/arm64", output.getvalue())
                self.assertIn("No Operation namespaces are created", output.getvalue())

    def _sync_clock(self, guest_offsets, platform="darwin"):
        """Run sync_clock against a fake compose whose guest clock reads host time + offset."""
        service = _load_module("temporal_clock", HOST_DIR / "temporal/service.py")
        offsets = iter(guest_offsets)
        calls = []

        def compose(*arguments, capture=False):
            calls.append(arguments)
            if arguments[0] == "exec":
                return f"{service.time.time() + next(offsets):.6f}"
            if arguments[:2] == ("config", "--images"):
                return "postgres:16@sha256:abc\ntemporalio/server:1@sha256:def"
            raise AssertionError(arguments)

        output = io.StringIO()
        with mock.patch.object(service.subprocess, "run") as run, contextlib.redirect_stdout(output):
            try:
                service.sync_clock(compose, {"AF_TEMPORAL_PORT": "7233"}, platform=platform)
                error = None
            except ValueError as raised:
                error = raised
        return run, calls, output.getvalue(), error

    def test_sync_clock_steps_a_lagging_docker_vm_to_the_host(self):
        run, calls, output, error = self._sync_clock([-932.0] * 3 + [0.01] * 3)
        self.assertIsNone(error)
        argv = run.call_args.args[0]
        self.assertEqual(argv[:2], ["docker", "run"])
        for flag in (["--pull", "never"], ["--network", "none"], ["--cap-add", "SYS_TIME"]):
            self.assertIn(flag, [argv[i:i + 2] for i in range(len(argv) - 1)])
        self.assertIn("postgres:16@sha256:abc", argv)
        delta = float(next(a for a in argv if a.startswith("AF_CLOCK_DELTA=")).split("=")[1])
        self.assertAlmostEqual(delta, 932.0, delta=0.1)
        self.assertNotIn("--privileged", argv)
        self.assertEqual(sum(c[0] == "exec" for c in calls), 6)
        self.assertIn("residual", output)

    def test_sync_clock_leaves_an_aligned_clock_and_other_platforms_alone(self):
        run, calls, output, error = self._sync_clock([0.2] * 3)
        self.assertIsNone(error)
        run.assert_not_called()
        self.assertIn("unchanged", output)
        run, calls, output, error = self._sync_clock([], platform="linux")
        self.assertIsNone(error)
        run.assert_not_called()
        self.assertEqual(calls, [])

    def test_sync_clock_fails_when_the_step_does_not_take(self):
        run, _, _, error = self._sync_clock([-60.0] * 3 + [-59.0] * 3)
        run.assert_called_once()
        self.assertIsInstance(error, ValueError)

    def test_changed_temporal_recipe_refuses_existing_install(self):
        result = self._run_provision("--prepare", "--component", "temporal")
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        recipe = self.root / "Host/temporal/compose.yaml"
        recipe.write_text(recipe.read_text() + "\n# changed recipe\n")
        result = self._run_provision("--prepare", "--component", "temporal")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Different host provisioning ownership/root/recipe", result.stderr)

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
