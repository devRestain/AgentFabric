"""Time-skipping Temporal workflow, concurrency, notice, reconcile, and Replayer tests for `build_segment`."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import types
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

import productforge
import pytest_asyncio
from temporalio import activity
from temporalio.client import WorkflowFailureError, WorkflowHistory
from temporalio.common import RetryPolicy
from temporalio.langgraph import LangGraphPlugin
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from productforge.build_activities import run_prepare, run_worker_task
from productforge.build_graph import (
    CHECKS_ACTIVITY_METADATA,
    PREPARE_ACTIVITY_METADATA,
    build_build_segment_graph,
    dependency_task_ids,
)
from productforge.config import results_dir
from productforge.models import (
    BUILD_SEGMENT_GRAPH_NAME,
    BuildSegmentInput,
    BuildSegmentState,
    EvalInput,
    EvalReviewInput,
    NotifyInput,
    RunTaskReviewInput,
    RunWorkerTaskInput,
)
from productforge.notice_templates import is_muted, load_templates, render
from productforge.worker import create_worker
from productforge.workflows import BuildSegmentWorkflow

TEST_ACTIVITY_METADATA: dict[str, Any] = {
    "execute_in": "activity",
    "start_to_close_timeout": timedelta(seconds=30),
    "heartbeat_timeout": timedelta(seconds=15),
    "retry_policy": RetryPolicy(maximum_attempts=3),
}

TEST_PREPARE_METADATA: dict[str, Any] = {
    "execute_in": "activity",
    "start_to_close_timeout": timedelta(seconds=30),
    "retry_policy": PREPARE_ACTIVITY_METADATA["retry_policy"],
}

TEST_CHECKS_METADATA: dict[str, Any] = {
    "execute_in": "activity",
    "start_to_close_timeout": timedelta(seconds=30),
    "retry_policy": RetryPolicy(maximum_attempts=3),
}

SPEC_SHA = "1" * 40
BASE_SHA = "a" * 40
HEAD_SHA = "b" * 40
REQ_SECTIONS = {
    "REQ-1": "## REQ-1: Core engine\nWhitespace means ASCII space and tab.\n",
    "REQ-2": "## REQ-2: CLI\nPreserve empty arguments.\n",
}


def _stub_ready_tasks(plan: dict[str, Any], done: set[str], running: set[str]) -> list[str]:
    """Contract-faithful test double for `productforge.plan.ready_tasks` (T14)."""
    max_p = int(plan.get("max_parallel", 1))
    slots = max(0, max_p - len(running))
    out: list[str] = []
    for task in plan["tasks"]:
        tid = str(task["id"])
        if tid in done or tid in running:
            continue
        if all(dep in done for dep in task.get("depends_on", [])):
            out.append(tid)
            if len(out) >= slots:
                break
    return out


def _install_t14_doubles(monkeypatch: pytest.MonkeyPatch) -> None:
    """Install in-test doubles for T14 `productforge.plan` and `productforge.acceptance`."""

    class PlanError(ValueError):
        pass

    plan_mod = types.ModuleType("productforge.plan")
    plan_mod.PlanError = PlanError  # type: ignore[attr-defined]

    def validate_plan(raw: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(raw, dict) or not raw.get("tasks"):
            raise PlanError("tasks must be non-empty")
        spec = str(raw.get("spec") or "")
        if not spec.startswith("Specs@") or len(spec.removeprefix("Specs@")) != 40:
            raise PlanError("invalid spec reference")
        out = dict(raw)
        out.setdefault("path", [])
        return out

    def spec_sha(plan: dict[str, Any]) -> str:
        return str(plan["spec"]).removeprefix("Specs@")

    plan_mod.validate_plan = validate_plan  # type: ignore[attr-defined]
    plan_mod.spec_sha = spec_sha  # type: ignore[attr-defined]
    plan_mod.ready_tasks = _stub_ready_tasks  # type: ignore[attr-defined]

    acc_mod = types.ModuleType("productforge.acceptance")

    def load_spec_files(specs_repo: Path, sha: str, project: str) -> list[tuple[str, bytes]]:
        return [(f"{project}/spec/core.md", b"## REQ-1: Core\n- AC-1-1: Ok\n  - Verify: `true`\n")]

    def parse_acceptance(files: list[tuple[str, bytes]]) -> dict[str, dict[str, Any]]:
        return {
            "AC-1-1": {
                "id": "AC-1-1",
                "req": "REQ-1",
                "text": "Core command succeeds",
                "verify": "`pytest -k core` passes",
                "command": "pytest -k core",
                "expected": "passes",
            },
            "AC-2-1": {
                "id": "AC-2-1",
                "req": "REQ-2",
                "text": "CLI integrates core",
                "verify": "`pytest -k cli` passes",
                "command": "pytest -k cli",
                "expected": "passes",
            },
        }

    def cited(plan: dict[str, Any], criteria: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        res: dict[str, dict[str, Any]] = {}
        for task in plan["tasks"]:
            for ac_id in task.get("ac", []):
                if ac_id not in criteria:
                    raise KeyError(f"Missing AC: {ac_id}")
                res[ac_id] = criteria[ac_id]
        return res

    acc_mod.load_spec_files = load_spec_files  # type: ignore[attr-defined]
    acc_mod.parse_acceptance = parse_acceptance  # type: ignore[attr-defined]
    acc_mod.cited = cited  # type: ignore[attr-defined]
    acc_mod.requirement_sections = lambda files, req_ids: {  # type: ignore[attr-defined]
        req: REQ_SECTIONS[req] for req in dict.fromkeys(req_ids)
    }

    monkeypatch.setitem(sys.modules, "productforge.plan", plan_mod)
    monkeypatch.setitem(sys.modules, "productforge.acceptance", acc_mod)
    # `import productforge.plan as x` reads the package attribute first, so patch it too;
    # otherwise an earlier import of the real module silently bypasses these doubles.
    monkeypatch.setattr(productforge, "plan", plan_mod, raising=False)
    monkeypatch.setattr(productforge, "acceptance", acc_mod, raising=False)


def _sample_target(base: str = "/tmp/pf-test") -> dict[str, Any]:
    return {
        "kind": "external",
        "repo": f"{base}/repo",
        "integration_worktree": f"{base}/wt/pf/demo",
        "integration_branch": "pf/demo",
        "task_branch_prefix": "wt/pf/demo/",
        "worktree_root": f"{base}/wt",
    }


def _two_task_plan(*, depends: bool = True, max_parallel: int = 2) -> dict[str, Any]:
    return {
        "spec": f"Specs@{SPEC_SHA}",
        "project": "demo",
        "change_level": "detail",
        "segment": 1,
        "max_parallel": max_parallel,
        "path": ["bin"],
        "check": "pytest",
        "tasks": [
            {
                "id": "T1",
                "goal": "Implement core engine",
                "req": ["REQ-1"],
                "ac": ["AC-1-1"],
                "scope": ["src/core/"],
                "executor": "build_complex",
                "depends_on": [],
                "check": "pytest tests/test_core.py",
            },
            {
                "id": "T2",
                "goal": "Wire CLI to core engine",
                "req": ["REQ-2"],
                "ac": ["AC-2-1"],
                "scope": ["src/cli/"],
                "executor": "build_standard",
                "depends_on": ["T1"] if depends else [],
                "check": "pytest tests/test_cli.py",
            },
        ],
    }


def _one_task_no_spec_change_plan() -> dict[str, Any]:
    return {
        "spec": f"Specs@{SPEC_SHA}",
        "project": "demo",
        "change_level": "none",
        "segment": 1,
        "max_parallel": 1,
        "path": [],
        "tasks": [
            {
                "id": "T1",
                "goal": "Fix edge case bug",
                "req": ["REQ-1"],
                "ac": ["AC-1-1"],
                "scope": ["src/core/bug.py"],
                "executor": "build_light",
                "depends_on": [],
                "check": "pytest tests/test_bug.py",
            }
        ],
    }


def _make_mock_prepare(criteria_map: dict[str, dict[str, Any]] | None = None):
    default_criteria = criteria_map or {
        "AC-1-1": {
            "id": "AC-1-1",
            "req": "REQ-1",
            "text": "Core engine works",
            "verify": "`pytest tests/test_core.py` passes",
            "command": "pytest tests/test_core.py",
            "expected": "passes",
        },
        "AC-2-1": {
            "id": "AC-2-1",
            "req": "REQ-2",
            "text": "CLI integrates core",
            "verify": "`pytest tests/test_cli.py` passes",
            "command": "pytest tests/test_cli.py",
            "expected": "passes",
        },
    }

    async def prepare_fn(state: BuildSegmentState) -> dict[str, Any]:
        plan = dict(state["plan"])
        order: list[str] = []
        criteria: dict[str, dict[str, Any]] = {}
        for task in plan["tasks"]:
            for ac_id in task["ac"]:
                if ac_id not in criteria:
                    criteria[ac_id] = default_criteria[ac_id]
                    order.append(ac_id)
        return {
            "plan": plan,
            "segment": int(plan["segment"]),
            "spec_sha": SPEC_SHA,
            "requirement_sections": {
                req: REQ_SECTIONS[req] for task in plan["tasks"] for req in task["req"]
            },
            "criteria": criteria,
            "criteria_order": order,
            "base_commit": BASE_SHA,
            "integration_head": BASE_SHA,
            "total_steps": 6 if len(plan["tasks"]) > 1 else 5,
        }

    return prepare_fn


def _make_mock_notify(records: list[dict[str, Any]]):
    @activity.defn(name="notify")
    async def mock_notify(notice: NotifyInput) -> dict[str, Any]:
        templates = load_templates()["templates"]
        event = f"{notice.node}.{notice.phase}"
        assert f"{event}.{notice.status}" in templates or event in templates
        muted = is_muted(notice)
        text = render(notice)
        # Prove no fallback to default template happened.
        assert not text.startswith("📌 "), f"Unexpected fallback for {notice.notice_id}: {text}"
        entry = {
            "notice_id": notice.notice_id,
            "node": notice.node,
            "task": notice.task,
            "round": notice.round,
            "phase": notice.phase,
            "status": notice.status,
            "verdict": notice.verdict,
            "muted": muted,
            "facts": dict(notice.facts),
            "summary": notice.summary,
            "text": text,
        }
        records.append(entry)
        return entry

    return mock_notify


@activity.defn(name="run_eval_review")
async def _passing_eval_review(params: EvalReviewInput) -> dict[str, Any]:
    return {
        "summary": "모든 인수 기준을 증빙으로 확인했습니다.",
        "judgments": [
            {"ac": item["ac"], "status": "met", "reason": "Recorded evidence confirms the expected result."}
            for item in params.pending
        ],
        "needs_spec": False,
        "questions": [],
    }


@pytest_asyncio.fixture(scope="module")
async def temporal_env():
    async with await WorkflowEnvironment.start_time_skipping() as env:
        yield env


def test_build_segment_graph_uses_temporal_metadata_and_no_langgraph_retry_policy() -> None:
    g = build_build_segment_graph()
    assert g.nodes["prepare"].retry_policy is None
    assert g.nodes["prepare"].metadata["execute_in"] == "activity"
    assert g.nodes["checks"].retry_policy is None
    assert g.nodes["checks"].metadata["execute_in"] == "activity"
    for act_node in ("integrate", "macro_review"):
        spec = g.nodes[act_node]
        assert spec.retry_policy is None
        assert spec.metadata["execute_in"] == "activity"
        assert spec.metadata["heartbeat_timeout"] == timedelta(seconds=35)
        assert isinstance(spec.metadata["retry_policy"], RetryPolicy)
    for wf_node in ("run_workers", "review", "eval", "route"):
        assert g.nodes[wf_node].metadata == {"execute_in": "workflow"}


@pytest.mark.asyncio
async def test_two_tasks_dependency_order_notices_and_replay_determinism(
    temporal_env: WorkflowEnvironment,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_t14_doubles(monkeypatch)
    events: list[str] = []
    notices: list[dict[str, Any]] = []
    eval_review_calls: list[EvalReviewInput] = []

    @activity.defn(name="run_worker_task")
    async def mock_worker(params: RunWorkerTaskInput) -> dict[str, Any]:
        tid = params.task["id"]
        assert params.dependency_branches == ([] if tid == "T1" else ["wt/pf/demo/t1"])
        assert params.requirement_sections == {req: REQ_SECTIONS[req] for req in params.task["req"]}
        events.append(f"worker_start:{tid}")
        await asyncio.sleep(0.01)
        events.append(f"worker_end:{tid}")
        return {
            "task_id": tid,
            "executor": params.task["executor"],
            "branch": f"wt/pf/demo/{tid.lower()}",
            "worktree": f"/tmp/pf-test/wt/wt/pf/demo/{tid.lower()}",
            "base_commit": params.base_commit,
            "start_commit": params.base_commit if tid == "T1" else "e" * 40,
            "branch_head": f"{'c' if tid == 'T1' else 'd'}" * 40,
            "commits": [f"{'c' if tid == 'T1' else 'd'}" * 40],
            "claimed_commits": [f"{'c' if tid == 'T1' else 'd'}" * 40],
            "commit_violations": [],
            "changed_paths": [f"src/{'core' if tid == 'T1' else 'cli'}/mod.py"],
            "scope_violations": [],
            "checks": [{"command": params.task["check"], "exit_code": 0}],
            "needs_spec": False,
            "questions": [],
            "summary": "핵심 엔진 구현을 마쳤습니다." if tid == "T1" else "명령줄 연결 구현을 마쳤습니다.",
            "result_path": f"/tmp/results/worker-{tid}_r1.json",
        }

    async def mock_integrate(state: BuildSegmentState) -> dict[str, Any]:
        events.append("integrate")
        return {
            "integrate_ok": True,
            "integrate_summary": "",
            "integrate_conflicts": 0,
            "integration_head": HEAD_SHA,
            "merged_tasks": [
                {"task_id": "T1", "conflict": False, "resolved": True, "commit": HEAD_SHA},
                {"task_id": "T2", "conflict": False, "resolved": True, "commit": HEAD_SHA},
            ],
        }

    async def mock_checks(state: BuildSegmentState) -> dict[str, Any]:
        events.append("checks")
        return {
            "checks": [
                {"scope": "T1", "command": "pytest tests/test_core.py", "exit_code": 0, "stdout_tail": "ok", "stderr_tail": "", "timed_out": False},
                {"scope": "T2", "command": "pytest tests/test_cli.py", "exit_code": 0, "stdout_tail": "ok", "stderr_tail": "", "timed_out": False},
                {"scope": "plan", "command": "pytest", "exit_code": 0, "stdout_tail": "ok", "stderr_tail": "", "timed_out": False},
            ],
            "checks_passed": True,
        }

    @activity.defn(name="run_task_review")
    async def mock_task_review(params: RunTaskReviewInput) -> dict[str, Any]:
        tid = params.task["id"]
        assert params.base_commit == (BASE_SHA if tid == "T1" else "e" * 40)
        assert params.requirement_sections == {req: REQ_SECTIONS[req] for req in params.task["req"]}
        events.append(f"review:{tid}")
        return {
            "task_id": tid,
            "verdict": "pass",
            "findings": [],
            "needs_spec": False,
            "questions": [],
            "summary": "핵심 엔진 변경이 기준에 맞습니다." if tid == "T1" else "명령줄 연결 변경이 기준에 맞습니다.",
            "result_path": f"/tmp/results/task_review-{tid}_r1.json",
        }

    async def mock_macro_review(state: BuildSegmentState) -> dict[str, Any]:
        assert state["requirement_sections"] == REQ_SECTIONS
        events.append("macro_review")
        return {
            "macro_review": {
                "verdict": "pass",
                "findings": [],
                "needs_spec": False,
                "questions": [],
                "summary": "통합된 전체 구현에 결함이 없습니다.",
            },
            "summary": "통합된 전체 구현에 결함이 없습니다.",
        }

    @activity.defn(name="evaluate_acceptance")
    async def mock_eval(params: EvalInput) -> dict[str, Any]:
        events.append("eval")
        return {
            "results": [
                {
                    "ac": c["id"],
                    "status": "pending_review",
                    "command": c["command"],
                    "exit_code": 0,
                    "stdout_tail": "passed",
                    "stderr_tail": "",
                    "evidence_file": f"/tmp/ev/{c['id']}.json",
                }
                for c in params.criteria
            ],
            "summary_counts": {"pending_review": len(params.criteria)},
        }

    @activity.defn(name="run_eval_review")
    async def mock_eval_review(params: EvalReviewInput) -> dict[str, Any]:
        eval_review_calls.append(params)
        events.append("eval_review")
        assert params.requirement_sections == REQ_SECTIONS
        assert list(params.criteria) == ["AC-1-1", "AC-2-1"]
        assert all(item["evidence_file"] for item in params.pending)
        return await _passing_eval_review(params)

    g = build_build_segment_graph(
        prepare_fn=_make_mock_prepare(),
        integrate_fn=mock_integrate,
        checks_fn=mock_checks,
        macro_review_fn=mock_macro_review,
        activity_metadata=TEST_ACTIVITY_METADATA,
        prepare_metadata=TEST_PREPARE_METADATA,
        checks_metadata=TEST_CHECKS_METADATA,
    )
    async with Worker(
        temporal_env.client,
        task_queue="tq-build-2task",
        workflows=[BuildSegmentWorkflow],
        activities=[
            _make_mock_notify(notices),
            mock_worker,
            mock_task_review,
            mock_eval,
            mock_eval_review,
        ],
        plugins=[LangGraphPlugin(graphs={BUILD_SEGMENT_GRAPH_NAME: g})],
    ):
        handle = await temporal_env.client.start_workflow(
            BuildSegmentWorkflow.run,
            BuildSegmentInput(
                project="demo",
                plan=_two_task_plan(depends=True, max_parallel=2),
                specs_repo="/tmp/specs",
                target=_sample_target(),
            ),
            id="pf-demo-build-s1",
            task_queue="tq-build-2task",
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert result["status"] == "pass"
    assert result["segment"] == 1
    assert result["integration_head"] == HEAD_SHA
    assert result["acceptance"] == {"AC-1-1": "met", "AC-2-1": "met"}
    assert result["findings"] == []
    assert result["questions"] == []
    assert len(eval_review_calls) == 1
    assert [item["ac"] for item in eval_review_calls[0].pending] == ["AC-1-1", "AC-2-1"]

    # Dependency order strictly honored: T1 ended before T2 started.
    assert events == [
        "worker_start:T1",
        "worker_end:T1",
        "worker_start:T2",
        "worker_end:T2",
        "integrate",
        "checks",
        "review:T1",
        "review:T2",
        "macro_review",
        "eval",
        "eval_review",
    ]

    # Verify exact ordered notice IDs, muted starts, and progress steps.
    assert [n["notice_id"] for n in notices] == [
        "pf-demo-build-s1:worker-T1:1:start",
        "pf-demo-build-s1:worker-T1:1:end",
        "pf-demo-build-s1:worker-T2:1:start",
        "pf-demo-build-s1:worker-T2:1:end",
        "pf-demo-build-s1:integrate:1:start",
        "pf-demo-build-s1:integrate:1:end",
        "pf-demo-build-s1:checks:1:start",
        "pf-demo-build-s1:checks:1:end",
        "pf-demo-build-s1:task_review-T1:1:start",
        "pf-demo-build-s1:task_review-T1:1:end",
        "pf-demo-build-s1:task_review-T2:1:start",
        "pf-demo-build-s1:task_review-T2:1:end",
        "pf-demo-build-s1:build_macro_review:1:start",
        "pf-demo-build-s1:build_macro_review:1:end",
        "pf-demo-build-s1:eval:1:start",
        "pf-demo-build-s1:eval:1:end",
        "pf-demo-build-s1:workflow:1:end",
    ]
    assert all(n["muted"] for n in notices if n["phase"] == "start")
    assert all(not n["muted"] for n in notices if n["phase"] == "end")
    sent_notices = [n for n in notices if not n["muted"]]
    assert len(sent_notices) == 9
    assert sent_notices[0]["facts"]["tasks_done"] == 1
    assert sent_notices[1]["facts"]["tasks_done"] == 2
    assert all(n["facts"]["steps"] == 6 for n in sent_notices[:-1])

    # Replay determinism verification via Temporal Replayer.
    assert not any(
        ev.HasField("workflow_task_failed_event_attributes") for ev in history.events
    )
    replay_graph = build_build_segment_graph(
        prepare_fn=_make_mock_prepare(),
        integrate_fn=mock_integrate,
        checks_fn=mock_checks,
        macro_review_fn=mock_macro_review,
        activity_metadata=TEST_ACTIVITY_METADATA,
        prepare_metadata=TEST_PREPARE_METADATA,
        checks_metadata=TEST_CHECKS_METADATA,
    )
    replayer = Replayer(
        workflows=[BuildSegmentWorkflow],
        plugins=[LangGraphPlugin(graphs={BUILD_SEGMENT_GRAPH_NAME: replay_graph})],
    )
    await replayer.replay_workflow(WorkflowHistory.from_json("pf-demo-build-s1", history.to_json()))


@pytest.mark.asyncio
async def test_max_parallel_concurrency_and_dependency_gating_with_replay(
    temporal_env: WorkflowEnvironment,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_t14_doubles(monkeypatch)
    in_flight = 0
    max_in_flight = 0
    started_order: list[str] = []
    finished: set[str] = set()
    t3_started_after_t1 = False
    both_parallel_started = asyncio.Event()

    plan = {
        "spec": f"Specs@{SPEC_SHA}",
        "project": "demo",
        "change_level": "detail",
        "segment": 1,
        "max_parallel": 2,
        "path": [],
        "tasks": [
            {"id": "T1", "goal": "G1", "req": ["REQ-1"], "ac": ["AC-1-1"], "scope": ["a/"], "executor": "build_complex", "depends_on": [], "check": "true"},
            {"id": "T2", "goal": "G2", "req": ["REQ-2"], "ac": ["AC-2-1"], "scope": ["b/"], "executor": "build_complex", "depends_on": [], "check": "true"},
            {"id": "T3", "goal": "G3", "req": ["REQ-1"], "ac": ["AC-1-1"], "scope": ["c/"], "executor": "build_light", "depends_on": ["T1"], "check": "true"},
            {"id": "T4", "goal": "G4", "req": ["REQ-2"], "ac": ["AC-2-1"], "scope": ["d/"], "executor": "build_light", "depends_on": ["T3"], "check": "true"},
        ],
    }

    @activity.defn(name="run_worker_task")
    async def mock_worker(params: RunWorkerTaskInput) -> dict[str, Any]:
        nonlocal in_flight, max_in_flight, t3_started_after_t1
        tid = params.task["id"]
        expected_dependencies = {
            "T1": [], "T2": [], "T3": ["wt/pf/demo/t1"],
            "T4": ["wt/pf/demo/t1", "wt/pf/demo/t3"],
        }
        assert params.dependency_branches == expected_dependencies[tid]
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        started_order.append(tid)
        if tid == "T3":
            t3_started_after_t1 = "T1" in finished
        if tid in ("T1", "T2"):
            if "T1" in started_order and "T2" in started_order:
                both_parallel_started.set()
            await asyncio.wait_for(both_parallel_started.wait(), timeout=5.0)
        else:
            await asyncio.sleep(0.01)
        in_flight -= 1
        finished.add(tid)
        return {
            "task_id": tid,
            "executor": params.task["executor"],
            "branch": f"wt/pf/demo/{tid.lower()}",
            "worktree": f"/tmp/pf-test/wt/{tid.lower()}",
            "base_commit": params.base_commit,
            "branch_head": HEAD_SHA,
            "commits": [HEAD_SHA],
            "claimed_commits": [HEAD_SHA],
            "commit_violations": [],
            "changed_paths": [],
            "scope_violations": [],
            "checks": [{"command": "true", "exit_code": 0}],
            "needs_spec": False,
            "questions": [],
            "summary": "작업 구현을 완료했습니다.",
            "result_path": f"/tmp/results/worker-{tid}_r1.json",
        }

    async def mock_integrate(state: BuildSegmentState) -> dict[str, Any]:
        return {"integrate_ok": True, "integrate_summary": "", "integrate_conflicts": 0, "integration_head": HEAD_SHA, "merged_tasks": []}

    async def mock_checks(state: BuildSegmentState) -> dict[str, Any]:
        return {
            "checks": [{"scope": t["id"], "command": "true", "exit_code": 0, "stdout_tail": "", "stderr_tail": "", "timed_out": False} for t in state["plan"]["tasks"]],
            "checks_passed": True,
        }

    @activity.defn(name="run_task_review")
    async def mock_task_review(params: RunTaskReviewInput) -> dict[str, Any]:
        return {"task_id": params.task["id"], "verdict": "pass", "findings": [], "needs_spec": False, "questions": [], "summary": "검토를 통과했습니다."}

    async def mock_macro_review(state: BuildSegmentState) -> dict[str, Any]:
        return {"macro_review": {"verdict": "pass", "findings": [], "needs_spec": False, "questions": [], "summary": "전체 검토를 통과했습니다."}, "summary": "전체 검토를 통과했습니다."}

    @activity.defn(name="evaluate_acceptance")
    async def mock_eval(params: EvalInput) -> dict[str, Any]:
        return {"results": [{"ac": c["id"], "status": "pending_review", "command": c["command"], "exit_code": 0, "stdout_tail": "", "stderr_tail": "", "evidence_file": None} for c in params.criteria], "summary_counts": {"pending_review": len(params.criteria)}}

    notices: list[dict[str, Any]] = []
    g = build_build_segment_graph(
        prepare_fn=_make_mock_prepare(),
        integrate_fn=mock_integrate,
        checks_fn=mock_checks,
        macro_review_fn=mock_macro_review,
        activity_metadata=TEST_ACTIVITY_METADATA,
        prepare_metadata=TEST_PREPARE_METADATA,
        checks_metadata=TEST_CHECKS_METADATA,
    )
    async with Worker(
        temporal_env.client,
        task_queue="tq-build-parallel",
        workflows=[BuildSegmentWorkflow],
        activities=[_make_mock_notify(notices), mock_worker, mock_task_review, mock_eval, _passing_eval_review],
        plugins=[LangGraphPlugin(graphs={BUILD_SEGMENT_GRAPH_NAME: g})],
    ):
        handle = await temporal_env.client.start_workflow(
            BuildSegmentWorkflow.run,
            BuildSegmentInput(project="demo", plan=plan, specs_repo="/tmp/specs", target=_sample_target()),
            id="pf-demo-build-parallel",
            task_queue="tq-build-parallel",
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert result["status"] == "pass"
    # T1 and T2 ran concurrently, capped strictly at max_parallel=2.
    assert max_in_flight == 2
    assert set(started_order[:2]) == {"T1", "T2"}
    assert t3_started_after_t1 is True

    # Replay concurrent history deterministically.
    replay_graph = build_build_segment_graph(
        prepare_fn=_make_mock_prepare(),
        integrate_fn=mock_integrate,
        checks_fn=mock_checks,
        macro_review_fn=mock_macro_review,
        activity_metadata=TEST_ACTIVITY_METADATA,
        prepare_metadata=TEST_PREPARE_METADATA,
        checks_metadata=TEST_CHECKS_METADATA,
    )
    replayer = Replayer(
        workflows=[BuildSegmentWorkflow],
        plugins=[LangGraphPlugin(graphs={BUILD_SEGMENT_GRAPH_NAME: replay_graph})],
    )
    await replayer.replay_workflow(WorkflowHistory.from_json("pf-demo-build-parallel", history.to_json()))


@pytest.mark.asyncio
async def test_single_task_no_spec_change_skips_macro_review(
    temporal_env: WorkflowEnvironment,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_t14_doubles(monkeypatch)
    macro_called = False
    notices: list[dict[str, Any]] = []

    @activity.defn(name="run_worker_task")
    async def mock_worker(params: RunWorkerTaskInput) -> dict[str, Any]:
        return {
            "task_id": "T1",
            "executor": params.task["executor"],
            "branch": "wt/pf/demo/t1",
            "worktree": "/tmp/pf-test/wt/t1",
            "base_commit": params.base_commit,
            "branch_head": HEAD_SHA,
            "commits": [HEAD_SHA],
            "claimed_commits": [HEAD_SHA],
            "commit_violations": [],
            "changed_paths": ["src/core/bug.py"],
            "scope_violations": [],
            "checks": [{"command": params.task["check"], "exit_code": 0}],
            "needs_spec": False,
            "questions": [],
            "summary": "버그 수정을 마쳤습니다.",
        }

    async def mock_integrate(state: BuildSegmentState) -> dict[str, Any]:
        return {"integrate_ok": True, "integrate_summary": "", "integrate_conflicts": 0, "integration_head": HEAD_SHA, "merged_tasks": []}

    async def mock_checks(state: BuildSegmentState) -> dict[str, Any]:
        return {
            "checks": [{"scope": "T1", "command": "pytest tests/test_bug.py", "exit_code": 0, "stdout_tail": "ok", "stderr_tail": "", "timed_out": False}],
            "checks_passed": True,
        }

    @activity.defn(name="run_task_review")
    async def mock_task_review(params: RunTaskReviewInput) -> dict[str, Any]:
        return {"task_id": "T1", "verdict": "pass", "findings": [], "needs_spec": False, "questions": [], "summary": "단일 작업 변경을 승인했습니다."}

    async def mock_macro_review(state: BuildSegmentState) -> dict[str, Any]:
        nonlocal macro_called
        macro_called = True
        return {}

    @activity.defn(name="evaluate_acceptance")
    async def mock_eval(params: EvalInput) -> dict[str, Any]:
        return {"results": [{"ac": "AC-1-1", "status": "pending_review", "command": "pytest", "exit_code": 0, "stdout_tail": "", "stderr_tail": "", "evidence_file": None}], "summary_counts": {"pending_review": 1}}

    g = build_build_segment_graph(
        prepare_fn=_make_mock_prepare(),
        integrate_fn=mock_integrate,
        checks_fn=mock_checks,
        macro_review_fn=mock_macro_review,
        activity_metadata=TEST_ACTIVITY_METADATA,
        prepare_metadata=TEST_PREPARE_METADATA,
        checks_metadata=TEST_CHECKS_METADATA,
    )
    async with Worker(
        temporal_env.client,
        task_queue="tq-build-no-spec-change",
        workflows=[BuildSegmentWorkflow],
        activities=[_make_mock_notify(notices), mock_worker, mock_task_review, mock_eval, _passing_eval_review],
        plugins=[LangGraphPlugin(graphs={BUILD_SEGMENT_GRAPH_NAME: g})],
    ):
        result = await temporal_env.client.execute_workflow(
            BuildSegmentWorkflow.run,
            BuildSegmentInput(project="demo", plan=_one_task_no_spec_change_plan(), specs_repo="/tmp/specs", target=_sample_target()),
            id="pf-demo-build-no-spec-change",
            task_queue="tq-build-no-spec-change",
        )

    assert result["status"] == "pass"
    assert macro_called is False
    assert all(n["node"] != "build_macro_review" for n in notices)
    stage_steps = [(n["node"], n["facts"]["step"], n["facts"]["steps"]) for n in notices if n["phase"] == "end" and n["node"] != "workflow"]
    assert stage_steps == [
        ("worker", 1, 5),
        ("integrate", 2, 5),
        ("checks", 3, 5),
        ("task_review", 4, 5),
        ("eval", 5, 5),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("resolved", [True, False])
async def test_integrate_conflict_resolved_and_unresolved_routing(
    temporal_env: WorkflowEnvironment,
    monkeypatch: pytest.MonkeyPatch,
    resolved: bool,
) -> None:
    _install_t14_doubles(monkeypatch)
    downstream_ran: list[str] = []
    notices: list[dict[str, Any]] = []

    @activity.defn(name="run_worker_task")
    async def mock_worker(params: RunWorkerTaskInput) -> dict[str, Any]:
        tid = params.task["id"]
        return {
            "task_id": tid,
            "executor": params.task["executor"],
            "branch": f"wt/pf/demo/{tid.lower()}",
            "worktree": f"/tmp/wt/{tid.lower()}",
            "base_commit": params.base_commit,
            "branch_head": HEAD_SHA,
            "commits": [HEAD_SHA],
            "claimed_commits": [HEAD_SHA],
            "commit_violations": [],
            "changed_paths": [],
            "scope_violations": [],
            "checks": [{"command": "true", "exit_code": 0}],
            "needs_spec": False,
            "questions": [],
            "summary": "작업 구현을 마쳤습니다.",
        }

    async def mock_integrate(state: BuildSegmentState) -> dict[str, Any]:
        if resolved:
            return {
                "integrate_ok": True,
                "integrate_summary": "병합 충돌을 해결하고 통합을 완료했습니다.",
                "integrate_conflicts": 1,
                "integration_head": HEAD_SHA,
                "merged_tasks": [{"task_id": "T1", "conflict": False}, {"task_id": "T2", "conflict": True}],
                "summary": "병합 충돌을 해결하고 통합을 완료했습니다.",
            }
        return {
            "integrate_ok": False,
            "integrate_summary": "충돌을 자동으로 해결할 수 없어 병합을 취소했습니다.",
            "integrate_conflicts": 1,
            "integration_head": BASE_SHA,
            "merged_tasks": [{"task_id": "T1", "conflict": False}],
            "findings": [{"severity": "high", "requirement": "REQ-2", "text": "Unresolved conflict in src/app.py"}],
            "summary": "충돌을 자동으로 해결할 수 없어 병합을 취소했습니다.",
        }

    async def mock_checks(state: BuildSegmentState) -> dict[str, Any]:
        downstream_ran.append("checks")
        return {
            "checks": [{"scope": t["id"], "command": "true", "exit_code": 0, "stdout_tail": "", "stderr_tail": "", "timed_out": False} for t in state["plan"]["tasks"]],
            "checks_passed": True,
        }

    @activity.defn(name="run_task_review")
    async def mock_task_review(params: RunTaskReviewInput) -> dict[str, Any]:
        downstream_ran.append(f"review:{params.task['id']}")
        return {"task_id": params.task["id"], "verdict": "pass", "findings": [], "needs_spec": False, "questions": [], "summary": "검토를 통과했습니다."}

    async def mock_macro_review(state: BuildSegmentState) -> dict[str, Any]:
        downstream_ran.append("macro_review")
        return {"macro_review": {"verdict": "pass", "findings": [], "needs_spec": False, "questions": [], "summary": "전체 검토를 통과했습니다."}, "summary": "전체 검토를 통과했습니다."}

    @activity.defn(name="evaluate_acceptance")
    async def mock_eval(params: EvalInput) -> dict[str, Any]:
        downstream_ran.append("eval")
        return {"results": [{"ac": c["id"], "status": "pending_review", "command": c["command"], "exit_code": 0, "stdout_tail": "", "stderr_tail": "", "evidence_file": None} for c in params.criteria], "summary_counts": {"pending_review": len(params.criteria)}}

    tq = f"tq-build-conflict-{resolved}"
    g = build_build_segment_graph(
        prepare_fn=_make_mock_prepare(),
        integrate_fn=mock_integrate,
        checks_fn=mock_checks,
        macro_review_fn=mock_macro_review,
        activity_metadata=TEST_ACTIVITY_METADATA,
        prepare_metadata=TEST_PREPARE_METADATA,
        checks_metadata=TEST_CHECKS_METADATA,
    )
    async with Worker(
        temporal_env.client,
        task_queue=tq,
        workflows=[BuildSegmentWorkflow],
        activities=[_make_mock_notify(notices), mock_worker, mock_task_review, mock_eval, _passing_eval_review],
        plugins=[LangGraphPlugin(graphs={BUILD_SEGMENT_GRAPH_NAME: g})],
    ):
        result = await temporal_env.client.execute_workflow(
            BuildSegmentWorkflow.run,
            BuildSegmentInput(project="demo", plan=_two_task_plan(depends=False), specs_repo="/tmp/specs", target=_sample_target()),
            id=f"pf-demo-conflict-{resolved}",
            task_queue=tq,
        )

    int_end = next(n for n in notices if n["node"] == "integrate" and n["phase"] == "end")
    assert int_end["facts"]["conflicts"] == 1
    if resolved:
        assert result["status"] == "pass"
        assert int_end["verdict"] == "pass"
        assert downstream_ran == ["checks", "review:T1", "review:T2", "macro_review", "eval"]
    else:
        assert result["status"] == "remaining_work"
        assert int_end["verdict"] == "fail"
        assert downstream_ran == []
        assert len(result["findings"]) == 1


@pytest.mark.asyncio
async def test_check_failure_routes_remaining_work(
    temporal_env: WorkflowEnvironment,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_t14_doubles(monkeypatch)
    notices: list[dict[str, Any]] = []

    @activity.defn(name="run_worker_task")
    async def mock_worker(params: RunWorkerTaskInput) -> dict[str, Any]:
        return {
            "task_id": "T1",
            "executor": params.task["executor"],
            "branch": "wt/pf/demo/t1",
            "worktree": "/tmp/wt/t1",
            "base_commit": params.base_commit,
            "branch_head": HEAD_SHA,
            "commits": [HEAD_SHA],
            "claimed_commits": [HEAD_SHA],
            "commit_violations": [],
            "changed_paths": ["src/core/bug.py"],
            "scope_violations": [],
            "checks": [{"command": "pytest", "exit_code": 0}],
            "needs_spec": False,
            "questions": [],
            "summary": "작업을 마쳤습니다.",
        }

    async def mock_integrate(state: BuildSegmentState) -> dict[str, Any]:
        return {"integrate_ok": True, "integrate_summary": "", "integrate_conflicts": 0, "integration_head": HEAD_SHA, "merged_tasks": []}

    async def mock_checks(state: BuildSegmentState) -> dict[str, Any]:
        return {
            "checks": [{"scope": "T1", "command": "pytest tests/test_bug.py", "exit_code": 1, "stdout_tail": "1 failed", "stderr_tail": "", "timed_out": False}],
            "checks_passed": False,
        }

    @activity.defn(name="run_task_review")
    async def mock_task_review(params: RunTaskReviewInput) -> dict[str, Any]:
        return {"task_id": "T1", "verdict": "pass", "findings": [], "needs_spec": False, "questions": [], "summary": "검토를 마쳤습니다."}

    @activity.defn(name="evaluate_acceptance")
    async def mock_eval(params: EvalInput) -> dict[str, Any]:
        return {"results": [{"ac": "AC-1-1", "status": "pending_review", "command": "pytest", "exit_code": 0, "stdout_tail": "", "stderr_tail": "", "evidence_file": None}], "summary_counts": {"pending_review": 1}}

    g = build_build_segment_graph(
        prepare_fn=_make_mock_prepare(),
        integrate_fn=mock_integrate,
        checks_fn=mock_checks,
        macro_review_fn=lambda s: {},
        activity_metadata=TEST_ACTIVITY_METADATA,
        prepare_metadata=TEST_PREPARE_METADATA,
        checks_metadata=TEST_CHECKS_METADATA,
    )
    async with Worker(
        temporal_env.client,
        task_queue="tq-build-chk-fail",
        workflows=[BuildSegmentWorkflow],
        activities=[_make_mock_notify(notices), mock_worker, mock_task_review, mock_eval, _passing_eval_review],
        plugins=[LangGraphPlugin(graphs={BUILD_SEGMENT_GRAPH_NAME: g})],
    ):
        result = await temporal_env.client.execute_workflow(
            BuildSegmentWorkflow.run,
            BuildSegmentInput(project="demo", plan=_one_task_no_spec_change_plan(), specs_repo="/tmp/specs", target=_sample_target()),
            id="pf-demo-chk-fail",
            task_queue="tq-build-chk-fail",
        )

    assert result["status"] == "remaining_work"
    assert result["checks"][0]["exit_code"] == 1
    assert notices[-1]["status"] == "remaining_work"
    assert notices[-1]["facts"]["checks_passed"] == 0
    assert notices[-1]["facts"]["checks_total"] == 1


@pytest.mark.asyncio
async def test_worker_needs_spec_routes_needs_spec_and_skips_downstream(
    temporal_env: WorkflowEnvironment,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_t14_doubles(monkeypatch)
    called: list[str] = []
    notices: list[dict[str, Any]] = []

    question = {
        "requirement": "REQ-1",
        "text": "Should retry backoff be exponential or fixed?",
        "blocking": True,
        "raised_by": "build_complex",
    }

    @activity.defn(name="run_worker_task")
    async def mock_worker(params: RunWorkerTaskInput) -> dict[str, Any]:
        called.append(f"worker:{params.task['id']}")
        return {
            "task_id": params.task["id"],
            "executor": params.task["executor"],
            "branch": "wt/pf/demo/t1",
            "worktree": "/tmp/wt/t1",
            "base_commit": params.base_commit,
            "branch_head": params.base_commit,
            "commits": [],
            "claimed_commits": [],
            "commit_violations": [],
            "changed_paths": [],
            "scope_violations": [],
            "checks": [],
            "needs_spec": True,
            "questions": [question],
            "summary": "명세에 재시도 정책이 모호해 확인이 필요합니다.",
        }

    async def should_not_run(state: BuildSegmentState) -> dict[str, Any]:
        called.append("downstream")
        return {}

    g = build_build_segment_graph(
        prepare_fn=_make_mock_prepare(),
        integrate_fn=should_not_run,
        checks_fn=should_not_run,
        macro_review_fn=should_not_run,
        activity_metadata=TEST_ACTIVITY_METADATA,
        prepare_metadata=TEST_PREPARE_METADATA,
        checks_metadata=TEST_CHECKS_METADATA,
    )
    async with Worker(
        temporal_env.client,
        task_queue="tq-build-needs-spec",
        workflows=[BuildSegmentWorkflow],
        activities=[_make_mock_notify(notices), mock_worker],
        plugins=[LangGraphPlugin(graphs={BUILD_SEGMENT_GRAPH_NAME: g})],
    ):
        result = await temporal_env.client.execute_workflow(
            BuildSegmentWorkflow.run,
            BuildSegmentInput(project="demo", plan=_two_task_plan(depends=True), specs_repo="/tmp/specs", target=_sample_target()),
            id="pf-demo-needs-spec",
            task_queue="tq-build-needs-spec",
        )

    assert result["status"] == "needs_spec"
    assert result["questions"] == [question]
    assert called == ["worker:T1"]  # T2 and all downstream stages skipped!
    assert notices[-1]["status"] == "needs_spec"
    assert notices[-1]["facts"]["questions"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("eval_verdict", ["met", "unmet", "missing", "all_missing", "missing_evidence", "duplicate", "needs_spec", "questions_only"])
async def test_every_criterion_requires_exactly_one_reviewer_judgment(
    temporal_env: WorkflowEnvironment,
    monkeypatch: pytest.MonkeyPatch,
    eval_verdict: str,
) -> None:
    _install_t14_doubles(monkeypatch)
    eval_review_seen: list[EvalReviewInput] = []
    notices: list[dict[str, Any]] = []

    @activity.defn(name="run_worker_task")
    async def mock_worker(params: RunWorkerTaskInput) -> dict[str, Any]:
        tid = params.task["id"]
        return {
            "task_id": tid,
            "executor": params.task["executor"],
            "branch": f"wt/pf/demo/{tid.lower()}",
            "worktree": f"/tmp/wt/{tid.lower()}",
            "base_commit": params.base_commit,
            "branch_head": HEAD_SHA,
            "commits": [HEAD_SHA],
            "claimed_commits": [HEAD_SHA],
            "commit_violations": [],
            "changed_paths": [],
            "scope_violations": [],
            "checks": [{"command": "true", "exit_code": 0}],
            "needs_spec": False,
            "questions": [],
            "summary": "작업 구현을 마쳤습니다.",
        }

    async def mock_integrate(state: BuildSegmentState) -> dict[str, Any]:
        return {"integrate_ok": True, "integrate_summary": "", "integrate_conflicts": 0, "integration_head": HEAD_SHA, "merged_tasks": []}

    async def mock_checks(state: BuildSegmentState) -> dict[str, Any]:
        return {
            "checks": [{"scope": t["id"], "command": "true", "exit_code": 0, "stdout_tail": "", "stderr_tail": "", "timed_out": False} for t in state["plan"]["tasks"]],
            "checks_passed": True,
        }

    @activity.defn(name="run_task_review")
    async def mock_task_review(params: RunTaskReviewInput) -> dict[str, Any]:
        return {"task_id": params.task["id"], "verdict": "pass", "findings": [], "needs_spec": False, "questions": [], "summary": "검토를 통과했습니다."}

    async def mock_macro_review(state: BuildSegmentState) -> dict[str, Any]:
        return {"macro_review": {"verdict": "pass", "findings": [], "needs_spec": False, "questions": [], "summary": "전체 검토를 통과했습니다."}, "summary": "전체 검토를 통과했습니다."}

    @activity.defn(name="evaluate_acceptance")
    async def mock_eval(params: EvalInput) -> dict[str, Any]:
        if eval_verdict == "missing_evidence":
            return {"results": []}
        return {
            "results": [
                {"ac": "AC-1-1", "status": "pending_review", "command": "pytest", "exit_code": 0, "stdout_tail": "maybe", "stderr_tail": "", "evidence_file": "/tmp/ev/AC-1-1.json"},
                {"ac": "AC-2-1", "status": "met" if eval_verdict == "missing" else "observable", "command": None, "exit_code": None, "stdout_tail": "", "stderr_tail": "", "evidence_file": None},
            ],
            "summary_counts": {"pending_review": 1, "observable": 1},
        }

    @activity.defn(name="run_eval_review")
    async def mock_eval_review(params: EvalReviewInput) -> dict[str, Any]:
        assert params.spec_sha == SPEC_SHA
        assert params.requirement_sections == REQ_SECTIONS
        eval_review_seen.append(params)
        assert params.path == ["bin"]
        assert list(params.criteria) == ["AC-1-1", "AC-2-1"]
        if eval_verdict == "missing_evidence":
            assert all(item["evidence_file"] is None for item in params.pending)
            assert all("Missing" in item["stderr_tail"] for item in params.pending)
        judgments = [{"ac": "AC-1-1", "status": "met", "reason": "Evidence file confirms pass."}]
        if eval_verdict != "missing":
            judgments.append({"ac": "AC-2-1", "status": "unmet" if eval_verdict == "unmet" else "met", "reason": "Observed output check."})
        if eval_verdict == "duplicate":
            judgments.append(dict(judgments[-1]))
        if eval_verdict == "all_missing":
            judgments = []
        return {
            "summary": "모든 기준을 증빙과 함께 검토해 판정했습니다.",
            "judgments": judgments,
            "needs_spec": eval_verdict == "needs_spec",
            "questions": [{"id": "Q-1", "requirement": "REQ-2", "text": "Expected result is contradictory", "blocking": True}]
            if eval_verdict == "questions_only" else [],
        }

    tq = f"tq-build-eval-{eval_verdict}"
    g = build_build_segment_graph(
        prepare_fn=_make_mock_prepare(),
        integrate_fn=mock_integrate,
        checks_fn=mock_checks,
        macro_review_fn=mock_macro_review,
        activity_metadata=TEST_ACTIVITY_METADATA,
        prepare_metadata=TEST_PREPARE_METADATA,
        checks_metadata=TEST_CHECKS_METADATA,
    )
    async with Worker(
        temporal_env.client,
        task_queue=tq,
        workflows=[BuildSegmentWorkflow],
        activities=[_make_mock_notify(notices), mock_worker, mock_task_review, mock_eval, mock_eval_review],
        plugins=[LangGraphPlugin(graphs={BUILD_SEGMENT_GRAPH_NAME: g})],
    ):
        result = await temporal_env.client.execute_workflow(
            BuildSegmentWorkflow.run,
            BuildSegmentInput(project="demo", plan=_two_task_plan(depends=False), specs_repo="/tmp/specs", target=_sample_target()),
            id=f"pf-demo-eval-{eval_verdict}",
            task_queue=tq,
        )

    assert result["summary"] == "전체 검토를 통과했습니다."
    assert notices[-1]["summary"] == result["summary"]
    assert len(eval_review_seen) == 1
    assert [p["ac"] for p in eval_review_seen[0].pending] == ["AC-1-1", "AC-2-1"]
    expected_ac = "unmet" if eval_verdict in ("unmet", "missing", "all_missing", "duplicate") else "met"
    first_ac = "unmet" if eval_verdict == "all_missing" else "met"
    assert result["acceptance"] == {"AC-1-1": first_ac, "AC-2-1": expected_ac}
    eval_notice = next(n for n in notices if n["node"] == "eval" and n["phase"] == "end")
    assert eval_notice["facts"]["ac_total"] == 2
    assert eval_notice["facts"]["ac_met"] == (first_ac == "met") + (expected_ac == "met")
    if eval_verdict in ("needs_spec", "questions_only"):
        assert result["status"] == "needs_spec"
        assert notices[-1]["status"] == "needs_spec"
        assert bool(result["questions"]) == (eval_verdict == "questions_only")
    elif eval_verdict in ("met", "missing_evidence"):
        assert result["status"] == "pass"
        assert result["findings"] == []
    else:
        assert result["status"] == "remaining_work"
        assert any("AC-2-1" in f["text"] for f in result["findings"])
        if eval_verdict in ("missing", "all_missing", "duplicate"):
            reason = "duplicate" if eval_verdict == "duplicate" else "missing"
            assert any(reason in f["text"].lower() for f in result["findings"])


@pytest.mark.asyncio
async def test_scope_violation_recorded_and_passed_to_task_review(
    temporal_env: WorkflowEnvironment,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_t14_doubles(monkeypatch)
    seen_violations: list[list[str]] = []

    @activity.defn(name="run_worker_task")
    async def mock_worker(params: RunWorkerTaskInput) -> dict[str, Any]:
        return {
            "task_id": "T1",
            "executor": params.task["executor"],
            "branch": "wt/pf/demo/t1",
            "worktree": "/tmp/wt/t1",
            "base_commit": params.base_commit,
            "branch_head": HEAD_SHA,
            "commits": [HEAD_SHA],
            "claimed_commits": [HEAD_SHA],
            "commit_violations": [],
            "changed_paths": ["src/core/bug.py", "docs/extra.md"],
            "scope_violations": ["docs/extra.md"],
            "checks": [{"command": "pytest", "exit_code": 0}],
            "needs_spec": False,
            "questions": [],
            "summary": "버그 수정과 문서를 함께 갱신했습니다.",
        }

    async def mock_integrate(state: BuildSegmentState) -> dict[str, Any]:
        return {"integrate_ok": True, "integrate_summary": "", "integrate_conflicts": 0, "integration_head": HEAD_SHA, "merged_tasks": []}

    async def mock_checks(state: BuildSegmentState) -> dict[str, Any]:
        return {"checks": [{"scope": "T1", "command": "pytest", "exit_code": 0, "stdout_tail": "", "stderr_tail": "", "timed_out": False}], "checks_passed": True}

    @activity.defn(name="run_task_review")
    async def mock_task_review(params: RunTaskReviewInput) -> dict[str, Any]:
        seen_violations.append(list(params.task_result["scope_violations"]))
        return {"task_id": "T1", "verdict": "pass", "findings": [], "needs_spec": False, "questions": [], "summary": "경미한 범위 외 변경을 확인하고 승인했습니다."}

    @activity.defn(name="evaluate_acceptance")
    async def mock_eval(params: EvalInput) -> dict[str, Any]:
        return {"results": [{"ac": "AC-1-1", "status": "pending_review", "command": "pytest", "exit_code": 0, "stdout_tail": "", "stderr_tail": "", "evidence_file": None}], "summary_counts": {"pending_review": 1}}

    g = build_build_segment_graph(
        prepare_fn=_make_mock_prepare(),
        integrate_fn=mock_integrate,
        checks_fn=mock_checks,
        macro_review_fn=lambda s: {},
        activity_metadata=TEST_ACTIVITY_METADATA,
        prepare_metadata=TEST_PREPARE_METADATA,
        checks_metadata=TEST_CHECKS_METADATA,
    )
    async with Worker(
        temporal_env.client,
        task_queue="tq-build-scope",
        workflows=[BuildSegmentWorkflow],
        activities=[_make_mock_notify([]), mock_worker, mock_task_review, mock_eval, _passing_eval_review],
        plugins=[LangGraphPlugin(graphs={BUILD_SEGMENT_GRAPH_NAME: g})],
    ):
        result = await temporal_env.client.execute_workflow(
            BuildSegmentWorkflow.run,
            BuildSegmentInput(project="demo", plan=_one_task_no_spec_change_plan(), specs_repo="/tmp/specs", target=_sample_target()),
            id="pf-demo-scope",
            task_queue="tq-build-scope",
        )

    assert result["status"] == "pass"
    assert result["tasks"]["T1"]["scope_violations"] == ["docs/extra.md"]
    assert seen_violations == [["docs/extra.md"]]


@pytest.mark.asyncio
async def test_worker_loss_reconcile_adopts_valid_result_without_relaunch_in_workflow(
    temporal_env: WorkflowEnvironment,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_hc_cls: type[Any],
) -> None:
    """Simulate Temporal worker loss right after pane wrote valid result; retry must adopt with 0 relaunch."""
    _install_t14_doubles(monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@e.invalid"], check=True, capture_output=True)
    (repo / "src").mkdir()
    (repo / "src" / "bug.py").write_text("X = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "--", "src/bug.py"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

    wt_root = tmp_path / "worktrees"
    int_wt = wt_root / "pf/demo"
    int_wt.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-b", "pf/demo", str(int_wt), "main"], check=True, capture_output=True)
    base_sha = subprocess.run(["git", "-C", str(int_wt), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

    state_root = tmp_path / "state"
    wf_id = "pf-demo-reconcile"
    res_path = results_dir(wf_id, root=state_root) / "worker-T1_r1.json"
    task_wt = wt_root / "wt/pf/demo/t1"

    def on_send(hc_inst: Any, pane: str, text: str) -> None:
        (task_wt / "src" / "bug.py").write_text("X = 2\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(task_wt), "add", "--", "src/bug.py"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(task_wt), "commit", "-m", "fix bug"], check=True, capture_output=True)
        sha = subprocess.run(["git", "-C", str(task_wt), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        res_path.parent.mkdir(parents=True, exist_ok=True)
        res_path.write_text(
            json.dumps(
                {
                    "summary": "버그를 수정하고 커밋했습니다.",
                    "commits": [sha],
                    "checks": [{"command": "true", "exit_code": 0}],
                    "needs_spec": False,
                    "questions": [],
                }
            ),
            encoding="utf-8",
        )

    shared_hc = fake_hc_cls(boot_status={"app": "pi", "state": "idle"}, on_send=on_send)
    attempts = {"n": 0}

    @activity.defn(name="run_worker_task")
    async def flaky_real_worker(params: RunWorkerTaskInput) -> dict[str, Any]:
        attempts["n"] += 1
        out = await run_worker_task(params, hc=shared_hc, root=state_root)
        if attempts["n"] == 1:
            raise RuntimeError("Simulated worker crash right after pane result written")
        return out

    async def mock_prepare(state: BuildSegmentState) -> dict[str, Any]:
        return {
            "plan": state["plan"],
            "segment": 1,
            "spec_sha": SPEC_SHA,
            "requirement_sections": {"REQ-1": REQ_SECTIONS["REQ-1"]},
            "criteria": {"AC-1-1": {"id": "AC-1-1", "req": "REQ-1", "text": "Ok", "verify": "`true`", "command": "true", "expected": ""}},
            "criteria_order": ["AC-1-1"],
            "base_commit": base_sha,
            "integration_head": base_sha,
            "total_steps": 5,
        }

    async def mock_integrate(state: BuildSegmentState) -> dict[str, Any]:
        return {"integrate_ok": True, "integrate_summary": "", "integrate_conflicts": 0, "integration_head": state["tasks"]["T1"]["branch_head"], "merged_tasks": []}

    async def mock_checks(state: BuildSegmentState) -> dict[str, Any]:
        return {"checks": [{"scope": "T1", "command": "true", "exit_code": 0, "stdout_tail": "", "stderr_tail": "", "timed_out": False}], "checks_passed": True}

    @activity.defn(name="run_task_review")
    async def mock_task_review(params: RunTaskReviewInput) -> dict[str, Any]:
        return {"task_id": "T1", "verdict": "pass", "findings": [], "needs_spec": False, "questions": [], "summary": "통과했습니다."}

    @activity.defn(name="evaluate_acceptance")
    async def mock_eval(params: EvalInput) -> dict[str, Any]:
        return {"results": [{"ac": "AC-1-1", "status": "pending_review", "command": "true", "exit_code": 0, "stdout_tail": "", "stderr_tail": "", "evidence_file": None}], "summary_counts": {"pending_review": 1}}

    plan = _one_task_no_spec_change_plan()
    plan["tasks"][0]["scope"] = ["src/bug.py"]
    target = {
        "kind": "external",
        "repo": str(repo),
        "integration_worktree": str(int_wt),
        "integration_branch": "pf/demo",
        "task_branch_prefix": "wt/pf/demo/",
        "worktree_root": str(wt_root),
    }

    g = build_build_segment_graph(
        prepare_fn=mock_prepare,
        integrate_fn=mock_integrate,
        checks_fn=mock_checks,
        macro_review_fn=lambda s: {},
        activity_metadata=TEST_ACTIVITY_METADATA,
        prepare_metadata=TEST_PREPARE_METADATA,
        checks_metadata=TEST_CHECKS_METADATA,
    )
    async with Worker(
        temporal_env.client,
        task_queue="tq-build-reconcile",
        workflows=[BuildSegmentWorkflow],
        activities=[_make_mock_notify([]), flaky_real_worker, mock_task_review, mock_eval, _passing_eval_review],
        plugins=[LangGraphPlugin(graphs={BUILD_SEGMENT_GRAPH_NAME: g})],
    ):
        result = await temporal_env.client.execute_workflow(
            BuildSegmentWorkflow.run,
            BuildSegmentInput(project="demo", plan=plan, specs_repo=str(tmp_path), target=target),
            id=wf_id,
            task_queue="tq-build-reconcile",
        )

    assert result["status"] == "pass"
    assert attempts["n"] == 2  # Temporal retried once after crash.
    assert len(shared_hc.launched) == 1  # Attempt 2 adopted valid result with NO relaunch!
    assert len(shared_hc.sent) == 1


@pytest.mark.asyncio
async def test_prepare_fails_fast_on_invalid_plan_without_retries(
    temporal_env: WorkflowEnvironment,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_t14_doubles(monkeypatch)
    attempts = {"n": 0}

    async def counting_prepare(state: BuildSegmentState) -> dict[str, Any]:
        attempts["n"] += 1
        return await run_prepare(state)

    g = build_build_segment_graph(
        prepare_fn=counting_prepare,
        integrate_fn=lambda s: {},
        checks_fn=lambda s: {},
        macro_review_fn=lambda s: {},
        activity_metadata=TEST_ACTIVITY_METADATA,
        prepare_metadata=TEST_PREPARE_METADATA,
        checks_metadata=TEST_CHECKS_METADATA,
    )
    async with Worker(
        temporal_env.client,
        task_queue="tq-build-bad-plan",
        workflows=[BuildSegmentWorkflow],
        activities=[_make_mock_notify([])],
        plugins=[LangGraphPlugin(graphs={BUILD_SEGMENT_GRAPH_NAME: g})],
    ):
        with pytest.raises(WorkflowFailureError):
            await temporal_env.client.execute_workflow(
                BuildSegmentWorkflow.run,
                BuildSegmentInput(
                    project="demo",
                    plan={"spec": "Specs@bad", "project": "demo", "tasks": []},
                    specs_repo="/tmp/specs",
                    target=_sample_target(),
                ),
                id="pf-demo-bad-plan",
                task_queue="tq-build-bad-plan",
            )

    assert attempts["n"] == 1  # non_retryable fail fast!


@pytest.mark.asyncio
async def test_create_worker_registers_build_segment_and_discovers_t15_eval(
    temporal_env: WorkflowEnvironment,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    eval_mod = types.ModuleType("productforge.evaluation")

    @activity.defn(name="evaluate_acceptance")
    async def stub_evaluate_acceptance(params: EvalInput) -> dict[str, Any]:
        return {"results": [], "summary_counts": {}}

    eval_mod.evaluate_acceptance = stub_evaluate_acceptance  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "productforge.evaluation", eval_mod)

    worker = create_worker(temporal_env.client, task_queue="tq-pf-full-worker")
    assert worker is not None

    # Also verify BuildSegmentWorkflow accepts raw JSON dict input (like `temporal workflow start --input`).
    _install_t14_doubles(monkeypatch)

    @activity.defn(name="run_worker_task")
    async def mock_worker(params: RunWorkerTaskInput) -> dict[str, Any]:
        return {
            "task_id": "T1",
            "executor": "build_light",
            "branch": "wt/pf/demo/t1",
            "worktree": "/tmp/wt/t1",
            "base_commit": BASE_SHA,
            "branch_head": HEAD_SHA,
            "commits": [HEAD_SHA],
            "claimed_commits": [HEAD_SHA],
            "commit_violations": [],
            "changed_paths": [],
            "scope_violations": [],
            "checks": [{"command": "true", "exit_code": 0}],
            "needs_spec": False,
            "questions": [],
            "summary": "구현을 마쳤습니다.",
        }

    async def mock_integrate(state: BuildSegmentState) -> dict[str, Any]:
        return {"integrate_ok": True, "integrate_summary": "", "integrate_conflicts": 0, "integration_head": HEAD_SHA, "merged_tasks": []}

    async def mock_checks(state: BuildSegmentState) -> dict[str, Any]:
        return {"checks": [{"scope": "T1", "command": "true", "exit_code": 0, "stdout_tail": "", "stderr_tail": "", "timed_out": False}], "checks_passed": True}

    @activity.defn(name="run_task_review")
    async def mock_task_review(params: RunTaskReviewInput) -> dict[str, Any]:
        return {"task_id": "T1", "verdict": "pass", "findings": [], "needs_spec": False, "questions": [], "summary": "통과했습니다."}

    @activity.defn(name="evaluate_acceptance")
    async def mock_eval(params: EvalInput) -> dict[str, Any]:
        return {"results": [{"ac": "AC-1-1", "status": "pending_review", "command": "true", "exit_code": 0, "stdout_tail": "", "stderr_tail": "", "evidence_file": None}], "summary_counts": {"pending_review": 1}}

    g = build_build_segment_graph(
        prepare_fn=_make_mock_prepare(),
        integrate_fn=mock_integrate,
        checks_fn=mock_checks,
        macro_review_fn=lambda s: {},
        activity_metadata=TEST_ACTIVITY_METADATA,
        prepare_metadata=TEST_PREPARE_METADATA,
        checks_metadata=TEST_CHECKS_METADATA,
    )
    async with Worker(
        temporal_env.client,
        task_queue="tq-build-raw-dict",
        workflows=[BuildSegmentWorkflow],
        activities=[_make_mock_notify([]), mock_worker, mock_task_review, mock_eval, _passing_eval_review],
        plugins=[LangGraphPlugin(graphs={BUILD_SEGMENT_GRAPH_NAME: g})],
    ):
        raw_res = await temporal_env.client.execute_workflow(
            "BuildSegmentWorkflow",
            {
                "project": "demo",
                "plan": _one_task_no_spec_change_plan(),
                "specs_repo": "/tmp/specs",
                "target": _sample_target(),
            },
            id="pf-demo-raw-dict",
            task_queue="tq-build-raw-dict",
        )
    assert raw_res["status"] == "pass"


def test_dependency_closure_in_plan_order_with_shared_transitive_ancestors() -> None:
    plan = {"tasks": [
        {"id": "T4", "depends_on": ["T2", "T3"]},
        {"id": "T3", "depends_on": ["T1"]},
        {"id": "T1", "depends_on": []},
        {"id": "T2", "depends_on": ["T1"]},
        {"id": "T5", "depends_on": []},
    ]}
    assert dependency_task_ids(plan, "T4") == ["T3", "T1", "T2"]
    assert dependency_task_ids(plan, "T1") == []


@pytest.mark.asyncio
async def test_conflicting_dependencies_route_remaining_work_without_worker_pane(
    temporal_env: WorkflowEnvironment, tmp_path: Path, fake_hc_cls: type[Any],
) -> None:
    from test_build_git_ops import _git, _init_target_repo
    from productforge.git_ops import has_merge_in_progress, is_worktree_clean

    repo, int_wt, base = _init_target_repo(tmp_path)
    root = tmp_path / "state"
    wt_root = tmp_path / "worktrees"
    wf_id = "pf-demo-dependency-conflict"
    plan = _two_task_plan(depends=False, max_parallel=1)
    plan["path"] = []
    for task in plan["tasks"]:
        task["scope"] = ["src/app.py"]
        task["check"] = "true"
    plan["tasks"].extend([
        {**plan["tasks"][0], "id": "T3", "depends_on": ["T1", "T2"]},
        {**plan["tasks"][0], "id": "T4", "depends_on": ["T3"]},
    ])
    target = {
        "kind": "external", "repo": str(repo), "integration_worktree": str(int_wt),
        "integration_branch": "pf/demo", "task_branch_prefix": "wt/pf/demo/",
        "worktree_root": str(wt_root),
    }

    def on_send(hc: Any, pane: str, text: str) -> None:
        wt = hc.launched[-1][1]
        tid = wt.name.upper()
        assert tid in ("T1", "T2"), "Conflicted or blocked task launched a pane"
        (wt / "src/app.py").write_text(f"VALUE = {10 if tid == 'T1' else 20}\n")
        _git(wt, "add", "--", "src/app.py")
        _git(wt, "commit", "-m", tid)
        result_path = results_dir(wf_id, root=root) / f"worker-{tid}_r1.json"
        result_path.parent.mkdir(parents=True, exist_ok=True)
        result_path.write_text(json.dumps({
            "summary": "작업 구현을 마쳤습니다.", "commits": [_git(wt, "rev-parse", "HEAD")],
            "checks": [{"command": "true", "exit_code": 0}],
            "needs_spec": False, "questions": [],
        }))

    hc = fake_hc_cls(boot_status={"app": "pi", "state": "idle"}, on_send=on_send)
    inputs: dict[str, RunWorkerTaskInput] = {}

    @activity.defn(name="run_worker_task")
    async def real_worker(params: RunWorkerTaskInput) -> dict[str, Any]:
        inputs[params.task["id"]] = params
        return await run_worker_task(params, hc=hc, root=root)

    async def prepare(state: BuildSegmentState) -> dict[str, Any]:
        prepared = await _make_mock_prepare()(state)
        return {**prepared, "base_commit": base, "integration_head": base}

    async def should_not_run(state: BuildSegmentState) -> dict[str, Any]:
        raise AssertionError("Failed worker must skip downstream stages")

    notices: list[dict[str, Any]] = []
    graph = build_build_segment_graph(
        prepare_fn=prepare, integrate_fn=should_not_run, checks_fn=should_not_run,
        macro_review_fn=should_not_run, activity_metadata=TEST_ACTIVITY_METADATA,
        prepare_metadata=TEST_PREPARE_METADATA, checks_metadata=TEST_CHECKS_METADATA,
    )
    async with Worker(
        temporal_env.client, task_queue="tq-build-dependency-conflict",
        workflows=[BuildSegmentWorkflow], activities=[_make_mock_notify(notices), real_worker],
        plugins=[LangGraphPlugin(graphs={BUILD_SEGMENT_GRAPH_NAME: graph})],
    ):
        result = await temporal_env.client.execute_workflow(
            BuildSegmentWorkflow.run,
            BuildSegmentInput(project="demo", plan=plan, specs_repo=str(tmp_path), target=target),
            id=wf_id, task_queue="tq-build-dependency-conflict",
        )

    assert result["status"] == "remaining_work"
    assert list(inputs) == ["T1", "T2", "T3"]
    assert inputs["T3"].dependency_branches == ["wt/pf/demo/t1", "wt/pf/demo/t2"]
    failed = result["tasks"]["T3"]
    assert failed["failed"] is True
    assert failed["conflicted_files"] == ["src/app.py"]
    assert failed["needs_spec"] is False
    assert failed["questions"] == []
    assert failed["commits"] == []
    assert "충돌" in failed["summary"]
    assert len(hc.launched) == 2
    assert await has_merge_in_progress(Path(failed["worktree"])) is False
    assert await is_worktree_clean(Path(failed["worktree"])) is True
    assert _git(int_wt, "rev-parse", "HEAD") == base
    assert notices[-1]["status"] == "remaining_work"

    # Retrying the failed activity retains the first merge and aborts the same conflict.
    history = _git(Path(failed["worktree"]), "rev-list", "HEAD")
    retried = await run_worker_task(inputs["T3"], hc=hc, root=root)
    assert retried["failed"] is True
    assert len(hc.launched) == 2
    assert _git(Path(failed["worktree"]), "rev-list", "HEAD") == history


@pytest.mark.asyncio
@pytest.mark.parametrize("single_task", [False, True])
async def test_failed_segment_summary_comes_from_build_review_not_eval_review(
    temporal_env: WorkflowEnvironment, single_task: bool,
) -> None:
    notices = []
    review_summary = "구현 결함이 남아 있어 추가 작업이 필요합니다."
    eval_summary = "보류 기준을 직접 재현해 확인했고, 충족합니다."
    finding = {"severity": "high", "requirement": "REQ-1", "text": "Whitespace parsing loses tabs"}

    @activity.defn(name="run_worker_task")
    async def worker(params: RunWorkerTaskInput) -> dict[str, Any]:
        return {"task_id": params.task["id"], "branch": "wt/pf/demo/" + params.task["id"].lower(),
                "commits": [HEAD_SHA], "commit_violations": [], "summary": "구현을 마쳤습니다."}

    async def integrate(state):
        return {"integrate_ok": True, "integration_head": HEAD_SHA}

    async def checks(state):
        return {"checks_passed": True, "checks": [
            {"scope": t["id"], "command": "true", "exit_code": 0} for t in state["plan"]["tasks"]
        ]}

    @activity.defn(name="run_task_review")
    async def task_review(params: RunTaskReviewInput) -> dict[str, Any]:
        return {"verdict": "fail" if single_task else "pass",
                "summary": review_summary if single_task else "작업 검토를 통과했습니다.",
                "findings": [finding] if single_task else [], "needs_spec": False, "questions": []}

    async def macro_review(state):
        assert not single_task
        record = {"verdict": "fail", "summary": review_summary, "findings": [finding],
                  "needs_spec": False, "questions": []}
        return {"macro_review": record, "summary": review_summary, "findings": [finding]}

    @activity.defn(name="evaluate_acceptance")
    async def evaluate(params: EvalInput) -> dict[str, Any]:
        return {"results": [{"ac": c["id"], "status": "observable"} for c in params.criteria]}

    @activity.defn(name="run_eval_review")
    async def eval_review(params: EvalReviewInput) -> dict[str, Any]:
        assert params.spec_sha == SPEC_SHA
        assert params.requirement_sections == {
            c["req"]: REQ_SECTIONS[c["req"]] for c in params.criteria.values()
        }
        return {"summary": eval_summary, "judgments": [
            {"ac": p["ac"], "status": "met", "reason": "Reproduced"} for p in params.pending
        ]}

    plan = _one_task_no_spec_change_plan() if single_task else _two_task_plan()
    graph = build_build_segment_graph(
        prepare_fn=_make_mock_prepare(), integrate_fn=integrate, checks_fn=checks,
        macro_review_fn=macro_review, activity_metadata=TEST_ACTIVITY_METADATA,
        prepare_metadata=TEST_PREPARE_METADATA, checks_metadata=TEST_CHECKS_METADATA,
    )
    tq = f"tq-review-summary-{single_task}"
    async with Worker(
        temporal_env.client, task_queue=tq, workflows=[BuildSegmentWorkflow],
        activities=[_make_mock_notify(notices), worker, task_review, evaluate, eval_review],
        plugins=[LangGraphPlugin(graphs={BUILD_SEGMENT_GRAPH_NAME: graph})],
    ):
        result = await temporal_env.client.execute_workflow(
            BuildSegmentWorkflow.run,
            BuildSegmentInput(project="demo", plan=plan, specs_repo="/tmp/specs", target=_sample_target()),
            id=f"pf-demo-review-summary-{single_task}", task_queue=tq,
        )
    assert result["status"] == "remaining_work"
    assert result["findings"] == [finding]
    assert all(status == "met" for status in result["acceptance"].values())
    assert result["summary"] == review_summary
    assert notices[-1]["node"] == "workflow"
    assert notices[-1]["status"] == "remaining_work"
    assert notices[-1]["summary"] == review_summary
    assert review_summary in notices[-1]["text"]
    assert eval_summary not in notices[-1]["text"]
    assert next(n for n in notices if n["node"] == "eval" and n["phase"] == "end")["summary"] == eval_summary
