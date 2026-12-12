"""Git and provider effects for the ProductForge build method."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from operationkit.canonical import canonical
from temporalio import activity

from productforge import branch_locks, config, work_records
from productforge.evaluation import _run_command, TAIL_CHARACTERS
from productforge.git_ops import (
    GitInputError, current_branch, diff_between, ensure_task_worktree,
    has_merge_in_progress, has_merge_parents, head_commit, is_worktree_clean, merge_head, merge_task_branch,
    prepare_task_dependencies, resolve_reachable_commit_sha, verify_merge_resolution, verify_task_branch,
)
from productforge.hc_client import HcClient, PaneOutputError, ProviderLimitError, run_interactive_node
from productforge.models import RoleBindings, RunTaskReviewInput, RunWorkerTaskInput
from productforge.schemas import schema_json

REQUIREMENT_PROMPT_MAX_CHARS = 60_000


def _heartbeat(payload: dict) -> None:
    if activity.in_activity():
        activity.heartbeat(payload)


def _requirement_context(sections: dict[str, str], req_ids: list[str], sha: str,
                         run_dir: Path, node: str, segment: int) -> str:
    selected = "\n".join(sections[req] for req in dict.fromkeys(req_ids))
    authority = (f"## Normative Requirement Text\nThis text is the normative spec at `Specs@{sha}`. "
                 "Use this supplied text; do not look for other spec copies.\n\n")
    if len(selected) > REQUIREMENT_PROMPT_MAX_CHARS:
        path = run_dir / "requirements" / f"{node}_s{segment}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(selected.encode("utf-8"))
        return authority + f"Read the complete cited sections from this file before proceeding: `{path}`.\n"
    return authority + selected


def _normalize_questions(questions: list[dict], role: str) -> list[dict]:
    return [dict(question, raised_by=role) for question in questions]


async def assert_integration(target: dict, expected_head: str | None = None) -> str:
    checkout = target["integration_worktree"]
    if (await current_branch(checkout) != target["integration_branch"]
            or not await is_worktree_clean(checkout) or await has_merge_in_progress(checkout)):
        raise ValueError("Integration checkout must be clean and on the admitted branch")
    head = await head_commit(checkout)
    if expected_head is not None and head != expected_head:
        raise ValueError("Integration head changed outside this WorkRun")
    return head


async def run_worker_task(params: RunWorkerTaskInput, *, hc: HcClient | None = None,
                          root: Path | None = None) -> dict:
    """Prepare a task branch, run its pinned executor and verify commit scope."""
    project = config.validate_project_id(params.project)
    task = params.task
    task_id, role = task["id"], task["executor"]
    branch = f"{params.target['task_branch_prefix']}{task_id.lower()}"
    checkout = Path(params.target["worktree_root"]) / branch
    if checkout.resolve() != checkout:
        raise ValueError("Task worktree path must not traverse symlinks")
    await ensure_task_worktree(repo=params.target["repo"], branch=branch, worktree=checkout,
                               base_commit=params.base_commit)
    prepared = await prepare_task_dependencies(
        checkout, params.base_commit, params.dependency_branches,
        expected_heads=params.dependency_heads if params.executor_ref else None,
    )
    if not prepared["ok"]:
        return {"failed": True, "dependency_error": prepared["error"], "conflicted_files": prepared["conflicted_files"],
                "summary": "선행 작업의 변경 사항이 충돌해 구현을 시작하지 못했습니다."}
    start = prepared["start_commit"]
    directory = config.run_dir(params.workflow_id, root)
    node = f"worker-{task_id}"
    result = config.results_dir(params.workflow_id, root) / f"{node}_r{params.segment}.json"
    requirements = _requirement_context(params.requirement_sections, task["req"], params.spec_sha,
                                        directory, node, params.segment)
    prompt = f"""# Implement {task_id} ({project}, segment {params.segment})

{params.directive or task['goal']}

- Work only inside `{checkout}` on `{branch}` (start commit `{start}`).
- Edit only these relative paths (trailing slash means directory): {json.dumps(task['scope'], ensure_ascii=False)}.
- Run `{task['check']}` and record its command and exit code. Extra relative PATH prefixes: {json.dumps(params.path)}.
- Commit using explicit paths. Do not switch branches, merge, rebase, push or launch other agents.
- Do not write outside the worktree except for the result file.

