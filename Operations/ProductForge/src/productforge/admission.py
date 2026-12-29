"""Admit an immutable ProductForge WorkSpec, or inspect its local receipt."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Any

import jsonschema
from operationkit import core, models, work
from operationkit.canonical import canonical, sha256
from productforge import config, gate, registry, slice_plan, source_pin, spec_admission, spec_layout, spec_references, spec_scope, work_records
from productforge import specs as spec_format
from productforge.acceptance import description, load_spec_files, parse_acceptance
from productforge.models import OPERATION_ID as _OWNER
from productforge.source_pin import _git

_SPECS_REMOTE = "devRestain/SpecHub"
_TARGET_REMOTE = "devRestain/AgentFabric"
_HUMAN_OWNER = "devRestain"
_SHA = re.compile(r"[0-9a-fA-F]{40}")
_SPEC_REF = re.compile(r"Specs@([0-9a-fA-F]{40})")
_AC_ID = re.compile(r"ac-([1-9][0-9]*)-([1-9][0-9]*)")
_REVISION = 1
_TARGET_FIELDS = {"kind", "repo", "integration_worktree", "integration_branch", "task_branch_prefix", "worktree_root"}
MAX_BUILD_TASKS = 12
Gh = Callable[..., Any]


def _unique_object(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field: {key}")
        result[key] = value
    return result


def _read(path: Path) -> Any:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"expected a regular file: {path}")
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)


def _constraint_data(value: str | None) -> dict:
    if value is None:
        return {}
    try:
        data = json.loads(value, object_pairs_hook=_unique_object)
    except ValueError as error:
        raise ValueError("constraints must encode a JSON object") from error
    if not isinstance(data, dict):
        raise ValueError("constraints must encode a JSON object")
    return data


def constraints(value: str | None) -> dict:
    """Decode BUILD's bounded change-level and task-limit fields."""
    if value is None:
        return {}
    data = _constraint_data(value)
    if (data.keys() - {"change_level", "max_tasks", "scope_ref"}
            or data.get("change_level") not in ("none", "detail", "outline", "new")):
        raise ValueError("constraints require change_level (none/detail/outline/new) and allow only max_tasks and scope_ref")
    if "scope_ref" in data and (not isinstance(data["scope_ref"], str) or not slice_plan.D_ID.fullmatch(data["scope_ref"])):
        raise ValueError("scope_ref must be a D ID")
    if "max_tasks" in data and (type(data["max_tasks"]) is not int or not 1 <= data["max_tasks"] <= MAX_BUILD_TASKS):
        raise ValueError(f"constraints.max_tasks must be between 1 and {MAX_BUILD_TASKS}")
    return data


def team_snapshot(reg: registry.Registry, team: str = "build") -> tuple[dict, str]:
    """Snapshot the Team and compute its local canonical digest for rechecking."""
    if team not in reg.teams:
        raise ValueError(f"unknown Team {team!r}")
    entry = reg.teams[team]
    names = registry.team_role_names(reg.executors, entry)
    snapshot = {"registry_version": reg.version, "team": deepcopy(entry)}
    if "method" in entry:
        snapshot["model_guide_digest"] = reg.model_guide.digest
    snapshot["roles"] = {name: deepcopy(reg.executors.role_entries[name]) for name in names}
    return snapshot, core.core_digest(snapshot)


def registry_from_resolution(resolution: dict, op_root: Path, team: str) -> registry.Registry:
    """Recheck current definitions using the receipt's immutable selections and guide."""
    if "role_bindings" not in resolution:
        raise ValueError("Admission predates role binding snapshots; admit the Work under a new work_id")
    bindings = models.parse_bindings(json.dumps(resolution["role_bindings"]))
    if bindings.digest != resolution.get("role_bindings_digest"):
        raise ValueError("Admitted role bindings do not match their digest")
    return registry.load_registry(op_root=op_root, bindings=bindings, guide_text=resolution["model_guide"], team=team)


class Unobserved(ValueError):
    """An observation could not be made yet; this says nothing about the observed facts."""


def _gh(*args: str) -> Any:
    result = subprocess.run(["gh", "api", "--hostname", "github.com", *args], stdin=subprocess.DEVNULL,
                            capture_output=True, check=False,
                            env={**os.environ, "GH_PROMPT_DISABLED": "1"}, timeout=60)
    if result.returncode:
        raise Unobserved(f"gh could not verify GitHub facts (exit {result.returncode})")
    return json.loads(result.stdout)


def _pages(payload: Any) -> list[dict]:
    if not isinstance(payload, list) or any(not isinstance(page, list) for page in payload):
        raise ValueError("gh returned invalid paginated PR data")
    rows = [entry for page in payload for entry in page]
    if any(not isinstance(entry, dict) for entry in rows):
        raise ValueError("gh returned invalid PR entries")
    return rows


def _git_text(repo: Path, *args: str) -> str:
    return _git(repo, "--no-replace-objects", *args, check=True).stdout.decode("utf-8").strip()


