"""KnowledgeOS-specific specification adapter for Sites builds and owner checks."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from operationkit.wiki import BuildError, SpecificationExtension


def _load_validate_state(operation_root: Path):
    fabric_root = operation_root.parents[1]
    script_path = fabric_root / "Validation" / "project_state.py"
    if script_path.is_symlink():
        raise BuildError(f"specification validator cannot be a symlink: {script_path}")
    if not script_path.is_file():
        raise BuildError(f"specification validator not found: {script_path}")
    spec = importlib.util.spec_from_file_location("_knowledgeos_validate_state", script_path)
    if spec is None or spec.loader is None:
        raise BuildError(f"unable to load specification validator: {script_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def build_extension(extension_spec: dict, operation_root: Path) -> SpecificationExtension:
    """Build the KnowledgeOS ``SpecificationExtension`` from its Operation source."""
    if extension_spec.get("kind") != "knowledgeos-specification":
        raise BuildError("unknown Operation-owned specification adapter")
    validator = _load_validate_state(operation_root)
    state_error = validator.StateError
    parse_line = validator.parse_line

    def parse_state(line: str, number: int):
        try:
            return parse_line(line, number)
        except state_error as error:
            raise ValueError(str(error)) from error

    return SpecificationExtension(tuple(extension_spec["capabilities"]), parse_state)


def check_owner_root(operation_root: Path) -> list[str]:
    """Reject obsolete duplicate HTML wiki outputs inside the Operation directory."""
    return [
        f"obsolete duplicate wiki output: {legacy}"
        for legacy in sorted((operation_root / "docs/wiki").glob("*.html"))
    ]