{requirements}

## Cited acceptance criteria
{json.dumps(params.criteria, ensure_ascii=False, indent=2)}

## Review findings to address in this rework attempt
{json.dumps(params.rework_findings, ensure_ascii=False, indent=2)}

Write only JSON to {result} and stop. Use a short Korean summary; list every new commit,
or report a genuine specification blocker with a blocking question.
{schema_json('worker')}
"""
    response = await run_interactive_node(
        role=role, harness=task.get("harness"), executor_ref=params.executor_ref, role_bindings=params.role_bindings,
        node=node, prompt=prompt,
        result_path=result, workflow_id=params.workflow_id, round_num=params.segment,
        cwd=checkout, run_dir=directory, project=project, hc=hc,
        slot=params.executor_ref is not None, slot_root=root,
    )
    checked = await verify_task_branch(checkout, base_commit=start, claimed_commits=response["commits"],
                                       scope=task["scope"], exact=True)
    clean = await is_worktree_clean(checkout) and await current_branch(checkout) == branch
    return {
        "task_id": task_id, "executor": role, "harness": task.get("harness"), "branch": branch,
        "worktree": str(checkout), "base_commit": params.base_commit, "start_commit": start,
        "branch_head": checked["branch_head"], "commits": checked["verified_commits"],
        "claimed_commits": response["commits"], "commit_violations": checked["missing_commits"],
        "changed_paths": checked["changed_paths"], "scope_violations": checked["scope_violations"],
        "failed": not clean or (not response["needs_spec"] and not checked["verified_commits"]),
        "checks": response["checks"], "needs_spec": response["needs_spec"],
        "questions": _normalize_questions(response["questions"], role), "summary": response["summary"],
        "result_path": str(result),
    }


async def run_task_review(params: RunTaskReviewInput, *, hc: HcClient | None = None,
                          root: Path | None = None) -> dict:
    """Review a pinned task diff, not the current contents of a movable branch."""
    project = config.validate_project_id(params.project)
    task, record = params.task, params.task_result
    task_id = task["id"]
    role = "build_review"
    directory = config.run_dir(params.workflow_id, root)
    node = f"task_review-{task_id}"
    result = config.results_dir(params.workflow_id, root) / f"{node}_r{params.segment}.json"
    diff = await diff_between(record.get("worktree", params.integration_worktree),
                              record.get("start_commit") or params.base_commit, record["branch_head"])
    patch = directory / f"{node}.patch"
    patch.parent.mkdir(parents=True, exist_ok=True)
    patch.write_text(diff, encoding="utf-8")
    requirements = _requirement_context(params.requirement_sections, task["req"], params.spec_sha,
                                        directory, node, params.segment)
    prompt = f"""# Review {task_id} ({project}, segment {params.segment})

{params.directive or task['goal']}

Read the complete diff at `{patch}`. The task and integration worktrees are read-only.
Allowed implementation scope: {json.dumps(task['scope'], ensure_ascii=False)}.
Do not write anything except your result at `{result}` or launch other agents.

{requirements}

## Cited acceptance criteria and implementation checks
{json.dumps({'criteria': params.criteria, 'checks': params.checks}, ensure_ascii=False, indent=2)}

