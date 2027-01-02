"""Offline change-level routing, SDK payload, logging and CLI failure checks."""

from copy import deepcopy
from itertools import product
import json
import sys
from types import ModuleType, SimpleNamespace

import pytest

from productforge import lanes
from productforge.terms import Terms
from spec_tree import TERMS


STATE = {"request": "정렬 오류를 고쳐 주세요.", "terms": TERMS,
         "requirements": [{"id": "REQ-1", "title": "목록 정렬"}],
         "criteria": [{"id": "AC-1-1", "text": "목록이 정렬된다.", "verify": "정렬 순서를 관찰한다."}]}
KEY = "synthetic-offline-secret-1234"


class FakeClient:
    api_key = KEY

    def __init__(self, probabilities=None, error=None):
        self.probabilities = probabilities or dict.fromkeys(lanes.QUESTIONS, 0.1)
        self.error = error
        self.calls = []
        self.entered = self.closed = False

    async def __aenter__(self):
        self.entered = True
        return self

    async def __aexit__(self, *args):
        self.closed = True

    async def system_one(self, **payload):
        self.calls.append(deepcopy(payload))
        if self.error:
            raise self.error
        return SimpleNamespace(nouls={key: SimpleNamespace(noul=value) for key, value in self.probabilities.items()})


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.setattr(lanes, "state_root", lambda: tmp_path / "state")

    def forbid_network():
        raise AssertionError("Tests must supply an offline client")

    monkeypatch.setattr(lanes.system_one, "client", forbid_network)


@pytest.mark.parametrize("bits", list(product([False, True], repeat=4)))
def test_all_settled_truth_table_rows(bits):
    large, new, behavior, specified = bits
    expected = "outline" if large else "detail" if new or (behavior and not specified) else "none"
    result = lanes.route_answers(dict(zip(lanes.QUESTIONS, [0.9 if bit else 0.1 for bit in bits])))
    assert result["change_level"] == expected
    assert result["ask_user"] is False
    assert result["reasons_ko"]


@pytest.mark.parametrize(("values", "expected", "ask"), [
    ([0.5, 0.1, 0.1, 0.1], "outline", True),
    ([0.1, 0.5, 0.1, 0.1], "detail", True),
    ([0.1, 0.1, 0.5, 0.1], "detail", True),
    ([0.1, 0.1, 0.9, 0.5], "detail", True),
    ([0.1, 0.1, 0.5, 0.9], "none", False),
    ([0.1, 0.1, 0.1, 0.5], "none", False),
    ([0.1, 0.9, 0.5, 0.5], "detail", False),
    ([0.9, 0.5, 0.5, 0.5], "outline", False),
    ([0.5, 0.5, 0.5, 0.5], "outline", True),
    ([0.1, 0.5, 0.9, 0.1], "detail", False),  # Either answer leads to Detail.
    ([0.1, 0.1, 0.5, 0.5], "detail", True),
])
def test_every_deciding_unsettled_branch_and_irrelevant_answers(values, expected, ask):
    result = lanes.route_answers(dict(zip(lanes.QUESTIONS, values)))
    assert (result["change_level"], result["ask_user"]) == (expected, ask)
    if ask:
        assert "확정되지" in result["reasons_ko"][0]


@pytest.mark.parametrize("values", list(product([0.1, 0.5, 0.9], repeat=4)))
def test_every_three_valued_combination_has_a_change_level(values):
    result = lanes.route_answers(dict(zip(lanes.QUESTIONS, values)))
    levels = ("none", "detail", "outline")
    # A deciding unknown is precisely an unknown whose resolutions change the level.
    candidates = set()
    for resolved in product(*([0.1, 0.9] if value == 0.5 else [value] for value in values)):
        candidates.add(lanes.route_answers(dict(zip(lanes.QUESTIONS, resolved)))["change_level"])
    assert result["change_level"] == max(candidates, key=levels.index)
    assert result["ask_user"] == (len(candidates) > 1)


@pytest.mark.parametrize("value,reading", [(0, "no"), (0.2999, "no"), (0.3, "unsettled"),
                                           (0.7, "unsettled"), (0.7001, "yes"), (1, "yes")])
def test_exact_threshold_boundaries(value, reading):
    result = lanes.route_answers(dict.fromkeys(lanes.QUESTIONS, value))
    assert all(answer == {"p": value, "reading": reading} for answer in result["answers"].values())


