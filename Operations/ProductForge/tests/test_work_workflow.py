"""WorkRun interpreter with a disposable time-skipping server, Git and fake panes."""

import argparse
import asyncio
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import shlex
import shutil
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import pytest_asyncio
from operationkit import core, experience as kit, models as model_guide
from operationkit.canonical import canonical
from temporalio import activity
from temporalio.api.enums.v1 import EventType
from temporalio.client import WorkflowFailureError, WorkflowHandle
from temporalio.exceptions import CancelledError
from temporalio.langgraph import LangGraphPlugin
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, UnsandboxedWorkflowRunner, Worker

from productforge import admission, build_method, config, evaluation, experience, experience_sources, registry
from productforge import work as work_cli, work_activities as actions, work_records as records
from productforge.git_ops import ensure_task_worktree, has_merge_in_progress, is_worktree_clean
from productforge.hc_client import PaneOutputError, ProviderLimitError, make_pane_name
from productforge.pane_names import order_pane_name, wait_pane_name
from productforge.models import NotifyInput, WorkRunInput
from productforge.notice_templates import load_templates, render, template_keys
from productforge import work_workflow
from productforge.work_method import UsageStop
from productforge.work_workflow import WorkRunWorkflow
from test_admission import FakeGh, PROJECT, REQUIREMENTS, admit, example, git, reviewed  # pytest fixture
from test_build_method import graph_output
from test_experience_sources import configured_policy, extract_account
from test_work_records import WORK_ID, copy_core

QUESTION = {"requirement": "REQ-1", "text": "Which behavior should be kept?", "blocking": True}
SUMMARY = "작업 결과를 확인했습니다."
PARALLEL_STOPS = ("needs_spec_then_unknown", "needs_spec_then_technical")


def work_worker(client, *, task_queue, activities, **options):
    return Worker(client, task_queue=task_queue, workflows=[WorkRunWorkflow], activities=activities,
                  plugins=[LangGraphPlugin(graphs={})], **options)


async def replay(history):
    await Replayer(workflows=[WorkRunWorkflow], plugins=[LangGraphPlugin(graphs={})]).replay_workflow(history)


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def temporal_env():
    binary = shutil.which("temporal-test-server")
    options = {"test_server_existing_path": binary} if binary else {}
    async with await WorkflowEnvironment.start_time_skipping(**options) as env:
        yield env


