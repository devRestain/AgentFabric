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
from unittest.mock import patch

import release
from release import assertions, schema_changes, value_changes
from schema import generate, schema_paths, value_at

CORE = Path(__file__).resolve().parents[1]
CATALOG = "contracts/catalog.json"
MANIFEST = "release/manifest.json"


def sha256(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(data).hexdigest()


def next_minor(version):
    major, minor, _ = version.split(".")
    return f"{major}.{int(minor) + 1}.0"


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        # Core is deliberately not at the top level or one level below it.
        self.core = self.root / "nested space/kit/Core"
        shutil.copytree(CORE, self.core, ignore=shutil.ignore_patterns("__pycache__"))
        self.catalog = json.loads((self.core / CATALOG).read_bytes())
        self.profiles = self.catalog["profiles"]
        self.types = self.catalog["types"]

    def command(self, *args, env=None, code=0):
        # A temporary copy inside a checkout must see only its own Git history.
        env = dict(os.environ if env is None else env, GIT_CEILING_DIRECTORIES=str(self.root.parent))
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
        self.git("init", "-q", "--initial-branch=fixture")
        self.git("config", "user.name", "Release Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        catalog = json.loads((self.core / CATALOG).read_bytes())
        schemas = ()
        if "profiles" in catalog:
            self.release("generate")
            schemas = schema_paths(catalog).values()
        return self.commit(CATALOG, MANIFEST, *schemas)

    def test_verify_rejects_invalid_ownership_and_versions(self):
        kernel_major = int(self.profiles["kernel"]["version"].split(".")[0])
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
            (lambda c: c["profiles"]["kernel"].update(previous_majors=[True]), "previous_majors must list"),
            (lambda c: c["profiles"]["kernel"].update(previous_majors=[kernel_major]), "previous_majors must list"),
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

    def test_owned_content_cuts_nested_claims_and_shares_intact_subtrees(self):
        intact = {"items": [1, 2]}
        catalog = {"profiles": {"kernel": {}, "interop": {}},
                   "rules": {"items": [intact, "foreign", {"meta": True, "keep": 3}]}}
        claims = {("rules",): "kernel", ("rules", "items", "1"): "interop",
                  ("rules", "items", "2", "meta"): None}
        for compat in (False, True):
            owned = release.owned_content(catalog, claims, for_compat=compat)
            self.assertEqual(owned, {"kernel": {("rules",): {"items": [intact, {"keep": 3}]}},
                                     "interop": {("rules", "items", "1"): "foreign"}})
            self.assertIs(owned["kernel"][("rules",)]["items"][0], intact)

    def test_compat_projects_types_separately_from_same_owner_ancestors(self):
        record = {"fields": ["id"]}
        catalog = {"profiles": {"kernel": {}}, "types": {"Entry": record}}
        claims = {("types",): "kernel", ("types", "Entry"): "kernel", ("types", "Entry", "fields"): "kernel"}
        owned = release.owned_content(catalog, claims)
        self.assertEqual(owned["kernel"][("types",)], {"Entry": record})
        compat = release.owned_content(catalog, claims, for_compat=True)
        self.assertEqual(compat["kernel"], {("types",): {}, ("types", "Entry"): record})
        root = release.owned_content(catalog, {(): "kernel"}, for_compat=True)
        self.assertEqual(root["kernel"][()]["types"], {})

    def test_manifest_and_profile_digests(self):
        # The escaped list element is interop's; the surrounding list and other keys are kernel's.
        self.catalog["extra"] = {"/~": ["규칙", "foreign", "after"], "/~suffix": True}
        self.profiles["kernel"]["owns"].append("/extra")
        self.profiles["interop"]["owns"].append("/extra/~1~0/1")
        (self.core / MANIFEST).unlink()
        self.save()
        self.release("generate")
        self.assertIn("compat skipped: Core is outside a git work tree", self.release("freeze").stdout)
        first = self.manifest()
        self.assertEqual(first["manifest_version"], 2)
        self.assertEqual(set(first), {"manifest_version", "core_release_version", "files", "profiles", "release_digest"})
        paths = {p["path"] for p in first["files"]}
        self.assertEqual(paths, {CATALOG, *generate(self.catalog)})
        versions = {n: p["version"] for n, p in first["profiles"].items()}
        self.assertEqual(first["release_digest"], sha256(dict(core_release_version=first["core_release_version"],
                                                              profiles=versions, files=first["files"])))
        p = self.profiles["interop"]
        owned = {ptr: value_at(self.catalog, tuple(k.replace("~1", "/").replace("~0", "~")
                                                  for k in ptr[1:].split("/"))) for ptr in p["owns"]}
        owned.update({f"/types/{k}": self.types[k] for k in p["types"]})
        metadata = {k: p[k] for k in ("status", "roles", "owns", "types", "previous_majors")}
        schemas = {k: hashlib.sha256((self.core / f"schemas/{k}.schema.json").read_bytes()).hexdigest()
                   for k in p["types"]}
        self.assertEqual(first["profiles"]["interop"], dict(version=p["version"], status=p["status"],
                        digest=sha256(dict(owned=owned, metadata=metadata, schemas=schemas))))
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
        # Version is excluded from metadata but appears in these exact schema bytes.
        self.assertNotEqual(second["profiles"]["interop"]["digest"], third["profiles"]["interop"]["digest"])
        self.assertNotEqual(second["release_digest"], third["release_digest"])
        self.release()

    def test_freeze_in_unborn_repository(self):
        self.git("init", "-q")
        (self.core / MANIFEST).unlink()
        self.assertIn("compat skipped: git repository has no commits", self.release("freeze").stdout)
        self.release()
        self.release("freeze", "--base", "HEAD", code=1)
        self.git("-c", "user.name=Release Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "no manifest")
        self.assertIn("provide --base", self.release("freeze", code=1).stderr)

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
        self.profiles["work"].update(version="8.9.10", previous_majors=[7])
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
                if level == "major":
                    self.profiles["work"]["previous_majors"] = [7, 8]
                expected = json.dumps(self.catalog, indent=2, ensure_ascii=False) + "\n"
                self.assertEqual((self.core / CATALOG).read_text("utf-8"), expected)
                schema = json.loads((self.core / "schemas/WorkSpec.schema.json").read_bytes())
                self.assertEqual(schema["x-agentfabric-contract"]["profile_version"], work)
                self.assertEqual((self.core / "schemas/ErrorRecord.schema.json").read_bytes(), unchanged)

    def test_compat_against_last_manifest_commit_or_explicit_base(self):
        base = self.history()
        field = self.types["ResourceReference"]["fields"][0]
        self.types["ResourceReference"]["fields"].append(dict(field, name="optional_extra", requiredness="optional"))
        before = self.profiles["kernel"]["version"]
        after = next_minor(before)
        self.profiles["kernel"]["version"] = after
        self.save()
        self.release("generate")
        later = self.commit(CATALOG, *schema_paths(self.catalog).values())
        result = self.release("compat").stdout
        self.assertIn(f"kernel {before} -> {after}: requires minor ok", result)
        self.assertIn("added optional field optional_extra", result)
        self.assertEqual([line for line in result.splitlines()
                          if "/schemas/ResourceReference/properties/optional_extra" in line],
                         ["  /schemas/ResourceReference/properties/optional_extra: added property"])
        self.assertEqual(result, self.release("compat", "--base", base).stdout)
        self.assertIn(f"kernel {after} -> {after}: requires none ok", self.release("compat", "--base", later).stdout)
        field["type"] = "integer"
        self.save()
        result = self.release("compat", code=1).stdout
        self.assertIn(f"kernel {before} -> {after}: requires major FAIL", result)
        self.assertIn("/types/ResourceReference/fields/0/type: changed type", result)

    def test_frozen_schemas_read_exact_historical_bytes_in_one_batch(self):
        base = self.history()
        paths = schema_paths(self.catalog)
        expected = {name: (self.core / path).read_bytes() for name, path in paths.items()}
        (self.core / paths["WorkSpec"]).write_bytes(b"local edit")
        with patch.object(release, "CORE", self.core), patch.object(release, "git", wraps=release.git) as git:
            self.assertEqual(release.frozen_schemas(self.root, base, paths), expected)
            self.assertEqual(git.call_count, 1)

    def test_compat_rejects_missing_historical_schema_even_if_present_locally(self):
        self.history()
        path = schema_paths(self.catalog)["WorkSpec"]
        schema = self.core / path
        saved = schema.read_bytes()
        schema.unlink()
        broken = self.commit(path)
        schema.write_bytes(saved)
        for action in ("compat", "freeze"):
            with self.subTest(action=action):
                self.assertIn(path, self.release(action, "--base", broken, code=1).stderr)

    def test_compat_with_a_newline_in_the_core_parent(self):
        nested = self.root / "경로\nfolder"
        nested.mkdir()
        self.core = self.core.rename(nested / "Core")
        base = self.history()
        self.assertIn("requires none ok", self.release("compat", "--base", base).stdout)

    def test_frozen_schemas_reject_invalid_batch_responses(self):
        paths = {"WorkSpec": "schemas/WorkSpec.schema.json"}
        for reply in (b"", b"abcd tree 0\n\n", b"abcd blob 8\n{}\n", b"abcd blob 2\n{}", b"abcd blob 2\n{}\nextra"):
            with self.subTest(reply=reply), patch.object(release, "git", return_value=reply):
                with self.assertRaisesRegex(ValueError, "compat:"):
                    release.frozen_schemas(CORE.parent, "HEAD", paths)

    def test_compat_stable_rule_levels(self):
        self.history()
        version = self.profiles["kernel"]["version"]
        major, minor, patch = map(int, version.split("."))
        bumped = {"patch": f"{major}.{minor}.{patch + 1}",
                  "minor": next_minor(version), "major": f"{major + 1}.0.0"}
        cases = (
            ("patch", "changed description", lambda t: t.update(description="Clarified")),
            ("minor", "relaxed bound", lambda t: t["fields"][0].update(max_length=5000)),
            ("major", "tightened bound", lambda t: t["fields"][0].update(max_length=1)),
            ("major", "removed field", lambda t: t["fields"].pop()),
            ("minor", "changed unknown_fields", lambda t: t.update(unknown_fields="allow")),
            ("major", "changed constraints", lambda t: t.update(constraints=[])),
            ("major", "removed enum value", lambda t: t["fields"][1]["enum"].pop()),
            ("major", "added required field", lambda t: t["fields"].append(dict(t["fields"][0], name="required_extra"))),
            ("major", "changed requiredness", lambda t: t["fields"][3].update(requiredness="required")),
            ("major", "changed format", lambda t: t["fields"][0].update(format="date-time")),
        )
        for level, reason, mutate in cases:
            with self.subTest(reason=reason):
                catalog = json.loads(json.dumps(self.catalog))
                catalog["profiles"]["kernel"]["version"] = bumped[level]
                mutate(catalog["types"]["ResourceReference"])
                self.save(catalog)
                result = self.release("compat").stdout
                self.assertIn(f"requires {level} ok", next(line for line in result.splitlines()
                                                           if line.startswith("kernel ")))
                self.assertIn(reason, result)

    def test_compat_draft_change_and_decreased_version(self):
        self.profiles["kernel"].update(version="1.4.5", previous_majors=[])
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

    def test_compat_metadata_and_sections(self):
        self.profiles["work"].update(version="2.0.0", previous_majors=[1])
        self.save()
        self.history()
        cases = (
            ("exops", "major", "/roles: removed notify", lambda c: c["profiles"]["exops"]["roles"].remove("notify")),
            ("exops", "minor", "/roles: added extra", lambda c: c["profiles"]["exops"]["roles"].append("extra")),
            ("exops", "major", "status optional -> legacy", lambda c: c["profiles"]["exops"].update(status="legacy")),
            ("kernel", "major", "status required -> optional", lambda c: c["profiles"]["kernel"].update(status="optional")),
            ("kernel", "major", "stability stable -> draft",
             lambda c: c["profiles"]["kernel"]["types"].update(ErrorRecord="draft")),
            ("kernel", "minor", "stability draft -> stable",
             lambda c: c["profiles"]["kernel"]["types"].update(FabricIdentity="stable")),
            ("kernel", "major", "removed stable type",
             lambda c: (c["types"].pop("ErrorRecord"), c["profiles"]["kernel"]["types"].pop("ErrorRecord"))),
            ("kernel", "minor", "/limits/extra: added key; review meaning", lambda c: c["limits"].update(extra=42)),
            ("kernel", "major", "/limits/max_payload_bytes: decreased limit",
             lambda c: c["limits"].update(max_payload_bytes=1)),
            ("kernel", "major", "/limits/max_payload_bytes: removed key", lambda c: c["limits"].pop("max_payload_bytes")),
            ("interop", "major", "/digest_policy/effective_request_fields: changed digest field list",
             lambda c: c["digest_policy"]["effective_request_fields"].remove("hop_count")),
            ("interop", "major", "/digest_policy/effective_request_fields: changed digest field list",
             lambda c: c["digest_policy"]["effective_request_fields"].append("extra")),
            ("interop", "major", "/digest_policy/idempotency_scope_fields: changed digest field list",
             lambda c: c["digest_policy"]["idempotency_scope_fields"].reverse()),
            ("interop", "minor", "/limits/max_hop_count: changed value; review meaning",
             lambda c: c["limits"].update(max_hop_count=42)),
            ("work", "minor", "/previous_majors: added 0", lambda c: c["profiles"]["work"]["previous_majors"].append(0)),
            ("work", "minor", "/previous_majors: removed 1", lambda c: c["profiles"]["work"]["previous_majors"].remove(1)),
        )
        for profile, level, reason, mutate in cases:
            with self.subTest(reason=reason):
                catalog = json.loads(json.dumps(self.catalog))
                mutate(catalog)
                self.save(catalog)
                result = self.release("compat", code=1).stdout
                self.assertIn(f"requires {level} FAIL", next(line for line in result.splitlines()
                                                             if line.startswith(profile + " ")))
                self.assertIn(reason, result)

    def test_compat_editing_catalog_list_entries_requires_minor(self):
        self.history()
        before = self.profiles["kernel"]["version"]
        after = next_minor(before)
        cases = (
            ("/semantic_bundle/terms/0/definition: changed value; review meaning",
             lambda c: c["semantic_bundle"]["terms"][0].update(
                 definition=self.catalog["semantic_bundle"]["terms"][0]["definition"] + ".")),
            ("/semantic_bundle/terms/0/relations/1: added list item",
             lambda c: c["semantic_bundle"]["terms"][0]["relations"].append("ownedBy")),
            ("/capsule_functions/0/contracts/3: added list item",
             lambda c: c["capsule_functions"][0]["contracts"].append("ErrorRecord")),
            ("/capsule_lifecycle_operations/0/extra: added key",
             lambda c: c["capsule_lifecycle_operations"][0].update(extra=True)),
        )
        for reason, mutate in cases:
            with self.subTest(reason=reason):
                catalog = json.loads(json.dumps(self.catalog))
                mutate(catalog)
                catalog["profiles"]["kernel"]["version"] = after
                self.save(catalog)
                result = self.release("compat").stdout
                self.assertIn(f"kernel {before} -> {after}: requires minor ok", result)
                self.assertIn(reason, result)

    def test_list_matching_prefers_id_then_name_and_keeps_multiplicity(self):
        cases = (
            ([{"id": "a", "name": "old"}], [{"id": "a", "name": "new"}], [("minor", (0, "name"))]),
            ([{"name": "same", "v": 1}], [{"name": "same", "v": 2}], [("minor", (0, "v"))]),
            ([{"id": "old", "name": "same"}], [{"id": "new", "name": "same"}],
             [("minor", (0,)), ("major", (0,))]),
            ([{"id": "a", "v": 1}], [{"id": "a"}, {"id": "a", "v": 1}], [("minor", (0,))]),
            (["a", "b", "a"], ["b", "a", "c"], [("minor", (2,)), ("major", (2,))]),
        )
        for old, new, expected in cases:
            with self.subTest(old=old, new=new):
                changes = []
                value_changes((), old, new, lambda level, path, _rule: changes.append((level, path)))
                self.assertEqual(changes, expected)

    def test_compat_legacy_removal_requires_no_capsule_or_adoption_requirements(self):
        self.profiles["retiring"] = dict(version="1.0.0", status="legacy", summary="Fixture",
                                         previous_majors=[], roles=[], owns=["/retiring"], types={})
        self.catalog["retiring"] = {"policy": "fixture"}
        self.save()
        base = self.history()
        self.catalog["capsule_functions"][0]["required_by"].append("retiring")
        self.save()
        self.release("generate")
        capsule = self.commit(CATALOG, *schema_paths(self.catalog).values())
        self.catalog["capsule_functions"][0]["required_by"].remove("retiring")
        self.catalog["profile_policy"]["adoption"]["required_profiles"].append("retiring")
        self.save()
        adoption = self.commit(CATALOG)
        self.catalog["profile_policy"]["adoption"]["required_profiles"].remove("retiring")
        self.profiles["retiring"]["status"] = "optional"
        self.save()
        optional = self.commit(CATALOG)
        del self.profiles["retiring"], self.catalog["retiring"]
        self.save()
        result = self.release("compat", "--base", base).stdout
        self.assertIn("retiring 1.0.0 -> -: requires none ok", result)
        for revision in (capsule, adoption, optional):
            with self.subTest(revision=revision):
                result = self.release("compat", "--base", revision, code=1).stdout
                self.assertIn("retiring 1.0.0 -> -: requires major FAIL", result)

    def test_major_bump_widens_and_narrow_bumps_minor(self):
        self.history()
        profile = self.profiles["work"]
        before = profile["version"]
        previous = profile.get("previous_majors", [])
        major = int(before.split(".")[0])
        widened = f"{major + 1}.0.0"
        self.assertIn(f"added major {major} to previous_majors", self.release("bump", "work", "major").stdout)
        self.assertIn(f"work {before} -> {widened}: requires minor ok", self.release("freeze").stdout)
        base = self.commit(CATALOG, MANIFEST, *schema_paths(self.catalog).values())
        absent = 0 if major > 0 and 0 not in previous else major + 1
        error = self.release("narrow", "work", str(absent), code=1).stderr
        self.assertIn(f"major {absent} is not in previous_majors", error)
        self.assertIn(f"removed major {major} from previous_majors", self.release("narrow", "work", str(major)).stdout)
        result = self.release("freeze", "--base", base).stdout
        self.assertIn(f"work {widened} -> {next_minor(widened)}: requires minor ok", result)
        work = json.loads((self.core / CATALOG).read_bytes())["profiles"]["work"]
        self.assertEqual(work["previous_majors"], previous)

    def test_narrow_blocks_operations_still_declaring_the_retiring_major(self):
        majors = {p: int(self.profiles[p]["version"].split(".")[0]) for p in ("kernel", "exops")}
        for profile in majors:
            self.release("bump", profile, "major")
        kernel_major, exops_major = majors["kernel"], majors["exops"]
        new_kernel, new_exops = f"^{kernel_major + 1}.0", f"^{exops_major + 1}.0"
        declarations = (("Alpha", f"^{kernel_major}.99", f"^{exops_major}.2"),
                        ("Beta", new_kernel, f"^{exops_major}.0"), ("Gamma", new_kernel, new_exops))
        for operation, kernel, optional in declarations:
            path = self.core.parent / "Operations" / operation / "config/core-adoption.json"
            path.parent.mkdir(parents=True)
            data = {"format": 2, "kernel": kernel, "profiles": {"exops": {"range": optional}}}
            path.write_text(json.dumps(data), "utf-8")
        before = (self.core / CATALOG).read_bytes()
        for profile, names in (("kernel", "Alpha"), ("exops", "Alpha, Beta")):
            with self.subTest(profile=profile):
                major = majors[profile]
                error = self.release("narrow", profile, str(major), code=1).stderr
                self.assertIn(f"profile {profile}: major {major} is still declared by Operations: {names}\n", error)
                self.assertEqual((self.core / CATALOG).read_bytes(), before)
        for operation in ("Alpha", "Beta"):
            (self.core.parent / "Operations" / operation / "config/core-adoption.json").write_text(
                json.dumps({"format": 2, "kernel": new_kernel, "profiles": {}}), "utf-8")
        for profile, major in majors.items():
            self.release("narrow", profile, str(major))

    def test_main_base_preference_and_freeze_refusal(self):
        stable = self.history()
        before = self.profiles["kernel"]["version"]
        after = next_minor(before)
        breaking = f"kernel {before} -> {after}: requires major FAIL"
        compatible = f"kernel {after} -> {after}: requires none ok"
        self.types["ResourceReference"]["fields"].pop()
        self.save()
        self.release("bump", "kernel", "minor")
        changed = (self.core / MANIFEST).read_bytes()
        refused = self.release("freeze", code=1)
        self.assertIn(breaking, refused.stdout)
        self.assertIn("freeze refused", refused.stderr)
        self.assertEqual((self.core / MANIFEST).read_bytes(), changed)

        # Simulate a task freeze already present in history. It must not mask the break.
        nonfreeze = self.commit(CATALOG, *schema_paths(self.catalog).values())
        (self.core / MANIFEST).write_bytes(changed + b"\n")
        task = self.commit(MANIFEST)
        self.assertIn(compatible, self.release("compat").stdout)
        self.git("update-ref", "refs/heads/main", nonfreeze)
        self.assertIn(breaking, self.release("compat", code=1).stdout)
        self.git("update-ref", "refs/heads/main", task)
        self.git("update-ref", "refs/remotes/origin/main", stable)
        self.assertIn(breaking, self.release("compat", code=1).stdout)
        self.assertIn(compatible, self.release("compat", "--base", task).stdout)
        self.release("freeze", code=1)

    def test_inlined_kernel_change_requires_embedding_profile_bumps(self):
        self.history()
        fields = self.types["ArtifactReference"]["fields"]
        fields.append(dict(fields[0], name="required_extra"))
        self.save()
        self.release("bump", "kernel", "major")
        result = self.release("freeze", code=1).stdout
        for profile in ("work", "experience"):
            version = self.profiles[profile]["version"]
            self.assertIn(f"{profile} {version} -> {version}: requires major FAIL", result)
        self.assertIn("/schemas/RunEvaluation/properties/evidence_references/items/required: added required property", result)
        for profile in ("work", "experience"):
            self.release("bump", profile, "major")
        self.release("freeze")
        self.release()

    def test_generator_only_change_compares_against_frozen_schemas(self):
        self.history()
        script = self.core / "tools/schema.py"
        source = script.read_text("utf-8")
        marker = '        record = types[field["record_type"]]'
        script.write_text(source.replace(marker, '        if kind == "integer":\n'
                                         '            schema["maximum"] = 500\n' + marker), "utf-8")
        # No catalog edit or regenerate is needed for compat to see the change.
        result = self.release("compat", code=1).stdout
        version = self.profiles["work"]["version"]
        self.assertIn(f"work {version} -> {version}: requires major FAIL", result)
        self.assertIn("/schemas/RunEvaluation/properties/criteria_revision/maximum: tightened bound", result)
        self.release("generate")
        self.release("freeze", code=1)

    def test_schema_assertion_levels(self):
        cases = (
            ({"required": []}, {"required": ["a"]}, "major"),
            ({"properties": {"a": {}}}, {"properties": {}}, "major"),
            ({}, {"pattern": "^a"}, "major"),
            ({"pattern": "^a"}, {"pattern": "^b"}, "major"),
            ({}, {"format": "date-time"}, "major"),
            ({"uniqueItems": False}, {"uniqueItems": True}, "major"),
            ({"items": {"minimum": 1}}, {"items": {"minimum": 2}}, "major"),
            ({"maxLength": 4}, {"maxLength": 8}, "minor"),
            ({"enum": ["a", "b"]}, {"enum": ["a"]}, "major"),
            ({"enum": ["a"]}, {"enum": ["a", "b"]}, "minor"),
            ({"const": 1}, {"const": 2}, "major"),
            ({"allOf": []}, {"allOf": [{"type": "integer"}]}, "major"),
            ({"if": {"const": 1}, "then": False}, {"if": {"const": 2}, "then": False}, "major"),
            ({"if": {"const": 1}, "then": True}, {"if": {"const": 1}, "then": False}, "major"),
            ({}, {"additionalProperties": False}, "major"),
            ({"additionalProperties": False}, {"additionalProperties": True}, "minor"),
            ({"additionalProperties": False}, {"properties": {"a": {"const": 1}}, "additionalProperties": False}, "minor"),
            ({}, {"properties": {"a": {"const": 1}}}, "major"),
        )
        for before, after, expected in cases:
            with self.subTest(before=before, after=after):
                levels = []
                schema_changes((), assertions("schema", before), assertions("schema", after),
                               lambda level, path, reason: levels.append(level))
                self.assertEqual(max(levels, key=("patch", "minor", "major").index), expected)

    def test_generated_annotation_only_and_bytes_only_need_patch(self):
        self.history()
        version = self.profiles["work"]["version"]
        script = self.core / "tools/schema.py"
        source = script.read_text("utf-8")
        for title, changed in (("annotation", source.replace('"title": name,', '"title": name + " (Core)",')),
                               ("formatting", source.replace("indent=2", "indent=4"))):
            with self.subTest(change=title):
                script.write_text(changed, "utf-8")
                result = self.release("compat", code=1).stdout
                self.assertIn(f"work {version} -> {version}: requires patch FAIL", result)

    def test_compat_preprofiles_and_missing_git(self):
        self.assertIn("compat requires git", self.release("compat", path=str(self.root), code=1).stderr)
        self.save({"core_release_version": "0.25.0"})
        self.history()
        self.save()
        self.assertIn("base predates profiles (initial profile release)", self.release("compat").stdout)


if __name__ == "__main__":
    unittest.main()
