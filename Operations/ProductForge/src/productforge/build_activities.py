"""Git and provider effects for the ProductForge build method."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import unquote, urlsplit

from operationkit.canonical import canonical
from temporalio import activity

from productforge import branch_locks, config, spec_layout, specs, work_records
from productforge.acceptance import LIVE_RULE, authority_layout, live_rule, load_spec_files, mapped_sections, parse_acceptance
from productforge.evaluation import _run_command, TAIL_CHARACTERS
from productforge.git_ops import (
    GitInputError, current_branch, diff_between, ensure_task_worktree,
    has_merge_in_progress, has_merge_parents, head_commit, is_worktree_clean, merge_head, merge_task_branch,
    prepare_task_dependencies, resolve_reachable_commit_sha, verify_merge_resolution, verify_task_branch,
)
from productforge.hc_client import HcClient, PaneOutputError, ProviderLimitError, run_interactive_node
from productforge.models import RoleBindings, RunTaskReviewInput, RunWorkerTaskInput
from productforge.schemas import schema_json
from productforge.source_pin import _git
from productforge.spec_references import _publish_reference
from productforge.terms import Terms

REQUIREMENT_PROMPT_MAX_CHARS = 60_000


def _heartbeat(payload: dict) -> None:
    if activity.in_activity():
        activity.heartbeat(payload)


def stage_references(files: dict[str, str], run_dir: Path) -> str:
    """Publish only this recipient's remaining pinned rules, as in final review."""
    if not files:
        return ""
    directory = run_dir / "references"
    if directory.resolve() != directory:
        raise ValueError("BUILD references must not traverse symlinks")
    directory.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        if name != "index.tsv" and not re.fullmatch(r"[0-9]+\.md", name):
            raise ValueError("Invalid BUILD reference filename")
        _publish_reference(directory / name, text.encode())
    return (f"Read-only linked rules: `{directory / 'index.tsv'}` (item, file relative to the index, via). "
            "When a rule depends on another item or a whole document, open its indexed files. "
            "These references do not expand the assignment or write scope.\n\n")


def _requirement_context(sections: dict[str, str], req_ids: list[str], sha: str,
                         run_dir: Path, node: str, segment: int, *, slice_build: bool = False,
                         references: dict[str, str] | None = None) -> str:
    selected = "\n".join(sections[req] for req in dict.fromkeys(req_ids))
    if slice_build:
        authority = (f"## Approved Slice Requirements\nThese exact sections at `Specs@{sha}` govern this change. "
                     "A target-owned feature's change contract does not replace the target's existing norm.\n\n")
    else:
        authority = (f"## Normative Requirement Text\nThis text is the normative spec at `Specs@{sha}`. "
                     "Use this supplied text; do not look for other spec copies.\n\n")
    authority += live_rule([selected, *(references or {}).values()])
    authority += stage_references(references or {}, run_dir)
    if len(selected) > REQUIREMENT_PROMPT_MAX_CHARS:
        path = run_dir / "requirements" / f"{node}_s{segment}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        _publish_reference(path, selected.encode("utf-8"))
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


async def run_worker_task(params: RunWorkerTaskInput, *, terms: Terms, hc: HcClient | None = None,
                          root: Path | None = None, slice_context: dict | None = None) -> dict:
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
    node = f"worker-{task.get('node_id', task_id)}"
    result = config.results_dir(params.workflow_id, root) / f"{node}_r{params.segment}.json"
    requirements = _requirement_context(params.requirement_sections, task["req"], params.spec_sha,
                                        directory, node, params.segment, slice_build=slice_context is not None,
                                        references=params.reference_files)
    if slice_context is not None:
        requirements += "\n\n## Admitted slice handoff\n" + json.dumps(slice_context, ensure_ascii=False)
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
        slot=params.executor_ref is not None, slot_root=root, terms=terms,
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
        "result_path": str(result), "terms": terms.digest,
    }


