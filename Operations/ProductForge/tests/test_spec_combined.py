"""Combined parent + real child checks (#38/#39/#40).

The Cycle Work method, the real `SpecFeatureWorkflow` with the real `spec_feature` graph, the
real node functions (workspaces, prompts, review pins, copy-back commits, provider slots) and the
real merge/gate Activities all run. Only the outer layers are fakes: `FakeHc` panes that answer from
a script (each pane is a hub entry keyed by name, so replay and reconcile see live/finished panes),
and the Opus integrated review Activity.
"""

from __future__ import annotations

import asyncio
import collections
import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable

import pytest
from temporalio.langgraph import LangGraphPlugin
from temporalio.worker import Worker

import productforge.config as pf_config
from productforge import gate, source_pin, specs
from productforge import spec_feature_nodes as nodes
from productforge import spec_v2_activities as v2act
from productforge.hc_client import run_interactive_node
from productforge.models import SPEC_FEATURE_GRAPH_NAME
from productforge.spec_feature_graph import build_spec_feature_graph
from productforge.spec_feature_nodes import commit_feature_spec_activity, update_feature_source_map_activity
from productforge.spec_v2_workflows import SpecFeatureWorkflow
from productforge.work_workflow import WorkRunWorkflow
from conftest import FakeHc
from test_spec_v2_workflows import (  # pytest loads these modules from the same tests/ directory
    PARENT_ACTIVITIES, CycleHarness, commit, direction, git, project, put, temporal_env,
)

pytestmark = pytest.mark.asyncio(loop_scope="module")
SUMMARY = "작업을 마쳤습니다."
NODE_HARNESS = {"detail": "antigravity", "find_fix": "pi", "fix": "pi", "feature_review": "claude"}
PASS = {"verdict": "pass", "findings": []}


def node_of(cwd: Path) -> tuple[str, int]:
    node, _, number = cwd.name.rpartition("_r")
    return node, int(number)


def feature_of(cwd: Path) -> str:
    """The feature a node workspace belongs to; `work/` is the feature directory itself."""
    return cwd.parent.parent.name.rsplit(".feature.", 1)[1].rsplit(".n", 1)[0]  # child effect id


def requirements_of(cwd: Path) -> Path:
    return cwd / "work" / "requirements.md"


def fail(text: str = "기준이 부족합니다.") -> dict[str, Any]:
    return {"verdict": "fail", "findings": [{"severity": "medium", "requirement": "REQ-0", "text": text}]}