Pass only if the implementation is correct and within scope. Report concrete findings on
failure, or a blocking question for a genuine specification defect. Use a short Korean summary.
Write only JSON to {result} and stop.
{schema_json('build_review')}
"""
    response = await run_interactive_node(
        role=role, executor_ref=params.executor_ref, role_bindings=params.role_bindings,
        node=node, prompt=prompt, result_path=result,
        workflow_id=params.workflow_id, round_num=params.segment, cwd=params.integration_worktree,
        run_dir=directory, project=project, hc=hc, slot=params.executor_ref is not None, slot_root=root,
    )
    return {**response, "task_id": task_id, "reviewed_head": record["branch_head"], "result_path": str(result),
            "questions": _normalize_questions(response["questions"], role)}


async def run_integrate(*, workflow_id: str, project: str, segment: int, target: dict, base_commit: str,
                        approved: list[dict], executor_ref: str, directive: str, lock_owner: dict,
                        role_bindings: RoleBindings | None = None, hc: HcClient | None = None,
                        root: Path | None = None) -> dict:
    """Merge only exact reviewed commits; reconcile each merge before retrying it."""
    integration, integration_branch = target["integration_worktree"], target["integration_branch"]
    head = base_commit
    directory = config.run_dir(workflow_id, root)
    role = "build_integrate"
    merged, conflicts = [], 0

    def failure(summary: str, files: list[str], response: dict | None = None) -> dict:
        response = response or {"needs_spec": False, "questions": []}
        return {"integrate_ok": False, "integration_head": head, "merged_tasks": merged,
                "integrate_conflicts": conflicts, "summary": summary, "needs_spec": response["needs_spec"],
                "questions": _normalize_questions(response["questions"], role),
                "findings": [{"text": summary, "conflicted_files": files}]}

    for entry in approved:
        task, review = entry["implementation"], entry["review"]
        branch, exact = task["branch"], task["branch_head"]
        if review["verdict"] != "pass" or review["reviewed_head"] != exact or review["needs_spec"]:
            raise ValueError(f"No passing review for the exact implementation on {branch}")
        if task["failed"] or task["scope_violations"] or task["commit_violations"]:
            raise ValueError(f"Unverified implementation on {branch}")

    for index, entry in enumerate(approved, start=1):
        task = entry["implementation"]
        branch, exact = task["branch"], task["branch_head"]
        intent = directory / f"merge-{index}.intent.json"
        done = directory / f"merge-{index}.done.json"
        conflict = directory / f"merge-{index}.conflicts.json"
        rejected = directory / f"merge-{index}.rejected.json"
        output = directory / f"merge-{index}.output.json"
        message = f"build({project}): merge {task['task_id']} (segment {segment})"
        _heartbeat({"stage": "integrate", "index": index})
        if not intent.exists():
            await assert_integration(target, head)
        work_records.publish_json(intent, canonical({"pre_merge": head, "reviewed_head": exact}))
        files = json.loads(conflict.read_bytes()) if conflict.exists() else None
        conflicts += files is not None

        merge_record = directory / f"merge-{index}"

        async def cleanup(refusal: str | None = None, *, limit: str | None = None) -> bool:
            if refusal is None and files is not None:
                aborted = await asyncio.to_thread(branch_locks.abort_pending_merge, target, lock_owner, head, exact,
                                                  files, merge_record, limit=limit, root=root)
                if aborted is not None:
                    return aborted
            commit = json.loads(output.read_bytes())["commit"] if output.exists() else None
            await asyncio.to_thread(branch_locks.rollback, target, lock_owner, head, commit,
                                    merge_record.with_suffix(".rollback.json"), refusal=refusal, root=root)
            return True

        async def rejected_result(payload: dict, refusal: str | None) -> dict:
            return payload if await cleanup(refusal) else {**payload, "cleanup_blocked": True}

        async def reject(payload: dict, *, refusal: str | None = None) -> dict:
            work_records.publish_json(rejected, canonical({"result": payload, "refusal": refusal}))
            return await rejected_result(payload, refusal)

        if rejected.exists():
            rejection = json.loads(rejected.read_bytes())
            return await rejected_result(rejection["result"], rejection.get("refusal"))
        abort_failed = merge_record.with_suffix(".abort-failed.json")
        if abort_failed.exists():
            # Keep the limit wait outcome without relaunching in an unsafe checkout.
            limit = json.loads(abort_failed.read_bytes())["provider_limit"]
            if limit is not None:
                raise ProviderLimitError(limit)
        if done.exists():
            merged.append(json.loads(done.read_bytes()))
            head = merged[-1]["commit"]
            continue

        current, pending = await head_commit(integration), await merge_head(integration)
        if await current_branch(integration) != integration_branch or pending not in (None, exact):
            reason = "Integration checkout no longer matches the recorded merge intent"
            return await reject(failure(reason, files or []), refusal=reason)
        recorded = json.loads(output.read_bytes())["commit"] if output.exists() else None
        if ((recorded is not None and current != recorded)
                or (current != head and (pending or not await has_merge_parents(integration, current, head, exact)))):
            reason = "Integration head moved outside the recorded merge intent"
            return await reject(failure(reason, files or []), refusal=reason)
        if current != head:
            new_head = current  # the merge committed before the Activity's receipt was saved
        else:
            if pending is None:
                await assert_integration(target, head)
            try:
                merge = await merge_task_branch(integration, branch, message=message, expected_head=exact)
            except GitInputError as error:
                if pending:
                    return await reject(failure(str(error), files or []))
                if merged:
                    return failure(str(error), files or [])
                raise
            new_head = merge["commit"]
            if merge["merged"] and not merge["already_merged"]:
                if not await has_merge_parents(integration, new_head, head, exact):
                    reason = "Integration head moved outside the recorded merge intent"
                    return await reject(failure(reason, files or []), refusal=reason)
                work_records.publish_json(output, canonical({"commit": new_head}))
            if not merge["merged"] and files is None:
                files = merge["conflicted_files"]
                conflicts += 1
                work_records.publish_json(conflict, canonical(files))
        if files is not None:
            result = config.results_dir(workflow_id, root) / f"integrate_r{index}.json"
            prompt = f"""# Resolve the in-progress merge ({project}, segment {segment})

