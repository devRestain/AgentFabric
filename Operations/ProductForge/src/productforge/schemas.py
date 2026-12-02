"""JSON schemas and validation helpers for ProductForge SPEC_LOOP and BUILD_LOOP node outputs."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import jsonschema

_HASH_ONLY_RE = re.compile(r"\A(?:sha256:)?[0-9a-fA-F]{64}\Z")
_DIGEST_RE = r"^sha256:[0-9a-f]{64}$"
_COMMIT_SHA_RE = r"^[0-9a-fA-F]{7,40}$"
_AC_ID_RE = r"^AC-[1-9][0-9]*-[1-9][0-9]*$"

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

_STEERING_APPLIED_SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {
        "type": "object",
        "required": ["directive", "applied", "note"],
        "additionalProperties": False,
        "properties": {
            "directive": {"type": "string", "pattern": r"^S-[1-9][0-9]*/D[1-9][0-9]*$"},
            "applied": {"type": "boolean"},
            "note": {"type": "string", "minLength": 1},
        },
    },
}

_CHECK_RESULT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["command", "exit_code"],
    "additionalProperties": False,
    "properties": {
        "command": {"type": "string", "minLength": 1},
        "exit_code": {"type": "integer"},
    },
}

_AC_JUDGMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["ac", "status", "reason"],
    "additionalProperties": False,
    "properties": {
        "ac": {"type": "string", "pattern": _AC_ID_RE},
        "status": {"type": "string", "enum": ["met", "unmet"]},
        "reason": {"type": "string", "minLength": 1},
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
    "worker": {
        "type": "object",
        "required": ["summary", "commits", "checks", "needs_spec", "questions"],
        "additionalProperties": False,
        "properties": {
            "summary": _SUMMARY_SCHEMA,
            "commits": {
                "type": "array",
                "items": {"type": "string", "pattern": _COMMIT_SHA_RE},
            },
            "checks": {"type": "array", "items": _CHECK_RESULT_SCHEMA},
            "needs_spec": {"type": "boolean"},
            "questions": {"type": "array", "items": _QUESTION_SCHEMA},
        },
    },
    "integrate": {
        "type": "object",
        "required": ["summary", "resolved", "commit", "unresolved_files", "needs_spec", "questions"],
        "additionalProperties": False,
        "properties": {
            "summary": _SUMMARY_SCHEMA,
            "resolved": {"type": "boolean"},
            "commit": {
                "anyOf": [
                    {"type": "string", "pattern": _COMMIT_SHA_RE},
                    {"type": "null"},
                ]
            },
            "unresolved_files": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
            },
            "needs_spec": {"type": "boolean"},
            "questions": {"type": "array", "items": _QUESTION_SCHEMA},
        },
    },
    "build_review": {
        "type": "object",
        "required": ["summary", "verdict", "findings", "needs_spec", "questions"],
        "additionalProperties": False,
        "properties": {
            "summary": _SUMMARY_SCHEMA,
            "verdict": {"type": "string", "enum": ["pass", "fail"]},
            "findings": {"type": "array", "items": _FINDING_SCHEMA},
            "needs_spec": {"type": "boolean"},
            "questions": {"type": "array", "items": _QUESTION_SCHEMA},
        },
    },
    "eval_review": {
        "type": "object",
        "required": ["summary", "judgments"],
        "additionalProperties": False,
        "properties": {
            "summary": _SUMMARY_SCHEMA,
            "judgments": {
                "type": "array",
                # The workflow marks every omitted criterion unmet, even when
                # the reviewer returns no judgments at all.
                "items": _AC_JUDGMENT_SCHEMA,
            },
            "needs_spec": {"type": "boolean"},
            "questions": {"type": "array", "items": _QUESTION_SCHEMA},
        },
    },
}

# Empty steering evidence remains compatible with older rounds without records.
# Activities require complete evidence whenever steering directives exist.
NODE_SCHEMAS["review"]["properties"]["steering_applied"] = _STEERING_APPLIED_SCHEMA
NODE_SCHEMAS["apply_change"] = {
    **NODE_SCHEMAS["draft"],
    "properties": dict(NODE_SCHEMAS["draft"]["properties"]),
}
NODE_SCHEMAS["change_review"] = {
    **NODE_SCHEMAS["review"],
    "required": [*NODE_SCHEMAS["review"]["required"], "digest"],
    "properties": {
        **NODE_SCHEMAS["review"]["properties"],
        "digest": {"type": "string", "pattern": _DIGEST_RE},
    },
}


def resolve_schema_name(node: str) -> str:
    """Map concrete node names (including per-task nodes like `worker-T1`) to a schema key."""
    if node in NODE_SCHEMAS:
        return node
    if node.startswith("worker-") and len(node) > len("worker-"):
        return "worker"
    if node.startswith("integrate-") and len(node) > len("integrate-"):
        return "integrate"
    if (
        node == "build_macro_review"
        or (node.startswith("task_review-") and len(node) > len("task_review-"))
        or (node.startswith("build_review-") and len(node) > len("build_review-"))
    ):
        return "build_review"
    raise ValueError(f"Unknown node schema: {node!r}")


def validate_node_result(
    node: str,
    data: Any,
    *,
    expected_digest: str | None = None,
) -> dict[str, Any]:
    """Validate a parsed JSON object against the node's schema and semantic rules.

    Raises ValueError with a descriptive message on failure.
    """
    schema_name = resolve_schema_name(node)
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object for {node}, got {type(data).__name__}")
    try:
        jsonschema.validate(instance=data, schema=NODE_SCHEMAS[schema_name])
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

    if schema_name in ("draft", "revise", "apply_change") and data.get("needs_human") and not data.get("questions"):
        raise ValueError(
            f"{node}: needs_human is true, so questions must contain at least one question"
        )

    if schema_name in ("review", "change_review") and any(
        not item["applied"] for item in data.get("steering_applied", [])
    ):
        data = {**data, "verdict": "fail"}

    if schema_name in ("worker", "integrate", "build_review", "eval_review"):
        if data.get("needs_spec") and not data.get("questions"):
            raise ValueError(
                f"{node}: needs_spec is true, so questions must contain at least one question"
            )

    if schema_name == "worker" and not data.get("needs_spec") and not data.get("commits"):
        raise ValueError(
            f"{node}: worker must list at least one commit SHA when needs_spec is false"
        )

    if schema_name == "integrate" and data.get("resolved") and not data.get("needs_spec"):
        if not data.get("commit"):
            raise ValueError(
                f"{node}: integrate resolved is true, so commit must contain the merge commit SHA"
            )

    if schema_name == "eval_review":
        seen_acs: set[str] = set()
        for item in data["judgments"]:
            ac_id = item["ac"]
            if ac_id in seen_acs:
                raise ValueError(f"{node}: duplicate judgment for {ac_id}")
            seen_acs.add(ac_id)

    if schema_name in ("macro_review", "change_review") and expected_digest is not None:
        if data["digest"] != expected_digest:
            raise ValueError(
                f"{node} digest mismatch: expected {expected_digest!r}, got {data['digest']!r}"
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
            change_root = (wt_resolved / project / "changes").resolve()
            if not (node == "apply_change" and resolved.parent == change_root
                    and re.fullmatch(r"CR-[1-9][0-9]*\.md", resolved.name)):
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
        if node in ("draft", "revise", "apply_change") and worktree is not None and project is not None:
            _validate_writer_files(node, validated, worktree, project)
    except ValueError as exc:
        return None, str(exc)
    return validated, None


def schema_json(node: str) -> str:
    """Pretty-printed JSON Schema for inclusion in agent prompts."""
    return json.dumps(NODE_SCHEMAS[resolve_schema_name(node)], indent=2)
