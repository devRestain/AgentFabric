"""JSON schemas and validation helpers for ProductForge workflow node outputs."""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
import json
import re
from pathlib import Path
from typing import Any

import jsonschema

_HASH_ONLY_RE = re.compile(r"\A(?:sha256:)?[0-9a-fA-F]{64}\Z")
_DIGEST_RE = r"^sha256:[0-9a-f]{64}$"
_COMMIT_SHA_RE = r"^[0-9a-fA-F]{7,40}$"
_AC_ID_RE = r"^AC-[1-9][0-9]*-[1-9][0-9]*$"
_V2_QUESTION_REQ_RE = r"^(REQ-[1-9][0-9]*|none)$"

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

_V2_QUESTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["requirement", "text", "blocking"],
    "additionalProperties": False,
    "properties": {
        "requirement": {"type": "string", "pattern": _V2_QUESTION_REQ_RE},
        "text": {"type": "string", "minLength": 1},
        "blocking": {"type": "boolean"},
        "raised_by": {"type": "string", "minLength": 1},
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

_INTEGRATED_FINDING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["level", "feature", "severity", "requirement", "text"],
    "additionalProperties": False,
    "properties": {
        "level": {"type": "string", "enum": ["detail", "outline"]},
        "feature": {"type": "string"},
        "severity": {"type": "string", "enum": ["high", "medium", "low"]},
        "requirement": {"type": "string", "minLength": 1},
        "text": {"type": "string", "minLength": 1},
    },
}

_DIRECTIVES_APPLIED_SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {
        "type": "object",
        "required": ["directive", "applied", "note"],
        "additionalProperties": False,
        "properties": {
            "directive": {"type": "string", "minLength": 1},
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
        "status": {"type": "string", "enum": ["met", "unmet", "not_run"]},
        "reason": {"type": "string", "minLength": 1},
    },
}

NODE_SCHEMAS: dict[str, dict[str, Any]] = {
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
        "required": ["summary", "judgments", "findings"],
        "additionalProperties": False,
        "properties": {
            "summary": _SUMMARY_SCHEMA,
            "judgments": {"type": "array", "items": _AC_JUDGMENT_SCHEMA},
            "findings": {"type": "array", "items": {
                "type": "object", "required": ["ac", "severity", "text"], "additionalProperties": False,
                "properties": {"ac": {"type": "string", "pattern": _AC_ID_RE},
                               "severity": {"enum": ["high", "medium", "low"]},
                               "text": {"type": "string", "minLength": 1}},
            }},
            "needs_spec": {"type": "boolean"},
            "questions": {"type": "array", "items": _QUESTION_SCHEMA},
        },
    },
}

# Empty steering evidence remains compatible with older rounds without records.
# Activities require complete evidence whenever steering directives exist.
NODE_SCHEMAS["outline"] = {
    "type": "object",
    "required": [
        "summary",
        "files",
        "needs_human",
        "questions",
        "directives_applied",
        "proposals",
    ],
    "additionalProperties": False,
    "properties": {
        "summary": _SUMMARY_SCHEMA,
        "files": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
        },
        "needs_human": {"type": "boolean"},
        "questions": {"type": "array", "items": _V2_QUESTION_SCHEMA},
        "directives_applied": _DIRECTIVES_APPLIED_SCHEMA,
        "sources": {
            "type": "object",
            "propertyNames": {"pattern": "^[a-z][a-z0-9]*(-[a-z0-9]+)*$"},
            "additionalProperties": {
                "type": "array", "items": {"type": "string", "minLength": 1},
            },
        },
        "proposals": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
        },
    },
}

def _closed_object(properties: dict) -> dict:
    return {"type": "object", "required": list(properties), "properties": properties, "additionalProperties": False}


