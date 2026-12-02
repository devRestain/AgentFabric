"""Collect command evidence for reviewer judgments of a build segment."""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
from pathlib import Path
from typing import Any

from temporalio import activity

from productforge.models import EvalInput
from productforge.config import run_dir, validate_project_id

COMMAND_TIMEOUT_SECONDS = 120
TAIL_CHARACTERS = 4000


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _environment(worktree: Path, prefixes: list[str]) -> dict[str, str]:
    directories = []
    for entry in prefixes:
        path = Path(entry)
        if not entry or path.is_absolute() or ".." in path.parts:
            raise ValueError("Evaluation PATH entries must be relative directories without '..'")
        directories.append(str(worktree / path))
    env = dict(os.environ)
    if directories:
        env["PATH"] = os.pathsep.join([*directories, env.get("PATH", os.defpath)])
    return env


def _kill_group(process: asyncio.subprocess.Process) -> None:
    # Kill descendants too: a child holding a pipe must not outlive the timeout.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


async def _run_command(command: str, worktree: Path, env: dict[str, str]) -> dict[str, Any]:
    try:
        process = await asyncio.create_subprocess_exec(
            "bash", "-c", command,
            cwd=worktree,
            env=env,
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
        stdout, stderr = await asyncio.wait_for(
            asyncio.shield(output), timeout=COMMAND_TIMEOUT_SECONDS,
        )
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
    env = _environment(worktree, params.path)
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
            execution = await _run_command(command, worktree, env)
            record.update(execution)
            outcome.update(
                exit_code=execution["exit_code"],
                stdout_tail=execution["stdout"][-TAIL_CHARACTERS:],
                stderr_tail=execution["stderr"][-TAIL_CHARACTERS:],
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


@activity.defn(name="evaluate_acceptance")
async def evaluate_acceptance(params: EvalInput) -> dict[str, Any]:
    """Temporal entry point; workflows import EvalInput from this module."""
    return await run_evaluation(params)