class Scenario:
    def __init__(self, example, case, fake_hc_cls):
        self.example, self.case, self.fake_hc_cls = example, case, fake_hc_cls
        self.nodes, self.panes, self.notices, self.compositions, self.evaluations = [], [], [], [], []
        self.calls = Counter()
        self.sequence = 0
        self.active = 0
        self.max_active = 0
        self.parallel = asyncio.Event()
        self.fast_review = asyncio.Event()
        self.director_stop = asyncio.Event()
        self.usage_waits = Counter()
        self.resume_pane = None
        reg = registry.load_registry(op_root=example.op)
        self.definition = registry.resolve_team("build", build_method.CAPABILITIES, registry=reg)
        workers = [row["executor_id"] for row in self.definition["candidate_executors"] if row["role_id"] == "build_implement"]
        self.initial_executor = workers[0] if case == "reroute" else workers[-1]

    def fake_pane(self, write_result):
        pane = self.fake_hc_cls(boot_status={"app": "pi", "state": "idle"}, on_send=write_result)
        self.panes.append(pane)
        return pane

    def lose_response(self, hc):
        self.resume_pane = hc
        original_send = hc.send

        async def send(*args, **kwargs):
            await original_send(*args, **kwargs)  # result survives, Activity response does not
            await asyncio.Future()

        hc.send = send
        return hc

    @activity.defn(name="observe_usage")
    async def observe_usage(self, executors: dict[str, str]) -> dict:
        self.sequence += 1
        decisions = {eid: {"kind": "allow", "executor_id": eid} for eid in executors}
        manager = self.definition["manager_executor_id"]
        if self.case == "wait" and self.sequence in (1, 3):
            key = manager if self.sequence == 1 else self.initial_executor
            reset = (activity.info().started_time + timedelta(minutes=5)).isoformat()
            for key in [key] if self.sequence == 1 else decisions:
                decisions[key] = {"kind": "wait", "wait_until": reset}
        if self.case == "reroute" and self.sequence == 2:
            decisions[self.initial_executor] = {"kind": "wait", "wait_until": (activity.info().started_time + timedelta(hours=1)).isoformat()}
        if self.case in ("usage_recovers", "manager_cap", "node_cap", "evaluator_cap"):
            if manager in executors and not self.compositions:
                role = "manager"
            elif self.initial_executor in executors:
                role = "node"
            elif self.definition["evaluator_executor_id"] in executors:
                role = "evaluator"
            else:
                role = "other"
            self.usage_waits[role] += 1
            if role != "other" and (self.case == f"{role}_cap" or
                                    (self.case == "usage_recovers" and self.usage_waits[role] == 1)):
                decisions = dict.fromkeys(executors, {"kind": "unknown"})
        return {"policy": {}, "decisions": decisions}

    @activity.defn(name="compose_graph")
    async def compose(self, params: actions.ComposeGraphInput) -> dict:
        self.compositions.append(params)
        count = {"parallel": 2, "dependency": 2, "invalid_parallel": 3, "large": 12}.get(self.case, 1)
        if self.case in PARALLEL_STOPS:
            count = 2
        graph = graph_output(self.definition, count=count, sequential=self.case == "dependency")
        selected = (["ac-1-1", "ac-1-2"] if self.case in ("continue", "regression") and not params.remaining_work
                    else ["ac-1-1"])
        for row in graph["nodes"]:
            task = row["task"]
            if row["handler"] == "implement":
                if self.case == "reroute":
                    row["executor_id"] = self.initial_executor
                task["criterion_ids"] = [f"ac-1-{row['node_id'].removeprefix('task')}"] if self.case == "large" else selected
                task["check"] = f"test -f {task['scope'][0]}"
            elif row["handler"] == "check":
                task["check"] = "test -f src/1.py" + (" && test -f src/2.py" if count == 2 else "")
        if self.case in ("rework", "bad_review_output"):
            graph["edges"].append({"source": "review1", "target": "task1", "condition": "failure", "max_traversals": 1})
        if self.case == "invalid":
            graph["nodes"][0]["task"]["scope"] = ["../forbidden"]
        if self.case == "invalid_parallel":
            graph["edges"].extend({"source": review, "target": "task3", "condition": "success"}
                                  for review in ("review1", "review2"))
        directory = build_method.segment_dir(params.work_id, params.work_spec_revision, params.segment_index, self.example.root)
        answer = {"error": {"type": "usage_limit"}} if self.case == "manager_limit" and len(self.compositions) == 1 else graph
        hc = self.fake_pane(lambda *_: (directory / "compose/manager.json").write_bytes(canonical(answer)))
        try:
            return await actions.run_compose_graph(params, root=self.example.root, hc=hc)
        except ProviderLimitError as error:
            raise actions._build_error(error) from None

    @activity.defn(name="execute_work_node")
    async def execute(self, p: dict) -> dict:
        self.nodes.append(p)
        root = self.example.root
        node = p["node"]["node_id"]
        handler = p["node"]["handler_id"].split(".")[-1]
        self.calls[node] += 1
        call = self.calls[node]
        if self.case in PARALLEL_STOPS and handler == "implement":
            if node == "task1":
                await asyncio.wait_for(self.parallel.wait(), timeout=8)
            else:
                self.parallel.set()
                # The notice follows segment.halt(DirectorStop), so both effects
                # are in flight and the Director stop is observed first.
                await asyncio.wait_for(self.director_stop.wait(), timeout=8)
                if self.case == "needs_spec_then_technical":
                    # Definite failed receipt, but the handler cannot process these findings.
                    return {"failed": True, "findings": 1}
                raise RuntimeError("Cannot confirm whether the effect happened")
        if self.case == "unknown" and handler == "implement":
            raise RuntimeError("Cannot confirm whether the effect happened")
        if self.case == "parallel" and node == "review1":
            self.fast_review.set()
        if handler == "implement":
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            if self.case == "parallel":
                if self.active == 2:
                    self.parallel.set()
                await asyncio.wait_for(self.parallel.wait(), timeout=8)
                if node == "task2":
                    # Hold the slow sibling *until* the fast branch's review starts.
                    # A flat superstep or a serial runner cannot complete this run.
                    await asyncio.wait_for(self.fast_review.wait(), timeout=8)

        def answer(hc, *_):
            checkout = hc.launched[0][1]
            output = config.results_dir(p["effect_id"], root)
            common = dict(summary=SUMMARY, needs_spec=False, questions=[])
            if handler == "review":
                findings = [{"requirement": "REQ-1", "severity": "high", "text": "Repair the observed mismatch."}]
                fail = self.case == "review_exhausted" or (self.case == "rework" and call == 1)
                payload = dict(common, verdict="fail" if fail else "pass", findings=findings if fail else [])
                path = output / f"task_review-{p['reviewed_node']['node_id']}_r{p['segment']}.json"
                if self.case == "bad_review_output" and call == 1:
                    payload = {"bad_output": True}
            else:
                task = actions._read_task(p, p["node"], root)
                path = output / f"worker-{node}_r{p['segment']}.json"
                payload = dict(common, commits=[], checks=[])
                if self.case in ("pane_limit", "pane_limit_cap") and (call == 1 or self.case == "pane_limit_cap"):
                    path.write_bytes(canonical({"error": {"type": "rate_limit_error"}}))
                    return
                if self.case == "needs_spec" or (self.case in PARALLEL_STOPS and node == "task1"):
                    payload.update(needs_spec=True, questions=[QUESTION])
                else:
                    source = checkout / task["scope"][0]
                    source.parent.mkdir(parents=True, exist_ok=True)
                    if self.case == "dependency" and node == "task2":
                        assert (checkout / "src/1.py").is_file()
                    source.write_text(f"VERSION = {call}\n", encoding="utf-8")
                    git(checkout, "add", "--", task["scope"][0])
                    git(checkout, "commit", "-qm", f"Implement {node} attempt {call}")
                    payload.update(commits=[git(checkout, "rev-parse", "HEAD")], checks=[{"command": task["check"], "exit_code": 0}])
            path.write_bytes(canonical(payload))

        hc = self.fake_pane(answer)
        if self.case == "heartbeat_restart" and handler == "implement":
            if activity.info().attempt == 1:
                self.lose_response(hc)
            else:
                hc = self.resume_pane
        try:
            result = await actions.run_work_node(p, root=root, hc=hc)
            if self.case == "check_restart" and handler == "check" and call < 3:
                await asyncio.Future()  # command finished, but the Worker did not return its result
            return result
        except (PaneOutputError, ProviderLimitError, ValueError) as error:
            raise actions._build_error(error) from None
        finally:
            if handler == "implement":
                self.active -= 1

    @activity.defn(name="evaluate")
    async def evaluate(self, params: dict) -> dict:
        self.evaluations.append(params)
        root = self.example.root
        directory = config.run_dir(params["effect_id"], root)

        def answer(hc, *_):
            if self.case == "evaluator_limit" and len(self.evaluations) == 1:
                (directory / "eval-officer.json").write_bytes(canonical({"error": {"type": "rate_limit_error"}}))
                return
            if self.case == "evaluation_failed":
                (directory / "eval-officer.json").write_bytes(b'{}')  # Invalid even after correction.
                return
            bundle = json.loads((directory / "evidence.json").read_bytes())
            assert bundle["checkpoint_digest"] == params["checkpoint_digest"]
            patch = (directory / "integrated.patch").read_text()
            exhausted = self.case == "review_exhausted"
            assert ("+VERSION" in patch) != exhausted
            assert bundle["graph_state"] == ("failed" if exhausted else "completed")
            for entry in bundle["command_evidence"]:
                if entry["command"] is None:
                    continue
                if self.case == "verify_timeout":
                    assert entry["timed_out"] is True and entry["runner_error"] is None
                else:
                    regressed = self.case == "regression" and params["segment"] == 2 and entry["ac"] == "AC-1-2"
                    assert entry["exit_code"] == (1 if exhausted or regressed else 0)
            graph_results = [json.loads(Path(entry["result_file"]).read_bytes())
                             for entry in bundle["graph_evidence"] if entry["handler"] in ("review", "check")]
            assert any(row.get("verdict") == "pass" for row in graph_results) != exhausted
            assert any(row.get("checks_passed") for row in graph_results) != exhausted
            gap = exhausted or self.case in ("repeat", "no_continuation", "verify_timeout") or (
                self.case in ("continue", "regression") and params["segment"] == 1)
            regression = self.case == "regression" and params["segment"] == 2
            judgments = [{"ac": ac,
                          "status": ("not_run" if exhausted else "unmet")
                          if (gap and ac == "AC-1-1") or (regression and ac == "AC-1-2") else "met",
                          "reason": f"Observed run {params['segment']}"} for ac in (row["ac"] for row in bundle["command_evidence"])]
            if self.case == "repeat":
                judgments[0]["reason"] += '미실행"\n' * 512
            if regression or self.case == "verify_timeout":
                if len(hc.sent) == 1:
                    judgments[-1]["status"] = "met"  # Deliberately contradict the recorded command failure.
                else:
                    assert "Verify did not succeed" in hc.sent[-1]
            findings = [{"ac": row["ac"], "severity": "high", "text": "Current gap."}
                        for row in judgments if row["status"] != "met"]
            (directory / "eval-officer.json").write_bytes(canonical(dict(summary=SUMMARY, judgments=judgments, findings=findings)))

        hc = self.fake_pane(answer)
        if self.case == "evaluator_restart":
            hc = self.lose_response(hc) if activity.info().attempt == 1 else self.resume_pane
        try:
            result = await actions.run_work_evaluation(params, root=root, hc=hc)
            if self.case == "missing_verify":
                result.pop("passed_verifies")
            return result
        except (ValueError, PaneOutputError, ProviderLimitError) as error:
            raise actions._build_error(error) from None

    @activity.defn(name="notify")
    async def notify(self, notice: NotifyInput) -> dict:
        self.notices.append(notice)
        if notice.task == "task1" and notice.status == "needs_spec":
            self.director_stop.set()
        return {}

    @property
    def activities(self):
        return [self.observe_usage, self.compose, self.execute, self.evaluate, self.notify, actions.load_work_admission,
                actions.write_work_usage, actions.write_work_state, actions.work_predecessors, actions.work_branch_lock,
                actions.work_integration_head, actions.work_failed_admission]


