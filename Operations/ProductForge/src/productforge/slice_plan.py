"""Owner-confirmed slice envelopes and plans, read from exact Specs commits."""

import json
from pathlib import Path
import re
from typing import TypedDict

from productforge import records

D_ID = re.compile(records.STORY_ID)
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


def normalize_scope(plan: SlicePlan, base: str) -> dict:
    from productforge.spec_boundary import validate_scope

    scope = {**plan["spec_scope"], "base_commit": base}
    if scope["mode"] == "focused" and scope["edits"] == [] and scope["verify"] == {}:
        return scope  # the pre-Outline envelope may have no SPEC hunks yet
    return validate_scope(scope)


def validate_plan(value: object) -> SlicePlan:
    from productforge import spec_layout
    from productforge.spec_boundary import _parse_spec_path

    plan = _mapping(value, set(SlicePlan.__required_keys__), "SlicePlan")
    if not _matches(D_ID, plan["slice_id"]):
        raise ValueError("slice_id must be a story ID (or legacy D-<n>)")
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
    touched_feature_dirs: set[str] = set()
    for path in [*adds, *(edit["path"] for edit in scope["edits"])]:
        _parse_spec_path(path)
        parsed = spec_layout.classify(path[5:]) if path.startswith("spec/") else None
        if parsed is not None and parsed.feature_dir:
            if parsed.feature_slug and parsed.feature_slug in verify_only:
                raise ValueError(f"SPEC write {path} targets verify-only feature {parsed.feature_slug}")
            touched_feature_dirs.add(parsed.feature_dir)
    if len(touched_feature_dirs) > len(changed):
        raise ValueError("SPEC writes touch more feature directories than edited or transferring features")
    return plan


def check_cap(plan: SlicePlan, cap: int) -> None:
    if type(cap) is not int or not 1 <= cap <= MAX_ITEMS:
        raise ValueError("config/slice.json requires a positive max_features within the plan limit")
    count = len(writable_features(plan))
    if count > cap:
        raise ValueError(f"slice has {count} edited/transferring features; cap is {cap}. Split into separately mergeable slices")


def writable_features(plan: SlicePlan) -> set[str]:
    return set(plan["edited_features"]) | plan["transfers"].keys()


def confirmed_at(tree, row: dict) -> str:
    return records.story_commit(tree, records.Records.from_tree(tree).stories[row["id"]])


