"""Offline acceptance runner, evidence and bundled TypeSafe judgment checks."""

from __future__ import annotations

import json
import shlex
import signal
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from temporalio.converter import DataConverter
from typesafe_sdk import AsyncTypeSafeClient, SystemOneResponse

from productforge import evaluation, system_one
from productforge.config import run_dir
from productforge.evaluation import EvalInput, evaluate_acceptance, run_evaluation


class FakeClient:
    def __init__(self, probabilities: dict[str, float], error: Exception | None = None):
        self.probabilities = probabilities
        self.error = error
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    async def system_one(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return SystemOneResponse(
            model=kwargs["model"], usage={"input_tokens": 1, "output_tokens": 1},
            answers={
                ac: {"type": "noul", "noul": probability}
                for ac, probability in self.probabilities.items()
                if ac in kwargs["questions"]
            },
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True


@pytest.fixture(autouse=True)
def forbid_live_client(monkeypatch):
    def forbidden(**kwargs):
        pytest.fail("Every evaluation test must inject an offline client")

    monkeypatch.setattr(system_one, "client", forbidden)


def criterion(ac="AC-1-1", command="true", expected="exits 0"):
    return {
        "id": ac, "req": "REQ-1", "text": "The command meets its acceptance criterion.",
        "verify": expected if command is None else f"`{command}` {expected}",
        "command": command, "expected": expected,
    }


def params(worktree: Path, criteria=None, path=None):
    return EvalInput(
        workflow_id="pf-demo-build-s1", project="demo", worktree=str(worktree),
        criteria=[criterion()] if criteria is None else criteria,
        path=[] if path is None else path, segment=1,
    )


def evidence(result):
    return json.loads(Path(result["evidence_file"]).read_text(encoding="utf-8"))


def request(root: Path, index=1):
    return json.loads(
        (run_dir("pf-demo-build-s1", root=root) / f"evidence/system_one_request_{index:03d}.json").read_text()
    )


def question_evidence(question):
    block = question["instructions"].split("<command_evidence>\n", 1)[1]
    return json.loads(block.rsplit("\n</command_evidence>", 1)[0])


@pytest.mark.asyncio
async def test_runner_uses_bash_cwd_closed_stdin_and_records_nonzero_exit(tmp_path):
    worktree = tmp_path / "target with spaces"
    worktree.mkdir()
    command = 'a=(bash array); printf "%s|%s|" "${a[*]}" "$PWD"; cat; printf error >&2; exit 7'
    api = FakeClient({"AC-1-1": 0.9})
    output = await run_evaluation(
        params(worktree, [criterion(command=command, expected="prints the directory and exits 7")]),
        api=api, root=tmp_path,
    )
    result, = output["results"]
    assert result["exit_code"] == 7
    assert result["stdout_tail"] == f"bash array|{worktree}|"
    assert result["stderr_tail"] == "error"
    # A negative test may expect a nonzero exit; the judgment comes from Noul.
    assert result["status"] == "met"
    assert output["summary_counts"] == {"met": 1, "unmet": 0, "unsettled": 0, "observable": 0}
    record = evidence(result)
    assert record["stdout"] == result["stdout_tail"]
    assert record["stderr"] == "error"
    assert record["exit_code"] == 7
    assert record["status"] == "met"
    assert record["criterion"]["expected"] == "prints the directory and exits 7"
    assert record["segment"] == 1
    assert Path(result["evidence_file"]).name == "AC-1-1.json"
    assert not api.closed  # Externally supplied clients remain caller-owned.


@pytest.mark.asyncio
async def test_timeout_kills_children_and_preserves_partial_output(tmp_path, monkeypatch):
    assert evaluation.COMMAND_TIMEOUT_SECONDS == 120
    monkeypatch.setattr(evaluation, "COMMAND_TIMEOUT_SECONDS", 0.2)
    output = await run_evaluation(
        params(tmp_path, [criterion(command="printf begun; printf diagnostic >&2; sleep 30 & wait")]),
        api=FakeClient({"AC-1-1": 0.5}), root=tmp_path,
    )
    result, = output["results"]
    assert result["exit_code"] == -signal.SIGKILL
    assert result["stdout_tail"] == "begun"
    assert result["stderr_tail"] == "diagnostic"
    assert evidence(result)["timed_out"] is True
    assert question_evidence(request(tmp_path)["questions"]["AC-1-1"])["timed_out"] is True
    assert result["status"] == "unsettled"


@pytest.mark.asyncio
async def test_path_prefix_resolves_relative_to_worktree_in_declared_order(tmp_path):
    for directory, text in (("first bin", "first"), ("second", "second")):
        folder = tmp_path / directory
        folder.mkdir()
        executable = folder / "pf-test-tool"
        executable.write_text(f"#!/bin/sh\nprintf {text}\n")
        executable.chmod(0o755)
    output = await run_evaluation(
        params(tmp_path, [criterion(command="pf-test-tool")], path=["first bin", "second"]),
        api=FakeClient({"AC-1-1": 0.9}), root=tmp_path,
    )
    assert output["results"][0]["stdout_tail"] == "first"
    assert output["results"][0]["exit_code"] == 0


@pytest.mark.asyncio
async def test_tails_are_characters_and_evidence_retains_full_output(tmp_path):
    script = "import sys; sys.stdout.write('가'*6000); sys.stderr.write('e'*7000)"
    command = f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}"
    output = await run_evaluation(
        params(tmp_path, [criterion(command=command)]),
        api=FakeClient({"AC-1-1": 0.8}), root=tmp_path,
    )
    result, = output["results"]
    assert result["stdout_tail"] == "가" * 4000
    assert result["stderr_tail"] == "e" * 4000
    assert evidence(result)["stdout"] == "가" * 6000
    assert evidence(result)["stderr"] == "e" * 7000
    question_state = question_evidence(request(tmp_path)["questions"]["AC-1-1"])
    assert question_state["stdout_tail"] == result["stdout_tail"]
    assert question_state["stderr_tail"] == result["stderr_tail"]


@pytest.mark.asyncio
async def test_one_bundle_maps_probabilities_with_strict_thresholds(tmp_path):
    probabilities = [1.0, 0.70001, 0.7, 0.5, 0.3, 0.29999, 0.0]
    values = {f"AC-1-{index}": value for index, value in enumerate(probabilities, 1)}
    criteria = [criterion(ac) for ac in values]
    criteria.insert(2, criterion("AC-1-8", command=None, expected="The UI displays the result."))
    api = FakeClient(values)
    output = await run_evaluation(params(tmp_path, criteria), api=api, root=tmp_path)
    assert len(api.calls) == 1
    call, = api.calls
    assert call["state"] == {"project": "demo"}
    assert set(call["questions"]) == set(values)
    assert call["retry"].max_retries == 0
    assert output["summary_counts"] == {"met": 2, "unmet": 2, "unsettled": 3, "observable": 1}
    results = {result["ac"]: result for result in output["results"]}
    assert [results[ac]["status"] for ac in values] == [
        "met", "met", "unsettled", "unsettled", "unsettled", "unmet", "unmet",
    ]
    assert [results[ac]["probability"] for ac in values] == probabilities
    assert results["AC-1-8"]["status"] == "observable"
    for ac, question in call["questions"].items():
        assert question["type"] == "noul"
        assert question["instructions"].startswith("Does the command evidence below")
        assert set(question["criteria"]) == {"true", "false"}
        assert question_evidence(question) == {
            "criterion": criteria[0]["text"], "expected": "exits 0", "command": "true",
            "exit_code": 0, "stdout_tail": "", "stderr_tail": "",
            "timed_out": False, "runner_error": None,
            "tails_truncated": False, "original_tail_characters": {"stdout": 0, "stderr": 0},
        }


@pytest.mark.asyncio
async def test_api_error_is_all_unsettled_without_exception_or_key_leak(tmp_path, capsys):
    secret = "synthetic-offline-key-never-log-this"
    api = FakeClient({}, RuntimeError(f"Authorization: Bearer {secret}"))
    output = await run_evaluation(
        params(tmp_path, [criterion(), criterion("AC-1-2"), criterion("AC-1-3", None)]),
        api=api, root=tmp_path,
    )
    assert [result["status"] for result in output["results"]] == [
        "unsettled", "unsettled", "observable",
    ]
    assert all(result["probability"] is None for result in output["results"])
    assert evidence(output["results"][0])["system_one_error"] == "RuntimeError"
    for path in run_dir("pf-demo-build-s1", root=tmp_path).rglob("*.json"):
        assert secret not in path.read_text()
        assert "Authorization" not in path.read_text()
        assert "api_key" not in path.read_text()
    captured = capsys.readouterr()
    assert secret not in captured.out + captured.err
    assert len(api.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_probability", [float("nan"), float("inf"), -0.1, 1.1, True, "0.9", None])
async def test_invalid_probability_invalidates_entire_bundle(tmp_path, bad_probability):
    api = FakeClient({})

    async def invalid(**kwargs):
        return SimpleNamespace(nouls={
            "AC-1-1": SimpleNamespace(noul=0.99),
            "AC-1-2": SimpleNamespace(noul=bad_probability),
        })

    api.system_one = invalid
    output = await run_evaluation(
        params(tmp_path, [criterion(), criterion("AC-1-2")]), api=api, root=tmp_path,
    )
    assert [result["status"] for result in output["results"]] == ["unsettled", "unsettled"]
    assert all(result["probability"] is None for result in output["results"])


@pytest.mark.asyncio
async def test_missing_answer_is_a_response_error_not_partial_success(tmp_path):
    output = await run_evaluation(
        params(tmp_path, [criterion(), criterion("AC-1-2")]),
        api=FakeClient({"AC-1-1": 0.99}), root=tmp_path,
    )
    assert output["summary_counts"]["unsettled"] == 2
    assert evidence(output["results"][0])["system_one_error"] == "KeyError"


@pytest.mark.asyncio
@pytest.mark.parametrize("criteria", [[], [criterion(command=None, expected="A reviewer sees the label.")]])
async def test_observables_and_empty_input_do_not_construct_client(tmp_path, criteria):
    output = await run_evaluation(params(tmp_path, criteria), root=tmp_path)
    assert output["summary_counts"]["observable"] == len(criteria)
    assert output["summary_counts"]["unsettled"] == 0
    assert not list((run_dir("pf-demo-build-s1", root=tmp_path) / "evidence").glob("system_one_request*.json"))
    for result in output["results"]:
        assert result["status"] == "observable"
        assert result["exit_code"] is None
        assert result["command"] is None
        assert result["probability"] is None
        assert evidence(result)["criterion"]["expected"] == "A reviewer sees the label."


@pytest.mark.asyncio
async def test_temporal_input_roundtrip_and_activity_uses_owned_system_one_client(tmp_path, monkeypatch):
    api = FakeClient({"AC-1-1": 0.8})
    factories = []

    def factory():
        factories.append(True)
        return api

    monkeypatch.setattr(system_one, "client", factory)
    monkeypatch.setattr(evaluation, "run_dir", lambda wf, root=None: run_dir(wf, root=tmp_path))
    converter = DataConverter.default
    encoded = await converter.encode([params(tmp_path)])
    decoded, = await converter.decode(encoded, [EvalInput])
    output = await evaluate_acceptance(decoded)
    assert output["results"][0]["status"] == "met"
    assert factories == [True]
    assert api.closed


@pytest.mark.asyncio
async def test_client_configuration_failure_keeps_command_evidence(tmp_path, monkeypatch):
    def unavailable():
        raise system_one.SystemOneError("offline fixture has no credential")

    monkeypatch.setattr(system_one, "client", unavailable)
    output = await run_evaluation(params(tmp_path), root=tmp_path)
    result, = output["results"]
    assert result["status"] == "unsettled"
    assert result["exit_code"] == 0
    assert result["probability"] is None
    assert evidence(result)["system_one_error"] == "SystemOneError"
    assert request(tmp_path)["questions"]["AC-1-1"]["type"] == "noul"


@pytest.mark.asyncio
async def test_payload_log_exactly_matches_sdk_body_without_authentication(tmp_path):
    captured = []
    secret = "synthetic-offline-sdk-key"

    def handle(req):
        body = json.loads(req.content)
        captured.append(body)
        assert req.headers["Authorization"] == f"Bearer {secret}"
        return httpx2.Response(200, json={
            "model": body["model"], "usage": {"input_tokens": 1, "output_tokens": 1},
            "answers": {ac: {"type": "noul", "noul": 0.8} for ac in body["questions"]},
        })

    async with AsyncTypeSafeClient(
        api_key=secret, model="unused-default", transport=httpx2.MockTransport(handle),
        compression=False, base_url="https://offline.invalid",
    ) as api:
        output = await run_evaluation(params(tmp_path), api=api, root=tmp_path)
    assert captured == [request(tmp_path)]
    assert output["results"][0]["status"] == "met"
    assert secret not in json.dumps(request(tmp_path))
    assert "api_key" not in request(tmp_path)
    assert "headers" not in request(tmp_path)


@pytest.mark.asyncio
async def test_forty_criteria_are_chunked_with_independent_question_evidence(tmp_path):
    criteria = []
    for index in range(1, 41):
        item = criterion(f"AC-1-{index}", command="printf '%04000d' 0; printf '%04000d' 0 >&2")
        item["text"] = f"Criterion {index}: the command demonstrates its expected result."
        criteria.append(item)
    api = FakeClient({item["id"]: 0.8 for item in criteria})
    output = await run_evaluation(params(tmp_path, criteria), api=api, root=tmp_path)
    assert len(api.calls) >= 3
    assert output["summary_counts"] == {"met": 40, "unmet": 0, "unsettled": 0, "observable": 0}
    seen = []
    for index, call in enumerate(api.calls, 1):
        logged = request(tmp_path, index)
        assert logged == {key: value for key, value in call.items() if key != "retry"}
        assert logged["state"] == {"project": "demo"}
        assert (len(json.dumps(logged, ensure_ascii=True)) + 2) // 3 <= 40_000
        for ac, question in logged["questions"].items():
            seen.append(ac)
            single = {**logged, "questions": {ac: question}}
            assert (len(json.dumps(single, ensure_ascii=True)) + 2) // 3 <= 20_000
            details = question_evidence(question)
            assert details["criterion"] == next(item["text"] for item in criteria if item["id"] == ac)
            assert len(details["stdout_tail"]) == len(details["stderr_tail"]) == 4000
            assert details["tails_truncated"] is False
    assert seen == [item["id"] for item in criteria]
    files = list((run_dir("pf-demo-build-s1", root=tmp_path) / "evidence").glob("system_one_request*.json"))
    assert len(files) == len(api.calls)
    for result in output["results"]:
        record = evidence(result)
        logged = json.loads(Path(record["system_one_request_file"]).read_text())
        assert result["ac"] in logged["questions"]
        assert record["system_one_truncated"] is False


@pytest.mark.asyncio
async def test_each_question_contains_only_its_own_evidence(tmp_path):
    first = criterion(command="printf first-output", expected="first expected result")
    second = criterion("AC-1-2", command="printf second-output", expected="second expected result")
    first["text"] = "first criterion only"
    second["text"] = "second criterion only"
    api = FakeClient({"AC-1-1": 0.9, "AC-1-2": 0.1})
    await run_evaluation(params(tmp_path, [first, second]), api=api, root=tmp_path)
    assert len(api.calls) == 1
    call, = api.calls
    assert call["state"] == {"project": "demo"}
    for item, other in ((first, second), (second, first)):
        question = call["questions"][item["id"]]
        details = question_evidence(question)
        assert details["criterion"] == item["text"]
        assert details["expected"] == item["expected"]
        assert details["command"] == item["command"]
        assert other["text"] not in question["instructions"]
        assert other["expected"] not in question["instructions"]
        assert other["command"] not in question["instructions"]


@pytest.mark.asyncio
async def test_oversized_question_shrinks_tails_and_marks_preserved_evidence(tmp_path):
    item = criterion(command="printf '%03996dTAIL' 0; printf '%03996dLAST' 0 >&2")
    item["text"] = "Normative criterion: " + "x" * 55_000
    api = FakeClient({"AC-1-1": 0.5})
    output = await run_evaluation(params(tmp_path, [item]), api=api, root=tmp_path)
    logged = request(tmp_path)
    assert (len(json.dumps(logged, ensure_ascii=True)) + 2) // 3 <= 20_000
    details = question_evidence(logged["questions"]["AC-1-1"])
    assert details["tails_truncated"] is True
    assert details["original_tail_characters"] == {"stdout": 4000, "stderr": 4000}
    assert details["criterion"] == item["text"]
    assert details["expected"] == item["expected"]
    assert details["command"] == item["command"]
    assert 0 < len(details["stdout_tail"]) < 4000
    assert 0 < len(details["stderr_tail"]) < 4000
    result, = output["results"]
    record = evidence(result)
    assert record["system_one_truncated"] is True
    assert record["system_one_tail_characters"] == {
        "stdout": len(details["stdout_tail"]), "stderr": len(details["stderr_tail"]),
    }
    assert len(result["stdout_tail"]) == len(result["stderr_tail"]) == 4000
    assert record["stdout"] == result["stdout_tail"]
    assert record["stderr"] == result["stderr_tail"]
    assert details["stdout_tail"] == record["stdout"][-len(details["stdout_tail"]):]
    assert details["stderr_tail"] == record["stderr"][-len(details["stderr_tail"]):]
    assert details["stdout_tail"].endswith("TAIL")
    assert details["stderr_tail"].endswith("LAST")


@pytest.mark.asyncio
async def test_normative_text_too_large_without_tails_stays_unsettled(tmp_path):
    item = criterion(expected="Normative expectation: " + "x" * 61_000)
    api = FakeClient({"AC-1-1": 0.99, "AC-1-2": 0.9})
    output = await run_evaluation(
        params(tmp_path, [item, criterion("AC-1-2")]), api=api, root=tmp_path,
    )
    first, second = output["results"]
    assert first["status"] == "unsettled"
    assert first["probability"] is None
    assert evidence(first)["system_one_error"] == "QuestionSizeLimitExceeded"
    assert evidence(first)["criterion"]["expected"] == item["expected"]
    assert second["status"] == "met"
    assert len(api.calls) == 1
    assert set(api.calls[0]["questions"]) == {"AC-1-2"}


@pytest.mark.asyncio
async def test_chunk_failure_does_not_answer_its_criteria_or_discard_other_chunks(tmp_path, monkeypatch):
    monkeypatch.setattr(evaluation, "MAX_REQUEST_TOKENS", 2000)
    criteria = [criterion(f"AC-1-{index}") for index in range(1, 4)]
    for item in criteria:
        item["text"] = "x" * 4000

    class FailingChunkClient(FakeClient):
        async def system_one(self, **kwargs):
            if "AC-1-2" in kwargs["questions"]:
                self.calls.append(kwargs)
                raise RuntimeError("synthetic-api-key-do-not-log")
            return await super().system_one(**kwargs)

    api = FailingChunkClient({"AC-1-1": 0.9, "AC-1-2": 0.99, "AC-1-3": 0.1})
    output = await run_evaluation(params(tmp_path, criteria), api=api, root=tmp_path)
    assert len(api.calls) == 3
    assert [result["status"] for result in output["results"]] == ["met", "unsettled", "unmet"]
    assert output["results"][1]["probability"] is None
    assert evidence(output["results"][1])["system_one_error"] == "RuntimeError"
    for path in (run_dir("pf-demo-build-s1", root=tmp_path) / "evidence").glob("*.json"):
        assert "synthetic-api-key-do-not-log" not in path.read_text()


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", ["/absolute", "../escape", "bin/../../escape", ""])
async def test_invalid_path_is_rejected_before_running_commands(tmp_path, prefix):
    with pytest.raises(ValueError, match="PATH"):
        await run_evaluation(
            params(tmp_path, [criterion(command="touch should-not-exist")], path=[prefix]),
            root=tmp_path,
        )
    assert not (tmp_path / "should-not-exist").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("second_id", ["AC-1-1", "../escape", "AC-1-2/../../escape"])
async def test_unsafe_or_duplicate_ac_is_rejected_before_effects(tmp_path, second_id):
    with pytest.raises(ValueError, match="identifiers"):
        await run_evaluation(params(tmp_path, [
            criterion(command="touch should-not-exist"), criterion(second_id),
        ]), root=tmp_path)
    assert not (tmp_path / "should-not-exist").exists()
