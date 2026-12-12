"""Admit an immutable ProductForge WorkSpec, or inspect its local receipt."""

from __future__ import annotations

import argparse
from collections.abc import Callable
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
from productforge import config, registry, spec_admission, work_records
from productforge.acceptance import load_spec_files, parse_acceptance
from productforge.models import OPERATION_ID as _OWNER
from productforge.source_pin import _git

_SPECS_REMOTE = "devRestain/SpecHub"
_HUMAN_REVIEWER = "devRestain"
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
    if (data.keys() - {"change_level", "max_tasks"}
            or data.get("change_level") not in ("none", "detail", "outline", "new")):
        raise ValueError("constraints require change_level (none/detail/outline/new) and allow only max_tasks besides it")
    if "max_tasks" in data and (type(data["max_tasks"]) is not int or not 1 <= data["max_tasks"] <= MAX_BUILD_TASKS):
        raise ValueError(f"constraints.max_tasks must be between 1 and {MAX_BUILD_TASKS}")
    return data


def team_snapshot(reg: registry.Registry, team: str = "build") -> tuple[dict, str]:
    """Snapshot the Team and compute its local canonical digest for rechecking."""
    if team not in reg.teams:
        raise ValueError(f"unknown Team {team!r}")
    entry = reg.teams[team]
    candidates = entry["candidate_roles"]
    names = (entry["evaluator_role"], *candidates, *registry._internal_roles(reg.executors, candidates))
    snapshot = {"registry_version": reg.version, "team": deepcopy(entry)}
    names = (entry["manager_role"], *names,
             *(method[key] for method in entry.get("methods", [])
               for key in ("evaluator_role", "fallback_evaluator_role") if key in method))
    if "method" in entry:
        snapshot["model_guide_digest"] = reg.model_guide.digest
    snapshot["roles"] = {name: deepcopy(reg.executors.role_entries[name]) for name in names}
    return snapshot, core.core_digest(snapshot)


def registry_from_resolution(resolution: dict, op_root: Path) -> registry.Registry:
    """Recheck current definitions using the receipt's immutable selections and guide."""
    if "role_bindings" not in resolution:
        raise ValueError("Admission predates role binding snapshots; admit the Work again")
    bindings = models.parse_bindings(json.dumps(resolution["role_bindings"]))
    if bindings.digest != resolution.get("role_bindings_digest"):
        raise ValueError("Admitted role bindings do not match their digest")
    return registry.load_registry(op_root=op_root, bindings=bindings, guide_text=resolution["model_guide"])


def _gh(*args: str) -> Any:
    result = subprocess.run(["gh", "api", "--hostname", "github.com", *args], stdin=subprocess.DEVNULL,
                            capture_output=True, check=False,
                            env={**os.environ, "GH_PROMPT_DISABLED": "1"}, timeout=60)
    if result.returncode:
        raise ValueError(f"gh could not verify Specs approval (exit {result.returncode})")
    return json.loads(result.stdout)


def _pages(payload: Any) -> list[dict]:
    if not isinstance(payload, list) or any(not isinstance(page, list) for page in payload):
        raise ValueError("gh returned invalid paginated Specs PR data")
    rows = [entry for page in payload for entry in page]
    if any(not isinstance(entry, dict) for entry in rows):
        raise ValueError("gh returned invalid Specs PR entries")
    return rows


def _git_text(repo: Path, *args: str) -> str:
    return _git(repo, "--no-replace-objects", *args, check=True).stdout.decode("utf-8").strip()


