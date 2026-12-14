"""Exercise exact schema selection and the no-fallback validation boundary."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from operationkit.core import AdoptionError, load_adopted_core
from operationkit.versions import SchemaRegistryBuilder, UnsupportedContract


class SchemaRegistryTest(unittest.TestCase):
    def setUp(self):
        self.schema = {"type": "object", "required": ["current"]}
        self.validator = Mock(return_value=[])
        self.builder = SchemaRegistryBuilder()
        self.builder.register("experience", "2.0.0", "Example", self.schema, self.validator)
        self.registry = self.builder.build()

    def test_exact_hit_calls_selected_validator_once(self):
        record = {"current": "value"}
        result = self.registry.validate("experience", "Example", "2.0.0", {"2.0.0"}, record)
        self.assertIs(result, self.validator.return_value)
        self.validator.assert_called_once_with(self.schema, record)

    def test_non_matching_marker_refuses_without_validation(self):
        cases = (
            ("unknown", "3.0.0", {"2.0.0"}),
            ("declared but not registered", "2.0.1", {"2.0.0", "2.0.1"}),
            ("registered but not declared", "2.0.0", {"2.0.1"}),
            ("missing", None, {"2.0.0"}),
            ("abbreviated", "2.0", {"2.0", "2.0.0"}),
            ("padded", "02.0.0", {"02.0.0", "2.0.0"}),
            ("non-string", ["2.0.0"], {"2.0.0"}),
        )
        for label, marker, accepted in cases:
            with self.subTest(label=label):
                with self.assertRaises(UnsupportedContract) as caught:
                    self.registry.validate("experience", "Example", marker, accepted, {})
                error = caught.exception
                self.assertEqual(error.code, "UNSUPPORTED_CONTRACT")
                self.assertEqual((error.profile, error.record_type), ("experience", "Example"))
                self.assertIs(error.marker, marker)
                self.assertEqual(error.accepted_versions, frozenset(accepted))
        self.validator.assert_not_called()

    def test_versions_lists_exact_registered_versions_per_type(self):
        self.builder.register("experience", "1.4.0", "Example", {}, self.validator)
        registry = self.builder.build()
        self.assertEqual(registry.versions("experience", "Example"), frozenset({"1.4.0", "2.0.0"}))
        self.assertEqual(registry.versions("experience", "Other"), frozenset())
        self.assertEqual(self.registry.versions("experience", "Example"), frozenset({"2.0.0"}))

    def test_profile_and_record_type_are_part_of_the_key(self):
        for profile, record_type in (("interop", "Example"), ("experience", "Other")):
            with self.subTest(profile=profile, record_type=record_type), self.assertRaises(UnsupportedContract):
                self.registry.validate(profile, record_type, "2.0.0", {"2.0.0"}, {})
        self.validator.assert_not_called()

    def test_duplicate_and_invalid_registration(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.builder.register("experience", "2.0.0", "Example", {}, self.validator)
        for key in (("", "2.0.0", "Example"), ("experience", "2", "Example"),
                    ("experience", "02.0.0", "Example"), ("experience", 2, "Example"),
                    ("experience", "2.0.0", "../Example")):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "invalid schema registry key"):
                self.builder.register(*key, {}, self.validator)
        with self.assertRaises(TypeError):
            self.builder.register("experience", "1.0.0", "Example", [], self.validator)
        with self.assertRaises(TypeError):
            self.builder.register("experience", "1.0.0", "Example", {}, None)

    def test_snapshot_is_independent_of_builder_and_schema_mutations(self):
        self.schema["required"].clear()
        self.builder.register("experience", "1.0.0", "Example", {}, self.validator)
        with self.assertRaises(UnsupportedContract):
            self.registry.validate("experience", "Example", "1.0.0", {"1.0.0"}, {})

        def mutate_schema(schema, _record):
            self.assertEqual(schema, {"type": "object", "required": ["current"]})
            schema["required"].append("mutated")

        self.validator.side_effect = mutate_schema
        for _ in range(2):
            self.registry.validate("experience", "Example", "2.0.0", {"2.0.0"}, {})
        self.assertEqual(self.validator.call_count, 2)

    def test_changed_previous_major_shape_uses_only_its_own_schema(self):
        def validate_shape(schema, record):
            if record.keys() != set(schema["required"]):
                raise ValueError("wrong shape")

        self.validator.side_effect = validate_shape
        historical = Mock(side_effect=validate_shape)
        self.builder.register("experience", "1.3.0", "Example", {"required": ["previous"]}, historical)
        registry = self.builder.build()
        accepted = {"1.3.0", "2.0.0"}
        old_record = {"previous": "value"}
        new_record = {"current": "value"}

        registry.validate("experience", "Example", "1.3.0", accepted, old_record)
        historical.assert_called_once_with({"required": ["previous"]}, old_record)
        self.validator.assert_not_called()
        registry.validate("experience", "Example", "2.0.0", accepted, new_record)
        self.validator.assert_called_once_with(self.schema, new_record)
        with self.assertRaisesRegex(ValueError, "wrong shape"):
            registry.validate("experience", "Example", "2.0.0", accepted, old_record)
        with self.assertRaisesRegex(ValueError, "wrong shape"):
            registry.validate("experience", "Example", "1.3.0", accepted, new_record)
        self.assertEqual(historical.call_count, 2)
        self.assertEqual(self.validator.call_count, 2)


class AdoptedCoreRegistryTest(unittest.TestCase):
    def test_loads_manifest_pinned_schemas_for_their_adopted_profiles(self):
        root = Path(__file__).resolve().parents[2] / "Core"
        profiles = json.loads((root / "release/manifest.json").read_text(encoding="utf-8"))["profiles"]

        def current_range(profile):
            return "^" + profiles[profile]["version"].rsplit(".", 1)[0]

        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        adoption_path = scratch / "core-adoption.json"
        types = {"ExperienceCandidate": "experience", "InterOpsEnvelope": "interop"}
        adoption = {"format": 2, "kernel": current_range("kernel"),
                    "profiles": {profile: {"range": current_range(profile)} for profile in types.values()}}
        adoption_path.write_text(json.dumps(adoption), encoding="utf-8")
        core = load_adopted_core(root, adoption_path)
        validator = Mock()
        registry = SchemaRegistryBuilder.from_adopted_core(core, types, validator).build()
        for record_type, profile in types.items():
            with self.subTest(record_type=record_type):
                validator.reset_mock()
                marker = core.profile_version(profile)
                registry.validate(profile, record_type, marker, {marker}, {})
                validator.assert_called_once_with(core.schema(record_type), {})

        del adoption["profiles"]["experience"]
        adoption_path.write_text(json.dumps(adoption), encoding="utf-8")
        core = load_adopted_core(root, adoption_path)
        with self.assertRaisesRegex(AdoptionError, "experience.*not adopted"):
            SchemaRegistryBuilder.from_adopted_core(core, ["ExperienceCandidate"], validator)