def _git_root(path: Path) -> Path:
    if Path(_git_text(path, "rev-parse", "--show-toplevel")).resolve() != path:
        raise ValueError(f"expected a Git checkout root: {path}")
    return Path(_git_text(path, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()


def _ancestor(repo: Path, older: str, newer: str) -> bool:
    return _git(repo, "--no-replace-objects", "merge-base", "--is-ancestor", older, newer).returncode == 0


def merged_approval(specs: Path, project: str, pin: str, gh: Gh) -> dict:
    """Verify exactly one owner merge of this exact project head; that merge is the approval."""
    # Exact project ref in the owner repository, including historical PRs.
    api = f"repos/{_SPECS_REMOTE}/pulls"
    listing = _pages(gh("--paginate", "--slurp", "-X", "GET", api, "-f", "state=closed",
                        "-f", "base=main", "-f", f"head={_HUMAN_OWNER}:{project}", "-F", "per_page=100"))
    merged = []
    for item in listing:
        head = item.get("head")
        if not isinstance(head, dict):
            raise ValueError("gh returned an invalid Specs PR head")
        if head.get("sha") != pin:
            continue
        number = item.get("number")
        if type(number) is not int or number < 1:
            raise ValueError("gh returned an invalid Specs PR number")
        pr = gh(f"{api}/{number}")
        if not isinstance(pr, dict) or pr.get("number") != number:
            raise ValueError("gh returned an invalid Specs PR")
        if pr.get("merged") is True:
            merged.append(pr)
    if len(merged) != 1:
        raise ValueError("Specs pin must be the exact merged head of one project PR")
    pr = merged[0]
    head, base = pr.get("head"), pr.get("base")
    if (pr.get("draft") is not False or pr.get("state") != "closed"
            or not isinstance(head, dict) or not isinstance(base, dict)
            or head.get("ref") != project or head.get("sha") != pin or base.get("ref") != "main"
            or any(not isinstance(side.get("repo"), dict) or
                   str(side["repo"].get("full_name", "")).casefold() != _SPECS_REMOTE.casefold()
                   for side in (head, base))):
        raise ValueError("Specs PR must be a non-draft merge of the pinned project head into Specs main")
    merge = pr.get("merge_commit_sha")
    if not isinstance(merge, str) or not _SHA.fullmatch(merge):
        raise ValueError("Specs PR must have a merge commit")
    parents = _git_text(specs, "rev-list", "--parents", "-n", "1", merge, "--").split()
    if (len(parents) != 3 or not _ancestor(specs, pin, merge)
            or not _ancestor(specs, merge, "refs/heads/main")):
        raise ValueError("Specs merge commit must contain the pin and be on local Specs main")

    merger, merged_at = pr.get("merged_by"), pr.get("merged_at")
    if (not isinstance(merger, dict) or merger.get("type") != "User"
            or str(merger.get("login", "")).casefold() != _HUMAN_OWNER.casefold()):
        raise ValueError("Specs PR must be merged by the owner's account; that merge is the approval")
    if not isinstance(merged_at, str) or not merged_at.endswith("Z"):
        raise ValueError("gh returned an invalid Specs PR timestamp")
    datetime.fromisoformat(merged_at)
    return {"repository": _SPECS_REMOTE, "number": pr["number"], "merge_commit": merge,
            "merged_by": merger["login"], "merged_at": merged_at}


def _absolute(value: Any, field: str) -> Path:
    if not isinstance(value, str) or not Path(value).is_absolute() or any(ord(ch) < 32 for ch in value):
        raise ValueError(f"{field} must be an absolute local path")
    path = Path(value).resolve()
    if not path.is_dir():
        raise ValueError(f"{field} is not a directory: {path}")
    return path


def _target(target: dict, pin: dict, project: str, root: Path, specs_common: Path) -> dict:
    if not isinstance(target, dict) or target.keys() != _TARGET_FIELDS or target["kind"] not in ("agentfabric", "external"):
        raise ValueError("target checkout requires kind (agentfabric/external), repo and prepared integration settings")
    repo = _absolute(target["repo"], "target.repo")
    if repo != _absolute(pin["repo"], "target pin repo"):
        raise ValueError("target repo does not match the draft's target pin")
    checkout = _absolute(target["integration_worktree"], "target.integration_worktree")
    worktrees = _absolute(target["worktree_root"], "target.worktree_root")
    if not checkout.is_relative_to(worktrees) or checkout == worktrees:
        raise ValueError("integration worktree must be under worktree_root")
    common = _git_root(repo)
    if common != _git_root(checkout) or common == specs_common:
        raise ValueError("integration worktree must belong to the pinned target repo, not Specs")
    kind, branch, prefix = target["kind"], target["integration_branch"], target["task_branch_prefix"]
    if not isinstance(branch, str) or not branch or prefix != f"wt/{branch}/":
        raise ValueError("target requires an integration branch and matching wt/<branch>/ task prefix")
    if kind == "agentfabric":
        if common != _git_root(root) or not re.fullmatch(r"Operations/[a-zA-Z][a-zA-Z0-9_-]*", branch):
            raise ValueError("AgentFabric target must be a prepared Operation worktree of this repository")
    elif branch != f"pf/{project}" or ((root / ".git").exists() and common == _git_root(root)):
        raise ValueError("external target must use its prepared pf/<project> integration branch")
    if _git_text(checkout, "symbolic-ref", "HEAD") != f"refs/heads/{branch}":
        raise ValueError("integration worktree is not on its declared branch")
    base = pin["commit"].lower()
    if (_git_text(checkout, "cat-file", "-t", base) != "commit"
            or not _ancestor(checkout, base, f"refs/heads/{branch}")):
        raise ValueError("target base must be a commit on the integration branch")
    return dict(target, repo=str(repo), integration_worktree=str(checkout), worktree_root=str(worktrees))


def _page_roots(target: dict, base: str) -> list[str]:
    """The Operation's own page folder, named by the project id its pinned ledger declares."""
    ledger = f"{target['integration_branch']}/PROJECT_STATE.md"
    shown = _git(Path(target["repo"]), "--no-replace-objects", "show", f"{base}:{ledger}")
    found = re.search(r'(?m)^/project id="?([a-z][a-z0-9_-]*(?:\.[a-z0-9][a-z0-9_-]*)*)"?(?=\s|$)',
                      shown.stdout.decode("utf-8", errors="replace"))
    if shown.returncode or not found or found[1] == "assets":  # shared pages own Sites/assets
        raise ValueError(f"target base declares no usable project id in {ledger}")
    return [f"Sites/{found[1]}"]


def _pins(draft: dict, *, spec_team: bool = False) -> tuple[dict, dict | None, str]:
    refs = draft.get("input_references", [])
    if not isinstance(refs, list) or any(not isinstance(ref, dict) for ref in refs):
        raise ValueError("input_references must be a list of objects")
    specs = [ref for ref in refs if ref.get("kind") == "specs"]
    targets = [ref for ref in refs if ref.get("kind") == "target"]
    expected = "exactly one Specs pin and no target base pin" if spec_team else "exactly one Specs pin and one target base pin"
    if len(specs) != 1 or len(targets) != (0 if spec_team else 1):
        raise ValueError(f"input_references must include {expected}")
    spec = specs[0]
    if spec.keys() != {"kind", "ref"} or not isinstance(spec["ref"], str) or not (match := _SPEC_REF.fullmatch(spec["ref"])):
        raise ValueError("Specs pin must be {kind: specs, ref: Specs@<40-hex commit>}")
    target = targets[0] if targets else None
    if target is not None and (target.keys() != {"kind", "repo", "commit"} or not isinstance(target["repo"], str)
                               or not isinstance(target["commit"], str) or not _SHA.fullmatch(target["commit"])):
        raise ValueError("target base pin must be {kind: target, repo, commit: <40-hex commit>}")
    return spec, target, match[1].lower()


def _default_pin(content: dict, *, required: bool) -> dict | None:
    found = [ref for ref in content["input_references"] if ref.get("kind") == "target_default"]
    if len(found) != int(required):
        raise ValueError("slice BUILD requires exactly one target_default pin; other Work must not supply one")
    if not found:
        return None
    pin = found[0]
    if (pin.keys() != {"kind", "repo", "branch", "commit"} or not isinstance(pin["repo"], str)
            or pin["branch"] != "main" or not isinstance(pin["commit"], str) or not _SHA.fullmatch(pin["commit"])):
        raise ValueError("target_default must pin the AgentFabric default branch main at an exact commit")
    return pin


def _trusted_target(repo: Path) -> None:
    origin = _git_text(repo, "config", "--local", "--get", "remote.origin.url")
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/]+/[^/]+)", origin)
    if not match or match[1].removesuffix(".git").casefold() != _TARGET_REMOTE.casefold():
        raise ValueError("#50: only the verified AgentFabric repository is admitted for slices")
    if _git_text(repo, "for-each-ref", "refs/replace"):
        raise ValueError("slice target checkout must not use Git replacement objects")


def _verified_default(repo: Path, gh: Gh, commit: str | None = None) -> str:
    """Verify remote identity, branch configuration, current tip and local commit."""
    _trusted_target(repo)
    api = f"repos/{_TARGET_REMOTE}"
    info = gh(api)
    if (not isinstance(info, dict) or str(info.get("full_name", "")).casefold() != _TARGET_REMOTE.casefold()
            or info.get("default_branch") != "main"):
        raise ValueError("could not verify the target repository's default branch main")
    branch = gh(f"{api}/branches/main")
    branch_commit = branch.get("commit") if isinstance(branch, dict) else None
    tip = branch_commit.get("sha") if isinstance(branch_commit, dict) else None
    if (not isinstance(branch, dict) or branch.get("name") != "main" or not isinstance(tip, str)
            or not slice_plan.SHA.fullmatch(tip) or (commit is not None and commit != tip)):
        raise ValueError("target_default must equal the verified current tip of main")
    resolved = gh(f"{api}/commits/{tip}")
    if not isinstance(resolved, dict) or resolved.get("sha") != tip:
        raise ValueError("could not verify the exact target default-branch commit")
    if _git_text(repo, "cat-file", "-t", tip) != "commit":
        raise ValueError("target default-branch snapshot must be present locally as a commit")
    return tip


def _tree_entries(repo: Path, pin: str, *paths: str, recursive: bool = False) -> dict[str, tuple[str, str]]:
    entries = _git(repo, "--no-replace-objects", "ls-tree", "-z", *(('-r',) if recursive else ()),
                   pin, "--", *paths, check=True).stdout
    result = {}
    for item in entries.split(b"\0"):
        if item:
            meta, path = item.split(b"\t", 1)
            mode, _, oid = meta.decode("ascii").split()
            result[path.decode("utf-8", errors="surrogateescape")] = mode, oid
    return result


def _target_blob(repo: Path, pin: str, path: str) -> str:
    mode, oid = _tree_entries(repo, pin, path).get(path, (None, None))
    if mode not in {"100644", "100755"}:
        raise ValueError(f"{path}: expected an ordinary committed target blob")
    return _git(repo, "--no-replace-objects", "cat-file", "blob", oid, check=True).stdout.decode("utf-8")


def _source_inputs(plan: slice_plan.SlicePlan, repo: Path, history: str) -> dict:
    src = plan["source"]
    component, commit = src["component_root"], src["commit"]
    if (src["repo"].casefold() != _TARGET_REMOTE.casefold()
            or not re.fullmatch(r"Operations/[A-Za-z][A-Za-z0-9_-]*", component)):
        raise ValueError("#50: slice source must be an AgentFabric Operation")
    if _git_text(repo, "cat-file", "-t", commit) != "commit" or not _ancestor(repo, commit, history):
        raise ValueError("slice source must be an exact commit on verified target history")
    if any(root.split('/')[0] not in {"Core", "OperationKit", "Host"} for root in src["read_roots"]):
        raise ValueError("slice read_roots must be explicit AgentFabric shared roots")
    paths = [component, *src["read_roots"]]
    roots = _tree_entries(repo, commit, *paths)
    if (roots.get(component, (None,))[0] != "040000"
            or _tree_entries(repo, commit, f"{component}/AGENTS.md").get(f"{component}/AGENTS.md", (None,))[0] not in {"100644", "100755"}
            or any(roots.get(root, (None,))[0] not in {"040000", "100644", "100755"} for root in paths)):
        raise ValueError("slice roots must exist as ordinary trees or blobs of a real Operation at the pin")
    for row in plan["preserve"]:
        cite = row["evidence"]
        text = _target_blob(repo, commit, cite["path"])
        if (("line" in cite and cite["line"] > len(text.splitlines()))
                or ("section" in cite and not any(re.fullmatch(r"#{1,6} " + re.escape(cite["section"]), line) for line in text.splitlines()))
                or ("symbol" in cite and not re.search(r"(?<![\w])" + re.escape(cite["symbol"]) + r"(?![\w])", text))):
            raise ValueError(f"invalid preservation evidence at the pinned source: {cite['path']}")
    return {"repo": str(repo), "commit": commit, "paths": paths}


