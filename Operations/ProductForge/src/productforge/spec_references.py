"""Config and admitted packets for read-only AgentFabric contract references."""

from __future__ import annotations

import json
import re
from typing import NotRequired, TypedDict

from productforge.config import validate_project_id
from productforge.integration_plan import FEATURE_ID
from productforge.slice_plan import relative_path

CONFIG_PATH = "Operations/ProductForge/config/spec-references.json"
SOURCE_REF = "refs/heads/main"
MAX_ITEM_BYTES = 128 * 1024
MAX_TOTAL_BYTES = 512 * 1024


class ContractReference(TypedDict):
    id: str
    path: str
    pointer: NotRequired[str]  # RFC 6901 string form (not a URI fragment)


class ContractReferences(TypedDict):
    commit: str  # AgentFabric main; the entries and their source files are read at this same pin
    items: list[ContractReference]


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def load_contract_references(config_text: str, *, project: str) -> list[ContractReference]:
    """Validate the config blob read at Admission's source pin; return the named project's ordered entries."""
    validate_project_id(project)
    try:
        value = json.loads(config_text, object_pairs_hook=_unique)
    except ValueError as error:
        raise ValueError(f"spec-references.json: {error}") from None
    if not isinstance(value, dict):
        raise ValueError("spec-references.json: expected a project map")
    for owner, items in value.items():
        validate_project_id(owner)
        if not isinstance(items, list):
            raise ValueError(f"spec-references.json: {owner} must have a list of references")
        ids: set[str] = set()
        for item in items:
            if (not isinstance(item, dict) or not {"id", "path"} <= item.keys() <= {"id", "path", "pointer"}
                    or not isinstance(item["id"], str) or not re.fullmatch(FEATURE_ID, item["id"])
                    or not relative_path(item["path"])):
                raise ValueError(f"spec-references.json: {owner} entries require an id and a safe relative path")
            if item["id"] in ids:
                raise ValueError(f"spec-references.json: {owner} has duplicate reference id {item['id']}")
            ids.add(item["id"])
            if "pointer" in item and (not isinstance(item["pointer"], str)
                                       or not re.fullmatch(r"(?:/(?:[^/~]|~[01])*)*", item["pointer"])):
                raise ValueError(f"spec-references.json: {owner}/{item['id']} has an invalid JSON pointer")
    return value.get(project, [])