def prepare(example, case):
    copy_core(example.root)
    if case == "reroute":
        # Give Opus the cost of Sol xhigh and put it second: the opposite of
        # alphabetic order, so the chosen reroute proves guide tie-breaking.
        path = example.op / "config/model-guide.md"
        lines = path.read_text().splitlines(keepends=True)
        i = next(i for i, row in enumerate(lines) if row.startswith("| claude:opus-5.6:medium |"))
        lines[i], lines[i + 1] = lines[i + 1], lines[i].replace("| high |", "| medium |")
        path.write_text("".join(lines))
    verify = "sleep 30" if case == "verify_timeout" else "test -f src/1.py"
    acceptance = f"- AC-1-1: Keep 한글.\n  - Verify: `$ {verify}` exits zero.\n"
    if case in ("continue", "regression"):
        verify = "grep -q 'VERSION = 1' src/1.py" if case == "regression" else "test -r src/1.py"
        acceptance += f"- AC-1-2: Keep the checkout readable.\n  - Verify: `$ {verify}` exits zero.\n"
        example.draft["acceptance_criteria"].append({"criterion_id": "ac-1-2"})
    spec = example.specs / PROJECT / REQUIREMENTS
    if case == "large":  # The size of a real LemnosIsland requirement: every linked rule is about 498,000 characters.
        for i in range(2, 13):
            text = f"AC-1-{i}: " + " ".join(["요구"] * 160)
            acceptance += f"- {text}\n  - Verify: {'확인 ' * 400}\n"
            example.draft["acceptance_criteria"].append({"criterion_id": f"ac-1-{i}"})
        acceptance += "\n[rules](기준/기준-1-01-rules.md)\n"
        (spec.parent / "기준").mkdir(exist_ok=True)
        (spec.parent / "기준/기준-1-01-rules.md").write_text(
            "---\ntags: [구조/기준]\n---\n# 기준-1-01: Rules\n" + "".join(f"## Rule {i}\n{'규칙 ' * 4150}\n" for i in range(40)),
            encoding="utf-8",
        )
    if case == "single":
        acceptance += "\n[Rule](기준/기준-1-01-limit.md) 결정-001 [detail](기준/기준-1-02-bounds.md)\n"
        rules_dir = spec.parent / "기준"
        rules_dir.mkdir(exist_ok=True)
        (rules_dir / "기준-1-01-limit.md").write_text(
            "---\ntags: [구조/기준]\n---\n# 기준-1-01: Limit\n\nExactly seventeen. 결정-001\n",
            encoding="utf-8",
        )
        (rules_dir / "기준-1-02-bounds.md").write_text(
            "---\ntags: [구조/기준]\n---\n# 기준-1-02: Bounds\n\nUse inclusive bounds. [limit](기준-1-01-limit.md)\n",
            encoding="utf-8",
        )
        from record_tree import story

        story(example.specs / PROJECT, 1, situation="Owner record.", decision="Owner chose this limit.", features=[1])
    spec.write_text(f"---\ntags: [구조/요구사항]\n---\n# REQ-1: A feature\n\n근거: 개요 1장\n{acceptance}", encoding="utf-8")
    reviewed(example.specs / PROJECT)
    git(example.specs, "add", "--", PROJECT)
    tree = git(example.specs, "write-tree")
    pin = git(example.specs, "commit-tree", tree, "-p", example.main, "-m", "Approved change")
    merge = git(example.specs, "commit-tree", tree, "-p", example.main, "-p", pin, "-m", "Merge approved change")
    git(example.specs, "update-ref", "refs/heads/main", merge)
    example.draft["input_references"][0]["ref"] = f"Specs@{pin}"
    example.gh = FakeGh(pin, merge)
    direct = admission.constraints(example.draft["constraints"])
    if case in ("parallel", "dependency", "invalid_parallel", "large", *PARALLEL_STOPS):
        example.draft.pop("constraints")
    if case in ("review_exhausted", "profile_budget", "continue", "regression", "repeat"):
        example.draft["continuation_policy"] = {
            "max_segments": 3 if case == "repeat" else 2 if case in ("continue", "regression") else 1,
            "max_repeated_gap_assessments": 2,
            "max_profile_invocations": 2 if case == "profile_budget" else 20,
        }
    # These cases execute multi-task graphs; the plan that such a Work needs is tested elsewhere.
    with patch.object(admission, "constraints", return_value=direct):
        admit(example)


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("case,expected,segments", [
    ("single", "complete", 1), ("large", "complete", 1), ("parallel", "complete", 1), ("dependency", "complete", 1), ("rework", "complete", 1),
    ("needs_spec", "return_to_director", 1), *((case, "failed", 1) for case in PARALLEL_STOPS),
    ("invalid", "return_to_director", 0), ("continue", "complete", 2),
    ("invalid_parallel", "return_to_director", 0), ("unregistered_handler", "failed", 0),
    ("repeat", "return_to_director", 2), ("wait", "complete", 1), ("reroute", "complete", 1), ("unknown", "failed", 1),
    ("review_exhausted", "return_to_director", 1), ("profile_budget", "return_to_director", 1),
    ("no_continuation", "return_to_director", 1), ("regression", "return_to_director", 2),
    ("usage_recovers", "complete", 1), ("manager_cap", "return_to_director", 0),
    ("node_cap", "return_to_director", 1), ("evaluator_cap", "return_to_director", 1),
    ("pane_limit", "complete", 1), ("pane_limit_cap", "return_to_director", 1),
    ("heartbeat_restart", "complete", 1), ("check_restart", "complete", 1), ("bad_review_output", "complete", 1),
    ("manager_limit", "complete", 1), ("evaluator_limit", "complete", 1), ("evaluator_restart", "complete", 1),
])
async def test_work_run(case, expected, segments, temporal_env, example, fake_hc_cls, monkeypatch):
    prepare(example, case)
    monkeypatch.setattr(config, "repo_root", lambda: example.root)
    if case.endswith("restart"):
        monkeypatch.setitem(work_workflow._EFFECT_OPTIONS, "heartbeat_timeout", timedelta(seconds=2))
    verifies = Counter()
    if case in ("evaluator_limit", "evaluator_restart"):
        original_evaluation = evaluation.run_evaluation

        async def verify_once(*args, **kwargs):
            verifies["commands"] += 1
            return await original_evaluation(*args, **kwargs)

        monkeypatch.setattr(evaluation, "run_evaluation", verify_once)
    scenario = Scenario(example, case, fake_hc_cls)
    workflow_id = f"pf-{WORK_ID}-r1-{case}"
    queue = f"test-work-{case}"
    if case == "unregistered_handler":
        monkeypatch.delitem(build_method.BuildMethod.handlers, "productforge.implement")
    options = {}
    if case.endswith("restart") or case == "unregistered_handler":
        options["workflow_runner"] = UnsandboxedWorkflowRunner()
    async with work_worker(temporal_env.client, task_queue=queue, activities=scenario.activities, **options):
        handle = await temporal_env.client.start_workflow("WorkRunWorkflow", {"work_id": WORK_ID, "work_spec_revision": 1},
                                                          id=workflow_id, task_queue=queue)
        outcome = await asyncio.wait_for(handle.result(), timeout=100 if case == "large" else 25)
        history = await handle.fetch_history()
    assert outcome["outcome"] == expected, outcome
    assert outcome["segments"] == segments
    assert outcome["integration_head"] == git(example.checkout, "rev-parse", "HEAD")
    assert len({n.notice_id for n in scenario.notices}) == len(scenario.notices)
    templates = load_templates()["templates"]
    for item in scenario.notices:
        assert any(key in templates for key in template_keys(item))
        assert render(item)
    directory = config.work_dir(WORK_ID, example.root)

    def written(kind):
        return [json.loads(path.read_bytes()) for path in sorted((directory / "records" / kind).glob("*.json"))]

    contract = records.load_core(example.root)
    for file in (directory / "records").glob("*/*.json"):
        assert records.validate_record(file.parent.name, json.loads(file.read_bytes()), contract) == file.read_bytes()
    final = max(written("WorkRun"), key=lambda row: row["revision"])
    assert final["segments_started"] == segments and "active_graph_run_id" not in final
    intents = {row["effect_id"]: row for row in written("ExecutionIntent")}
    receipts = {row["effect_id"]: row for row in written("ExecutionReceipt")}
    assert intents.keys() == receipts.keys()
    assert all(row["content_digest"] == intents[eid]["content_digest"] for eid, row in receipts.items())
    assert len(written("GraphCheckpoint")) == segments
    for checkpoint in written("GraphCheckpoint"):
        assert checkpoint["effect_state"] == ("unknown" if case in ("unknown", "needs_spec_then_unknown") else
                                              "not_applicable" if case == "node_cap" else "reconciled")
        drawing = json.loads((directory / "artifacts" / f"{checkpoint['run_id']}.mermaid.r1.json").read_bytes())
        assert "graph TD;" in drawing["mermaid"]
    if case == "node_cap":
        [checkpoint] = written("GraphCheckpoint")
        journal = json.loads((directory / "artifacts" / f"{checkpoint['run_id']}.progress.r1.json").read_bytes())
        assert checkpoint["active_node_ids"] == ["task1"]
        assert journal["progress"]["attempts"] == {} and journal["progress"]["steps"] == 0
    if case == "invalid_parallel":
        [manager] = scenario.panes
        assert len(manager.sent) == 2 and "at most one prerequisite review" in manager.sent[-1]
        assert not scenario.nodes and not scenario.evaluations
    if outcome["assessment_ref"]:
        assessment = json.loads((directory / outcome["assessment_ref"]).read_bytes())
        assert core.core_digest(assessment) == final["latest_assessment_digest"]
    if expected == "complete":
        assert final["state"] == "completed" and assessment["completion_state"] == "complete"
        result = records.artifact_path(WORK_ID, final["result_reference"], example.root)
        assert json.loads(result.read_bytes())["integration_head"] == outcome["integration_head"]
        launched_evaluators = sum(pane.prepared[0].role == "build_eval" for pane in scenario.panes if pane.prepared)
        assert launched_evaluators == segments + (case == "evaluator_limit")
    if case == "single":
        prompts = list(config.state_root(example.root).rglob("prompts/*.md"))
        assert len(prompts) == 4  # Manager, implementer, reviewer and evaluator
        for prompt in prompts:
            for rule in ("Exactly seventeen.", "Use inclusive bounds.", "Owner chose this limit."):
                assert prompt.read_text().count(rule) == 1
            refs = prompt.parent.parent / "references"
            assert str(refs / "index.tsv") in prompt.read_text() and "Owner record." not in prompt.read_text()
            assert all(not path.stat().st_mode & 0o222 for path in refs.iterdir())
            assert sum("Owner record." in path.read_text() for path in refs.glob("*.md")) == 1
        review = next(path for path in prompts if path.name.startswith("task_review-"))
        assert "not itself a product defect" in review.read_text()
    if case == "large":
        # Temporal refuses a 2 MiB payload or 4 MiB request and terminates a 50 MiB history.
        inputs = [sum(len(payload.data) for payload in event.activity_task_scheduled_event_attributes.input.payloads)
                  for event in history.events]
        total = sum(event.ByteSize() for event in history.events)
        assert len(scenario.nodes) == 26 and len(scenario.evaluations) == 1
        assert max(inputs) < 256 * 1024 and total < 10 * 1024 * 1024, (max(inputs), total)
        for prompt in config.state_root(example.root).rglob("prompts/*.md"):  # Every role still has every rule.
            rules = [path.read_text() for path in (prompt.parent.parent / "references").glob("*.md")]
            assert len(rules) == 41 and sum(map(len, rules)) > 490_000
    if case in ("single", "parallel", "pane_limit", "usage_recovers"):
        await replay(history)
    if case == "parallel":
        assert scenario.max_active == 2
        merge = next(row for row in scenario.nodes if row["node"]["node_id"] == "merge")
        assert len(merge["approved"]) == 2 and scenario.calls["check"] == 1
    if case == "dependency":
        dependent = next(row for row in scenario.nodes if row["node"]["node_id"] == "task2")
        assert len(dependent["dependencies"]) == 1 and scenario.max_active == 1
    if case in ("rework", "bad_review_output"):
        assert scenario.calls["task1"] == scenario.calls["review1"] == 2
        retry = [row for row in scenario.nodes if row["node"]["node_id"] == "task1"][-1]
        if case == "rework":
            assert retry["rework_findings"][0]["text"] == "Repair the observed mismatch."
        assert any(row["outcome"] == "failed" for row in receipts.values())
    if case in ("needs_spec", *PARALLEL_STOPS):
        assert outcome["questions"] == [dict(QUESTION, raised_by="build_implement")]
        assert not scenario.evaluations and scenario.calls["merge"] == 0
    if case in PARALLEL_STOPS:
        uncertain = case == "needs_spec_then_unknown"
        assert final["state"] == "failed"
        assert scenario.calls == {"task1": 1, "task2": 3 if uncertain else 1}
        [checkpoint] = written("GraphCheckpoint")
        assert checkpoint["state"] == ("unknown" if uncertain else "failed")
        [second] = {p["effect_id"] for p in scenario.nodes if p["node"]["node_id"] == "task2"}
        assert receipts[second]["outcome"] == ("outcome_unknown" if uncertain else "failed")
        assert final["unresolved_effect_ids"] == ([second] if uncertain else [])
    if case == "unregistered_handler":
        assert final["state"] == "failed" and not scenario.nodes and not scenario.evaluations
    if case in ("continue", "regression"):
        continuation = next(row for row in written("GraphSegment") if row["segment_index"] == 2)
        remaining = written("RemainingWork")[0]
        assert continuation["trigger_digest"] == core.core_digest(remaining)
        assert continuation["target_criterion_ids"] == ["ac-1-1"]
        assert scenario.compositions[1].remaining_work == remaining
        assert [row["criterion_id"] for row in assessment["criterion_outcomes"]] == ["ac-1-1", "ac-1-2"]
        eval_dir = config.run_dir(scenario.evaluations[1]["effect_id"], example.root)
        evidence = json.loads((eval_dir / "evidence.json").read_bytes())
        assert [row["ac"] for row in evidence["command_evidence"]] == ["AC-1-1", "AC-1-2"]
        current = max(written("RunEvaluation"), key=lambda row: row["evaluation_id"])
        assert all(row["evaluation_ids"] == [current["evaluation_id"]] for row in assessment["criterion_outcomes"])
        if case == "regression":
            assert current["failed_criterion_ids"] == ["ac-1-2"]
            assert {tuple(row["unmet_criterion_ids"]) for row in written("RemainingWork")} == {("ac-1-1",), ("ac-1-2",)}
    if case == "no_continuation":
        assert len(written("RemainingWork")) == 1 and len(scenario.compositions) == 1
    if case == "review_exhausted":
        assert scenario.calls["merge"] == scenario.calls["check"] == 0
        assert written("RunEvaluation")[0]["not_run_criterion_ids"] == ["ac-1-1"]
        assert "합친 구현이 없어" in outcome["summary"] and scenario.calls["task1"] == scenario.calls["review1"] == 5
    if case == "profile_budget":
        assert scenario.calls == {"task1": 1} and final["profile_invocations"] == 2
        assert not scenario.evaluations
    if case == "repeat":
        assert final["repeated_gap_count"] == 2
        gap = written("RemainingWork")[0]["gaps"][0]["summary"]
        proof = written("RunEvaluation")[0]["evidence_references"][0]
        full = json.loads(records.artifact_path(WORK_ID, proof, example.root).read_bytes())["judgments"][0]["reason"]
        assert len(canonical(gap)) - 2 <= 512 and full.startswith(gap) and full.count("미실행") == 512
        assert len({row["gap_signature"] for row in written("RemainingWork")}) == 1
    if case == "wait":
        timers = [event for event in history.events if event.event_type == EventType.EVENT_TYPE_TIMER_FIRED]
        assert len(timers) == 2
        assert scenario.compositions[0].usage_index == 2
    if case == "reroute":
        assignment, = [row for row in written("GraphAssignment") if row["assignment_generation"] == 2]
        assert assignment["selection_authority"] == "limit_reroute" and assignment["role_id"] == "build_implement"
        original, = [row for row in written("GraphAssignment") if row["node_id"] == "task1" and row["assignment_generation"] == 1]
        reg = registry.load_registry(op_root=example.op)
        pool = [row["executor_id"] for row in scenario.definition["candidate_executors"]
                if row["role_id"] == "build_implement" and row["executor_id"] != original["executor_id"]]
        refs = {scenario.definition["executor_refs"][key]: key for key in pool}
        ordered = [profile.executor for profile in reg.model_guide.executors if profile.executor in refs]
        selected = model_guide.select(reg.model_guide, candidates=ordered, traits=(), decisions=dict.fromkeys(ordered, "allow"))
        assert assignment["executor_id"] == refs[selected.executor]
        assert scenario.nodes[0]["assignment"] == assignment
        evidence = assignment["selection_evidence_reference"]
        usage = directory / "usage" / f"{evidence['source_revision'][1:]}.json"
        assert core.core_digest(json.loads(usage.read_bytes())) == evidence["content_digest"]
    if case == "unknown":
        assert scenario.calls == {"task1": 3} and not scenario.evaluations
        assert final["unresolved_effect_ids"] == [key for key, row in receipts.items() if row["outcome"] == "outcome_unknown"]
        assert written("GraphCheckpoint")[0]["active_node_ids"] == ["task1"]
    if case in ("manager_cap", "node_cap", "evaluator_cap", "pane_limit_cap"):
        assert "6시간" in outcome["summary"] and not final["unresolved_effect_ids"]
        delays = [event.timer_started_event_attributes.start_to_fire_timeout.ToSeconds() for event in history.events
                  if event.event_type == EventType.EVENT_TYPE_TIMER_STARTED]
        assert all(abs(a - b) <= 2 for a, b in zip(delays[:4], [300, 600, 1200, 1800], strict=True))
        assert 21585 < sum(delays) <= 21600
    if case == "usage_recovers":
        assert all(scenario.usage_waits[role] == 2 for role in ("manager", "node", "evaluator"))
    if case == "pane_limit":
        runs = [p for p in scenario.nodes if p["node"]["node_id"] == "task1"]
        assert len(runs) == 2 and runs[0] == runs[1]
        assert sum(row["outcome"] == "failed" for row in receipts.values()) == 1
        assert final["profile_invocations"] == 5
        branch = example.target["task_branch_prefix"] + runs[0]["effect_id"]
        checkout = Path(example.target["worktree_root"]) / branch
        assert checkout.is_dir()
        collected = work_cli._Work(WORK_ID, 1).cleanup_tasks(final, contract, example.target, outcome["integration_head"])
        assert collected == [{"branch": branch, "status": "cleaned"}]
        assert not checkout.exists() and not git(example.checkout, "branch", "--list", branch)
    if case == "heartbeat_restart":
        assert scenario.calls["task1"] == 2
    if case == "check_restart":
        checks = [node for node in scenario.nodes if node["node"]["node_id"] == "check"]
        assert len(checks) == 3 and checks[0] == checks[1] == checks[2]
        assert receipts[checks[0]["effect_id"]]["outcome"] == "succeeded"
    if case in ("evaluator_restart", "evaluator_limit"):
        assert len(scenario.evaluations) == 2 and verifies["commands"] == 1
    if case == "manager_limit":
        first, second = scenario.compositions
        assert second.usage_index > first.usage_index
    if case in ("heartbeat_restart", "evaluator_restart"):
        assert len(scenario.resume_pane.launched) == len(scenario.resume_pane.sent) == 1
        assert any(event.activity_task_started_event_attributes.attempt == 2 for event in history.events
                   if event.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_STARTED)
    assert not list((config.work_root(example.root) / "branch-locks").glob("*.json"))