_SLICE_TEXT = {"type": "string", "minLength": 1, "maxLength": 500}
_SLICE_PATH = {"type": "string", "minLength": 1, "maxLength": 240}
NODE_SCHEMAS["slice_outline"] = {"oneOf": [NODE_SCHEMAS["outline"], _closed_object({
    "summary": _SUMMARY_SCHEMA,
    "investigate": _closed_object({
        "feature": {"type": "string", "pattern": "^[a-z][a-z0-9]*(-[a-z0-9]+)*$", "maxLength": 80},
        "question": _SLICE_TEXT,
        "paths": {"type": "array", "minItems": 1, "maxItems": 8, "uniqueItems": True, "items": _SLICE_PATH},
    }),
})]}
NODE_SCHEMAS["slice_investigation"] = _closed_object({
    "summary": _SUMMARY_SCHEMA,
    "findings": {"type": "array", "maxItems": 12, "items": _closed_object({
        "behavior": _SLICE_TEXT, "kind": {"enum": ["docs", "code", "tests"]},
        "path": _SLICE_PATH, "line": {"type": "integer", "minimum": 1},
    })},
    "disagreements": {"type": "array", "maxItems": 8, "items": _SLICE_TEXT},
    "missing": {"type": "array", "maxItems": 8, "items": _SLICE_TEXT},
})

# --- Per-feature loop nodes (`spec_feature` child; no `files`: the trusted
# commit Activity decides what the node actually changed) ---

_PATH_LIST_SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {"type": "string", "minLength": 1},
}

# Optional on every feature node: target-source files used, and files wanted but not given.
_SOURCE_PROPERTIES: dict[str, Any] = {
    "sources": _PATH_LIST_SCHEMA,
    "evidence_requests": _PATH_LIST_SCHEMA,
}

NODE_SCHEMAS["detail"] = {
    "type": "object",
    "required": ["summary", "needs_human", "questions", "outline_proposals"],
    "additionalProperties": False,
    "properties": {
        "summary": _SUMMARY_SCHEMA,
        "needs_human": {"type": "boolean"},
        "questions": {"type": "array", "items": _V2_QUESTION_SCHEMA},
        "outline_proposals": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
        },
        "adjustments": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["directive", "status", "reason"],
                "additionalProperties": False,
                "properties": {
                    "directive": {"type": "string", "pattern": r"^D-[1-9][0-9]*/D[1-9][0-9]*$"},
                    "status": {"type": "string", "enum": ["applied", "not_needed", "not_applied"]},
                    "reason": {"type": "string", "pattern": r"\S"},
                },
            },
        },
        "findings_status": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["requirement", "status", "note"],
                "additionalProperties": False,
                "properties": {
                    "feature": {"type": "string"},
                    "requirement": {"type": "string"},
                    "status": {
                        "type": "string",
                        "enum": ["applied", "already_resolved", "obsolete", "deferred"],
                    },
                    "note": {"type": "string"},
                },
            },
        },
        **_SOURCE_PROPERTIES,
    },
}

_EVIDENCE_ITEMS_SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {"type": "string", "minLength": 1},
    "description": "`path:line` locations, repo-relative to the pinned target source or workspace-relative.",
}

NODE_SCHEMAS["find_fix"] = {
    "type": "object",
    "required": ["summary", "issues", "needs_human", "questions"],
    "additionalProperties": False,
    "properties": {
        "summary": _SUMMARY_SCHEMA,
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "severity", "requirement", "text", "status"],
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "string", "minLength": 1},
                    "severity": {"type": "string", "enum": ["high", "medium", "low"]},
                    "requirement": {"type": "string", "pattern": _V2_QUESTION_REQ_RE},
                    "text": {"type": "string", "minLength": 1},
                    "status": {"type": "string", "enum": ["fixed", "open"]},
                    "evidence": _EVIDENCE_ITEMS_SCHEMA,
                },
            },
        },
        "needs_human": {"type": "boolean"},
        "questions": {"type": "array", "items": _V2_QUESTION_SCHEMA},
        **_SOURCE_PROPERTIES,
    },
}

NODE_SCHEMAS["fix"] = {
    "type": "object",
    "required": ["summary", "needs_human", "questions"],
    "additionalProperties": False,
    "properties": {
        "summary": _SUMMARY_SCHEMA,
        "addressed": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
        },
        "needs_human": {"type": "boolean"},
        "questions": {"type": "array", "items": _V2_QUESTION_SCHEMA},
        **_SOURCE_PROPERTIES,
    },
}