class Behavior:
    """What the fake providers do; each knob is set by the scenario before the cycle starts."""

    def __init__(self) -> None:
        self.delay = 0.01
        self.reviews: dict[str, list[dict[str, Any]]] = {}  # fid -> verdict per review number
        self.barrier: dict[str, int] = {}                     # node -> panes that must overlap
        self.hold: set[tuple[str, str]] = set()               # (fid, node) that never answers (crash)
        self.crashed = asyncio.Event()
        self.after_review: dict[str, Callable[[Path], None]] = {}
        self.edit_fn: dict[str, Callable[[str, str, int], str]] = {}
        self.extra_files: dict[tuple[str, str], dict[str, str]] = {}  # (fid, node) -> work/-relative writes
        self.questions: dict[str, list[dict[str, Any]]] = {}  # fid -> blocking questions its review raises
        self.sent: list[tuple[str, str, int]] = []            # (fid, node, round) per prompt sent
        self.inflight: set[str] = set()
        self.peak_inflight = 0
        self.at_node: dict[str, set[str]] = collections.defaultdict(set)
        self.peak_at_node: collections.Counter[str] = collections.Counter()
        self.arrived: dict[str, set[str]] = collections.defaultdict(set)
        self.released: dict[str, asyncio.Event] = collections.defaultdict(asyncio.Event)
        self.prompts: dict[tuple[str, str, int], str] = {}

    async def respond(self, cwd: Path) -> None:
        node, number = node_of(cwd)
        fid = feature_of(cwd)
        self.sent.append((fid, node, number))
        run_dir = cwd.parent.parent
        self.prompts[(fid, node, number)] = (run_dir / "prompts" / f"{node}_r{number}.md").read_text(encoding="utf-8")
        await asyncio.sleep(self.delay)
        if (fid, node) in self.hold:
            self.crashed.set()
            await asyncio.sleep(3600)
        if node in self.barrier:
            self.arrived[node].add(fid)
            if len(self.arrived[node]) >= self.barrier[node]:
                self.released[node].set()
            await asyncio.wait_for(self.released[node].wait(), timeout=20)
        text = requirements_of(cwd).read_text(encoding="utf-8")
        req = re.search(r"## REQ-(\d+)", text).group(1)  # type: ignore[union-attr]
        result: dict[str, Any]
        if node in ("detail", "fix"):
            if fid in self.edit_fn:
                text = self.edit_fn[fid](text, node, number)
            else:
                count = len(re.findall(rf"AC-{req}-\d+:", text))
                text += f"- AC-{req}-{count + 1}: {node} 보강 {number}\n  - Verify: 테스트\n"
            requirements_of(cwd).write_text(text, encoding="utf-8")
            for name, content in self.extra_files.get((fid, node), {}).items():
                (cwd / "work" / name).write_text(content, encoding="utf-8")
            result = {"summary": SUMMARY, "needs_human": False, "questions": []}
            if node == "detail":
                directives = re.findall(r"D-\d+/D\d+", (cwd / "ctx" / "directions.md").read_text(encoding="utf-8")
                                        if (cwd / "ctx" / "directions.md").exists() else "")
                result.update(outline_proposals=[], adjustments=[
                    {"directive": item, "status": "applied", "reason": "반영했습니다"} for item in dict.fromkeys(directives)])
            else:
                result["addressed"] = []
        elif node == "find_fix":
            result = {"summary": SUMMARY, "issues": [], "needs_human": False, "questions": []}
        else:
            plan = self.reviews.get(fid) or [PASS]
            verdict = plan[min(number - 1, len(plan) - 1)]
            findings = [{**item, "requirement": f"REQ-{req}"} for item in verdict["findings"]]
            asked = self.questions.get(fid, [])
            result = {"summary": SUMMARY, "verdict": "fail" if asked else verdict["verdict"], "findings": findings,
                      "needs_human": bool(asked), "questions": asked}
            if fid in self.after_review:
                self.after_review[fid](cwd)
        path = cwd / "result" / f"{node}_r{number}.json"
        path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


class Hub(FakeHc):
    """One in-memory pane table shared by every node of every feature (survives a Worker restart)."""

    def __init__(self, behavior: Behavior) -> None:
        super().__init__(boot_status={"app": "fake", "state": "idle"})
        self.behavior = behavior
        self.cwds: dict[str, Path] = {}
        self.live: dict[str, set[str]] = collections.defaultdict(set)
        self.peak_live: collections.Counter[str] = collections.Counter()
        self.launch_count: collections.Counter[str] = collections.Counter()

    async def run_bg(self, name: str, cwd: Path, command: list[str]) -> dict[str, Any]:
        info = await super().run_bg(name, cwd, command)
        self.cwds[name] = Path(cwd)
        self.launch_count[name] += 1
        harness = NODE_HARNESS[node_of(Path(cwd))[0]]
        self.live[harness].add(name)
        self.peak_live[harness] = max(self.peak_live[harness], len(self.live[harness]))
        return info

    def _drop(self, pane: str) -> None:
        for panes in self.live.values():
            panes.discard(pane)

    async def kill(self, pane: str) -> None:
        self._drop(pane)
        await super().kill(pane)

    async def rm(self, pane: str) -> None:
        self._drop(pane)
        await super().rm(pane)

    async def send(self, pane: str, text: str, *, wait: bool = False, timeout: int = 20):
        await self.behavior.respond(self.cwds[pane])
        return await super().send(pane, text, wait=wait, timeout=timeout)


class RealChildHarness(CycleHarness):
    """The parent harness of test_spec_v2_workflows, with the real feature child instead of the stub."""

    def worker(self, **kwargs: Any) -> Worker:  # type: ignore[override]
        return Worker(
            self.env.client, task_queue=self.queue, workflows=[WorkRunWorkflow, SpecFeatureWorkflow],
            activities=[*PARENT_ACTIVITIES, *self.work_activities(), commit_feature_spec_activity,
                        update_feature_source_map_activity, self.notice, self.review],
            plugins=[LangGraphPlugin(graphs={SPEC_FEATURE_GRAPH_NAME: build_spec_feature_graph()})],
            **kwargs,
        )