{directive}

Integration worktree: `{integration}`. Merging reviewed commit `{exact}` from `{branch}`.
Resolve only these files: {json.dumps(files, ensure_ascii=False)}.
Preserve the behavior of both sides. Stage explicit paths and finish the existing merge commit.
Do not push, rebase, launch agents, switch branches, or change any other files.
If resolution is not possible, report it without committing; report a blocking question for
specification contradictions. Write only JSON to {result}, with a short Korean summary, and stop.
{schema_json('integrate')}
"""
            response = None
            try:
                response = await run_interactive_node(
                    role=role, executor_ref=executor_ref, role_bindings=role_bindings,
                    node="integrate", prompt=prompt, result_path=result,
                    workflow_id=workflow_id, round_num=index, cwd=integration, run_dir=directory,
                    project=project, hc=hc, slot=True, slot_root=root,
                )
                if response["resolved"] and not response["needs_spec"]:
                    commit = await resolve_reachable_commit_sha(integration, response["commit"])
                    if commit is None:
                        raise ValueError("Integrator did not report a unique commit reachable from HEAD")
                    if await has_merge_parents(integration, commit, head, exact):
                        work_records.publish_json(output, canonical({"commit": commit}))
                    new_head = await assert_integration(target, commit)
                    await verify_merge_resolution(integration, new_head, head, exact, files)
                else:
                    raise PaneOutputError("integrate", workflow_id, response["summary"])
            except ProviderLimitError as error:
                await cleanup(limit=str(error))
                raise
            except (ValueError, RuntimeError) as error:
                # Transport failures while waiting for a pane must be reconciled, not aborted.
                if response is None and not isinstance(error, (PaneOutputError, ValueError)):
                    raise
                summary = response["summary"] if response and (response["needs_spec"] or not response["resolved"]) else str(error)
                return await reject(failure(summary, files, response))
        else:
            try:
                await assert_integration(target, new_head)
            except ValueError as error:
                return await reject(failure(str(error), []))
        head = new_head
        merged.append({"task_id": task["task_id"], "branch": branch, "reviewed_head": exact, "commit": head})
        work_records.publish_json(done, canonical(merged[-1]))
    await assert_integration(target, head)
    return {"integrate_ok": True, "integration_head": head, "merged_tasks": merged, "integrate_conflicts": conflicts,
            "summary": "검토를 통과한 변경만 통합했습니다.", "needs_spec": False, "questions": []}


async def run_checks(target: dict, expected_head: str, commands: list[tuple[str, str]]) -> dict:
    await assert_integration(target, expected_head)
    checkout = Path(target["integration_worktree"])
    results = []
    for label, command in commands:
        _heartbeat({"stage": "checks", "scope": label})
        result = await _run_command(command, checkout, observe=lambda: _heartbeat({"stage": "checks", "scope": label}))
        await assert_integration(target, expected_head)
        results.append({"scope": label, "command": command, "exit_code": result["exit_code"],
                        "timed_out": result["timed_out"], "runner_error": result["runner_error"],
                        "stdout_tail": result["stdout"][-TAIL_CHARACTERS:], "stderr_tail": result["stderr"][-TAIL_CHARACTERS:]})
    return {"checks": results, "checks_passed": all(r["exit_code"] == 0 and not r["timed_out"] for r in results)}
