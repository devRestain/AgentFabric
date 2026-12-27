"""Offline seed CLI checks starting from an unmodified standalone Core copy."""
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import seed

CORE = Path(__file__).resolve().parents[1]
RESOURCE = dict(availability="unknown", classification="internal", logical_id="demo.artifact",
                owner_operation_id="demo", resource_kind="artifact")


def semantic_records(bundle):
    canonical = json.dumps({k: v for k, v in bundle.items() if k != "digest"}, sort_keys=True,
                           separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    digest = "sha256:" + hashlib.sha256(canonical).hexdigest()
    for term in bundle["terms"]:
        yield dict(term_id=term["id"], label=term["id"], namespace=bundle["namespace"],
                   definition=term["definition"], term_kind=term["kind"], relation_ids=term["relations"],
                   package_id=bundle["package_id"], package_version=bundle["version"], package_digest=digest)


class SeedTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", GIT_CEILING_DIRECTORIES=str(self.root.parent))
        self.core = self.root / "Core"
        shutil.copytree(CORE, self.core, ignore=shutil.ignore_patterns("__pycache__"))
        self.operation = self.root / "Operations/Demo"
        self.adoption = self.operation / "config/core-adoption.json"
        self.catalog = json.loads((self.core / "contracts/catalog.json").read_bytes())
        self.versions = {name: data["version"] for name, data in self.catalog["profiles"].items()}
        self.ranges = {name: "^" + version.rsplit(".", 1)[0] for name, version in self.versions.items()}
        self.kernel_only = {"format": 2, "kernel": self.ranges["kernel"], "profiles": {}}

    def version_parts(self, profile):
        return tuple(map(int, self.versions[profile].split(".")))

    def command(self, *args, code=0, path=None):
        env = self.env.copy()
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
        self.assertEqual(json.loads(self.adoption.read_bytes()), self.kernel_only)
        result = self.seed("check", path=self.root)
        profiles = ", ".join(f"{name} {version}" for name, version in self.versions.items())
        self.assertEqual(result.stdout, f"OK: Core {self.catalog['core_release_version']} profiles {profiles} "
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
        self.assertEqual(json.loads(self.adoption.read_bytes()), self.kernel_only | {
            "profiles": {"exops": {"range": self.ranges["exops"], "roles": ["notify"]}}})
        self.seed("check")

    @unittest.skipUnless(shutil.which("make"), "make is required to run the generated Makefile")
    def test_portable_make_check_verifies_release_and_operations(self):
        self.demo()
        check = ("make", "check", f"PYTHON={shlex.quote(sys.executable)}")
        output = self.command(*check).stdout
        self.assertIn("release_digest ", output)
        self.assertIn("conformance of Demo", output)

        (self.operation / "README.md").unlink()
        result = subprocess.run(check, cwd=self.root, env=self.env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Demo: missing README.md", result.stderr)

    def test_init_keeps_existing_paths_and_is_idempotent(self):
        target = self.root
        (target / "States").mkdir()
        (target / "States/.gitkeep").write_bytes(b"custom placeholder")
        (target / "AGENTS.md").write_bytes(b"owner instructions")
        (target / "Makefile").mkdir()  # A directory in a file slot is also kept.
        result = self.seed("init", "Core/..", path=self.root)
        self.assertIn("kept AGENTS.md", result.stdout)
        self.assertIn("kept Makefile", result.stdout)
        self.assertIn("created Operations", result.stdout)
        self.assertIn("created .gitattributes", result.stdout)
        self.assertIn("  git init\n", result.stdout)
        self.assertIn("seed.py new <OperationName>", result.stdout)
        self.assertIn("  make check\n", result.stdout)
        def environment():
            return {name: content for name, content in self.tree(target).items()
                    if name != "Core" and not name.startswith("Core/")}

        before = environment()
        self.assertEqual(before, {"Operations": None, "States": None, "States/.gitkeep": b"custom placeholder",
                                  "Runtimes": None, "Runtimes/.gitkeep": b"", "Tmp": None, "Tmp/.gitkeep": b"",
                                  "Vaults": None, "Vaults/.gitkeep": b"", "AGENTS.md": b"owner instructions",
                                  ".gitignore": (self.core / "templates/root.gitignore.in").read_bytes(),
                                  ".gitattributes": b"* text=auto eol=lf\n", "Makefile": None})
        mtime = (target / ".gitignore").stat().st_mtime_ns
        result = self.seed("init", target)
        self.assertNotIn("created ", result.stdout)
        self.assertEqual({line[5:] for line in result.stdout.splitlines() if line.startswith("kept ")}, before.keys())
        self.assertEqual(environment(), before)
        self.assertEqual((target / ".gitignore").stat().st_mtime_ns, mtime)

    def test_init_refuses_a_different_root_without_creating_it(self):
        target = self.root / "other root"
        result = self.seed("init", target, code=2)
        self.assertIn("must resolve to this Core directory", result.stderr)
        self.assertFalse(target.exists())
        (target / "Core").mkdir(parents=True)
        result = self.seed("init", target, code=2)
        self.assertIn("must resolve to this Core directory", result.stderr)
        self.assertEqual(list(target.iterdir()), [target / "Core"])

    def test_init_refuses_a_file_in_a_directory_slot(self):
        path = self.root / "Operations"
        path.write_bytes(b"keep this")
        result = self.seed("init", code=2)
        self.assertIn("Operations exists but is not a directory", result.stderr)
        self.assertNotIn("kept Operations", result.stdout)
        self.assertEqual(path.read_bytes(), b"keep this")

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
                            OPERATIONS=self.operation.parent), \
             patch.object(seed.release, "CORE", self.core), patch.object(Path, "open", fail_last_write):
            with self.assertRaisesRegex(OSError, "injected write failure"):
                seed.new("Demo", None)
        self.assertEqual(list(self.operation.parent.iterdir()), [])

    def test_verified_catalog_returns_the_checked_object_and_reloads_each_call(self):
        with patch.object(seed.release, "CORE", self.core), \
             patch.object(seed.release, "load_catalog", wraps=seed.release.load_catalog) as load, \
             patch.object(seed.release, "verified", wraps=seed.release.verified) as verify:
            catalog = seed.verified_catalog()
            load.assert_called_once_with()
            verify.assert_called_once_with(catalog)
            self.assertIs(catalog, verify.call_args.args[0])

            self.catalog["catalog_id"] += ".changed"
            self.write_json(self.core / "contracts/catalog.json", self.catalog)
            with self.assertRaisesRegex(ValueError, "manifest mismatch"):
                seed.verified_catalog()
            self.assertEqual(load.call_count, 2)
            self.assertEqual(verify.call_args.args[0], self.catalog)

    def test_new_and_check_verify_the_frozen_release(self):
        self.seed("init")
        path = self.core / "schemas/ResourceReference.schema.json"
        path.write_bytes(path.read_bytes() + b"\n")
        for args in (("new", "Demo"), ("check",)):
            self.seed_fails("manifest mismatch", *args)
        self.assertFalse(self.operation.exists())

    def test_check_rejects_adoption_format_and_role_errors_read_only(self):
        self.demo()
        kernel = self.ranges["kernel"]
        exops = self.ranges["exops"]
        major, minor, _ = self.version_parts("kernel")
        exops_major = self.version_parts("exops")[0]
        previous = self.catalog["profiles"]["kernel"].get("previous_majors", [])
        unsupported_major = 0 if major > 0 and 0 not in previous else major + 1
        wrong_kernel = f"is not satisfied by {self.versions['kernel']}"
        wrong_exops = f"is not satisfied by {self.versions['exops']}"
        for data, message in [
            ([], "keys must be exactly"),
            (self.kernel_only | {"extra": 1}, "keys must be exactly"),
            ({"kernel": kernel, "profiles": {}}, "keys must be exactly"),
            (self.kernel_only | {"format": "2"}, "adoption format must be 2"),
            (self.kernel_only | {"format": 2.0}, "adoption format must be 2"),
            (self.kernel_only | {"profiles": []}, "profiles must be an object"),
            (self.kernel_only | {"kernel": "^01.0"}, "must be ^MAJOR.MINOR"),
            (self.kernel_only | {"kernel": "^1.00"}, "must be ^MAJOR.MINOR"),
            (self.kernel_only | {"kernel": "^1.٠"}, "must be ^MAJOR.MINOR"),
            (self.kernel_only | {"kernel": "^1.0.0"}, "must be ^MAJOR.MINOR"),
            (self.kernel_only | {"kernel": f"^{major}.{minor + 1}"}, wrong_kernel),
            (self.kernel_only | {"kernel": f"^{unsupported_major}.0"}, wrong_kernel),
        ] + [(self.kernel_only | {"profiles": profiles}, message) for profiles, message in (
            ({"kernel": {"range": kernel}}, "only optional"),
            ({"other": {"range": "^1.0"}}, "unknown profile"),
            ({"exops": exops}, "must have range"),
            ({"exops": {"range": exops, "extra": True}}, "optionally roles"),
            ({"exops": {"range": f"^{exops_major + 1}.0"}}, wrong_exops),
            ({"exops": {"range": exops, "roles": "notify"}}, "list of strings"),
            ({"exops": {"range": exops, "roles": ["notify", "notify"]}}, "duplicates"),
            ({"exops": {"range": exops, "roles": ["receiver"]}}, "unknown role"),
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
                self.assertEqual(json.loads(self.adoption.read_bytes()), self.kernel_only)
        shutil.rmtree(self.adoption.parent)
        self.seed("adopt", "Demo", "exops", "--role", "health")
        self.assertEqual(json.loads(self.adoption.read_bytes()), self.kernel_only | {
            "profiles": {"exops": {"range": self.ranges["exops"], "roles": ["health"]}}})
        self.seed("check")

    def test_adopt_ranges_roles_sorting_and_remove(self):
        self.demo()
        self.tool("release", "bump", "exops", "minor")
        self.tool("release", "freeze")
        major, minor, _ = self.version_parts("exops")
        old_exops, new_exops = self.ranges["exops"], f"^{major}.{minor + 1}"
        work = {"work": {"range": self.ranges["work"]}}
        self.seed("adopt", "Demo", "work")
        self.seed("adopt", "Demo", "exops", old_exops, "--role", "notify", "--role", "health")
        expected = self.kernel_only | {
            "profiles": {"exops": {"range": old_exops, "roles": ["notify", "health"]}} | work}
        self.assertEqual(self.adoption.read_text("utf-8"), json.dumps(expected, indent=2) + "\n")
        self.seed("check")  # The current minor is higher than the adopted minimum.
        before = self.adoption.read_bytes()
        for args, message in ((["kernel", "--role", "notify"], "kernel accepts only a range"),
                              (["kernel", "--remove"], "kernel accepts only a range"),
                              (["exops", f"^{major}.{minor + 2}"], f"is not satisfied by {major}.{minor + 1}.0"),
                              (["exops", "--role", "bogus"], "unknown role"),
                              (["exops", "--role", "notify", "--role", "notify"], "duplicates"),
                              (["exops", old_exops, "--remove"], "cannot be combined"),
                              (["other", "--remove"], "unknown profile")):
            with self.subTest(args=args):
                self.seed_fails(message, "adopt", "Demo", *args)
                self.assertEqual(self.adoption.read_bytes(), before)
        self.seed("adopt", "Demo", "exops", "--remove")
        self.assertEqual(json.loads(self.adoption.read_bytes())["profiles"], work)
        before = self.adoption.read_bytes()
        self.seed_fails("profile 'exops' is not declared", "adopt", "Demo", "exops", "--remove")
        self.assertEqual(self.adoption.read_bytes(), before)
        self.seed("adopt", "Demo", "exops")
        self.assertEqual(json.loads(self.adoption.read_bytes())["profiles"]["exops"], {"range": new_exops})
        self.seed("check")

    def test_two_unsatisfied_majors_can_be_adopted_one_at_a_time(self):
        self.demo()
        self.seed("adopt", "Demo", "exops", "--role", "notify")
        self.tool("release", "bump", "kernel", "major")
        self.tool("release", "bump", "exops", "major")
        catalog_path = self.core / "contracts/catalog.json"
        catalog = json.loads(catalog_path.read_bytes())
        # An absent previous_majors is equivalent to an empty list.
        del catalog["profiles"]["kernel"]["previous_majors"]
        catalog["profiles"]["exops"]["previous_majors"] = []
        self.write_json(catalog_path, catalog)
        self.tool("release", "freeze")

        new_majors = {p: self.version_parts(p)[0] + 1 for p in ("kernel", "exops")}
        unsatisfied = {p: f"{p} range {self.ranges[p]!r} is not satisfied by {m}.0.0"
                       for p, m in new_majors.items()}
        result = self.seed("check", "Demo", code=1)
        for message in unsatisfied.values():
            self.assertIn(message, result.stderr)
        result = self.seed("adopt", "Demo", "kernel", f"^{new_majors['kernel']}.0")
        self.assertIn("warning:", result.stderr)
        self.assertIn(unsatisfied["exops"], result.stderr)
        self.assertNotIn("kernel range", result.stderr)
        self.assertEqual(json.loads(self.adoption.read_bytes())["profiles"],
                         {"exops": {"range": self.ranges["exops"], "roles": ["notify"]}})
        self.seed_fails(unsatisfied["exops"], "check", "Demo")
        result = self.seed("adopt", "Demo", "exops", f"^{new_majors['exops']}.0", "--role", "notify")
        self.assertEqual(result.stderr, "")
        self.seed("check", "Demo")

    def test_widened_majors_accept_any_minor_but_print_migration_notices(self):
        self.demo()
        self.tool("release", "bump", "kernel", "major")
        self.tool("release", "bump", "exops", "major")
        catalog_path = self.core / "contracts/catalog.json"
        catalog = json.loads(catalog_path.read_bytes())
        majors = {p: self.version_parts(p)[0] for p in ("kernel", "exops")}
        for profile, major in majors.items():
            catalog["profiles"][profile]["previous_majors"] = [major]
        self.write_json(catalog_path, catalog)
        self.tool("release", "freeze")

        # A previous major satisfies even a minimum above its last minor.
        previous = {p: f"^{m}.{self.version_parts(p)[1] + 99}" for p, m in majors.items()}
        self.seed("adopt", "Demo", "kernel", previous["kernel"])
        self.seed("adopt", "Demo", "exops", previous["exops"], "--role", "notify")
        result = self.seed("check", "Demo")
        for profile, major in majors.items():
            self.assertIn(f"{profile} range {previous[profile]!r} uses a previous major; migrate to ^{major + 1}.0",
                          result.stderr)
        self.assertEqual(result.stderr.count("notice:"), 2)
        too_new = f"^{majors['kernel'] + 1}.1"
        self.seed_fails(f"kernel range {too_new!r} is not satisfied", "adopt", "Demo", "kernel", too_new)
        self.seed_fails("unknown role 'bogus'", "adopt", "Demo", "exops", previous["exops"], "--role", "bogus")

    def test_adopt_warns_for_each_other_invalid_entry_and_preserves_it(self):
        self.demo()
        number = "1.000000000000000001"
        kernel = self.ranges["kernel"]
        self.adoption.write_text(f'{{"format":2,"kernel":"{kernel}","profiles":'
                                 f'{{"work":{number},"bogus":{{"range":"^1.0"}}}}}}', "utf-8")
        result = self.seed("adopt", "Demo", "kernel")
        self.assertEqual(result.stderr.count("warning:"), 2)
        self.assertIn("profile 'work' must have range", result.stderr)
        self.assertIn("unknown profile 'bogus'", result.stderr)
        self.assertIn(f'"work": {number}', self.adoption.read_text("utf-8"))
        self.seed_fails("profile 'work' must have range", "check", "Demo")

    def test_record_check_only_validates_direct_catalog_json_files(self):
        self.demo()
        folder = self.root / "records"
        folder.mkdir()
        self.assertIn("0 records", self.seed("check", "--records", "records").stdout)
        (folder / "nested").mkdir()
        self.write_json(folder / "nested/ResourceReference.json", {})
        self.write_json(folder / "ResourceReference.example.json", RESOURCE)
        self.write_json(folder / "ResourceReference.json", RESOURCE)
        self.assertIn("validated 2 records", self.seed("check", "--records", "records").stdout)
        self.write_json(folder / "Unknown.json", RESOURCE)
        self.write_json(folder / "ResourceReference.txt", RESOURCE)
        result = self.seed("check", "--records", "records", code=1)
        for name in ("Unknown.json", "ResourceReference.txt"):
            self.assertIn(f"records/{name}: expected a catalog record", result.stderr)
        self.assertIn("OK records/ResourceReference.example.json", result.stdout)
        self.assertIn("validated 2 records", result.stdout)

    def test_every_core_bundle_term_validates(self):
        bundle = json.loads((self.core / "ontology/common.generated.json").read_bytes())
        files = []
        for record in semantic_records(bundle):
            path = self.root / f"{record['term_id']}.json"
            self.write_json(path, record)
            files.append(path.name)
        result = self.seed("validate", "SemanticTerm", *files)
        self.assertEqual(result.stdout.splitlines(), [f"OK {name}" for name in files])

    def test_semantic_term_checks_local_bundle_membership_and_pins(self):
        self.demo()
        folder = self.root / "records"
        folder.mkdir()
        catalog_path = self.core / "contracts/catalog.json"
        catalog = json.loads(catalog_path.read_bytes())
        bundle = catalog["semantic_bundle"]
        record = next(record for record in semantic_records(bundle) if record["relation_ids"])
        good = "records/SemanticTerm.good.json"
        self.write_json(self.root / good, record)
        self.seed("validate", "SemanticTerm", good)
        self.assertIn("validated 1 record\n", self.seed("check", "Demo", "--records", "records").stdout)
        wrong_digest = "sha256:" + "0" * 64
        bad_fields = dict(term_id="agentfabric.core.invented_authority", definition="Changed definition",
                          term_kind="policy" if record["term_kind"] != "policy" else "identity", relation_ids=[],
                          package_id="demo.terms", package_version="9.9.9", package_digest=wrong_digest)
        files = []
        for field, value in bad_fields.items():
            name = f"records/SemanticTerm.{field}.json"
            self.write_json(self.root / name, record | {field: value})
            files.append(name)
        for args in (("validate", "SemanticTerm", *files), ("check", "Demo", "--records", "records")):
            result = self.seed(*args, code=1)
            for field, name in zip(bad_fields, files):
                self.assertIn(f"{name}: /{field}:", result.stderr)
        self.assertIn("validated 1 record\n", result.stdout)

        # Pin digests exclude any digest field, and non-Core terms need only local shape validation.
        bundle["digest"] = wrong_digest
        self.write_json(catalog_path, catalog)
        external = "records/SemanticTerm.external.json"
        self.write_json(self.root / external, record | bad_fields | {"namespace": "demo", "term_id": "demo.term"})
        self.seed("validate", "SemanticTerm", good, external)

    def test_sites_are_outside_seeding_and_conformance(self):
        self.seed("init")
        sites = self.root / "Sites"
        page = sites / "demo" / "index.html"
        page.parent.mkdir(parents=True)
        page.write_text("<!doctype html>\n<title>Demo</title>\n", encoding="utf-8")
        before = self.tree(sites)
        self.seed("new", "Demo")
        self.seed("check")
        self.assertEqual(self.tree(sites), before)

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