class Rig:
    def __init__(self, harness: RealChildHarness, behavior: Behavior, hub: Hub) -> None:
        self.harness, self.behavior, self.hub = harness, behavior, hub
        self.repo = harness.repo

    def sends(self, node: str) -> set[str]:
        return {fid for fid, name, _ in self.behavior.sent if name == node}

    def merges(self, since: str) -> list[str]:
        return git(self.repo, "log", "--first-parent", "--merges", "--reverse", "--format=%P", f"{since}..HEAD").splitlines()

    def reset(self) -> None:
        self.behavior.sent.clear()
        self.hub.launch_count.clear()


@pytest.fixture
def make_rig(temporal_env, tmp_path, monkeypatch, request):
    def build(features: list[str]) -> Rig:
        behavior = Behavior()
        hub = Hub(behavior)
        monkeypatch.setattr(pf_config, "repo_root", lambda: tmp_path)
        monkeypatch.setattr(v2act, "repo_root", lambda: tmp_path)
        monkeypatch.setattr(nodes, "HcClient", lambda: hub)

        async def provider(*args: Any, **kwargs: Any) -> dict[str, Any]:
            kwargs.setdefault("slot_poll", 0.02)
            kwargs.setdefault("trust_settle_delay", 0)
            fid = feature_of(Path(kwargs["cwd"]))
            behavior.inflight.add(fid)
            behavior.peak_inflight = max(behavior.peak_inflight, len(behavior.inflight))
            node = kwargs["node"]
            behavior.at_node[node].add(fid)
            behavior.peak_at_node[node] = max(behavior.peak_at_node[node], len(behavior.at_node[node]))
            try:
                return await run_interactive_node(*args, **kwargs)
            finally:
                behavior.at_node[node].discard(fid)
                behavior.inflight.discard(fid)

        monkeypatch.setattr(nodes, "run_interactive_node", provider)
        repo = project(tmp_path, features)
        return Rig(RealChildHarness(temporal_env, repo, request.node.name[-40:].replace("_", "-")), behavior, hub)

    return build


FEATURES8 = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel"]


async def test_eight_features_cap_concurrency_at_the_admitted_team_limit(make_rig):
    rig = make_rig(FEATURES8)
    rig.behavior.delay = 0.2  # long enough that concurrent children overlap at Detail and find_fix
    rig.behavior.barrier["find_fix"] = 4  # four concurrent children overlap
    approval = git(rig.repo, "rev-parse", "HEAD")
    async with rig.harness.worker():
        result = await rig.harness.cycle(1)
    assert rig.behavior.peak_inflight == 4
    assert rig.behavior.peak_at_node["detail"] <= 4
    assert rig.hub.peak_live["antigravity"] <= 4
    assert rig.hub.peak_live["pi"] == 4
    # every feature used exactly one review of a budget of 5 and merged in exact index order
    assert [result["features"][f]["reviews"] for f in FEATURES8] == [1] * 8
    assert all(count == 1 for count in rig.hub.launch_count.values())
    assert result["merged"] == FEATURES8 and result["gate"]["ready"] and result["decision"] == "converged"
    verified = [result["features"][f]["verified_commit"] for f in FEATURES8]
    assert [line.split()[1] for line in rig.merges(approval)] == verified
    assert all(result["features"][f]["detail_ran"] and result["features"][f]["review_modes"] == ["full"]
               for f in FEATURES8)
    assert not (rig.hub.live["antigravity"] | rig.hub.live["pi"] | rig.hub.live["claude"])


async def test_worker_restart_mid_cycle_adopts_results_and_never_duplicates_panes_or_merges(make_rig):
    features = ["alpha", "bravo", "charlie", "delta"]
    rig = make_rig(features)
    rig.behavior.hold.add(("charlie", "find_fix"))
    approval = git(rig.repo, "rev-parse", "HEAD")
    handle = await rig.harness.env.client.start_workflow(
        WorkRunWorkflow.run, rig.harness.params(1), id=f"{rig.harness.queue}-c1", task_queue=rig.harness.queue)
    async with rig.harness.worker(graceful_shutdown_timeout=timedelta(0), max_cached_workflows=0):
        await asyncio.wait_for(rig.behavior.crashed.wait(), timeout=60)
    # The first Worker is gone while charlie's find_fix pane is still live and other nodes already answered.
    # (It ran without a sticky workflow cache so the second Worker takes the workflow tasks over at once.)
    assert [pane for pane, path in rig.hub.cwds.items()
            if pane in rig.hub.panes and path.name == "find_fix_r1" and feature_of(path) == "charlie"]
    answered = {entry for entry in rig.behavior.sent}
    rig.behavior.hold.clear()
    async with rig.harness.worker():
        result = await asyncio.wait_for(handle.result(), timeout=120)
    assert result["merged"] == features and result["gate"]["ready"]
    assert all(count == 1 for count in rig.hub.launch_count.values()), rig.hub.launch_count
    # an answered node is never prompted again after the restart
    after = collections.Counter(rig.behavior.sent)
    assert all(after[entry] == 1 for entry in answered if entry[:2] != ("charlie", "find_fix"))
    assert len(rig.merges(approval)) == len(features)
    assert [result["features"][f]["reviews"] for f in features] == [1] * 4
    assert git(rig.repo, "status", "--porcelain") == ""


