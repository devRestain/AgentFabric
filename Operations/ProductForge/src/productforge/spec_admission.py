"""Admission-time validation of spec method inputs against a pinned Specs tree."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re

from operationkit import core
from productforge import gate, integration_plan, registry, slice_plan, spec_boundary, spec_scope, specs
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
    """Normalize PF shorthands to draft fields accepted by Core work 3."""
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
            limits = registry.continuation_limits(team, method_id)
            content["continuation_policy"] = {"max_repeated_gap_assessments": limits["max_repeated_gaps"],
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


def segment_cap(method_id: str, mode: str, cycle_limit: int, consumed: int, *, bootstrap: bool = False) -> int | None:
    if method_id == "spec_outline":
        return 2
    if bootstrap:
        return min(cycle_limit, max(0, cycle_limit - consumed) + 1)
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
    if not isinstance(data, dict) or data.keys() - (expected | {"mode", "scope", "scope_ref"}):
        raise ValueError(f"constraints contain fields not allowed by {method_id}")
    mode = data.get("mode")
    if mode not in (("full", "scoped") if outline else ("full", "scoped", "micro")):
        raise ValueError(f"constraints.mode is not valid for {method_id}")
    _positive(data, "round" if outline else "cycle")
    has_ref = "scope_ref" in data
    if has_ref and (mode == "full" or "scope" in data or "features" in data
                    or not isinstance(data["scope_ref"], str) or not _D_ID.fullmatch(data["scope_ref"])):
        raise ValueError("scope_ref requires a scoped mode and a D ID, without inline scope or features")
    scope = {} if data.get("scope", {}) == {} else spec_boundary.validate_scope(data["scope"])
    if scope and (mode == "full" or scope["base_commit"] != pin):
        raise ValueError("scope requires a scoped mode and scope.base_commit equal to the Specs pin")
    if mode == "micro" and not has_ref and scope.get("mode") != "micro":
        raise ValueError("micro mode requires a micro scope")
    if outline:
        migration = data.get("layout_migration", "")
        if migration not in ("", "layered") or (migration and mode != "full"):
            raise ValueError("layout_migration must be 'layered' for a full Outline or absent")
        if mode == "scoped" and not (scope or has_ref):
            raise ValueError("scoped Outline requires scope")
        _ids(data, "directions", _D_ID)
    else:
        features = _ids(data, "features", specs.FEATURE_ID_RE)
        _ids(data, "adjustments", _D_ID)
        if scope and features:
            raise ValueError("Cycle accepts scope or features, not both")
        if mode != "full" and not (scope or features or has_ref):
            raise ValueError("scoped Cycle requires scope or features")
        for key in ("review_budget", "issue_cap"):
            if key in data:
                _positive(data, key)
    return {**data, "scope": scope}


def unfiltered_full_cycle(inputs: dict) -> bool:
    return (inputs.get("mode") == "full" and "features" not in inputs
            and not inputs.get("scope") and "scope_ref" not in inputs)


class _ProjectTree:
    def __init__(self, repo: Path, project: str, pin: str):
        self.repo = repo
        self.project = project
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


def project_directions(tree: _ProjectTree) -> list[dict]:
    return [specs._parse_direction(name, number, specs._decode(name, blob))
            for number, name, blob in sorted(tree.records("directions", "D"))]


def project_spec_files(tree: _ProjectTree) -> list[tuple[str, bytes]]:
    return [(path.removeprefix("spec/"), tree.blob(path)) for path in sorted(tree.files) if path.startswith("spec/")]


def validate_project_inputs(data: dict, method_id: str, repo: Path, project: str, pin: str,
                            *, graph_node_limit: int, criteria_limit: int, parallel_limit: int,
                            slice_cap: int | None = None) -> tuple[dict, list[str], int]:
    """Return validated inputs, reserved feature IDs and the consumed cycle budget at the pin."""
    inputs = _inputs(method_id, data, pin)
    tree = _ProjectTree(repo, project, pin)
    directions = project_directions(tree)
    cycle = method_id == "spec_cycle"
    plan = None
    if "scope_ref" in inputs:
        row = slice_plan.select_plan(directions, inputs["scope_ref"], stage="cycle" if cycle else "outline")
        plan = row["slice_plan"]
        slice_plan.check_cap(plan, slice_cap)
        scope = slice_plan.normalize_scope(plan, pin)
        if (inputs["mode"] == "micro") != (scope["mode"] == "micro"):
            raise ValueError("micro method mode and slice spec_scope mode must agree")
        inputs.update(scope=scope, slice={"scope_ref": row["id"], "plan": plan, "cap": slice_cap})
        if cycle and plan["spec_adds"]:
            raise ValueError("exact structural additions belong to slice Outline, not Cycle")
        if inputs.get("layout_migration"):
            raise ValueError("Slice Outline does not migrate layouts")
        for path in plan["spec_adds"]:
            if (path in tree.files or any(slice_plan.under(path, existing) or slice_plan.under(existing, path)
                                          for existing in tree.files)):
                raise ValueError(f"spec_adds path is already occupied at the Specs pin: {path}")
        reach = set(plan["edited_features"]) | set(plan["verify_only_features"]) | plan["transfers"].keys()
        if len(reach) + 3 > graph_node_limit or len(reach) + len(_CRITERIA["spec_cycle"]) > criteria_limit:
            raise ValueError("slice exceeds the existing Cycle graph or criteria limit")
    scope = inputs["scope"]
    layout = specs.spec_layout_from_names(path.removeprefix("spec/") for path in tree.files if path.startswith("spec/"))
    known = []
    map_path = f"spec/{specs.feature_map_path(layout)}"
    if not plan and not cycle and layout == "layered" and map_path in tree.files:
        raw = tree.blob(map_path)
        if "목표 권위".encode() in raw and specs.parse_feature_map_text(specs._decode(map_path, raw), layout).get("slice"):
            raise ValueError("opted-in slice Outline requires scope_ref")
    if cycle or (scope and scope["verify"] and not plan) or (plan and map_path in tree.files):
        index = specs.parse_feature_map_text(specs._decode(map_path, tree.blob(map_path)), layout)
        known = [row["id"] for row in index["features"]]
        if cycle and bool(plan) != bool(index.get("slice")):
            raise ValueError("scoped slice Cycle requires an opted-in layered map and scope_ref")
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
    unknown = set(requested) - set(known)
    if unknown and (cycle or not plan or unknown - (set(plan["edited_features"]) | plan["transfers"].keys())):
        raise ValueError(f"unknown feature(s) at the Specs pin: {sorted(unknown)}")
    if not cycle:
        pending = [row["id"] for row in directions if row["kind"] == "outline_revise" and row["status"] == "confirmed"
                   and not slice_plan.cycle_amendment(row)]
        if plan and set(pending) != {inputs["scope_ref"]}:
            raise ValueError("slice Outline must apply only its one confirmed direction")
        if not plan and any(row["id"] in pending and "slice_plan" in row for row in directions):
            raise ValueError("confirmed slice Outline requires scope_ref")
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
    full_cycle = unfiltered_full_cycle(inputs)
    if not full_cycle and integration_plan.open_directions(cycles):
        raise ValueError("Open integration directions require mode: full without features")
    if full_cycle:
        latest = max((row for row in cycles if row["integrated"]["verdict"] != "skipped"),
                     key=lambda row: row["cycle"], default=None)
        if integration_plan.is_bootstrap(latest):
            # Used for the segment cap here, not persisted in admitted method inputs.
            inputs["bootstrap"] = True
    # Without an exact Scope, legacy preparation may also select changed or carried features.
    cycle_candidates = list(scope["verify"]) if scope else known
    if plan:
        files = project_spec_files(tree)
        stub_features = {fid for fid in known if specs.feature_requirements_path(layout, fid)
                         in specs.pointer_only_requirements(files)}
        changed = set(plan["edited_features"]) | plan["transfers"].keys()
        if changed - set(cycle_candidates) or changed & stub_features:
            raise ValueError("slice Cycle needs actual planned passes for all edited/transferring features")
        if stub_features & set(cycle_candidates):
            raise ValueError("pointer-only preservation belongs in preserve, not the feature pass map")
        for fid, transfer in plan["transfers"].items():
            if specs.feature_authority(tree, fid)["authority"] != transfer:
                raise ValueError(f"transfer intent does not match the feature map: {fid}")
        # Only selected passes are Work criteria; preservation without a pass remains in the plan.
        inputs["required_feature_passes"] = cycle_candidates
        inputs["reached_features"] = sorted(reach)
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
