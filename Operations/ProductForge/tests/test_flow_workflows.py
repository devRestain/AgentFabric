"""Local test-server histories, level commits, lane-1 endings and replay."""

import json
import subprocess
from pathlib import Path

import pytest
from temporalio import activity, workflow
from langgraph.checkpoint.memory import InMemorySaver
from temporalio.langgraph import graph as registered_graph
from productforge.graph import emit_notify
from temporalio.client import WorkflowHistory
from temporalio.langgraph import LangGraphPlugin
from temporalio.worker import Replayer, Worker

from productforge.activities import commit_spec_activity, compute_spec_snapshot_activity, run_readiness_gate_activity
from productforge.gate import spec_digest
from productforge.git_ops import head_commit
from productforge.graph import build_spec_round_graph
from productforge.models import (
    SPEC_ROUND_GRAPH_NAME, ChangeActivityInput, CommitSpecInput,
    NotifyInput, SpecChangeInput, SpecRoundInput,
)
from productforge.notice_templates import is_muted, render
from productforge.workflows import SpecChangeWorkflow, SpecRoundWorkflow
from test_flow_activities import cr
from test_workflows import TEST_ACTIVITY_METADATA, _init_git_worktree, temporal_env


def git(wt, *args):
    return subprocess.run(["git", "-C", str(wt), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.mark.asyncio
@pytest.mark.parametrize("level", [0, 1, 2])
@pytest.mark.parametrize("status", ["ready", "budget_exhausted", "needs_human"])
async def test_level_record_exact_fields_commit_retry_and_overwrite(tmp_path, level, status):
    wt = _init_git_worktree(tmp_path / "specs", "demo")
    params = CommitSpecInput(str(wt), "demo", f"level_{level}", 1, level_record={
        "level": level, "result": status, "workflow_id": "wf-level-record",
        "date": "2026-12-01T00:00:00+00:00",
    })
    result = await commit_spec_activity(params)
    path = wt / "demo" / "levels" / f"L{level}.md"
    fields = dict(line.split(": ", 1) for line in path.read_text().split("---")[1].strip().splitlines())
    assert {k: json.loads(v) for k, v in fields.items()} == {
        **params.level_record, "digest": spec_digest(wt / "demo"),
    }
    assert result["files"] == [f"demo/levels/L{level}.md"]
    assert result["commit"] == await head_commit(wt)
    assert not (await commit_spec_activity(params))["committed"]  # response lost after commit
    params.level_record = {**params.level_record, "workflow_id": "wf-repeated-level"}
    assert (await commit_spec_activity(params))["committed"]
    assert git(wt, "status", "--porcelain") == ""
    assert len(git(wt, "log", "--pretty=%s").splitlines()) == 3


@pytest.mark.asyncio
async def test_human_ending_records_empty_spec_digest(tmp_path):
    wt = _init_git_worktree(tmp_path / "empty-specs", "demo")
    git(wt, "rm", "--", "demo/spec/core.md")
    git(wt, "commit", "-m", "remove draft")
    await commit_spec_activity(CommitSpecInput(str(wt), "demo", "level_0", 1, level_record={
        "level": 0, "result": "needs_human", "workflow_id": "wf-ambiguous", "date": "2026-12-01T00:00:00Z",
    }))
    assert '"needs_human"' in (wt / "demo/levels/L0.md").read_text()


@pytest.mark.asyncio
@pytest.mark.parametrize("level", [0, 1, 2])
async def test_round_finishes_each_level_without_submission_gate_and_replays(temporal_env, tmp_path, level):
    wt = _init_git_worktree(tmp_path / "round", "demo")
    notices = []

    async def draft(state):
        assert state["level"] == level
        return {"summary": "초안을 작성했습니다.", "needs_human": False}

    async def noop(state):
        return {}

    async def review(state):
        return {"verdict": "pass", "summary": "검토했습니다.", "needs_human": False}

    @activity.defn(name="notify")
    async def notify(notice: NotifyInput) -> dict:
        assert notice.facts["level"] == level
        assert ["골격 단계", "동작 단계", "수용 기준 단계"][level] in render(notice)
        notices.append(notice)
        return {}

    graph = build_spec_round_graph(draft_fn=draft, find_issues_fn=noop, revise_fn=noop,
                                   review_fn=review, activity_metadata=TEST_ACTIVITY_METADATA)
    queue = f"tq-flow-level-{level}"
    async with Worker(temporal_env.client, task_queue=queue, workflows=[SpecRoundWorkflow],
                      activities=[commit_spec_activity, notify],
                      plugins=[LangGraphPlugin(graphs={SPEC_ROUND_GRAPH_NAME: graph})]):
        handle = await temporal_env.client.start_workflow(SpecRoundWorkflow.run,
            SpecRoundInput("demo", "scope", str(wt), "/unused-brief", level=level),
            id=f"wf-flow-level-{level}", task_queue=queue)
        result = await handle.result()
        history = await handle.fetch_history()
    assert result["status"] == "ready"
    assert git(wt, "show", f"{result['commit']}:demo/levels/L{level}.md")
    assert notices[-1].facts["commit"] == result["commit"][:7]
    assert not any(ev.HasField("workflow_task_failed_event_attributes") for ev in history.events)
    replay_graph = build_spec_round_graph(draft_fn=draft, find_issues_fn=noop, revise_fn=noop,
                                          review_fn=review, activity_metadata=TEST_ACTIVITY_METADATA)
    await Replayer(workflows=[SpecRoundWorkflow],
                   plugins=[LangGraphPlugin(graphs={SPEC_ROUND_GRAPH_NAME: replay_graph})]).replay_workflow(
        WorkflowHistory.from_json(handle.id, history.to_json()))


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["ready_for_pr", "review_fail", "gate_fail", "digest_mismatch", "apply_human", "review_human"])
async def test_change_workflow_endings_exact_digest_commits_and_replay(temporal_env, tmp_path, ending):
    wt = _init_git_worktree(tmp_path / "change", "demo")
    change_file = cr(wt)
    git(wt, "add", "--", "demo/changes/CR-1.md")
    git(wt, "commit", "-m", "confirmed change")
    calls = []
    notices = []
    question = {"requirement": "REQ-1", "text": "어떤 오류 문구인가요?", "blocking": True, "raised_by": "spec_writer"}

    @activity.defn(name="apply_change")
    async def apply(params: ChangeActivityInput) -> dict:
        calls.append("apply_change")
        assert params.change == "CR-1"
        if ending != "apply_human":
            change_file.write_text(change_file.read_text().replace("status: open", "status: applied") + "Added error criteria.\n")
        if ending == "gate_fail":
            (wt / "demo/spec/core.md").write_text("## REQ-1: CLI\n- AC-1-1: Works\n")
        return {"summary": "변경 기준을 적용했습니다.", "needs_human": ending == "apply_human",
                "questions": [question] if ending == "apply_human" else []}

    @activity.defn(name="change_review")
    async def review(params: ChangeActivityInput) -> dict:
        calls.append("change_review")
        assert params.digest == spec_digest(wt / "demo")
        assert params.commit == await head_commit(wt)
        assert "status: applied" in change_file.read_text()
        return {"summary": "변경 기준을 검토했습니다.", "verdict": "fail" if ending == "review_fail" else "pass",
                "digest": "sha256:" + "0" * 64 if ending == "digest_mismatch" else params.digest,
                "findings": [], "needs_human": ending == "review_human",
                "questions": [question] if ending == "review_human" else []}

    @activity.defn(name="notify")
    async def notify(notice: NotifyInput) -> dict:
        notices.append(notice)
        assert "경과" in render(notice)
        if notice.phase == "start":
            assert is_muted(notice)
        return {}

    queue = f"tq-change-{ending}"
    async with Worker(temporal_env.client, task_queue=queue, workflows=[SpecChangeWorkflow],
                      activities=[apply, review, notify, commit_spec_activity,
                                  compute_spec_snapshot_activity, run_readiness_gate_activity]):
        handle = await temporal_env.client.start_workflow("SpecChangeWorkflow",
            {"project": "demo", "change": "CR-1", "worktree": str(wt), "budget": 1},
            id=f"wf-change-{ending}", task_queue=queue)
        result = await handle.result()
        history = await handle.fetch_history()
    expected = "needs_human" if ending.endswith("human") else "ready_for_pr" if ending == "ready_for_pr" else "not_ready"
    assert result["status"] == expected
    assert result["gate"]["ready"] == (expected == "ready_for_pr")
    assert result["digest"] == spec_digest(wt / "demo")
    assert calls == (["apply_change"] if ending == "apply_human" else ["apply_change", "change_review"])
    if expected == "needs_human":
        assert result["questions"] == [question]
    assert git(wt, "status", "--porcelain") == ""
    assert notices[-1].status == expected
    assert len({n.notice_id for n in notices}) == len(notices)
    assert not any(ev.HasField("workflow_task_failed_event_attributes") for ev in history.events)
    await Replayer(workflows=[SpecChangeWorkflow]).replay_workflow(
        WorkflowHistory.from_json(handle.id, history.to_json()))


@pytest.mark.asyncio
async def test_change_commit_cannot_include_another_cr(tmp_path):
    wt = _init_git_worktree(tmp_path / "scope", "demo")
    path = cr(wt)
    (path.parent / "CR-2.md").write_text(path.read_text())
    with pytest.raises(RuntimeError, match="outside"):
        await commit_spec_activity(CommitSpecInput(str(wt), "demo", "apply_change", 1, change="CR-1"))


@workflow.defn(name="SpecRoundWorkflow", sandboxed=False)
class LegacyRound:
    @workflow.run
    async def run(self, params: SpecRoundInput) -> dict:
        wf_id = workflow.info().workflow_id
        state = {
            "workflow_id": wf_id, "project": params.project, "task": params.task,
            "worktree": params.worktree, "brief": params.brief, "requirements": params.requirements,
            "budget": params.budget, "round": 1, "status": "running", "commit": "", "files": [],
            "issues": [], "addressed": [], "findings": [], "open_high_issues": 0,
            "verdict": "", "needs_human": False, "questions": [], "summary": "", "results_dir": "", "node_log": [],
        }
        await emit_notify(workflow_id=wf_id, project=params.project, task=params.task,
                          budget=params.budget, node="draft", round_num=1, phase="start")
        final = await registered_graph(SPEC_ROUND_GRAPH_NAME).compile(checkpointer=InMemorySaver()).ainvoke(
            state, config={"configurable": {"thread_id": wf_id}})
        await emit_notify(workflow_id=wf_id, project=params.project, task=params.task,
                          budget=params.budget, node="workflow", round_num=final["round"], phase="end",
                          status=final["status"], verdict=final["verdict"], detail=final["summary"], summary=final["summary"],
                          facts={"open_high_issues": final["open_high_issues"], "questions": len(final["questions"]),
                                 "commit": final["commit"][:7]})
        return {key: final[key] for key in ("status", "round", "commit", "open_high_issues", "questions", "summary", "results_dir")}

@pytest.mark.asyncio
async def test_pre_level_round_history_replays_without_extra_commit(temporal_env):
    """The version marker preserves the original round completion command sequence."""

    async def draft(state):
        return {"summary": "초안을 작성했습니다.", "needs_human": False}

    async def noop(state):
        return {}

    async def review(state):
        return {"verdict": "pass", "summary": "검토했습니다.", "needs_human": False}

    @activity.defn(name="notify")
    async def notify(notice: NotifyInput) -> dict:
        return {}

    @activity.defn(name="commit_spec")
    async def commit(params: CommitSpecInput) -> dict:
        assert params.level_record is None
        return {"commit": "a" * 40}

    def fresh_graph():
        return build_spec_round_graph(draft_fn=draft, find_issues_fn=noop, revise_fn=noop,
                                      review_fn=review, activity_metadata=TEST_ACTIVITY_METADATA)

    async with Worker(temporal_env.client, task_queue="tq-flow-legacy", workflows=[LegacyRound],
                      activities=[commit, notify], plugins=[LangGraphPlugin(graphs={SPEC_ROUND_GRAPH_NAME: fresh_graph()})]):
        handle = await temporal_env.client.start_workflow("SpecRoundWorkflow", {
            "project": "demo", "task": "core", "worktree": "/unused", "brief": "/unused", "budget": 2,
        }, id="wf-flow-legacy", task_queue="tq-flow-legacy")
        assert (await handle.result())["status"] == "ready"
        history = await handle.fetch_history()
    assert not any(ev.HasField("marker_recorded_event_attributes") for ev in history.events)
    await Replayer(workflows=[SpecRoundWorkflow],
                   plugins=[LangGraphPlugin(graphs={SPEC_ROUND_GRAPH_NAME: fresh_graph()})]).replay_workflow(
        WorkflowHistory.from_json(handle.id, history.to_json()))