async def run_task_review(params: RunTaskReviewInput, *, terms: Terms, hc: HcClient | None = None,
                          root: Path | None = None, slice_context: dict | None = None) -> dict:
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
                                        directory, node, params.segment, slice_build=slice_context is not None,
                                        references=params.reference_files)
    if slice_context is not None:
        requirements += ("\n\n## Admitted slice handoff\n" + json.dumps(slice_context, ensure_ascii=False)
                         + "\nReview normative completeness and conflicts beyond the mechanically checked reference section; "
                           "check preservation and local spec/trace changes.")
    prompt = f"""# Review {task_id} ({project}, segment {params.segment})

{params.directive or task['goal']}

Read the complete diff at `{patch}`. The task and integration worktrees are read-only.
Allowed implementation scope: {json.dumps(task['scope'], ensure_ascii=False)}.
Do not write anything except your result at `{result}` or launch other agents.
If a check needs temporary writes, inspect its code and recorded evidence instead.
Report the read-only limitation; it is not itself a product defect or a passing test.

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
        run_dir=directory, project=project, hc=hc, slot=params.executor_ref is not None, slot_root=root, terms=terms,
    )
    return {**response, "terms": terms.digest, "task_id": task_id, "reviewed_head": record["branch_head"], "result_path": str(result),
            "questions": _normalize_questions(response["questions"], role)}


async def run_integrate(*, workflow_id: str, project: str, segment: int, target: dict, base_commit: str,
                        approved: list[dict], criteria: dict[str, dict], criterion_ids: list[str],
                        executor_ref: str, directive: str, lock_owner: dict, terms: Terms,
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
                "findings": [{"text": summary, "conflicted_files": files}], "terms": terms.digest}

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
            # Include the incoming task and already merged tasks touching these paths.
            cited = dict.fromkeys([*criterion_ids, *entry["criterion_ids"]])
            for earlier in approved[:index - 1]:
                if set(files).intersection(earlier["implementation"]["changed_paths"]):
                    cited.update(dict.fromkeys(earlier["criterion_ids"]))
            pinned = json.dumps([criteria[cid] for cid in cited], ensure_ascii=False, indent=2)
            result = config.results_dir(workflow_id, root) / f"integrate_r{index}.json"
            prompt = f"""# Resolve the in-progress merge ({project}, segment {segment})

{directive}

Integration worktree: `{integration}`. Merging reviewed commit `{exact}` from `{branch}`.
Resolve only these files: {json.dumps(files, ensure_ascii=False)}.

## Pinned acceptance criteria and Verify
{LIVE_RULE if any("live" in criteria[cid] for cid in cited) else ""}{pinned}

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
                    project=project, hc=hc, slot=True, slot_root=root, terms=terms,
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
            "summary": "검토를 통과한 변경만 통합했습니다.", "needs_spec": False, "questions": [], "terms": terms.digest}


_SHA = re.compile(r"[0-9a-f]{40}")
_REF = re.compile(r"Specs@[0-9a-f]{40}")
_HEADING = re.compile(r"(#{1,6}) (\S.*?)\s*$")
_REFERENCE = "specs-reference"
_TRACE = "specs-trace"


def slice_paths(plan: dict, component: str) -> frozenset[str]:
    paths = plan["target_paths"]
    if (not isinstance(paths, list) or not paths or any(not _path(path, component) for path in paths)
            or len(paths) != len(set(paths))):
        raise ValueError("Slice BUILD requires distinct exact target paths within the Operation")
    return frozenset(paths)


def _path(path: str, component: str) -> bool:
    return (isinstance(path, str) and path.startswith(component + "/") and "\\" not in path
            and all(part not in {"", ".", "..", ".git"} for part in path.split("/"))
            and not any(ord(ch) < 32 or ord(ch) == 127 for ch in path))


def _tree_git(repo: Path, *args: str) -> bytes:
    return _git(repo, "--no-replace-objects", *args, check=True).stdout


def _commit(repo: Path, value: str) -> None:
    if not isinstance(value, str) or not _SHA.fullmatch(value) or _tree_git(repo, "cat-file", "-t", value) != b"commit\n":
        raise ValueError("Slice BUILD requires an exact Git commit")


def _tree(repo: Path, head: str, component: str) -> dict[str, tuple[bytes, bytes]]:
    entries = _tree_git(repo, "ls-tree", "-rz", "--full-tree", head, "--", component)
    result = {}
    for entry in entries.split(b"\0"):
        if entry:
            metadata, raw = entry.split(b"\t", 1)
            name = raw.decode("utf-8", errors="surrogateescape")
            mode, _, oid = metadata.split()
            if name.startswith(component + "/"):
                result[name] = (mode, oid)
    return result