async def test_new_full_write_cycle_then_narrow_followup_with_carry_and_answered_adr(make_rig):
    features = ["auth", "search", "billing", "help"]
    rig = make_rig(features)
    rig.behavior.reviews["search"] = [fail("검색 조건이 모호합니다.")]  # never converges: budget of 2 reviews
    rig.behavior.questions["billing"] = [{"requirement": "REQ-300", "text": "청구 주기는 어떻게 되나요?", "blocking": True}]
    async with rig.harness.worker():
        first = await rig.harness.cycle(1, review_budget=2)
        # a new project's first Detail writes every feature in write-everything mode
        assert rig.sends("detail") == set(features)
        assert first["detail"]["scope"] == features and first["merged"] == ["auth", "help"]
        assert first["features"]["search"]["result"] == "budget_exhausted" and first["features"]["search"]["reviews"] == 2
        assert first["features"]["billing"]["result"] == "needs_human" and first["question_ids"] == ["Q-1"]
        assert "search 기본" not in (rig.repo / "demo/spec/features/search/requirements.md").read_text()
        assert git(rig.repo, "rev-parse", first["features"]["search"]["branch"])  # failed draft kept, never merged
        main_search = (rig.repo / "demo/spec/features/search/requirements.md").read_text()
        assert "detail 보강" not in main_search and "detail 보강" not in (rig.repo / "demo/spec/features/billing/requirements.md").read_text()

        # The owner answers billing's question; its ADR is accepted.
        qpath = rig.repo / "demo/questions/Q-1.md"
        qpath.write_text(qpath.read_text().replace("status: open", "status: answered").replace("answer: null", "answer: 매월 청구"))
        put(rig.repo, "demo/decisions/ADR-1.md", "---\nstatus: accepted\ncontext: 청구 주기 미정\ndecision: 매월 정산한다\n"
            "consequences: 연간 결제는 제외\nsource_question: questions/Q-1.md\n---\n# ADR-1: 청구 주기\n")
        commit(rig.repo, "demo/questions", "demo/decisions")
        rig.reset()
        rig.behavior.reviews.clear()
        rig.behavior.questions.clear()
        second = await rig.harness.cycle(2, review_budget=2)
    # Narrow follow-up: Detail only for the carried feature and the ADR-mapped feature, never for the rest.
    assert rig.sends("detail") == {"search", "billing"}
    assert second["detail"]["scope"] == ["search", "billing"]
    assert second["detail"]["reasons"]["billing"] == ["ADR-1 반영"]
    assert "ADR-1 반영" not in second["detail"]["reasons"]["search"]
    assert second["inputs"]["carried_from"] == "C-1"
    assert second["inputs"]["answered"] == [{"question": "Q-1", "requirement": "REQ-300", "feature": "billing", "adr": "ADR-1"}]
    # features that already passed and are unchanged are not verified again
    assert rig.sends("find_fix") == {"search", "billing"} == rig.sends("feature_review")
    # the isolated billing Detail got the ADR text itself, not a path it cannot open
    prompt = rig.behavior.prompts[("billing", "detail", 1)]
    assert "Decision: 매월 정산한다" in prompt and "Consequences: 연간 결제는 제외" in prompt
    assert "Owner answer: 매월 청구" in prompt and "decisions/ADR-1.md" not in prompt
    assert second["merged"] == ["search", "billing"]
    assert second["features"]["billing"]["basis"].startswith("sha256:")