def check_retained_changes(tree, row: dict) -> None:
    """Keep the feature and transfer obligations of every unshipped change in this slice."""
    from productforge import spec_layout
    from productforge.spec_admission import _ProjectTree, project_spec_files

    plan = row["slice_plan"]
    sid = plan["slice_id"]
    initial = records.Records.from_tree(tree).stories.get(sid)
    added = records.story_commit(tree, initial) if initial else ""
    if not added:
        raise ValueError(f"Cannot find the initial plan of slice {sid}")
    baseline = _ProjectTree(tree.repo, tree.project, f"{added}^1", missing_ok=True)

    def features(snapshot):
        result, authority = {}, {}
        spec_files = dict(project_spec_files(snapshot))
        if not spec_files:
            return result, authority
        # Read feature identities and authorities from feature document front matter even if Outline is mid-edit.
        dir_to_fid: dict[str, str] = {}
        for rel, raw in spec_files.items():
            parsed = spec_layout.classify(rel)
            if parsed is not None and parsed.kind == "feature" and parsed.feature_dir:
                try:
                    fm_raw, _, _ = spec_layout.split_front_matter(rel, raw.decode("utf-8"))
                    fm = spec_layout.validate_front_matter(rel, "feature", fm_raw)
                except (UnicodeDecodeError, ValueError):
                    continue
                fid = str(fm["id"])
                dir_to_fid[parsed.feature_dir] = fid
                authority[fid] = fm["authority"]
                result.setdefault(fid, {})["band"] = fm["band"]
        for path, entry in snapshot.files.items():
            if not path.startswith("spec/"):
                continue
            parsed = spec_layout.classify(path[5:])
            if parsed is not None and parsed.feature_dir and (fid := dir_to_fid.get(parsed.feature_dir)):
                if parsed.kind == "feature" and path[5:] in spec_files:
                    try:
                        fm_raw, body, _ = spec_layout.split_front_matter(path[5:], spec_files[path[5:]].decode("utf-8"))
                        fm_no_auth = {k: v for k, v in fm_raw.items() if k != "authority"}
                        result.setdefault(fid, {})[path] = (
                            entry[0], json.dumps(fm_no_auth, sort_keys=True, ensure_ascii=False), body,
                        )
                        continue
                    except (UnicodeDecodeError, ValueError):
                        pass
                result.setdefault(fid, {})[path] = entry
        if spec_layout.OUTLINE_PATH in spec_files:
            try:
                for frow in spec_layout.parse_outline_features(spec_files[spec_layout.OUTLINE_PATH].decode("utf-8")):
                    parsed = spec_layout.classify(frow.link)
                    if parsed and parsed.feature_dir and (fid := dir_to_fid.get(parsed.feature_dir)):
                        result.setdefault(fid, {})["outline"] = (frow.number, frow.title, frow.link)
            except (UnicodeDecodeError, ValueError):
                pass
        return result, authority

    (before, old), (after, new) = features(baseline), features(tree)
    # A row that existed without authority only opts in; a new feature starts target-owned.
    moved = {fid: dest for fid, dest in new.items() if dest != old.get(fid, "target") and (fid not in old or old[fid])}
    changed = {fid for fid in before.keys() | after.keys() if before.get(fid) != after.get(fid)} | moved.keys()
    if missing := changed - writable_features(plan):
        raise ValueError(f"Slice {sid} must retain changed features or restore them first: {', '.join(sorted(missing))}")
    if "abandoned" in row:
        return
    if missing := {fid for fid, dest in moved.items() if plan["transfers"].get(fid) != dest}:
        raise ValueError(f"Slice {sid} must retain changed transfers or restore them first: {', '.join(sorted(missing))}")


def cycle_path(
    path: str,
    writable: set[str],
    *,
    layout=None,
    feature_dirs: dict[str, str] | None = None,
) -> bool:
    from productforge import spec_layout
    from productforge.integration_plan import shared_path

    if shared_path(path):
        return True
    if not path.startswith("spec/") or not spec_layout.is_spec_path(path[5:]):
        return False
    if layout is not None:
        return layout.feature_of_path(path) in writable
    if feature_dirs:
        rel = path[5:]
        return any(rel.startswith(f"{directory}/") and fid in writable for fid, directory in feature_dirs.items())
    parsed = spec_layout.classify(path[5:])
    if parsed is not None and parsed.feature_slug and parsed.feature_slug in writable:
        return True
    return False


def allows_direction(
    direction: dict,
    writable: set[str],
    *,
    layout=None,
    feature_dirs: dict[str, str] | None = None,
) -> bool:
    from productforge.integration_plan import affected_features

    return (set(affected_features(direction)) <= writable
            and all(cycle_path(row["path"], writable, layout=layout, feature_dirs=feature_dirs)
                    for row in direction["changes"]))