def _ordinary(entries: dict, path: str) -> bool:
    return entries.get(path, (None,))[0] in (b"100644", b"100755")


def _document(repo: Path, entries: dict, path: str) -> str:
    if not _ordinary(entries, path):
        raise ValueError(f"{path}: expected an ordinary committed Markdown file")
    return _tree_git(repo, "cat-file", "blob", entries[path][1].decode("ascii")).decode("utf-8")


def _headings(lines: list[str]) -> list[tuple[int, int, str]]:
    return [(i - 1, len(match[1]), match[2]) for i, line in specs._markdown(lines)[0]
            if (match := _HEADING.fullmatch(line.rstrip("\r\n")))]


def _section(text: str, heading: str) -> tuple[int, int, list[str]]:
    lines = text.splitlines(keepends=True)
    headings = _headings(lines)
    selected = [(pos, depth) for pos, depth, title in headings if title == heading]
    if len(selected) != 1:
        raise ValueError(f"Expected exactly one target heading: {heading!r}")
    start, depth = selected[0]
    end = next((pos for pos, lvl, _ in headings if pos > start and lvl <= depth), len(lines))
    return start, end, lines


def _handoff_blocks(text: str, path: str):
    """Read only top-level reserved fences; ignore example text inside other fences."""
    from productforge.slice_plan import decode_json
    lines = text.splitlines()
    fence = kind = None
    for i, line in enumerate(lines):
        marker = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
        if fence is not None:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                if kind is not None:
                    if line != "```":
                        raise ValueError(f"{path}: {kind} requires exact fence delimiters")
                    row = decode_json("\n".join(lines[start + 1:i]))
                    if (not isinstance(row, dict) or not isinstance(row.get("feature"), str)
                            or not specs.FEATURE_ID_RE.fullmatch(row["feature"])):
                        raise ValueError(f"Invalid {kind} feature")
                    yield kind, start, row
                fence = kind = None
        elif marker:
            fence, info = marker.groups()
            if info.strip() in {_REFERENCE, _TRACE}:
                if line != f"```{info.strip()}":
                    raise ValueError(f"{path}: {info.strip()} requires exact fence delimiters")
                kind, start = info.strip(), i
    if kind is not None:
        raise ValueError(f"Unclosed {kind} block")


def _handoff_docs(repo: Path, entries: dict) -> tuple[dict, dict]:
    refs, traces = {}, {}
    for path in sorted(entries):
        if not path.endswith(".md") or not _ordinary(entries, path):
            continue
        blob = _tree_git(repo, "cat-file", "blob", entries[path][1].decode("ascii"))
        if b"specs-reference" not in blob and b"specs-trace" not in blob:
            continue
        text = blob.decode("utf-8")
        headings = _headings(text.splitlines())
        for kind, index, row in _handoff_blocks(text, path):
            fid = row["feature"]
            output = refs if kind == _REFERENCE else traces
            if fid in output:
                raise ValueError(f"{fid}: ambiguous {kind} in target tree")
            if kind == _REFERENCE:
                heading = next((title for pos, _, title in reversed(headings) if pos < index), None)
                if heading is None:
                    raise ValueError(f"{path}: target reference requires a primary heading")
                output[fid] = ({"path": path, "section": heading}, row)
            else:
                output[fid] = (path, row)
    return refs, traces


def target_handoffs(repo: Path, commit: str, component: str) -> tuple[dict, dict]:
    """Check local reference sections and trace shapes on a pinned tree without Specs access."""
    from productforge.slice_plan import REPO

    _commit(repo, commit)
    entries = _tree(repo, commit, component)
    refs, traces = _handoff_docs(repo, entries)
    for fid, (locator, row) in refs.items():
        if (not isinstance(row.get("repo"), str) or not REPO.fullmatch(row["repo"])
                or not isinstance(row.get("project"), str) or not specs.FEATURE_ID_RE.fullmatch(row["project"])
                or not isinstance(row.get("ref"), str) or not _REF.fullmatch(row["ref"]) or fid not in traces):
            raise ValueError(f"{fid}: malformed Specs reference or missing trace")
        _reference(repo, entries, locator, fid, row, specs_repo=row["repo"], project=row["project"],
                   pin=row["ref"], component=component)
    for fid, entry in traces.items():
        _aliases(entry, fid)
    return refs, traces


