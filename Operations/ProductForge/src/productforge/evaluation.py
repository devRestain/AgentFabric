"""Command evidence and typed System One judgments for a build segment."""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from temporalio import activity
from typesafe_sdk import AsyncTypeSafeClient, Noul, RetryPolicy

from productforge import system_one
from productforge.config import load_executors, run_dir, validate_project_id

COMMAND_TIMEOUT_SECONDS = 120
TAIL_CHARACTERS = 4000

# Keep the judgment wording, concrete outcomes and routing thresholds together.
QUESTIONS = {
    "acceptance": {
        "instructions": "Does the command evidence in `{state_path}` demonstrate the expected result?",
        "criteria": {
            "true": (
                "The recorded exit code and output show the expected result for the criterion. "
                "An expected failure, such as an invalid-input test, counts when its recorded "
                "exit code and output match the expected result."
            ),
            "false": (
                "The command evidence shows a different result: an unexpected exit code, "
                "a failing assertion, or output that contradicts the expected result."
            ),
        },
        "met_above": 0.7,
        "unmet_below": 0.3,
    },
}


@dataclass
class EvalInput:
    """Acceptance criteria already loaded from the segment's approved spec."""

    workflow_id: str
    project: str
    worktree: str
    criteria: list[dict[str, Any]]
    path: list[str]
    segment: int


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


async def _ask(api: AsyncTypeSafeClient, payload: dict[str, Any]) -> Any:
    # Temporal owns retries; one segment evaluation makes one bundled request.
    return await api.system_one(**payload, retry=RetryPolicy(max_retries=0))


async def run_evaluation(
    params: EvalInput,
    *,
    api: AsyncTypeSafeClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Collect evidence, then classify it; injected clients remain caller-owned.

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
    evidence = {}
    state: dict[str, Any] = {"criteria": {}}
    questions = {}
    rule = QUESTIONS["acceptance"]
    for criterion in params.criteria:
        ac = criterion["id"]
        command = criterion["command"]
        record = {
            "workflow_id": params.workflow_id, "project": params.project,
            "segment": params.segment, "worktree": str(worktree),
            "criterion": dict(criterion),
        }
        outcome = {
            "ac": ac, "status": "observable" if command is None else "unsettled",
            "command": command, "exit_code": None, "stdout_tail": "", "stderr_tail": "",
            "probability": None, "evidence_file": str(evidence_dir / f"{ac}.json"),
        }
        if command is not None:
            execution = await _run_command(command, worktree, env)
            record.update(execution)
            outcome.update(
                exit_code=execution["exit_code"],
                stdout_tail=execution["stdout"][-TAIL_CHARACTERS:],
                stderr_tail=execution["stderr"][-TAIL_CHARACTERS:],
            )
            # Stable field names and explicit paths bind each independent Noul
            # to its own evidence, rather than relying on the question ID.
            state["criteria"][ac] = {
                "criterion": criterion["text"], "expected": criterion["expected"],
                "command": command, "exit_code": outcome["exit_code"],
                "stdout_tail": outcome["stdout_tail"], "stderr_tail": outcome["stderr_tail"],
                "timed_out": execution["timed_out"], "runner_error": execution["runner_error"],
            }
            questions[ac] = Noul(
                instructions=rule["instructions"].format(state_path=f"criteria.{ac}"),
                criteria=rule["criteria"],
            ).model_dump(mode="json")
        record.update(outcome)
        evidence[ac] = record
        results.append(outcome)
        _write_json(Path(outcome["evidence_file"]), record)

    if questions:
        payload = {
            "model": load_executors()["system1"].model,
            "state": state,
            "questions": questions,
        }
        # Only the body is recorded: never serialize the client, credentials,
        # headers or SDK exception messages (which can echo request metadata).
        _write_json(evidence_dir / "system_one_request.json", payload)
        probabilities = {}
        error_name = None
        try:
            if api is None:
                async with system_one.client() as owned_api:
                    response = await _ask(owned_api, payload)
            else:
                response = await _ask(api, payload)
            # Validate the entire bundle before applying any answer. Missing or
            # malformed answers are response errors, never partial successes.
            for ac in questions:
                probability = response.nouls[ac].noul
                if (
                    isinstance(probability, bool)
                    or not isinstance(probability, (int, float))
                    or not math.isfinite(probability)
                    or not 0 <= probability <= 1
                ):
                    raise ValueError("Invalid Noul probability")
                probabilities[ac] = probability
        except Exception as error:
            probabilities.clear()
            error_name = type(error).__name__
        for outcome in results:
            ac = outcome["ac"]
            if ac not in questions:
                continue
            probability = probabilities.get(ac)
            outcome["probability"] = probability
            if probability is not None:
                if probability > rule["met_above"]:
                    outcome["status"] = "met"
                elif probability < rule["unmet_below"]:
                    outcome["status"] = "unmet"
            record = evidence[ac]
            record.update(outcome)
            if error_name is not None:
                record["system_one_error"] = error_name
            _write_json(Path(outcome["evidence_file"]), record)

    return {
        "results": results,
        "summary_counts": {
            status: sum(result["status"] == status for result in results)
            for status in ("met", "unmet", "unsettled", "observable")
        },
    }


@activity.defn(name="evaluate_acceptance")
async def evaluate_acceptance(params: EvalInput) -> dict[str, Any]:
    """Temporal entry point; workflows import EvalInput from this module."""
    return await run_evaluation(params)
