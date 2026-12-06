"""`spec_feature` child workflow: graph routing for every path, with stub provider nodes.

The copy-back/commit step and the notices are the real ones; only the four provider nodes are
stubs that write into a fake sandbox workspace (the node module has its own tests).
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from temporalio import activity
from temporalio.common import RetryPolicy
from temporalio.langgraph import LangGraphPlugin
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from productforge.models import SPEC_FEATURE_GRAPH_NAME, NotifyInput, SpecFeatureInput, SpecFeatureState
from productforge.spec_feature_graph import build_spec_feature_graph
from productforge.spec_feature_nodes import commit_feature_spec_activity
from productforge.spec_v2_workflows import SpecFeatureWorkflow

from test_spec_feature_nodes import FEATURE_DETAILED, FEATURE_GAP, FID, PROJECT, git, make_repo

TEST_ACTIVITY_METADATA: dict[str, Any] = {
    "execute_in": "activity",
    "start_to_close_timeout": timedelta(seconds=30),
    "heartbeat_timeout": timedelta(seconds=15),
    "retry_policy": RetryPolicy(maximum_attempts=3, initial_interval=timedelta(milliseconds=10)),
}
SUMMARY = "처리를 마쳤습니다."


@pytest_asyncio.fixture(scope="module")
async def temporal_env():
    async with await WorkflowEnvironment.start_time_skipping() as env:
        yield env


class Script:
    """Stub provider nodes driven by per-node scripts; records every call with its state."""

    def __init__(self, repo: Path, *, reviews: list[dict[str, Any]] | None = None) -> None:
        self.repo = repo
        self.calls: list[tuple[str, int]] = []
        self.states: dict[str, list[SpecFeatureState]] = {}
        self.detail: dict[str, Any] = {}
        self.find_fix: dict[str, Any] = {}
        self.reviews = list(reviews or [])
        self.fix: dict[str, Any] = {}
        self.review_attempt_failures = 0
        self._ws = 0

    def workspace(self, state: SpecFeatureState, text: str | None, extra: dict[str, str] | None = None) -> str:
        self._ws += 1
        ws = self.repo.parent / "stub-ws" / str(self._ws)
        (ws / "work").mkdir(parents=True)
        if text is None:  # unchanged: the committed file, byte for byte
            text = git(self.repo, "show", f"HEAD:{PROJECT}/spec/features/{FID}.md") + "\n"
        (ws / "work" / f"{FID}.md").write_text(text, encoding="utf-8")
        for name, body in (extra or {}).items():
            (ws / "work" / name).write_text(body, encoding="utf-8")
        return str(ws)

    def note(self, node: str, state: SpecFeatureState) -> None:
        self.calls.append((node, int(state["reviews"])))
        self.states.setdefault(node, []).append(state)

    async def detail_fn(self, state: SpecFeatureState) -> dict[str, Any]:
        self.note("detail", state)
        cfg = self.detail
        return {
            "workspace": self.workspace(state, cfg.get("text", FEATURE_DETAILED), cfg.get("extra")),
            "summary": SUMMARY,
            "needs_human": cfg.get("needs_human", False),
            "questions": cfg.get("questions", []),
            "outline_proposals": cfg.get("proposals", []),
            "detail_ran": True,
            "detail_summary": "상세를 썼습니다.",
            "adjustment_status": cfg.get("adjustments", {}),
        }

    async def find_fix_fn(self, state: SpecFeatureState) -> dict[str, Any]:
        self.note("find_fix", state)
        cfg = self.find_fix
        issues = cfg.get("issues", [])
        return {
            "workspace": self.workspace(state, cfg.get("text"), cfg.get("extra")),
            "issues": issues,
            "discard_edit": not issues,
            "summary": SUMMARY,
            "needs_human": cfg.get("needs_human", False),
            "questions": cfg.get("questions", []),
        }

    async def review_fn(self, state: SpecFeatureState) -> dict[str, Any]:
        self.note("review", state)
        if self.review_attempt_failures and activity.info().attempt <= self.review_attempt_failures:
            raise RuntimeError("provider rate limit")
        head = git(self.repo, "rev-parse", "HEAD")
        out = dict(self.reviews[min(int(state["reviews"]), len(self.reviews) - 1)])
        findings = out.get("findings", [])
        verdict = out.get("verdict", "pass")
        update: dict[str, Any] = {
            "verdict": verdict,
            "findings": findings,
            "summary": SUMMARY,
            "needs_human": out.get("needs_human", False),
            "questions": out.get("questions", []),
            "reviewed_commit": head,
            "verified_commit": head if verdict == "pass" else "",
            "review_modes": [*state["review_modes"], "full" if not state["diff_base"] else "diff"],
            "diff_base": state["diff_base"] or head,
        }
        return update

    async def fix_fn(self, state: SpecFeatureState) -> dict[str, Any]:
        self.note("fix", state)
        cfg = self.fix
        return {
            "workspace": self.workspace(state, cfg.get("text", f"{FEATURE_DETAILED}\n수정 {state['reviews']}\n"), cfg.get("extra")),
            "addressed": ["REQ-200"],
            "summary": SUMMARY,
            "needs_human": False,
            "questions": [],
        }

    def graph(self):
        return build_spec_feature_graph(
            detail_fn=self.detail_fn,
            find_fix_fn=self.find_fix_fn,
            review_fn=self.review_fn,
            fix_fn=self.fix_fn,
            activity_metadata=TEST_ACTIVITY_METADATA,
        )


def recording_notify(notices: list[NotifyInput]):
    @activity.defn(name="notify")
    async def mock_notify(notice: NotifyInput) -> dict[str, Any]:
        assert notice.thread == FID and notice.facts["feature"] == FID
        step, steps = notice.facts["step"], notice.facts["steps"]
        assert type(step) is int and type(steps) is int and 1 <= step <= steps <= 6
        for key in ("cycle", "review", "review_budget", "elapsed_min"):
            assert type(notice.facts[key]) is int
        notices.append(notice)
        return {"notice_id": notice.notice_id, "outcome": "delivered"}

    return mock_notify


_counter = {"n": 0}


async def run_child(env: WorkflowEnvironment, repo: Path, script: Script, **changes: Any) -> tuple[dict[str, Any], list[NotifyInput]]:
    notices: list[NotifyInput] = []
    _counter["n"] += 1
    params = SpecFeatureInput(
        project=PROJECT, feature=FID, cycle=2, worktree=str(repo), branch="wt-demo",
        base_commit=git(repo, "rev-parse", "HEAD"), **changes,
    )
    tq = f"tq-feature-{_counter['n']}"
    async with Worker(
        env.client,
        task_queue=tq,
        workflows=[SpecFeatureWorkflow],
        activities=[recording_notify(notices), commit_feature_spec_activity],
        plugins=[LangGraphPlugin(graphs={SPEC_FEATURE_GRAPH_NAME: script.graph()})],
    ):
        result = await env.client.execute_workflow(
            SpecFeatureWorkflow.run, params, id=f"wf-feature-{_counter['n']}", task_queue=tq
        )
    return result, notices


def nodes_of(notices: list[NotifyInput]) -> list[tuple[str, str]]:
    return [(n.node, n.phase) for n in notices]


PASS = {"verdict": "pass"}


def fail(text: str = "기준 부족") -> dict[str, Any]:
    return {"verdict": "fail", "findings": [{"severity": "medium", "requirement": "REQ-200", "text": text}]}


@pytest.mark.asyncio
async def test_without_detail_zero_issues_goes_find_fix_then_review_pass(temporal_env, tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    head = git(repo, "rev-parse", "HEAD")
    script = Script(repo, reviews=[PASS])
    script.find_fix = {"text": f"{FEATURE_DETAILED}\n무단 편집\n"}  # an edit with no reported issue
    result, notices = await run_child(temporal_env, repo, script)
    assert [c[0] for c in script.calls] == ["find_fix", "review"]
    assert result["result"] == "pass" and result["reviews"] == 1
    assert result["detail_ran"] is False and result["review_modes"] == ["full"]
    # The unreported edit was discarded; the reviewed (and verified) commit is the untouched HEAD.
    assert result["commit"] == result["verified_commit"] == head == git(repo, "rev-parse", "HEAD")
    assert nodes_of(notices) == [
        ("find_fix", "start"), ("find_fix", "end"), ("review", "start"), ("review", "end"), ("feature_done", "end"),
    ]
    assert {(n.node, n.facts["step"], n.facts["steps"]) for n in notices} == {
        ("find_fix", 1, 3), ("review", 2, 3), ("feature_done", 3, 3),
    }
    for key in ("sources", "evidence_requests", "adjustments", "findings_status", "outline_proposals"):
        assert key in result


@pytest.mark.asyncio
async def test_detail_path_commits_the_draft_and_numbers_four_steps(temporal_env, tmp_path: Path) -> None:
    repo = make_repo(tmp_path, search_text="# 검색\n\n## REQ-200: 검색 기본\n\n의도.\n")
    script = Script(repo, reviews=[PASS])
    script.detail = {"adjustments": {"D-3": "applied"}}
    script.find_fix = {"issues": [{"id": "I-1", "severity": "medium", "requirement": "REQ-200", "text": "x", "status": "fixed"}],
                       "text": f"{FEATURE_DETAILED}\n고침\n"}
    result, notices = await run_child(temporal_env, repo, script, run_detail=True, first_detail=True,
                                      detail_reasons=["첫 상세 작성"], adjustments=["D-3"], review_baseline="a" * 40)
    assert [c[0] for c in script.calls] == ["detail", "find_fix", "review"]
    log = git(repo, "log", "--format=%s", "-3").splitlines()
    assert log[:2] == [f"spec({PROJECT}): find_fix {FID} c2", f"spec({PROJECT}): detail {FID} c2"]
    assert result["detail_ran"] is True and result["adjustments"] == {"D-3": "applied"}
    # A Detail in this loop makes the first review full-file even with a baseline.
    assert script.states["review"][0]["diff_base"] == "" and result["review_modes"] == ["full"]
    assert result["verified_commit"] == git(repo, "rev-parse", "HEAD")
    steps = {(n.node, n.facts["step"]) for n in notices}
    assert steps == {("feature_detail", 1), ("find_fix", 2), ("review", 3), ("feature_done", 4)}
    assert all(n.facts["steps"] == 4 for n in notices)
    assert len({n.notice_id for n in notices}) == len(notices)


@pytest.mark.asyncio
async def test_baseline_without_detail_starts_in_diff_mode(temporal_env, tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    baseline = git(repo, "rev-parse", "HEAD")
    script = Script(repo, reviews=[PASS])
    result, _ = await run_child(temporal_env, repo, script, review_baseline=baseline)
    assert script.states["review"][0]["diff_base"] == baseline and result["review_modes"] == ["diff"]


@pytest.mark.asyncio
async def test_fix_loop_gets_open_findings_commits_each_fix_and_counts_valid_reviews_only(temporal_env, tmp_path: Path) -> None:
    repo = make_repo(tmp_path, search_text=FEATURE_GAP)
    script = Script(repo, reviews=[fail("첫 지적"), fail("둘째 지적"), PASS])
    script.review_attempt_failures = 1  # every review Activity fails once first (technical retry)
    result, notices = await run_child(temporal_env, repo, script)
    assert [c for c in script.calls if c[0] != "review"] == [("find_fix", 0), ("fix", 1), ("fix", 2)]
    assert result["result"] == "pass" and result["reviews"] == 3  # retries did not count
    assert script.states["fix"][0]["findings"][0]["text"] == "첫 지적"
    assert script.states["fix"][1]["findings"][0]["text"] == "둘째 지적"
    assert git(repo, "log", "--format=%s", "-2").splitlines() == [
        f"spec({PROJECT}): fix {FID} c2 r2", f"spec({PROJECT}): fix {FID} c2 r1",
    ]
    assert result["verified_commit"] == git(repo, "rev-parse", "HEAD")
    review_ends = [(n.round, n.status) for n in notices if n.node == "review" and n.phase == "end"]
    assert review_ends == [(1, "running"), (2, "running"), (3, "ready")]
    assert [n.facts["review"] for n in notices if n.node == "review" and n.phase == "end"] == [1, 2, 3]
    assert {n.facts["step"] for n in notices if n.node == "fix"} == {3}
    # The loop's full-file review is the first; later reviews diff against it.
    assert result["review_modes"] == ["full", "diff", "diff"]


@pytest.mark.asyncio
async def test_budget_exhaustion_ends_with_no_verified_commit(temporal_env, tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    script = Script(repo, reviews=[fail()])
    result, notices = await run_child(temporal_env, repo, script, review_budget=3)
    assert [c[0] for c in script.calls] == ["find_fix", "review", "fix", "review", "fix", "review"]
    assert result["result"] == "budget_exhausted" and result["status"] == "budget_exhausted"
    assert result["reviews"] == 3 and result["verified_commit"] == "" and result["findings"]
    done = [n for n in notices if n.node == "feature_done"][0]
    assert done.status == "budget_exhausted" and done.verdict == "fail"


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["detail", "find_fix", "review"])
async def test_needs_human_stops_at_the_node_that_asked(temporal_env, tmp_path: Path, where: str) -> None:
    repo = make_repo(tmp_path)
    q = [{"requirement": "REQ-200", "text": "정책은?", "blocking": True, "raised_by": "x"}]
    script = Script(repo, reviews=[PASS])
    if where == "detail":
        script.detail = {"needs_human": True, "questions": q}
    elif where == "find_fix":
        script.find_fix = {"needs_human": True, "questions": q}
    else:
        script.reviews = [{"verdict": "fail", "needs_human": True, "questions": q,
                           "findings": [{"severity": "high", "requirement": "REQ-200", "text": "t"}]}]
    result, notices = await run_child(temporal_env, repo, script, run_detail=(where == "detail"))
    assert result["result"] == "needs_human" and result["verified_commit"] == "" and result["questions"] == q
    expected = {"detail": ["detail"], "find_fix": ["find_fix"], "review": ["find_fix", "review"]}[where]
    assert [c[0] for c in script.calls] == expected
    assert [n.status for n in notices if n.phase == "end"][-2:] == ["needs_human", "needs_human"]


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["detail", "find_fix", "fix"])
async def test_scope_violation_stops_without_committing_or_reviewing(temporal_env, tmp_path: Path, where: str) -> None:
    repo = make_repo(tmp_path)
    head = git(repo, "rev-parse", "HEAD")
    extra = {"auth.md": "다른 기능 침범"}
    script = Script(repo, reviews=[fail()])
    if where == "detail":
        script.detail = {"extra": extra}
    elif where == "find_fix":
        script.find_fix = {"extra": extra}
    else:
        script.fix = {"extra": extra}
    result, notices = await run_child(temporal_env, repo, script, run_detail=(where == "detail"))
    assert result["result"] == "scope_violation" and result["verified_commit"] == ""
    assert "auth.md" in result["findings"][-1]["text"] and result["findings"][-1]["severity"] == "high"
    assert git(repo, "status", "--porcelain") == ""
    assert git(repo, "rev-parse", "HEAD") == head  # nothing copied back
    assert "review" not in [c[0] for c in script.calls][-1:] or where == "fix"
    assert [n.status for n in notices if n.phase == "end"][-2:] == ["scope_violation", "scope_violation"]


@pytest.mark.asyncio
async def test_detail_outline_proposal_keeps_the_draft_but_never_goes_on(temporal_env, tmp_path: Path) -> None:
    repo = make_repo(tmp_path, search_text="# 검색\n\n## REQ-200: 검색 기본\n\n의도.\n")
    script = Script(repo, reviews=[PASS])
    script.detail = {"proposals": ["기능 지도에 항목 추가"]}
    result, notices = await run_child(temporal_env, repo, script, run_detail=True)
    assert [c[0] for c in script.calls] == ["detail"]
    assert result["result"] == "outline_proposal" and result["outline_proposals"] == ["기능 지도에 항목 추가"]
    assert result["verified_commit"] == "" and result["commit"] == git(repo, "rev-parse", "HEAD")
    assert git(repo, "log", "--format=%s", "-1") == f"spec({PROJECT}): detail {FID} c2"  # draft kept
    assert [n.status for n in notices if n.phase == "end"] == ["outline_proposal", "outline_proposal"]
