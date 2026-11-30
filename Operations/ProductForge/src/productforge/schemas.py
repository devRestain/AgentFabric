"""JSON schemas and validation helpers for ProductForge SPEC_LOOP node outputs."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import jsonschema

_HASH_ONLY_RE = re.compile(r"\A(?:sha256:)?[0-9a-fA-F]{64}\Z")
_DIGEST_RE = r"^sha256:[0-9a-f]{64}$"

_SUMMARY_SCHEMA: dict[str, Any] = {
    "type": "string",
    "minLength": 1,
    "maxLength": 300,
    "description": "Korean (한국어), 1–2 short sentences, at most 200 characters for a phone notice; plain words, no hashes, paths, or IDs.",
}

_QUESTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["requirement", "text", "blocking"],
    "additionalProperties": False,
    "properties": {
        "requirement": {"type": "string", "minLength": 1},
        "text": {"type": "string", "minLength": 1},
        "blocking": {"type": "boolean"},
        "raised_by": {"type": "string", "minLength": 1},
    },
}

_ISSUE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["id", "severity", "requirement", "text", "needs_human"],
    "additionalProperties": False,
    "properties": {
        "id": {"type": "string", "minLength": 1},
        "severity": {"type": "string", "enum": ["high", "medium", "low"]},
        "requirement": {"type": "string", "minLength": 1},
        "text": {"type": "string", "minLength": 1},
        "needs_human": {"type": "boolean"},
    },
}

_FINDING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["severity", "requirement", "text"],
    "additionalProperties": False,
    "properties": {
        "severity": {"type": "string", "enum": ["high", "medium", "low"]},
        "requirement": {"type": "string", "minLength": 1},
        "text": {"type": "string", "minLength": 1},
    },
}

NODE_SCHEMAS: dict[str, dict[str, Any]] = {
    "draft": {
        "type": "object",
        "required": ["summary", "files", "needs_human", "questions"],
        "additionalProperties": False,
        "properties": {
            "summary": _SUMMARY_SCHEMA,
            "files": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
            },
            "needs_human": {"type": "boolean"},
            "questions": {"type": "array", "items": _QUESTION_SCHEMA},
        },
    },
    "find_issues": {
        "type": "object",
        "required": ["summary", "issues"],
        "additionalProperties": False,
        "properties": {
            "summary": _SUMMARY_SCHEMA,
            "issues": {"type": "array", "items": _ISSUE_SCHEMA},
        },
    },
    "revise": {
        "type": "object",
        "required": ["summary", "files", "addressed", "needs_human", "questions"],
        "additionalProperties": False,
        "properties": {
            "summary": _SUMMARY_SCHEMA,
            "files": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
            },
            "addressed": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
            },
            "needs_human": {"type": "boolean"},
            "questions": {"type": "array", "items": _QUESTION_SCHEMA},
        },
    },
    "review": {
        "type": "object",
        "required": ["summary", "verdict", "findings", "needs_human"],
        "additionalProperties": False,
        "properties": {
            "summary": _SUMMARY_SCHEMA,
            "verdict": {"type": "string", "enum": ["pass", "fail"]},
            "findings": {"type": "array", "items": _FINDING_SCHEMA},
            "needs_human": {"type": "boolean"},
            "questions": {"type": "array", "items": _QUESTION_SCHEMA},
        },
    },
    "macro_review": {
        "type": "object",
        "required": ["summary", "verdict", "digest", "findings"],
        "additionalProperties": False,
        "properties": {
            "summary": _SUMMARY_SCHEMA,
            "verdict": {"type": "string", "enum": ["pass", "fail"]},
            "digest": {"type": "string", "pattern": _DIGEST_RE},
            "findings": {"type": "array", "items": _FINDING_SCHEMA},
        },
    },
}


def validate_node_result(
    node: str,
    data: Any,
    *,
    expected_digest: str | None = None,
) -> dict[str, Any]:
    """Validate a parsed JSON object against the node's schema and semantic rules.

    Raises ValueError with a descriptive message on failure.
    """
    if node not in NODE_SCHEMAS:
        raise ValueError(f"Unknown node schema: {node!r}")
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object for {node}, got {type(data).__name__}")
    try:
        jsonschema.validate(instance=data, schema=NODE_SCHEMAS[node])
    except jsonschema.ValidationError as exc:
        path = ".".join(str(p) for p in exc.absolute_path) or "<root>"
        raise ValueError(f"Schema validation failed at {path}: {exc.message}") from exc

    summary = data["summary"].strip()
    if not summary:
        raise ValueError("summary must be non-empty plain prose")
    if _HASH_ONLY_RE.fullmatch(summary):
        raise ValueError("summary must be plain prose, not a hash or digest")

    if not re.search(r"[가-힣]", summary):
        raise ValueError("summary must contain Korean (한국어) plain prose with at least one Hangul syllable")

    if node in ("draft", "revise") and data.get("needs_human") and not data.get("questions"):
        raise ValueError(
            f"{node}: needs_human is true, so questions must contain at least one question"
        )

    if node == "macro_review" and expected_digest is not None:
        if data["digest"] != expected_digest:
            raise ValueError(
                f"macro_review digest mismatch: expected {expected_digest!r}, got {data['digest']!r}"
            )

    return data


def _validate_writer_files(
    node: str,
    data: dict[str, Any],
    worktree: Path,
    project: str,
) -> None:
    """Ensure writer-declared files stay inside <worktree>/<project>/spec/ and exist."""
    wt_resolved = worktree.resolve()
    spec_root = (wt_resolved / project / "spec").resolve()
    files = data.get("files", [])
    if node == "draft" and not data.get("needs_human") and not files:
        raise ValueError(
            f"draft must list at least one written spec file under {project}/spec/"
        )

    normalized: list[str] = []
    for raw_file in files:
        candidate = Path(raw_file)
        resolved = (
            candidate.resolve() if candidate.is_absolute() else (wt_resolved / candidate).resolve()
        )
        try:
            resolved.relative_to(spec_root)
        except ValueError as exc:
            raise ValueError(
                f"Writer file {raw_file!r} is outside allowed directory {project}/spec/"
            ) from exc
        if not resolved.is_file():
            raise ValueError(f"Declared spec file does not exist: {raw_file!r}")
        if not resolved.read_text(encoding="utf-8").strip():
            raise ValueError(f"Declared spec file is empty: {raw_file!r}")
        normalized.append(resolved.relative_to(wt_resolved).as_posix())

    data["files"] = normalized


def load_and_validate_result(
    node: str,
    result_path: Path,
    *,
    expected_digest: str | None = None,
    worktree: Path | None = None,
    project: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Read and validate result_path.

    Returns (data, None) if valid, or (None, error_message) if missing or invalid.
    """
    if not result_path.exists():
        return None, f"Result file does not exist: {result_path}"
    try:
        raw = result_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        return None, f"Failed reading {result_path}: {exc}"
    if not raw:
        return None, f"Result file is empty: {result_path}"
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, f"Invalid JSON in {result_path}: {exc}"
    try:
        validated = validate_node_result(node, parsed, expected_digest=expected_digest)
        if node in ("draft", "revise") and worktree is not None and project is not None:
            _validate_writer_files(node, validated, worktree, project)
    except ValueError as exc:
        return None, str(exc)
    return validated, None


def schema_json(node: str) -> str:
    """Pretty-printed JSON Schema for inclusion in agent prompts."""
    return json.dumps(NODE_SCHEMAS[node], indent=2)
