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
MAX_REQUEST_TOKENS = 40_000
MAX_QUESTION_TOKENS = 20_000

# Keep the judgment wording, concrete outcomes and routing thresholds together.
QUESTIONS = {
    "acceptance": {
        "instructions": "Does the command evidence below demonstrate the expected result for this criterion?",
        "evidence_start": "<command_evidence>",
        "evidence_end": "</command_evidence>",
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
    # Temporal owns retries; do not repeat an individual chunk inside the SDK.
    return await api.system_one(**payload, retry=RetryPolicy(max_retries=0))


def _estimated_tokens(value: dict[str, Any]) -> int:
    # Count serialized JSON, including escaping and framing, at chars/3.
    # ASCII escaping conservatively counts Unicode too, rather than treating
    # every non-ASCII character as just a third of a token.
    return math.ceil(len(json.dumps(value, ensure_ascii=True)) / 3)


def _fit_question(
    ac: str, details: dict[str, Any], base: dict[str, Any],
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Fit one question by shrinking only tails, preserving normative text."""
    rule = QUESTIONS["acceptance"]
    stdout, stderr = details["stdout_tail"], details["stderr_tail"]
    longest = max(len(stdout), len(stderr))
    limit = min(MAX_QUESTION_TOKENS, MAX_REQUEST_TOKENS)

    def candidate(cap: int) -> tuple[dict[str, Any], dict[str, Any]]:
        data = {
            **details,
            "stdout_tail": stdout[-cap:] if cap else "",
            "stderr_tail": stderr[-cap:] if cap else "",
            "tails_truncated": cap < longest,
            "original_tail_characters": {"stdout": len(stdout), "stderr": len(stderr)},
        }
        question = Noul(
            instructions=(
                rule["instructions"] + "\n\n" + rule["evidence_start"] + "\n"
                + json.dumps(data, ensure_ascii=False, indent=2)
                + "\n" + rule["evidence_end"]
            ),
            criteria=rule["criteria"],
        ).model_dump(mode="json")
        return question, data

    def fits(question: dict[str, Any]) -> bool:
        # Including the whole envelope also budgets shared state in every
        # per-question estimate and leaves headroom below Jev's actual limits.
        return _estimated_tokens({**base, "questions": {ac: question}}) <= limit

    question, data = candidate(longest)
    if fits(question):
        return question, data
    question, data = candidate(0)
    if not fits(question):
        return None, data
    low, high = 0, longest
    while low < high:
        middle = (low + high + 1) // 2
        if fits(candidate(middle)[0]):
            low = middle
        else:
            high = middle - 1
    return candidate(low)


def _request_chunks(base: dict[str, Any], questions: dict[str, Any]) -> list[dict[str, Any]]:
    chunks = []
    batch: dict[str, Any] = {}
    for ac, question in questions.items():
        expanded = {**batch, ac: question}
        if batch and _estimated_tokens({**base, "questions": expanded}) > MAX_REQUEST_TOKENS:
            chunks.append({**base, "questions": batch})
            batch = {}
        batch[ac] = question
    if batch:
        chunks.append({**base, "questions": batch})
    return chunks


async def _judge_chunks(
    api: AsyncTypeSafeClient, payloads: list[dict[str, Any]],
) -> tuple[dict[str, float], dict[str, str]]:
    probabilities = {}
    errors = {}
    for payload in payloads:
        bundle = {}
        try:
            response = await _ask(api, payload)
            # Apply a chunk only after every answer in it is valid. An error
            # leaves this chunk unsettled while other chunks can still succeed.
            for ac in payload["questions"]:
                probability = response.nouls[ac].noul
                if (
                    isinstance(probability, bool)
                    or not isinstance(probability, (int, float))
                    or not math.isfinite(probability)
                    or not 0 <= probability <= 1
                ):
                    raise ValueError("Invalid Noul probability")
                bundle[ac] = probability
        except Exception as error:
            errors.update({ac: type(error).__name__ for ac in payload["questions"]})
        else:
            probabilities.update(bundle)
    return probabilities, errors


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
    # OpenAPI requires state but permits strings, objects and arrays (including
    # empty ones). Use a small non-empty object; evidence belongs to its question.
    base = {
        "model": load_executors()["system1"].model,
        "state": {"project": params.project},
    } if any(item["command"] is not None for item in params.criteria) else {}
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
            details = {
                "criterion": criterion["text"], "expected": criterion["expected"],
                "command": command, "exit_code": outcome["exit_code"],
                "stdout_tail": outcome["stdout_tail"], "stderr_tail": outcome["stderr_tail"],
                "timed_out": execution["timed_out"], "runner_error": execution["runner_error"],
            }
            question, sent_evidence = _fit_question(ac, details, base)
            record["system_one_truncated"] = sent_evidence["tails_truncated"]
            record["system_one_tail_characters"] = {
                "stdout": len(sent_evidence["stdout_tail"]),
                "stderr": len(sent_evidence["stderr_tail"]),
            }
            if question is None:
                record["system_one_error"] = "QuestionSizeLimitExceeded"
            else:
                questions[ac] = question
        record.update(outcome)
        evidence[ac] = record
        results.append(outcome)
        _write_json(Path(outcome["evidence_file"]), record)

    if questions:
        payloads = _request_chunks(base, questions)
        # Only the body is recorded: never serialize the client, credentials,
        # headers or SDK exception messages (which can echo request metadata).
        for index, payload in enumerate(payloads, 1):
            request_file = evidence_dir / f"system_one_request_{index:03d}.json"
            _write_json(request_file, payload)
            for ac in payload["questions"]:
                evidence[ac]["system_one_request_file"] = str(request_file)
        probabilities = {}
        errors = {}
        try:
            if api is None:
                async with system_one.client() as owned_api:
                    probabilities, errors = await _judge_chunks(owned_api, payloads)
            else:
                probabilities, errors = await _judge_chunks(api, payloads)
        except Exception as error:
            probabilities.clear()
            errors = {ac: type(error).__name__ for ac in questions}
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
            if ac in errors:
                record["system_one_error"] = errors[ac]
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
