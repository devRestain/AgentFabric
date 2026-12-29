"""Pure bounded Scope input validation and exact line-span enforcement for Specs."""

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

from productforge import spec_layout

ALLOWED_MODES = frozenset({"focused", "micro"})
_FEATURE_ID_PATTERN = r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*"
FEATURE_ID_RE = re.compile(rf"\A{_FEATURE_ID_PATTERN}\Z")
COMMIT_RE = re.compile(r"\A[0-9a-fA-F]{40}\Z")

_SCOPE_KEYS = frozenset({"mode", "base_commit", "edits", "verify"})
_EDIT_KEYS = frozenset({"path", "start", "end", "issue"})
_CHECK_EDIT_REQUIRED_KEYS = frozenset({"path", "start", "end"})


def _validate_keys(
    mapping: Mapping[Any, Any],
    required: frozenset[str],
    label: str,
    *,
    optional: frozenset[str] = frozenset(),
) -> None:
    if not all(isinstance(key, str) for key in mapping):
        raise ValueError(f"{label} keys must be strings")
    keys = set(mapping.keys())
    missing = sorted(required - keys)
    if missing:
        raise ValueError(f"{label} missing keys: {', '.join(missing)}")
    extra = sorted(keys - (required | optional))
    if extra:
        raise ValueError(f"{label} has unknown keys: {', '.join(extra)}")


def _require_nonempty_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError(f"{label} must be a non-empty string without NUL")
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{label} must be non-empty")
    return stripped


def _validate_feature_id(value: Any, label: str) -> str:
    if not isinstance(value, str) or not FEATURE_ID_RE.fullmatch(value):
        raise ValueError(f"{label} must be a valid kebab-case feature id: {value!r}")
    return value


def _parse_spec_path(
    value: Any,
    *,
    layout: spec_layout.SpecLayout | None = None,
    feature_dirs: Mapping[str, str] | None = None,
) -> tuple[str, str | None]:
    """Validate an exact project-relative spec Markdown path and extract feature id or dir if any."""
    if not isinstance(value, str):
        raise ValueError(f"edit.path must be a string: {value!r}")
    if value.startswith("spec/"):
        rel = value[len("spec/"):]
        parsed = spec_layout.classify(rel)
        if parsed is not None:
            if parsed.feature_dir is None:
                return value, None
            if layout is not None:
                fid = layout.feature_of_path(value)
                if fid is None:
                    raise ValueError(f"edit.path names an unknown feature directory: {value!r}")
                return value, fid
            if feature_dirs:
                for fid, directory in feature_dirs.items():
                    if parsed.feature_dir == directory:
                        return value, fid
                raise ValueError(f"edit.path names an unknown feature directory: {value!r}")
            return value, parsed.feature_dir
    raise ValueError(
        "edit.path must be spec/Outline.md, spec/용어.md, spec/외부-규칙.md, "
        "spec/features/<n>-<이름>/<n>-<이름>.md, spec/features/<n>-<이름>/REQ-<m>-<이름>.md "
        f"or spec/features/<n>-<이름>/기준/기준-<n>-<nn>-<이름>.md: {value!r}"
    )


def _validate_line_span(start: Any, end: Any) -> tuple[int, int]:
    if type(start) is not int or type(end) is not int:
        raise ValueError(f"edit start/end must be integers: start={start!r}, end={end!r}")
    if start < 1 or end < 1 or end < start:
        raise ValueError(f"edit range must satisfy 1 <= start <= end: start={start}, end={end}")
    return start, end


