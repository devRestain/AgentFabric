"""Collect command evidence for reviewer judgments of a build segment."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
import json
import os
import re
import shlex
import signal
from pathlib import Path
from typing import Any

from operationkit import core
from operationkit.canonical import canonical, sha256
from temporalio import activity

from productforge import schemas, work_records
from productforge.config import run_dir, validate_project_id
from productforge.git_ops import diff_between
from productforge.hc_client import HcClient, run_interactive_node
from productforge.models import EvalInput

COMMAND_TIMEOUT_SECONDS = 15 * 60
TAIL_CHARACTERS = 4000


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _path_prefixes(worktree: Path, prefixes: list[str]) -> list[str]:
    directories = []
    for entry in prefixes:
        path = Path(entry)
        if not entry or path.is_absolute() or ".." in path.parts:
            raise ValueError("Evaluation PATH entries must be relative directories without '..'")
        directories.append(str(worktree / path))
    return directories


def _kill_group(process: asyncio.subprocess.Process) -> None:
    # Kill descendants too: a child holding a pipe must not outlive the timeout.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


async def _run_command(command: str, worktree: Path, *, path_prefixes: Sequence[str] = (), observe=None) -> dict[str, Any]:
    script = ""
    if path_prefixes:
        script += f'export PATH={shlex.quote(os.pathsep.join(path_prefixes))}:"$PATH"\n'
    try:
        process = await asyncio.create_subprocess_exec(
            "bash", "-c", script + command,
            cwd=worktree,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as error:
        return {
            "exit_code": None, "stdout": "", "stderr": "", "timed_out": False,
            "runner_error": type(error).__name__,
        }
    output = asyncio.create_task(process.communicate())
    timed_out = False
    try:
        async with asyncio.timeout(COMMAND_TIMEOUT_SECONDS):
            while observe is not None and not output.done():
                observe()
                await asyncio.wait([output], timeout=10)
            stdout, stderr = await asyncio.shield(output)
    except TimeoutError:
        timed_out = True
        _kill_group(process)
        stdout, stderr = await output
    except asyncio.CancelledError:
        _kill_group(process)
        await output
        raise
    return {
        "exit_code": process.returncode,
        "stdout": stdout.decode("utf-8", errors="replace"),
        "stderr": stderr.decode("utf-8", errors="replace"),
        "timed_out": timed_out,
        "runner_error": None,
    }


async def run_evaluation(
    params: EvalInput,
    *,
    root: Path | None = None,
    observe=None,
) -> dict[str, Any]:
    """Collect evidence without deciding whether any criterion is met.

    ``root`` follows the existing Activity helpers' test-only State isolation
    convention. Production paths are derived by productforge.config.
    """
    validate_project_id(params.project)
    if type(params.segment) is not int or params.segment < 1:
        raise ValueError("Evaluation segment must be a positive integer")
    worktree = Path(params.worktree)
    if not worktree.is_absolute() or not worktree.is_dir():
        raise ValueError("Evaluation worktree must be an existing absolute directory")
    path_prefixes = _path_prefixes(worktree, params.path)
    evidence_dir = run_dir(params.workflow_id, root=root) / "evidence"
    seen = set()
    for criterion in params.criteria:
        ac = criterion["id"]
        if not isinstance(ac, str) or not re.fullmatch(r"AC-\d+-\d+", ac) or ac in seen:
            raise ValueError("Evaluation criteria require unique AC-<n>-<m> identifiers")
        seen.add(ac)
        if criterion["command"] is not None and (
            not isinstance(criterion["command"], str) or not criterion["command"].strip()
        ):
            raise ValueError("A command criterion requires a non-empty command")
    evidence_dir.mkdir(parents=True, exist_ok=True)

    results = []
    for criterion in params.criteria:
        ac = criterion["id"]
        command = criterion["command"]
        record = {
            "workflow_id": params.workflow_id, "project": params.project,
            "segment": params.segment, "worktree": str(worktree),
            "criterion": dict(criterion),
        }
        outcome = {
            "ac": ac, "status": "observable" if command is None else "pending_review",
            "command": command, "exit_code": None, "stdout_tail": "", "stderr_tail": "",
            "evidence_file": str(evidence_dir / f"{ac}.json"),
        }
        if command is not None:
            execution = await _run_command(command, worktree, path_prefixes=path_prefixes, observe=observe)
            record.update(execution)
            outcome.update(
                exit_code=execution["exit_code"],
                stdout_tail=execution["stdout"][-TAIL_CHARACTERS:],
                stderr_tail=execution["stderr"][-TAIL_CHARACTERS:],
                timed_out=execution["timed_out"], runner_error=execution["runner_error"],
            )
        record.update(outcome)
        results.append(outcome)
        _write_json(Path(outcome["evidence_file"]), record)

    return {
        "results": results,
        "summary_counts": {
            status: sum(result["status"] == status for result in results)
            for status in ("pending_review", "observable")
        },
    }


async def run_segment_evaluation(params: dict, *, root: Path | None = None, hc: HcClient | None = None) -> dict:
    """Collect Verify evidence and have the independent EvalOfficer judge the closed segment."""
    from productforge.build_activities import assert_integration, _requirement_context

    workflow_id, project, segment = params["effect_id"], params["project"], params["segment"]
    target, head = params["target"], params["integration_head"]
    checkout = Path(target["integration_worktree"])
    await assert_integration(target, head)
    directory = run_dir(workflow_id, root)
    directory.mkdir(parents=True, exist_ok=True)
    patch = directory / "integrated.patch"
    patch_data = (await diff_between(checkout, params["initial_head"], head)).encode("utf-8")
    work_records.publish_json(patch, patch_data)
    criteria = params["criteria"]

    def observe() -> None:
        if activity.in_activity():
            activity.heartbeat({"stage": "verify", "segment": segment})

    evidence = await run_evaluation(EvalInput(workflow_id, project, str(checkout), criteria, segment=segment),
                                    root=root, observe=observe)
    await assert_integration(target, head)
    graph_evidence = []
    for entry in params["graph_evidence"]:
        ref = entry["result_reference"]
        path = work_records.artifact_path(params["work_id"], ref, root)
        if path.resolve() != path or path.is_symlink():
            raise ValueError("Work evidence must not traverse symlinks")
        if core.prefixed(sha256(path.read_bytes())) != ref["content_digest"]:
            raise ValueError("Work evidence no longer matches the Activity receipt")
        graph_evidence.append({**entry, "result_file": str(path)})
    bundle = {
        "checkpoint_digest": params["checkpoint_digest"], "integration_head": head,
        "graph_state": params["graph_state"], "graph_evidence": graph_evidence, "command_evidence": evidence["results"],
        "command_evidence_digests": {entry["ac"]: core.prefixed(sha256(Path(entry["evidence_file"]).read_bytes()))
                                     for entry in evidence["results"]},
        "integrated_diff": {"path": str(patch), "digest": core.prefixed(sha256(patch_data))},
    }
    result = directory / "eval-officer.json"
    bundle_path = directory / "evidence.json"
    requirements = _requirement_context(params["requirement_sections"], [row["req"] for row in criteria],
                                        params["spec_sha"], directory, "eval_review", segment,
                                        references=params.get("reference_files"))
    prompt = f"""# Evaluate closed build segment {segment}