async def test_verify_only_cycle_runs_no_detail_and_a_failed_review_continues_in_diff_mode(make_rig):
    features = ["auth", "search", "billing"]
    rig = make_rig(features)
    async with rig.harness.worker():
        first = await rig.harness.cycle(1)
        assert first["merged"] == features
        # An owner outline edit touches only search's requirements; its first review in this cycle fails once.
        path = "demo/spec/features/search/requirements.md"
        put(rig.repo, path, (rig.repo / path).read_text() + "- AC-200-9: 수동 수정\n  - Verify: 확인\n")
        commit(rig.repo, path)
        rig.reset()
        rig.behavior.reviews["search"] = [fail(), PASS]
        second = await rig.harness.cycle(2)
    assert second["detail"]["skipped"] and second["detail"]["scope"] == []
    assert second["detail"]["changed_features"] == ["search"]
    assert rig.sends("detail") == set() and rig.sends("find_fix") == {"search"} == rig.sends("feature_review")
    assert rig.sends("fix") == {"search"}
    record = second["features"]["search"]
    assert record["detail_ran"] is False and record["reviews"] == 2
    assert record["review_modes"] == ["full", "diff"]  # the edited file has no valid baseline; the re-review diffs
    assert second["merged"] == ["search"]
    assert any(n.status == "skipped" and not n.thread for n in rig.harness.notices)


async def test_fact_edit_reverifies_its_owner_and_linked_features_only(make_rig):
    features = ["auth", "search", "billing"]
    rig = make_rig(features)
    fact = "demo/spec/features/auth/facts.md"
    text = "# 사실\n\n### F-1\n**세션 기한.** 한 시간 동안 유지합니다.\n"
    put(rig.repo, fact, text)
    for fid, link in (("auth", "facts.md"), ("search", "../auth/facts.md")):
        req = f"demo/spec/features/{fid}/requirements.md"
        put(rig.repo, req, (rig.repo / req).read_text() + f"\n[세션 기한]({link}#f-1)을 확인합니다.\n")
    commit(rig.repo, "demo/spec")
    async with rig.harness.worker():
        first = await rig.harness.cycle(1)
        assert first["merged"] == features and first["gate"]["ready"]
        put(rig.repo, fact, text.replace("한 시간", "두 시간"))
        commit(rig.repo, fact)
        rig.reset()
        second = await rig.harness.cycle(2)
    assert rig.sends("detail") == set()
    assert rig.sends("find_fix") == {"auth", "search"} == rig.sends("feature_review")
    assert all(second["features"][f]["review_modes"] == ["full"] for f in ("auth", "search"))
    assert all(second["features"][f]["basis"] != first["features"][f]["basis"] for f in ("auth", "search"))
    assert second["merged"] == ["auth", "search"] and "billing" not in second["features"] and second["gate"]["ready"]


async def test_failed_draft_is_not_merged_and_partial_adjust_stays_queued(make_rig):
    features = ["auth", "search", "billing"]
    rig = make_rig(features)
    direction(rig.repo, "D-3", "adjust", "queued")
    rig.behavior.reviews["billing"] = [fail()]
    main = git(rig.repo, "rev-parse", "HEAD")
    async with rig.harness.worker():
        result = await rig.harness.cycle(1, adjustments=["D-3"], review_budget=2)
    assert result["merged"] == ["auth", "search"]
    assert result["features"]["billing"]["result"] == "budget_exhausted"
    assert "보강" not in (rig.repo / "demo/spec/features/billing/requirements.md").read_text()
    assert git(rig.repo, "rev-parse", result["features"]["billing"]["branch"]) != main
    assert result["adjustments_status"]["D-3"]["status"] == "queued"
    assert result["adjustments_status"]["D-3"]["features"]["auth"] == "applied"
    assert specs.parse_directions(rig.repo / "demo")[-1]["status"] == "queued"
    assert not result["gate"]["ready"] and result["decision"] != "converged"


async def test_branch_tip_moved_after_verification_is_refused_at_merge(make_rig):
    features = ["auth", "search"]
    rig = make_rig(features)

    def move_tip(cwd: Path) -> None:
        worktree = next(path for path in rig.repo.parent.glob("**/search-c1") if path.is_dir())
        git(worktree, "commit", "--allow-empty", "-m", "after verification")

    rig.behavior.after_review["search"] = move_tip
    async with rig.harness.worker():
        result = await rig.harness.cycle(1)
    assert result["merged"] == ["auth"]
    assert result["features"]["search"]["result"] == "conflict"
    assert "tip moved after verification" in result["features"]["search"]["findings"][0]["text"].lower()
    assert "after verification" not in git(rig.repo, "log", "--format=%s")


