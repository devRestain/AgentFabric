"""Command evidence and typed System One judgments for a build segment."""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import signal
from pathlib import Path
from typing import Any

from temporalio import activity
from typesafe_sdk import AsyncTypeSafeClient, Noul, RetryPolicy

from productforge import system_one
from productforge.models import EvalInput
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
    "sufficiency": {
        "instructions": "Does the command evidence below contain every observation the expected result names?",
        "evidence_start": "<command_evidence>",
        "evidence_end": "</command_evidence>",
        "criteria": {
            "true": (
                "The recorded exit code, stdout, and stderr include every observation named in "
                "the expected result for each invocation."
            ),
            "false": (
                "At least one observation named in the expected result is missing, truncated, or "
                "not recorded in the evidence, such as an earlier invocation's exit code or "
                "uncaptured stdout or stderr."
            ),
        },
        "sufficient_above": 0.7,
        "insufficient_below": 0.3,
    },
}


def _question_id(ac: str, kind: str) -> str:
    return f"{ac}:{kind}"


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


def _build_question(rule: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    return Noul(
        instructions=(
            rule["instructions"] + "\n\n" + rule["evidence_start"] + "\n"
            + json.dumps(data, ensure_ascii=False, indent=2)
            + "\n" + rule["evidence_end"]
        ),
        criteria=rule["criteria"],
    ).model_dump(mode="json")


def _fit_questions(
    ac: str, details: dict[str, Any], base: dict[str, Any],
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Fit both questions for one criterion by shrinking only tails, preserving normative text."""
    stdout, stderr = details["stdout_tail"], details["stderr_tail"]
    longest = max(len(stdout), len(stderr))

    def candidate(cap: int) -> tuple[dict[str, Any], dict[str, Any]]:
        data = {
            **details,
            "stdout_tail": stdout[-cap:] if cap else "",
            "stderr_tail": stderr[-cap:] if cap else "",
            "tails_truncated": cap < longest,
            "original_tail_characters": {"stdout": len(stdout), "stderr": len(stderr)},
        }
        pair = {
            _question_id(ac, kind): _build_question(rule, data)
            for kind, rule in QUESTIONS.items()
        }
        return pair, data

    def fits(pair: dict[str, Any]) -> bool:
        # Including the whole envelope budgets shared state in every estimate;
        # each question must fit MAX_QUESTION_TOKENS and the pair must fit
        # MAX_REQUEST_TOKENS so both Nouls always share one request.
        return (
            _estimated_tokens({**base, "questions": pair}) <= MAX_REQUEST_TOKENS
            and all(
                _estimated_tokens({**base, "questions": {qid: question}}) <= MAX_QUESTION_TOKENS
                for qid, question in pair.items()
            )
        )

    pair, data = candidate(longest)
    if fits(pair):
        return pair, data
    pair, data = candidate(0)
    if not fits(pair):
        return None, data
    low, high = 0, longest
    while low < high:
        middle = (low + high + 1) // 2
        if fits(candidate(middle)[0]):
            low = middle
        else:
            high = middle - 1
    return candidate(low)


def _request_chunks(
    base: dict[str, Any], criterion_questions: dict[str, dict[str, Any]],
) -> list[tuple[list[str], dict[str, Any]]]:
    chunks = []
    batch_acs: list[str] = []
    batch: dict[str, Any] = {}
    for ac, pair in criterion_questions.items():
        expanded = {**batch, **pair}
        if batch and _estimated_tokens({**base, "questions": expanded}) > MAX_REQUEST_TOKENS:
            chunks.append((batch_acs, {**base, "questions": batch}))
            batch_acs = []
            batch = {}
        batch_acs.append(ac)
        batch.update(pair)
    if batch:
        chunks.append((batch_acs, {**base, "questions": batch}))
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
            for qid in payload["questions"]:
                probability = response.nouls[qid].noul
                if (
                    isinstance(probability, bool)
                    or not isinstance(probability, (int, float))
                    or not math.isfinite(probability)
                    or not 0 <= probability <= 1
                ):
                    raise ValueError("Invalid Noul probability")
                bundle[qid] = probability
        except Exception as error:
            errors.update({qid: type(error).__name__ for qid in payload["questions"]})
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
    criterion_questions: dict[str, dict[str, Any]] = {}
    acceptance_rule = QUESTIONS["acceptance"]
    sufficiency_rule = QUESTIONS["sufficiency"]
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
            "probability": None, "sufficiency_probability": None,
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
            details = {
                "criterion": criterion["text"], "expected": criterion["expected"],
                "command": command, "exit_code": outcome["exit_code"],
                "stdout_tail": outcome["stdout_tail"], "stderr_tail": outcome["stderr_tail"],
                "timed_out": execution["timed_out"], "runner_error": execution["runner_error"],
            }
            pair, sent_evidence = _fit_questions(ac, details, base)
            record["system_one_truncated"] = sent_evidence["tails_truncated"]
            record["system_one_tail_characters"] = {
                "stdout": len(sent_evidence["stdout_tail"]),
                "stderr": len(sent_evidence["stderr_tail"]),
            }
            if pair is None:
                record["system_one_error"] = "QuestionSizeLimitExceeded"
            else:
                criterion_questions[ac] = pair
        record.update(outcome)
        evidence[ac] = record
        results.append(outcome)
        _write_json(Path(outcome["evidence_file"]), record)

    if criterion_questions:
        chunks = _request_chunks(base, criterion_questions)
        payloads = [payload for _, payload in chunks]
        # Only the body is recorded: never serialize the client, credentials,
        # headers or SDK exception messages (which can echo request metadata).
        for index, (chunk_acs, payload) in enumerate(chunks, 1):
            request_file = evidence_dir / f"system_one_request_{index:03d}.json"
            _write_json(request_file, payload)
            for ac in chunk_acs:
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
            errors = {
                qid: type(error).__name__
                for pair in criterion_questions.values()
                for qid in pair
            }
        for outcome in results:
            ac = outcome["ac"]
            if ac not in criterion_questions:
                continue
            accept_id = _question_id(ac, "acceptance")
            suff_id = _question_id(ac, "sufficiency")
            probability = probabilities.get(accept_id)
            sufficiency = probabilities.get(suff_id)
            outcome["probability"] = probability
            outcome["sufficiency_probability"] = sufficiency
            if (
                probability is not None
                and sufficiency is not None
                and sufficiency > sufficiency_rule["sufficient_above"]
            ):
                if probability > acceptance_rule["met_above"]:
                    outcome["status"] = "met"
                elif probability < acceptance_rule["unmet_below"]:
                    outcome["status"] = "unmet"
            record = evidence[ac]
            record.update(outcome)
            error_name = errors.get(accept_id) or errors.get(suff_id)
            if error_name:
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