# Feature review findings carry optional judgment aids; the build review keeps `_FINDING_SCHEMA`.
FEATURE_FINDING_KINDS = ("unresolved", "regression", "preexisting_high", "gate")

_FEATURE_FINDING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["severity", "requirement", "text"],
    "additionalProperties": False,
    "properties": {
        "severity": {"type": "string", "enum": ["high", "medium", "low"]},
        "requirement": {"type": "string", "minLength": 1},
        "text": {"type": "string", "minLength": 1},
        "kind": {"type": "string", "enum": list(FEATURE_FINDING_KINDS)},
        "evidence": _EVIDENCE_ITEMS_SCHEMA,
        "expected": {"type": "string", "minLength": 1},
        "replacement": {"type": "string", "minLength": 1},
    },
}

NODE_SCHEMAS["feature_review"] = {
    "type": "object",
    "required": ["summary", "verdict", "findings", "needs_human", "questions"],
    "additionalProperties": False,
    "properties": {
        "summary": _SUMMARY_SCHEMA,
        "verdict": {"type": "string", "enum": ["pass", "fail"]},
        "findings": {"type": "array", "items": _FEATURE_FINDING_SCHEMA},
        "needs_human": {"type": "boolean"},
        "questions": {"type": "array", "items": _V2_QUESTION_SCHEMA},
        **_SOURCE_PROPERTIES,
    },
}

NODE_SCHEMAS["integrated_review"] = {
    "type": "object",
    "required": ["summary", "verdict", "digest", "findings"],
    "additionalProperties": False,
    "properties": {
        "summary": _SUMMARY_SCHEMA,
        "verdict": {"type": "string", "enum": ["pass", "fail"]},
        "digest": {"type": "string", "pattern": _DIGEST_RE},
        "findings": {"type": "array", "items": _INTEGRATED_FINDING_SCHEMA},
    },
}


_BUILD_ID = {"type": "string", "maxLength": 96, "pattern": r"^[a-z][a-z0-9_-]*(\.[a-z0-9][a-z0-9_-]*)*(?![\s\S])"}
_BUILD_TASK = {
    "type": "object", "additionalProperties": False,
    "required": ["goal", "scope", "check", "criterion_ids"],
    "properties": {
        "goal": {"type": "string", "minLength": 1, "maxLength": 4096},
        "scope": {"type": "array", "maxItems": 64, "uniqueItems": True,
                  "items": {"type": "string", "minLength": 1, "maxLength": 512}},
        "check": {"type": "string", "minLength": 1, "maxLength": 4096},
        "criterion_ids": {"type": "array", "maxItems": 64, "uniqueItems": True, "items": _BUILD_ID},
    },
}
_BUILD_SUMMARY = {"type": "string", "minLength": 1, "maxLength": 512,
                  "description": "Explain the split and its rationale in two or three plain Korean sentences."}
NODE_SCHEMAS["slice_integrated_review"] = {
    **NODE_SCHEMAS["integrated_review"],
    "required": [*NODE_SCHEMAS["integrated_review"]["required"], "preservation"],
    "properties": {**NODE_SCHEMAS["integrated_review"]["properties"], "preservation": {
        "type": "array", "maxItems": 64, "items": _closed_object({
            "obligation": {"type": "integer", "minimum": 1},
            "status": {"enum": ["supported", "failed", "missing"]},
            "path": _SLICE_PATH, "line": {"type": "integer", "minimum": 1}, "note": _SLICE_TEXT,
        }),
    }},
}

