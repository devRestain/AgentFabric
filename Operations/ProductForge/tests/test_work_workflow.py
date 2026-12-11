"""WorkRun interpreter with a disposable time-skipping server, Git and fake panes."""

import argparse
import asyncio
from collections import Counter
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
import shlex
import shutil

import pytest
import pytest_asyncio
from operationkit import core
from operationkit.canonical import canonical
from temporalio import activity
from temporalio.api.enums.v1 import EventType
from temporalio.client import WorkflowHandle
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from productforge import build_method, config, evaluation, registry, work as work_cli, work_activities as actions, work_records as records
from productforge.models import NotifyInput, WorkRunInput
from productforge.notice_templates import load_templates, render, template_keys
from productforge.work_workflow import WorkRunWorkflow
from test_admission import FakeGh, PROJECT, admit, example, git  # pytest fixture
from test_build_method import graph_output
from test_work_records import WORK_ID, copy_core

QUESTION = {"requirement": "REQ-1", "text": "Which behavior should be kept?", "blocking": True}
SUMMARY = "작업 결과를 확인했습니다."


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
        reg = registry.load_registry(op_root=example.op)
        self.definition = registry.resolve_team("build", build_method.CAPABILITIES, registry=reg)
        self.initial_executor = next(row["executor_id"] for row in reversed(self.definition["candidate_executors"])
                                     if row["role_id"] == "build_implement")

    def fake_pane(self, write_result):
        pane = self.fake_hc_cls(boot_status={"app": "pi", "state": "idle"}, on_send=write_result)
        self.panes.append(pane)
        return pane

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
        return {"policy": {}, "decisions": decisions}

    @activity.defn(name="compose_graph")
    async def compose(self, params: actions.ComposeGraphInput) -> dict:
        self.compositions.append(params)
        count = 2 if self.case in ("parallel", "dependency") else 1
        graph = graph_output(self.definition, count=count, sequential=self.case == "dependency")
        selected = ["ac-1-1", "ac-1-2"] if self.case == "continue" and not params.remaining_work else ["ac-1-1"]
        for row in graph["nodes"]:
            task = row["task"]
            if row["handler"] == "implement":
                task["criterion_ids"] = selected
                task["check"] = f"test -f {task['scope'][0]}"
            elif row["handler"] == "check":
                task["check"] = "test -f src/1.py" + (" && test -f src/2.py" if count == 2 else "")
        if self.case == "rework":
            graph["edges"].append({"source": "review1", "target": "task1", "condition": "failure", "max_traversals": 1})
        if self.case == "invalid":
            graph["nodes"][0]["task"]["scope"] = ["../forbidden"]
        directory = build_method.segment_dir(params.work_id, params.work_spec_revision, params.segment_index, self.example.root)
        hc = self.fake_pane(lambda *_: (directory / "compose/manager.json").write_bytes(canonical(graph)))
        return await actions.run_compose_graph(params, root=self.example.root, hc=hc)

    @activity.defn(name="execute_work_node")
    async def execute(self, p: dict) -> dict:
        self.nodes.append(p)
        root = self.example.root
        node = p["node"]["node_id"]
        handler = p["node"]["handler_id"].split(".")[-1]
        self.calls[node] += 1
        call = self.calls[node]
        if self.case == "unknown" and handler == "implement":
            raise RuntimeError("Cannot confirm whether the effect happened")
        if handler == "implement":
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            if self.case == "parallel":
                if self.active == 2:
                    self.parallel.set()
                await asyncio.wait_for(self.parallel.wait(), timeout=8)

        def answer(hc, *_):
            checkout = hc.launched[0][1]
            output = config.results_dir(p["effect_id"], root)
            common = dict(summary=SUMMARY, needs_spec=False, questions=[])
            if handler == "review":
                findings = [{"requirement": "REQ-1", "severity": "high", "text": "Repair the observed mismatch."}]
                fail = self.case == "review_exhausted" or (self.case == "rework" and call == 1)
                payload = dict(common, verdict="fail" if fail else "pass", findings=findings if fail else [])
                path = output / f"task_review-{p['reviewed_node']['node_id']}_r{p['segment']}.json"
            else:
                task = actions._read_task(p, p["node"], root)
                path = output / f"worker-{p['effect_id']}_r{p['segment']}.json"
                payload = dict(common, commits=[], checks=[])
                if self.case == "needs_spec":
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
        try:
            return await actions.run_work_node(p, root=root, hc=hc)
        finally:
            if handler == "implement":
                self.active -= 1

    @activity.defn(name="evaluate")
    async def evaluate(self, params: dict) -> dict:
        self.evaluations.append(params)
        root = self.example.root
        directory = config.run_dir(params["effect_id"], root)

        def answer(hc, *_):
            bundle = json.loads((directory / "evidence.json").read_bytes())
            assert bundle["checkpoint_digest"] == params["checkpoint_digest"]
            patch = (directory / "integrated.patch").read_text()
            exhausted = self.case == "review_exhausted"
            assert ("+VERSION" in patch) != exhausted
            assert bundle["graph_state"] == ("failed" if exhausted else "completed")
            for entry in bundle["command_evidence"]:
                assert entry["exit_code"] == (1 if exhausted else 0)
            graph_results = [json.loads(Path(entry["result_file"]).read_bytes())
                             for entry in bundle["graph_evidence"] if entry["handler"] in ("review", "check")]
            assert any(row.get("verdict") == "pass" for row in graph_results) != exhausted
            assert any(row.get("checks_passed") for row in graph_results) != exhausted
            gap = exhausted or self.case == "repeat" or (self.case == "continue" and params["segment"] == 1)
            judgments = [{"ac": row["id"],
                          "status": ("not_run" if exhausted else "unmet") if gap and row["id"] == "AC-1-1" else "met",
                          "reason": f"Observed run {params['segment']}"} for row in params["criteria"]]
            findings = [{"ac": "AC-1-1", "severity": "high", "text": "Current gap."}] if gap else []
            (directory / "eval-officer.json").write_bytes(canonical(dict(summary=SUMMARY, judgments=judgments, findings=findings)))

        return await evaluation.run_segment_evaluation(params, root=root, hc=self.fake_pane(answer))

    @activity.defn(name="notify")
    async def notify(self, notice: NotifyInput) -> dict:
        self.notices.append(notice)
        return {}

    @property
    def activities(self):
        return [self.observe_usage, self.compose, self.execute, self.evaluate, self.notify, actions.load_work_admission,
                actions.write_work_usage, actions.write_work_state, actions.work_predecessors]