@pytest.mark.asyncio(loop_scope="module")
async def test_cancel_drains_started_build_implement(temporal_env, example, fake_hc_cls, monkeypatch):
    prepare(example, "single")
    monkeypatch.setattr(config, "repo_root", lambda: example.root)
    scenario = Scenario(example, "single", fake_hc_cls)
    base = git(example.checkout, "rev-parse", "HEAD")
    started, release = asyncio.Event(), asyncio.Event()

    @activity.defn(name="execute_work_node")
    async def execute(params: dict) -> dict:
        if params["node"]["handler_id"] == "productforge.implement":
            started.set()
            await release.wait()
        return await scenario.execute(params)

    queue = "build-cancel"
    activities = [execute if a == scenario.execute else a for a in scenario.activities]
    async with work_worker(temporal_env.client, task_queue=queue, activities=activities):
        handle = await temporal_env.client.start_workflow(WorkRunWorkflow.run, WorkRunInput(WORK_ID, 1),
                                                          id=queue, task_queue=queue)
        try:
            await asyncio.wait_for(started.wait(), timeout=8)
            await handle.cancel()
            # Let the workflow process cancellation while the Activity is still held.
            async with asyncio.timeout(8):
                while True:
                    events = [e.event_type for e in (await handle.fetch_history()).events]
                    if EventType.EVENT_TYPE_WORKFLOW_EXECUTION_CANCEL_REQUESTED in events:
                        after_cancel = events.index(EventType.EVENT_TYPE_WORKFLOW_EXECUTION_CANCEL_REQUESTED) + 1
                        if EventType.EVENT_TYPE_WORKFLOW_TASK_COMPLETED in events[after_cancel:]:
                            break
                    await asyncio.sleep(0.02)
            assert actions._latest_run(WORK_ID, example.root)["state"] == "running"
        finally:
            release.set()
        with pytest.raises(WorkflowFailureError) as error:
            await asyncio.wait_for(handle.result(), timeout=8)
    assert isinstance(error.value.cause, CancelledError)
    assert scenario.calls == {"task1": 1} and not scenario.evaluations
    assert git(example.checkout, "rev-parse", "HEAD") == base
    final = actions._latest_run(WORK_ID, example.root)
    assert final["state"] == "cancelled" and not final["unresolved_effect_ids"]
    directory = config.work_dir(WORK_ID, example.root) / "records"

    def written(kind):
        return [json.loads(path.read_bytes()) for path in (directory / kind).glob("*.json")]

    [checkpoint] = written("GraphCheckpoint")
    assert checkpoint["effect_state"] == "reconciled" and "task1" in checkpoint["completed_node_ids"]
    eid = scenario.nodes[0]["effect_id"]
    [intent] = [row for row in written("ExecutionIntent") if row["effect_id"] == eid]
    [receipt] = [row for row in written("ExecutionReceipt") if row["effect_id"] == eid]
    assert receipt["outcome"] == "succeeded" and receipt["content_digest"] == intent["content_digest"]
    assert not list((config.work_root(example.root) / "branch-locks").glob("*.json"))
    history = await handle.fetch_history()
    assert not any(e.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_CANCEL_REQUESTED for e in history.events)
    await replay(history)


