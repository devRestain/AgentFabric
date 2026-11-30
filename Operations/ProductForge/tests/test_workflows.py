"""Workflow, routing, commit integration, macro review, and Replayer determinism tests."""

from __future__ import annotations

import hashlib
import subprocess
import sys
import types
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from temporalio import activity
from temporalio.client import WorkflowHistory
from temporalio.common import RetryPolicy
from temporalio.langgraph import LangGraphPlugin
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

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
        entry = {
            "notice_id": notice.notice_id,
            "workflow_id": notice.workflow_id,
            "project": notice.project,
            "node": notice.node,
            "round": notice.round,
            "phase": notice.phase,
            "status": notice.status,
            "verdict": notice.verdict,
            "attempt": attempt,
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


def _make_local_gate_double(*, ready: bool = True, failures: list[str] | None = None):
    """Minimal local test double for productforge.gate (owned by T8 in parallel)."""
    mod = types.ModuleType("productforge.gate")

    def spec_digest(project_dir: Path) -> str:
        spec_dir = Path(project_dir) / "spec"
        hasher = hashlib.sha256()
        if spec_dir.is_dir():
            for file_path in sorted(p for p in spec_dir.rglob("*") if p.is_file()):
                rel = file_path.relative_to(spec_dir).as_posix()
                hasher.update(rel.encode("utf-8"))
                hasher.update(b"\x00")
                hasher.update(file_path.read_bytes())
                hasher.update(b"\x00")
        return "sha256:" + hasher.hexdigest()

    def check(
        specs_root: Path,
        project: str,
        *,
        open_high_issues: int,
        macro: dict[str, Any] | None,
    ) -> dict[str, Any]:
        reasons = list(failures or [])
        current = spec_digest(Path(specs_root) / project)
        if open_high_issues > 0:
            reasons.append(f"open_high_issues={open_high_issues}")
        if not macro or macro.get("verdict") != "pass":
            reasons.append("macro review did not pass")
        elif macro.get("digest") != current:
            reasons.append("macro review digest mismatch")
        effective_ready = bool(ready) and not reasons
        return {"ready": effective_ready, "failures": reasons}

    mod.spec_digest = spec_digest  # type: ignore[attr-defined]
    mod.check = check  # type: ignore[attr-defined]
    return mod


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
            "summary": "Drafted initial specification.",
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
            "summary": "Found one high-severity gap.",
            "needs_human": False,
        }

    async def revise_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("revise", state["round"]))
        return {
            "files": [f"{state['project']}/spec/core.md"],
            "addressed": ["ISS-1"],
            "open_high_issues": 0,
            "summary": "Added explicit error exit code.",
            "needs_human": False,
        }

    async def review_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("review", state["round"]))
        return {
            "verdict": "pass",
            "findings": [],
            "open_high_issues": 0,
            "summary": "Specification is complete and verifiable.",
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
        "commit": "abc" + "2".zfill(37),
        "open_high_issues": 0,
        "questions": [],
        "summary": "Specification is complete and verifiable.",
        "results_dir": "/tmp/results/wf-pf-ready",
    }
    assert calls == [("draft", 1), ("find_issues", 1), ("revise", 1), ("review", 1)]
    assert commits == [("draft", 1), ("revise", 1)]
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
    temporal_env: WorkflowEnvironment,
) -> None:
    calls: list[tuple[str, int]] = []
    commits: list[tuple[str, int]] = []
    notices: list[dict[str, Any]] = []

    async def draft_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("draft", state["round"]))
        return {
            "files": ["demo/spec/core.md"],
            "summary": "Drafted.",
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
            "summary": f"Issues r{state['round']}.",
            "needs_human": False,
        }

    async def revise_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("revise", state["round"]))
        return {
            "files": ["demo/spec/core.md"],
            "addressed": [f"ISS-{state['round']}"],
            "open_high_issues": 0,
            "summary": f"Revised r{state['round']}.",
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
            "summary": f"Review {verdict} r{state['round']}.",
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
    assert commits == [("draft", 1), ("revise", 1), ("revise", 2)]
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
        return {"files": ["demo/spec/core.md"], "summary": "Drafted.", "needs_human": False}

    async def find_issues_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("find_issues", state["round"]))
        return {
            "issues": [{"id": "ISS-1", "severity": "high", "requirement": "REQ-1", "text": "x", "needs_human": False}],
            "open_high_issues": 1,
            "summary": "Found issue.",
            "needs_human": False,
        }

    async def revise_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("revise", state["round"]))
        return {"files": ["demo/spec/core.md"], "addressed": [], "open_high_issues": 1, "summary": "Tried.", "needs_human": False}

    async def review_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append(("review", state["round"]))
        return {
            "verdict": "fail",
            "findings": [{"severity": "high", "requirement": "REQ-1", "text": "Unresolved"}],
            "open_high_issues": 1,
            "summary": "Still failing.",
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
            "summary": "Draft.",
            "needs_human": nh,
            "questions": [q_obj] if nh else [],
        }

    async def find_issues_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append("find_issues")
        nh = trigger_node == "find_issues"
        return {
            "issues": [],
            "open_high_issues": 0,
            "summary": "Issues.",
            "needs_human": nh,
            "questions": [q_obj] if nh else [],
        }

    async def revise_fn(state: SpecRoundState) -> dict[str, Any]:
        calls.append("revise")
        nh = trigger_node == "revise"
        return {
            "files": [],
            "addressed": [],
            "summary": "Revise.",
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
            "summary": "Review.",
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
            "summary": "Added REQ-2.",
            "needs_human": False,
        }

    async def find_issues_fn(state: SpecRoundState) -> dict[str, Any]:
        return {"issues": [], "open_high_issues": 0, "summary": "No issues.", "needs_human": False}

    async def revise_fn(state: SpecRoundState) -> dict[str, Any]:
        # Intentionally makes no edits -> commit_spec must skip creating an empty commit.
        return {"files": [], "addressed": [], "open_high_issues": 0, "summary": "No changes needed.", "needs_human": False}

    async def review_fn(state: SpecRoundState) -> dict[str, Any]:
        return {"verdict": "pass", "findings": [], "open_high_issues": 0, "summary": "Clean.", "needs_human": False}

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
    # Exactly 2 commits: initial + draft r1 (revise r1 skipped because nothing changed).
    assert log_lines == ["spec(demo): draft r1", "init"]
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
            "summary": "Needs decision.",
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
    gate_double = _make_local_gate_double(ready=True)
    monkeypatch.setitem(sys.modules, "productforge.gate", gate_double)
    expected_digest = gate_double.spec_digest(wt / "demo")

    notices: list[dict[str, Any]] = []

    @activity.defn(name="macro_review")
    async def mock_macro_pass(params: MacroReviewActivityInput) -> dict[str, Any]:
        return {
            "summary": "Integrated spec is consistent and ready.",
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
    assert [n["notice_id"] for n in notices] == [
        "wf-pf-macro-pass:macro_review:1:start",
        "wf-pf-macro-pass:macro_review:1:end",
        "wf-pf-macro-pass:workflow:1:end",
    ]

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
    assert "open_high_issues=2" in fail_res["gate"]["failures"]
    assert fail_res["ready_for_pr"] is False

    # Verify macro verdict=="fail" sets ready_for_pr=False.
    @activity.defn(name="macro_review")
    async def mock_macro_fail(params: MacroReviewActivityInput) -> dict[str, Any]:
        return {
            "summary": "Contradiction found between REQ-1 and REQ-2.",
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
        return {"files": ["demo/spec/core.md"], "summary": "Drafted.", "needs_human": False}

    async def find_issues_fn(state: SpecRoundState) -> dict[str, Any]:
        return {"issues": [], "open_high_issues": 0, "summary": "None.", "needs_human": False}

    async def revise_fn(state: SpecRoundState) -> dict[str, Any]:
        return {"files": [], "addressed": [], "open_high_issues": 0, "summary": "Same.", "needs_human": False}

    async def review_fn(state: SpecRoundState) -> dict[str, Any]:
        return {"verdict": "pass", "findings": [], "open_high_issues": 0, "summary": "Ok.", "needs_human": False}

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

