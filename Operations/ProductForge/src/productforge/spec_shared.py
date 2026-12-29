"""Repair Cycle shared files on a private task branch, never on integration."""

from __future__ import annotations

import asyncio
from hashlib import sha256
import json
from pathlib import Path

from temporalio import activity
from temporalio.exceptions import ApplicationError

from productforge import config, gate, integration_plan, schemas, spec_graph_inputs, spec_layout, spec_references, specs
from productforge import terms as project_terms
from productforge.git_ops import ensure_task_worktree, head_commit, merge_head
from productforge.hc_client import HcClient, PaneOutputError, ProviderLimitError, run_interactive_node
from productforge.source_pin import _git
from productforge.spec_feature_graph import SharedRepairInput
from productforge.work_method import DEFINITE_FAILURE, PROVIDER_LIMIT

ROLE = "spec_feature_fixer"
NODE = "shared_repair"


def shared_worktree_path(repo: str | Path, project: str, cycle: int, workflow_id: str) -> tuple[str, Path]:
    from productforge.spec_v2_activities import feature_worktree_path

    # A suffix outside the feature-branch grammar, even for a feature named shared. The effect ID keeps
    # retries on one draft, while a new Work with the same cycle number never inherits an abandoned one.
    branch, path = feature_worktree_path(repo, project, "shared", cycle)
    suffix = "-repair-" + sha256(workflow_id.encode()).hexdigest()[:8]
    return branch + suffix, path.with_name(path.name + suffix)


def _draft_paths(worktree: Path) -> set[str]:
    from productforge.spec_v2_activities import _parse_porcelain_z

    return set(_parse_porcelain_z(_git(worktree, "status", "--porcelain=v1", "--no-renames", "-z", "-uall", check=True).stdout))


def _validated_paths(worktree: Path, params: SharedRepairInput, before: dict[str, bytes],
                     allowed: set[str], subject: str, terms: project_terms.Terms) -> tuple[str, list[str]]:
    """Check the worktree at pane settlement and reconcile one exact prior commit on retry."""
    commit, *parents = _git(worktree, "rev-list", "--parents", "-n", "1", "HEAD", check=True).stdout.decode().split()
    paths = _draft_paths(worktree)
    if commit != params.base_commit:
        actual_subject = _git(worktree, "show", "-s", "--format=%s", commit, check=True).stdout.decode().strip()
        if parents != [params.base_commit] or actual_subject != subject or paths:
            raise ValueError("공유 파일 작업 브랜치에서 이번 사이클의 커밋을 확인할 수 없습니다.")
        raw = _git(worktree, "diff", "--name-only", "--no-renames", "-z", params.base_commit, commit, check=True).stdout
        paths = {path.decode() for path in raw.split(b"\0") if path}
    if unexpected := paths - allowed:
        raise ValueError("지정되지 않은 파일을 바꿨습니다: " + ", ".join(sorted(unexpected)))
    if not paths:
        return commit, []
    after = dict(gate._files(worktree / params.project / "spec"))
    if after.get(spec_layout.OUTLINE_PATH) != before.get(spec_layout.OUTLINE_PATH):
        raise ValueError("Outline은 사이클에서 바꿀 수 없습니다.")
    new_failures = set(specs._outline_failures(list(after.items()))) - set(specs._outline_failures(list(before.items())))
    new_failures.update(project_terms.added_failures(before, after, pinned=terms))
    if new_failures:
        raise ValueError("\n".join(sorted(new_failures)))
    return commit, sorted(paths)


async def run_shared_repair(params: SharedRepairInput, *, root: Path | None = None, hc: HcClient | None = None) -> dict:
    base = config.repo_root() if root is None else root
    branch, path = shared_worktree_path(params.specs_repo, params.project, params.cycle, params.workflow_id)
    task = await ensure_task_worktree(params.specs_repo, branch, path, params.base_commit)
    worktree = Path(task["worktree"])
    if await merge_head(worktree) is not None:
        raise ValueError("공유 파일 작업 브랜치에 끝나지 않은 병합이 있습니다.")
    paths = set(params.graph_repairs) | {change["path"] for row in params.directions.values() for change in row["changes"]}
    if not paths or not all(integration_plan.shared_path(path) for path in paths):
        raise ValueError("공유 파일 작업에 허용되지 않는 경로가 있습니다.")
    before, _ = await asyncio.to_thread(spec_graph_inputs.committed, worktree, params.project, params.base_commit)
    allowed = {f"{params.project}/{path}" for path in paths}
    subject = f"spec({params.project}): shared repair c{params.cycle}"

    terms = await asyncio.to_thread(project_terms.read, worktree, params.project, params.base_commit)

    def validate(_result: dict) -> None:
        _validated_paths(worktree, params, before, allowed, subject, terms)
    if task["head"] != params.base_commit:
        validate({})
        return {"commit": task["head"], "branch": branch, "terms": terms.digest}

    directory = config.run_dir(params.workflow_id, base)
    result_path = directory / "shared_repair.json"
    contracts = (await asyncio.to_thread(spec_references.stage_contract_references, base, params.contract_references,
                                         directory / "contracts") if params.contract_references else {})
    data = {"project": params.project, "base_commit": params.base_commit, "editable_files": sorted(allowed),
            "directions": params.directions, "graph_repairs": params.graph_repairs,
            "external_contracts": {key: str(path) for key, path in contracts.items()}}
    prompt = ("Follow the shared repair procedure in `pf-spec-graph`. Apply this task in the current worktree.\n"
              f"Write the result to {result_path} using this schema:\n{schemas.schema_json(NODE)}\n"
              f"\nTask data:\n{json.dumps(data, ensure_ascii=False, indent=2)}\n")
    token = schemas.result_validator.set(validate)
    try:
        await run_interactive_node(role=ROLE, node=NODE, prompt=prompt, result_path=result_path,
                                   workflow_id=params.workflow_id, round_num=params.cycle, cwd=worktree, run_dir=directory,
                                   hc=hc, check_files=False, correct_draft=True, slot=True, slot_root=base,
                                   role_bindings=params.role_bindings,
                                   executor_ref=params.executor_ref, terms=terms)
    except PaneOutputError as error:
        return {"errors": error.validation_error.splitlines()}
    finally:
        schemas.result_validator.reset(token)
    commit, changed = _validated_paths(worktree, params, before, allowed, subject, terms)
    if commit == params.base_commit and changed:
        await asyncio.to_thread(_git, worktree, "add", "--", *changed, check=True)
        await asyncio.to_thread(_git, worktree, "commit", "-m", subject, check=True)
        commit = await head_commit(worktree)
    return {"commit": commit, "branch": branch, "terms": terms.digest}


@activity.defn(name="v2_repair_shared_spec")
async def repair_shared_spec_activity(params: SharedRepairInput) -> dict:
    try:
        return await run_shared_repair(params)
    except ProviderLimitError:
        raise ApplicationError("Provider reported a usage limit", type=PROVIDER_LIMIT, non_retryable=True) from None
    except ValueError as error:
        raise ApplicationError(str(error), type=DEFINITE_FAILURE, non_retryable=True) from None