def _normalize_edit(
    raw_edit: Any,
    *,
    require_issue: bool,
    layout: spec_layout.SpecLayout | None = None,
    feature_dirs: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any], str | None]:
    if not isinstance(raw_edit, Mapping):
        raise ValueError("each edit must be an object")
    required = _EDIT_KEYS if require_issue else _CHECK_EDIT_REQUIRED_KEYS
    optional = frozenset() if require_issue else frozenset({"issue"})
    _validate_keys(raw_edit, required, "edit", optional=optional)

    path, fid = _parse_spec_path(raw_edit["path"], layout=layout, feature_dirs=feature_dirs)
    start, end = _validate_line_span(raw_edit["start"], raw_edit["end"])
    normalized: dict[str, Any] = {"path": path, "start": start, "end": end}
    if require_issue or "issue" in raw_edit:
        normalized["issue"] = _require_nonempty_text(raw_edit["issue"], "edit.issue")
    return normalized, fid


def _check_disjoint_spans(spans: list[tuple[int, int]], path: str) -> list[tuple[int, int]]:
    ordered = sorted(spans)
    for (s1, e1), (s2, e2) in zip(ordered, ordered[1:]):
        if s2 <= e1:
            raise ValueError(
                f"overlapping or duplicate edit spans for {path}: [{s1}, {e1}] and [{s2}, {e2}]"
            )
    return ordered


def _split_lines_exact(text: str) -> list[str]:
    """Split text on LF only, preserving exact terminators and unicode separators."""
    if not text:
        return []
    parts = text.split("\n")
    if text.endswith("\n"):
        return [part + "\n" for part in parts[:-1]]
    return [part + "\n" for part in parts[:-1]] + [parts[-1]]


def _find_subsequence(haystack: list[str], needle: list[str], start: int) -> int | None:
    """Return the earliest index >= start where needle appears contiguously in haystack."""
    need_len = len(needle)
    if need_len == 0:
        return start
    limit = len(haystack) - need_len
    first = needle[0]
    last = needle[-1]
    for idx in range(start, limit + 1):
        if haystack[idx] == first and haystack[idx + need_len - 1] == last:
            if haystack[idx : idx + need_len] == needle:
                return idx
    return None