def assert_wait_notices(scenario, work_id, reason, *, resumed=True):
    notices = [n for n in scenario.notices if n.node == "work_wait"]
    assert [(n.task, n.phase, n.status) for n in notices] == [(work_id, "start", reason)] + (
        [(work_id, "end", "running")] if resumed else [])
    templates = load_templates()["templates"]
    assert len({n.notice_id for n in notices}) == len(notices)
    assert all(any(key in templates for key in template_keys(n)) and work_id in render(n) for n in notices)


@pytest.mark.asyncio(loop_scope="module")
async def test_predecessor_waits_for_first_run_and_binds_new_head(temporal_env, example, fake_hc_cls, monkeypatch):
    prepare(example, "single")
    dependent_id = f"{WORK_ID[:-1]}2"
    example.draft["after_work_ids"] = [WORK_ID]
    admit(example, dependent_id)
    monkeypatch.setattr(config, "repo_root", lambda: example.root)
    scenario = Scenario(example, "single", fake_hc_cls)
    awaiting = asyncio.Event()

    @activity.defn(name="work_predecessors")
    async def observed(spec: dict) -> dict:
        observation = await actions.work_predecessors(spec)
        if observation["action"] == "wait":
            awaiting.set()
        return observation

    queue = "after-work"
    activities = [observed if a == actions.work_predecessors else a for a in scenario.activities]
    async with work_worker(temporal_env.client, task_queue=queue, activities=activities):
        dependent = await temporal_env.client.start_workflow(WorkRunWorkflow.run, WorkRunInput(dependent_id, 1),
                                                              id="after-dependent", task_queue=queue)
        await asyncio.wait_for(awaiting.wait(), timeout=8)
        assert actions._latest_run(dependent_id, example.root)["state"] == "admitted"
        assert not scenario.compositions and not list((config.work_root(example.root) / "branch-locks").glob("*.json"))
        predecessor = await temporal_env.client.start_workflow(WorkRunWorkflow.run, WorkRunInput(WORK_ID, 1),
                                                                id="after-predecessor", task_queue=queue)
        predecessor_result = await asyncio.wait_for(predecessor.result(), timeout=25)
        assert predecessor_result["outcome"] == "complete"
        await temporal_env.sleep(timedelta(minutes=1))
        result = await asyncio.wait_for(dependent.result(), timeout=25)
    assert result["outcome"] == "complete"
    assert scenario.compositions[1].integration_head == predecessor_result["integration_head"]
    assert scenario.evaluations[1]["initial_head"] == predecessor_result["integration_head"]
    path, = (config.work_dir(dependent_id, example.root) / "records/GraphSegment").glob("*.json")
    record = json.loads(path.read_bytes())
    assert actions._latest_run(WORK_ID, example.root)["result_reference"] in record["input_references"]
    assert_wait_notices(scenario, dependent_id, "predecessor")
    await replay(await dependent.fetch_history())