def _reference(repo: Path, entries: dict, locator: dict, fid: str, row: dict, *, specs_repo: str,
               project: str, pin: str, component: str, expected_path: str | None = None) -> None:
    path_val = row.get("path")
    if expected_path is not None:
        valid_path = path_val == expected_path
    else:
        spec_prefix = f"{project}/spec/"
        parsed = (spec_layout.classify(path_val.removeprefix(spec_prefix))
                  if isinstance(path_val, str) and path_val.startswith(spec_prefix) else None)
        valid_path = parsed is not None and parsed.kind == "feature"
    expected = {"repo": specs_repo, "project": project, "feature": fid, "ref": pin, "path": path_val}
    if not valid_path or row != expected:
        raise ValueError(f"{fid}: target reference must match the exact Specs repo/project/feature/pin/path")
    path = locator["path"]
    start, end, lines = _section(_document(repo, entries, path), locator["section"])
    fenced = False
    for line in lines[start + 1:end]:
        line = line.strip()
        if not line:
            continue
        if line == f"```{_REFERENCE}":
            fenced = True
        elif line == "```" and fenced:
            fenced = False
        elif not fenced:
            link = re.fullmatch(r"(?:- )?\[[^\[\]]+\]\(([^\s()]+)\)", line)
            if not link:
                raise ValueError(f"{fid}: primary reference section must contain only the reference and links")
            url = urlsplit(link[1])
            if url.scheme or url.netloc or url.query or url.path.startswith("/"):
                raise ValueError(f"{fid}: primary reference links must be local")
            try:
                name = specs._resolve_link(path, unquote(url.path)) if url.path else path
            except ValueError:
                name = None
            if not name or not _path(name, component) or not _ordinary(entries, name):
                raise ValueError(f"{fid}: broken target reference link: {link[1]}")
            if url.fragment:
                def anchor(title: str) -> str:
                    return re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")

                if unquote(url.fragment) not in {anchor(title) for _, _, title in _headings(_document(repo, entries, name).splitlines())}:
                    raise ValueError(f"{fid}: broken target reference anchor: {link[1]}")


def _feature_acceptance(files: list[tuple[str, bytes]], fid: str) -> dict:
    layout = authority_layout(files)
    if layout is None or fid not in layout.by_id:
        raise ValueError(f"{fid}: missing pinned authority feature")
    feat = layout.feature(fid)
    contents = dict(files)
    req_blobs = [(path, contents[path]) for path in feat.req_files if path in contents]
    if not req_blobs:
        raise ValueError(f"{fid}: missing pinned requirement files")
    criteria = parse_acceptance(req_blobs)
    low, high = feat.band
    if any(not low <= int(row["req"].removeprefix("REQ-")) <= high for row in criteria.values()):
        raise ValueError(f"{fid}: pinned requirements outside the mapped REQ band")
    mapped_sections(files, [row["req"] for row in criteria.values()])
    return criteria


def _aliases(entry: tuple, fid: str, criteria: dict | None = None) -> dict[str, list[str]]:
    _, row = entry
    aliases = row.get("aliases")
    if (row.keys() != {"feature", "aliases"} or not isinstance(aliases, dict) or not aliases
            or any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", handle) or not isinstance(ids, list) or not ids
                   or any(not isinstance(cid, str) or not re.fullmatch(r"AC-[1-9][0-9]*-[1-9][0-9]*", cid)
                          or (criteria is not None and cid not in criteria) for cid in ids) or len(set(ids)) != len(ids)
                   for handle, ids in aliases.items())):
        raise ValueError(f"{fid}: trace aliases must join local handles to exact acceptance IDs")
    return aliases


def _locator(locator: dict, component: str, *, section_required: bool) -> None:
    if (not isinstance(locator, dict) or locator.keys() - {"path", "section", "symbol", "line"}
            or not _path(locator.get("path"), component)
            or ((section_required or "section" in locator) and
                (not locator["path"].endswith(".md") or not isinstance(locator.get("section"), str) or not locator["section"].strip()))):
        raise ValueError("Expected a target locator with exact path and, for local norms, one heading")