async def test_gate_rejects_an_integrated_review_digest_mismatch_on_real_children(make_rig):
    rig = make_rig(["auth", "search"])
    rig.harness.wrong_digest = True
    async with rig.harness.worker():
        result = await rig.harness.cycle(1)
    assert result["merged"] == ["auth", "search"]
    assert not result["gate"]["ready"] and any("digest" in failure for failure in result["gate"]["failures"])
    assert result["decision"] != "converged"
    assert gate.spec_digest(rig.repo / "demo") == rig.harness.reviews[0].digest


async def test_scoped_cycle_reuses_old_approval_passes_after_shared_rule_edit_and_runs_one_child(make_rig, tmp_path):
    features = ["auth", "search", "billing"]
    rig = make_rig(features)
    upstream = tmp_path / "target-source"
    upstream.mkdir()
    git(upstream, "init", "-b", "main")
    git(upstream, "config", "user.name", "test")
    git(upstream, "config", "user.email", "test@example.invalid")
    (upstream / "src").mkdir()
    a, b = "src/a.py", "src/b.py"
    put(upstream, a, "# a\n")
    put(upstream, b, "# b\n")
    commit(upstream, a, b)
    source = {"repo": str(upstream), "commit": git(upstream, "rev-parse", "HEAD"), "paths": ["src"]}
    for fid in ("search", "billing"):
        source_pin.update_source_map("demo", fid, source, [a, b], updated_by="first", root=tmp_path)

    async with rig.harness.worker():
        first = await rig.harness.cycle(1, source=source)
        assert first["merged"] == features and first["decision"] == "converged"
        for fid in ("search", "billing"):
            reordered = source_pin.update_source_map("demo", fid, source, [b], updated_by="review", root=tmp_path)
            assert reordered["paths"] == [b, a]

        shared = "demo/spec/contracts/index.md"
        put(
            rig.repo,
            shared,
            (rig.repo / shared).read_text(encoding="utf-8")
            + "\n- **인증 토큰 규칙**: 만료 토큰은 거부합니다. 소유: auth.\n",
        )
        commit(rig.repo, shared)
        direction(rig.repo, "D-4", "outline_approve", "confirmed")
        base = git(rig.repo, "rev-parse", "HEAD")

        rig.reset()
        rig.harness.reviews.clear()
        rig.behavior.edit_fn["auth"] = lambda text, _node, _n: text.replace(
            "- AC-100-1: 정상입니다.",
            "- AC-100-1: 인증 토큰 규칙을 준수합니다.",
            1,
        )
        scope = {
            "mode": "focused",
            "base_commit": base,
            "edits": [
                {
                    "path": "spec/features/auth/requirements.md",
                    "start": 4,
                    "end": 5,
                    "issue": "AC-100-1에 인증 토큰 규칙을 반영한다.",
                }
            ],
            "verify": {"auth": "공유 계약 변경 반영 확인"},
        }
        second = await rig.harness.cycle(2, outline_approval="D-4", scope=scope, source=source)

    assert set(second["features"]) == {"auth"}
    assert rig.sends("feature_review") == {"auth"}
    assert rig.sends("detail") == {"auth"}
    assert not rig.sends("find_fix")
    assert second["features"]["auth"]["review_modes"] == ["diff"]
    assert second["merged"] == ["auth"]
    assert len(rig.harness.reviews) == 1
    assert rig.harness.reviews[0].scope == scope
    assert second["gate"] == {"ready": True, "failures": []}
    assert second["decision"] == "converged"