@pytest.mark.asyncio(loop_scope="module")
async def test_predecessor_poll_backoff_caps_at_thirty_minutes(temporal_env, example, fake_hc_cls, monkeypatch):
    prepare(example, "single")
    dependent_id = f"{WORK_ID[:-1]}2"
    example.draft["after_work_ids"] = [WORK_ID]
    admit(example, dependent_id)
    monkeypatch.setattr(config, "repo_root", lambda: example.root)
    scenario = Scenario(example, "single", fake_hc_cls)
    polls = 0

    @activity.defn(name="work_predecessors")
    async def observed(spec: dict) -> dict:
        nonlocal polls
        polls += 1
        assert actions._latest_run(dependent_id, example.root)["state"] == "admitted"
        return {"action": "wait" if polls <= 7 else "return_to_director", "results": []}

    queue = "after-backoff"
    activities = [observed if a == actions.work_predecessors else a for a in scenario.activities]
    async with work_worker(temporal_env.client, task_queue=queue, activities=activities):
        handle = await temporal_env.client.start_workflow(WorkRunWorkflow.run, WorkRunInput(dependent_id, 1),
                                                           id=queue, task_queue=queue)
        result = await asyncio.wait_for(handle.result(), timeout=25)
    assert result["outcome"] == "return_to_director" and not scenario.compositions
    assert_wait_notices(scenario, dependent_id, "predecessor", resumed=False)
    history = await handle.fetch_history()
    assert [event.timer_started_event_attributes.start_to_fire_timeout.ToSeconds() for event in history.events
            if event.event_type == EventType.EVENT_TYPE_TIMER_STARTED] == [60, 120, 240, 480, 960, 1800, 1800]


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("case", ["spec_dirty", "limit"])
async def test_integrator_conflict_preserves_director_questions_or_relaunches(temporal_env, example, fake_hc_cls,
                                                                            monkeypatch, case):
    prepare(example, "single")
    monkeypatch.setattr(config, "repo_root", lambda: example.root)
    scenario = Scenario(example, "single", fake_hc_cls)
    checkout = example.checkout
    base = git(checkout, "rev-parse", "HEAD")
    # Supply a second exact reviewed commit at the integrate boundary to force
    # a real conflict independently of the graph's overlapping-scope rules.
    branch = example.target["task_branch_prefix"] + "conflict-probe"
    task = Path(example.target["worktree_root"]) / branch
    await ensure_task_worktree(checkout, branch, task, base)
    (task / "src").mkdir(exist_ok=True)
    (task / "src/1.py").write_text("VERSION = 2\n")
    git(task, "add", "--", "src/1.py")
    git(task, "commit", "-qm", "Second reviewed change")
    reviewed = git(task, "rev-parse", "HEAD")
    integrators = []

    @activity.defn(name="execute_work_node")
    async def execute(params: dict) -> dict:
        if params["node"]["handler_id"] != "productforge.integrate":
            return await scenario.execute(params)
        impl = {**params["approved"][0]["implementation"], "task_id": "conflict-probe", "branch": branch,
                "branch_head": reviewed}
        params = {**params, "approved": [*params["approved"], {"implementation": impl,
                  "review": {"verdict": "pass", "needs_spec": False, "reviewed_head": reviewed},
                  "criterion_ids": ["ac-1-1"]}]}
        result = config.results_dir(params["effect_id"], example.root) / "integrate_r2.json"

        def answer(hc, *_):
            if case == "limit" and len(integrators) == 1:
                hc.screen = "Error: Codex error: rate limit exceeded"
                return
            if case == "spec_dirty":
                (checkout / "outside.txt").write_text("Owner work\n")
                payload = dict(resolved=False, commit=None, needs_spec=True, questions=[QUESTION],
                               unresolved_files=["src/1.py"])
            else:
                (checkout / "src/1.py").write_text("VERSION = 3\n")
                git(checkout, "add", "--", "src/1.py")
                git(checkout, "commit", "--no-edit")
                payload = dict(resolved=True, commit=git(checkout, "rev-parse", "HEAD")[:7], needs_spec=False,
                               questions=[], unresolved_files=[])
            result.write_bytes(canonical(dict(payload, summary=SUMMARY)))

        hc = scenario.fake_pane(answer)
        integrators.append(hc)
        try:
            return await actions.run_work_node(params, root=example.root, hc=hc)
        except ProviderLimitError as error:
            assert await is_worktree_clean(checkout) and not await has_merge_in_progress(checkout)
            raise actions._build_error(error) from None

    queue = f"integrator-conflict-{case}"
    activities = [execute if a == scenario.execute else a for a in scenario.activities]
    async with work_worker(temporal_env.client, task_queue=queue, activities=activities):
        handle = await temporal_env.client.start_workflow(WorkRunWorkflow.run, WorkRunInput(WORK_ID, 1),
                                                           id=queue, task_queue=queue)
        result = await asyncio.wait_for(handle.result(), timeout=25)
    locks = config.work_root(example.root) / "branch-locks"
    prompt, = config.state_root(example.root).glob("runs/*/prompts/integrate_r2.md")
    assert "Keep 한글." in prompt.read_text() and "`$ test -f src/1.py` exits zero." in prompt.read_text()
    if case == "spec_dirty":
        assert result["outcome"] == "return_to_director" and result["summary"] == SUMMARY
        assert result["questions"] == [dict(QUESTION, raised_by="build_integrate")]
        assert await has_merge_in_progress(checkout) and (checkout / "outside.txt").read_text() == "Owner work\n"
        assert len(list(locks.glob("*.json"))) == 1 and len(integrators) == 1 and not scenario.evaluations
    else:
        assert result["outcome"] == "complete" and await is_worktree_clean(checkout)
        assert not list(locks.glob("*.json")) and len(integrators) == 2
        assert all(len(hc.launched) == 1 for hc in integrators)
        history = await handle.fetch_history()
        assert any(e.timer_started_event_attributes.start_to_fire_timeout.ToSeconds() == 300
                   for e in history.events if e.event_type == EventType.EVENT_TYPE_TIMER_STARTED)
        await replay(history)


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("case", ["release", "stale", "dirty", "merge", "pane"])
async def test_integration_lock_waits_then_acquires(temporal_env, example, fake_hc_cls, monkeypatch, case):
    prepare(example, "single")
    other_id = f"{WORK_ID[:-1]}2"
    admit(example, other_id)
    monkeypatch.setattr(config, "repo_root", lambda: example.root)
    scenario = Scenario(example, "single", fake_hc_cls)
    running, finish, busy = asyncio.Event(), asyncio.Event(), asyncio.Event()
    reclaim_blocked = asyncio.Event()
    queue = f"branch-lock-{case}"
    terminate = case != "release"
    hc = fake_hc_cls()
    monkeypatch.setattr(actions, "HcClient", lambda: hc)

    @activity.defn(name="observe_usage")
    async def observe_usage(executors: dict[str, str]) -> dict:
        if terminate and activity.info().workflow_id == f"{queue}-first":
            # Hold the lock on a Workflow timer, not an in-flight Activity:
            # the disposable time-skipping server can advance after termination.
            running.set()
            return {"policy": {}, "decisions": dict.fromkeys(executors, {"kind": "unknown"})}
        return await scenario.observe_usage(executors)

    @activity.defn(name="compose_graph")
    async def compose(params: actions.ComposeGraphInput) -> dict:
        if params.work_id == WORK_ID:
            running.set()
            await finish.wait()
        return await scenario.compose(params)

    @activity.defn(name="work_branch_lock")
    async def lock_branch(params: dict) -> bool:
        acquired = await actions.work_branch_lock(params)
        if params["owner"]["work_id"] == other_id and not acquired:
            busy.set()
            if list((config.work_root(example.root) / "branch-locks/reclaim-blocked").glob("*/*.json")):
                reclaim_blocked.set()
        return acquired

    replacements = {scenario.compose: compose, actions.work_branch_lock: lock_branch,
                    scenario.observe_usage: observe_usage}
    activities = [replacements.get(a, a) for a in scenario.activities]
    async with work_worker(temporal_env.client, task_queue=queue, activities=activities):
        first = await temporal_env.client.start_workflow(WorkRunWorkflow.run, WorkRunInput(WORK_ID, 1),
                                                          id=f"{queue}-first", task_queue=queue)
        await asyncio.wait_for(running.wait(), timeout=8)
        try:
            lock, = (config.work_root(example.root) / "branch-locks").glob("*.json")
            holder = json.loads(lock.read_bytes())
            assert holder["work_id"] == WORK_ID
            second = await temporal_env.client.start_workflow(WorkRunWorkflow.run, WorkRunInput(other_id, 1),
                                                               id=f"{queue}-second", task_queue=queue)
            await asyncio.wait_for(busy.wait(), timeout=8)
            assert actions._latest_run(other_id, example.root)["state"] == "admitted"
            assert json.loads(lock.read_bytes()) == holder and not scenario.compositions
            if terminate:
                await first.terminate(reason="simulate an operator-terminated holder")
                assert actions._latest_run(WORK_ID, example.root)["state"] == "running"
                assert json.loads(lock.read_bytes()) == holder
                if case == "dirty":
                    marker = example.checkout / "outside.txt"
                    marker.write_text("outside work")
                    expected = "uncommitted changes"
                elif case == "merge":
                    marker = Path(git(example.checkout, "rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD"))
                    marker.write_text(git(example.checkout, "rev-parse", "HEAD") + "\n")
                    expected = "merge in progress"
                elif case == "pane":
                    effect_id = "pf.terminated.integrate"
                    intent = config.work_dir(WORK_ID) / "records/ExecutionIntent/integrate.json"
                    intent.parent.mkdir(parents=True, exist_ok=True)
                    intent.write_bytes(canonical({"effect_id": effect_id, "fencing_token": holder["fence"]}))
                    merge = config.run_dir(effect_id) / "merge-2.intent.json"
                    merge.parent.mkdir(parents=True, exist_ok=True)
                    merge.write_text("{}")
                    pane = make_pane_name(effect_id, "integrate", 2)
                    hc.panes[pane] = {"state": "live", "status": {"state": "idle"}}
                    expected = pane
                if case != "stale":
                    await temporal_env.sleep(timedelta(minutes=2))
                    await asyncio.wait_for(reclaim_blocked.wait(), timeout=8)
                    assert actions._latest_run(other_id, example.root)["state"] == "admitted"
                    assert json.loads(lock.read_bytes()) == holder and not scenario.compositions
                    records_dir = lock.parent / "reclaim-blocked" / lock.stem
                    blocked, = map(lambda p: json.loads(p.read_bytes()), records_dir.glob("*.json"))
                    assert expected in blocked["reason"]
                    if case == "pane":
                        hc.panes[pane]["state"] = "finished"
                    else:
                        marker.unlink()
        finally:
            finish.set()
        if not terminate:
            assert (await asyncio.wait_for(first.result(), timeout=25))["outcome"] == "complete"
        await temporal_env.sleep(timedelta(minutes=2))
        assert (await asyncio.wait_for(second.result(), timeout=25))["outcome"] == "complete"
    assert not lock.exists() and not list((lock.parent / "waiting" / lock.stem).glob("*.json"))
    assert_wait_notices(scenario, other_id, "branch_busy")
    history = await second.fetch_history()
    assert any(event.timer_started_event_attributes.start_to_fire_timeout.ToSeconds() == 60 for event in history.events)
    reclaimed = list((lock.parent / "reclaimed" / lock.stem).glob("*.json"))
    if terminate:
        assert [json.loads(path.read_bytes()) for path in reclaimed] == [
            {"contender": {"holder": holder, "kind": "lock"}, "workflow_id": first.id,
             "temporal_run_id": first.result_run_id, "status": "TERMINATED"},
        ]
    else:
        assert not reclaimed


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("failure", ["drifted_registry", "dirty_checkout", "rewritten_base", "missing_spec"])
async def test_admission_failure_records_and_notifies(failure, temporal_env, example, fake_hc_cls, monkeypatch):
    prepare(example, "single")
    monkeypatch.setattr(config, "repo_root", lambda: example.root)
    scenario = Scenario(example, "single", fake_hc_cls)
    admitted = admission.show(WORK_ID, root=example.root)
    if failure == "drifted_registry":
        path = example.op / "config/registry.json"
        changed = json.loads(path.read_bytes())
        changed["teams"]["build"]["max_parallel_branches"] = 1
        path.write_bytes(canonical(changed))
    elif failure == "dirty_checkout":
        (example.checkout / "untracked.txt").write_text("preserve this")
    elif failure == "missing_spec":
        (config.work_revision_dir(WORK_ID, 1, example.root) / "workspec.json").unlink()
    else:
        tree = git(example.checkout, "rev-parse", "HEAD^{tree}")
        unrelated = git(example.checkout, "commit-tree", tree, "-m", "Unrelated replacement")
        git(example.checkout, "update-ref", "HEAD", unrelated)
    queue = f"admission-{failure}"
    async with work_worker(temporal_env.client, task_queue=queue, activities=scenario.activities):
        handle = await temporal_env.client.start_workflow(WorkRunWorkflow.run, WorkRunInput(WORK_ID, 1), id=queue, task_queue=queue)
        result = await asyncio.wait_for(handle.result(), timeout=25)
    assert result["outcome"] == "failed" and result["segments"] == 0 and not scenario.panes
    row = actions._latest_run(WORK_ID, example.root)
    assert row["state"] == "failed" and len(scenario.notices) == 1
    assert scenario.notices[0].node == "workflow" and scenario.notices[0].status == "fail"
    binding = json.loads(records.artifact_path(WORK_ID, row["binding_reference"], example.root).read_bytes())
    assert binding["receipt_digest"] == core.core_digest(admitted["receipt"])
    assert row["work_spec_digest"] == admitted["workspec"]["spec_digest"]
    assert not list((config.work_root(example.root) / "branch-locks").glob("*.json"))


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("case,number", [("single", 2), ("needs_spec", 3), ("invalid", 4),
                                         ("evaluation_failed", 5), ("verify_timeout", 6),
                                         ("continue", 7), ("missing_verify", 8)])
