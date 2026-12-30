"""`spec_feature` child workflow: graph routing for every path, with stub provider nodes.

The copy-back/commit step and the notices are the real ones; only the four provider nodes are
stubs that write into a fake working folder (the node module has its own tests).
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from temporalio import activity
from temporalio.client import WorkflowFailureError
from temporalio.common import RetryPolicy
from temporalio.langgraph import LangGraphPlugin
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from productforge.models import SPEC_FEATURE_GRAPH_NAME, NotifyInput, SpecFeatureInput, SpecFeatureState
from productforge.spec_feature_graph import (
    _commit_feature_after_writer,
    _effective_review_budget,
    _step,
    _steps,
    build_spec_feature_graph,
    can_enter_fix,
    feature_scope_edits,
    has_feature_edits,
    is_scoped,
    route_start,
    scope_mode,
)
from productforge.graph import SPEC_NODE_ACTIVITY_METADATA
from productforge.hc_client import ProviderConnectionLost, ProviderLimitError
from productforge.spec_feature_nodes import _connection_failure, _limit_failure, commit_feature_spec_activity
from productforge.spec_v2_workflows import SpecFeatureWorkflow

from test_spec_feature_nodes import (
    FDIR,
    FDOC,
    FEATURE_DETAILED,
    FEATURE_GAP,
    FEATURE_SKELETON,
    FID,
    FREQ,
    FRULE,
    PROJECT,
    git,
    make_repo,
    workspace_with,
)

FEATURE_SCOPED = (
    "---\n"
    "tags: [구조/요구사항]\n"
    "---\n"
    "# REQ-200: 검색 기본\n"
    "\n"
    "근거: 개요 2장\n"
    "\n"
    "- AC-200-1: 결과를 돌려준다.\n"
    "  - Verify: `true`\n"
    "\n"
    "- AC-200-2: 최신순으로 정렬한다.\n"
    "  - Verify: `true`\n"
)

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
        if text is None:  # unchanged: the committed file, byte for byte
            text = git(self.repo, "show", f"HEAD:{PROJECT}/spec/{FDIR}/{FREQ}") + "\n"
        ws = workspace_with(self.repo.parent / "stub-ws" / str(self._ws), text, extra=extra)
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
        scope = state.get("scope") or {}
        diff_base = str(scope.get("base_commit") or state["diff_base"])
        mode = "diff" if scope or state["diff_base"] else "full"
        update: dict[str, Any] = {
            "verdict": verdict,
            "findings": findings,
            "summary": SUMMARY,
            "needs_human": out.get("needs_human", False),
            "questions": out.get("questions", []),
            "reviewed_commit": head,
            "verified_commit": head if verdict == "pass" else "",
            "review_modes": [*state["review_modes"], mode],
            "diff_base": diff_base or head,
        }
        return update

    async def fix_fn(self, state: SpecFeatureState) -> dict[str, Any]:
        self.note("fix", state)
        cfg = self.fix
        texts = cfg.get("texts")
        if isinstance(texts, list):
            text = texts[min(max(0, int(state["reviews"]) - 1), len(texts) - 1)]
        else:
            text = cfg.get("text", f"{FEATURE_DETAILED}\n수정 {state['reviews']}\n")
        return {
            "workspace": self.workspace(state, text, cfg.get("extra")),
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


async def run_child(env: WorkflowEnvironment, repo: Path, script: Script, *, closed: list[str] | None = None,
                    panes_stay: bool = False, **changes: Any) -> tuple[dict[str, Any], list[NotifyInput]]:
    notices: list[NotifyInput] = []

    @activity.defn(name="v2_close_feature_panes")
    async def close_panes(workflow_id: str) -> None:
        if panes_stay:
            raise RuntimeError("the pane is still there")
        (closed if closed is not None else []).append(workflow_id)

    _counter["n"] += 1
    params = SpecFeatureInput(
        project=PROJECT, feature=FID, cycle=2, worktree=str(repo), branch="wt-demo",
        base_commit=git(repo, "rev-parse", "HEAD"),
        feature_dir=changes.pop("feature_dir", FDIR),
        role_bindings={"spec_draft_full": ["antigravity:neon:xhigh"],
                       "spec_feature_fixer": ["pi:gpt-6.2-sol:high"],
                       "spec_issue_review": ["claude:sonnet-5.6:high"]},
        **changes,
    )
    tq = f"tq-feature-{_counter['n']}"
    async with Worker(
        env.client,
        task_queue=tq,
        workflows=[SpecFeatureWorkflow],
        activities=[recording_notify(notices), commit_feature_spec_activity, close_panes],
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
    repo = make_repo(tmp_path, search_text=FEATURE_SKELETON)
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
    repo = make_repo(tmp_path, search_text=FEATURE_SKELETON)
    script = Script(repo, reviews=[PASS])
    script.detail = {"proposals": ["기능 지도에 항목 추가"]}
    result, notices = await run_child(temporal_env, repo, script, run_detail=True)
    assert [c[0] for c in script.calls] == ["detail"]
    assert result["result"] == "outline_proposal" and result["outline_proposals"] == ["기능 지도에 항목 추가"]
    assert result["verified_commit"] == "" and result["commit"] == git(repo, "rev-parse", "HEAD")
    assert git(repo, "log", "--format=%s", "-1") == f"spec({PROJECT}): detail {FID} c2"  # draft kept
    assert [n.status for n in notices if n.phase == "end"] == ["outline_proposal", "outline_proposal"]


@pytest.mark.asyncio
async def test_managed_detail_with_a_proposal_still_gets_its_review(temporal_env, tmp_path: Path) -> None:
    repo = make_repo(tmp_path, search_text=FEATURE_SKELETON)
    script = Script(repo, reviews=[PASS])
    script.detail = {"proposals": ["공유 계약의 문구를 지워 주세요."]}
    result, _ = await run_child(temporal_env, repo, script, run_detail=True, goal="상세를 채운다.")
    assert script.calls[-1][0] == "review" and result["result"] == "pass"
    assert result["verified_commit"] == git(repo, "rev-parse", "HEAD")
    assert result["outline_proposals"] == ["공유 계약의 문구를 지워 주세요."]


@pytest.mark.asyncio
async def test_first_detail_with_a_proposal_still_gets_its_review(temporal_env, tmp_path: Path) -> None:
    repo = make_repo(tmp_path, search_text=FEATURE_SKELETON)
    script = Script(repo, reviews=[PASS])
    script.detail = {"proposals": ["기능 2의 요구사항에서 이 기준을 연결해 주세요."]}
    result, _ = await run_child(temporal_env, repo, script, run_detail=True, first_detail=True)
    assert script.calls[-1][0] == "review" and result["result"] == "pass"
    assert result["verified_commit"] == git(repo, "rev-parse", "HEAD")
    assert result["outline_proposals"] == ["기능 2의 요구사항에서 이 기준을 연결해 주세요."]


@pytest.mark.asyncio
async def test_a_usage_limit_in_a_feature_is_retried_after_the_named_reset(temporal_env, tmp_path: Path) -> None:
    repo = make_repo(tmp_path, search_text=FEATURE_SKELETON)
    script = Script(repo, reviews=[PASS])
    write, attempts = script.detail_fn, []

    async def limited(state: SpecFeatureState) -> dict[str, Any]:
        attempts.append(activity.info().attempt)
        if len(attempts) == 1:
            raise _limit_failure(ProviderLimitError("limit", timedelta(hours=2, minutes=3)))
        return await write(state)

    script.detail_fn = limited
    result, _ = await run_child(temporal_env, repo, script, run_detail=True)
    assert result["result"] == "pass" and attempts == [1, 2]
    # The time-skipping server ignores the requested delay, so check the request itself.
    assert _limit_failure(ProviderLimitError("limit", timedelta(hours=2))).next_retry_delay == timedelta(hours=2, minutes=1)
    assert _limit_failure(ProviderLimitError("limit")).next_retry_delay == timedelta(minutes=76)


@pytest.mark.asyncio
@pytest.mark.parametrize("last_allowed", [True, False])
async def test_limit_at_the_last_production_attempt(temporal_env, tmp_path, monkeypatch, last_allowed):
    repo = make_repo(tmp_path)
    script = Script(repo, reviews=[PASS])
    write, attempts = script.detail_fn, []
    monkeypatch.setitem(TEST_ACTIVITY_METADATA, "retry_policy", SPEC_NODE_ACTIVITY_METADATA["retry_policy"])

    async def limited(state: SpecFeatureState) -> dict[str, Any]:
        attempts.append(activity.info().attempt)
        if last_allowed and attempts[-1] == 5:
            return await write(state)
        raise _limit_failure(ProviderLimitError("Individual quota reached", timedelta(hours=2, minutes=3, seconds=9)))

    script.detail_fn = limited
    result, notices = await run_child(temporal_env, repo, script, run_detail=True)
    assert attempts == [1, 2, 3, 4, 5]
    assert notices[-1].status == result["result"] == ("pass" if last_allowed else "usage_limited")
    assert result["reviews"] == int(last_allowed)
    assert bool(result["verified_commit"]) == last_allowed


@pytest.mark.asyncio
async def test_a_distant_reset_ends_the_feature_and_keeps_its_committed_draft(temporal_env, tmp_path: Path) -> None:
    repo = make_repo(tmp_path, search_text=FEATURE_SKELETON)
    script = Script(repo, reviews=[PASS])
    script.detail = {"proposals": ["공유 문구를 고쳐 주세요."]}

    async def limited(state: SpecFeatureState) -> dict[str, Any]:
        raise _limit_failure(ProviderLimitError("limit", timedelta(days=3)))

    script.review_fn = limited
    result, notices = await run_child(temporal_env, repo, script, run_detail=True, goal="상세를 채운다.")
    assert result["result"] == "usage_limited" and result["verified_commit"] == ""
    assert result["detail_ran"] and result["outline_proposals"] == ["공유 문구를 고쳐 주세요."]
    assert result["commit"] == git(repo, "rev-parse", "HEAD")
    assert notices[-1].status == "usage_limited"


@pytest.mark.asyncio
@pytest.mark.parametrize("error, reason", [
    # 2026-12-30, pf.lemnosisland.b34: every later attempt found the pane gone.
    (RuntimeError("Previously launched pane p has no adoptable result or live session"), "실행 결과를 확인하지 못해"),
    (_connection_failure(ProviderConnectionLost("fetch failed")), "제공자 연결이 돌아오지 않아"),
])
async def test_a_turn_that_stays_unknown_ends_only_its_feature(temporal_env, tmp_path: Path, error, reason) -> None:
    repo = make_repo(tmp_path)
    script = Script(repo, reviews=[fail()])

    async def lost(state: SpecFeatureState) -> dict[str, Any]:
        raise error

    script.fix_fn, closed = lost, []
    result, notices = await run_child(temporal_env, repo, script, closed=closed)
    assert result["result"] == result["status"] == notices[-1].status == "interrupted"
    assert reason in result["summary"] and str(error) in result["summary"] and result["verified_commit"] == ""
    assert result["reviews"] == 1 and result["findings"]  # what the review said is not lost
    assert result["commit"] == git(repo, "rev-parse", "HEAD") and closed == [result["workflow_id"]]


@pytest.mark.asyncio
async def test_a_feature_whose_pane_may_still_write_stays_unknown(temporal_env, tmp_path: Path) -> None:
    script = Script(make_repo(tmp_path), reviews=[PASS])

    async def lost(state: SpecFeatureState) -> dict[str, Any]:
        raise RuntimeError("no adoptable result")

    script.review_fn = lost
    with pytest.raises(WorkflowFailureError):
        await run_child(temporal_env, script.repo, script, panes_stay=True)


# --- scoped runs (`focused`, `micro`, review-only) -----------------------------------------


def _scoped_plan(
    base: str,
    *,
    mode: str = "focused",
    edits: list[dict[str, Any]] | None = None,
    verify: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "mode": mode,
        "base_commit": base,
        "edits": (
            [
                {
                    "path": f"spec/{FDIR}/{FREQ}",
                    "start": 8,
                    "end": 9,
                    "issue": "REQ-200 검증 기준 보완",
                }
            ]
            if edits is None
            else edits
        ),
        "verify": {FID: "요청 수정 확인"} if verify is None else verify,
    }


@pytest.mark.asyncio
async def test_focused_scoped_detail_skips_find_fix_and_runs_targeted_diff_review_pass(
    temporal_env, tmp_path: Path
) -> None:
    repo = make_repo(tmp_path, search_text=FEATURE_SCOPED)
    base = git(repo, "rev-parse", "HEAD")
    edited = FEATURE_SCOPED.replace("  - Verify: `true`\n\n- AC-200-2", "  - Verify: `pytest -k search`\n\n- AC-200-2")
    script = Script(repo, reviews=[PASS])
    script.detail = {"text": edited}
    result, notices = await run_child(
        temporal_env, repo, script, run_detail=True, scope=_scoped_plan(base, mode="focused")
    )
    assert [c[0] for c in script.calls] == ["detail", "review"]
    assert "find_fix" not in [n.node for n in notices]
    assert result["result"] == "pass" and result["reviews"] == 1 and result["detail_ran"] is True
    assert result["review_modes"] == ["diff"]
    assert result["verified_commit"] == git(repo, "rev-parse", "HEAD") != base
    assert git(repo, "log", "--format=%s", "-1") == f"spec({PROJECT}): detail {FID} c2"
    assert len({n.notice_id for n in notices}) == len(notices)


@pytest.mark.asyncio
async def test_focused_scoped_fix_validates_cumulative_edits_against_scope_base_commit(
    temporal_env, tmp_path: Path
) -> None:
    repo = make_repo(tmp_path, search_text=FEATURE_SCOPED)
    base = git(repo, "rev-parse", "HEAD")
    # Detail replaces lines 8..9 with 3 lines (shifting later line numbers in HEAD), keeping lines 1..7 and 10..12 intact.
    after_detail = (
        "---\n"
        "tags: [구조/요구사항]\n"
        "---\n"
        "# REQ-200: 검색 기본\n"
        "\n"
        "근거: 개요 2장\n"
        "\n"
        "- AC-200-1: 결과를 돌려준다.\n"
        "  - Verify: `pytest -k search`\n"
        "  - 비고: 빈 입력 허용\n"
        "\n"
        "- AC-200-2: 최신순으로 정렬한다.\n"
        "  - Verify: `true`\n"
    )
    # Fix updates only inside the same admitted region (cumulative against `base`).
    after_fix = after_detail.replace("빈 입력 허용", "빈 입력 시 빈 목록 반환")
    script = Script(repo, reviews=[fail("빈 입력 기준 구체화 필요"), PASS])
    script.detail = {"text": after_detail}
    script.fix = {"text": after_fix}
    result, notices = await run_child(
        temporal_env, repo, script, run_detail=True, review_budget=3, scope=_scoped_plan(base, mode="focused")
    )
    assert [c[0] for c in script.calls] == ["detail", "review", "fix", "review"]
    assert "find_fix" not in [n.node for n in notices]
    assert result["result"] == "pass" and result["reviews"] == 2
    assert result["review_modes"] == ["diff", "diff"]
    assert result["verified_commit"] == git(repo, "rev-parse", "HEAD")
    assert git(repo, "log", "--format=%s", "-2").splitlines() == [
        f"spec({PROJECT}): fix {FID} c2 r1",
        f"spec({PROJECT}): detail {FID} c2",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["detail", "fix"])
async def test_focused_scoped_unrelated_write_is_rejected_before_copy_and_commit(
    temporal_env, tmp_path: Path, where: str
) -> None:
    repo = make_repo(tmp_path, search_text=FEATURE_SCOPED)
    base = git(repo, "rev-parse", "HEAD")
    in_scope = FEATURE_SCOPED.replace("  - Verify: `true`\n\n- AC-200-2", "  - Verify: `pytest -k search`\n\n- AC-200-2")
    out_of_scope = in_scope.replace("최신순으로 정렬한다.", "무단으로 바꾼 정렬 규칙.")
    script = Script(repo, reviews=[fail("추가 보완 필요"), PASS])
    if where == "detail":
        script.detail = {"text": out_of_scope}
    else:
        script.detail = {"text": in_scope}
        script.fix = {"text": out_of_scope}
    result, notices = await run_child(
        temporal_env, repo, script, run_detail=True, review_budget=3, scope=_scoped_plan(base, mode="focused")
    )
    assert result["result"] == "scope_violation" and result["verified_commit"] == ""
    assert "find_fix" not in [c[0] for c in script.calls]
    assert git(repo, "status", "--porcelain") == ""
    on_disk = (repo / PROJECT / "spec" / FDIR / FREQ).read_text(encoding="utf-8")
    assert "무단으로 바꾼 정렬 규칙." not in on_disk
    if where == "detail":
        assert [c[0] for c in script.calls] == ["detail"]
        assert git(repo, "rev-parse", "HEAD") == base
    else:
        assert [c[0] for c in script.calls] == ["detail", "review", "fix"]
        assert git(repo, "log", "--format=%s", "-1") == f"spec({PROJECT}): detail {FID} c2"
    assert [n.status for n in notices if n.phase == "end"][-2:] == ["scope_violation", "scope_violation"]


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict,run_detail", [("pass", False), ("fail", False), ("fail", True)])
async def test_review_only_scoped_child_starts_at_review_and_failure_writes_nothing(
    temporal_env, tmp_path: Path, verdict: str, run_detail: bool
) -> None:
    repo = make_repo(tmp_path, search_text=FEATURE_SCOPED)
    base = git(repo, "rev-parse", "HEAD")
    plan = _scoped_plan(base, mode="focused", edits=[], verify={FID: "공유 계약 변경 영향 확인"})
    script = Script(repo, reviews=[PASS if verdict == "pass" else fail("공유 계약 불일치")])
    result, notices = await run_child(
        temporal_env, repo, script, run_detail=run_detail, review_budget=5, scope=plan
    )
    assert [c[0] for c in script.calls] == ["review"]
    assert "find_fix" not in [n.node for n in notices]
    assert "fix" not in [n.node for n in notices]
    assert result["detail_ran"] is False and result["reviews"] == 1
    assert git(repo, "rev-parse", "HEAD") == base
    assert git(repo, "status", "--porcelain") == ""
    if verdict == "pass":
        assert result["result"] == "pass" and result["verified_commit"] == base
    else:
        assert result["result"] == "budget_exhausted" and result["verified_commit"] == ""
        assert result["findings"] and result["findings"][0]["text"] == "공유 계약 불일치"


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", [1, 5])
async def test_micro_scoped_child_runs_one_edit_one_review_and_failure_does_not_broaden(
    temporal_env, tmp_path: Path, budget: int
) -> None:
    repo = make_repo(tmp_path, search_text=FEATURE_SCOPED)
    base = git(repo, "rev-parse", "HEAD")
    edited = FEATURE_SCOPED.replace("  - Verify: `true`\n\n- AC-200-2", "  - Verify: `pytest -k search`\n\n- AC-200-2")
    script = Script(repo, reviews=[fail("범위 밖 변경 필요")])
    script.detail = {"text": edited}
    result, notices = await run_child(
        temporal_env,
        repo,
        script,
        run_detail=True,
        review_budget=budget,
        scope=_scoped_plan(base, mode="micro"),
    )
    assert [c[0] for c in script.calls] == ["detail", "review"]
    assert "find_fix" not in [n.node for n in notices]
    assert "fix" not in [n.node for n in notices]
    assert result["result"] == "budget_exhausted" and result["reviews"] == 1
    assert result["verified_commit"] == "" and result["findings"]
    assert git(repo, "log", "--format=%s", "-1") == f"spec({PROJECT}): detail {FID} c2"


def test_legacy_route_helpers_preserve_behavior_without_scope_key() -> None:
    legacy: dict[str, Any] = {
        "project": PROJECT,
        "feature": FID,
        "run_detail": False,
        "review_budget": 5,
    }
    assert "scope" not in legacy
    assert scope_mode(legacy) == "" and is_scoped(legacy) is False
    assert route_start(legacy) == "find_fix"  # type: ignore[arg-type]
    assert can_enter_fix(legacy) is True
    assert _steps(legacy) == 3 and _step(legacy, "find_fix") == 1  # type: ignore[arg-type]

    legacy_detail = {**legacy, "run_detail": True}
    assert route_start(legacy_detail) == "detail"  # type: ignore[arg-type]
    assert _steps(legacy_detail) == 4 and _step(legacy_detail, "review") == 3  # type: ignore[arg-type]


def test_feature_scope_edits_directory_allowlist() -> None:
    edits = [
        {"path": f"spec/{FDIR}/{FDOC}", "start": 1, "end": 2, "issue": "overview"},
        {"path": f"spec/{FDIR}/{FREQ}", "start": 4, "end": 5, "issue": "req"},
        {"path": f"spec/{FDIR}/{FRULE}", "start": 2, "end": 3, "issue": "rule"},
        {"path": f"{PROJECT}/spec/{FDIR}/기준/기준-2-02-새규칙.md", "start": 1, "end": 1, "issue": "new"},
        {"path": "spec/기능/1-인증/1-인증.md", "start": 1, "end": 1, "issue": "sibling"},
        {"path": "spec/기능/other.md", "start": 1, "end": 1, "issue": "flat"},
        {"path": "spec/기능/3-기타/REQ-300-기타.md", "start": 1, "end": 1, "issue": "other"},
        {"path": f"other/spec/{FDIR}/{FDOC}", "start": 1, "end": 1, "issue": "wrong proj"},
        {"path": "spec/용어.md", "start": 1, "end": 1, "issue": "shared"},
        {"path": f"spec/{FDIR}/", "start": 1, "end": 1, "issue": "dir only"},
        {"path": f"spec/{FDIR}/../1-인증/1-인증.md", "start": 1, "end": 1, "issue": "traversal"},
    ]
    scope = {"mode": "focused", "base_commit": "a" * 40, "edits": edits, "verify": {FID: "check"}}

    # Only documents of the feature directory, with and without the <project>/ prefix.
    assert [e["issue"] for e in feature_scope_edits(scope, FID, PROJECT, feature_dir=FDIR)] == [
        "overview", "req", "rule", "new",
    ]
    assert [e["issue"] for e in feature_scope_edits(scope, FID, feature_dir=FDIR)] == [
        "overview", "req", "rule",
    ]


def test_route_helpers_with_a_scope() -> None:
    detail_edit = {"path": f"spec/{FDIR}/{FRULE}", "start": 1, "end": 2, "issue": "fix"}
    shared_edit = {"path": "spec/용어.md", "start": 1, "end": 2, "issue": "shared"}

    state_scoped: dict[str, Any] = {
        "project": PROJECT,
        "feature": FID,
        "feature_dir": FDIR,
        "run_detail": True,
        "review_budget": 4,
        "scope": {
            "mode": "focused",
            "base_commit": "a" * 40,
            "edits": [detail_edit],
            "verify": {FID: "recheck"},
        },
    }
    assert has_feature_edits(state_scoped) is True
    assert can_enter_fix(state_scoped) is True
    assert route_start(state_scoped) == "detail"  # type: ignore[arg-type]
    assert _steps(state_scoped) == 3 and _step(state_scoped, "feature_detail") == 1  # type: ignore[arg-type]
    assert _effective_review_budget(state_scoped) == 4

    # Micro scope still disallows fix and caps budget at 1 even with feature edits.
    state_micro = {**state_scoped, "scope": {**state_scoped["scope"], "mode": "micro"}}
    assert has_feature_edits(state_micro) is True
    assert can_enter_fix(state_micro) is False
    assert _effective_review_budget(state_micro) == 1

    # Shared-only edit in focused scope routes straight to review.
    state_review_only = {
        **state_scoped,
        "scope": {"mode": "focused", "base_commit": "a" * 40, "edits": [shared_edit], "verify": {FID: "impact"}},
    }
    assert has_feature_edits(state_review_only) is False
    assert can_enter_fix(state_review_only) is False
    assert route_start(state_review_only) == "review"  # type: ignore[arg-type]
    assert _steps(state_review_only) == 2 and _effective_review_budget(state_review_only) == 1  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_commit_feature_after_writer_scope_violation_message(monkeypatch) -> None:
    from productforge import spec_feature_graph as sfg

    async def fake_execute_activity(name, arg, **kwargs):
        return {
            "scope_violation": True,
            "violating_files": ["other.md"],
        }

    monkeypatch.setattr(sfg.workflow, "execute_activity", fake_execute_activity)
    base_state: dict[str, Any] = {
        "worktree": "/tmp/wt",
        "project": PROJECT,
        "feature": FID,
        "cycle": 1,
        "reviews": 0,
        "workspace": "/tmp/ws",
        "findings": [],
        "commit": "a" * 40,
    }
    out = await _commit_feature_after_writer(base_state, "detail", 0)  # type: ignore[arg-type]
    assert out["status"] == "scope_violation"
    msg = out["findings"][-1]["text"]
    assert "<n>-<이름>.md, REQ-<m>-<이름>.md, 기준/기준-<n>-<nn>-<이름>.md" in msg
    assert f"work/{FID}.md" not in msg

    async def fake_detail_violation(name, arg, **kwargs):
        return {
            "scope_violation": True,
            "violating_files": [FDOC],
            "violation_detail": "out of span",
        }

    monkeypatch.setattr(sfg.workflow, "execute_activity", fake_detail_violation)
    scoped_state = {
        **base_state,
        "feature_dir": FDIR,
        "scope": {
            "mode": "focused",
            "base_commit": "a" * 40,
            "edits": [{"path": f"spec/{FDIR}/{FDOC}", "start": 1, "end": 2, "issue": "edit"}],
            "verify": {FID: "check"},
        },
    }
    out_detail = await _commit_feature_after_writer(scoped_state, "fix", 1)  # type: ignore[arg-type]
    assert "<n>-<이름>.md, REQ-<m>-<이름>.md, 기준/기준-<n>-<nn>-<이름>.md" in out_detail["findings"][-1]["text"]
    assert "out of span" in out_detail["findings"][-1]["text"]