def assert_spec_head(target: dict, pin: str) -> str:
    """Require the resolved Specs project checkout to still be on the exact pin."""
    repo, checkout = Path(target["repo"]), Path(target["integration_worktree"])
    if checkout.resolve() != checkout or _git_root(checkout) != _git_root(repo):
        raise ValueError("Specs worktree does not match the admitted repository")
    branch = f"refs/heads/{target['integration_branch']}"
    if _git_text(checkout, "symbolic-ref", "HEAD") != branch:
        raise ValueError("Specs worktree is not on the project branch")
    if _git_text(repo, "for-each-ref", "refs/replace"):
        raise ValueError("Specs checkout must not use Git replacement objects")
    if _git_text(repo, "rev-parse", "--verify", f"{branch}^{{commit}}") != pin:
        raise ValueError("Specs pin must be the exact current project branch head")
    return pin


def _spec_target(specs: Path, project: str, root: Path, pin: str) -> dict:
    worktrees = root / "Tmp/worktrees/Vaults/Specs"
    target = dict(kind="specs", repo=str(specs), integration_worktree=str(worktrees / project),
                  integration_branch=project, task_branch_prefix=f"wt/{project}/", worktree_root=str(worktrees))
    assert_spec_head(target, pin)
    return target


def _artifact_reference(pin: dict, project: str, commit: str) -> dict:
    payload = canonical(pin)
    return {"artifact_id": core.core_id(f"{_OWNER}.{pin['kind']}.{project}", "pf-artifact"),
            "source_revision": commit, "owner_operation_id": _OWNER, "media_type": "application/json",
            "content_digest": core.prefixed(sha256(payload)), "size_bytes": len(payload),
            "classification": "internal", "availability": "unavailable"}


def _criteria(draft: dict, specs: Path, project: str, sha: str) -> list[dict]:
    items = draft.get("acceptance_criteria")
    if not isinstance(items, list) or any(not isinstance(item, dict) or item.keys() != {"criterion_id"} for item in items):
        raise ValueError("BUILD acceptance_criteria must contain criterion_id only")
    # Refuse local replacements rather than let one supply the pinned criteria.
    if _git_text(specs, "for-each-ref", "refs/replace"):
        raise ValueError("Specs checkout must not use Git replacement objects")
    criteria = parse_acceptance(load_spec_files(specs, sha, project))
    rows = []
    for item in items:
        cid = item["criterion_id"]
        if not isinstance(cid, str) or not _AC_ID.fullmatch(cid) or cid.upper() not in criteria:
            raise ValueError(f"acceptance criterion {cid!r} must cite one distinct AC at the Specs pin")
        rows.append(dict(item, description=description(criteria[cid.upper()])))
    return rows


SLICE_CONTRACT_MARKER = "<!-- productforge-slice-contract:v2 -->"


def require_slice_contract(repo: Path, gh: Gh) -> str:
    """Only the owner repository's observed main can enable slice writes."""
    observed = gh(f"repos/{_SPECS_REMOTE}/branches/main")
    commit = observed.get("commit") if isinstance(observed, dict) else None
    tip = commit.get("sha") if isinstance(commit, dict) else None
    if (not isinstance(tip, str) or not _SHA.fullmatch(tip) or observed.get("name") != "main"
            or _git(repo, "--no-replace-objects", "rev-parse", "--verify", "refs/heads/main").stdout != f"{tip}\n".encode()):
        raise ValueError("S-D20: sync Specs main with the verified SpecHub main before slice writes")
    entry = _tree_entries(repo, tip, "AGENTS.md").get("AGENTS.md", (None, None))
    if entry[0] != "100644" or SLICE_CONTRACT_MARKER not in _git_text(repo, "cat-file", "blob", entry[1]).splitlines():
        raise ValueError("S-D20: slice writes are disabled until the SpecHub _contract merges to main")
    return tip


def _cap(base: Path) -> int:
    value = _read(base / "Operations/ProductForge/config/slice.json")
    if not isinstance(value, dict) or value.keys() != {"max_features"}:
        raise ValueError("config/slice.json must contain only max_features")
    return value["max_features"]


def _require_component_paths(plan: slice_plan.SlicePlan, repo: Path, commit: str) -> None:
    for path in plan["target_paths"]:
        parents = [str(parent) for parent in Path(path).parents if str(parent) != "."]
        entries = _tree_entries(repo, commit, path, *parents)
        if (path in entries and entries[path][0] not in {"100644", "100755"}
                or any(parent in entries and entries[parent][0] != "040000" for parent in parents)):
            raise ValueError(f"target_paths entry is not an ordinary file or permitted addition: {path}")


def _reference_merge(repo: Path, default: str, path: str, ref: dict, gh: Gh) -> str:
    """Find the default first-parent revision that introduced this exact reference."""
    from productforge.build_activities import _handoff_blocks

    introduced = None
    for rev in _git_text(repo, "log", "--first-parent", "--full-history", "--format=%H", default, "--", path).splitlines():
        mode, _ = _tree_entries(repo, rev, path).get(path, (None, None))
        if mode not in {"100644", "100755"} or not any(
                kind == "specs-reference" and row == ref for kind, _, row in _handoff_blocks(_target_blob(repo, rev, path), path)):
            break
        introduced = rev
    if introduced is None or len(_git_text(repo, "rev-list", "--parents", "-n", "1", introduced, "--").split()) != 3:
        raise ValueError(f"{path}: effective Specs reference needs an owner merge on default history")
    api = f"repos/{_TARGET_REMOTE}"
    candidates = _pages(gh("--paginate", "--slurp", f"{api}/commits/{introduced}/pulls"))
    confirmed = []
    for item in candidates:
        if item.get("merge_commit_sha") != introduced:
            continue
        number = item.get("number")
        if type(number) is not int or number < 1:
            raise ValueError("invalid PR number for target reference activation")
        pr = gh(f"{api}/pulls/{number}")
        if not isinstance(pr, dict) or pr.get("number") != number:
            raise ValueError("invalid PR facts for target reference activation")
        merger, base, body = pr.get("merged_by"), pr.get("base"), pr.get("body")
        markers = [line for line in body.splitlines() if line.startswith("ProductForge-Slice:")] if isinstance(body, str) else []
        citation = rf"ProductForge-Slice: {re.escape(_SPECS_REMOTE)}/{re.escape(ref['project'])}/D-[1-9][0-9]*@{ref['ref'].removeprefix('Specs@')}"
        if (len(markers) == 1 and re.fullmatch(citation, markers[0]) and pr.get("merged") is True and pr.get("merge_commit_sha") == introduced
                and isinstance(merger, dict) and merger.get("type") == "User"
                and str(merger.get("login", "")).casefold() == _HUMAN_OWNER.casefold()
                and isinstance(base, dict) and base.get("ref") == "main" and isinstance(base.get("repo"), dict)
                and str(base["repo"].get("full_name", "")).casefold() == _TARGET_REMOTE.casefold()):
            confirmed.append(number)
    if len(confirmed) != 1:
        raise ValueError(f"{path}: effective authority requires exactly one verified owner merge")
    return introduced


def _authority_snapshot(repo: Path, default: str, spec_repo: Path, tree: spec_admission._ProjectTree,
                        project: str, plan: slice_plan.SlicePlan, gh: Gh, *, drafting: bool = False) -> dict:
    """Read touched features' authority exclusively from the verified target default tree.

    ``drafting``: an Outline Work may repair an unfinished draft map, so one gives no locator yet.
    """
    component = plan["source"]["component_root"]
    ids = set(plan["edited_features"]) | set(plan["verify_only_features"]) | plan["transfers"].keys()
    from productforge import build_activities as build

    references = {}
    entries = build._tree(repo, default, component)
    refs, traces = build._handoff_docs(repo, entries)
    for fid in sorted(ids & refs.keys()):
        locator, ref = refs[fid]
        pin = _SPEC_REF.fullmatch(ref["ref"]) if isinstance(ref.get("ref"), str) else None
        if not pin or not _ancestor(spec_repo, pin[1], "refs/heads/main"):
            raise ValueError(f"{fid}: invalid effective Specs reference on default branch")
        effective = spec_admission._ProjectTree(spec_repo, project, pin[1])
        effective_layout = spec_layout.parse(dict(spec_admission.project_spec_files(effective)))
        build._reference(repo, entries, locator, fid, ref, specs_repo=_SPECS_REMOTE,
                         project=project, pin=ref["ref"], component=component,
                         expected_path=f"{project}/spec/{effective_layout.feature_doc(fid)}")
        intent = spec_format.feature_authority(effective, fid)
        if not intent or intent["authority"] != "specs":
            raise ValueError(f"{fid}: effective reference must resolve to normative Specs criteria")
        criteria = build._feature_acceptance(load_spec_files(spec_repo, pin[1], project), fid)
        if not criteria or fid not in traces:
            raise ValueError(f"{fid}: effective reference needs normative criteria and target trace")
        build._aliases(traces[fid], fid, criteria)
        activation = _reference_merge(repo, default, locator["path"], ref, gh)
        references[fid] = {"authority": "specs", **ref, "locator": locator, "activation_commit": activation}
    features = {}
    for fid in sorted(ids):
        if fid in references:
            features[fid] = references[fid]
            continue
        try:
            intent = spec_format.feature_authority(tree, fid)
        except ValueError:
            if not drafting and f"spec/{spec_layout.OUTLINE_PATH}" in tree.files:
                raise
            intent = None  # no Specs outline yet
        locator = intent["locator"] if intent else None
        if not locator:
            evidence = [row["evidence"] for row in plan["preserve"] if row["feature"] == fid
                        and slice_plan.under(row["evidence"]["path"], component)]
            if evidence:
                locator = evidence[0]
        if locator:
            if not slice_plan.under(locator["path"], component):
                raise ValueError(f"{fid}: target authority locator must stay in the Operation")
            text = _target_blob(repo, default, locator["path"])
            if ("section" in locator and sum(bool(re.fullmatch(r"#{1,6} " + re.escape(locator["section"]), line))
                                             for _, line in spec_format._markdown(text.splitlines())[0]) != 1):
                raise ValueError(f"{fid}: local normative section is missing or ambiguous")
            if ("symbol" in locator and not re.search(r"(?<![\w])" + re.escape(locator["symbol"]) + r"(?![\w])", text)):
                raise ValueError(f"{fid}: local target symbol is missing")
        features[fid] = {"authority": "target", "locator": locator}
    return {"repo": _TARGET_REMOTE, "branch": "main", "commit": default, "features": features}


