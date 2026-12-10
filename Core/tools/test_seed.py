"""Offline seed CLI checks starting from an unmodified standalone Core copy."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import seed

CORE = Path(__file__).resolve().parents[1]
KERNEL_ONLY = {"format": 2, "kernel": "^1.0", "profiles": {}}
RESOURCE = dict(availability="unknown", classification="internal", logical_id="demo.artifact",
                owner_operation_id="demo", resource_kind="artifact")


class SeedTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.core = self.root / "Core"
        shutil.copytree(CORE, self.core, ignore=shutil.ignore_patterns("__pycache__"))
        self.operation = self.root / "Operations/Demo"
        self.adoption = self.operation / "config/core-adoption.json"

    def command(self, *args, code=0, path=None):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        if path is not None:
            env["PATH"] = str(path)
        result = subprocess.run(args, cwd=self.root, capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result

    def tool(self, name, *args, **options):
        return self.command(sys.executable, f"Core/tools/{name}.py", *args, **options)

    def seed(self, *args, **options):
        return self.tool("seed", *args, **options)

    def seed_fails(self, message, *args):
        self.assertIn(message, self.seed(*args, code=1).stderr)

    def write_json(self, path, value):
        path.write_text(json.dumps(value), "utf-8")

    def tree(self, base):
        return {path.relative_to(base).as_posix(): path.read_bytes() if path.is_file() else None
                for path in base.rglob("*")}

    def demo(self):
        self.seed("init")
        self.seed("new", "Demo")

    def test_portable_end_to_end(self):
        self.assertEqual(list(self.root.iterdir()), [self.core])
        self.command("git", "init", "-q")
        result = self.seed("init", path=self.root)
        self.assertNotIn("git init", result.stdout)
        self.seed("new", "Demo")
        self.assertEqual({name for name, kind in self.tree(self.operation).items() if kind is not None},
                         {"README.md", "AGENTS.md", "PROJECT_STATE.md", "config/core-adoption.json"})
        self.assertFalse((self.root / "Sites").exists())
        self.assertEqual(json.loads(self.adoption.read_bytes()), KERNEL_ONLY)
        result = self.seed("check", path=self.root)
        catalog = json.loads((self.core / "contracts/catalog.json").read_bytes())
        profiles = ", ".join(f"{name} {data['version']}" for name, data in catalog["profiles"].items())
        self.assertEqual(result.stdout, f"OK: Core {catalog['core_release_version']} profiles {profiles} "
                                        "conformance of Demo\n")
        self.tool("project_state", "Operations/Demo/PROJECT_STATE.md")
        records = self.root / "records"
        records.mkdir()
        self.write_json(records / "ResourceReference.json", RESOURCE)
        self.seed("validate", "ResourceReference", "records/ResourceReference.json")
        self.seed("check", "Demo", "--records", "records")
        self.write_json(records / "ResourceReference.bad.json", RESOURCE | {"logical_id": "../demo"})
        result = self.seed("check", "--records", "records", code=1)
        self.assertIn("ResourceReference.bad.json: /logical_id:", result.stderr)
        self.assertIn("OK records/ResourceReference.json", result.stdout)
        (records / "ResourceReference.bad.json").unlink()
        self.seed("adopt", "Demo", "exops", "--role", "notify")
        self.assertEqual(json.loads(self.adoption.read_bytes()), KERNEL_ONLY | {
            "profiles": {"exops": {"range": "^1.0", "roles": ["notify"]}}})
        self.seed("check")

    def test_init_keeps_existing_paths_and_is_idempotent(self):
        target = self.root / "separate root"
        (target / "States").mkdir(parents=True)
        (target / "States/.gitkeep").write_bytes(b"custom placeholder")
        (target / "AGENTS.md").write_bytes(b"owner instructions")
        (target / "Makefile").mkdir()  # A directory in a file slot is also kept.
        result = self.seed("init", target, path=self.root)
        self.assertIn("kept AGENTS.md", result.stdout)
        self.assertIn("kept Makefile", result.stdout)
        self.assertIn("created Operations", result.stdout)
        self.assertIn("  git init\n", result.stdout)
        self.assertIn("seed.py new <OperationName>", result.stdout)
        self.assertIn("  make check\n", result.stdout)
        before = self.tree(target)
        self.assertEqual(before, {"Operations": None, "States": None, "States/.gitkeep": b"custom placeholder",
                                  "Runtimes": None, "Runtimes/.gitkeep": b"", "Tmp": None, "Tmp/.gitkeep": b"",
                                  "Vaults": None, "Vaults/.gitkeep": b"", "AGENTS.md": b"owner instructions",
                                  ".gitignore": (self.core / "templates/root.gitignore.in").read_bytes(),
                                  "Makefile": None})
        mtime = (target / ".gitignore").stat().st_mtime_ns
        result = self.seed("init", target)
        self.assertNotIn("created ", result.stdout)
        self.assertEqual({line[5:] for line in result.stdout.splitlines() if line.startswith("kept ")}, before.keys())
        self.assertEqual(self.tree(target), before)
        self.assertEqual((target / ".gitignore").stat().st_mtime_ns, mtime)
        self.assertFalse((self.root / "Operations").exists())

    def test_new_refusals_leave_tree_unchanged(self):
        self.seed_fails("run: python3 Core/tools/seed.py init", "new", "Demo")
        self.seed("init")
        self.seed("new", "Demo", "--id", "demo-one")
        operations = self.operation.parent
        before = self.tree(operations)
        for arguments, message in ((["Demo", "--id", "new"], "already exists"),
                                   (["DEMO"], "already exists"),
                                   (["Other", "--id", "demo-one"], "already belongs"),
                                   (["demo"], "OperationName"), (["../Demo"], "OperationName"),
                                   (["Other", "--id", "bad--id"], "operation id")):
            with self.subTest(arguments=arguments):
                self.seed_fails(message, "new", *arguments)
        self.assertEqual(self.tree(operations), before)
        self.seed("check", "Demo")

    def test_new_rolls_back_after_partial_write(self):
        self.seed("init")
        original_open = Path.open

        def fail_last_write(path, mode="r", *args, **kwargs):
            if path == self.adoption and mode == "xb":
                self.assertTrue((self.operation / "README.md").is_file())
                raise OSError("injected write failure")
            return original_open(path, mode, *args, **kwargs)

        with patch.multiple(seed, CORE=self.core, REPO_ROOT=self.root,
                            OPERATIONS=self.operation.parent, SITES=self.root / "Sites"), \
             patch.object(seed.release, "CORE", self.core), patch.object(Path, "open", fail_last_write):
            with self.assertRaisesRegex(OSError, "injected write failure"):
                seed.new("Demo", None)
        self.assertEqual(list(self.operation.parent.iterdir()), [])

    def test_new_and_check_verify_the_frozen_release(self):
        self.seed("init")
        path = self.core / "schemas/ResourceReference.schema.json"
        path.write_bytes(path.read_bytes() + b"\n")
        for args in (("new", "Demo"), ("check",)):
            self.seed_fails("manifest mismatch", *args)
        self.assertFalse(self.operation.exists())

    def test_check_rejects_adoption_format_and_role_errors_read_only(self):
        self.demo()
        for data, message in [
            ([], "keys must be exactly"),
            (KERNEL_ONLY | {"extra": 1}, "keys must be exactly"),
            ({"kernel": "^1.0", "profiles": {}}, "keys must be exactly"),
            (KERNEL_ONLY | {"format": "2"}, "adoption format must be 2"),
            (KERNEL_ONLY | {"format": 2.0}, "adoption format must be 2"),
            (KERNEL_ONLY | {"profiles": []}, "profiles must be an object"),
            (KERNEL_ONLY | {"kernel": "^01.0"}, "must be ^MAJOR.MINOR"),
            (KERNEL_ONLY | {"kernel": "^1.00"}, "must be ^MAJOR.MINOR"),
            (KERNEL_ONLY | {"kernel": "^1.٠"}, "must be ^MAJOR.MINOR"),
            (KERNEL_ONLY | {"kernel": "^1.0.0"}, "must be ^MAJOR.MINOR"),
            (KERNEL_ONLY | {"kernel": "^1.1"}, "is not satisfied by 1.0.0"),
            (KERNEL_ONLY | {"kernel": "^0.0"}, "is not satisfied by 1.0.0"),
        ] + [(KERNEL_ONLY | {"profiles": profiles}, message) for profiles, message in (
            ({"kernel": {"range": "^1.0"}}, "only optional"),
            ({"sites": {"range": "^1.0"}}, "legacy"),
            ({"other": {"range": "^1.0"}}, "unknown profile"),
            ({"exops": "^1.0"}, "must have range"),
            ({"exops": {"range": "^1.0", "extra": True}}, "optionally roles"),
            ({"exops": {"range": "^2.0"}}, "is not satisfied by 1.0.0"),
            ({"exops": {"range": "^1.0", "roles": "notify"}}, "list of strings"),
            ({"exops": {"range": "^1.0", "roles": ["notify", "notify"]}}, "duplicates"),
            ({"exops": {"range": "^1.0", "roles": ["receiver"]}}, "unknown role"),
        )]:
            with self.subTest(data=data):
                self.write_json(self.adoption, data)
                original = self.adoption.read_bytes()
                self.seed_fails(message, "check", "Demo")
                self.assertEqual(self.adoption.read_bytes(), original)
        self.adoption.write_bytes(b'{"format": 1, "format": 2, "kernel": "^1.0", "profiles": {}}')
        self.seed_fails("duplicate object key 'format'", "check")

    def test_adopt_migrates_legacy_and_restores_missing_adoption(self):
        self.demo()
        for legacy in ({"format": 1}, {"core_release_version": "0.25.0"}):
            with self.subTest(legacy=legacy):
                self.write_json(self.adoption, legacy)
                self.seed_fails("adoption format 1 is retired; run: python3 Core/tools/seed.py adopt Demo kernel",
                                "check")
                self.seed("adopt", "Demo", "kernel")
                self.assertEqual(json.loads(self.adoption.read_bytes()), KERNEL_ONLY)
        shutil.rmtree(self.adoption.parent)
        self.seed("adopt", "Demo", "exops", "--role", "health")
        self.assertEqual(json.loads(self.adoption.read_bytes()), KERNEL_ONLY | {
            "profiles": {"exops": {"range": "^1.0", "roles": ["health"]}}})
        self.seed("check")

    def test_adopt_ranges_roles_sorting_and_remove(self):
        self.demo()
        self.tool("release", "bump", "exops", "minor")
        self.tool("release", "freeze")
        self.seed("adopt", "Demo", "work")
        self.seed("adopt", "Demo", "exops", "^1.0", "--role", "notify", "--role", "health")
        expected = KERNEL_ONLY | {"profiles": {"exops": {"range": "^1.0", "roles": ["notify", "health"]},
                                               "work": {"range": "^1.0"}}}
        self.assertEqual(self.adoption.read_text("utf-8"), json.dumps(expected, indent=2) + "\n")
        self.seed("check")  # The current minor is higher than the adopted minimum.
        before = self.adoption.read_bytes()
        for args, message in ((["kernel", "--role", "notify"], "kernel accepts only a range"),
                              (["kernel", "--remove"], "kernel accepts only a range"),
                              (["exops", "^1.2"], "is not satisfied by 1.1.0"),
                              (["exops", "--role", "bogus"], "unknown role"),
                              (["exops", "--role", "notify", "--role", "notify"], "duplicates"),
                              (["exops", "^1.0", "--remove"], "cannot be combined"),
                              (["sites"], "legacy"), (["other", "--remove"], "unknown profile")):
            with self.subTest(args=args):
                self.seed_fails(message, "adopt", "Demo", *args)
                self.assertEqual(self.adoption.read_bytes(), before)
        self.seed("adopt", "Demo", "exops", "--remove")
        self.assertEqual(json.loads(self.adoption.read_bytes())["profiles"], {"work": {"range": "^1.0"}})
        self.seed("adopt", "Demo", "exops")
        self.assertEqual(json.loads(self.adoption.read_bytes())["profiles"]["exops"], {"range": "^1.1"})
        self.seed("check")

    def test_record_check_only_validates_direct_catalog_json_files(self):
        self.demo()
        folder = self.root / "records"
        (folder / "nested").mkdir(parents=True)
        self.write_json(folder / "nested/ResourceReference.json", {})
        self.write_json(folder / "ResourceReference.example.json", RESOURCE)
        self.seed("check", "--records", "records")
        self.write_json(folder / "Unknown.json", RESOURCE)
        self.write_json(folder / "ResourceReference.txt", RESOURCE)
        result = self.seed("check", "--records", "records", code=1)
        for name in ("Unknown.json", "ResourceReference.txt"):
            self.assertIn(f"records/{name}: expected a catalog record", result.stderr)
        self.assertIn("OK records/ResourceReference.example.json", result.stdout)

    def test_legacy_sites_are_checked_without_seeding_or_rewriting_them(self):
        self.seed("init")
        sites = self.root / "Sites"
        site = sites / "demo"
        sites.mkdir()
        registry = sites / "sites.json"

        def register(*ids):
            self.write_json(registry, {"operations": list(ids)})

        register()
        before = self.tree(sites)
        self.seed("new", "Demo")
        self.assertEqual(self.tree(sites), before)
        self.seed("check")  # No registration or namespace.
        register("demo")
        self.seed_fails("missing Sites/demo/site.json", "check")
        (site / "_source").mkdir(parents=True)
        for page in ("index", "status"):
            (site / "_source" / f"{page}.md").write_bytes(b"legacy\n")
        linkage = dict(id="demo", owner="demo", source_root="Operations/Demo", wiki_source={"path": "demo/_source"})
        descriptor = site / "site.json"
        self.write_json(descriptor, linkage)
        self.seed("check")
        (sites / "reserved").mkdir()
        self.seed_fails("Sites/reserved already exists", "new", "Reserved")
        register("demo", "ghost")
        self.seed_fails("Sites ghost: registered without its source", "check")
        self.seed_fails("already registered", "new", "Ghost")
        register("demo", "demo")
        self.seed_fails("id demo is registered 2 times", "check")
        register()
        self.seed_fails("id demo is not registered", "check")
        register("demo")
        (site / ".gitattributes").touch()
        self.write_json(descriptor, linkage | {"source_root": "Operations/Wrong"})
        result = self.seed("check", "Demo", code=1)
        self.assertIn("source_root must be 'Operations/Demo'", result.stderr)
        self.assertIn("forbidden component file Sites/demo/.gitattributes", result.stderr)
        registry.unlink()
        self.seed("check")  # A Sites tree without the legacy registry is ignored.

    def test_check_seeded_files_forbidden_files_and_ledger_provenance(self):
        self.demo()
        (self.operation / "README.md").unlink()
        (self.operation / ".gitignore").touch()
        (self.root / "Tmp/proof.log").write_bytes(b"proof\n")
        ledger = self.operation / "PROJECT_STATE.md"
        lines = ledger.read_text("utf-8").splitlines()
        evidence = ("/evidence id=E_SOURCE class=static result=pass "
                    'source="../../Tmp/proof.log;../../tmp/proof.log;docs/missing.md;../../Vaults/Notes/Home.md" '
                    'observed="Observe the cited file"')
        ledger.write_text("\n".join([*lines[:-1], evidence, lines[-1]]) + "\n", "utf-8")
        result = self.seed("check", "Demo", code=1)
        for message in ("missing README.md", "forbidden component file Operations/Demo/.gitignore",
                        "source ../../Tmp/proof.log is scratch space", "source ../../tmp/proof.log is scratch space",
                        "source docs/missing.md does not exist"):
            self.assertIn(message, result.stderr)
        self.assertNotIn("Vaults/Notes", result.stderr)


if __name__ == "__main__":
    unittest.main()
