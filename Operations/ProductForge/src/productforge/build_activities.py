"""Temporal Activity implementations for ProductForge BUILD_LOOP (`build_segment`)."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from temporalio import activity
from temporalio.exceptions import ApplicationError

from productforge.config import results_dir as state_results_dir
from productforge.config import run_dir as state_run_dir
from productforge.config import validate_project_id
from productforge.git_ops import (
    abort_merge,
    current_branch,
    diff_between,
    ensure_task_worktree,
    has_merge_in_progress,
    head_commit,
    is_ancestor,
    is_worktree_clean,
    merge_task_branch,
    prepare_task_dependencies,
    verify_task_branch,
)
from productforge.hc_client import HcClient, run_interactive_node
from productforge.models import (
    BuildSegmentState,
    EvalReviewInput,
    RunTaskReviewInput,
    RunWorkerTaskInput,
)
from productforge.schemas import schema_json

CHECK_TIMEOUT_SECS = 120.0
TAIL_MAX_CHARS = 4000
DIFF_PROMPT_EXCERPT_CHARS = 16_000
REQUIREMENT_PROMPT_MAX_CHARS = 60_000
VALID_TARGET_KINDS = frozenset({"agentfabric", "external"})

_KOREAN_SUMMARY_RULE = (
    'Set `"summary"` to Korean (한국어): 1–2 short sentences, at most 200 characters, '
    "for the owner reading a phone notice. Use plain words, no hashes, paths, or IDs. "
    "Only summary changes language; keep existing language rules for code, commit messages, "
    "check commands, findings, and question texts."
)


def _heartbeat(payload: dict[str, Any]) -> None:
    if activity.in_activity():
        activity.heartbeat(payload)


def _requirement_context(
    sections: dict[str, str], req_ids: list[str], sha: str,
    run_dir: Path, node: str, segment: int,
) -> str:
    """Bound pane prompts without truncating the immutable normative text."""
    selected = "\n".join(sections[req] for req in dict.fromkeys(req_ids))
    authority = (
        f"## Normative Requirement Text\n"
        f"This text is the normative spec at `Specs@{sha}` for the cited requirements. "
        "Use this supplied text; do not look for other spec copies or try to locate "
        "the Specs commit in the target repository or another local repository.\n\n"
    )
    if len(selected) > REQUIREMENT_PROMPT_MAX_CHARS:
        path = run_dir / "requirements" / f"{node}_s{segment}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(selected.encode("utf-8"))
        return authority + f"Read the complete cited sections from this file before proceeding: `{path}`.\n"
    return authority + selected


def _normalize_questions(
    raw_questions: list[dict[str, Any]],
    default_role: str,
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in raw_questions:
        normalized.append(
            {
                "requirement": str(item["requirement"]),
                "text": str(item["text"]),
                "blocking": bool(item["blocking"]),
                "raised_by": str(item.get("raised_by") or default_role),
            }
        )
    return normalized


def _criterion_to_dict(item: Any) -> dict[str, Any]:
    if isinstance(item, Mapping):
        return {
            "id": str(item["id"]),
            "req": str(item["req"]),
            "text": str(item["text"]),
            "verify": str(item["verify"]),
            "command": item.get("command"),
            "expected": str(item.get("expected", "")),
        }
    return {
        "id": str(item.id),
        "req": str(item.req),
        "text": str(item.text),
        "verify": str(item.verify),
        "command": getattr(item, "command", None),
        "expected": str(getattr(item, "expected", "")),
    }


def validate_target(target: Any) -> dict[str, Any]:
    """Validate and normalize the BuildSegmentInput target descriptor."""
    if not isinstance(target, Mapping):
        raise ValueError("target must be a JSON object")

    kind = target.get("kind")
    if kind not in VALID_TARGET_KINDS:
        raise ValueError(f"target.kind must be one of {sorted(VALID_TARGET_KINDS)}, got {kind!r}")

    required_abs = ("repo", "integration_worktree", "worktree_root")
    normalized: dict[str, Any] = {"kind": str(kind)}
    for key in required_abs:
        val = target.get(key)
        if not isinstance(val, str) or not val.strip() or not Path(val).is_absolute():
            raise ValueError(f"target.{key} must be an absolute path string")
        normalized[key] = val.strip()

    integration_branch = target.get("integration_branch")
    if not isinstance(integration_branch, str) or not integration_branch.strip():
        raise ValueError("target.integration_branch must be a non-empty string")
    normalized["integration_branch"] = integration_branch.strip()

    prefix = target.get("task_branch_prefix")
    if (
        not isinstance(prefix, str)
        or not prefix.strip()
        or prefix.startswith("/")
        or ".." in Path(prefix).parts
    ):
        raise ValueError("target.task_branch_prefix must be a safe non-empty relative branch prefix")
    normalized["task_branch_prefix"] = prefix.strip()
    return normalized


def topological_task_order(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order plan tasks by dependency order, breaking ties deterministically by plan order."""
    by_id: dict[str, dict[str, Any]] = {}
    order_index: dict[str, int] = {}
    for idx, task in enumerate(tasks):
        tid = str(task["id"])
        if tid in by_id:
            raise ValueError(f"Duplicate task id in plan: {tid!r}")
        by_id[tid] = task
        order_index[tid] = idx

    in_degree: dict[str, int] = {tid: 0 for tid in by_id}
    dependents: dict[str, list[str]] = {tid: [] for tid in by_id}
    for task in tasks:
        tid = str(task["id"])
        for dep in task.get("depends_on", []):
            if dep not in by_id:
                raise ValueError(f"Task {tid!r} depends on unknown task {dep!r}")
            in_degree[tid] += 1
            dependents[dep].append(tid)

    ordered: list[dict[str, Any]] = []
    ready = sorted([tid for tid, deg in in_degree.items() if deg == 0], key=lambda t: order_index[t])
    while ready:
        tid = ready.pop(0)
        ordered.append(by_id[tid])
        for child in dependents[tid]:
            in_degree[child] -= 1
            if in_degree[child] == 0:
                ready.append(child)
        ready.sort(key=lambda t: order_index[t])

    if len(ordered) != len(tasks):
        raise ValueError("Cyclic task dependencies in plan")
    return ordered