def _check_slice_owner(spec_repo: Path, project: str, plan: slice_plan.SlicePlan) -> None:
    """A committed source tuple is the registry; reject another merged project's claim."""
    refs = ["main", *[name for name in _git_text(spec_repo, "for-each-ref", "--format=%(refname:lstrip=2)",
                                                "refs/heads").splitlines()
                      if name not in {"main", project} and config.PROJECT_ID_RE.fullmatch(name)]]
    for ref in refs:
        # On a project branch only its project subtree can establish ownership.
        paths = _tree_entries(spec_repo, f"refs/heads/{ref}", *(() if ref == "main" else (ref,)), recursive=True)
        for path, (mode, oid) in paths.items():
            match = re.fullmatch(r"([^/]+)/directions/(D-([1-9][0-9]*))\.md", path)
            if not match or match[1] == project:
                continue
            if mode not in {"100644", "100755"}:
                raise ValueError(f"expected an ordinary Specs direction: {path}")
            blob = _git(spec_repo, "--no-replace-objects", "cat-file", "blob", oid, check=True).stdout
            if b"## Slice plan" not in blob:
                continue
            record = spec_format._parse_direction(match[2] + ".md", int(match[3]), spec_format._decode(path, blob))
            if record["status"] not in {"confirmed", "applied"} or "slice_plan" not in record:
                continue
            src = record["slice_plan"]["source"]
            if (src["repo"].casefold(), src["component_root"]) == (
                    plan["source"]["repo"].casefold(), plan["source"]["component_root"]):
                raise ValueError(f"slice target already belongs to Specs project {match[1]}")


def _direction_approval(repo: Path, project: str, path: str, oid: str, gh: Gh) -> dict:
    """Find the reviewed project head whose owner merge introduced this exact D blob."""
    intro = None
    for commit in _git_text(repo, "log", "--first-parent", "--full-history", "--format=%H", "main", "--", path).splitlines():
        if _tree_entries(repo, commit, path).get(path, (None, None))[1] != oid:
            break
        intro = commit
    parents = _git_text(repo, "rev-list", "--parents", "-n", "1", intro, "--").split() if intro else []
    if len(parents) != 3 or _tree_entries(repo, parents[2], path).get(path, (None, None))[1] != oid:
        raise ValueError(f"{path}: slice direction lacks an exact reviewed Specs merge")
    facts = merged_approval(repo, project, parents[2], gh)
    if facts["merge_commit"] != intro:
        raise ValueError(f"{path}: slice direction does not match its reviewed Specs merge")
    return dict(facts, pin=parents[2])


def observe_slice_status(repo: Path, spec_repo: Path, project: str, pin: str, gh: Gh) -> dict | None:
    """Observe target authority and per-direction approval dates for a pinned STATUS view."""
    tree = spec_admission._ProjectTree(spec_repo, project, pin)
    directions = spec_admission.project_directions(tree)
    planned = [row for row in directions if "slice_plan" in row and row["status"] in {"confirmed", "applied"}]
    if not planned:
        return None
    plan = planned[-1]["slice_plan"]
    require_slice_contract(spec_repo, gh)
    default = _verified_default(repo, gh)
    _source_inputs(plan, repo, default)
    main = spec_admission._ProjectTree(spec_repo, project, "refs/heads/main")
    if f"spec/{spec_layout.OUTLINE_PATH}" not in tree.files:
        return None
    layout = spec_layout.parse(dict(spec_admission.project_spec_files(tree)))
    basis = dict(plan, edited_features=[feat.id for feat in layout.features], verify_only_features=[], transfers={})
    snapshot = _authority_snapshot(repo, default, spec_repo, tree, project, basis, gh)
    approvals = {}
    for row in planned:
        path = f"directions/{row['id']}.md"
        if row["slice_plan"]["transfers"] and tree.files[path] == main.files.get(path):
            approvals[row["id"]] = _direction_approval(spec_repo, project, f"{project}/{path}", tree.files[path][1], gh)
    return dict(snapshot, specs_approvals=approvals)


def _slice_prs(spec_repo: Path, project: str, slice_id: str, gh: Gh) -> list[tuple[dict, spec_admission._ProjectTree, str]]:
    """Return the verified target PRs that cite one slice, with the Specs tree and commit each cites."""
    marker = re.compile(rf"^ProductForge-Slice: {_SPECS_REMOTE}/{re.escape(project)}/{slice_id}@([0-9a-f]{{40}})$", re.M)
    api = f"repos/{_TARGET_REMOTE}/pulls"
    rows = _pages(gh("--paginate", "--slurp", "-X", "GET", api, "-f", "state=all", "-f", "base=main", "-F", "per_page=100"))
    matching = []
    for entry in rows:
        body = entry.get("body")
        if not isinstance(body, str) or not (citation := marker.search(body)):
            continue
        if sum(line.startswith("ProductForge-Slice:") for line in body.splitlines()) != 1:
            raise ValueError(f"slice {slice_id} has ambiguous target PR citations")
        exact = spec_admission._ProjectTree(spec_repo, project, citation[1])
        if (not _ancestor(spec_repo, citation[1], "refs/heads/main")
                or not any(item.get("slice_plan", {}).get("slice_id") == slice_id
                           for item in spec_admission.project_directions(exact))):
            raise ValueError(f"slice {slice_id} has an invalid Specs PR citation")
        number = entry.get("number")
        if type(number) is not int or number < 1:
            raise ValueError("invalid target PR number in slice disposition")
        facts = gh(f"{api}/{number}")
        if not isinstance(facts, dict) or facts.get("number") != number or facts.get("body") != body:
            raise ValueError(f"could not verify current target PR facts for slice {slice_id}")
        base = facts.get("base")
        if (not isinstance(base, dict) or base.get("ref") != "main" or not isinstance(base.get("repo"), dict)
                or str(base["repo"].get("full_name", "")).casefold() != _TARGET_REMOTE.casefold()):
            raise ValueError(f"slice {slice_id} PR must target the verified default branch")
        matching.append((facts, exact, citation[1]))
    return matching


def _require_unmerged_slice(spec_repo: Path, project: str, slice_id: str, gh: Gh) -> None:
    for pr, _, _ in _slice_prs(spec_repo, project, slice_id, gh):
        if pr.get("merged") is True:
            raise ValueError(f"slice {slice_id} is already implemented on the default branch; start a new slice")
        if pr.get("merged") is not False:
            raise ValueError(f"could not verify target merge status for slice {slice_id}")