def validate_scope(
    raw: dict[str, Any],
    *,
    layout: spec_layout.SpecLayout | None = None,
    feature_dirs: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Validate and return a normalized copy of a bounded Scope payload.

    Callers remain responsible for verifying that ``base_commit`` exists in Git
    and that every target path is an existing ordinary Markdown file there.
    """
    if not isinstance(raw, Mapping):
        raise ValueError("scope must be an object")
    _validate_keys(raw, _SCOPE_KEYS, "scope")

    mode = raw["mode"]
    if not isinstance(mode, str) or mode not in ALLOWED_MODES:
        raise ValueError(f"scope.mode must be one of {sorted(ALLOWED_MODES)}: {mode!r}")

    base_commit = raw["base_commit"]
    if not isinstance(base_commit, str) or not COMMIT_RE.fullmatch(base_commit):
        raise ValueError(f"scope.base_commit must be a 40-hex commit id: {base_commit!r}")
    normalized_commit = base_commit.lower()

    raw_edits = raw["edits"]
    if not isinstance(raw_edits, list):
        raise ValueError("scope.edits must be a list")

    edits: list[dict[str, Any]] = []
    spans_by_path: dict[str, list[tuple[int, int]]] = {}
    edited_features: set[str] = set()
    has_shared_edit = False
    resolved_ids = layout is not None or bool(feature_dirs)

    for raw_edit in raw_edits:
        edit, fid = _normalize_edit(raw_edit, require_issue=True, layout=layout, feature_dirs=feature_dirs)
        edits.append(edit)
        spans_by_path.setdefault(edit["path"], []).append((edit["start"], edit["end"]))
        if fid is None:
            has_shared_edit = True
        else:
            edited_features.add(fid)

    for path, spans in spans_by_path.items():
        _check_disjoint_spans(spans, path)

    raw_verify = raw["verify"]
    if not isinstance(raw_verify, Mapping):
        raise ValueError("scope.verify must be an object")
    verify: dict[str, str] = {}
    for raw_fid, raw_reason in raw_verify.items():
        fid = _validate_feature_id(raw_fid, "scope.verify key")
        verify[fid] = _require_nonempty_text(raw_reason, f"scope.verify[{fid!r}]")

    if not edits and not verify:
        raise ValueError("scope plan must not be wholly empty")

    if resolved_ids:
        missing_verify = sorted(edited_features - verify.keys())
        if missing_verify:
            raise ValueError(
                f"scope.verify must include every edited feature: missing {', '.join(missing_verify)}"
            )
    elif edited_features and len(verify) < len(edited_features):
        raise ValueError("scope.verify must include every edited feature")

    if mode == "micro":
        if not edits:
            raise ValueError("micro scope requires at least one feature edit")
        if has_shared_edit:
            raise ValueError("micro scope cannot edit shared spec files")
        if len(edited_features) != 1:
            raise ValueError(
                f"micro scope must target exactly one feature, got {sorted(edited_features)}"
            )
        if resolved_ids:
            target_fid = next(iter(edited_features))
            if set(verify.keys()) != {target_fid}:
                raise ValueError(f"micro scope verify must contain only {target_fid!r}")
        elif len(verify) != 1:
            raise ValueError(f"micro scope verify must contain only one feature, got {sorted(verify)}")

    return {
        "mode": mode,
        "base_commit": normalized_commit,
        "edits": edits,
        "verify": verify,
    }


def check_text_scope(before: str, after: str, edits: list[dict[str, Any]]) -> None:
    """Verify ``after`` changes ``before`` strictly within normalized same-path ``edits``.

    Raises ValueError on out-of-range spans, non-uniform/overlapping spans, edits
    outside allowed lines, boundary-crossing inserts/deletes, or collapsed boundary
    text. Arbitrary unchanged text (including CRLF and unicode separators) must
    be preserved verbatim.
    """
    if not isinstance(before, str) or not isinstance(after, str):
        raise ValueError("before and after must be strings")
    if not isinstance(edits, (list, tuple)):
        raise ValueError("edits must be a list")

    target_path: str | None = None
    spans: list[tuple[int, int]] = []
    for raw_edit in edits:
        edit, _ = _normalize_edit(raw_edit, require_issue=False)
        if target_path is None:
            target_path = edit["path"]
        elif edit["path"] != target_path:
            raise ValueError(
                f"check_text_scope requires same path across edits: {target_path!r} vs {edit['path']!r}"
            )
        spans.append((edit["start"], edit["end"]))

    before_lines = _split_lines_exact(before)
    after_lines = _split_lines_exact(after)
    line_count = len(before_lines)

    for start, end in spans:
        if end > line_count:
            raise ValueError(
                f"{target_path}: edit range [{start}, {end}] is out of range for {line_count} line(s)"
            )

    if not spans:
        if before != after:
            raise ValueError("text modified with no allowed edit spans")
        return None

    assert target_path is not None
    ordered = _check_disjoint_spans(spans, target_path)

    merged: list[tuple[int, int]] = []
    for start, end in ordered:
        if merged and merged[-1][1] + 1 == start:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))

    prefix = before_lines[: merged[0][0] - 1]
    suffix = before_lines[merged[-1][1] :]
    gaps = [
        before_lines[merged[idx][1] : merged[idx + 1][0] - 1]
        for idx in range(len(merged) - 1)
    ]

    if len(after_lines) < len(prefix) + len(suffix):
        raise ValueError(f"{target_path}: unchanged boundary text collapsed or deleted")
    if prefix and after_lines[: len(prefix)] != prefix:
        raise ValueError(f"{target_path}: edit modifies text before allowed span")
    if suffix and after_lines[len(after_lines) - len(suffix) :] != suffix:
        raise ValueError(f"{target_path}: edit modifies text after allowed span")

    mid_end = len(after_lines) - len(suffix)
    mid = after_lines[len(prefix) : mid_end]
    cursor = 0
    for gap in gaps:
        found = _find_subsequence(mid, gap, cursor)
        if found is None:
            raise ValueError(
                f"{target_path}: edit modifies or collapses protected text between allowed spans"
            )
        cursor = found + len(gap)
    return None