Checkpoint digest: `{params['checkpoint_digest']}`. Exact integration head: `{head}`.
The complete integrated diff is `{patch}`. Command and graph evidence (including check and
review results and their references) is in `{bundle_path}`. Read the evidence; executor
claims alone are not proof. Worktree `{checkout}` is read-only. Do not change it or launch agents.

{requirements}

## Criteria to judge (admitted descriptions and pinned Verify entries)
{json.dumps(list(zip(params['admitted_criteria'], criteria, strict=True)), ensure_ascii=False, indent=2)}

## Previously satisfied criteria (regression context)
{json.dumps(params.get('previously_satisfied', []), ensure_ascii=False, indent=2)}

Judge every AC listed for judgment exactly once: met, unmet, or not_run. Missing evidence
is not_run. An earlier pass is not evidence of a pass on this head. Review cross-task coherence
across the full diff. Tie findings to the affected criteria and mark regressions as unmet.
A blocking technical finding must have an unmet criterion. Only genuine specification gaps are needs_spec.
Only a leading `$ ` code span marks a Verify command. Unmarked spans are prose.
A failed, timed-out or unexecuted command precludes met for its AC, even after a manual rerun.
Write only JSON to {result}, with a short Korean summary, and stop.
{schemas.schema_json('eval_review')}
"""
    work_records.publish_json(bundle_path, canonical(bundle))
    return await judge_segment(params, prompt, bundle, root=root, hc=hc)


async def judge_segment(params: dict, prompt: str, bundle: dict, *, root: Path | None, hc: HcClient | None) -> dict:
    """Use the same evidence gate on first launch, correction and reconciliation."""
    from productforge.build_activities import assert_integration, _normalize_questions

    workflow_id, project, segment = params["effect_id"], params["project"], params["segment"]
    target, head = params["target"], params["integration_head"]
    checkout = Path(target["integration_worktree"])
    directory = run_dir(workflow_id, root)
    result = directory / "eval-officer.json"
    commands = {row["id"]: row["command"] for row in params["criteria"]}
    passed = [row["ac"] for row in bundle["command_evidence"]
              if row["command"] is not None and row["command"] == commands[row["ac"]]
              and row["exit_code"] == 0 and not row["timed_out"] and row["runner_error"] is None]
    token = schemas.eval_target_criteria.set({ac: cmd is None or ac in passed for ac, cmd in commands.items()})
    try:
        evaluated = await run_interactive_node(
            role=params["evaluator_role"], executor_ref=params["executor_ref"], role_bindings=params["role_bindings"],
            node="eval_review", prompt=prompt,
            result_path=result, workflow_id=workflow_id, round_num=segment, cwd=checkout, run_dir=directory,
            project=project, hc=hc, slot=True, slot_root=root,
        )
        schemas.validate_node_result("eval_review", evaluated)
    finally:
        schemas.eval_target_criteria.reset(token)
    await assert_integration(target, head)
    bundle_ref = work_records.artifact_reference(core.core_id(f"{workflow_id}.evidence", "pf-evidence"), head, canonical(bundle))
    return {**evaluated, "questions": _normalize_questions(evaluated.get("questions", []), params["evaluator_role"]),
            "passed_verifies": passed, "evidence_references": [bundle_ref]}