def _previous_slice(repo: Path, default: str, spec_repo: Path, project: str, tree: spec_admission._ProjectTree,
                    plan: slice_plan.SlicePlan, gh: Gh, *, abandonment: dict | None = None) -> None:
    """Prove prior disposition, or withdrawal before writing an abandonment Outline."""
    directions = spec_admission.project_directions(tree)
    prior = [row for row in directions if "slice_plan" in row and row["status"] in {"confirmed", "applied"}
             and (row["slice_plan"]["slice_id"] == plan["slice_id"] and row["n"] < abandonment["n"] if abandonment else
                  int(row["slice_plan"]["slice_id"][2:]) < int(plan["slice_id"][2:]))]
    if not prior:
        if abandonment:
            raise ValueError("abandonment must name a previously approved transfer")
        return
    previous = max(prior, key=lambda row: (int(row["slice_plan"]["slice_id"][2:]), row["n"]))
    previous_plan = previous["slice_plan"]
    old_id = previous_plan["slice_id"]
    component = plan["source"]["component_root"]
    if (previous_plan["source"]["component_root"] != component
            or previous_plan["source"]["repo"].casefold() != plan["source"]["repo"].casefold()):
        raise ValueError("slice project cannot switch its canonical target")
    approved_tree = spec_admission._ProjectTree(spec_repo, project, "refs/heads/main")
    direction_path = f"directions/{previous['id']}.md"
    if direction_path not in approved_tree.files or approved_tree.blob(direction_path) != tree.blob(direction_path):
        raise ValueError(f"previous slice {old_id} has no matching approved disposition record")
    matching = _slice_prs(spec_repo, project, old_id, gh)
    restore = abandonment or (previous if "abandoned" in previous else None)
    if restore:
        if ((not abandonment and restore["status"] != "applied") or
                any(pr.get("state") != "closed" or pr.get("merged") is not False for pr, _, _ in matching)):
            raise ValueError(f"previous slice {old_id} abandonment is not yet verified")
        branch = f"refs/heads/{component}"
        stream = f"refs/heads/dev/{component.split('/')[-1].lower()}"
        _direction_approval(spec_repo, project, f"{project}/{direction_path}", approved_tree.files[direction_path][1], gh)
        originals = [row for row in prior if row["slice_plan"]["slice_id"] == old_id and "abandoned" not in row]
        if not originals or (abandonment and "abandoned" in previous):
            raise ValueError(f"previous slice {old_id} has no outstanding transfer to abandon")
        original = max(originals, key=lambda row: row["n"])["slice_plan"]
        if set(restore["abandoned"]) != original["transfers"].keys():
            raise ValueError(f"previous slice {old_id} abandonment must restore all and only the original transfers")
        paths = original["target_paths"]
        default_files = _tree_entries(repo, default, *paths)
        for ref in (branch, stream):
            if _git(repo, "--no-replace-objects", "rev-parse", "--verify", ref).returncode != 0:
                raise ValueError(f"previous slice {old_id} abandonment needs verified integration and stream branches")
            if _tree_entries(repo, ref, *paths) != default_files:
                raise ValueError(f"previous slice {old_id} abandonment still differs from default in candidate paths")
        for pr, _, _ in matching:
            head = pr.get("head")
            candidate = head.get("sha") if isinstance(head, dict) else None
            if (not isinstance(candidate, str) or not _SHA.fullmatch(candidate)
                    or _git(repo, "--no-replace-objects", "cat-file", "-t", candidate).stdout != b"commit\n"
                    or any(_ancestor(repo, candidate, ref) for ref in (branch, stream))):
                raise ValueError(f"previous slice {old_id} candidate may still ride a later target merge")
        restored = restore["slice_plan"]
        snapshot = _authority_snapshot(repo, default, spec_repo, approved_tree, project, restored, gh)
        if any(snapshot["features"][fid]["authority"] != intent or original["transfers"][fid] == intent
               or (not abandonment and spec_format.feature_authority(approved_tree, fid)["authority"] != intent)
               for fid, intent in restored["transfers"].items()):
            raise ValueError(f"previous slice {old_id} abandonment does not restore effective intent")
        return
    if len(matching) != 1:
        raise ValueError(f"previous slice {old_id} requires one verified target PR or reviewed abandonment")
    pr, approved, approved_pin = matching[0]
    who, merge = pr.get("merged_by"), pr.get("merge_commit_sha")
    if (pr.get("merged") is not True or not isinstance(who, dict) or who.get("type") != "User"
            or str(who.get("login", "")).casefold() != _HUMAN_OWNER.casefold()
            or not isinstance(merge, str) or not _SHA.fullmatch(merge) or not _ancestor(repo, merge, default)):
        raise ValueError(f"previous slice {old_id} was not owner-merged to the verified default branch")
    snapshot = _authority_snapshot(repo, default, spec_repo, approved, project, previous_plan, gh)
    for fid in set(previous_plan["edited_features"]) | previous_plan["transfers"].keys():
        row = spec_format.feature_authority(approved, fid)
        current = snapshot["features"][fid]
        if not row or current["authority"] != row["authority"] or (
                row["authority"] == "specs" and current.get("ref") != f"Specs@{approved_pin}"):
            raise ValueError(f"previous slice {old_id} authority drift for {fid}")


def _converged_slice(tree: spec_admission._ProjectTree, main: spec_admission._ProjectTree, row: dict,
                     files: list[tuple[str, bytes]], source: dict) -> dict:
    pin = tree.pin
    cycles = spec_admission.project_cycles(tree)
    current = spec_admission.require_approved_outline(tree)
    latest = max(cycles, key=lambda rec: rec["cycle"], default=None)
    basis = latest.get("inputs", {}).get("slice", {}) if latest else {}
    plan = row["slice_plan"]
    direction_path = f"directions/{row['id']}.md"
    review = latest.get("integrated", {}).get("pins", {}) if latest else {}
    final = latest.get("final_commit") if latest else None
    if (not latest or latest["decision"] != "converged"
            or latest["integrated"]["verdict"] != "pass" or latest["outline_approval"] != current["id"]
            or latest["integrated"]["digest"] != latest["digest"]
            or basis.get("slice_id") != plan["slice_id"] or basis.get("direction_id") != row["id"]
            or basis.get("plan_blob") != tree.files[direction_path][1] or basis.get("source") != plan["source"]
            or review.get("outline_approval") != current["id"]
            or any(review.get("directions", {}).get(did) != tree.files[f"directions/{did}.md"][1]
                   for did in (row["id"], current["id"]))
            or latest.get("final", {}).get("digest") != latest["digest"] or not final
            or not _ancestor(tree.repo, latest["base_commit"], final) or not _ancestor(tree.repo, final, pin)):
        raise ValueError("slice BUILD requires exact scoped convergence at the approved Specs head")
    slice_plan.check_cycle_diff(tree, pin, latest, cycles, plan)
    reached = slice_plan.writable_features(plan) | set(plan["verify_only_features"])
    digest = gate._digest(files)
    for candidate in (tree, main):
        spec_admission.require_no_blocking_questions(candidate, reached)
        if gap := spec_admission.review_gap(candidate, latest, digest):
            raise ValueError(f"slice BUILD requires the final review of the approved Specs head: {gap}")
    required = slice_plan.writable_features(plan) | plan["spec_scope"]["verify"].keys()
    prior = spec_scope.summarize_prior_cycles(sorted(required), cycles, outline_approval=current["id"],
                                              current_cycle=latest["cycle"])["prior_pass_records"]
    by_cycle = {rec["cycle"]: rec["inputs"].get("slice", {}) for rec in cycles}
    evidence = basis["evidence"]

    def has_pass(fid: str) -> bool:
        if fid in latest["features"]:
            return latest["features"][fid]["result"] == "pass" and fid in latest["merged"]
        if fid not in prior or fid in latest["detail"]["changed_features"]:
            return False
        previous = by_cycle[prior[fid]["cycle"]]
        return (all(previous.get(key) == basis[key] for key in ("plan_blob", "source"))
                and previous["evidence"].get(fid) == evidence.get(fid))

    if not all(map(has_pass, required)):
        raise ValueError("slice BUILD requires current verified passes for every selected feature")
    for packet in (latest["integrated"], latest["final"]):
        rows = packet.get("preservation", [])
        if len(rows) != len(plan["preserve"]) or any(verdict["status"] != "supported" or verdict["path"] != item["evidence"]["path"]
                or not 1 <= verdict["line"] <= evidence.get(item["feature"], {}).get(verdict["path"], {}).get("lines", 0)
                for item, verdict in zip(plan["preserve"], rows)):
            raise ValueError("slice BUILD requires supported preservation at the reviewed source pin")
    if (evidence.keys() != reached or any(item["evidence"]["path"] not in evidence[item["feature"]] for item in plan["preserve"])
            or any(source_pin.evidence_manifest(source, paths) != paths for paths in evidence.values())
            or gate._digest(spec_admission.project_spec_files(spec_admission._ProjectTree(tree.repo, tree.project, final)))
            != latest["digest"]):
        raise ValueError("slice BUILD requires exact reviewed snapshot and preservation evidence")
    return latest


def _require_current_slice(tree: spec_admission._ProjectTree, main: spec_admission._ProjectTree, row: dict) -> None:
    path = f"directions/{row['id']}.md"
    # The selector rejects both a superseded plan and a later withdrawal of the same slice.
    slice_plan.select_plan(spec_admission.project_directions(main), row["id"], stage="build")
    if main.files.get(path) != tree.files[path] or main.spec_entries() != tree.spec_entries():
        raise ValueError("slice BUILD requires the same plan and spec tree on verified Specs main")


def _require_cited_excerpts(repo: Path, project: str, base: str, cycle: dict, files: list[tuple[str, bytes]]) -> None:
    from productforge.spec_graph import external_pointers

    if pointers := external_pointers(dict(files)):
        reviewed = spec_references.cited_excerpts(repo, project, cycle["inputs"].get("contract_commit", ""), pointers)
        commit = _git_text(repo, "rev-parse", "--verify", f"{base}^{{commit}}")
        if reviewed.keys() != pointers or reviewed != spec_references.cited_excerpts(repo, project, commit, pointers):
            raise ValueError("Cited external rules changed at the BUILD base; review the current excerpts in a new Cycle")