async def test_scoped_micro_skips_integrated_review_and_halts_when_unrelated_pass_is_missing(make_rig):
    features = ["auth", "search", "billing"]
    rig = make_rig(features)
    rig.behavior.reviews["billing"] = [fail("청구 기준이 부족합니다.")]
    async with rig.harness.worker():
        first = await rig.harness.cycle(1, review_budget=1)
        assert first["merged"] == ["auth", "search"]
        assert first["features"]["billing"]["result"] == "budget_exhausted"

        base = git(rig.repo, "rev-parse", "HEAD")
        rig.reset()
        rig.harness.reviews.clear()
        rig.behavior.reviews.clear()
        rig.behavior.edit_fn["auth"] = lambda text, _node, _n: text.replace(
            "- AC-100-1: 정상입니다.", "- AC-100-1: 만료된 토큰은 거부합니다.", 1
        )
        scope = {
            "mode": "micro",
            "base_commit": base,
            "edits": [{"path": "spec/features/auth/requirements.md", "start": 4, "end": 5,
                       "issue": "AC-100-1에 만료 토큰 거부를 명시한다."}],
            "verify": {"auth": "만료 토큰 거부 기준 확인"},
        }
        second = await rig.harness.cycle(2, review_budget=5, scope=scope)

    assert set(second["features"]) == {"auth"}
    assert rig.sends("detail") == {"auth"}
    assert not rig.sends("find_fix")
    assert rig.sends("feature_review") == {"auth"}
    assert second["features"]["auth"]["reviews"] == 1
    assert second["merged"] == ["auth"]
    assert rig.harness.reviews == []
    assert second["integrated"]["verdict"] == "skipped"
    assert not second["gate"]["ready"]
    assert any("billing" in failure for failure in second["gate"]["failures"])
    assert second["decision"] == "stop" and second["stop_reason"] == "no_progress"
    assert second["outcome"] == "return_to_director" and second["segments"] == 1
    [evaluation] = rig.harness.records[second["work_id"]]["RunEvaluation"]
    assert evaluation["evaluator_id"] == "productforge.readiness-gate.v1"
    assert evaluation["not_run_criterion_ids"] == ["gate-integrated-review"]
    assert evaluation["failed_criterion_ids"] == ["gate-structure"]
    assert "feature-auth-pass" in evaluation["passed_criterion_ids"]


async def test_feature_notice_identity_changes_on_the_next_segment(make_rig):
    rig = make_rig(["auth", "search"])
    rig.harness.integrated_findings_by_cycle[1] = [{
        "feature": "auth", "severity": "medium", "requirement": "REQ-100", "level": "detail", "text": "인증 기준 보완",
    }]
    async with rig.harness.worker():
        result = await rig.harness.cycle(1, segments=3)
    assert result["outcome"] == "complete" and result["segments"] == 2
    ended = [n for n in rig.harness.notices if n.node == "feature_done" and n.thread == "auth"]
    assert [n.facts["cycle"] for n in ended] == [1, 2]
    assert len({n.notice_id for n in ended}) == len({n.workflow_id for n in ended}) == 2


TOKEN = "details/token-rules.md"
TOKEN_V1 = "# 토큰 규칙\n\n만료 시간은 한 시간입니다.\n"
TOKEN_V2 = "# 토큰 규칙\n\n만료 시간은 두 시간입니다.\n"


def add_token_rule(text: str, _node: str, _number: int) -> str:
    return text + f"- AC-100-2: 만료된 토큰은 거부합니다. [토큰 규칙]({TOKEN})\n  - Verify: 테스트\n"


async def test_real_children_commit_the_feature_directory_and_refuse_other_files(make_rig):
    rig = make_rig(["auth", "search"])
    rig.behavior.edit_fn["auth"] = add_token_rule
    rig.behavior.extra_files[("auth", "detail")] = {TOKEN: TOKEN_V1}
    rig.behavior.extra_files[("search", "detail")] = {"map.md": "# 바꾼 지도\n"}  # a shared document
    spec = rig.repo / "demo/spec"
    before = {name: (spec / name).read_bytes() for name in ("map.md", "features/search/requirements.md")}
    base = git(rig.repo, "rev-parse", "HEAD")
    async with rig.harness.worker():
        first = await rig.harness.cycle(1)
        assert first["merged"] == ["auth"] and not first["gate"]["ready"]
        assert (spec / "features/auth" / TOKEN).read_text(encoding="utf-8") == TOKEN_V1
        assert "AC-100-2" in (spec / "features/auth/requirements.md").read_text(encoding="utf-8")
        assert set(git(rig.repo, "diff", "--name-only", base, first["features"]["auth"]["verified_commit"],
                       "--", "demo/spec").splitlines()) == {
            f"demo/spec/features/auth/{TOKEN}", "demo/spec/features/auth/requirements.md"}
        refused = first["features"]["search"]
        assert refused["result"] == "scope_violation"
        finding = refused["findings"][-1]["text"]
        assert "map.md" in finding and "requirements.md, facts.md, details/<name>.md" in finding
        assert {name: (spec / name).read_bytes() for name in before} == before
        prompt = rig.behavior.prompts[("auth", "detail", 1)]
        assert "work/requirements.md" in prompt
        assert "## Feature files" in rig.behavior.prompts[("auth", "feature_review", 1)]

        rig.reset()
        rig.behavior.edit_fn.clear()
        rig.behavior.extra_files.clear()
        second = await rig.harness.cycle(2)
    # The basis recorded at merge is the one preparation computes, so the passed feature is not run again.
    assert {fid for fid, _, _ in rig.behavior.sent} == {"search"}
    assert second["merged"] == ["search"] and second["gate"] == {"ready": True, "failures": []}
    assert second["decision"] == "converged"
    assert specs.outline_check(rig.repo / "demo") == []


