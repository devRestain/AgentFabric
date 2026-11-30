"""Workflow, routing, commit integration, macro review, and Replayer determinism tests."""

from __future__ import annotations

import subprocess
from datetime import timedelta
from pathlib import Path
from string import Template
from typing import Any

import pytest
import pytest_asyncio
from temporalio import activity
from temporalio.client import WorkflowHistory
from temporalio.common import RetryPolicy
from temporalio.langgraph import LangGraphPlugin
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

import productforge.gate as gate
from productforge.activities import (
    commit_spec_activity,
    compute_spec_snapshot_activity,
    run_readiness_gate_activity,
)
from productforge.graph import NODE_ACTIVITY_METADATA, build_spec_round_graph
from productforge.models import (
    SPEC_ROUND_GRAPH_NAME,
    CommitSpecInput,
    MacroReviewActivityInput,
    NotifyInput,
    SpecMacroReviewInput,
    SpecRoundInput,
    SpecRoundState,
)
from productforge.notice_templates import load_templates, render
from productforge.workflows import SpecMacroReviewWorkflow, SpecRoundWorkflow

TEST_ACTIVITY_METADATA: dict[str, Any] = {
    "execute_in": "activity",
    "start_to_close_timeout": timedelta(seconds=30),
    "heartbeat_timeout": timedelta(seconds=15),
    "retry_policy": RetryPolicy(maximum_attempts=3),
}