def build_check_env(worktree: Path, rel_paths: list[str]) -> dict[str, str]:
    """Return a subprocess environment with relative `path` dirs prepended to PATH."""
    env = dict(os.environ)
    if not rel_paths:
        return env
    wt = worktree.resolve()
    prefixes: list[str] = []
    for raw in rel_paths:
        p = Path(raw)
        if not isinstance(raw, str) or not raw.strip() or p.is_absolute() or ".." in p.parts:
            raise ValueError(f"Invalid relative path entry for PATH prefix: {raw!r}")
        resolved = (wt / p).resolve()
        try:
            resolved.relative_to(wt)
        except ValueError as exc:
            raise ValueError(f"PATH entry {raw!r} escapes worktree {wt}") from exc
        prefixes.append(str(resolved))
    existing = env.get("PATH", "")
    env["PATH"] = os.pathsep.join([*prefixes, existing]) if existing else os.pathsep.join(prefixes)
    return env


def _fail_fast(exc: Exception) -> None:
    if activity.in_activity():
        raise ApplicationError(str(exc), type=type(exc).__name__, non_retryable=True) from exc
    raise exc


async def run_prepare(state: BuildSegmentState) -> dict[str, Any]:
    """Validate plan, load cited acceptance criteria at plan SHA, and record base commit."""
    from productforge import acceptance as pf_acceptance
    from productforge import plan as pf_plan

    plan_error_cls = getattr(pf_plan, "PlanError", ValueError)
    acceptance_error_cls = getattr(pf_acceptance, "AcceptanceError", ValueError)
    try:
        project = validate_project_id(state["project"])
        target = validate_target(state["target"])
        normalized_plan = pf_plan.validate_plan(state["plan"])
        if normalized_plan.get("project") != project:
            raise ValueError(
                f"Plan project {normalized_plan.get('project')!r} does not match workflow project {project!r}"
            )
        sha = pf_plan.spec_sha(normalized_plan)

        specs_repo = Path(state["specs_repo"])
        if not specs_repo.is_dir():
            raise FileNotFoundError(f"Specs repository does not exist: {specs_repo}")
        repo_path = Path(target["repo"])
        if not repo_path.is_dir():
            raise FileNotFoundError(f"Target repository does not exist: {repo_path}")
        integration_wt = Path(target["integration_worktree"])
        if not integration_wt.is_dir():
            raise FileNotFoundError(f"Integration worktree does not exist: {integration_wt}")

        actual_branch = await current_branch(integration_wt)
        if actual_branch != target["integration_branch"]:
            raise ValueError(
                f"Integration worktree {integration_wt} is on branch {actual_branch!r}, "
                f"expected {target['integration_branch']!r}"
            )

        spec_files = pf_acceptance.load_spec_files(specs_repo, sha, project)
        all_criteria = pf_acceptance.parse_acceptance(spec_files)
        cited_raw = pf_acceptance.cited(normalized_plan, all_criteria)
        cited_dict = {str(ac_id): _criterion_to_dict(c) for ac_id, c in cited_raw.items()}
        sections = pf_acceptance.requirement_sections(
            spec_files, [req for task in normalized_plan["tasks"] for req in task["req"]]
        )

        # Preserve deterministic plan citation order for evaluation and reporting.
        criteria_order: list[str] = []
        seen: set[str] = set()
        for task in normalized_plan["tasks"]:
            for ac_id in task.get("ac", []):
                if ac_id in cited_dict and ac_id not in seen:
                    seen.add(ac_id)
                    criteria_order.append(ac_id)
        for ac_id in sorted(cited_dict):
            if ac_id not in seen:
                seen.add(ac_id)
                criteria_order.append(ac_id)

        base_commit = await head_commit(integration_wt)
        total_steps = 6 if len(normalized_plan["tasks"]) > 1 else 5
        return {
            "plan": normalized_plan,
            "target": target,
            "segment": int(normalized_plan["segment"]),
            "spec_sha": sha,
            "requirement_sections": sections,
            "criteria": cited_dict,
            "criteria_order": criteria_order,
            "base_commit": base_commit,
            "integration_head": base_commit,
            "total_steps": total_steps,
        }
    except (plan_error_cls, acceptance_error_cls, ValueError, KeyError, FileNotFoundError) as exc:
        _fail_fast(exc)
        raise  # pragma: no cover


