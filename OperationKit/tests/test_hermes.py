import copy
import hashlib
import json

import pytest

from operationkit.hermes import distribution_manifest, model_settings, profile_settings, soul_document


def test_declared_routes_are_mapped_without_mutating_owner_configuration():
    declared = {"model_route": "ollama/owner-model", "base_url": "http://127.0.0.1:11434/v1",
                "ollama_num_ctx": 64000, "reasoning_effort": "high", "profile": "owner-role"}
    before = copy.deepcopy(declared)
    assert model_settings(declared) == {
        "model": {"default": "owner-model", "provider": "ollama", "base_url": declared["base_url"], "ollama_num_ctx": 64000},
        "agent": {"reasoning_effort": "high"},
    }
    assert declared == before
    assert model_settings({"model_route": "provider/family/model"}) == {"model": {"provider": "provider", "default": "family/model"}}


@pytest.mark.parametrize("change", [
    {"model_route": "missing-separator"}, {"model_route": "/model"}, {"model_route": "provider/"},
    {"base_url": "file:///private/credential"}, {"base_url": "http://[invalid"}, {"base_url": 7},
    {"ollama_num_ctx": True}, {"ollama_num_ctx": 63999}, {"ollama_num_ctx": 64000.0},
    {"reasoning_effort": "urgent"}, {"reasoning_effort": 7},
])
def test_invalid_route_settings_refused(change):
    with pytest.raises(ValueError):
        model_settings({"model_route": "provider/model", **change})


def test_owner_supplies_tool_policy_and_each_mapping_is_independent():
    disabled = ["terminal", "browser"]
    first = profile_settings(learning=True, disabled_toolsets=disabled)
    second = profile_settings(learning=False, disabled_toolsets=disabled)
    assert first["agent"] == {"auto_recovery_cycles": 0, "disabled_toolsets": disabled}
    assert first["skills"]["ledger"] is True and second["skills"]["ledger"] is False
    assert first["fallback_providers"] == [] and first["platform_toolsets"] == {"cli": [], "acp": []}
    first["agent"]["disabled_toolsets"].append("owner-extra")
    assert disabled == ["terminal", "browser"] and second["agent"]["disabled_toolsets"] == disabled


def test_distribution_identity_preserves_existing_file_hash_convention():
    files = {"SOUL.md": soul_document("common\n\n", "role\n"), "config.yaml": "model: owner\n"}
    assert files["SOUL.md"] == "common\n\nrole\n"
    content = hashlib.sha256(json.dumps(files, sort_keys=True).encode("utf-8")).hexdigest()
    assert distribution_manifest("owner-role", "Owner role", ["SOUL.md", "config.yaml"], files) == {
        "name": "owner-role", "version": "1.0.0+" + content[:12], "description": "Owner role",
        "distribution_owned": ["SOUL.md", "config.yaml"],
    }