def prepare(example, case):
    copy_core(example.root)
    acceptance = "- AC-1-1: Keep 한글.\n  - Verify: `test -f src/1.py` exits zero.\n"
    if case == "continue":
        acceptance += "- AC-1-2: Keep the checkout readable.\n  - Verify: `test -r src/1.py` exits zero.\n"
        example.draft["acceptance_criteria"].append({"criterion_id": "ac-1-2", "description": "AC-1-2: Keep the checkout readable."})
    spec = example.specs / PROJECT / "spec/index.md"
    spec.write_text(f"# Example\n\n## REQ-1: A feature\n{acceptance}")
    git(example.specs, "add", "--", PROJECT)
    tree = git(example.specs, "write-tree")
    pin = git(example.specs, "commit-tree", tree, "-p", example.main, "-m", "Approved change")
    merge = git(example.specs, "commit-tree", tree, "-p", example.main, "-p", pin, "-m", "Merge approved change")
    git(example.specs, "update-ref", "refs/heads/main", merge)
    example.draft["input_references"][0]["ref"] = f"Specs@{pin}"
    example.gh = FakeGh(pin, merge)
    if case in ("parallel", "dependency"):
        example.draft.pop("constraints")
    if case in ("review_exhausted", "profile_budget"):
        example.draft["continuation_policy"] = {
            "max_segments": 1, "max_repeated_gap_assessments": 2, "max_profile_invocations": 2 if case == "profile_budget" else 8,
        }
    admit(example)


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("case,expected,segments", [
    ("single", "complete", 1), ("parallel", "complete", 1), ("dependency", "complete", 1), ("rework", "complete", 1),
    ("needs_spec", "return_to_director", 1), ("invalid", "return_to_director", 0), ("continue", "complete", 2),
    ("repeat", "return_to_director", 2), ("wait", "complete", 1), ("reroute", "complete", 1), ("unknown", "failed", 1),
    ("review_exhausted", "return_to_director", 1), ("profile_budget", "return_to_director", 1),
])
async def test_work_run(case, expected, segments, temporal_env, example, fake_hc_cls, monkeypatch):
    prepare(example, case)
    monkeypatch.setattr(config, "repo_root", lambda: example.root)
    scenario = Scenario(example, case, fake_hc_cls)
    workflow_id = f"pf-{WORK_ID}-r1-{case}"
    queue = f"test-work-{case}"
    async with Worker(temporal_env.client, task_queue=queue, workflows=[WorkRunWorkflow], activities=scenario.activities):
        handle = await temporal_env.client.start_workflow("WorkRunWorkflow", {"work_id": WORK_ID, "work_spec_revision": 1},
                                                          id=workflow_id, task_queue=queue)
        outcome = await asyncio.wait_for(handle.result(), timeout=25)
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
        assert checkpoint["effect_state"] == ("unknown" if case == "unknown" else "reconciled")
    if outcome["assessment_ref"]:
        assessment = json.loads((directory / outcome["assessment_ref"]).read_bytes())
        assert core.core_digest(assessment) == final["latest_assessment_digest"]
    if expected == "complete":
        assert final["state"] == "completed" and assessment["completion_state"] == "complete"
        result = records.artifact_path(WORK_ID, final["result_reference"], example.root)
        assert json.loads(result.read_bytes())["integration_head"] == outcome["integration_head"]
        assert sum(pane.prepared[0].role == "build_eval" for pane in scenario.panes if pane.prepared) == segments
    if case == "single":
        await Replayer(workflows=[WorkRunWorkflow]).replay_workflow(history)
    if case == "parallel":
        assert scenario.max_active == 2
        merge = next(row for row in scenario.nodes if row["node"]["node_id"] == "merge")
        assert len(merge["approved"]) == 2 and scenario.calls["check"] == 1
    if case == "dependency":
        dependent = next(row for row in scenario.nodes if row["node"]["node_id"] == "task2")
        assert len(dependent["dependencies"]) == 1 and scenario.max_active == 1
    if case == "rework":
        assert scenario.calls["task1"] == scenario.calls["review1"] == 2
        retry = [row for row in scenario.nodes if row["node"]["node_id"] == "task1"][-1]
        assert retry["rework_findings"][0]["text"] == "Repair the observed mismatch."
        assert any(row["outcome"] == "failed" for row in receipts.values())
    if case == "needs_spec":
        assert outcome["questions"] == [dict(QUESTION, raised_by="build_implement")]
        assert not scenario.evaluations and scenario.calls["merge"] == 0
    if case == "continue":
        continuation = next(row for row in written("GraphSegment") if row["segment_index"] == 2)
        remaining = written("RemainingWork")[0]
        assert continuation["trigger_digest"] == core.core_digest(remaining)
        assert continuation["target_criterion_ids"] == ["ac-1-1"]
        assert scenario.compositions[1].remaining_work == remaining
        assert [row["criterion_id"] for row in assessment["criterion_outcomes"]] == ["ac-1-1", "ac-1-2"]
    if case == "review_exhausted":
        assert scenario.calls["merge"] == scenario.calls["check"] == 0
        assert written("RunEvaluation")[0]["not_run_criterion_ids"] == ["ac-1-1"]
        assert "구간 한도" in outcome["summary"]
    if case == "profile_budget":
        assert scenario.calls == {"task1": 1} and final["profile_invocations"] == 2
        assert not scenario.evaluations
    if case == "repeat":
        assert final["repeated_gap_count"] == 2
        assert len({row["gap_signature"] for row in written("RemainingWork")}) == 1
    if case == "wait":
        timers = [event for event in history.events if event.event_type == EventType.EVENT_TYPE_TIMER_FIRED]
        assert len(timers) == 2
        assert scenario.compositions[0].usage_index == 2
    if case == "reroute":
        assignment, = [row for row in written("GraphAssignment") if row["assignment_generation"] == 2]
        assert assignment["selection_authority"] == "limit_reroute" and assignment["role_id"] == "build_implement"
        original, = [row for row in written("GraphAssignment") if row["node_id"] == "task1" and row["assignment_generation"] == 1]
        assert assignment["executor_id"] != original["executor_id"]
        assert scenario.nodes[0]["assignment"] == assignment
        evidence = assignment["selection_evidence_reference"]
        usage = directory / "usage" / f"{evidence['source_revision'][1:]}.json"
        assert core.core_digest(json.loads(usage.read_bytes())) == evidence["content_digest"]
    if case == "unknown":
        assert scenario.calls == {"task1": 1} and not scenario.evaluations
        assert final["unresolved_effect_ids"] == [key for key, row in receipts.items() if row["outcome"] == "outcome_unknown"]
        assert written("GraphCheckpoint")[0]["active_node_ids"] == ["task1"]


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("case,number", [("single", 2), ("needs_spec", 3), ("invalid", 4)])
async def test_director_commands(case, number, temporal_env, example, fake_hc_cls, monkeypatch, capsys):
    prepare(example, case)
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

    async def connect(address, *, namespace):
        assert (address, namespace) == (binding.address, binding.namespace)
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
        await work_cli._run(argparse.Namespace(command=name, work_id=work_id, revision=1))
        return capsys.readouterr().out

    assert json.loads(await command("status"))["status"] == "NOT_FOUND"
    metadata, wake = (await command("start")).splitlines()
    identity = json.loads(metadata)
    run_id = identity["run_id"]
    pane = "w-" + sha256(workflow_id.encode()).hexdigest()[:24]
    assert identity == {"workflow_id": workflow_id, "run_id": run_id, "pane": pane}
    assert shlex.split(wake) == ["hc", "run", "--bg", "--outlive-parent", "--name", pane,
                                "--cwd", str(example.root), "--", temporal, "workflow", "result",
                                "--address", binding.address, "--namespace", binding.namespace,
                                "--workflow-id", workflow_id, "--run-id", run_id, "--output", "json"]
    assert json.loads(await command("status")) == {"workflow_id": workflow_id, "run_id": run_id, "status": "RUNNING"}
    with pytest.raises(ValueError, match="RUNNING"):
        await command("collect")
    assert calls["result"] == 0

    run_dir = config.work_revision_dir(work_id, 1, example.root)
    start_file = run_dir / "temporal-start.json"
    started = start_file.read_bytes()
    with pytest.raises(ValueError, match="already started"):
        await command("start")
    start_file.unlink()
    with pytest.raises(ValueError, match="already started"):
        await command("start")  # the server rejects a running duplicate even without local start metadata

    scenario = Scenario(example, case, fake_hc_cls)
    handle = temporal_env.client.get_workflow_handle(workflow_id, run_id=run_id)
    async with Worker(temporal_env.client, task_queue=queue, workflows=[WorkRunWorkflow], activities=scenario.activities):
        expected = await asyncio.wait_for(original_result(handle), timeout=25)
    assert json.loads(await command("status"))["status"] == "COMPLETED"
    with pytest.raises(ValueError, match="already started"):
        await command("start")  # reject a closed duplicate, too
    start_file.write_bytes(started)

    result_file = run_dir / "results/temporal.json"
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
    if case == "single":
        assert summary["task_cleanup"] == [{"branch": task_branch, "status": "cleaned"}]
        assert not task_path.exists()
        assert not git(example.checkout, "branch", "--list", task_branch)
        assert unrelated_path.is_dir()
        assert git(example.checkout, "branch", "--list", unrelated)
    if case == "needs_spec":
        from productforge.specs import write_question

        assert summary["question_map"] == [{"question_index": 1, "q_ids": []}]
        write_question(specs_checkout / PROJECT, dict(QUESTION, raised_by="build_implement"), 4)
        summary = json.loads(await command("collect"))
        assert summary["question_map"] == [{"question_index": 1, "q_ids": ["Q-4"]}]
    assert result_file.read_bytes() == canonical(expected)
    assert summary["outcome"] == expected["outcome"]
    assert summary["questions"] == ([dict(QUESTION, raised_by="build_implement")] if case == "needs_spec" else [])
    assert summary["result_file"] == str(result_file)
    assert calls["result"] == 1
    connections = calls["connect"]
    assert json.loads(await command("collect")) == summary
    assert calls["result"] == 1 and calls["connect"] == connections


def test_director_rejects_invalid_cli_input_before_connect(monkeypatch, capsys):
    async def must_not_connect(*args, **kwargs):
        pytest.fail("invalid input must not reach Temporal")

    monkeypatch.setattr(work_cli.Client, "connect", must_not_connect)
    assert work_cli.main(["start", "../outside"]) == 1
    assert "Invalid work_id" in capsys.readouterr().err
    assert work_cli.main(["start", WORK_ID, "--revision", "0"]) == 1
    assert "positive Core revision" in capsys.readouterr().err