def _require_current_review(spec_repo: Path, project: str, pin: str, repo: Path, base: str, *,
                            reached: set[str] | None = None) -> None:
    tree = spec_admission._ProjectTree(spec_repo, project, pin)
    spec_admission.require_approved_outline(tree)
    main = spec_admission._ProjectTree(spec_repo, project, "refs/heads/main", missing_ok=True)
    cycles = spec_admission.project_cycles(tree)
    latest = cycles[-1] if cycles else None
    if not latest or latest["decision"] != "converged":
        raise ValueError("BUILD requires a converged Cycle with a passed final review of the pinned Specs")
    files = spec_admission.project_spec_files(tree)
    digest = gate._digest(files)
    for candidate in (tree, main):
        spec_admission.require_no_blocking_questions(candidate, reached)
        if gap := spec_admission.review_gap(candidate, latest, digest):
            raise ValueError(f"BUILD requires the final review of the approved Specs head: {gap}")
    _require_cited_excerpts(repo, project, base, latest, files)


def _slice_build(spec_repo: Path, project: str, pin: str, main_pin: str, scope_ref: str, target: dict, base_pin: dict,
                 default_pin: dict, cap: int, gh: Gh) -> tuple[dict, dict]:
    repo, checkout = Path(target["repo"]), Path(target["integration_worktree"])
    if _absolute(default_pin["repo"], "target_default.repo") != repo:
        raise ValueError("target_default repo differs from the integration target")
    head = base_pin["commit"].lower()
    default = _verified_default(repo, gh, default_pin["commit"].lower())
    if not _ancestor(repo, default, head):
        raise ValueError("verified default-branch snapshot must be an ancestor of the integration base; sync and re-pin")
    if (_git_text(checkout, "rev-parse", "HEAD") != head
            or _git(checkout, "status", "--porcelain", "--untracked-files=all", check=True).stdout):
        raise ValueError("slice BUILD requires the exact clean integration HEAD")
    tree = spec_admission._ProjectTree(spec_repo, project, pin)
    directions = spec_admission.project_directions(tree)
    row = slice_plan.select_plan(directions, scope_ref, stage="build")
    plan = row["slice_plan"]
    main = spec_admission._ProjectTree(spec_repo, project, main_pin)
    _require_current_slice(tree, main, row)
    _require_unmerged_slice(spec_repo, project, plan["slice_id"], gh)
    slice_plan.check_cap(plan, cap)
    slice_plan.check_retained_changes(tree, row)
    _check_slice_owner(spec_repo, project, plan)
    _previous_slice(repo, default, spec_repo, project, tree, plan, gh)
    if plan["source"]["component_root"] != target["integration_branch"]:
        raise ValueError("slice source component and BUILD target differ")
    source = _source_inputs(plan, repo, head)
    if _tree_entries(repo, source["commit"], *source["paths"]) != _tree_entries(repo, head, *source["paths"]):
        raise ValueError("BUILD base changed admitted source trees; re-pin and confirm the slice")
    _require_component_paths(plan, repo, head)
    all_files = spec_admission.project_spec_files(tree)
    failures = spec_format._outline_failures(all_files)
    from productforge import spec_graph_inputs
    graph = spec_graph_inputs.inputs(dict(all_files), spec_graph_inputs.committed_adrs(spec_repo, project, pin), project)
    failures.extend(spec_graph_inputs.location(p) for p in graph.check()[0] if p.rule == "a")
    gate._check_specs(all_files, failures)
    if failures:
        raise ValueError("invalid slice specification: " + "; ".join(dict.fromkeys(failures)))
    latest = _converged_slice(tree, main, row, all_files, source)
    _require_cited_excerpts(repo, project, head, latest, all_files)
    features = slice_plan.writable_features(plan)
    snapshot = _authority_snapshot(repo, default, spec_repo, tree, project, plan, gh)
    chosen = {}
    obligations = plan["change"] + plan["preserve"]
    layout = spec_layout.parse(dict(all_files))
    for fid in sorted(features):
        intent = spec_format.feature_authority(tree, fid)
        active = snapshot["features"][fid]["authority"]
        if not intent or intent["authority"] != plan["transfers"].get(fid, active):
            raise ValueError(f"{fid}: approved feature intent does not match effective authority and transfer")
        if fid in plan["transfers"] and active == plan["transfers"][fid]:
            raise ValueError(f"{fid}: declared transfer does not change effective authority")
        if snapshot["features"][fid]["locator"] is None:
            raise ValueError(f"{fid}: effective target authority needs a pinned local locator")
        req_blobs = [(path, tree.blob(f"spec/{path}")) for path in layout.req_files(fid)]
        criteria = parse_acceptance(req_blobs) if req_blobs else {}
        reqs = {req for item in obligations if item["feature"] == fid for req in item.get("requirements", [])}
        if reqs - {ac["req"] for ac in criteria.values()}:
            raise ValueError(f"{fid}: plan names requirements outside the feature's final acceptance criteria")
        if fid not in plan["transfers"] and active == "specs" and not reqs:
            raise ValueError(f"{fid}: a cumulative Specs contract requires exact REQ obligations")
        selected = {cid: ac for cid, ac in criteria.items()
                    if not reqs or fid in plan["transfers"] or active == "target" or ac["req"] in reqs}
        if not selected or chosen.keys() & selected.keys():
            raise ValueError(f"{fid}: missing or duplicate exact acceptance obligations")
        chosen.update(selected)
    for item in plan["preserve"]:
        if item["feature"] in plan["verify_only_features"]:
            reqs = set(item.get("requirements", []))
            if not reqs or reqs - {ac["req"] for ac in chosen.values()}:
                raise ValueError("BUILD preservation of a verify-only feature needs approved criteria in a touched feature")
    binding = {"scope_ref": row["id"], "plan": plan, "cap": cap, "criteria": chosen,
               "source": source, "specs_commit": pin}
    return binding, snapshot


def _opted_layout(specs: Path, project: str, pin: str) -> spec_layout.SpecLayout | None:
    tree = spec_admission._ProjectTree(specs, project, pin)
    if f"spec/{spec_layout.OUTLINE_PATH}" not in tree.files:
        return None
    layout = spec_layout.parse(dict(spec_admission.project_spec_files(tree)))
    return layout if layout.sliced else None


def _pure_fix(draft: dict, target: dict, target_pin: dict, default_pin: dict, specs: Path,
              project: str, pin: str, layout: spec_layout.SpecLayout, gh: Gh) -> dict:
    repo = Path(target["repo"])
    if _absolute(default_pin["repo"], "target_default.repo") != repo:
        raise ValueError("target_default repo differs from the integration target")
    default = _verified_default(repo, gh, default_pin["commit"].lower())
    if not _ancestor(repo, default, target_pin["commit"].lower()):
        raise ValueError("verified default-branch snapshot must be an ancestor of the integration base")
    cited = {int(match[1]) for item in draft["acceptance_criteria"] if (match := _AC_ID.fullmatch(item["criterion_id"]))}
    rows = [feat for feat in layout.features if any(feat.band[0] <= req <= feat.band[1] for req in cited)]
    if not cited or any(not any(feat.band[0] <= req <= feat.band[1] for feat in rows) for req in cited):
        raise ValueError("pure fix must cite acceptance criteria owned by mapped features")
    tree = spec_admission._ProjectTree(specs, project, pin)
    basis = {"source": {"component_root": target["integration_branch"]}, "edited_features": [feat.id for feat in rows],
             "verify_only_features": [], "transfers": {}, "preserve": []}
    snapshot = _authority_snapshot(repo, default, specs, tree, project, basis, gh)
    if any(row.get("ref") != f"Specs@{pin}" for row in snapshot["features"].values()):
        raise ValueError("pure fix must use the exact effective Specs pin, not a pending or target-owned change contract")
    return snapshot


def _sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish(directory: Path, records: dict[str, dict]) -> None:
    # The caller holds the allocation lock. Publish the whole Work directory
    # at once, so no reader can see a proper revision with only some files.
    with TemporaryDirectory(prefix=".admission-", dir=directory.parent) as staging:
        pending = Path(staging) / directory.name
        revision = pending / f"r{_REVISION}"
        revision.mkdir(parents=True, mode=0o700)
        for name, record in records.items():
            with (revision / f"{name}.json").open("xb") as file:
                file.write(canonical(record))
                file.flush()
                os.fsync(file.fileno())
        _sync_directory(revision)
        _sync_directory(pending)
        if os.path.lexists(directory):
            raise ValueError(f"refusing to overwrite existing Work {directory.name}")
        pending.rename(directory)
        try:
            _sync_directory(directory.parent)
        except OSError as error:
            raise ValueError(f"Work {directory.name} was published but its durability is unconfirmed; use show before retrying") from error


