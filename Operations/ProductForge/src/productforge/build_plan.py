"""Immutable ordinary BUILD plans and their deterministic Work drafts."""

from pathlib import Path, PurePosixPath
import re

from operationkit import core, work
from operationkit.canonical import canonical
from productforge import acceptance, admission, config, work_records

CRITERION = {"criterion_id": "build-partition", "description": "All approved criteria are assigned to verifiable, ordered results or explicitly held."}
POLICY = {"max_segments": 2, "max_repeated_gap_assessments": 1, "max_profile_invocations": 4}
EVIDENCE = {"repository": "local automated check", "isolated": "isolated browser/container check",
            "review": "independent judgment", "live": "live environment", "owner": "owner-only confirmation"}


def request(goal: str, spec: dict, target: dict) -> dict:
    return dict(target_kind="team", target_name="build_plan", objective=goal, acceptance_criteria=[CRITERION],
                continuation_policy=POLICY, input_references=[spec, target])


def directory(root: Path, project: str) -> Path:
    path = config.state_root(root) / "build-plans" / config.validate_project_id(project)
    if path.resolve() != path:
        raise ValueError("Build plan State must not traverse symlinks")
    return path


def plan_path(root: Path, project: str, digest: str) -> Path:
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        raise ValueError("Expected a build plan digest (sha256:<64 hex>)")
    return directory(root, project) / (digest[7:] + ".json")


def draft(plan: dict, key: str, head: str, predecessors: dict[str, str]) -> dict:
    group, = (row for result in plan["results"] for row in result["works"] if row["id"] == key)
    return dict(target_kind="team", target_name="build", objective=group["goal"], constraints='{"change_level":"new"}',
                acceptance_criteria=[{"criterion_id": row["criterion"].lower()} for row in group["verify"]],
                input_references=[{"kind": "specs", "ref": plan["pin"]},
                                  {"kind": "target", "repo": plan["target"]["repo"], "commit": head},
                                  work_records.artifact_reference("build-plan", key, canonical(plan))],
                **({"after_work_ids": [predecessors[k] for k in group["after"]]} if group["after"] else {}))


def partition(plan: dict, criteria: dict, root: Path) -> None:
    """Use the actual BUILD record limits, including references to earlier Works."""
    target, base, project = plan["target"], plan["base"], plan["project"]
    repo, checkout = Path(target["repo"]), Path(target["integration_worktree"])
    roots = (target["integration_branch"], *admission._page_roots(target, base)) if target["kind"] == "agentfabric" else ()
    def path(raw: str, *, existing: bool = False) -> None:
        p = PurePosixPath(raw)
        if (raw != p.as_posix() or raw == "." or p.is_absolute() or any(part in {"..", ".git"} for part in p.parts)
                or any(ord(ch) < 32 or ch == "\\" for ch in raw) or (checkout / raw).resolve() != checkout / raw
                or (roots and not any(raw.startswith(prefix + "/") for prefix in roots))):
            raise ValueError(f"Path outside ordinary target files: {raw!r}")
        entries = admission._tree_entries(repo, base, raw, *(str(p) for p in p.parents if p != PurePosixPath(".")))
        if (any(mode not in {"040000", "100644", "100755"} for mode, _ in entries.values()) or
                entries.get(raw, (None,))[0] == "040000" or (existing and raw not in entries)):
            raise ValueError(f"Not an ordinary target file at the pin: {raw}")

    seen, ancestors, ids = set(), {}, {}
    def criterion(row: dict) -> dict:
        cid = row["criterion"]
        if cid not in criteria or cid in seen:
            raise ValueError(f"Duplicate or unknown criterion: {cid}")
        seen.add(cid)
        return {"criterion_id": cid.lower(), "description": acceptance.description(criteria[cid])}

    for row in plan["held"]:
        criterion(row)
    contract = work_records.load_core(root)
    reg = admission.registry.load_registry(op_root=root / "Operations/ProductForge")
    evaluator = admission.registry.executor_id(reg.executors.roles[reg.teams["build"]["evaluator_role"]].executors[0].ref)
    for result in plan["results"]:
        for group in result["works"]:
            key, parents = group["id"], set(group["after"])
            if key in ids or not parents <= ids.keys():
                raise ValueError(f"{key}: duplicate Work or dependency not earlier")
            ancestors[key] = parents.union(*(ancestors[parent] for parent in parents))
            for file in group["paths"]:
                path(file)
            rows = []
            for row in group["verify"]:
                rows.append(criterion(row))
                provider = row["provider"]
                if "file" in provider:
                    path(provider["file"], existing=True)
                elif provider["work"] != key and provider["work"] not in ancestors[key]:
                    raise ValueError(f"{key}: Verify provider must be this Work or an earlier dependency")
            content = draft(plan, key, base, ids)
            content["acceptance_criteria"] = rows
            content["input_references"][:2] = [admission._artifact_reference(ref, project, rev) for ref, rev in
                                               zip(content["input_references"], [plan["pin"][6:], base])]
            prefix = f"pf.{project}.b"
            sample = prefix + str(len(ids) + 1).rjust(96 - len(prefix), "9")
            if errors := work.validate_draft(content, work_id=sample):
                raise ValueError(f"{key}: " + "; ".join(errors))
            admission._make_workspec(content, sample, contract, evaluator=evaluator)
            ids[key] = sample
    if missing := criteria.keys() - seen:
        raise ValueError("Missing criteria: " + ", ".join(sorted(missing)))