def _git_root(path: Path) -> Path:
    if Path(_git_text(path, "rev-parse", "--show-toplevel")).resolve() != path:
        raise ValueError(f"expected a Git checkout root: {path}")
    return Path(_git_text(path, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()


def _ancestor(repo: Path, older: str, newer: str) -> bool:
    return _git(repo, "--no-replace-objects", "merge-base", "--is-ancestor", older, newer).returncode == 0


def _merged_approval(specs: Path, project: str, pin: str, gh: Gh) -> dict:
    # Exact project ref in the owner repository, including historical PRs.
    api = f"repos/{_SPECS_REMOTE}/pulls"
    listing = _pages(gh("--paginate", "--slurp", "-X", "GET", api, "-f", "state=closed",
                        "-f", "base=main", "-f", f"head={_HUMAN_REVIEWER}:{project}", "-F", "per_page=100"))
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

    def timestamp(value: Any) -> datetime:
        if not isinstance(value, str) or not value.endswith("Z"):
            raise ValueError("gh returned an invalid Specs PR timestamp")
        return datetime.fromisoformat(value)

    merged_at = timestamp(pr.get("merged_at"))
    reviews = _pages(gh("--paginate", "--slurp", f"{api}/{pr['number']}/reviews"))
    decisions = []
    for review in reviews:
        user = review.get("user")
        if (not isinstance(user, dict) or user.get("type") != "User"
                or str(user.get("login", "")).casefold() != _HUMAN_REVIEWER.casefold()):
            continue
        if review.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            at, review_id = timestamp(review.get("submitted_at")), review.get("id")
            if type(review_id) is not int or review_id < 1:
                raise ValueError("gh returned an invalid Specs review ID")
            if at <= merged_at:
                decisions.append((at, review_id, review))
    if not decisions:
        raise ValueError("Specs PR lacks a human approval at the pinned head")
    review = max(decisions, key=lambda decision: decision[:2])[2]
    if review["state"] != "APPROVED" or review.get("commit_id") != pin:
        raise ValueError("Specs PR lacks a current human approval at the pinned head")
    return {"repository": _SPECS_REMOTE, "number": pr["number"], "merge_commit": merge,
            "review_id": review["id"], "reviewer": review["user"]["login"]}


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


def _criteria(draft: dict, specs: Path, project: str, sha: str) -> None:
    # The existing parser's Git reader uses normal object resolution. Refuse
    # local replacements rather than let a mutable replacement supply AC text.
    if _git_text(specs, "for-each-ref", "refs/replace"):
        raise ValueError("Specs checkout must not use Git replacement objects")
    criteria = parse_acceptance(load_spec_files(specs, sha, project))
    seen = set()
    for item in draft["acceptance_criteria"]:
        cid = item["criterion_id"]
        ac = cid.upper()
        if not _AC_ID.fullmatch(cid) or ac not in criteria or cid in seen:
            raise ValueError(f"acceptance criterion {cid!r} must cite one distinct AC at the Specs pin")
        if item["description"] != f"{ac}: {criteria[ac]['text']}":
            raise ValueError(f"acceptance criterion {cid!r} must match the exact pinned AC text and prefix")
        seen.add(cid)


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
                 specs: Path, project: str, pin: str) -> tuple[dict, list[dict], int | None]:
    props = contract.schema("WorkSpec")["properties"]
    constraints = content.get("constraints", "")
    if not isinstance(constraints, str) or len(constraints) > props["constraints"]["maxLength"]:
        raise ValueError("constraints must be a JSON string within the Core length limit")
    inputs, features, consumed = spec_admission.validate_project_inputs(
        _constraint_data(constraints or None), method_id, specs, project, pin,
        graph_node_limit=contract.limits["max_graph_nodes"], criteria_limit=props["acceptance_criteria"]["maxItems"],
        parallel_limit=team["max_parallel_branches"],
    )
    segments = spec_admission.segment_cap(method_id, inputs["mode"], team["continuation"]["max_segments"], consumed)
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
    contract = core.load_adopted_core(base / "Core", op / "config/core-adoption.json")
    _, criteria, cap = _spec_fields(content, method_id, team, contract, specs, project, pin)
    return {"acceptance_criteria": [{"criterion_id": row["criterion_id"]} for row in criteria],
            **({"continuation_policy": {"max_segments": cap}} if cap is not None else {})}


def admit(draft: dict, project: str, *, target: dict | None = None, work_id: str | None = None,
          root: Path | None = None, gh: Gh = _gh) -> dict:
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
        ("team", "build"), ("team", "spec"),
    ):
        raise ValueError("ProductForge admits only team/build or team/spec")
    name = draft["target_name"]
    op_root = base / "Operations/ProductForge"
    reg = registry.load_registry(op_root=op_root)
    team, team_digest = team_snapshot(reg, name)
    content, method_id = spec_admission.draft_content(draft, team["team"]) if name == "spec" else (draft, "build")
    if name == "build":
        if errors := work.validate_draft(content, work_id=work_id):
            raise ValueError("invalid draft: " + "; ".join(errors))
        constraints(draft.get("constraints"))
        method = team["team"]["method"]
        ref = {"owner_operation_id": _OWNER, "method_id": method["method_id"],
               "method_version": core.semver(method["method_version"])}
        if draft.get("method_contract_ref", ref) != ref:
            raise ValueError("method_contract_ref does not match the build Team method")
    spec_pin, target_pin, sha = _pins(content, spec_team=name == "spec")
    specs = (base / "Vaults/Specs").resolve()
    contract = core.load_adopted_core(base / "Core", op_root / "config/core-adoption.json")
    resolution = {"project": project, "team": team, "team_digest": team_digest,
                  "role_bindings": {"version": 1, "roles": dict(reg.bindings.roles)},
                  "role_bindings_digest": reg.bindings.digest, "model_guide": reg.guide_text,
                  "specs_repo": str(specs), "input_pins": {"specs": spec_pin}}
    if name == "spec":
        if target is not None:
            raise ValueError("Team spec uses its resolved Specs project worktree, not a build target")
        resolution["target"] = _spec_target(specs, project, base, sha)
        inputs, criteria, cap = _spec_fields(content, method_id, team["team"], contract, specs, project, sha)
        spec_admission.require_criteria(content.get("acceptance_criteria"), criteria, method_id)
        content["acceptance_criteria"] = criteria
        if errors := work.validate_draft(content, work_id=work_id):
            raise ValueError("invalid draft: " + "; ".join(errors))

    policy = content.get("continuation_policy")
    limits = team["team"]["continuation"]
    if policy is not None and (policy["max_segments"] > limits["max_segments"]
                               or policy["max_repeated_gap_assessments"] > limits["max_repeated_gaps"]):
        raise ValueError(f"continuation_policy may not exceed {name} Team limits")
    if name == "spec":
        from productforge.work_methods import SPEC_CAPABILITIES

        spec_admission.cap_policy(content, method_id, inputs["mode"], cap)
        resolution["definition"] = registry.resolve_team(name, SPEC_CAPABILITIES, method_id=method_id, registry=reg)
        resolution["method_inputs"] = inputs
    else:
        from productforge.build_method import CAPABILITIES

        resolution["definition"] = registry.resolve_team(name, CAPABILITIES, registry=reg)
        resolution["target"] = _target(target, target_pin, project, base, _git_root(specs))
        resolution["input_pins"]["target"] = target_pin
        _criteria(draft, specs, project, sha)
        resolution["specs_approval"] = _merged_approval(specs, project, sha, gh)
    schema = contract.schema("WorkSpec")
    try:
        pins = contract.pins("work")
    except core.AdoptionError:
        # W3-A does not declare adoption yet. This metadata comes from the
        # live catalog, generated into the manifest-verified WorkSpec schema.
        pins = dict(contract.pins("kernel"), schema_version=schema["x-agentfabric-contract"]["profile_version"])
    content = dict(content, input_references=[
        _artifact_reference(ref, project, sha if ref is spec_pin else target_pin["commit"].lower())
        if ref is spec_pin or ref is target_pin else ref for ref in content["input_references"]
    ])

    parent = config.work_root(base)
    if parent.resolve() != parent:
        raise ValueError("Work State path must not traverse symlinks")
    parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(parent / ".admission.lock", os.O_WRONLY | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if work_id is None:
            n = 1
            while os.path.lexists(config.work_dir(f"pf.{project}.b{n}", base)):
                n += 1
            work_id = f"pf.{project}.b{n}"
        directory = config.work_dir(work_id, base)
        if os.path.lexists(directory):
            raise ValueError(f"refusing to overwrite existing Work {work_id}")
        spec = work.admit_draft(content, work_id=work_id, work_spec_revision=_REVISION, owner_operation_id=_OWNER,
                               admission_receipt_id=core.core_id(f"{work_id}.r{_REVISION}.admission", "pf-admission"), pins=pins)
        try:
            jsonschema.Draft202012Validator(schema).validate(spec)
        except jsonschema.ValidationError as error:
            raise ValueError(f"WorkSpec schema violation at {error.json_path}: {error.message}") from error
        if len(canonical(spec)) > schema["x-agentfabric-contract"]["max_bytes"]:
            raise ValueError("WorkSpec exceeds the live Core size limit")
        for predecessor in spec.get("after_work_ids", ()):
            if show(predecessor, root=base)["verification_errors"]:
                raise ValueError(f"after_work_ids predecessor {predecessor!r} has an invalid admission")
        receipt = work.admission_receipt(spec, draft=draft, resolution=resolution,
                                         admitted_at=datetime.now(UTC), actor="productforge.admission")
        _publish(directory, {"draft": draft, "workspec": spec, "receipt": receipt})
    finally:
        os.close(fd)
    return {"work_id": work_id, "revision": _REVISION, "spec_digest": spec["spec_digest"]}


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
    inspect = commands.add_parser("show", help="read and verify the stored admission")
    inspect.add_argument("work_id")
    try:
        args = parser.parse_args(argv)
        if args.command == "admit":
            draft = _read(args.draft)
            target = None
            if isinstance(draft, dict) and draft.get("target_name") == "build":
                if errors := work.validate_draft(draft):
                    raise ValueError("invalid draft: " + "; ".join(errors))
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
        else:
            record = show(args.work_id)
            print(json.dumps(record, ensure_ascii=False))
            if record["verification_errors"]:
                return 1
    except (OSError, ValueError, subprocess.TimeoutExpired, RecursionError) as error:
        print(f"Admission error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