def _spec_fields(content: dict, method_id: str, team: dict, contract: core.AdoptedCore,
                 specs: Path, project: str, pin: str, *, base: Path) -> tuple[dict, list[dict], int | None]:
    props = contract.schema("WorkSpec")["properties"]
    value = content.get("constraints", "")
    if not isinstance(value, str) or len(value) > props["constraints"]["maxLength"]:
        raise ValueError("constraints must be a JSON string within the Core length limit")
    data = _constraint_data(value or None)
    inputs, features, consumed = spec_admission.validate_project_inputs(
        data, method_id, specs, project, pin,
        graph_node_limit=contract.limits["max_graph_nodes"], criteria_limit=props["acceptance_criteria"]["maxItems"],
        parallel_limit=team["max_parallel_branches"],
        slice_cap=_cap(base) if "scope_ref" in data else None,
    )
    bootstrap = inputs.pop("bootstrap", False)
    segments = spec_admission.segment_cap(method_id, inputs["mode"], team["continuation"]["max_segments"], consumed,
                                          bootstrap=bootstrap, final_retry=inputs.pop("final_retry", False))
    criteria = spec_admission.criterion_rows(method_id, features)
    if method_id == "spec_cycle":
        work_records.require_cycle_assessment_capacity(contract, criteria, _REVISION, segments or 1)
    return inputs, criteria, segments


def spec_criteria(draft: dict, project: str, *, root: Path | None = None) -> dict:
    """Preview the exact criteria IDs and default segment cap without allocating a Work."""
    project = config.validate_project_id(project)
    if not isinstance(draft, dict) or (draft.get("target_kind"), draft.get("target_name")) != ("team", "spec"):
        raise ValueError("criteria preview requires a Team spec draft")
    base = config.repo_root() if root is None else Path(root).resolve()
    op = base / "Operations/ProductForge"
    team = registry.load_registry(op_root=op).teams["spec"]
    content, method_id = spec_admission.draft_content(draft, team)
    _, _, pin = _pins(content, spec_team=True)
    specs = (base / "Vaults/Specs").resolve()
    _spec_target(specs, project, base, pin)
    _default_pin(content, required=False)
    contract = core.load_adopted_core(base / "Core", op / "config/core-adoption.json")
    _, criteria, cap = _spec_fields(content, method_id, team, contract, specs, project, pin, base=base)
    return {"acceptance_criteria": [{"criterion_id": row["criterion_id"]} for row in criteria],
            **({"continuation_policy": {"max_segments": cap}} if cap is not None else {})}


def _make_workspec(content: dict, work_id: str, contract: core.AdoptedCore, *, evaluator: str | None = None) -> dict:
    schema = contract.schema("WorkSpec")
    pins = dict(contract.pins("kernel"), schema_version=schema["x-agentfabric-contract"]["profile_version"])
    spec = work.admit_draft(content, work_id=work_id, work_spec_revision=_REVISION, owner_operation_id=_OWNER,
                           admission_receipt_id=core.core_id(f"{work_id}.r{_REVISION}.admission", "pf-admission"), pins=pins)
    try:
        jsonschema.Draft202012Validator(schema).validate(spec)
    except jsonschema.ValidationError as error:
        raise ValueError(f"WorkSpec schema violation at {error.json_path}: {error.message}") from error
    if len(canonical(spec)) > schema["x-agentfabric-contract"]["max_bytes"]:
        raise ValueError("WorkSpec exceeds the live Core size limit")
    if evaluator is not None:
        work_records.require_build_assessment_capacity(contract, spec, evaluator)
    return spec


def admit(draft: dict, project: str, *, target: dict | None = None, work_id: str | None = None,
          root: Path | None = None, gh: Gh = _gh, replacement: tuple[str, str] | None = None) -> dict:
    """Validate a Director draft and publish revision 1; no Git mutations.

    Inject ``gh`` as an adapter receiving ``gh api`` arguments and returning
    decoded JSON. Checkout paths and shorthand input pins stay in the receipt's
    local resolution, not in the Core WorkSpec.
    """
    project = config.validate_project_id(project)
    base = config.repo_root() if root is None else Path(root).resolve()
    config.work_dir(f"pf.{project}.b1", base)  # also checks the derived ID length
    if work_id is not None:
        directory = config.work_dir(work_id, base)
        if not work_id.startswith(f"pf.{project}.b"):
            raise ValueError("work_id does not belong to the supplied project")
        if os.path.lexists(directory):
            raise ValueError(f"refusing to overwrite existing Work {work_id}")
    if not isinstance(draft, dict) or (draft.get("target_kind"), draft.get("target_name")) not in (
        ("team", "build"), ("team", "spec"), ("team", "build_plan"),
    ):
        raise ValueError("ProductForge admits only team/build, team/build_plan or team/spec")
    name = draft["target_name"]
    op_root = base / "Operations/ProductForge"
    reg = registry.load_registry(op_root=op_root)
    team, team_digest = team_snapshot(reg, name)
    content, method_id = spec_admission.draft_content(draft, team["team"]) if name == "spec" else (draft, name)
    build_inputs = {}
    planned = None
    spec_pin, target_pin, sha = _pins(content, spec_team=name == "spec")
    specs = (base / "Vaults/Specs").resolve()
    if name == "build":
        content = dict(draft, acceptance_criteria=_criteria(draft, specs, project, sha))
        if errors := work.validate_draft(content, work_id=work_id):
            raise ValueError("invalid draft: " + "; ".join(errors))
        build_inputs = constraints(draft.get("constraints"))
        refs = [ref for ref in draft["input_references"] if ref.get("artifact_id") == "build-plan"]
        if refs or ("scope_ref" not in build_inputs
                    and (build_inputs.get("change_level"), build_inputs.get("max_tasks")) != ("none", 1)):
            if len(refs) != 1:
                raise ValueError("BUILD requires one authorized plan reference, a slice scope_ref, "
                                 "or change_level none with max_tasks 1")
            planned = refs[0]
        method = team["team"]["method"]
        ref = {"owner_operation_id": _OWNER, "method_id": method["method_id"],
               "method_version": core.semver(method["method_version"])}
        if draft.get("method_contract_ref", ref) != ref:
            raise ValueError("method_contract_ref does not match the build Team method")
    if name == "build_plan":
        from productforge.build_plan import request

        refs = [ref for ref in draft["input_references"] if ref.get("artifact_id") == "build-plan"]
        planned = refs[0] if len(refs) == 1 else None
        if (draft != request(draft.get("objective"), spec_pin, target_pin, planned)
                or work.validate_draft(draft, work_id=work_id)):
            raise ValueError("invalid fixed BUILD planning draft")
        if _opted_layout(specs, project, sha):
            raise ValueError("build_plan is not available for slice projects")
    opted_layout = _opted_layout(specs, project, sha) if name == "build" and "scope_ref" not in build_inputs else None
    if planned is not None and (opted_layout or "scope_ref" in build_inputs):
        raise ValueError("Slice BUILD cannot use a build plan")
    if opted_layout and build_inputs.get("change_level") != "none":
        raise ValueError("an opted-in feature layout requires scope_ref for a BUILD change")
    default_pin = _default_pin(content, required="scope_ref" in build_inputs or opted_layout is not None)
    contract = core.load_adopted_core(base / "Core", op_root / "config/core-adoption.json")
    bindings = registry.scope_bindings(reg.bindings, team["roles"])
    resolution = {"project": project, "team": team, "team_digest": team_digest,
                  "role_bindings": {"version": 1, "roles": dict(bindings.roles)},
                  "role_bindings_digest": bindings.digest, "model_guide": reg.guide_text,
                  "specs_repo": str(specs), "input_pins": {"specs": spec_pin}}
    if name == "spec":
        if target is not None:
            raise ValueError("Team spec uses its resolved Specs project worktree, not a build target")
        resolution["target"] = _spec_target(specs, project, base, sha)
        inputs, criteria, cap = _spec_fields(content, method_id, team["team"], contract, specs, project, sha, base=base)
        spec_admission.require_criteria(content.get("acceptance_criteria"), criteria, method_id)
        content["acceptance_criteria"] = criteria
        if errors := work.validate_draft(content, work_id=work_id):
            raise ValueError("invalid draft: " + "; ".join(errors))

    policy = content.get("continuation_policy")
    limits = registry.continuation_limits(team["team"], method_id)
    if policy is not None and (policy["max_segments"] > limits["max_segments"]
                               or policy["max_repeated_gap_assessments"] > limits["max_repeated_gaps"]):
        raise ValueError(f"continuation_policy may not exceed {name} Team limits")
    if name == "spec":
        from productforge.work_methods import SPEC_CAPABILITIES

        spec_admission.cap_policy(content, method_id, inputs["mode"], cap)
        resolution["definition"] = registry.resolve_team(name, SPEC_CAPABILITIES, method_id=method_id, registry=reg)
        if references := spec_references.pin_contract_references(base, project):
            inputs["contract_references"] = references
        if "slice" in inputs:
            plan = inputs["slice"]["plan"]
            if plan["source"]["repo"].casefold() != _TARGET_REMOTE.casefold():
                raise ValueError("#50 blocks external slice Admission")
            resolution["slice_contract_commit"] = require_slice_contract(specs, gh)
            default = _verified_default(base, gh)
            inputs["source"] = _source_inputs(plan, base, default)
            tree = spec_admission._ProjectTree(specs, project, sha)
            _check_slice_owner(specs, project, plan)
            selected = slice_plan.select_plan(spec_admission.project_directions(tree), inputs["scope_ref"])
            _previous_slice(base, default, specs, project, tree, plan, gh,
                            abandonment=selected if "abandoned" in selected else None)
            if "abandoned" not in selected:
                _require_unmerged_slice(specs, project, plan["slice_id"], gh)
            inputs["authority_snapshot"] = _authority_snapshot(base, default, specs, tree, project, plan, gh,
                                                               drafting=method_id == "spec_outline")
        resolution["method_inputs"] = inputs
    else:
        from productforge import build_method, build_plan_method

        capabilities = build_plan_method.CAPABILITIES if name == "build_plan" else build_method.CAPABILITIES
        resolution["definition"] = registry.resolve_team(name, capabilities, registry=reg)
        resolution["target"] = _target(target, target_pin, project, base, _git_root(specs))
        if name == "build_plan":
            from productforge.build_plan import exact_head, github_repo

            exact_head(resolution["target"], target_pin["commit"].lower())
            resolution["github_repo"] = github_repo(resolution["target"])
        if default_pin is not None and resolution["target"]["kind"] != "agentfabric":
            raise ValueError("#50 blocks external slice Admission")
        resolution["input_pins"]["target"] = target_pin
        if default_pin is None:
            contract_base = spec_references.SOURCE_REF
            if resolution["target"]["kind"] == "agentfabric":
                contract_base = target_pin["commit"].lower()
                resolution["page_roots"] = _page_roots(resolution["target"], contract_base)
            _require_current_review(specs, project, sha, base, contract_base)
        elif opted_layout:
            resolution["authority_snapshot"] = _pure_fix(
                draft, resolution["target"], target_pin, default_pin, specs, project, sha, opted_layout, gh,
            )
            resolution["input_pins"]["target_default"] = default_pin
            _require_current_review(specs, project, sha, base, target_pin["commit"].lower(),
                                    reached=set(resolution["authority_snapshot"]["features"]))
        else:
            if build_inputs["change_level"] == "none":
                raise ValueError("an authoritative pure fix uses the active Specs pin without scope_ref")
            resolution["slice_contract_commit"] = require_slice_contract(specs, gh)
            binding, snapshot = _slice_build(
                specs, project, sha, resolution["slice_contract_commit"], build_inputs["scope_ref"],
                resolution["target"], target_pin, default_pin, _cap(base), gh,
            )
            selected = {row["criterion_id"].upper(): row["description"] for row in content["acceptance_criteria"]}
            if selected != {cid: description(row) for cid, row in binding["criteria"].items()}:
                raise ValueError("slice BUILD acceptance_criteria must be the exact approved AC set")
            resolution["input_pins"]["target_default"] = default_pin
            resolution["method_inputs"] = {"scope_ref": binding["scope_ref"], "slice": binding}
            resolution["authority_snapshot"] = snapshot
        resolution["specs_approval"] = merged_approval(specs, project, sha, gh)
    content = dict(content, input_references=[
        _artifact_reference(ref, project, sha if ref is spec_pin else ref["commit"].lower())
        if ref is spec_pin or ref is target_pin or ref is default_pin else ref for ref in content["input_references"]
    ])

    with admission_lock(base):
        if name == "spec":
            assert_spec_head(resolution["target"], sha)
        if work_id is None:
            n = 1
            while os.path.lexists(config.work_dir(f"pf.{project}.b{n}", base)):
                n += 1
            work_id = f"pf.{project}.b{n}"
        directory = config.work_dir(work_id, base)
        if os.path.lexists(directory):
            raise ValueError(f"refusing to overwrite existing Work {work_id}")
        if planned is not None:
            from productforge.build_plan import check_draft

            resolution["planned"] = check_draft(base, project, draft, resolution["target"], planned,
                                                  _gh if gh is None else gh, replacement)
        elif replacement is not None:
            raise ValueError("Replacement is only for a stopped planned Work")
        spec = _make_workspec(content, work_id, contract, evaluator=(resolution["definition"]["evaluator_executor_id"]
                                                                    if name == "build" else None))
        for predecessor in spec.get("after_work_ids", ()):
            if show(predecessor, root=base)["verification_errors"]:
                raise ValueError(f"after_work_ids predecessor {predecessor!r} has an invalid admission")
        receipt = work.admission_receipt(spec, draft=draft, resolution=resolution,
                                         admitted_at=datetime.now(UTC), actor="productforge.admission")
        _publish(directory, {"draft": draft, "workspec": spec, "receipt": receipt})
    return {"work_id": work_id, "revision": _REVISION, "spec_digest": spec["spec_digest"]}