def _make_mock_notify(records: list[dict[str, Any]], *, fail_once_notice_id: str | None = None):
    failed: set[str] = set()

    @activity.defn(name="notify")
    async def mock_notify(notice: NotifyInput) -> dict[str, Any]:
        attempt = activity.info().attempt
        template_data = load_templates()
        templates = template_data["templates"]
        event = f"{notice.node}.{notice.phase}"
        assert f"{event}.{notice.status}" in templates or event in templates
        text = render(notice)
        chosen = templates.get(f"{event}.{notice.status}", templates.get(event))
        facts = notice.facts
        assert facts["round"] == notice.round
        assert type(facts["elapsed_min"]) is int and facts["elapsed_min"] >= 0
        assert facts["budget"] == (1 if notice.node in ("macro_review", "readiness_gate") or notice.status in ("ready_for_pr", "not_ready") else 2)
        values = {
            **facts,
            "project": notice.project, "task": notice.task, "round": notice.round,
            "status": template_data["labels"]["status"].get(notice.status, notice.status),
            "verdict": template_data["labels"]["verdict"].get(notice.verdict, notice.verdict),
            "workflow_id": notice.workflow_id,
            "summary": notice.summary,
            "level_label": template_data["labels"].get("level", {}).get(str(facts.get("level")), ""),
        }
        minutes = facts["elapsed_min"]
        forms = template_data["elapsed"]
        values["elapsed"] = (
            forms["under_minute"] if minutes == 0
            else Template(forms["minutes"]).substitute(minutes=minutes) if minutes < 60
            else Template(forms["hours"]).substitute(hours=minutes // 60, minutes=minutes % 60)
        )
        if notice.node != "workflow":
            nodes = (
                ["macro_review", "readiness_gate"]
                if notice.node in ("macro_review", "readiness_gate")
                else (["draft", "find_issues", "revise", "review"] if notice.round == 1 else ["find_issues", "revise", "review"])
            )
            assert (facts["step"], facts["steps"]) == (nodes.index(notice.node) + 1, len(nodes))
            done = facts["step"] - (notice.phase == "start")
            values["bar"] = template_data["progress"]["done"] * done + template_data["progress"]["todo"] * (facts["steps"] - done)
        expected = "\n".join(
            Template(line).substitute(values)
            for line in chosen.splitlines()
            if notice.summary or "summary" not in Template(line).get_identifiers()
        )
        assert text == expected  # also proves no fallback was selected
        assert f'{values["elapsed"]} 경과' in text
        assert notice.project in text and notice.task in text
        assert "workflow:" not in text and "status:" not in text
        if notice.summary:
            assert notice.phase == "end" and notice.summary in text
        entry = {
            "notice_id": notice.notice_id,
            "workflow_id": notice.workflow_id,
            "project": notice.project,
            "task": notice.task,
            "facts": notice.facts,
            "node": notice.node,
            "round": notice.round,
            "phase": notice.phase,
            "status": notice.status,
            "verdict": notice.verdict,
            "attempt": attempt,
            "text": text,
            "summary": notice.summary,
            "level_label": template_data["labels"].get("level", {}).get(str(facts.get("level")), ""),
            "detail": notice.detail,
        }
        records.append(entry)
        if fail_once_notice_id == notice.notice_id and notice.notice_id not in failed:
            failed.add(notice.notice_id)
            raise RuntimeError("Simulated crash right after outbox write")
        return entry

    return mock_notify


def _make_mock_commit(commits: list[tuple[str, int]], sha_prefix: str = "abc"):
    counter = {"n": 0}

    @activity.defn(name="commit_spec")
    async def mock_commit(params: CommitSpecInput) -> dict[str, Any]:
        commits.append((params.node, params.round))
        counter["n"] += 1
        return {
            "committed": True,
            "commit": f"{sha_prefix}{counter['n']:037d}",
            "files": [f"{params.project}/spec/core.md"],
        }

    return mock_commit


def _init_git_worktree(path: Path, project: str) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(path), "init", "-b", project], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Test"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "t@e.invalid"], check=True, capture_output=True)
    spec_file = path / project / "spec" / "core.md"
    spec_file.parent.mkdir(parents=True)
    spec_file.write_text("## REQ-1: Core\n- AC-1-1: Works\n  - Verify: `true`\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "--", f"{project}/spec/core.md"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "commit", "-m", "init"], check=True, capture_output=True)
    return path


@pytest_asyncio.fixture(scope="module")
async def temporal_env():
    async with await WorkflowEnvironment.start_time_skipping() as env:
        yield env


def test_spec_round_graph_uses_temporal_metadata_and_no_langgraph_retry_policy() -> None:
    g = build_spec_round_graph()
    assert NODE_ACTIVITY_METADATA["heartbeat_timeout"] == timedelta(seconds=35)
    assert isinstance(NODE_ACTIVITY_METADATA["retry_policy"], RetryPolicy)
    for node_name in ("draft", "find_issues", "revise", "review"):
        spec = g.nodes[node_name]
        assert spec.retry_policy is None
        assert spec.metadata is not None
        assert spec.metadata["execute_in"] == "activity"
        assert spec.metadata["heartbeat_timeout"] == timedelta(seconds=35)
        assert isinstance(spec.metadata["retry_policy"], RetryPolicy)
    for wf_node in ("commit_draft", "commit_revise", "next_round", "finalize"):
        assert g.nodes[wf_node].metadata == {"execute_in": "workflow"}


@pytest.mark.asyncio
async def test_spec_round_pass_first_round_ready(temporal_env: WorkflowEnvironment) -> None:
    calls: list[tuple[str, int]] = []
    commits: list[tuple[str, int]] = []
    notices: list[dict[str, Any]] = []

    async def draft_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("draft", state["round"]))
        return {
            "files": [f"{state['project']}/spec/core.md"],
            "summary": "명세 초안을 작성했습니다.",
            "needs_human": False,
            "questions": [],
            "results_dir": f"/tmp/results/{state['workflow_id']}",
        }

    async def find_issues_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("find_issues", state["round"]))
        return {
            "issues": [
                {
                    "id": "ISS-1",
                    "severity": "high",
                    "requirement": "REQ-1",
                    "text": "Missing error exit code",
                    "needs_human": False,
                }
            ],
            "open_high_issues": 1,
            "summary": "중요한 누락을 하나 찾았습니다.",
            "needs_human": False,
        }

    async def revise_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("revise", state["round"]))
        return {
            "files": [f"{state['project']}/spec/core.md"],
            "addressed": ["ISS-1"],
            "open_high_issues": 0,
            "summary": "오류 종료 동작을 보완했습니다.",
            "needs_human": False,
        }

    async def review_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("review", state["round"]))
        return {
            "verdict": "pass",
            "findings": [],
            "open_high_issues": 0,
            "summary": "명세가 완전하며 검증 가능합니다.",
            "needs_human": False,
        }

    g = build_spec_round_graph(
        draft_fn=draft_fn,
        find_issues_fn=find_issues_fn,
        revise_fn=revise_fn,
        review_fn=review_fn,
        activity_metadata=TEST_ACTIVITY_METADATA,
    )
    async with Worker(
        temporal_env.client,
        task_queue="tq-pf-ready",
        workflows=[SpecRoundWorkflow],
        activities=[_make_mock_notify(notices), _make_mock_commit(commits)],
        plugins=[LangGraphPlugin(graphs={SPEC_ROUND_GRAPH_NAME: g})],
    ):
        result = await temporal_env.client.execute_workflow(
            SpecRoundWorkflow.run,
            SpecRoundInput(
                project="demo",
                task="core",
                worktree="/tmp/wt-demo",
                brief="/tmp/brief.md",
                requirements=["REQ-1"],
                budget=2,
            ),
            id="wf-pf-ready",
            task_queue="tq-pf-ready",
        )

    assert result == {
        "status": "ready",
        "round": 1,
        "commit": "abc" + "3".zfill(37),
        "open_high_issues": 0,
        "questions": [],
        "summary": "명세가 완전하며 검증 가능합니다.",
        "results_dir": "/tmp/results/wf-pf-ready",
    }
    assert calls == [("draft", 1), ("find_issues", 1), ("revise", 1), ("review", 1)]
    assert commits == [("draft", 1), ("revise", 1), ("level_2", 1)]
    assert [n["notice_id"] for n in notices] == [
        "wf-pf-ready:draft:1:start",
        "wf-pf-ready:draft:1:end",
        "wf-pf-ready:find_issues:1:start",
        "wf-pf-ready:find_issues:1:end",
        "wf-pf-ready:revise:1:start",
        "wf-pf-ready:revise:1:end",
        "wf-pf-ready:review:1:start",
        "wf-pf-ready:review:1:end",
        "wf-pf-ready:workflow:1:end",
    ]


