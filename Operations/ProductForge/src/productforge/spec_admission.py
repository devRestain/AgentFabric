"""Admission-time validation of spec method inputs against a pinned Specs tree."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re

from operationkit import core
from productforge import gate, spec_boundary, spec_scope, specs
from productforge.models import OPERATION_ID
from productforge.source_pin import REGULAR_FILE_MODES, _git

_CRITERIA = {
    "spec_outline": {
        "outline-check": "The mechanical outline check passes at the committed outline.",
        "directions-applied": "No confirmed direction of this round was explicitly reported unapplied.",
    },
    "spec_cycle": {
        "gate-no-blocking-question": "No open blocking question.",
        "gate-verify-acs": "Every requirement has acceptance criteria with a command-checkable or observable Verify.",
        "gate-integrated-review": "The integrated review passed at the exact Specs digest checked by the gate.",
        "gate-structure": "The outline passes the structure check, has current confirmed approval, and no project-wide readiness blocker remains.",
    },
}
_D_ID = re.compile(r"D-[1-9][0-9]*")


def draft_content(draft: dict, team: dict) -> tuple[dict, str]:
    """Normalize PF shorthands to draft fields accepted by Core work 2."""
    ref = draft.get("method_contract_ref")
    for method in team["methods"]:
        method_id = method["method_id"]
        version = method["method_version"]
        pin = {"owner_operation_id": OPERATION_ID, "method_id": method_id, "method_version": core.semver(version)}
        if ref == pin or (isinstance(ref, dict) and type(ref.get("method_version")) is int
                          and ref == dict(pin, method_version=version)):
            break
    else:
        raise ValueError("Team spec requires method_contract_ref for productforge spec_outline or spec_cycle v1")
    content = dict(draft, method_contract_ref=pin)
    if "continuation_policy" in draft:
        policy = draft["continuation_policy"]
        if isinstance(policy, dict):
            content["continuation_policy"] = {"max_repeated_gap_assessments": team["continuation"]["max_repeated_gaps"],
                                              "max_profile_invocations": 4096, **policy}
    return content, method_id


def criterion_rows(method_id: str, features: list[str]) -> list[dict]:
    criteria = {**_CRITERIA[method_id], **{
        gate.feature_criterion_id(fid): f"Feature {fid} passed in its current state." for fid in sorted(features)
    }}
    return [{"criterion_id": cid, "description": text} for cid, text in criteria.items()]


def require_criteria(rows, expected: list[dict], method_id: str) -> None:
    ids = [row["criterion_id"] for row in expected]
    if not isinstance(rows, list) or len(rows) != len(ids) or any(
        not isinstance(row, dict) or not {"criterion_id"} <= row.keys() <= {"criterion_id", "description"}
        or not isinstance(row["criterion_id"], str) for row in rows
    ) or {row["criterion_id"] for row in rows} != set(ids):
        raise ValueError(f"{method_id} acceptance_criteria must name exactly {', '.join(ids)}")


def segment_cap(method_id: str, mode: str, cycle_limit: int, consumed: int) -> int | None:
    if method_id == "spec_outline":
        return 2
    if consumed >= cycle_limit:
        raise ValueError("Cycle budget exhausted (HALTED); record a new owner direction before retrying")
    return cycle_limit - consumed if mode == "full" else None


def cap_policy(content: dict, method_id: str, mode: str, cap: int | None) -> None:
    policy = content.get("continuation_policy")
    if cap is None:
        if policy is not None:
            raise ValueError("scoped or micro Cycle does not allow continuation_policy")
    elif method_id == "spec_outline":
        if policy is None or policy["max_segments"] != cap:
            raise ValueError(f"{method_id} {mode} requires continuation_policy.max_segments = {cap}")
    elif policy is None:
        raise ValueError("Full Cycle requires continuation_policy.max_segments")
    else:
        policy["max_segments"] = min(policy["max_segments"], cap)


def _positive(data: dict, key: str, limit: int = 2147483647) -> None:
    value = data.get(key)
    if type(value) is not int or not 1 <= value <= limit:
        raise ValueError(f"constraints.{key} must be a positive integer no greater than {limit}")


def _ids(data: dict, key: str, pattern: re.Pattern) -> list[str]:
    values = data.get(key, [])
    if (not isinstance(values, list) or any(not isinstance(value, str) or not pattern.fullmatch(value) for value in values)
            or len(values) != len(set(values))):
        raise ValueError(f"constraints.{key} must be a list of distinct {pattern.pattern} ids")
    return values


def _inputs(method_id: str, data: dict, pin: str) -> dict:
    outline = method_id == "spec_outline"
    expected = {"round", "directions", "layout_migration"} if outline else {
        "cycle", "outline_approval", "adjustments", "features", "review_budget", "issue_cap", "max_parallel",
    }
    if not isinstance(data, dict) or data.keys() - (expected | {"mode", "scope"}):
        raise ValueError(f"constraints contain fields not allowed by {method_id}")
    mode = data.get("mode")
    if mode not in (("full", "scoped") if outline else ("full", "scoped", "micro")):
        raise ValueError(f"constraints.mode is not valid for {method_id}")
    _positive(data, "round" if outline else "cycle")
    scope = {} if data.get("scope", {}) == {} else spec_boundary.validate_scope(data["scope"])
    if scope and (mode == "full" or scope["base_commit"] != pin):
        raise ValueError("scope requires a scoped mode and scope.base_commit equal to the Specs pin")
    if mode == "micro" and scope.get("mode") != "micro":
        raise ValueError("micro mode requires a micro scope")
    if outline:
        migration = data.get("layout_migration", "")
        if migration not in ("", "layered") or (migration and mode != "full"):
            raise ValueError("layout_migration must be 'layered' for a full Outline or absent")
        if mode == "scoped" and not scope:
            raise ValueError("scoped Outline requires scope")
        _ids(data, "directions", _D_ID)
    else:
        features = _ids(data, "features", specs.FEATURE_ID_RE)
        _ids(data, "adjustments", _D_ID)
        if scope and features:
            raise ValueError("Cycle accepts scope or features, not both")
        if mode != "full" and not (scope or features):
            raise ValueError("scoped Cycle requires scope or features")
        for key in ("review_budget", "issue_cap"):
            if key in data:
                _positive(data, key)
    return {**data, "scope": scope}


class _ProjectTree:
    def __init__(self, repo: Path, project: str, pin: str):
        self.repo = repo
        prefix = f"{project}/"
        self.files = {}
        for entry in _git(repo, "--no-replace-objects", "ls-tree", "-rz", pin, "--", project, check=True).stdout.split(b"\0"):
            if entry:
                info, _, path = entry.partition(b"\t")
                mode, _, oid = info.decode("ascii").split()
                name = path.decode("utf-8", errors="surrogateescape")
                if name.startswith(prefix):
                    self.files[name[len(prefix):]] = (mode, oid)
        if not self.files:
            raise ValueError(f"Project {project!r} does not exist as a directory at the Specs pin")

    def blob(self, path: str) -> bytes:
        mode, oid = self.files.get(path, (None, None))
        if mode not in REGULAR_FILE_MODES:
            raise ValueError(f"{path}: expected a committed regular file at the Specs pin")
        return _git(self.repo, "--no-replace-objects", "cat-file", "blob", oid, check=True).stdout

    def records(self, directory: str, prefix: str):
        if directory in self.files:
            raise ValueError(f"{directory}/: expected a committed directory")
        for path in sorted(key for key in self.files if key.startswith(f"{directory}/")):
            name = path.removeprefix(f"{directory}/")
            match = re.fullmatch(rf"{prefix}-([1-9][0-9]*)\.md", name)
            if not match:
                raise ValueError(f"{path}: expected {prefix}-<n>.md directly under {directory}/")
            yield int(match[1]), name, self.blob(path)


def validate_project_inputs(data: dict, method_id: str, repo: Path, project: str, pin: str,
                            *, graph_node_limit: int, criteria_limit: int, parallel_limit: int) -> tuple[dict, list[str], int]:
    """Return validated inputs, reserved feature IDs and the consumed cycle budget at the pin."""
    inputs = _inputs(method_id, data, pin)
    tree = _ProjectTree(repo, project, pin)
    directions = [specs._parse_direction(name, number, specs._decode(name, blob))
                  for number, name, blob in sorted(tree.records("directions", "D"))]
    cycle = method_id == "spec_cycle"
    scope = inputs["scope"]
    layout = specs.spec_layout_from_names(path.removeprefix("spec/") for path in tree.files if path.startswith("spec/"))
    known = []
    if cycle or (scope and scope["verify"]):
        name = f"spec/{specs.feature_map_path(layout)}"
        index = specs.parse_feature_map_text(specs._decode(name, tree.blob(name)), layout)
        known = [row["id"] for row in index["features"]]
    if scope:
        grouped = defaultdict(list)
        for edit in scope["edits"]:
            if cycle and not specs.feature_of_spec_path(edit["path"].removeprefix("spec/")):
                raise ValueError("Scoped Cycle edits must target feature files")
            grouped[edit["path"]].append(edit)
        for path, edits in grouped.items():
            text = specs._decode(path, tree.blob(path))
            spec_boundary.check_text_scope(text, text, edits)
    requested = inputs.get("features", []) or (list(scope["verify"]) if scope else [])
    if unknown := set(requested) - set(known):
        raise ValueError(f"unknown feature(s) at the Specs pin: {sorted(unknown)}")
    if not cycle:
        pending = [row["id"] for row in directions if row["kind"] == "outline_revise" and row["status"] == "confirmed"]
        if "directions" in inputs and set(inputs["directions"]) != set(pending):
            raise ValueError("Outline directions must name the confirmed unapplied outline_revise records")
        if inputs.get("layout_migration"):
            if layout == "layered" or not pending:
                raise ValueError("layout_migration requires an existing legacy or split outline and a confirmed outline revision")
            tree.blob("spec/index.md")
        return {**inputs, "directions": pending}, [], 0

    approval = specs.current_outline_approval(directions)
    if approval is None or inputs.get("outline_approval", approval["id"]) != approval["id"]:
        raise ValueError("Cycle requires a confirmed outline_approve for the current outline")
    queued = {row["id"] for row in directions if row["kind"] == "adjust" and row["status"] == "queued"}
    if set(inputs.get("adjustments", [])) - queued:
        raise ValueError("Cycle adjustments must name queued adjust directions")
    cycles = [specs._parse_cycle_file(n, name, blob) for n, name, blob in tree.records("cycles", "C")]
    previous = max((row["cycle"] for row in cycles), default=0)
    if inputs["cycle"] != previous + 1:
        raise ValueError(f"constraints.cycle must be the next record number ({previous + 1})")
    if not known:
        raise ValueError("Cycle requires a feature map with at least one feature")
    # Without an exact Scope, legacy preparation may also select changed or carried features.
    cycle_candidates = list(scope["verify"]) if scope else known
    if len(cycle_candidates) + len(_CRITERIA[method_id]) > criteria_limit:
        raise ValueError(f"Cycle acceptance_criteria exceed the {criteria_limit}-criteria limit")
    if len(cycle_candidates) + 3 > graph_node_limit:
        raise ValueError(f"Cycle graph exceeds the {graph_node_limit}-node limit")
    for fid in cycle_candidates:
        node = f"feature.{fid}"
        criterion = gate.feature_criterion_id(fid)
        if core.core_id(node, "pf-node") != node or core.core_id(criterion, "pf-criterion") != criterion:
            raise ValueError(f"Feature {fid!r} cannot be represented as a Core graph node and criterion ID")
    if "max_parallel" in inputs:
        _positive(inputs, "max_parallel", parallel_limit)
    consumed, _ = spec_scope.cycle_budget_history(
        cycles, outline_approval=approval["id"], adjustments=inputs.get("adjustments", []),
    )
    return {**inputs, "outline_approval": approval["id"]}, cycle_candidates, consumed