@contextmanager
def admission_lock(root: Path | None = None):
    parent = config.work_root(root)
    if parent.resolve() != parent:
        raise ValueError("Work State path must not traverse symlinks")
    parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(parent / ".admission.lock", os.O_WRONLY | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def show(work_id: str, *, root: Path | None = None, revision: int = _REVISION) -> dict:
    """Read an immutable admission and verify its local record and receipt."""
    base = config.repo_root() if root is None else Path(root).resolve()
    directory = config.work_revision_dir(work_id, revision, base)
    if not directory.is_dir() or directory.resolve() != directory:
        raise ValueError(f"no admitted Work {work_id} at revision {revision}")
    draft, spec, receipt = (_read(directory / f"{name}.json") for name in ("draft", "workspec", "receipt"))
    errors = work.verify_admission(spec, receipt)
    if isinstance(spec, dict) and (spec.get("work_id"), spec.get("work_spec_revision"), spec.get("owner_operation_id")) != (
        work_id, revision, _OWNER
    ):
        errors.append("WorkSpec identity does not match its State location and owner")
    if isinstance(receipt, dict) and receipt.get("draft_digest") != core.core_digest(draft):
        errors.append("receipt draft_digest does not match the stored draft")
    return {"draft": draft, "workspec": spec, "receipt": receipt, "verification_errors": errors}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    submit = commands.add_parser("admit", help="check and publish a draft")
    submit.add_argument("--draft", type=Path, required=True)
    submit.add_argument("--project", required=True)
    submit.add_argument("--work-id")
    submit.add_argument("--target-kind", choices=("agentfabric", "external"))
    submit.add_argument("--integration-worktree")
    submit.add_argument("--integration-branch", help="defaults to pf/<project> for external targets")
    submit.add_argument("--task-branch-prefix", help="defaults to wt/<integration-branch>/")
    submit.add_argument("--worktree-root")
    preview = commands.add_parser("criteria", help="preview SPEC criterion IDs and continuation cap at the draft pin")
    preview.add_argument("--draft", type=Path, required=True)
    preview.add_argument("--project", required=True)
    commands.add_parser("slice-contract", help="observe whether SpecHub main permits slice writes")
    inspect = commands.add_parser("show", help="read and verify the stored admission")
    inspect.add_argument("work_id")
    inspect.add_argument("--revision", type=int, default=_REVISION)
    try:
        args = parser.parse_args(argv)
        if args.command == "admit":
            draft = _read(args.draft)
            target = None
            if isinstance(draft, dict) and draft.get("target_name") in {"build", "build_plan"}:
                _, pin, _ = _pins(draft)
                branch = args.integration_branch
                if branch is None and args.target_kind == "external":
                    branch = f"pf/{args.project}"
                prefix = f"wt/{branch}/" if args.task_branch_prefix is None else args.task_branch_prefix
                target = {"kind": args.target_kind, "repo": pin["repo"], "integration_worktree": args.integration_worktree,
                          "integration_branch": branch, "task_branch_prefix": prefix, "worktree_root": args.worktree_root}
            elif any(value is not None for value in (args.target_kind, args.integration_worktree, args.integration_branch,
                                                    args.task_branch_prefix, args.worktree_root)):
                raise ValueError("BUILD target options are not allowed for Team spec")
            print(json.dumps(admit(draft, args.project, target=target, work_id=args.work_id), ensure_ascii=False))
        elif args.command == "criteria":
            print(json.dumps(spec_criteria(_read(args.draft), args.project), ensure_ascii=False))
        elif args.command == "slice-contract":
            print(json.dumps({"specs_main": require_slice_contract(config.repo_root() / "Vaults/Specs", _gh)}))
        else:
            record = show(args.work_id, revision=args.revision)
            print(json.dumps(record, ensure_ascii=False))
            if record["verification_errors"]:
                return 1
    except (OSError, ValueError, subprocess.TimeoutExpired, RecursionError) as error:
        print(f"Admission error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