@pytest.mark.asyncio
async def test_spec_round_fail_loop_pass_and_replayer_determinism(
    temporal_env: WorkflowEnvironment, tmp_path: Path,
) -> None:
    calls: list[tuple[str, int]] = []
    commits: list[tuple[str, int]] = []
    notices: list[dict[str, Any]] = []

    async def draft_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("draft", state["round"]))
        return {
            "files": ["demo/spec/core.md"],
            "summary": "초안을 작성했습니다.",
            "needs_human": False,
            "results_dir": "/tmp/results/wf-pf-loop",
        }

    async def find_issues_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("find_issues", state["round"]))
        return {
            "issues": [
                {
                    "id": f"ISS-{state['round']}",
                    "severity": "high",
                    "requirement": "REQ-1",
                    "text": "Gap",
                    "needs_human": False,
                }
            ],
            "open_high_issues": 1,
            "summary": "검증 방법이 빠진 문제를 찾았습니다.",
            "needs_human": False,
        }

    async def revise_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("revise", state["round"]))
        return {
            "files": ["demo/spec/core.md"],
            "addressed": [f"ISS-{state['round']}"],
            "open_high_issues": 0,
            "summary": "지적된 문제를 보완했습니다.",
            "needs_human": False,
        }

    async def review_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("review", state["round"]))
        verdict = "fail" if state["round"] == 1 else "pass"
        findings = (
            [{"severity": "high", "requirement": "REQ-1", "text": "Still ambiguous"}]
            if verdict == "fail"
            else []
        )
        return {
            "verdict": verdict,
            "findings": findings,
            "open_high_issues": len(findings),
            "summary": "검토를 통과했습니다." if verdict == "pass" else "아직 모호한 부분이 있어 보완이 필요합니다.",
            "needs_human": False,
        }

    g = build_spec_round_graph(
        draft_fn=draft_fn,
        find_issues_fn=find_issues_fn,
        revise_fn=revise_fn,
        review_fn=review_fn,
        activity_metadata=TEST_ACTIVITY_METADATA,
    )
    async with Worker(
        temporal_env.client,
        task_queue="tq-pf-loop",
        workflows=[SpecRoundWorkflow],
        activities=[_make_mock_notify(notices), _make_mock_commit(commits)],
        plugins=[LangGraphPlugin(graphs={SPEC_ROUND_GRAPH_NAME: g})],
    ):
        handle = await temporal_env.client.start_workflow(
            SpecRoundWorkflow.run,
            SpecRoundInput(
                project="demo",
                task="core",
                worktree="/tmp/wt-demo",
                brief="/tmp/brief.md",
                requirements=["REQ-1"],
                budget=2,
            ),
            id="wf-pf-loop",
            task_queue="tq-pf-loop",
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert result["status"] == "ready"
    assert result["round"] == 2
    assert result["open_high_issues"] == 0
    assert calls == [
        ("draft", 1),
        ("find_issues", 1),
        ("revise", 1),
        ("review", 1),
        ("find_issues", 2),
        ("revise", 2),
        ("review", 2),
    ]
    assert commits == [("draft", 1), ("revise", 1), ("revise", 2), ("level_2", 2)]
    assert [n["notice_id"] for n in notices] == [
        "wf-pf-loop:draft:1:start",
        "wf-pf-loop:draft:1:end",
        "wf-pf-loop:find_issues:1:start",
        "wf-pf-loop:find_issues:1:end",
        "wf-pf-loop:revise:1:start",
        "wf-pf-loop:revise:1:end",
        "wf-pf-loop:review:1:start",
        "wf-pf-loop:review:1:end",
        "wf-pf-loop:find_issues:2:start",
        "wf-pf-loop:find_issues:2:end",
        "wf-pf-loop:revise:2:start",
        "wf-pf-loop:revise:2:end",
        "wf-pf-loop:review:2:start",
        "wf-pf-loop:review:2:end",
        "wf-pf-loop:workflow:2:end",
    ]

    expected_positions = [(1, step, 4) for step in range(1, 5) for _ in range(2)]
    expected_positions += [(2, step, 3) for step in range(1, 4) for _ in range(2)]
    assert [(n["facts"]["round"], n["facts"]["step"], n["facts"]["steps"]) for n in notices[:-1]] == expected_positions
    assert all(n["facts"]["budget"] == 2 for n in notices)
    assert notices[-1]["facts"]["round"] == 2
    assert all(n["summary"] for n in notices if n["phase"] == "end")
    assert notices[3]["detail"] == "issues=1 high=1"
    (tmp_path / "two-round-notices.txt").write_text(
        "\n\n".join(n["notice_id"] + "\n" + n["text"] for n in notices) + "\n", encoding="utf-8"
    )

    # Round-trip recorded history JSON and replay with a fresh LangGraphPlugin.
    assert not any(
        ev.HasField("workflow_task_failed_event_attributes") for ev in history.events
    )
    history_json = history.to_json()
    reloaded = WorkflowHistory.from_json("wf-pf-loop", history_json)
    replay_graph = build_spec_round_graph(
        draft_fn=draft_fn,
        find_issues_fn=find_issues_fn,
        revise_fn=revise_fn,
        review_fn=review_fn,
        activity_metadata=TEST_ACTIVITY_METADATA,
    )
    replayer = Replayer(
        workflows=[SpecRoundWorkflow],
        plugins=[LangGraphPlugin(graphs={SPEC_ROUND_GRAPH_NAME: replay_graph})],
    )
    await replayer.replay_workflow(reloaded)


@pytest.mark.asyncio
async def test_spec_round_budget_exhausted(temporal_env: WorkflowEnvironment) -> None:
    calls: list[tuple[str, int]] = []
    commits: list[tuple[str, int]] = []
    notices: list[dict[str, Any]] = []

    async def draft_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("draft", state["round"]))
        return {"files": ["demo/spec/core.md"], "summary": "초안을 작성했습니다.", "needs_human": False}

    async def find_issues_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("find_issues", state["round"]))
        return {
            "issues": [{"id": "ISS-1", "severity": "high", "requirement": "REQ-1", "text": "x", "needs_human": False}],
            "open_high_issues": 1,
            "summary": "문제를 찾았습니다.",
            "needs_human": False,
        }

    async def revise_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("revise", state["round"]))
        return {"files": ["demo/spec/core.md"], "addressed": [], "open_high_issues": 1, "summary": "명세를 보완했습니다.", "needs_human": False}

    async def review_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("review", state["round"]))
        return {
            "verdict": "fail",
            "findings": [{"severity": "high", "requirement": "REQ-1", "text": "Unresolved"}],
            "open_high_issues": 1,
            "summary": "아직 보완이 필요합니다.",
            "needs_human": False,
        }

    g = build_spec_round_graph(
        draft_fn=draft_fn,
        find_issues_fn=find_issues_fn,
        revise_fn=revise_fn,
        review_fn=review_fn,
        activity_metadata=TEST_ACTIVITY_METADATA,
    )
    async with Worker(
        temporal_env.client,
        task_queue="tq-pf-budget",
        workflows=[SpecRoundWorkflow],
        activities=[_make_mock_notify(notices), _make_mock_commit(commits)],
        plugins=[LangGraphPlugin(graphs={SPEC_ROUND_GRAPH_NAME: g})],
    ):
        result = await temporal_env.client.execute_workflow(
            SpecRoundWorkflow.run,
            SpecRoundInput(
                project="demo",
                task="core",
                worktree="/tmp/wt-demo",
                brief="/tmp/brief.md",
                requirements=["REQ-1"],
                budget=2,
            ),
            id="wf-pf-budget",
            task_queue="tq-pf-budget",
        )

    assert result["status"] == "budget_exhausted"
    assert result["round"] == 2
    assert result["open_high_issues"] == 1
    assert calls == [
        ("draft", 1),
        ("find_issues", 1),
        ("revise", 1),
        ("review", 1),
        ("find_issues", 2),
        ("revise", 2),
        ("review", 2),
    ]
    assert notices[-1]["notice_id"] == "wf-pf-budget:workflow:2:end"
    assert notices[-1]["status"] == "budget_exhausted"
    assert notices[-1]["task"] == "core"
    assert notices[-1]["facts"] == {"open_high_issues": 1, "questions": 0, "commit": result["commit"][:7],
                                     "round": 2, "budget": 2, "level": 2, "elapsed_min": notices[-1]["facts"]["elapsed_min"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("trigger_node", ["draft", "find_issues", "revise", "review"])
async def test_spec_round_needs_human_from_any_node(
    temporal_env: WorkflowEnvironment, trigger_node: str
) -> None:
    calls: list[str] = []
    commits: list[tuple[str, int]] = []
    notices: list[dict[str, Any]] = []

    q_obj = {
        "requirement": "REQ-1",
        "text": f"Human choice needed at {trigger_node}",
        "blocking": True,
        "raised_by": trigger_node,
    }

    async def draft_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append("draft")
        nh = trigger_node == "draft"
        return {
            "files": [],
            "summary": "초안을 작성했습니다.",
            "needs_human": nh,
            "questions": [q_obj] if nh else [],
        }

    async def find_issues_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append("find_issues")
        nh = trigger_node == "find_issues"
        return {
            "issues": [],
            "open_high_issues": 0,
            "summary": "문제를 확인했습니다.",
            "needs_human": nh,
            "questions": [q_obj] if nh else [],
        }

    async def revise_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append("revise")
        nh = trigger_node == "revise"
        return {
            "files": [],
            "addressed": [],
            "summary": "명세를 보완했습니다.",
            "needs_human": nh,
            "questions": [q_obj] if nh else [],
        }

    async def review_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append("review")
        nh = trigger_node == "review"
        return {
            "verdict": "fail",
            "findings": [],
            "open_high_issues": 0,
            "summary": "검토를 마쳤습니다.",
            "needs_human": nh,
            "questions": [q_obj] if nh else [],
        }

    g = build_spec_round_graph(
        draft_fn=draft_fn,
        find_issues_fn=find_issues_fn,
        revise_fn=revise_fn,
        review_fn=review_fn,
        activity_metadata=TEST_ACTIVITY_METADATA,
    )
    wf_id = f"wf-pf-human-{trigger_node}"
    tq = f"tq-pf-human-{trigger_node}"
    async with Worker(
        temporal_env.client,
        task_queue=tq,
        workflows=[SpecRoundWorkflow],
        activities=[_make_mock_notify(notices), _make_mock_commit(commits)],
        plugins=[LangGraphPlugin(graphs={SPEC_ROUND_GRAPH_NAME: g})],
    ):
        result = await temporal_env.client.execute_workflow(
            SpecRoundWorkflow.run,
            SpecRoundInput(
                project="demo",
                task="core",
                worktree="/tmp/wt-demo",
                brief="/tmp/brief.md",
                requirements=["REQ-1"],
                budget=2,
            ),
            id=wf_id,
            task_queue=tq,
        )

    order = ["draft", "find_issues", "revise", "review"]
    assert result["status"] == "needs_human"
    assert result["questions"] == [q_obj]
    assert calls == order[: order.index(trigger_node) + 1]
    assert notices[-2]["notice_id"] == f"{wf_id}:{trigger_node}:1:end"
    assert notices[-1]["notice_id"] == f"{wf_id}:workflow:1:end"
    assert notices[-1]["status"] == "needs_human"
    assert notices[-1]["facts"]["questions"] == 1


@pytest.mark.asyncio
async def test_spec_round_real_commit_activity_and_skip_on_unchanged_revise(
    temporal_env: WorkflowEnvironment, tmp_path: Path
) -> None:
    wt = _init_git_worktree(tmp_path / "specs-wt", "demo")
    notices: list[dict[str, Any]] = []

    async def draft_fn(state: SpecRoundState) -> dict[str, Any]:
        spec_file = Path(state["worktree"]) / "demo" / "spec" / "added.md"
        spec_file.write_text("## REQ-2: Added\n- AC-2-1: Ok\n  - Verify: `true`\n", encoding="utf-8")
        return {
            "files": ["demo/spec/added.md"],
            "summary": "요구사항을 추가했습니다.",
            "needs_human": False,
        }

    async def find_issues_fn(state: SpecRoundState) -> dict[str, Any]:
        return {"issues": [], "open_high_issues": 0, "summary": "문제가 없습니다.", "needs_human": False}

    async def revise_fn(state: SpecRoundState) -> dict[str, Any]:
        # Intentionally makes no edits -> commit_spec must skip creating an empty commit.
        return {"files": [], "addressed": [], "open_high_issues": 0, "summary": "추가 수정이 필요하지 않습니다.", "needs_human": False}

    async def review_fn(state: SpecRoundState) -> dict[str, Any]:
        return {"verdict": "pass", "findings": [], "open_high_issues": 0, "summary": "검토를 통과했습니다.", "needs_human": False}

    g = build_spec_round_graph(
        draft_fn=draft_fn,
        find_issues_fn=find_issues_fn,
        revise_fn=revise_fn,
        review_fn=review_fn,
        activity_metadata=TEST_ACTIVITY_METADATA,
    )
    async with Worker(
        temporal_env.client,
        task_queue="tq-pf-real-commit",
        workflows=[SpecRoundWorkflow],
        activities=[_make_mock_notify(notices), commit_spec_activity],
        plugins=[LangGraphPlugin(graphs={SPEC_ROUND_GRAPH_NAME: g})],
    ):
        result = await temporal_env.client.execute_workflow(
            SpecRoundWorkflow.run,
            SpecRoundInput(
                project="demo",
                task="added",
                worktree=str(wt),
                brief="/tmp/brief.md",
                requirements=["REQ-2"],
                budget=2,
            ),
            id="wf-pf-real-commit",
            task_queue="tq-pf-real-commit",
        )

    assert result["status"] == "ready"
    log_lines = subprocess.run(
        ["git", "-C", str(wt), "log", "--pretty=%s"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip().splitlines()
    # Initial + draft + level record (unchanged revise is skipped).
    assert log_lines == ["spec(demo): level_2 r1", "spec(demo): draft r1", "init"]
    head_sha = subprocess.run(
        ["git", "-C", str(wt), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert result["commit"] == head_sha


@pytest.mark.asyncio
async def test_notify_retry_preserves_stable_notice_id(
    temporal_env: WorkflowEnvironment,
) -> None:
    notices: list[dict[str, Any]] = []
    commits: list[tuple[str, int]] = []

    async def draft_fn(state: SpecRoundState) -> dict[str, Any]:
        return {
            "files": [],
            "summary": "사용자 결정이 필요합니다.",
            "needs_human": True,
            "questions": [
                {"requirement": "REQ-1", "text": "Which mode?", "blocking": True, "raised_by": "spec_writer"}
            ],
        }

    async def noop(state: SpecRoundState) -> dict[str, Any]:
        return {}

    wf_id = "wf-pf-notify-retry"
    target = f"{wf_id}:draft:1:end"
    g = build_spec_round_graph(
        draft_fn=draft_fn,
        find_issues_fn=noop,
        revise_fn=noop,
        review_fn=noop,
        activity_metadata=TEST_ACTIVITY_METADATA,
    )
    async with Worker(
        temporal_env.client,
        task_queue="tq-pf-notify-retry",
        workflows=[SpecRoundWorkflow],
        activities=[
            _make_mock_notify(notices, fail_once_notice_id=target),
            _make_mock_commit(commits),
        ],
        plugins=[LangGraphPlugin(graphs={SPEC_ROUND_GRAPH_NAME: g})],
    ):
        result = await temporal_env.client.execute_workflow(
            SpecRoundWorkflow.run,
            SpecRoundInput(
                project="demo",
                task="core",
                worktree="/tmp/wt",
                brief="/tmp/brief.md",
                budget=2,
            ),
            id=wf_id,
            task_queue="tq-pf-notify-retry",
        )

    assert result["status"] == "needs_human"
    dups = [n for n in notices if n["notice_id"] == target]
    assert [d["attempt"] for d in dups] == [1, 2]
    assert list(dict.fromkeys(n["notice_id"] for n in notices)) == [
        f"{wf_id}:draft:1:start",
        f"{wf_id}:draft:1:end",
        f"{wf_id}:workflow:1:end",
    ]


@pytest.mark.asyncio
async def test_macro_review_workflow_pass_gate_fail_and_replay(
    temporal_env: WorkflowEnvironment,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wt = _init_git_worktree(tmp_path / "integration-wt", "demo")
    expected_digest = gate.spec_digest(wt / "demo")

    notices: list[dict[str, Any]] = []

    @activity.defn(name="macro_review")
    async def mock_macro_pass(params: MacroReviewActivityInput) -> dict[str, Any]:
        return {
            "summary": "전체 명세에 모순이 없으며 승인 요청이 가능합니다.",
            "verdict": "pass",
            "digest": params.digest,
            "findings": [],
        }

    async with Worker(
        temporal_env.client,
        task_queue="tq-pf-macro-pass",
        workflows=[SpecMacroReviewWorkflow],
        activities=[
            _make_mock_notify(notices),
            compute_spec_snapshot_activity,
            mock_macro_pass,
            run_readiness_gate_activity,
        ],
    ):
        handle = await temporal_env.client.start_workflow(
            SpecMacroReviewWorkflow.run,
            SpecMacroReviewInput(project="demo", worktree=str(wt), open_high_issues=0),
            id="wf-pf-macro-pass",
            task_queue="tq-pf-macro-pass",
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert result["verdict"] == "pass"
    assert result["digest"] == expected_digest
    assert len(result["commit"]) == 40
    assert result["findings"] == []
    assert result["gate"] == {"ready": True, "failures": []}
    assert result["ready_for_pr"] is True
    assert all(n["task"] == "" for n in notices)
    assert notices[1]["facts"] == {"findings": 0, "round": 1, "budget": 1, "step": 1, "steps": 2,
                                  "elapsed_min": notices[1]["facts"]["elapsed_min"]}
    assert notices[-1]["facts"] == {"digest": expected_digest[7:19], "gate_failures": 0, "round": 1, "budget": 1,
                                   "elapsed_min": notices[-1]["facts"]["elapsed_min"]}
    assert [n["notice_id"] for n in notices] == [
        "wf-pf-macro-pass:macro_review:1:start",
        "wf-pf-macro-pass:macro_review:1:end",
        "wf-pf-macro-pass:readiness_gate:1:start",
        "wf-pf-macro-pass:readiness_gate:1:end",
        "wf-pf-macro-pass:workflow:1:end",
    ]

    (tmp_path / "macro-notices.txt").write_text(
        "\n\n".join(n["notice_id"] + "\n" + n["text"] for n in notices) + "\n", encoding="utf-8"
    )

    # Replay SpecMacroReviewWorkflow history via Replayer.
    replayer = Replayer(workflows=[SpecMacroReviewWorkflow])
    await replayer.replay_workflow(WorkflowHistory.from_json("wf-pf-macro-pass", history.to_json()))
    assert not any(
        ev.HasField("workflow_task_failed_event_attributes") for ev in history.events
    )

    # Now verify open_high_issues > 0 fails readiness gate -> ready_for_pr is False.
    notices_fail: list[dict[str, Any]] = []
    async with Worker(
        temporal_env.client,
        task_queue="tq-pf-macro-fail",
        workflows=[SpecMacroReviewWorkflow],
        activities=[
            _make_mock_notify(notices_fail),
            compute_spec_snapshot_activity,
            mock_macro_pass,
            run_readiness_gate_activity,
        ],
    ):
        fail_res = await temporal_env.client.execute_workflow(
            "SpecMacroReviewWorkflow",
            {"project": "demo", "worktree": str(wt), "open_high_issues": 2},
            id="wf-pf-macro-fail",
            task_queue="tq-pf-macro-fail",
        )

    assert fail_res["verdict"] == "pass"
    assert fail_res["gate"]["ready"] is False
    assert "2 open high-severity issue(s)" in fail_res["gate"]["failures"]
    assert fail_res["ready_for_pr"] is False
    assert notices_fail[-1]["facts"]["gate_failures"] == len(fail_res["gate"]["failures"])

    # Verify macro verdict=="fail" sets ready_for_pr=False.
    @activity.defn(name="macro_review")
    async def mock_macro_fail(params: MacroReviewActivityInput) -> dict[str, Any]:
        return {
            "summary": "요구사항 사이에 모순이 있습니다.",
            "verdict": "fail",
            "digest": params.digest,
            "findings": [
                {"severity": "high", "requirement": "REQ-1", "text": "Contradicts REQ-2"}
            ],
        }

    async with Worker(
        temporal_env.client,
        task_queue="tq-pf-macro-verdict-fail",
        workflows=[SpecMacroReviewWorkflow],
        activities=[
            _make_mock_notify([]),
            compute_spec_snapshot_activity,
            mock_macro_fail,
            run_readiness_gate_activity,
        ],
    ):
        vf_res = await temporal_env.client.execute_workflow(
            SpecMacroReviewWorkflow.run,
            SpecMacroReviewInput(project="demo", worktree=str(wt), open_high_issues=0),
            id="wf-pf-macro-verdict-fail",
            task_queue="tq-pf-macro-verdict-fail",
        )

    assert vf_res["verdict"] == "fail"
    assert vf_res["ready_for_pr"] is False
    assert vf_res["gate"]["ready"] is False


@pytest.mark.asyncio
async def test_spec_round_accepts_raw_dict_input_and_create_worker_validates(
    temporal_env: WorkflowEnvironment,
) -> None:
    from productforge.worker import create_worker

    # Ensure production create_worker validates cleanly without importing gate at startup.
    prod_worker = create_worker(temporal_env.client, task_queue="tq-pf-worker-init")
    assert prod_worker is not None

    notices: list[dict[str, Any]] = []
    commits: list[tuple[str, int]] = []

    async def draft_fn(state: SpecRoundState) -> dict[str, Any]:
        return {"files": ["demo/spec/core.md"], "summary": "초안을 작성했습니다.", "needs_human": False}

    async def find_issues_fn(state: SpecRoundState) -> dict[str, Any]:
        return {"issues": [], "open_high_issues": 0, "summary": "문제가 없습니다.", "needs_human": False}

    async def revise_fn(state: SpecRoundState) -> dict[str, Any]:
        return {"files": [], "addressed": [], "open_high_issues": 0, "summary": "추가 수정이 필요하지 않습니다.", "needs_human": False}

    async def review_fn(state: SpecRoundState) -> dict[str, Any]:
        return {"verdict": "pass", "findings": [], "open_high_issues": 0, "summary": "검토를 통과했습니다.", "needs_human": False}

    g = build_spec_round_graph(
        draft_fn=draft_fn,
        find_issues_fn=find_issues_fn,
        revise_fn=revise_fn,
        review_fn=review_fn,
        activity_metadata=TEST_ACTIVITY_METADATA,
    )
    async with Worker(
        temporal_env.client,
        task_queue="tq-pf-raw-dict",
        workflows=[SpecRoundWorkflow],
        activities=[_make_mock_notify(notices), _make_mock_commit(commits)],
        plugins=[LangGraphPlugin(graphs={SPEC_ROUND_GRAPH_NAME: g})],
    ):
        # Invoke with raw JSON dict (budget omitted -> defaults to 2), mirroring temporal CLI --input.
        result = await temporal_env.client.execute_workflow(
            "SpecRoundWorkflow",
            {
                "project": "demo",
                "task": "core",
                "worktree": "/tmp/wt",
                "brief": "/tmp/brief.md",
                "requirements": ["REQ-1"],
            },
            id="wf-pf-raw-dict",
            task_queue="tq-pf-raw-dict",
        )

    assert result["status"] == "ready"
    assert result["round"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("elapsed_seconds,expected", [(0, 0), (59, 0), (60, 1), (179, 2)])
async def test_notice_elapsed_minutes_use_temporal_clock(monkeypatch, elapsed_seconds, expected):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from productforge import graph as graph_module

    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(graph_module.workflow, "now", lambda: start + timedelta(seconds=elapsed_seconds))
    monkeypatch.setattr(graph_module.workflow, "info", lambda: SimpleNamespace(start_time=start))
    captured = []

    async def execute(name, notice, **kwargs):
        captured.append(notice)

    monkeypatch.setattr(graph_module.workflow, "execute_activity", execute)
    await graph_module.emit_notify(
        workflow_id="test", node="review", round_num=2, budget=3, phase="end",
    )
    assert captured[0].facts == {"round": 2, "budget": 3, "step": 3, "steps": 3, "elapsed_min": expected}
