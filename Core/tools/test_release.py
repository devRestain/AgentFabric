"""Core profile release behavior on disposable copies, with local Git history for compat."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from schema import generate

CORE = Path(__file__).resolve().parents[1]
CATALOG = "contracts/catalog.json"
MANIFEST = "release/manifest.json"


def sha256(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(data).hexdigest()


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        # Core is deliberately not at the top level or one level below it.
        self.core = self.root / "nested space/kit/Core"
        shutil.copytree(CORE, self.core, ignore=shutil.ignore_patterns("__pycache__"))
        self.catalog = json.loads((self.core / CATALOG).read_bytes())
        self.profiles = self.catalog["profiles"]
        self.types = self.catalog["types"]

    def command(self, *args, env=None, code=0):
        result = subprocess.run(args, cwd=self.root, capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result

    def release(self, *args, code=0, path=None):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        if path is not None:
            env["PATH"] = path
        return self.command(sys.executable, str(self.core / "tools/release.py"), *args, env=env, code=code)

    def save(self, catalog=None):
        (self.core / CATALOG).write_text(json.dumps(self.catalog if catalog is None else catalog), "utf-8")

    def manifest(self):
        return json.loads((self.core / MANIFEST).read_bytes())

    def git(self, *args):
        return self.command("git", *args).stdout.strip()

    def commit(self, *paths):
        self.git("add", "--", *(str((self.core / path).relative_to(self.root)) for path in paths))
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def history(self):
        self.git("init", "-q")
        self.git("config", "user.name", "Release Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        return self.commit(CATALOG, MANIFEST)

    def test_verify_rejects_invalid_ownership_and_versions(self):
        cases = (
            (lambda c: c.update(extra={}), "unowned catalog key: /extra"),
            (lambda c: c["profiles"]["kernel"]["owns"].append("/limits/missing"), "does not resolve"),
            (lambda c: c["profiles"]["kernel"]["owns"].append("/limits/max_hop_count"), "owned twice"),
            (lambda c: c["profiles"]["kernel"]["owns"].append("/limits/~2"), "invalid ownership pointer"),
            (lambda c: c["profiles"]["kernel"]["owns"].append("/profiles/kernel"), "meta pointer"),
            (lambda c: c["profiles"]["kernel"]["types"].pop("ErrorRecord"), "type has no profile"),
            (lambda c: c["profiles"]["interop"]["types"].update(ErrorRecord="stable"), "owned twice"),
            (lambda c: c["profiles"]["kernel"].update(version="01.0.0"), "must be MAJOR.MINOR.PATCH"),
            (lambda c: c.update(core_release_version="1.0.0\n"), "must be MAJOR.MINOR.PATCH"),
            (lambda c: c.update(core_release_version="2.0.0"), "major must be 1"),
            (lambda c: c["profiles"]["kernel"].update(status="unknown"), "unknown status"),
            (lambda c: c["profiles"]["kernel"]["types"].update(ErrorRecord="unknown"), "unknown stability"),
        )
        for mutate, expected in cases:
            with self.subTest(expected=expected):
                catalog = json.loads(json.dumps(self.catalog))
                mutate(catalog)
                self.save(catalog)
                self.assertIn(expected, self.release(code=1).stderr)

    def test_schema_metadata_and_pin_patterns(self):
        record = self.types["WorkSpec"]
        fields = {field["name"]: field for field in record["fields"]}
        declared = fields["core_version"]["pattern"]
        for name in ("schema_version", "semantic_version", "semantic_digest"):
            fields[name].pop("pattern")
        schema = json.loads(generate(self.catalog)["schemas/WorkSpec.schema.json"])
        version = self.profiles["work"]["version"]
        self.assertEqual(schema["$id"], f"urn:agentfabric:core:schema:work:WorkSpec:{version}")
        self.assertEqual(schema["x-agentfabric-contract"], {
            "catalog_id": self.catalog["catalog_id"], "owner": record["owner"], "profile": "work",
            "profile_version": version, "stability": "stable", "source_of_truth": CATALOG,
            "unknown_field_policy": record["unknown_fields"], "max_bytes": record["max_bytes"],
        })
        semver = r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?![\s\S])"
        for name, pattern in (("core_version", declared), ("schema_version", semver),
                              ("semantic_version", semver),
                              ("semantic_digest", r"^sha256:[0-9a-f]{64}(?![\s\S])")):
            with self.subTest(name=name):
                field = schema["properties"][name]
                self.assertNotIn("const", field)
                self.assertEqual(field["pattern"], pattern)
                self.assertEqual(field["x-agentfabric-pin"], fields[name]["pin_source"])
                self.assertEqual(field["x-agentfabric-error"], fields[name]["pin_error"])

    def test_manifest_and_profile_digests(self):
        # The escaped list element is interop's; the surrounding list and other keys are kernel's.
        self.catalog["extra"] = {"/~": ["규칙", "foreign", "after"], "/~suffix": True}
        self.profiles["kernel"]["owns"].append("/extra")
        self.profiles["interop"]["owns"].append("/extra/~1~0/1")
        (self.core / MANIFEST).unlink()
        self.save()
        self.release("freeze")
        first = self.manifest()
        self.assertEqual(first["manifest_version"], 2)
        self.assertEqual(set(first), {"manifest_version", "core_release_version", "files", "profiles", "release_digest"})
        paths = {p["path"] for p in first["files"]}
        self.assertEqual(paths, {CATALOG, *generate(self.catalog)})
        versions = {n: p["version"] for n, p in first["profiles"].items()}
        self.assertEqual(first["release_digest"], sha256(dict(core_release_version=first["core_release_version"],
                                                              profiles=versions, files=first["files"])))
        p = self.profiles["interop"]
        owned = {"/extra/~1~0/1": "foreign", "/interop_policy": self.catalog["interop_policy"],
                 "/common_ports/Transport": self.catalog["common_ports"]["Transport"],
                 "/semantic_evaluation_plan": self.catalog["semantic_evaluation_plan"],
                 **{f"/limits/{k}": self.catalog["limits"][k] for k in ("max_ttl_seconds", "max_hop_count")},
                 **{f"/types/{k}": self.types[k] for k in p["types"]}}
        self.assertEqual(first["profiles"]["interop"], dict(version=p["version"], status=p["status"],
                                                            digest=sha256(owned)))
        self.catalog["extra"]["/~"][1] = "changed"
        self.save()
        self.release("bump", "interop", "patch")
        self.release("freeze")
        second = self.manifest()
        self.assertNotEqual(first["profiles"]["interop"]["digest"], second["profiles"]["interop"]["digest"])
        self.assertEqual({k: v for k, v in first["profiles"].items() if k != "interop"},
                         {k: v for k, v in second["profiles"].items() if k != "interop"})
        self.release("bump", "interop", "patch")
        self.release("freeze")
        third = self.manifest()
        self.assertEqual(second["profiles"]["interop"]["digest"], third["profiles"]["interop"]["digest"])
        self.assertNotEqual(second["release_digest"], third["release_digest"])
        self.release()

    def test_freeze_upgrades_v1_and_refuses_digest_change_until_bump(self):
        legacy = self.manifest()
        legacy["manifest_version"] = 1
        legacy.pop("profiles", None)
        manifest = self.core / MANIFEST
        manifest.write_text(json.dumps(legacy), "utf-8")
        self.release("freeze")
        self.assertEqual(self.manifest()["manifest_version"], 2)
        self.release()
        frozen = manifest.read_bytes()
        self.types["ErrorRecord"]["description"] += " Clarified."
        self.save()
        self.release("generate")
        error = self.release("freeze", code=1).stderr
        self.assertIn("profile kernel: digest changed", error)
        self.assertIn("release.py bump kernel", error)
        self.assertEqual(manifest.read_bytes(), frozen)
        self.release("bump", "kernel", "patch")
        self.release("freeze")
        self.assertNotEqual(manifest.read_bytes(), frozen)
        self.release()

    def test_bump_arithmetic_and_scope(self):
        self.profiles["work"]["version"] = "8.9.10"
        self.catalog["core_release_version"] = "1.9.10"
        self.save()
        self.assertIn("unknown profile", self.release("bump", "bogus", "patch", code=1).stderr)
        self.assertIn("invalid choice", self.release("bump", "work", "next", code=2).stderr)
        unchanged = (self.core / "schemas/ErrorRecord.schema.json").read_bytes()
        for level, work, display in (("patch", "8.9.11", "1.9.11"), ("minor", "8.10.0", "1.10.0"),
                                     ("major", "9.0.0", "1.11.0")):
            with self.subTest(level=level):
                self.assertIn("next: release.py freeze", self.release("bump", "work", level).stdout)
                self.profiles["work"]["version"] = work
                self.catalog["core_release_version"] = display
                expected = json.dumps(self.catalog, indent=2, ensure_ascii=False) + "\n"
                self.assertEqual((self.core / CATALOG).read_text("utf-8"), expected)
                schema = json.loads((self.core / "schemas/WorkSpec.schema.json").read_bytes())
                self.assertEqual(schema["x-agentfabric-contract"]["profile_version"], work)
                self.assertEqual((self.core / "schemas/ErrorRecord.schema.json").read_bytes(), unchanged)

    def test_compat_against_last_manifest_commit_or_explicit_base(self):
        base = self.history()
        field = self.types["ResourceReference"]["fields"][0]
        self.types["ResourceReference"]["fields"].append(dict(field, name="optional_extra", requiredness="optional"))
        self.profiles["kernel"]["version"] = "1.1.0"
        self.save()
        later = self.commit(CATALOG)
        result = self.release("compat").stdout
        self.assertIn("kernel 1.0.0 -> 1.1.0: requires minor ok", result)
        self.assertIn("added optional field optional_extra", result)
        self.assertEqual(result, self.release("compat", "--base", base).stdout)
        self.assertIn("kernel 1.1.0 -> 1.1.0: requires none ok", self.release("compat", "--base", later).stdout)
        field["type"] = "integer"
        self.save()
        result = self.release("compat", code=1).stdout
        self.assertIn("kernel 1.0.0 -> 1.1.0: requires major FAIL", result)
        self.assertIn("/types/ResourceReference/fields/0/type: changed type", result)

    def test_compat_stable_rule_levels(self):
        self.history()
        cases = (
            ("patch", "changed description", lambda t: t.update(description="Clarified")),
            ("minor", "relaxed bound", lambda t: t["fields"][0].update(max_length=5000)),
            ("major", "tightened bound", lambda t: t["fields"][0].update(max_length=1)),
            ("major", "removed field", lambda t: t["fields"].pop()),
            ("major", "changed unknown_fields", lambda t: t.update(unknown_fields="allow")),
            ("major", "changed constraints", lambda t: t.update(constraints=[])),
        )
        for level, reason, mutate in cases:
            with self.subTest(reason=reason):
                catalog = json.loads(json.dumps(self.catalog))
                catalog["profiles"]["kernel"]["version"] = {"patch": "1.0.1", "minor": "1.1.0", "major": "2.0.0"}[level]
                mutate(catalog["types"]["ResourceReference"])
                self.save(catalog)
                result = self.release("compat").stdout
                self.assertIn(f"requires {level} ok", next(line for line in result.splitlines()
                                                           if line.startswith("kernel ")))
                self.assertIn(reason, result)

    def test_compat_draft_change_and_decreased_version(self):
        self.profiles["kernel"]["version"] = "1.4.5"
        self.save()
        self.history()
        self.types["FabricIdentity"]["fields"].pop()
        self.profiles["kernel"]["version"] = "1.4.6"
        self.save()
        result = self.release("compat").stdout
        self.assertIn("kernel 1.4.5 -> 1.4.6: requires patch ok", result)
        self.assertIn("/types/FabricIdentity: changed draft type", result)
        self.profiles["kernel"]["version"] = "1.3.99"
        self.save()
        result = self.release("compat", code=1).stdout
        self.assertIn("kernel 1.4.5 -> 1.3.99: requires patch FAIL", result)
        self.assertIn("/profiles/kernel/version: version decreased", result)

    def test_compat_other_values_and_profile_add_remove(self):
        self.history()
        self.catalog["limits"]["max_hop_count"] += 1
        self.profiles["interop"]["version"] = "1.1.0"
        self.profiles["archived"] = self.profiles.pop("sites")
        self.save()
        result = self.release("compat", code=1).stdout
        self.assertIn("interop 1.0.0 -> 1.1.0: requires minor ok", result)
        self.assertIn("/limits/max_hop_count: changed value; review meaning: compat cannot detect semantic change", result)
        self.assertIn("kernel 1.0.0 -> 1.0.0: requires none ok", result)
        self.assertIn("sites 1.0.0 -> -: requires major FAIL", result)
        self.assertIn("archived - -> 1.0.0: requires none ok", result)

    def test_compat_preprofiles_and_missing_git(self):
        self.assertIn("compat requires git", self.release("compat", path=str(self.root), code=1).stderr)
        self.save({"core_release_version": "0.25.0"})
        self.history()
        self.save()
        self.assertIn("base predates profiles (initial profile release)", self.release("compat").stdout)


if __name__ == "__main__":
    unittest.main()