def _outside(text: str, headings: set[str]) -> str:
    lines = text.splitlines(keepends=True)
    spans = sorted(_section(text, heading)[:2] for heading in headings)
    for i, (start, end) in enumerate(spans):
        if i and start < spans[i - 1][1]:
            raise ValueError("Target primary sections overlap")
        lines[start:end] = [""] * (end - start)
    return "".join(lines)


def check_slice_candidate(target: dict, head: str, *, project: str, context: dict) -> dict:
    """Inspect the original BUILD base, admitted default branch and exact candidate; never use gh."""
    from productforge.spec_admission import _ProjectTree

    handoff = context["slice"]
    plan, snapshot = handoff["plan"], handoff["authority_snapshot"]
    base, pin, approval = handoff["base_commit"], context["pin"], handoff["specs_approval"]
    pure_fix = handoff["pure_fix"]
    component = target["integration_branch"]
    if (target["kind"] != "agentfabric" or not re.fullmatch(r"Operations/[a-zA-Z][a-zA-Z0-9_-]*", component)
            or (not pure_fix and (component != plan["source"]["component_root"]
                or snapshot["repo"].casefold() != plan["source"]["repo"].casefold())) or snapshot["branch"] != "main"):
        raise ValueError("Slice BUILD requires the admitted AgentFabric Operation and its verified default branch")
    paths = None if pure_fix else slice_paths(plan, component)
    repo = Path(target["repo"])
    default = snapshot["commit"]
    for commit in (base, default, head):
        _commit(repo, commit)
    for older, newer in ((default, base), (base, head)):
        if _git(repo, "--no-replace-objects", "merge-base", "--is-ancestor", older, newer).returncode:
            raise ValueError("Slice candidate is not on the admitted target history")
    diff = _tree_git(repo, "diff", "--no-renames", "--no-ext-diff", "--ignore-submodules=none", "--name-only", "-z", base, head, "--")
    changed = set(filter(None, diff.decode("utf-8", errors="surrogateescape").split("\0")))
    if outside := ({p for p in changed if not _path(p, component)} if paths is None else changed - paths):
        raise ValueError("Slice aggregate diff outside admitted target paths: " + ", ".join(sorted(outside)))

    repo_id = approval["repository"]
    specs_repo = Path(handoff["specs_repo"])
    if not _REF.fullmatch(pin) or not repo_id or not approval["number"] or not approval["merged_by"]:
        raise ValueError("Slice BUILD is missing its admitted Specs approval")
    sha = pin.removeprefix("Specs@")
    files = load_spec_files(specs_repo, sha, project)
    cur_layout = spec_layout.parse(dict(files))
    tree = _ProjectTree(specs_repo, project, sha)
    baseline, before, after = (_tree(repo, commit, component) for commit in (default, base, head))
    active, active_trace = _handoff_docs(repo, baseline)
    previous, previous_trace = _handoff_docs(repo, before)
    candidate, traces = _handoff_docs(repo, after)
    if previous != active or previous_trace != active_trace:
        raise ValueError("Integration base differs from admitted default-branch reference state or trace")
    transfers = {} if pure_fix else plan["transfers"]
    touched = set(snapshot["features"]) if pure_fix else set(plan["edited_features"]) | transfers.keys()
    verify_only = set() if pure_fix else set(plan["verify_only_features"])
    if not touched or touched & verify_only:
        raise ValueError("Invalid touched, verify-only or transfer scope for Slice BUILD")
    for fid in active.keys() | candidate.keys() | previous_trace.keys() | traces.keys():
        if fid not in touched or pure_fix:
            if active.get(fid) != candidate.get(fid):
                raise ValueError(f"{fid}: unapproved target reference change")
            if previous_trace.get(fid) != traces.get(fid):
                raise ValueError(f"{fid}: unapproved target trace change")
    outside_before, outside_after = {}, {}
    admitted = {cid.upper(): row for cid, row in context.get("slice_criteria", context["criteria"]).items()}
    covered = set()
    for fid in sorted(touched | verify_only):
        snapshot_row = snapshot["features"][fid]
        former = snapshot_row["authority"]
        locator = snapshot_row.get("locator")
        if locator is not None:
            _locator(locator, component, section_required=former == "specs")
        if former == "specs":
            old_pin = snapshot_row.get("ref")
            if not isinstance(old_pin, str) or not _REF.fullmatch(old_pin) or fid not in active:
                raise ValueError(f"{fid}: missing active reference at the admitted default branch")
            if locator != active[fid][0]:
                raise ValueError(f"{fid}: default-branch reference is at an unexpected locator")
            _reference(repo, baseline, locator, fid, active[fid][1], specs_repo=repo_id,
                       project=project, pin=old_pin, component=component)
        elif former != "target" or fid in active:
            raise ValueError(f"{fid}: default-branch authority contradicts the target tree")
        if locator is not None:
            doc = locator["path"]
            if "section" in locator:
                old_text = _document(repo, baseline, doc)
                b_start, b_end, b_lines = _section(old_text, locator["section"])
                i_start, i_end, i_lines = _section(_document(repo, before, doc), locator["section"])
                if b_lines[b_start:b_end] != i_lines[i_start:i_end]:
                    raise ValueError(f"{fid}: integration base changed the default-branch norm")
            elif baseline.get(doc) != before.get(doc):
                raise ValueError(f"{fid}: integration base changed the pinned target evidence")
        if fid in verify_only:
            if locator is None:
                raise ValueError(f"{fid}: verify-only feature needs a pinned locator")
            if "section" in locator:
                c_start, c_end, c_lines = _section(_document(repo, after, doc), locator["section"])
                if b_lines[b_start:b_end] != c_lines[c_start:c_end]:
                    raise ValueError(f"{fid}: verify-only primary section changed")
            elif before.get(doc) != after.get(doc):
                raise ValueError(f"{fid}: verify-only evidence path changed")
            continue

        intent = specs.feature_authority(tree, fid)
        if intent is None or intent["authority"] not in ("target", "specs"):
            raise ValueError(f"{fid}: slice writes require mapped authority intent")
        destination = intent["authority"]
        transfer = transfers.get(fid)
        if transfer != (destination if destination != former else None):
            raise ValueError(f"{fid}: unapproved or inconsistent authority transfer")
        feature_acs = _feature_acceptance(files, fid)
        selected = set(feature_acs) & admitted.keys()
        if (not selected or ((transfer or former == "target") and selected != feature_acs.keys())
                or any(feature_acs[cid] != admitted[cid] for cid in selected)):
            raise ValueError(f"{fid}: admitted criteria do not match the pinned feature obligations")
        covered.update(selected)
        if pure_fix:
            if former != "specs" or snapshot_row["ref"] != pin:
                raise ValueError(f"{fid}: pure fix requires an already-authoritative exact Specs pin")
            _reference(repo, after, locator, fid, candidate[fid][1], specs_repo=repo_id,
                       project=project, pin=pin, component=component,
                       expected_path=f"{project}/spec/{cur_layout.feature_doc(fid)}")
            c_start, c_end, c_lines = _section(_document(repo, after, doc), locator["section"])
            if b_lines[b_start:b_end] != c_lines[c_start:c_end]:
                raise ValueError(f"{fid}: pure fix changed the active primary section")
            continue

        if destination == "specs":
            if fid not in candidate:
                raise ValueError(f"{fid}: candidate is missing the required Specs reference")
            new_locator, row = candidate[fid]
            if locator and "section" in locator and locator != new_locator:
                raise ValueError(f"{fid}: replace the local norm in its primary section")
            _reference(repo, after, new_locator, fid, row, specs_repo=repo_id, project=project, pin=pin, component=component,
                       expected_path=f"{project}/spec/{cur_layout.feature_doc(fid)}")
            trace_criteria = feature_acs
        else:
            if fid in candidate:
                raise ValueError(f"{fid}: target-owned feature must not retain a Specs reference")
            new_locator = intent.get("locator")
            _locator(new_locator, component, section_required=True)
            if locator and "section" in locator and locator != new_locator:
                raise ValueError(f"{fid}: restore or update the local norm in its primary section")
            doc = _document(repo, after, new_locator["path"])
            start, end, lines = _section(doc, new_locator["section"])
            local = "".join(lines[start + 1:end])
            if not local.strip() or not any(not line.lstrip().startswith(("[", "- [", "#", "```"))
                                           for line in local.splitlines() if line.strip()):
                raise ValueError(f"{fid}: missing local normative text")
            if transfer:
                old_sha = old_pin.removeprefix("Specs@")
                old_files = load_spec_files(specs_repo, old_sha, project)
                old_layout = spec_layout.parse(dict(old_files))
                old_feat = old_layout.feature(fid)
                old_links = {
                    f"https://github.com/{repo_id}/blob/{old_sha}/{project}/spec/{p}"
                    for p in (old_feat.document, *old_feat.req_files)
                }
                pinned = dict(files)
                cur_feat = cur_layout.feature(fid)
                source_links = (pinned.get(path, b"").decode("utf-8").splitlines() for path in
                                (cur_feat.document, *cur_feat.req_files))
                if not any(target in old_links for lines in source_links
                           for _, target in specs._link_targets(specs._markdown(lines)[0])):
                    raise ValueError(f"{fid}: demotion must cite the exact previous Specs feature document")
                # Local requirements are nested under the primary feature heading.
                normalized = re.sub(r"(?m)^#{3,6}(?= REQ-)", "#", local)
                trace_criteria = parse_acceptance([(new_locator["path"], normalized.encode())])
                old_acs = _feature_acceptance(old_files, fid)
                if any(row != trace_criteria[cid] for cid, row in old_acs.items() if cid in trace_criteria):
                    raise ValueError(f"{fid}: restored acceptance ID changed meaning")
                if not old_acs.keys() <= trace_criteria.keys():
                    old_aliases = _aliases(active_trace[fid], fid, old_acs) if fid in active_trace else {}
                    new_aliases = _aliases(traces[fid], fid, trace_criteria) if fid in traces else {}
                    replaced = {cid for handle, ids in old_aliases.items() for cid in ids
                                if handle in new_aliases and set(new_aliases[handle]) <= feature_acs.keys()}
                    if old_acs.keys() - trace_criteria.keys() - replaced:
                        raise ValueError(f"{fid}: demotion omitted active acceptance without an approved replacement")
            else:
                trace_criteria = feature_acs

        path = new_locator["path"]
        if path not in changed or fid not in traces:
            raise ValueError(f"{fid}: missing changed target spec or trace")
        trace_path, _ = traces[fid]
        if trace_path not in changed:
            raise ValueError(f"{fid}: missing changed target trace")
        aliases = _aliases(traces[fid], fid, trace_criteria)
        expected_ids = trace_criteria.keys() if transfer else selected
        if expected_ids - {cid for ids in aliases.values() for cid in ids}:
            raise ValueError(f"{fid}: target trace omits acceptance obligations")
        if fid in active_trace and set(active_trace[fid][1]["aliases"]) - aliases.keys():
            raise ValueError(f"{fid}: target trace silently dropped a local handle")
        outside_after.setdefault(path, set()).add(new_locator["section"])
        if locator and "section" in locator:
            outside_before.setdefault(locator["path"], set()).add(locator["section"])

    if covered != admitted.keys():
        raise ValueError("Slice BUILD criteria outside touched feature ownership")
    for path, headings in outside_after.items():
        if any(trace_path == path for trace_path, _ in traces.values()):
            raise ValueError(f"{path}: separate target spec and trace files are required")
        original = _document(repo, before, path) if path in before else ""
        current = _document(repo, after, path)
        if _outside(original, outside_before.get(path, set())).rstrip("\r\n") != _outside(current, headings).rstrip("\r\n"):
            raise ValueError(f"{path}: text outside the approved primary sections changed")
    return {"base_commit": base, "integration_head": head, "changed_paths": sorted(changed), "specs_pin": pin}


async def run_slice_check(target: dict, head: str, *, project: str, context: dict) -> dict:
    evidence = None
    try:
        await assert_integration(target, head)
        evidence = await asyncio.to_thread(check_slice_candidate, target, head, project=project, context=context)
        await assert_integration(target, head)
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError) as error:
        summary, passed = f"Slice BUILD check failed: {error}", False
        evidence = None
    else:
        summary, passed = "통합 커밋의 슬라이스 범위와 권위 이관을 확인했습니다.", True
    return {"checks_passed": passed, "summary": summary, "slice_evidence": evidence,
            "checks": [{"scope": "slice", "command": "ProductForge: compare admitted Git trees and authority",
                        "exit_code": 0 if passed else 1, "timed_out": False, "runner_error": None,
                        "stdout_tail": "" if not passed else summary, "stderr_tail": "" if passed else summary[-TAIL_CHARACTERS:]}]}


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