NODE_SCHEMAS["build_graph_v1"] = {
    "type": "object", "additionalProperties": False, "required": ["summary"],
    "properties": {
        "summary": _BUILD_SUMMARY,
        "nodes": {"type": "array", "minItems": 1, "maxItems": 64, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["node_id", "handler", "executor_id", "max_attempts", "task"],
            "properties": {
                "node_id": _BUILD_ID,
                "handler": {"enum": ["implement", "review", "integrate", "check"]},
                "executor_id": {"anyOf": [_BUILD_ID, {"type": "null"}]},
                "max_attempts": {"type": "integer", "minimum": 1, "maximum": 5,
                                 "description": "Must be 1 for review; rework uses the bounded review-to-implement edge."},
                "task": _BUILD_TASK,
                "reviews": _BUILD_ID,
            },
            "if": {"properties": {"handler": {"const": "review"}}},
            "then": {"properties": {"max_attempts": {"const": 1}}},
        }},
        "edges": {"type": "array", "maxItems": 128, "items": {
            "type": "object", "additionalProperties": False, "required": ["source", "target", "condition"],
            "properties": {"source": _BUILD_ID, "target": _BUILD_ID,
                           "condition": {"enum": ["always", "success", "failure"]},
                           "max_traversals": {"type": "integer", "minimum": 1, "maximum": 2}},
        }},
        "start_node_id": _BUILD_ID,
        "questions": {"type": "array", "minItems": 1, "maxItems": 16, "items": _V2_QUESTION_SCHEMA},
    },
    "oneOf": [
        {"required": ["nodes", "edges", "start_node_id"], "not": {"required": ["questions"]}},
        {"required": ["questions"], "not": {"anyOf": [{"required": [key]} for key in ("nodes", "edges", "start_node_id")]}},
    ],
}

# The pane runner validates before adopting an existing result and before
# sending its one corrective turn. Scope the additional Manager validation
# to this Activity's async context, not all provider nodes or concurrent runs.
build_graph_validator: ContextVar[Callable[[dict], None] | None] = ContextVar("build_graph_validator", default=None)
eval_target_criteria: ContextVar[frozenset[str] | None] = ContextVar("eval_target_criteria", default=None)