async def prepare_node(state: BuildSegmentState) -> dict[str, Any]:
    """LangGraph activity node for build_segment `prepare`."""
    return await run_prepare(state)


def task_reviewer(task: dict[str, Any]) -> str:
    """Complex tasks get the complex reviewer; light and standard tasks the light one."""
    return "build_review_complex" if task.get("executor") == "build_complex" else "build_review_light"


async def run_worker_task(
    params: RunWorkerTaskInput,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Create/reconcile the task worktree, run its build-role pane, and verify branch commits/scope."""
    project = validate_project_id(params.project)
    task = params.task
    task_id = str(task["id"])
    executor = str(task["executor"])
    branch = f"{params.target['task_branch_prefix']}{task_id.lower()}"
    task_worktree = Path(params.target["worktree_root"]) / branch

    await ensure_task_worktree(
        repo=params.target["repo"],
        branch=branch,
        worktree=task_worktree,
        base_commit=params.base_commit,
    )

    r_dir = state_run_dir(params.workflow_id, root=root)
    res_dir = state_results_dir(params.workflow_id, root=root)
    node_name = f"worker-{task_id}"
    result_path = res_dir / f"{node_name}_r{params.segment}.json"

    preparation = await prepare_task_dependencies(
        task_worktree, params.base_commit, params.dependency_branches
    )
    if not preparation["ok"]:
        return {
            "task_id": task_id,
            "executor": executor,
            "branch": branch,
            "worktree": str(task_worktree.resolve()),
            "base_commit": params.base_commit,
            "start_commit": None,
            "branch_head": await head_commit(task_worktree),
            "failed": True,
            "dependency_error": preparation["error"],
            "conflicted_files": preparation["conflicted_files"],
            "commits": [],
            "claimed_commits": [],
            "commit_violations": [],
            "changed_paths": [],
            "scope_violations": [],
            "checks": [],
            "needs_spec": False,
            "questions": [],
            "summary": "선행 작업의 변경 사항이 충돌해 구현을 시작하지 못했습니다.",
            "result_path": str(result_path),
        }
    start_commit = str(preparation["start_commit"])

    criteria_json = json.dumps(params.criteria, indent=2, ensure_ascii=False)
    scope_json = json.dumps(list(task.get("scope", [])), indent=2)
    path_note = (
        f"- Extra PATH prefixes (relative to worktree): `{json.dumps(params.path)}`"
        if params.path
        else "- Extra PATH prefixes: none"
    )
    requirement_context = _requirement_context(
        params.requirement_sections, task["req"], params.spec_sha,
        r_dir, node_name, params.segment,
    )

    prompt = f"""# Task: Implement {task_id} ({project}, Segment {params.segment})

You are acting as `{executor}` implementing task `{task_id}` in ProductForge's automated `build_segment` workflow.

## Workspace and Git Constraints
- Task worktree (cwd): `{task_worktree}`
- Task branch: `{branch}` (start commit after dependency merges: `{start_commit}`)
- Specification commit: `Specs@{params.spec_sha}`
- Allowed edit scope (relative paths; trailing `/` marks a directory):
```json
{scope_json}
```
- Edit ONLY files inside the allowed scope above. The ONLY file you may write outside the worktree is the JSON result file at `{result_path}`.
- Commit your work on `{branch}` using explicit file paths (`git add -- <paths>` then `git commit -m "..."`). NEVER use `git add -A`, `git add .`, `git add -u`, or `git commit -a`.
- NEVER push, merge, rebase, switch branches, or launch subagents/extra terminals.

## Goal
{task["goal"]}

## Requirements & Cited Acceptance Criteria
- Requirements: {", ".join(task.get("req", []))}
- Acceptance Criteria: {", ".join(task.get("ac", []))}
```json
{criteria_json}
```

{requirement_context}

## Required Check
- Command: `{task["check"]}`
{path_note}
- Run the check command before committing and record its command and integer `exit_code` in `"checks"`.

## Deliverables
1. Implement the goal cleanly within scope, run checks, and commit your changes on `{branch}` (at least one commit unless `"needs_spec": true`).
2. Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{schema_json("worker")}
```

- {_KOREAN_SUMMARY_RULE}
- List every commit SHA you created on `{branch}` in `"commits"`.
- Set `"needs_spec": false` and `"questions": []` unless a genuine specification defect or ambiguity blocks implementation; if `"needs_spec": true`, include at least one blocking question with `"raised_by": "{executor}"`.
After committing and writing `{result_path}`, stop immediately and reply "Done.".
"""

    res = await run_interactive_node(
        role=executor,
        harness=task.get("harness"),
        node=node_name,
        prompt=prompt,
        result_path=result_path,
        workflow_id=params.workflow_id,
        round_num=params.segment,
        cwd=task_worktree,
        run_dir=r_dir,
        project=project,
        hc=hc,
    )

    needs_spec = bool(res["needs_spec"])
    new_questions = _normalize_questions(res.get("questions", []), executor)

    if needs_spec:
        branch_head = await head_commit(task_worktree)
        verified_commits: list[str] = []
        commit_violations: list[str] = []
        changed_paths: list[str] = []
        scope_violations: list[str] = []
    else:
        git_check = await verify_task_branch(
            task_worktree,
            base_commit=start_commit,
            claimed_commits=list(res["commits"]),
            scope=list(task.get("scope", [])),
        )
        branch_head = git_check["branch_head"]
        verified_commits = git_check["verified_commits"]
        commit_violations = git_check["missing_commits"]
        changed_paths = git_check["changed_paths"]
        scope_violations = git_check["scope_violations"]

    return {
        "task_id": task_id,
        "executor": executor,
        "harness": task.get("harness"),
        "branch": branch,
        "worktree": str(task_worktree.resolve()),
        "base_commit": params.base_commit,
        "start_commit": start_commit,
        "branch_head": branch_head,
        "commits": verified_commits if not needs_spec else list(res["commits"]),
        "claimed_commits": list(res["commits"]),
        "commit_violations": commit_violations,
        "changed_paths": changed_paths,
        "scope_violations": scope_violations,
        "checks": list(res["checks"]),
        "needs_spec": needs_spec,
        "questions": new_questions,
        "summary": res["summary"],
        "result_path": str(result_path),
    }


@activity.defn(name="run_worker_task")
async def run_worker_task_activity(params: RunWorkerTaskInput) -> dict[str, Any]:
    """Temporal Activity entrypoint for running one task worktree + build-role pane."""
    return await run_worker_task(params)


async def run_integrate(
    state: BuildSegmentState,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Merge task branches in dependency order (--no-ff); resolve conflicts via build_standard."""
    wf_id = state["workflow_id"]
    project = validate_project_id(state["project"])
    segment = int(state["segment"])
    integration_wt = Path(state["target"]["integration_worktree"])
    r_dir = state_run_dir(wf_id, root=root)
    res_dir = state_results_dir(wf_id, root=root)

    ordered_tasks = topological_task_order(state["plan"]["tasks"])
    merged_tasks: list[dict[str, Any]] = []
    findings = list(state.get("findings", []))
    questions = list(state.get("questions", []))
    conflicts = 0
    last_summary = ""

    for idx, task in enumerate(ordered_tasks, start=1):
        tid = str(task["id"])
        task_rec = state["tasks"][tid]
        branch = str(task_rec["branch"])
        merge_msg = f"build({project}): merge {tid} (segment {segment})"
        _heartbeat({"stage": "integrate", "task": tid, "index": idx, "total": len(ordered_tasks)})

        merge_res = await merge_task_branch(integration_wt, branch, message=merge_msg)
        if merge_res["merged"]:
            merged_tasks.append(
                {
                    "task_id": tid,
                    "branch": branch,
                    "conflict": False,
                    "resolved": True,
                    "already_merged": bool(merge_res["already_merged"]),
                    "commit": str(merge_res["commit"]),
                }
            )
            continue

        # Merge conflict: leave the merge in progress and launch build_standard (node `integrate`).
        conflicts += 1
        conflicted_files = list(merge_res["conflicted_files"])
        result_path = res_dir / f"integrate_r{idx}.json"
        req_id = str(task["req"][0]) if task.get("req") else "REQ-1"

        prompt = f"""# Task: Resolve Merge Conflict ({project}, Segment {segment}, Task {tid})

You are acting as `build_standard` resolving a Git merge conflict during ProductForge's `integrate` step.

## Workspace State
- Integration worktree (cwd): `{integration_wt}`
- Integration branch: `{state["target"]["integration_branch"]}`
- Merging task branch: `{branch}` (task `{tid}`)
- Task goal: {task["goal"]}
- Conflicted files:
```json
{json.dumps(conflicted_files, indent=2)}
```

## Rules
- The merge is currently IN PROGRESS in `{integration_wt}`.
- Resolve all conflict markers preserving the intended behavior of both already-merged tasks and `{tid}`.
- Stage resolved files with explicit `git add -- <paths>` (NEVER `git add -A`, `git add .`, `git add -u`, or `git commit -a`) and complete the merge commit (`git commit --no-edit` or `git commit -m "{merge_msg}"`).
- Do NOT run `git push`, `git rebase`, or modify branches outside `{integration_wt}`.
- If the conflict cannot be cleanly resolved, do NOT fake a commit; set `"resolved": false`, list `"unresolved_files"`, and explain clearly (the orchestrator will abort the merge cleanly).
- If the conflict reveals a specification contradiction, set `"needs_spec": true` and include at least one blocking question in `"questions"`.

## Deliverables
Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{schema_json("integrate")}
```

- {_KOREAN_SUMMARY_RULE}
- When `"resolved": true`, set `"commit"` to the completed merge commit SHA and `"unresolved_files": []`.
After resolving/committing (or concluding unresolved) and writing `{result_path}`, stop immediately and reply "Done.".
"""

        res = await run_interactive_node(
            role="build_standard",
            node="integrate",
            prompt=prompt,
            result_path=result_path,
            workflow_id=wf_id,
            round_num=idx,
            cwd=integration_wt,
            run_dir=r_dir,
            project=project,
            hc=hc,
        )
        last_summary = str(res["summary"])
        new_questions = _normalize_questions(res.get("questions", []), "build_standard")

        if res["needs_spec"]:
            await abort_merge(integration_wt)
            questions.extend(new_questions)
            return {
                "integrate_ok": False,
                "integrate_summary": last_summary,
                "integrate_conflicts": conflicts,
                "integration_head": await head_commit(integration_wt),
                "merged_tasks": merged_tasks,
                "findings": findings,
                "questions": questions,
                "needs_spec": True,
                "summary": last_summary,
            }

        resolved_ok = False
        if res["resolved"]:
            still_merging = await has_merge_in_progress(integration_wt)
            clean = await is_worktree_clean(integration_wt)
            merged_in = await is_ancestor(integration_wt, str(merge_res["branch_head"]), "HEAD")
            resolved_ok = (not still_merging) and clean and merged_in

        if resolved_ok:
            merged_tasks.append(
                {
                    "task_id": tid,
                    "branch": branch,
                    "conflict": True,
                    "resolved": True,
                    "already_merged": False,
                    "commit": await head_commit(integration_wt),
                }
            )
            continue

        # Unresolved conflict: abort merge cleanly and route to remaining_work.
        await abort_merge(integration_wt)
        unresolved_list = list(res.get("unresolved_files") or conflicted_files)
        findings.append(
            {
                "severity": "high",
                "requirement": req_id,
                "text": f"Unresolved merge conflict integrating {tid} ({branch}): {', '.join(unresolved_list)}",
            }
        )
        return {
            "integrate_ok": False,
            "integrate_summary": last_summary,
            "integrate_conflicts": conflicts,
            "integration_head": await head_commit(integration_wt),
            "merged_tasks": merged_tasks,
            "findings": findings,
            "questions": questions,
            "needs_spec": False,
            "summary": last_summary,
        }

    out: dict[str, Any] = {
        "integrate_ok": True,
        "integrate_summary": last_summary,
        "integrate_conflicts": conflicts,
        "integration_head": await head_commit(integration_wt),
        "merged_tasks": merged_tasks,
        "findings": findings,
        "questions": questions,
        "needs_spec": bool(state.get("needs_spec", False)),
    }
    if last_summary:
        out["summary"] = last_summary
    return out


async def integrate_node(state: BuildSegmentState) -> dict[str, Any]:
    """LangGraph activity node for `integrate`."""
    return await run_integrate(state)


async def _run_shell_check(
    *,
    worktree: Path,
    command: str,
    env: dict[str, str],
    timeout: float,
) -> dict[str, Any]:
    proc = await asyncio.create_subprocess_exec(
        "bash",
        "-c",
        command,
        cwd=str(worktree),
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    timed_out = False
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        exit_code = proc.returncode if proc.returncode is not None else -1
    except TimeoutError:
        timed_out = True
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        stdout_b, stderr_b = await proc.communicate()
        exit_code = 124

    stdout_text = stdout_b.decode("utf-8", errors="replace")
    stderr_text = stderr_b.decode("utf-8", errors="replace")
    return {
        "command": command,
        "exit_code": int(exit_code),
        "stdout_tail": stdout_text[-TAIL_MAX_CHARS:],
        "stderr_tail": stderr_text[-TAIL_MAX_CHARS:],
        "timed_out": timed_out,
    }


async def run_checks(
    state: BuildSegmentState,
    *,
    timeout: float = CHECK_TIMEOUT_SECS,
) -> dict[str, Any]:
    """Run each task `check` and the plan `check` in the integration worktree."""
    integration_wt = Path(state["target"]["integration_worktree"])
    plan = state["plan"]
    env = build_check_env(integration_wt, list(plan.get("path", [])))

    commands: list[tuple[str, str]] = [
        (str(task["id"]), str(task["check"])) for task in plan["tasks"]
    ]
    plan_check = plan.get("check")
    if isinstance(plan_check, str) and plan_check.strip():
        commands.append(("plan", plan_check.strip()))

    results: list[dict[str, Any]] = []
    for idx, (label, cmd) in enumerate(commands, start=1):
        _heartbeat({"stage": "checks", "scope": label, "index": idx, "total": len(commands)})
        res = await _run_shell_check(
            worktree=integration_wt,
            command=cmd,
            env=env,
            timeout=timeout,
        )
        results.append({"scope": label, **res})

    return {
        "checks": results,
        "checks_passed": all(r["exit_code"] == 0 for r in results),
    }


async def checks_node(state: BuildSegmentState) -> dict[str, Any]:
    """LangGraph activity node for `checks`."""
    return await run_checks(state)


async def run_task_review(
    params: RunTaskReviewInput,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Review one task's diff against criteria and scope (complex tasks get the complex reviewer)."""
    project = validate_project_id(params.project)
    task = params.task
    reviewer = task_reviewer(task)
    task_id = str(task["id"])
    integration_wt = Path(params.integration_worktree)
    r_dir = state_run_dir(params.workflow_id, root=root)
    res_dir = state_results_dir(params.workflow_id, root=root)
    node_name = f"task_review-{task_id}"
    result_path = res_dir / f"{node_name}_r{params.segment}.json"

    diff_source = Path(str(params.task_result.get("worktree") or integration_wt))
    if not diff_source.is_dir():
        diff_source = integration_wt
    head_ref = str(params.task_result.get("branch_head") or "HEAD")
    start_commit = str(params.task_result.get("start_commit") or params.base_commit)
    diff_text = await diff_between(diff_source, start_commit, head_ref)
    diff_file = r_dir / f"diff_{task_id}_r{params.segment}.patch"
    diff_file.parent.mkdir(parents=True, exist_ok=True)
    diff_file.write_text(diff_text, encoding="utf-8")
    diff_excerpt = (
        diff_text[:DIFF_PROMPT_EXCERPT_CHARS] + "\n...[truncated; see patch file]"
        if len(diff_text) > DIFF_PROMPT_EXCERPT_CHARS
        else diff_text
    )

    task_checks = [c for c in params.checks if c.get("scope") in (task_id, "plan")]
    requirement_context = _requirement_context(
        params.requirement_sections, task["req"], params.spec_sha,
        r_dir, node_name, params.segment,
    )
    prompt = f"""# Task: Build Task Review ({project}, Segment {params.segment}, Task {task_id})

You are acting as `{reviewer}` reviewing task `{task_id}` against its acceptance criteria and allowed scope.

## Scope and Constraints
- Integration worktree (READ-ONLY): `{integration_wt}`
- Full task diff file: `{diff_file}`
- Specification commit: `Specs@{params.spec_sha}`
- Do NOT edit any files in `{integration_wt}`.
- The ONLY file you may write is the JSON result file at `{result_path}`.
- Do NOT run git write commands or launch subagents/extra terminals.

## Task Specification
- Goal: {task["goal"]}
- Requirements: {", ".join(task.get("req", []))}
- Acceptance criteria:
```json
{json.dumps(params.criteria, indent=2, ensure_ascii=False)}
```
- Allowed scope: `{json.dumps(task.get("scope", []))}`
- Changed paths: `{json.dumps(params.task_result.get("changed_paths", []))}`
- Recorded scope violations: `{json.dumps(params.task_result.get("scope_violations", []))}`
- Recorded commit violations: `{json.dumps(params.task_result.get("commit_violations", []))}`

{requirement_context}

## Check Results
```json
{json.dumps(task_checks, indent=2, ensure_ascii=False)}
```

## Task Diff Excerpt
```diff
{diff_excerpt}
```

## Deliverables
Review correctness, completeness against the acceptance criteria, check results, and scope compliance (flagging unacceptable scope/commit violations).
Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{schema_json("build_review")}
```

- {_KOREAN_SUMMARY_RULE}
- Use `"verdict": "pass"` ONLY when the implementation satisfies its criteria and scope without high-severity defects; otherwise use `"verdict": "fail"` with concrete `"findings"`.
- Set `"needs_spec": false` and `"questions": []` unless a specification defect or ambiguity blocks judging correctness (if true, include at least one blocking question with `"raised_by": "{reviewer}"`).
After writing `{result_path}`, stop immediately and reply "Done.".
"""

    res = await run_interactive_node(
        role=reviewer,
        node=node_name,
        prompt=prompt,
        result_path=result_path,
        workflow_id=params.workflow_id,
        round_num=params.segment,
        cwd=integration_wt,
        run_dir=r_dir,
        project=project,
        hc=hc,
    )
    return {
        "task_id": task_id,
        "verdict": str(res["verdict"]),
        "findings": list(res["findings"]),
        "needs_spec": bool(res["needs_spec"]),
        "questions": _normalize_questions(res.get("questions", []), reviewer),
        "summary": str(res["summary"]),
        "result_path": str(result_path),
    }


@activity.defn(name="run_task_review")
async def run_task_review_activity(params: RunTaskReviewInput) -> dict[str, Any]:
    """Temporal Activity entrypoint for per-task Sonnet review."""
    return await run_task_review(params)


async def run_build_macro_review(
    state: BuildSegmentState,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Run `build_review_complex` on the integrated build diff across multiple tasks."""
    wf_id = state["workflow_id"]
    project = validate_project_id(state["project"])
    segment = int(state["segment"])
    integration_wt = Path(state["target"]["integration_worktree"])
    r_dir = state_run_dir(wf_id, root=root)
    res_dir = state_results_dir(wf_id, root=root)
    result_path = res_dir / f"build_macro_review_r{segment}.json"

    diff_text = await diff_between(integration_wt, state["base_commit"], state["integration_head"])
    diff_file = r_dir / f"diff_integrated_r{segment}.patch"
    diff_file.parent.mkdir(parents=True, exist_ok=True)
    diff_file.write_text(diff_text, encoding="utf-8")
    diff_excerpt = (
        diff_text[:DIFF_PROMPT_EXCERPT_CHARS] + "\n...[truncated; see patch file]"
        if len(diff_text) > DIFF_PROMPT_EXCERPT_CHARS
        else diff_text
    )

    task_summaries = {
        tid: {
            "changed_paths": rec.get("changed_paths", []),
            "scope_violations": rec.get("scope_violations", []),
            "commit_violations": rec.get("commit_violations", []),
            "review_verdict": state["task_reviews"].get(tid, {}).get("verdict"),
            "review_findings": state["task_reviews"].get(tid, {}).get("findings", []),
        }
        for tid, rec in state["tasks"].items()
    }
    requirement_context = _requirement_context(
        state["requirement_sections"],
        [req for task in state["plan"]["tasks"] for req in task["req"]],
        state["spec_sha"], r_dir, "build_macro_review", segment,
    )

    prompt = f"""# Task: Integrated Build Macro Review ({project}, Segment {segment})

You are acting as `build_review_complex` reviewing the integrated diff across all tasks in segment {segment}.

## Scope and Constraints
- Integration worktree (READ-ONLY): `{integration_wt}`
- Integrated commit range: `{state["base_commit"]}..{state["integration_head"]}`
- Full integrated diff file: `{diff_file}`
- Specification commit: `Specs@{state["spec_sha"]}`
- Do NOT edit any files in `{integration_wt}`.
- The ONLY file you may write is the JSON result file at `{result_path}`.
- Do NOT run git write commands or launch subagents/extra terminals.

## Cited Acceptance Criteria
```json
{json.dumps([state["criteria"][ac] for ac in state["criteria_order"]], indent=2, ensure_ascii=False)}
```

{requirement_context}

## Task Summaries & Per-Task Reviews
```json
{json.dumps(task_summaries, indent=2, ensure_ascii=False)}
```

## Integrated Check Results
```json
{json.dumps(state["checks"], indent=2, ensure_ascii=False)}
```

## Integrated Diff Excerpt
```diff
{diff_excerpt}
```

## Deliverables
Review cross-task coherence, integration correctness, regressions, and full coverage of cited criteria.
Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{schema_json("build_review")}
```

- {_KOREAN_SUMMARY_RULE}
- Use `"verdict": "pass"` ONLY when the integrated change is coherent and ready; otherwise `"verdict": "fail"` with concrete `"findings"`.
- Set `"needs_spec": false` and `"questions": []` unless a genuine specification contradiction or gap blocks acceptance (if true, include at least one blocking question with `"raised_by": "build_review_complex"`).
After writing `{result_path}`, stop immediately and reply "Done.".
"""

    res = await run_interactive_node(
        role="build_review_complex",
        node="build_macro_review",
        prompt=prompt,
        result_path=result_path,
        workflow_id=wf_id,
        round_num=segment,
        cwd=integration_wt,
        run_dir=r_dir,
        project=project,
        hc=hc,
    )
    new_findings = list(res["findings"])
    new_questions = _normalize_questions(res.get("questions", []), "build_review_complex")
    needs_spec = bool(res["needs_spec"])
    macro_record = {
        "verdict": str(res["verdict"]),
        "findings": new_findings,
        "needs_spec": needs_spec,
        "questions": new_questions,
        "summary": str(res["summary"]),
        "result_path": str(result_path),
    }
    return {
        "macro_review": macro_record,
        "findings": [*state.get("findings", []), *new_findings],
        "questions": [*state.get("questions", []), *new_questions],
        "needs_spec": bool(state.get("needs_spec", False)) or needs_spec,
        "summary": str(res["summary"]),
    }


async def build_macro_review_node(state: BuildSegmentState) -> dict[str, Any]:
    """LangGraph activity node for integrated build `macro_review`."""
    return await run_build_macro_review(state)


async def run_eval_review(
    params: EvalReviewInput,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Run one Sonnet pane (`eval_review`) to judge every cited acceptance criterion."""
    project = validate_project_id(params.project)
    worktree = Path(params.worktree)
    r_dir = state_run_dir(params.workflow_id, root=root)
    res_dir = state_results_dir(params.workflow_id, root=root)
    result_path = res_dir / f"eval_review_r{params.segment}.json"

    bundle = [
        {
            "ac": item.get("ac"),
            "criterion": params.criteria.get(str(item.get("ac")), {}),
            "evaluation": item,
        }
        for item in params.pending
    ]
    requirement_context = _requirement_context(
        params.requirement_sections,
        [str(params.criteria[str(item["ac"])]["req"]) for item in params.pending],
        params.spec_sha, r_dir, "eval_review", params.segment,
    )

    prompt = f"""# Task: Acceptance Criteria Evaluation Review ({project}, Segment {params.segment})

You are acting as `build_review_light` judging every cited acceptance criterion using the evidence files and the integrated worktree.

## Scope and Constraints
- Integration worktree (READ-ONLY): `{worktree}`
- Do NOT edit any files in `{worktree}`.
- The ONLY file you may write is the JSON result file at `{result_path}`.
- Do NOT run git write commands or launch subagents/extra terminals.

{requirement_context}

## Pending Criteria and Evidence
Read every `evidence_file` listed below and judge each criterion against its requirement text and expected result from the recorded evidence. Inspect `{worktree}` as needed.
If the recorded evidence does not show every observation named in the expected result, you may re-run a Verify command in the integration worktree (for example, to capture a compound command's intermediate exit codes). Use `bash -c`, with these worktree-relative directories prepended to PATH in order: {json.dumps(params.path)}.
Record the exact commands you ran and their observed exit codes and output in the corresponding judgment's `reason`. If evidence remains insufficient, mark the criterion `unmet` with a concrete reason.
```json
{json.dumps(bundle, indent=2, ensure_ascii=False)}
```

## Deliverables
Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{schema_json("eval_review")}
```

- Include exactly one judgment object per listed AC id with `"status": "met"` or `"unmet"` and a concrete `"reason"`.
- {_KOREAN_SUMMARY_RULE}
- Optionally set `"needs_spec": true` with blocking `"questions"` ONLY if an acceptance criterion itself is contradictory or unjudgeable due to a spec defect.
After writing `{result_path}`, stop immediately and reply "Done.".
"""

    res = await run_interactive_node(
        role="build_review_light",
        node="eval_review",
        prompt=prompt,
        result_path=result_path,
        workflow_id=params.workflow_id,
        round_num=params.segment,
        cwd=worktree,
        run_dir=r_dir,
        project=project,
        hc=hc,
    )
    needs_spec = bool(res.get("needs_spec", False))
    questions = _normalize_questions(res.get("questions", []), "build_review_light")
    return {
        "summary": str(res["summary"]),
        "judgments": list(res["judgments"]),
        "needs_spec": needs_spec,
        "questions": questions,
        "result_path": str(result_path),
    }


@activity.defn(name="run_eval_review")
async def run_eval_review_activity(params: EvalReviewInput) -> dict[str, Any]:
    """Temporal Activity entrypoint for judging all cited ACs with Sonnet."""
    return await run_eval_review(params)
