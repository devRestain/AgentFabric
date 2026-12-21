"""Owner-confirmed slice envelopes and plans, read from exact Specs commits."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import TypedDict

D_ID = re.compile(r"D-[1-9][0-9]*")
FID = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
SHA = re.compile(r"[0-9a-f]{40}")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
MAX_PLAN_BYTES = 32_768
MAX_ITEMS = 128


class SlicePlan(TypedDict):
    slice_id: str
    source: dict
    change: list[dict]
    preserve: list[dict]
    exclude: list[str]
    edited_features: list[str]
    verify_only_features: list[str]
    transfers: dict[str, str]
    spec_scope: dict
    spec_adds: list[str]
    target_paths: list[str]


def _object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field: {key}")
        result[key] = value
    return result


def decode_json(text: str) -> object:
    if len(text.encode("utf-8")) > MAX_PLAN_BYTES:
        raise ValueError(f"slice JSON exceeds {MAX_PLAN_BYTES} bytes")
    try:
        return json.loads(text, object_pairs_hook=_object)
    except (ValueError, RecursionError) as error:
        raise ValueError(f"invalid slice JSON: {error}") from None


def relative_path(value: object) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= 512 and value == value.strip()
            and not any(ch in value for ch in "\\:#") and not any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
            and all(part and part not in {".", "..", ".git"} for part in value.split("/")))


def under(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/")


def _mapping(value: object, keys: set[str], label: str, *, optional: set[str] = frozenset()) -> dict:
    if not isinstance(value, dict) or not keys <= value.keys() <= keys | optional:
        raise ValueError(f"{label} requires exactly {', '.join(sorted(keys))}"
                         + (f" (optional: {', '.join(sorted(optional))})" if optional else ""))
    return value


def _matches(pattern: re.Pattern, value: object) -> bool:
    return isinstance(value, str) and len(value) <= 512 and bool(pattern.fullmatch(value))


def _list(value: object, validate, label: str) -> list:
    if not isinstance(value, list) or len(value) > MAX_ITEMS or any(not validate(item) for item in value):
        raise ValueError(f"{label} must be a bounded list of valid entries")
    if len({json.dumps(item, sort_keys=True) for item in value}) != len(value):
        raise ValueError(f"{label} must not contain duplicates")
    return value


def _text(value: object) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= 1024 and bool(value.strip())
            and all(ord(ch) >= 32 and ch != '\x7f' for ch in value))


def locator(value: object, *, evidence: bool = False) -> dict:
    """A repo-relative path with a section/symbol, or a pinned line/symbol citation."""
    result = _mapping(value, {"path"}, "locator", optional={"section", "symbol", "line"} if evidence else {"section", "symbol"})
    if (not relative_path(result["path"]) or len(result) != 2
            or any(not _text(result[key]) for key in ("symbol", "section") if key in result)
            or ("line" in result and (type(result["line"]) is not int or result["line"] < 1))):
        raise ValueError("locator requires a relative path and one section, symbol or evidence line")
    return result


def normalize_scope(plan: SlicePlan, pin: str) -> dict:
    from productforge.spec_boundary import validate_scope

    scope = {**plan["spec_scope"], "base_commit": pin}
    if scope["mode"] == "focused" and scope["edits"] == [] and scope["verify"] == {}:
        return scope  # the pre-Outline envelope may have no SPEC hunks yet
    return validate_scope(scope)


def validate_plan(value: object) -> SlicePlan:
    from productforge.spec_boundary import _parse_spec_path

    plan = _mapping(value, set(SlicePlan.__required_keys__), "SlicePlan")
    if not _matches(D_ID, plan["slice_id"]):
        raise ValueError("slice_id must be D-<n>")
    source = _mapping(plan["source"], {"repo", "component_root", "commit", "read_roots"}, "source")
    if (not _matches(REPO, source["repo"]) or not _matches(SHA, source["commit"])
            or not relative_path(source["component_root"])):
        raise ValueError("source requires a canonical GitHub repository, exact lowercase commit and component root")
    roots = [source["component_root"], *_list(source["read_roots"], relative_path, "source.read_roots")]
    if any(under(root, other) for i, root in enumerate(roots) for j, other in enumerate(roots) if i != j):
        raise ValueError("component_root and read_roots must be disjoint")
    edited = set(_list(plan["edited_features"], lambda fid: _matches(FID, fid), "edited_features"))
    verify_only = set(_list(plan["verify_only_features"], lambda fid: _matches(FID, fid), "verify_only_features"))
    transfers = plan["transfers"]
    if (not isinstance(transfers, dict) or any(not _matches(FID, fid) or authority not in ("specs", "target")
                                               for fid, authority in transfers.items())):
        raise ValueError("transfers must map feature IDs to specs or target")
    changed = edited | transfers.keys()
    if not changed or changed & verify_only:
        raise ValueError("slice must edit or transfer a feature and cannot write verify-only features")

    def review_entry(value: object, *, preserve: bool) -> bool:
        text_key = "invariant" if preserve else "description"
        row = _mapping(value, {"feature", text_key} | ({"evidence"} if preserve else set()),
                       "preserve entry" if preserve else "change entry", optional={"requirements"})
        allowed = changed | verify_only if preserve else changed
        if not _matches(FID, row["feature"]) or row["feature"] not in allowed or not _text(row[text_key]):
            return False
        _list(row.get("requirements", []), lambda req: _matches(re.compile(r"REQ-[1-9][0-9]*"), req), "requirements")
        if preserve:
            evidence = locator(row["evidence"], evidence=True)
            return any(under(evidence["path"], root) for root in roots)
        return True

    changes = _list(plan["change"], lambda row: review_entry(row, preserve=False), "change")
    preserves = _list(plan["preserve"], lambda row: review_entry(row, preserve=True), "preserve")
    if edited - {row["feature"] for row in changes} or verify_only - {row["feature"] for row in preserves}:
        raise ValueError("edited and verify-only features require matching change and preservation entries")
    _list(plan["exclude"], _text, "exclude")
    paths = _list(plan["target_paths"], relative_path, "target_paths")
    if not paths or any(path == roots[0] or not under(path, roots[0]) for path in paths):
        raise ValueError("target_paths must name files inside component_root, never in read_roots")
    _mapping(plan["spec_scope"], {"mode", "edits", "verify"}, "spec_scope")
    scope = normalize_scope(plan, source["commit"])
    if len(scope["edits"]) > MAX_ITEMS or scope["verify"].keys() - (changed | verify_only):
        raise ValueError("spec_scope exceeds the admitted features or edit limit")
    adds = _list(plan["spec_adds"], relative_path, "spec_adds")
    if set(adds) & {edit["path"] for edit in scope["edits"]}:
        raise ValueError("spec_adds are distinct from paths edited by line span")
    for path in [*adds, *(edit["path"] for edit in scope["edits"])]:
        _, fid = _parse_spec_path(path)
        if fid is not None and fid not in changed:
            raise ValueError(f"SPEC write {path} is not owned by an edited or transferring feature")
    return plan


def check_cap(plan: SlicePlan, cap: int) -> None:
    if type(cap) is not int or not 1 <= cap <= MAX_ITEMS:
        raise ValueError("config/slice.json requires a positive max_features within the plan limit")
    count = len(set(plan["edited_features"]) | plan["transfers"].keys())
    if count > cap:
        raise ValueError(f"slice has {count} edited/transferring features; cap is {cap}. Split into separately mergeable slices")


def load_plan(repo: Path, project: str, pin: str, *, scope_ref: str) -> SlicePlan:
    """Resolve the exact committed plan, rejecting stale and unconfirmed records."""
    from productforge.config import validate_project_id
    from productforge.spec_admission import _ProjectTree, project_directions
    from productforge.source_pin import _git

    if not _matches(D_ID, scope_ref) or not _matches(SHA, pin):
        raise ValueError("scope_ref must be a D ID and the Specs pin an exact lowercase commit")
    repo = Path(repo)
    project = validate_project_id(project)
    if (_git(repo, "for-each-ref", "refs/replace", check=True).stdout
            or _git(repo, "--no-replace-objects", "cat-file", "-t", pin, check=True).stdout != b"commit\n"):
        raise ValueError("slice plan requires a regular Specs commit without replacement objects")
    return select_plan(project_directions(_ProjectTree(repo, project, pin)), scope_ref)["slice_plan"]


def cycle_amendment(row: dict) -> bool:
    return "slice_plan" in row and row["slice_plan"]["slice_id"] != row["id"] and "abandoned" not in row


def select_plan(directions: list[dict], scope_ref: str, *, stage: str | None = None) -> dict:
    if not _matches(D_ID, scope_ref):
        raise ValueError("scope_ref must be a D ID, not a path")
    plans = {row["id"]: row for row in directions if "slice_plan" in row and row["status"] in {"confirmed", "applied"}}
    row = plans.get(scope_ref)
    if row is None:
        raise ValueError("scope_ref must identify an owner-confirmed slice direction at the Specs pin")
    plan = row["slice_plan"]
    initiator = plans.get(plan["slice_id"])
    if (initiator is None or initiator["slice_plan"]["slice_id"] != initiator["id"]
            or initiator["n"] > row["n"] or initiator["slice_plan"]["source"]["repo"].casefold() != plan["source"]["repo"].casefold()
            or initiator["slice_plan"]["source"]["component_root"] != plan["source"]["component_root"]):
        raise ValueError("slice amendment must refer to its initiating direction and the same target")
    latest = max((item for item in plans.values() if item["slice_plan"]["slice_id"] == plan["slice_id"]), key=lambda item: item["n"])
    if latest != row:
        raise ValueError("scope_ref is stale: use the latest confirmed direction for the slice")
    if stage == "outline" and (row["status"] != "confirmed" or (row != initiator and "abandoned" not in row)):
        raise ValueError("slice Outline requires the confirmed initiating direction or an abandonment revision")
    if stage in {"cycle", "build"} and ("abandoned" in row or initiator["status"] != "applied"):
        raise ValueError("Cycle/BUILD requires an applied initiating direction or a confirmed amendment, not an abandonment")
    return row