@pytest.mark.parametrize("value", [True, None, "0.9", -0.1, 1.1, float("nan"), float("inf")])
def test_invalid_probability_never_becomes_an_answer(value):
    with pytest.raises(lanes.ChangeLevelError):
        lanes.route_answers(dict.fromkeys(lanes.QUESTIONS, value))


@pytest.mark.asyncio
async def test_batched_fake_client_payload_matches_key_free_log(tmp_path):
    client = FakeClient()
    state = deepcopy(STATE)
    result = await lanes.classify(state, client=client)
    assert result["change_level"] == "none"
    assert len(client.calls) == 1
    payload = client.calls[0]
    assert payload["state"] == STATE
    assert set(payload["questions"]) == set(lanes.QUESTIONS)
    assert payload["model"] == "jev-1.14.0"
    for question in payload["questions"].values():
        assert question["type"] == "noul"
        assert set(question["criteria"]) == {"true", "false"}
    log, = (tmp_path / "state" / "lanes").glob("*.json")
    assert json.loads(log.read_text()) == payload
    assert KEY not in log.read_text()
    assert "api_key" not in log.read_text()
    assert "Authorization" not in log.read_text()
    assert state == STATE
    assert not client.closed  # caller owns an injected client's lifecycle


@pytest.mark.asyncio
async def test_production_factory_client_closed_and_logs_retained(tmp_path, monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(lanes.system_one, "client", lambda: client)
    for _ in range(2):
        await lanes.classify(STATE)
    assert client.entered and client.closed
    assert len(list((tmp_path / "state" / "lanes").glob("*.json"))) == 2


@pytest.mark.asyncio
async def test_failure_logs_request_and_suppresses_key(tmp_path):
    with pytest.raises(lanes.ChangeLevelError) as caught:
        await lanes.classify(STATE, client=FakeClient(error=RuntimeError(KEY)))
    assert KEY not in str(caught.value)
    assert len(list((tmp_path / "state" / "lanes").glob("*.json"))) == 1


@pytest.mark.asyncio
async def test_incomplete_response_is_failure():
    with pytest.raises(lanes.ChangeLevelError):
        await lanes.classify(STATE, client=FakeClient({"outline_changes": 0.9}))


@pytest.mark.asyncio
async def test_default_sdk_client_uses_exact_logged_wire_body(tmp_path):
    from typesafe_sdk import AsyncTypeSafeClient

    class CapturingClient(AsyncTypeSafeClient):
        async def _request(self, request, **kwargs):
            # Stop at the SDK transport boundary; no HTTP connection is made.
            self.wire_body = json.loads(request.content)
            return SimpleNamespace(nouls={name: SimpleNamespace(noul=0.1) for name in lanes.QUESTIONS})

    async with CapturingClient(api_key=KEY, model="different-default") as client:
        await lanes.classify(STATE, client=client)
        log, = (tmp_path / "state" / "lanes").glob("*.json")
        assert json.loads(log.read_text()) == client.wire_body
        assert KEY not in log.read_text()


@pytest.mark.asyncio
@pytest.mark.parametrize("mutate", [
    lambda state: state.update(api_key=KEY),
    lambda state: state.update(request=""),
    lambda state: state.update(requirements="REQ-1"),
    lambda state: state["requirements"][0].update(id="REQ-0"),
    lambda state: state.pop("terms"),
    lambda state: state.update(terms=" "),
    lambda state: state["criteria"][0].update(id="AC-1"),
    lambda state: state["criteria"][0].update(verify=""),
])
async def test_invalid_state_rejected_before_logging(tmp_path, mutate):
    state = deepcopy(STATE)
    mutate(state)
    with pytest.raises(ValueError):
        await lanes.classify(state, client=FakeClient())
    assert not (tmp_path / "state").exists()


@pytest.fixture
def cli(tmp_path, monkeypatch):
    """Supply pinned specification files and acceptance criteria without a Git repository."""
    acceptance = ModuleType("productforge.acceptance")
    files = [("demo/spec/기능/1-sort/REQ-1-sort.md", b"# REQ-1: Sort\n"),
             ("demo/spec/기능/1-sort/REQ-2-export.md", b"# REQ-2: Export\n")]
    criteria = {
        "AC-1-1": {"id": "AC-1-1", "req": "REQ-1", "text": "Sorted", "verify": "Observe order",
                   "command": None, "expected": "Observe order"},
        "AC-2-1": {"id": "AC-2-1", "req": "REQ-2", "text": "Exported", "verify": "Observe file",
                   "command": None, "expected": "Observe file"},
    }
    loads = []

    def load(root, sha, project):
        loads.append((root, sha, project))
        return files

    acceptance.load_spec_files = load
    acceptance.parse_acceptance = lambda source: criteria
    monkeypatch.setitem(sys.modules, "productforge.acceptance", acceptance)
    monkeypatch.setattr(lanes.terms, "read", lambda root, project, sha: Terms(project, TERMS, "sha256:" + "0" * 64))
    request = tmp_path / "request.txt"
    request.write_text(STATE["request"])
    args = ["classify", "--project", "demo", "--spec-sha", "a" * 40,
            "--request-file", str(request), "--specs-root", str(tmp_path / "specs")]
    return args, loads


def test_cli_default_selection(cli, tmp_path, monkeypatch, capsys):
    args, loads = cli
    client = FakeClient()
    monkeypatch.setattr(lanes.system_one, "client", lambda: client)
    assert lanes.main(args) == 0
    assert json.loads(capsys.readouterr().out)["change_level"] == "none"
    assert loads == [(tmp_path / "specs", "a" * 40, "demo")]
    state = client.calls[0]["state"]
    assert [item["id"] for item in state["requirements"]] == ["REQ-1", "REQ-2"]
    assert state["terms"] == TERMS
    assert state["criteria"] == []  # only cited criteria are sent


@pytest.mark.parametrize("selection", [["--req", "REQ-2"], ["--ac", "AC-2-1"],
                                      ["--req", "REQ-1", "REQ-2", "--ac", "AC-2-1"],
                                      ["--req", "REQ-1", "--req", "REQ-2", "--ac", "AC-2-1"]])
def test_cli_cited_selection(cli, selection, monkeypatch):
    args, _ = cli
    client = FakeClient()
    monkeypatch.setattr(lanes.system_one, "client", lambda: client)
    assert lanes.main(args + selection) == 0
    assert [item["id"] for item in client.calls[0]["state"]["criteria"]] == ["AC-2-1"]


@pytest.mark.parametrize("selection", [["--req", "REQ-99"], ["--ac", "AC-99-1"],
                                      ["--req", "REQ-1", "--ac", "AC-2-1"]])
def test_cli_bad_citations_fail_before_api(cli, selection, capsys):
    args, _ = cli
    assert lanes.main(args + selection) == 1
    output = capsys.readouterr()
    assert not output.out and output.err


def test_cli_api_error_exit_one_no_guessed_level_or_key(cli, monkeypatch, tmp_path, capsys):
    args, _ = cli
    client = FakeClient(error=RuntimeError(KEY))
    monkeypatch.setattr(lanes.system_one, "client", lambda: client)
    assert lanes.main(args) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "(RuntimeError)" in captured.err and KEY not in captured.err
    assert client.closed
    log, = (tmp_path / "state" / "lanes").glob("*.json")
    assert KEY not in log.read_text()


def test_cli_rejects_bad_sha_before_reading_commit(cli):
    args, loads = cli
    args[args.index("--spec-sha") + 1] = "main"
    assert lanes.main(args) == 1
    assert not loads


def test_requirement_parser_excludes_fenced_example():
    files = [("spec/기능/1-a/REQ-1-real.md", b"~~~md\n# REQ-99: Example\n~~~\n# REQ-1: Real\n"),
             ("spec/기능/1-a/REQ-2-real.md", b"```\n# REQ-98: Example\n```\n# REQ-2: Real too\n")]
    assert lanes._requirements(files) == [{"id": "REQ-1", "title": "Real"}, {"id": "REQ-2", "title": "Real too"}]


def test_change_level_reads_the_whole_verify(tmp_path, monkeypatch):
    from argparse import Namespace
    from productforge import acceptance

    request = tmp_path / "request.txt"
    request.write_text("확인 방법을 바꿔 주세요.")
    text = "---\ntags: [구조/요구사항]\n---\n# REQ-1: 가\n\n- AC-1-1: 나\n  - Verify: 시험으로 본다. 운영 승인 뒤 실제 확인: 실물로 본다.\n"
    monkeypatch.setattr(acceptance, "load_spec_files", lambda *_: [("REQ-1-가.md", text.encode())])
    monkeypatch.setattr(lanes.terms, "read", lambda *_: Namespace(text="용어"))
    state = lanes._validated_state(lanes._cli_state(Namespace(
        project="demo", spec_sha="a" * 40, specs_root=tmp_path, req=None, ac=[["AC-1-1"]], request_file=request)))
    assert state["criteria"] == [{"id": "AC-1-1", "text": "나", "verify": "시험으로 본다. 운영 승인 뒤 실제 환경: 실물로 본다."}]