def check_cycle_diff(tree, head: str, latest: dict, cycles: list[dict], plan: SlicePlan) -> None:
    """Check what the latest Cycle Work wrote, up to its last record, and that the spec has not changed since.

    Owner records and merges from Specs main may follow that record; readiness judges those.
    """
    from productforge import spec_layout
    from productforge.source_pin import _git, changed_at
    from productforge.spec_admission import _ProjectTree, project_directions, project_spec_files

    basis = latest["inputs"]["slice"]
    pin = basis["specs_commit"]
    run = [rec for rec in cycles if rec["workflow_id"] == latest["workflow_id"]]
    base = _ProjectTree(tree.repo, tree.project, pin)
    owner_records = records.Records.from_tree(tree)
    old_records = records.Records.from_tree(base)
    old_plan = old_records.stories.get(basis["direction_id"])
    new_plan = owner_records.stories.get(basis["direction_id"])
    if (not run or min(run, key=lambda rec: rec["cycle"])["base_commit"] != pin or any(
            any(rec["inputs"].get("slice", {}).get(key) != basis[key]
                for key in ("specs_commit", "direction_id", "plan_blob", "slice_id", "source")) for rec in run)
            or not old_plan or not new_plan or old_plan.digest != basis["plan_blob"] or new_plan.digest != old_plan.digest
            or _git(tree.repo, "--no-replace-objects", "merge-base", "--is-ancestor", pin, head).returncode):
        raise ValueError("Slice Cycle records do not match the original admitted Specs pin")
    allowed = {records.STATUS_PATH, *(f"cycles/C-{rec['cycle']}.md" for rec in run),
               *(owner_records.stories[qid].path for rec in run for qid in rec["questions"] if qid in owner_records.stories)}
    applied = {did for rec in run for did, status in rec.get("adjustments_status", {}).items()
               if status["status"] == "applied"}
    allowed.update(row["path"] for row in project_directions(base) if row["id"] in applied)
    writes = writable_features(plan)
    recorded = changed_at(tree.repo, head, f"{tree.project}/cycles/C-{latest['cycle']}.md")
    def authored(root):
        return {f"spec/{name}": records.authored_spec(name, raw) for name, raw in project_spec_files(root)}

    reviewed, current, admitted = (authored(root) for root in (_ProjectTree(tree.repo, tree.project, recorded), tree, base))
    if reviewed != current:
        raise ValueError(f"The specification changed after C-{latest['cycle']}; run a new Cycle")
    base_layout = spec_layout.parse(dict(project_spec_files(base)))
    cur_layout = spec_layout.parse(dict(project_spec_files(tree)))
    raw = _git(tree.repo, "--no-replace-objects", "diff", "--name-only", "--no-renames", "-z", pin, recorded, check=True).stdout
    prefix = f"{tree.project}/"
    unexpected = []
    for path in filter(None, raw.decode("utf-8", errors="surrogateescape").split("\0")):
        rel = path.removeprefix(prefix)
        if rel in reviewed and reviewed[rel] == admitted.get(rel):
            continue  # Only its generated decision list changed.
        if not path.startswith(prefix) or not (rel in allowed or cycle_path(rel, writes, layout=cur_layout)):
            unexpected.append(path)
    if unexpected:
        raise ValueError("Slice Cycle diff exceeds the admitted write scope: " + ", ".join(unexpected))
    def identity(layout: spec_layout.SpecLayout):
        return [(f.id, f.number, f.document, f.authority, f.band if f.id not in writes else None) for f in layout.features]
    if identity(base_layout) != identity(cur_layout):
        raise ValueError("Slice Cycle changed the feature list, destination authority or a read-only REQ band")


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


def pending_outlines(directions: list[dict]) -> list[dict]:
    """Return the unapplied reopening stories (`개요 다시 조정`) that still need an Outline Work.

    A later plan of the same slice replaces an earlier one. After the slice's first Outline, a plan
    without Outline changes only sets the Cycle and BUILD scope.
    """
    plans = [row for row in directions if "slice_plan" in row and row["status"] in {"confirmed", "applied"}]
    latest = {row["slice_plan"]["slice_id"]: row["id"] for row in plans}
    started = {row["slice_plan"]["slice_id"] for row in plans if row["status"] == "applied"}

    def pending(row: dict) -> bool:
        if row["kind"] != "outline_revise" or row["status"] == "applied":
            return False
        if (plan := row.get("slice_plan")) is None:
            return True
        if row["status"] == "confirmed" and latest[plan["slice_id"]] != row["id"]:
            return False
        return outline_changes(plan) or "abandoned" in row or plan["slice_id"] not in started

    return [row for row in directions if pending(row)]


def outline_changes(plan: SlicePlan) -> bool:
    return bool(plan["spec_scope"]["edits"] or plan["spec_adds"])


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
    pending = row in pending_outlines(directions)
    if stage == "outline" and not (pending and outline_changes(plan)):
        raise ValueError("slice Outline requires the slice's latest confirmed plan with unapplied spec_scope.edits or spec_adds")
    if stage in {"cycle", "build"} and ("abandoned" in row or pending):
        raise ValueError("Cycle/BUILD requires the slice's latest plan with its Outline changes applied, not an abandonment")
    return row