def resolve_schema_name(node: str) -> str:
    """Map concrete node names (including per-task nodes like `worker-T1`) to a schema key."""
    if node in NODE_SCHEMAS:
        return node
    if node.startswith("slice_outline-"):
        return "slice_outline"
    if node.startswith("slice_investigation-"):
        return "slice_investigation"
    if node.startswith("outline-") and len(node) > len("outline-"):
        return "outline"
    if node.startswith("detail-") and len(node) > len("detail-"):
        return "detail"
    if node.startswith("fix-") and len(node) > len("fix-"):
        return "fix"
    if node.startswith("feature_review-") and len(node) > len("feature_review-"):
        return "feature_review"
    if node.startswith("worker-") and len(node) > len("worker-"):
        return "worker"
    if node.startswith("integrate-") and len(node) > len("integrate-"):
        return "integrate"
    if (
        (node.startswith("task_review-") and len(node) > len("task_review-"))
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

    # A revision 2 stop must leave an open blocking question, or the mode derived from the
    # records would start the next cycle instead of the owner interview.
    if schema_name in ("outline", "slice_outline", "detail", "find_fix", "fix", "feature_review") and data.get("needs_human"):
        questions = data["questions"]
        if not questions:
            raise ValueError(
                f"{node}: needs_human is true, so questions must contain at least one question"
            )
        if not any(item["blocking"] for item in questions):
            raise ValueError(
                f"{node}: needs_human is true, so at least one question must have blocking: true"
            )

    if schema_name == "feature_review":
        findings = data["findings"]
        blocking = [item for item in findings if item["severity"] in ("high", "medium")]
        if data["verdict"] == "pass" and blocking:
            raise ValueError(
                f"{node}: verdict pass is not allowed while high or medium findings remain"
            )
        if data["verdict"] == "fail" and not findings and not data.get("needs_human"):
            raise ValueError(f"{node}: verdict fail must list at least one finding")
        for item in findings:
            if item.get("kind") == "preexisting_high" and item["severity"] != "high":
                raise ValueError(f"{node}: kind preexisting_high is only for high findings")

    if schema_name == "find_fix":
        ids = [item["id"] for item in data["issues"]]
        if len(set(ids)) != len(ids):
            raise ValueError(f"{node}: issue ids must be unique")

    if schema_name in ("worker", "integrate", "build_review", "eval_review"):
        if data.get("needs_spec") and not any(q["blocking"] for q in data.get("questions", [])):
            raise ValueError(f"{node}: needs_spec requires at least one blocking question")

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
        judgments = {item["ac"]: item["status"] for item in data["judgments"]}
        if len(judgments) != len(data["judgments"]):
            raise ValueError(f"{node}: duplicate criterion judgment")
        expected = eval_target_criteria.get()
        if expected is not None and expected != judgments.keys():
            raise ValueError(f"{node}: judge exactly these criteria: {', '.join(sorted(expected))}")
        for finding in data["findings"]:
            ac = finding["ac"]
            if ac not in judgments or (finding["severity"] in ("high", "medium") and judgments[ac] == "met"):
                raise ValueError(f"{node}: finding must match a judgment and a blocking finding cannot be met: {ac}")

    if schema_name == "build_graph_v1":
        if "questions" in data and not any(item["blocking"] for item in data["questions"]):
            raise ValueError("build_graph_v1: at least one question must be blocking")
        if validator := build_graph_validator.get():
            validator(data)

    if schema_name in ("integrated_review", "slice_integrated_review") and expected_digest is not None:
        if data["digest"] != expected_digest:
            raise ValueError(
                f"{node} digest mismatch: expected {expected_digest!r}, got {data['digest']!r}"
            )

    return data


_WRITER_SCHEMAS = frozenset({"outline"})


def _validate_writer_files(
    node: str,
    data: dict[str, Any],
    worktree: Path,
    project: str,
) -> None:
    """Ensure writer-declared files stay inside the outline's allowed spec scope and exist.

    Per-feature nodes run in their own working folder and declare no files: the trusted commit
    Activity checks what they changed.
    """
    schema_name = resolve_schema_name(node)
    wt_resolved = worktree.resolve()
    spec_root = (wt_resolved / project / "spec").resolve()
    files = data.get("files", [])
    if schema_name in ("outline", "slice_outline") and not (data.get("needs_human") or data.get("investigate") or files):
        raise ValueError(
            f"{schema_name} must list at least one written spec file under {project}/spec/"
        )

    normalized: list[str] = []
    for raw_file in files:
        candidate = Path(raw_file)
        direct = candidate if candidate.is_absolute() else (wt_resolved / candidate)
        if direct.is_symlink():
            raise ValueError(f"Declared spec file must not be a symlink: {raw_file!r}")
        resolved = direct.resolve()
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


def _unique_result_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field: {key}")
        result[key] = value
    return result


def load_and_validate_result(
    node: str,
    result_path: Path,
    *,
    expected_digest: str | None = None,
    worktree: Path | None = None,
    project: str | None = None,
    feature: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Read and validate result_path.

    Returns (data, None) if valid, or (None, error_message) if missing or invalid.
    """
    if not result_path.exists():
        return None, f"Result file does not exist: {result_path}"
    if node == "build_graph_v1" and (result_path.is_symlink() or not result_path.is_file()):
        return None, f"Result must be a regular file: {result_path}"
    try:
        raw = result_path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"Failed reading {result_path}: {exc}"
    if not raw:
        return None, f"Result file is empty: {result_path}"
    try:
        parsed = json.loads(raw, object_pairs_hook=_unique_result_object if node == "build_graph_v1" else None)
    except (ValueError, RecursionError) as exc:
        return None, f"Invalid JSON in {result_path}: {exc}"
    try:
        validated = validate_node_result(node, parsed, expected_digest=expected_digest)
        schema_name = resolve_schema_name(node)
        if schema_name in _WRITER_SCHEMAS and worktree is not None and project is not None:
            _validate_writer_files(schema_name, validated, worktree, project)
    except ValueError as exc:
        return None, str(exc)
    return validated, None


def schema_json(node: str) -> str:
    """Pretty-printed JSON Schema for inclusion in agent prompts."""
    return json.dumps(NODE_SCHEMAS[resolve_schema_name(node)], indent=2)