async def test_director_commands(case, number, temporal_env, example, fake_hc_cls, monkeypatch, capsys):
    prepare(example, case)
    if case == "verify_timeout":
        monkeypatch.setattr(evaluation, "COMMAND_TIMEOUT_SECONDS", 1)
    if case == "continue":
        write = records.write_record

        def fail_second(work_id, kind, row, **kwargs):
            if kind == "CompletionAssessment" and len(row["graph_run_ids"]) == 2:
                raise ValueError("failed to store second assessment")
            return write(work_id, kind, row, **kwargs)

        monkeypatch.setattr(records, "write_record", fail_second)
    queue = f"director-{case}"
    # Distinct workflow IDs within the same disposable Temporal namespace.
    work_id = f"{WORK_ID[:-1]}{number}"
    admit(example, work_id)
    workflow_id = f"pf-{work_id}-r1"
    binding = replace(config.load_runtime_binding(), address="test-address:1234", namespace="test-namespace", task_queue=queue)
    monkeypatch.setattr(config, "load_runtime_binding", lambda: binding)
    monkeypatch.setattr(config, "repo_root", lambda: example.root)
    temporal = str(example.root / "tools with spaces/temporal")
    monkeypatch.setattr(work_cli.shutil, "which", lambda name: temporal if name == "temporal" else None)
    calls = Counter()
    sequence, events = [], []
    stdout = work_cli.sys.stdout
    run_dir = config.work_revision_dir(work_id, 1, example.root)
    result_file = run_dir / "results/temporal.json"

    def flush_stdout():
        stdout.flush()
        sequence.append("stdout")

    def record(event):
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        assert sequence[-1] == "stdout"
        sequence.append("record")
        assert event == experience_sources.WorkCollected(
            work_id, 1, "sha256:" + sha256(result_file.read_bytes()).hexdigest(),
            datetime.fromisoformat(json.loads((run_dir / "receipt.json").read_bytes())["admitted_at"]),
        )
        events.append(event)
        raise RuntimeError("private fault must not be printed")

    def flush(*, deadline):
        assert 0 < deadline - monotonic() <= kit.MAX_TRIGGER_SECONDS
        sequence.append("flush")
        raise RuntimeError("private fault must not be printed")

    monkeypatch.setattr(work_cli, "sys", SimpleNamespace(stdout=SimpleNamespace(flush=flush_stdout), stderr=work_cli.sys.stderr))
    monkeypatch.setattr(experience, "sender", lambda root: SimpleNamespace(record=record, flush=flush))

    async def connect(address, *, namespace):
        assert (address, namespace) == (binding.address, binding.namespace)
        sequence.append("connect")
        calls["connect"] += 1
        return temporal_env.client

    monkeypatch.setattr(work_cli.Client, "connect", connect)
    original_result = WorkflowHandle.result

    async def counted_result(handle, **kwargs):
        calls["result"] += 1
        assert kwargs == {"follow_runs": False}
        return await original_result(handle, **kwargs)

    monkeypatch.setattr(WorkflowHandle, "result", counted_result)

    async def command(name):
        sequence.clear()
        await work_cli._run(argparse.Namespace(command=name, work_id=work_id, revision=1))
        output = capsys.readouterr()
        assert "private fault" not in output.err
        return output.out

    assert json.loads(await command("status"))["status"] == "NOT_FOUND"
    assert sequence == ["connect"]
    metadata, wake = (await command("start")).splitlines()
    assert sequence == ["flush", "connect"]
    identity = json.loads(metadata)
    run_id = identity["run_id"]
    assert order_pane_name(workflow_id) not in wake  # a BUILD Work has no feature order to show
    pane = wait_pane_name(workflow_id)
    assert identity == {"workflow_id": workflow_id, "run_id": run_id, "pane": pane}
    assert shlex.split(wake) == ["hc", "run", "--bg", "--outlive-parent", "--name", pane,
                                "--cwd", str(example.root), "--", temporal, "workflow", "result",
                                "--address", binding.address, "--namespace", binding.namespace,
                                "--workflow-id", workflow_id, "--run-id", run_id, "--output", "json"]
    assert json.loads(await command("status")) == {"workflow_id": workflow_id, "run_id": run_id,
                                                    "status": "RUNNING", "pane": pane}
    with pytest.raises(ValueError, match="RUNNING"):
        await command("collect")
    assert calls["result"] == 0
    assert sequence == ["connect", "flush"] and not events

    start_file = run_dir / "temporal-start.json"
    started = start_file.read_bytes()
    with pytest.raises(ValueError, match="already started"):
        await command("start")
    assert not sequence  # Local checks precede Experience and Temporal.
    start_file.unlink()
    with pytest.raises(ValueError, match="already started"):
        await command("start")  # the server rejects a running duplicate even without local start metadata
    assert sequence == ["flush", "connect"]

    scenario = Scenario(example, case, fake_hc_cls)
    handle = temporal_env.client.get_workflow_handle(workflow_id, run_id=run_id)
    project = config.project_task_queue(binding, admission.show(work_id, root=example.root, revision=1)["receipt"]["resolution"]["project"])
    async with work_worker(temporal_env.client, task_queue=project, activities=scenario.activities):
        expected = await asyncio.wait_for(original_result(handle), timeout=25)
    assert json.loads(await command("status"))["status"] == "COMPLETED"
    with pytest.raises(ValueError, match="already started"):
        await command("start")  # reject a closed duplicate, too
    start_file.write_bytes(started)

    if case == "single":
        assessment = run_dir.parent / expected["assessment_ref"]
        saved = assessment.read_bytes()
        assessment.unlink()
        with pytest.raises(ValueError, match="missing or unsafe Work file"):
            await command("collect")
        assert not result_file.exists()
        assessment.write_bytes(b"{}")
        with pytest.raises(ValueError, match="invalid CompletionAssessment"):
            await command("collect")
        assert not result_file.exists()
        assessment.write_bytes(saved)
        calls["result"] = 0

    if case == "single":
        effects = [node["effect_id"] for node in scenario.nodes if node["node"]["handler_id"] == "productforge.implement"]
        task_branch, = [example.target["task_branch_prefix"] + effect.lower() for effect in effects]
        task_path = Path(example.target["worktree_root"]) / task_branch
        assert task_path.is_dir()
        unrelated = task_branch + ".unrelated"
        unrelated_path = Path(example.target["worktree_root"]) / unrelated
        git(example.checkout, "worktree", "add", "-b", unrelated, str(unrelated_path), expected["integration_head"])
    if case == "needs_spec":
        specs_checkout = example.root / "Tmp/worktrees/Vaults/Specs" / PROJECT
        specs_checkout.parent.mkdir(parents=True)
        git(example.specs, "worktree", "add", "-b", PROJECT, str(specs_checkout), "main")

    summary = json.loads(await command("collect"))
    assert sequence == ["connect", "stdout", "record"] and len(events) == 1
    if case == "continue":
        assert expected["outcome"] == "failed" and expected["segments"] == 2
        assert expected["assessment_ref"].endswith(".s1.assessment.json")
    if case == "missing_verify":
        assert expected["outcome"] == "failed" and expected["assessment_ref"] is None
        assert not (run_dir.parent / "records/CompletionAssessment").exists()
    if case == "single":
        assert summary["task_cleanup"] == [{"branch": task_branch, "status": "cleaned"}]
        assert not task_path.exists()
        assert not git(example.checkout, "branch", "--list", task_branch)
        assert unrelated_path.is_dir()
        assert git(example.checkout, "branch", "--list", unrelated)
    if case == "needs_spec":
        from productforge.records import record_question

        assert summary["question_map"] == [{"question_index": 1, "story_ids": []}]
        sid = record_question(specs_checkout / PROJECT, QUESTION["text"], QUESTION["requirement"], "build_implement",
                              blocking=QUESTION["blocking"])
        summary = json.loads(await command("collect"))
        assert summary["question_map"] == [{"question_index": 1, "story_ids": [sid]}]
    assert result_file.read_bytes() == canonical(expected)
    assert summary["outcome"] == expected["outcome"]
    assert summary["questions"] == ([dict(QUESTION, raised_by="build_implement")] if case == "needs_spec" else [])
    assert summary["result_file"] == str(result_file)
    assert calls["result"] == 1
    connections = calls["connect"]
    assert json.loads(await command("collect")) == summary
    assert calls["result"] == 1 and calls["connect"] == connections
    assert sequence == ["stdout", "record"] and events[0] == events[-1]

    if case in ("evaluation_failed", "verify_timeout"):
        adapter = experience_sources.ProductForgeAdapter(example.root)
        ref = adapter.capture(events[-1], deadline=monotonic() + 10)
        assert isinstance(ref, kit.EventRef)
        account = extract_account(adapter, ref, configured_policy(adapter, PROJECT))
        if case == "evaluation_failed":
            assert account == kit.Hold("model_quoting_failure")
        else:
            assert isinstance(account, kit.Account) and account.category == "timeout" and account.evaluation_state == "fail"
            rows, = account.evidence
            assert dict(rows.rows[0])["command"] == "sleep 30"


def test_director_rejects_invalid_cli_input_before_connect(monkeypatch, capsys):
    async def must_not_connect(*args, **kwargs):
        pytest.fail("invalid input must not reach Temporal")

    monkeypatch.setattr(work_cli.Client, "connect", must_not_connect)
    assert work_cli.main(["start", "../outside"]) == 1
    assert "Invalid work_id" in capsys.readouterr().err
    assert work_cli.main(["start", WORK_ID, "--revision", "0"]) == 1
    assert "positive Core revision" in capsys.readouterr().err


def test_usage_wait_refuses_a_reset_beyond_six_hours(monkeypatch) -> None:
    now = datetime(2026, 12, 28, tzinfo=timezone.utc)
    monkeypatch.setattr(work_workflow.workflow, "now", lambda: now)
    wait = work_workflow._UsageWait()
    assert wait.defer("검토", now + timedelta(hours=5)) == now + timedelta(hours=5)
    with pytest.raises(UsageStop, match="초기화되지 않습니다"):
        wait.defer("검토", now + timedelta(days=2))
