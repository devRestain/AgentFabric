"""KnowledgeOS-specific specification adapter for Sites builds and checks."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

from operationkit.wiki import BuildError, SpecificationExtension, StateColumn, StateTable

_STATE_TABLES: dict[str, StateTable] = {
    "goals": StateTable(
        record_name="goal",
        columns=(
            StateColumn("ID", "id", "id"),
            StateColumn("단계", "phase", "badge"),
            StateColumn("상태", "state", "badge"),
            StateColumn("목표", "action", "text"),
        ),
    ),
    "accepts": StateTable(
        record_name="accept",
        columns=(
            StateColumn("ID", "id", "id"),
            StateColumn("상태", "state", "badge"),
            StateColumn("인수 조건", "action", "text"),
            StateColumn("근거", "evidence", "refs"),
        ),
    ),
    "blockers": StateTable(
        record_name="blocker",
        columns=(
            StateColumn("ID", "id", "id"),
            StateColumn("상태", "state", "badge"),
            StateColumn("조치", "action", "text"),
            StateColumn("출처", "source", "code"),
        ),
    ),
    "decisions": StateTable(
        record_name="decision",
        columns=(
            StateColumn("ID", "id", "id"),
            StateColumn("상태", "state", "badge"),
            StateColumn("결정", "action", "text"),
            StateColumn("출처", "source", "code"),
        ),
    ),
    "evidence": StateTable(
        record_name="evidence",
        columns=(
            StateColumn("ID", "id", "id"),
            StateColumn("분류", "class", "badge"),
            StateColumn("결과", "result", "badge"),
            StateColumn("관찰", "observed", "text"),
            StateColumn("출처", "source", "code"),
        ),
    ),
    "handoff": StateTable(
        record_name="handoff",
        columns=(
            StateColumn("#", "", "index"),
            StateColumn("상태", "state", "badge"),
            StateColumn("다음 작업", "action", "text"),
        ),
    ),
}


def _load_validate_state(operation_root: Path):
    repo_root = operation_root.parents[1]
    script_path = repo_root / "Core" / "tools" / "project_state.py"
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

    return SpecificationExtension(
        capabilities=tuple(extension_spec["capabilities"]),
        parse_state=parse_state,
        acceptance_document="CAPABILITIES",
        trace_document="TRACE",
        state_document="STATE",
        capability_heading_pattern=re.compile(r"^## (C\d+) "),
        acceptance_pattern=re.compile(r"^- \*\*([A-Z]+-\d+)\*\* (.*)$"),
        state_tables=_STATE_TABLES,
        summary_heading="Capability summary",
        summary_columns=("id", "name", "target", "roles", "writes"),
        wikilink_label=lambda slug, label: slug.upper() if re.fullmatch(r"c\d+", slug) else label,
    )


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def check_publication(config, data, parsed) -> list[str]:
    """Verify KnowledgeOS capability pages and PROJECT_STATE ledger coverage."""
    failures: list[str] = []
    pages = [p for name, p in parsed.items() if name.startswith(f"{config.operation_id}/wiki/")]
    ids = set().union(*(p.ids for p in pages)) if pages else set()
    text = _normalize(" ".join(" ".join(p.text) for p in pages))
    for cap in config.extension.capabilities:
        if f"{config.operation_id}/wiki/{cap.lower()}.html" not in parsed:
            failures.append(f"{config.operation_id}: missing capability page {cap}")
    for record in data.records:
        if record.name in {"goal", "accept", "blocker", "decision", "evidence"} and record.fields.get("id") not in ids:
            failures.append(f"{config.operation_id}: missing state record {record.fields.get('id')}")
        elif record.name == "handoff" and _normalize(record.fields.get("action", "")) not in text:
            failures.append(f"{config.operation_id}: missing handoff line {record.line}")
    return failures
