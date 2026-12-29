"""Admission-time validation of spec method inputs against a pinned Specs tree."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re

from operationkit import core
from productforge import gate, integration_plan, registry, slice_plan, spec_boundary, spec_layout, spec_scope, specs
from productforge.models import OPERATION_ID
from productforge.source_pin import REGULAR_FILE_MODES, _git, _text

OUTLINE = f"spec/{spec_layout.OUTLINE_PATH}"

_CRITERIA = {
    "spec_outline": {
        "outline-check": "The mechanical outline check passes at the committed outline.",
        "directions-applied": "No confirmed direction of this round was explicitly reported unapplied.",
    },
    "spec_cycle": {
        "gate-no-blocking-question": "No open blocking question.",
        "gate-verify-acs": "Every requirement has acceptance criteria with a command-checkable or observable Verify.",
        "gate-integrated-review": "The integrated review passed at the exact Specs digest checked by the gate.",
        "gate-final-review": "An independent final review passed at the exact Specs digest checked by the gate.",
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


def segment_cap(method_id: str, mode: str, cycle_limit: int, consumed: int, *, bootstrap: bool = False,
                final_retry: bool = False) -> int | None:
    if method_id == "spec_outline":
        return 2
    if consumed >= cycle_limit and not bootstrap:
        raise ValueError("Cycle budget exhausted (HALTED); record a new owner direction before retrying")
    return max(0, cycle_limit - consumed) + bootstrap + final_retry if mode == "full" else None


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
    expected = {"round", "directions"} if outline else {
        "cycle", "outline_approval", "adjustments", "review_budget", "issue_cap", "max_parallel", "final_scope",
    }
    if not isinstance(data, dict) or data.keys() - (expected | {"mode", "scope", "scope_ref"}):
        raise ValueError(f"constraints contain fields not allowed by {method_id}")
    mode = data.get("mode")
    if mode not in (("full", "scoped") if outline else ("full", "scoped", "micro")):
        raise ValueError(f"constraints.mode is not valid for {method_id}")
    _positive(data, "round" if outline else "cycle")
    has_ref = "scope_ref" in data
    if has_ref and (mode != ("scoped" if outline else "full") or "scope" in data
                    or not isinstance(data["scope_ref"], str) or not _D_ID.fullmatch(data["scope_ref"])):
        raise ValueError("scope_ref requires a D ID without inline scope: scoped Outline or full Cycle")
    scope = {} if data.get("scope", {}) == {} else spec_boundary.validate_scope(data["scope"])
    if scope and (mode == "full" or scope["base_commit"] != pin):
        raise ValueError("scope requires a scoped mode and scope.base_commit equal to the Specs pin")
    if mode == "micro" and not has_ref and scope.get("mode") != "micro":
        raise ValueError("micro mode requires a micro scope")
    if outline:
        if mode == "scoped" and not (scope or has_ref):
            raise ValueError("scoped Outline requires scope")
        _ids(data, "directions", _D_ID)
    else:
        _ids(data, "adjustments", _D_ID)
        if "final_scope" in data and data["final_scope"] != "full":
            raise ValueError('constraints.final_scope must be "full" when supplied')
        if mode != "full" and not (scope or has_ref):
            raise ValueError("scoped Cycle requires scope")
        for key in ("review_budget", "issue_cap"):
            if key in data:
                _positive(data, key)
    return {**data, "scope": scope}


def unfiltered_full_cycle(inputs: dict) -> bool:
    return inputs.get("mode") == "full"


class _ProjectTree:
    def __init__(self, repo: Path, project: str, pin: str, *, missing_ok: bool = False):
        self.repo = repo
        self.project = project
        self.pin = pin
        prefix = f"{project}/"
        self.files = {}
        for entry in _git(repo, "--no-replace-objects", "ls-tree", "-rz", pin, "--", project, check=True).stdout.split(b"\0"):
            if entry:
                info, _, path = entry.partition(b"\t")
                mode, _, oid = info.decode("ascii").split()
                name = path.decode("utf-8", errors="surrogateescape")
                if name.startswith(prefix):
                    self.files[name[len(prefix):]] = (mode, oid)
        if not self.files and not missing_ok:
            raise ValueError(f"Project {project!r} does not exist as a directory at the Specs pin")

    def spec_entries(self) -> dict:
        return {path: entry for path, entry in self.files.items() if path.startswith("spec/")}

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
    return specs.validate_replacements([specs._parse_direction(name, number, specs._decode(name, blob))
                                        for number, name, blob in sorted(tree.records("directions", "D"))])


def project_spec_files(tree: _ProjectTree) -> list[tuple[str, bytes]]:
    return [(path.removeprefix("spec/"), tree.blob(path)) for path in sorted(tree.spec_entries())]


def project_cycles(tree: _ProjectTree) -> list[dict]:
    return [specs._parse_cycle_file(n, name, raw) for n, name, raw in sorted(tree.records("cycles", "C"))]


def review_gap(tree: _ProjectTree, cycle: dict, digest: str) -> str:
    from productforge.spec_graph_inputs import _decision_documents

    brief = specs.git_blob_id(tree.blob("brief.md")) if "brief.md" in tree.files else ""
    return specs.final_review_gap(cycle, digest, _decision_documents(tree.records("decisions", "ADR")), brief=brief)


def require_no_blocking_questions(tree: _ProjectTree, reached: set[str] | None = None) -> None:
    unrelated = gate.unrelated_requirements(dict(project_spec_files(tree)), reached) if reached is not None else set()
    questions = [specs._parse_question(name, n, raw) for n, name, raw in sorted(tree.records("questions", "Q"))]
    if blocked := [q["id"] for q in questions if q["status"] == "open" and q["blocking"] and q["requirement"] not in unrelated]:
        raise ValueError("답하지 않은 차단 질문을 먼저 해결해 주세요: " + ", ".join(blocked))


def require_promotion_locators(tree: _ProjectTree, plan: slice_plan.SlicePlan) -> None:
    for fid, dest in plan["transfers"].items():
        if dest == "specs" and not (specs.feature_authority(tree, fid) or {}).get("locator"):
            raise ValueError(f"{fid}: moving authority to Specs requires a Target locator for the current target behavior")


class OutlineApprovalRequired(ValueError):
    """The Director must obtain a new approval before a Cycle or BUILD."""


def approved_outline(tree: _ProjectTree, *, before: int | None = None, historical: bool = False) -> dict | None:
    """Resolve the approval and its bytes at the first confirmation, never a later record edit."""
    from productforge.outline_change import confirms, sentence_change

    for row in reversed(project_directions(tree)):
        if before is not None and row["n"] >= before:
            continue
        if row["kind"] == "outline_revise" and row["status"] in {"confirmed", "applied"} and not historical:
            plan = row.get("slice_plan")
            if plan is None or OUTLINE in {*plan["spec_adds"], *(e["path"] for e in plan["spec_scope"]["edits"])}:
                return None
        if row["kind"] not in {"outline_approve", "outline_edit"} or row["status"] != "confirmed":
            continue
        name = f"directions/{row['id']}.md"
        path = f"{tree.project}/{name}"
        commits = _text(_git(tree.repo, "log", "--full-history", "--reverse", "--topo-order", "--format=%H",
                            tree.pin, "--", path, check=True).stdout).splitlines()
        for commit in commits:
            found = _git(tree.repo, "cat-file", "blob", f"{commit}:{path}")
            if found.returncode:
                continue
            record = specs._parse_direction(name, row["n"], specs._decode(name, found.stdout))
            if record["status"] == "confirmed":
                break
        else:
            continue
        if record["kind"] not in {"outline_approve", "outline_edit"}:
            continue
        at = _ProjectTree(tree.repo, tree.project, commit)
        raw = at.blob(OUTLINE) if OUTLINE in at.files else None
        if record["kind"] == "outline_edit":
            if not confirms(row["id"], record["user_words"].strip().rpartition("\n")[2]):
                continue
            previous = approved_outline(at, before=row["n"])
            try:
                if not previous or previous["outline"] is None or sentence_change(previous["outline"], record) != raw:
                    continue
            except ValueError:
                continue
        return {**record, "commit": commit, "outline": raw}
    return None


def require_approved_outline(tree: _ProjectTree) -> dict:
    """Return the current approval; the tree must hold exactly the Outline it approved."""
    approval = approved_outline(tree)
    if approval is None:
        raise OutlineApprovalRequired("승인된 Outline이 없습니다. 지금의 Outline을 소유자에게 보여 주고 승인을 받으세요.")
    if approval["outline"] is None or OUTLINE not in tree.files or approval["outline"] != tree.blob(OUTLINE):
        raise OutlineApprovalRequired(f"지금의 Outline이 {approval['id']}에서 승인된 것과 다릅니다. "
                                      "지금의 Outline을 소유자에게 보여 주고 승인을 받으세요.")
    return approval


def validate_project_inputs(data: dict, method_id: str, repo: Path, project: str, pin: str,
                            *, graph_node_limit: int, criteria_limit: int, parallel_limit: int,
                            slice_cap: int | None = None) -> tuple[dict, list[str], int]:
    """Return validated inputs, reserved feature IDs and the consumed cycle budget at the pin."""
    inputs = _inputs(method_id, data, pin)
    tree = _ProjectTree(repo, project, pin)
    directions = project_directions(tree)
    cycle = method_id == "spec_cycle"
    plan = None
    origin = tree  # the tree that the scope's line spans and additions refer to
    if "scope_ref" in inputs:
        row = slice_plan.select_plan(directions, inputs["scope_ref"], stage="cycle" if cycle else "outline")
        plan = row["slice_plan"]
        slice_plan.check_cap(plan, slice_cap)
        inputs["slice"] = {"scope_ref": row["id"], "plan": plan, "cap": slice_cap}
        changed = slice_plan.writable_features(plan)
        if not cycle:
            # The plan was written against the tree at its confirmation. An unfinished Outline Work may
            # have committed part of it since; a repeated Work continues that draft inside the same plan.
            confirmed = slice_plan.confirmed_at(tree, row)
            origin = _ProjectTree(repo, project, confirmed)
            inputs["scope"] = slice_plan.normalize_scope(plan, confirmed)
        slice_plan.check_retained_changes(origin, row)
        for path in ([] if cycle else plan["spec_adds"]):
            if any(slice_plan.under(path, existing) or slice_plan.under(existing, path) for existing in origin.files):
                raise ValueError(f"spec_adds path already existed when the plan was confirmed: {path}")
        reach = changed | set(plan["verify_only_features"])
        if len(reach) + 4 > graph_node_limit or len(reach) + len(_CRITERIA["spec_cycle"]) > criteria_limit:
            raise ValueError("slice exceeds the existing Cycle graph or criteria limit")
    scope = inputs["scope"]
    known: list[str] = []
    origin_layout: spec_layout.SpecLayout | None = None
    tree_files = dict(project_spec_files(tree)) if tree.spec_entries() else {}
    origin_files = tree_files if origin is tree else (dict(project_spec_files(origin)) if origin.spec_entries() else {})
    if not plan and not cycle and spec_layout.OUTLINE_PATH in tree_files:
        try:
            tree_layout = spec_layout.parse(tree_files)
            if tree_layout.sliced:
                raise ValueError("opted-in slice Outline requires scope_ref: record the change as a plan of the current slice")
        except ValueError as err:
            if "opted-in slice Outline" in str(err):
                raise
    neighbors = scope["verify"].keys() - (changed if plan else set()) if scope else set()
    if cycle or neighbors or (scope and spec_layout.OUTLINE_PATH in origin_files):
        origin_layout = spec_layout.parse(origin_files)
        known = [feat.id for feat in origin_layout.features]
        if cycle and bool(plan) != origin_layout.sliced:
            raise ValueError("slice Cycle requires an opted-in feature layout and scope_ref")
    if plan and origin_layout is not None:
        for path in [*plan["spec_adds"], *(edit["path"] for edit in scope.get("edits", ()))]:
            fid = origin_layout.feature_of_path(path)
            if fid is not None and fid not in changed:
                raise ValueError(f"SPEC write {path} is not owned by an edited or transferring feature")
    if scope:
        if origin_layout is not None:
            scope = spec_boundary.validate_scope(scope, layout=origin_layout)
            inputs["scope"] = scope
        grouped = defaultdict(list)
        for edit in scope["edits"]:
            if cycle and (origin_layout is None or not origin_layout.feature_of_path(edit["path"])):
                raise ValueError("Scoped Cycle edits must target feature files")
            grouped[edit["path"]].append(edit)
        for path, edits in grouped.items():
            text = specs._decode(path, origin.blob(path))
            spec_boundary.check_text_scope(text, text, edits)
    requested = list(plan["spec_scope"]["verify"]) if cycle and plan else list(scope["verify"]) if scope else []
    unknown = set(requested) - set(known)
    if unknown and (cycle or not plan or unknown - changed):
        raise ValueError(f"unknown feature(s) at the Specs pin: {sorted(unknown)}")
    if not cycle:
        if (not scope or OUTLINE in {edit["path"] for edit in scope["edits"]}) and approved_outline(tree):
            raise ValueError("승인된 Outline은 바꿀 수 없습니다. 문장 몇 개만 바꾸려면 outline_change를 쓰고, "
                             "더 크게 바꾸려면 Outline을 다시 조정한다는 지시를 먼저 확정하세요.")
        pending = [row["id"] for row in slice_plan.pending_outlines(directions) if row["status"] == "confirmed"]
        if plan and set(pending) != {inputs["scope_ref"]}:
            raise ValueError("slice Outline must apply only its one confirmed direction")
        if not plan and any(row["id"] in pending and "slice_plan" in row for row in directions):
            raise ValueError("confirmed slice Outline requires scope_ref")
        if "directions" in inputs and set(inputs["directions"]) != set(pending):
            raise ValueError("Outline directions must name the confirmed unapplied outline_revise records")
        return {**inputs, "directions": pending}, [], 0

    approval = require_approved_outline(tree)
    if inputs.get("outline_approval", approval["id"]) != approval["id"]:
        raise ValueError(f"constraints.outline_approval must be the current approval {approval['id']}")
    queued = {row["id"] for row in specs.queued_adjustments(directions)}
    if set(inputs.get("adjustments", [])) - queued:
        raise ValueError("Cycle adjustments must name queued adjust directions")
    cycles = project_cycles(tree)
    previous = max((row["cycle"] for row in cycles), default=0)
    if inputs["cycle"] != previous + 1:
        raise ValueError(f"constraints.cycle must be the next record number ({previous + 1})")
    if not known:
        raise ValueError("Cycle requires a feature table with at least one feature")
    full_cycle = unfiltered_full_cycle(inputs)
    if not full_cycle and not plan and (integration_plan.open_directions(cycles) or integration_plan.pending_inbox(cycles)):
        raise ValueError("Open integration directions or inbox entries require mode: full")
    if full_cycle and integration_plan.is_bootstrap(cycles):
        # Used for the segment cap here, not persisted in admitted method inputs.
        inputs["bootstrap"] = True
    cycle_candidates = list(scope["verify"]) if scope else known
    if plan:
        assert origin_layout is not None
        untouched = origin_layout.untouched_target_features()
        if changed - set(known) or changed & untouched:
            raise ValueError("slice Cycle needs actual passes for all edited/transferring features")
        cycle_candidates = [fid for fid in known if fid in changed or fid in requested]
        if untouched & set(cycle_candidates):
            raise ValueError("untouched target-owned preservation belongs in preserve, not the feature pass map")
        for fid, transfer in plan["transfers"].items():
            if specs.feature_authority(tree, fid)["authority"] != transfer:
                raise ValueError(f"transfer intent does not match the feature map: {fid}")
        require_promotion_locators(tree, plan)
        # Only selected passes are Work criteria; preservation without a pass remains in the plan.
        inputs["required_feature_passes"] = cycle_candidates
        inputs["reached_features"] = sorted(reach)
    if len(cycle_candidates) + len(_CRITERIA[method_id]) > criteria_limit:
        raise ValueError(f"Cycle acceptance_criteria exceed the {criteria_limit}-criteria limit")
    if len(cycle_candidates) + 3 + full_cycle > graph_node_limit:
        raise ValueError(f"Cycle graph exceeds the {graph_node_limit}-node limit")
    for fid in cycle_candidates:
        node = f"feature.{fid}"
        criterion = gate.feature_criterion_id(fid)
        if core.core_id(node, "pf-node") != node or core.core_id(criterion, "pf-criterion") != criterion:
            raise ValueError(f"Feature {fid!r} cannot be represented as a Core graph node and criterion ID")
    if "max_parallel" in inputs:
        _positive(inputs, "max_parallel", parallel_limit)
    slice_id = plan["slice_id"] if plan else ""
    if full_cycle and (slice_id or approval["id"]) not in spec_scope.first_failed_finals(cycles):
        inputs["final_retry"] = True  # Admission-only reservation.
    consumed, _ = spec_scope.cycle_budget_history(
        cycles, outline_approval=approval["id"], adjustments=inputs.get("adjustments", []), slice_id=slice_id,
    )
    return {**inputs, "outline_approval": approval["id"]}, cycle_candidates, consumed