async def test_scoped_cycle_is_admitted_by_path_and_held_to_the_planned_lines(make_rig):
    rig = make_rig(["auth", "search"])
    rig.behavior.edit_fn["auth"] = add_token_rule
    rig.behavior.extra_files[("auth", "detail")] = {TOKEN: TOKEN_V1}
    document = rig.repo / "demo/spec/features/auth" / TOKEN

    def plan(path: str) -> dict[str, Any]:
        return {"mode": "focused", "base_commit": git(rig.repo, "rev-parse", "HEAD"),
                "edits": [{"path": path, "start": 3, "end": 3, "issue": "만료 시간을 두 시간으로 바꾼다."}],
                "verify": {"auth": "만료 시간 확인"}}

    async with rig.harness.worker():
        assert (await rig.harness.cycle(1))["decision"] == "converged"

        refused = await rig.harness.cycle(2, scope=plan("spec/features/auth/notes.md"))
        assert refused["outcome"] == "failed" and refused["segments"] == 0
        assert "edit.path must be" in str(rig.harness.prepare_errors[-1])

        # The writer also touches requirements.md, which the plan does not name.
        rig.reset()
        rig.harness.reviews.clear()
        rig.behavior.edit_fn["auth"] = lambda text, _node, _number: text + "\n계획에 없는 줄입니다.\n"
        rig.behavior.extra_files[("auth", "detail")] = {TOKEN: TOKEN_V2}
        outside = await rig.harness.cycle(3, scope=plan(f"spec/features/auth/{TOKEN}"))
        assert outside["features"]["auth"]["result"] == "scope_violation" and outside["merged"] == []
        assert "no admitted edits for requirements.md" in outside["features"]["auth"]["findings"][-1]["text"]
        assert document.read_text(encoding="utf-8") == TOKEN_V1

        rig.reset()
        rig.harness.reviews.clear()
        rig.behavior.edit_fn["auth"] = lambda text, _node, _number: text
        scope = plan(f"spec/features/auth/{TOKEN}")
        done = await rig.harness.cycle(4, scope=scope)
    assert set(done["features"]) == {"auth"} and done["merged"] == ["auth"]
    assert rig.sends("detail") == {"auth"} == rig.sends("feature_review") and not rig.sends("find_fix")
    assert document.read_text(encoding="utf-8") == TOKEN_V2
    assert len(rig.harness.reviews) == 1 and rig.harness.reviews[0].scope == scope
    assert done["gate"] == {"ready": True, "failures": []} and done["decision"] == "converged"


async def test_structure_failures_send_real_children_to_fix_and_block_the_merge(make_rig):
    rig = make_rig(["auth", "search"])
    unlinked = {"details/extra.md": "# 추가\n\n연결 전 문서입니다.\n"}
    rig.behavior.extra_files[("auth", "detail")] = unlinked
    rig.behavior.extra_files[("search", "detail")] = unlinked
    rig.behavior.edit_fn["auth"] = lambda text, node, _number: (
        text + "\n[추가](details/extra.md)\n" if node == "fix" else text)  # only `auth` repairs it
    async with rig.harness.worker():
        result = await rig.harness.cycle(1)
    assert result["merged"] == ["auth"]
    assert result["features"]["auth"]["result"] == "pass" and result["features"]["auth"]["reviews"] == 2
    assert "Structure check: work/details/extra.md" in rig.behavior.prompts[("auth", "fix", 1)]
    blocked = result["features"]["search"]
    assert blocked["result"] == "budget_exhausted" and not blocked["verified_commit"]
    assert [item["kind"] for item in blocked["findings"]] == ["gate"]
    assert specs.outline_check(rig.repo / "demo") == []
