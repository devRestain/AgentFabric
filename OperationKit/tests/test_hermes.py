import copy
import hashlib
import json
import unittest

from operationkit.hermes import distribution_manifest, model_settings, profile_settings, soul_document


class HermesTest(unittest.TestCase):
    def test_declared_routes_are_mapped_without_mutating_owner_configuration(self):
        declared = {
            "model_route": "ollama/owner-model",
            "base_url": "http://127.0.0.1:11434/v1",
            "ollama_num_ctx": 64000,
            "reasoning_effort": "high",
            "profile": "owner-role",
        }
        before = copy.deepcopy(declared)
        self.assertEqual(
            model_settings(declared),
            {
                "model": {
                    "default": "owner-model",
                    "provider": "ollama",
                    "base_url": declared["base_url"],
                    "ollama_num_ctx": 64000,
                },
                "agent": {"reasoning_effort": "high"},
            },
        )
        self.assertEqual(declared, before)
        self.assertEqual(
            model_settings({"model_route": "provider/family/model"}),
            {"model": {"provider": "provider", "default": "family/model"}},
        )

    def test_invalid_route_settings_refused(self):
        changes = [
            {"model_route": "missing-separator"},
            {"model_route": "/model"},
            {"model_route": "provider/"},
            {"base_url": "file:///private/credential"},
            {"base_url": "http://[invalid"},
            {"base_url": 7},
            {"ollama_num_ctx": True},
            {"ollama_num_ctx": 63999},
            {"ollama_num_ctx": 64000.0},
            {"reasoning_effort": "urgent"},
            {"reasoning_effort": 7},
        ]
        for change in changes:
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    model_settings({"model_route": "provider/model", **change})

    def test_owner_supplies_tool_policy_and_each_mapping_is_independent(self):
        disabled = ["terminal", "browser"]
        first = profile_settings(learning=True, disabled_toolsets=disabled)
        second = profile_settings(learning=False, disabled_toolsets=disabled)
        self.assertEqual(first["agent"], {"auto_recovery_cycles": 0, "disabled_toolsets": disabled})
        self.assertIs(first["skills"]["ledger"], True)
        self.assertIs(second["skills"]["ledger"], False)
        self.assertEqual(first["fallback_providers"], [])
        self.assertEqual(first["platform_toolsets"], {"cli": [], "acp": []})
        first["agent"]["disabled_toolsets"].append("owner-extra")
        self.assertEqual(disabled, ["terminal", "browser"])
        self.assertEqual(second["agent"]["disabled_toolsets"], disabled)

    def test_distribution_identity_preserves_existing_file_hash_convention(self):
        files = {"SOUL.md": soul_document("common\n\n", "role\n"), "config.yaml": "model: owner\n"}
        self.assertEqual(files["SOUL.md"], "common\n\nrole\n")
        content = hashlib.sha256(json.dumps(files, sort_keys=True).encode("utf-8")).hexdigest()
        self.assertEqual(
            distribution_manifest("owner-role", "Owner role", ["SOUL.md", "config.yaml"], files),
            {
                "name": "owner-role",
                "version": "1.0.0+" + content[:12],
                "description": "Owner role",
                "distribution_owned": ["SOUL.md", "config.yaml"],
            },
        )


if __name__ == "__main__":
    unittest.main()
