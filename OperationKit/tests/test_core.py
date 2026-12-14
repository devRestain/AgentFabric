"""Exercise adopted Core access against a synthetic, independently frozen release."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from operationkit.core import AdoptionError, core_digest, core_id, load_adopted_core, prefixed, semver


def checksum(data):
    return hashlib.sha256(data).hexdigest()


def pin(value):
    body = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + checksum(body)


class AdoptedCoreTest(unittest.TestCase):
    def setUp(self):
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.core = scratch / "Core"
        self.adoption_path = scratch / "Example" / "config" / "core-adoption.json"
        self.manifest_path = self.core / "release/manifest.json"
        self.catalog_path = self.core / "contracts/catalog.json"
        self.schema_path = self.core / "schemas/WorkSpec.schema.json"
        self.bundle = {"version": "1.1.0", "terms": ["예시"]}
        self.catalog = {
            "core_release_version": "1.4.2",
            "profiles": {
                "kernel": {"version": "1.10.0", "status": "required"},
                "work": {"version": "2.1.3", "status": "optional", "previous_majors": [1], "roles": ["manager"]},
                "legacy": {"version": "1.0.0", "status": "legacy"},
            },
            "limits": {"max_graph_nodes": 64},
            "semantic_bundle": self.bundle,
        }
        self.schema = {"title": "WorkSpec", "type": "object"}
        self.adoption = {"format": 2, "kernel": "^1.9", "profiles": {"work": {"range": "^2.1", "roles": ["manager"]}}}
        self.write_json(self.schema_path, self.schema)
        self.freeze()
        self.write_json(self.adoption_path, self.adoption)

    @staticmethod
    def write_json(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def freeze(self):
        self.write_json(self.catalog_path, self.catalog)
        files = [
            {"path": path.relative_to(self.core).as_posix(), "sha256": checksum(path.read_bytes())}
            for path in (self.catalog_path, self.schema_path)
        ]
        self.manifest = {"manifest_version": 2, "core_release_version": self.catalog["core_release_version"],
                         "files": files, "profiles": self.catalog["profiles"]}
        self.write_manifest()

    def write_manifest(self):
        body = {"core_release_version": self.manifest["core_release_version"], "files": self.manifest["files"],
                "profiles": {name: record["version"] for name, record in self.manifest["profiles"].items()}}
        self.manifest["release_digest"] = pin(body)
        self.write_json(self.manifest_path, self.manifest)

    def load(self):
        return load_adopted_core(self.core, self.adoption_path)

    def test_live_pins_schema_and_limits(self):
        adopted = self.load()
        expected = {"core_version": "1.4.2", "core_digest": self.manifest["release_digest"],
                    "semantic_version": "1.1.0", "semantic_digest": pin(self.bundle)}
        self.assertEqual(adopted.pins("work"), {**expected, "schema_version": "2.1.3"})
        self.assertEqual(adopted.pins("kernel"), {**expected, "schema_version": "1.10.0"})
        self.assertEqual(adopted.profile_version("work"), "2.1.3")
        self.assertEqual(adopted.schema("WorkSpec"), self.schema)
        self.assertEqual(adopted.limits, self.catalog["limits"])
        adopted.limits["max_graph_nodes"] = 1
        self.assertEqual(adopted.limits["max_graph_nodes"], 64)
        with self.assertRaisesRegex(AdoptionError, "not adopted"):
            adopted.pins("legacy")

    def test_previous_major_accepts_any_minor_but_pins_live_version(self):
        self.adoption["profiles"]["work"]["range"] = "^1.999"
        self.write_json(self.adoption_path, self.adoption)
        adopted = self.load()
        self.assertEqual(adopted.pins("work")["schema_version"], "2.1.3")
        for version in ("1.0.0", "2.999.0"):
            self.assertTrue(adopted.supports_major("work", version))
        for version in ("0.1.0", "3.0.0", "1.0", "01.0.0", None):
            self.assertFalse(adopted.supports_major("work", version))
        self.catalog["profiles"]["work"]["previous_majors"] = []
        self.freeze()
        with self.assertRaisesRegex(AdoptionError, "not satisfied"):
            self.load()

    def test_rejects_incompatible_or_malformed_ranges(self):
        for profile, wanted, diagnostic in (
            ("kernel", "^1.11", "not satisfied"), ("work", "^2.2", "not satisfied"),
            ("work", "^0.9", "not satisfied"), ("work", "^3.0", "not satisfied"),
            ("work", "^02.1", "without leading zeros"), ("work", "^2.1.3", "must be"),
            ("work", 2, "must be"),
        ):
            with self.subTest(profile=profile, wanted=wanted):
                data = {"format": 2, "kernel": "^1.9", "profiles": {"work": {"range": "^2.1"}}}
                if profile == "kernel":
                    data["kernel"] = wanted
                else:
                    data["profiles"]["work"]["range"] = wanted
                self.write_json(self.adoption_path, data)
                with self.assertRaisesRegex(AdoptionError, diagnostic):
                    self.load()

    def test_rejects_legacy_format_with_core_migration_message(self):
        for data in ({"format": 1}, {"core_release_version": "1.0.0"}):
            with self.subTest(data=data):
                self.write_json(self.adoption_path, data)
                with self.assertRaises(AdoptionError) as caught:
                    self.load()
                self.assertEqual(str(caught.exception), "adoption format 1 is retired; run: "
                                 "python3 Core/tools/seed.py adopt Example kernel")

    def test_rejects_invalid_entries_and_roles(self):
        for name, entry, diagnostic in (
            ("kernel", {"range": "^1.0"}, "not an optional Core profile"),
            ("legacy", {"range": "^1.0"}, "not an optional Core profile"),
            ("unknown", {"range": "^1.0"}, "not an optional Core profile"),
            ("work", "^2.0", "must have range"),
            ("work", {"range": "^2.0", "roles": ["manager", "manager"]}, "invalid adoption roles"),
            ("work", {"range": "^2.0", "roles": ["unknown"]}, "invalid adoption roles"),
        ):
            with self.subTest(name=name, entry=entry):
                self.adoption["profiles"] = {name: entry}
                self.write_json(self.adoption_path, self.adoption)
                with self.assertRaisesRegex(AdoptionError, diagnostic):
                    self.load()

    def test_rejects_duplicate_keys_and_non_integer_format(self):
        for raw, diagnostic in (
            ('{"format":2,"kernel":"^1.0","kernel":"^1.1","profiles":{}}', "duplicate object key"),
            ('{"format":2.0,"kernel":"^1.0","profiles":{}}', "format must be 2"),
        ):
            with self.subTest(raw=raw):
                self.adoption_path.write_text(raw, encoding="utf-8")
                with self.assertRaisesRegex(AdoptionError, diagnostic):
                    self.load()

    def test_catalog_returns_an_isolated_copy_of_the_verified_snapshot(self):
        adopted = self.load()
        snapshot = adopted.catalog()
        self.assertEqual(snapshot, self.catalog)
        snapshot["semantic_bundle"]["terms"].append("unverified")
        snapshot["limits"]["max_graph_nodes"] = 1
        self.assertEqual(adopted.catalog(), self.catalog)
        self.assertEqual(adopted.limits["max_graph_nodes"], 64)

        self.bundle["terms"].append("new term")
        self.write_json(self.catalog_path, self.catalog)
        self.assertEqual(adopted.catalog()["semantic_bundle"]["terms"], ["예시"])
        with self.assertRaisesRegex(AdoptionError, "differs from the live Core manifest"):
            self.load()
        self.freeze()
        self.assertEqual(self.load().catalog(), self.catalog)
        self.assertEqual(adopted.catalog()["semantic_bundle"]["terms"], ["예시"])

    def test_rejects_tampered_schema_on_next_read(self):
        adopted = self.load()
        adopted.schema("WorkSpec")
        self.schema_path.write_bytes(self.schema_path.read_bytes() + b"\n")
        with self.assertRaisesRegex(AdoptionError, "differs from the live Core manifest"):
            adopted.schema("WorkSpec")

    def test_rejects_invalid_manifest_digest_or_inconsistent_versions(self):
        self.manifest["release_digest"] = "sha256:" + "0" * 64
        self.write_json(self.manifest_path, self.manifest)
        with self.assertRaisesRegex(AdoptionError, "invalid live Core release digest"):
            self.load()
        self.manifest["core_release_version"] = "1.4.3"
        self.write_manifest()
        with self.assertRaisesRegex(AdoptionError, "manifest and catalog versions differ"):
            self.load()

    def test_schemas_must_be_listed_and_have_safe_record_types(self):
        adopted = self.load()
        with self.assertRaisesRegex(AdoptionError, "not listed"):
            adopted.schema("OtherRecord")
        with self.assertRaisesRegex(AdoptionError, "invalid Core record type"):
            adopted.schema("../OtherRecord")

    def test_rejects_schema_symlink_and_external_schema_directory(self):
        adopted = self.load()
        outside = self.core.parent / "elsewhere" / self.schema_path.name
        self.write_json(outside, self.schema)
        self.schema_path.unlink()
        self.schema_path.symlink_to(outside)
        with self.assertRaisesRegex(AdoptionError, "not a symlink"):
            adopted.schema("WorkSpec")
        self.schema_path.unlink()
        self.schema_path.parent.rmdir()
        self.schema_path.parent.symlink_to(outside.parent, target_is_directory=True)
        with self.assertRaisesRegex(AdoptionError, "not be a symlink"):
            adopted.schema("WorkSpec")

    def test_unread_files_need_not_be_present_and_bad_json_fails_closed(self):
        self.schema_path.unlink()
        adopted = self.load()
        with self.assertRaises(AdoptionError):
            adopted.schema("WorkSpec")
        self.schema_path.write_text("[]", encoding="utf-8")
        self.freeze()
        with self.assertRaisesRegex(AdoptionError, "must contain a JSON object"):
            self.load().schema("WorkSpec")


class CoreHelpersTest(unittest.TestCase):
    def test_digests(self):
        value = {"z": "예시", "a": [1, True]}
        self.assertEqual(core_digest(value), pin(value))
        bare = "a" * 64
        self.assertEqual(prefixed(bare), "sha256:" + bare)
        self.assertEqual(prefixed(prefixed(bare)), prefixed(bare))

    def test_id_and_version_normalization(self):
        self.assertEqual(core_id("work.alpha-2", "work"), "work.alpha-2")
        for source in ("External Work/1", "x" * 97):
            self.assertEqual(core_id(source, "work"), "work.sha256-" + checksum(source.encode("utf-8")))
        with self.assertRaises(ValueError):
            core_id("External Work/1", "Invalid Kind")
        for version, expected in ((3, "3.0.0"), ("1.2", "1.2.0"), ("1.2.3", "1.2.3"), ("01.02", "1.2.0")):
            self.assertEqual(semver(version), expected)
        for version in ("v1", "1.0.0-rc", "1.0.0.0", "²", None):
            with self.assertRaises(ValueError):
                semver(version)
