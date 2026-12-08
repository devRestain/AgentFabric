"""Exercise Outline and Cycle parent Activities with FakeHc, Git, gate, STATUS and notices."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from temporalio import activity
from temporalio.client import WorkflowFailureError
from temporalio.worker import Replayer, Worker

import productforge.config as pf_config
from productforge import gate, modes, source_pin, specs
from productforge import spec_v2_activities as activities
from productforge.hc_client import run_interactive_node
from productforge.models import MigrateLayoutInput, NotifyInput, SpecCycleInput, SpecOutlineInput
from productforge.notice_templates import is_muted, load_templates, render, template_keys
from productforge.spec_feature_graph import IntegratedReviewActivityInput, PrepareCycleInput
from productforge.spec_v2_workflows import SpecCycleWorkflow, SpecOutlineWorkflow
from test_spec_v2_workflows import (  # pytest loads these modules from the same tests/ directory
    PARENT_ACTIVITIES, StubFeatureWorkflow, StubFeatures, commit, direction, git, legacy_cycle, project, put,
    temporal_env,
)

pytestmark = pytest.mark.asyncio(loop_scope="module")
DRAFT_PR = {"state": "open", "draft": True, "approved": False}
LAYERED = "This project uses the `layered` layout"
MIGRATION = "### Layout migration (owner-confirmed)"
AUTHOR_SKILL = Path(__file__).parents[1] / "worker-skills/pf-spec-author/SKILL.md"


class FakeProviders:
    def __init__(self, hc_cls: type) -> None:
        self.hc_cls = hc_cls
        self.calls: list[dict] = []
        self.corrections: list[str] = []
        self.omit_contracts = False
        self.outline_bad_file = False
        self.outline_question = False
        self.integrated_outline_finding = False
        self.wrong_digest_echo = False
        self.sources: dict = {}
        self.flat_despite_layered = False
        self.migration_index_only = False

    async def run(self, role: str, node: str, prompt: str, result_path: Path, **kwargs: Any) -> dict:
        self.calls.append({"role": role, "node": node, "prompt": prompt, **kwargs})
        assert kwargs["slot"] is True
        turn = 0

        def on_send(_hc: Any, _pane: str, message: str) -> None:
            nonlocal turn
            turn += 1
            if turn > 1:
                self.corrections.append(message)
            if role == "spec_draft_full":
                result = self.outline(Path(kwargs["cwd"]), node, prompt, turn)
            else:
                assert role == "spec_macro_review"
                result = {
                    "summary": "통합 검토를 마쳤습니다.", "verdict": "pass", "findings": [],
                    "digest": "sha256:" + "0" * 64 if self.wrong_digest_echo and turn == 1 else kwargs["expected_digest"],
                }
                if self.integrated_outline_finding:
                    result.update(verdict="fail", findings=[{
                        "requirement": "none", "feature": "", "level": "outline", "severity": "medium",
                        "text": "공유 계약에 세션 규칙이 없습니다.",
                    }])
            result_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")

        pane = self.hc_cls(boot_status={"app": "fake", "state": "idle"}, on_send=on_send)
        assert kwargs.pop("hc", None) is None
        return await run_interactive_node(role, node, prompt, result_path, hc=pane, trust_settle_delay=0, **kwargs)

    def layered_outline(self, cwd: Path, node: str, prompt: str) -> None:
        spec = cwd / "demo/spec"
        if MIGRATION in prompt:
            if not self.outline_question:
                self.migrate(cwd)
            return
        if not (spec / "index.md").is_file():
            put(spec, "index.md", "# 데모\n\n[지도](map.md) [선택](choices.md) [용어](ontology.md) "
                "[규칙](contracts/index.md)\n\n- [인증](features/auth/index.md)\n")
            put(spec, "map.md", "# 기능 지도\n\n## 기능 지도\n\n| 기능 | 파일 | REQ 대역 | 설명 |\n|---|---|---|---|\n"
                "| `auth` | [features/auth/index.md](features/auth/index.md) | REQ-100..REQ-199 | 인증 |\n")
            put(spec, "choices.md", "# 설계 선택\n\n## 설계 선택\n없음\n")
            put(spec, "ontology.md", "# 용어집\n\n## 용어\n사용자: 운영자\n\n## 관계\n사용자가 로그인합니다.\n")
            put(spec, "features/auth/index.md", "# 인증\n\n로그인을 맡습니다.\n\n[요구사항](requirements.md)\n")
            put(spec, "features/auth/requirements.md", "# 인증\n\n## REQ-100: 인증\n사용자가 로그인합니다.\n")
        if not (spec / "contracts/index.md").is_file() and (not self.omit_contracts or node == "outline-fix"):
            put(spec, "contracts/index.md", "# 공통 규칙\n\n## 공유 계약\n오류 형식을 통일합니다.\n")

    def migrate(self, cwd: Path) -> None:
        """Do the writer's half of a migration (or, partially, only the owner overview)."""
        spec = cwd / "demo/spec"
        features = sorted(path.name for path in (spec / "features").iterdir())
        put(spec, "index.md", "# 데모\n\n쉽게 읽는 소개입니다.\n\n[지도](map.md) [선택](choices.md) [용어](ontology.md) "
            "[규칙](contracts/index.md) [배경](background/history.md)\n\n"
            + "".join(f"- [{fid} 안내](features/{fid}/index.md)\n" for fid in features))
        put(spec, "background/history.md", "# 배경\n\n옮긴 설명입니다.\n")
        if not self.migration_index_only:
            for fid in features:
                put(spec, f"features/{fid}/index.md", f"# {fid}\n\n쉽게 설명합니다.\n\n[요구사항](requirements.md)\n")

    def outline(self, cwd: Path, node: str, prompt: str, turn: int) -> dict:
        prefix = "demo/spec/"
        layered = LAYERED in prompt and not self.flat_despite_layered
        if layered:
            self.layered_outline(cwd, node, prompt)
        elif not (cwd / (prefix + "index.md")).is_file():
            put(cwd, prefix + "index.md", "# 데모\n\n[용어](ontology.md)와 [공유 계약](contracts.md)\n\n"
                "## 기능 지도\n\n| 기능 | 파일 | REQ 대역 | 설명 |\n|---|---|---|---|\n"
                "| `auth` | [인증](features/auth.md) | REQ-100..REQ-199 | 인증 |\n\n## 설계 선택\n없음\n")
            put(cwd, prefix + "ontology.md", "# 용어집\n\n## 용어\n사용자: 운영자\n\n## 관계\n사용자가 로그인합니다.\n")
            put(cwd, prefix + "features/auth.md", "# 인증\n\n## REQ-100: 인증\n사용자가 로그인합니다.\n")
        if (not layered and ("Use the split layout" in prompt or self.flat_despite_layered)
                and not (cwd / (prefix + "contracts.md")).is_file()):
            put(cwd, prefix + "contracts.md", "# 공통 규칙\n\n## 공유 계약\n오류 형식을 통일합니다.\n")
        files = [str(path.relative_to(cwd)) for path in (cwd / prefix).rglob("*.md")]
        directives = re.findall(r"^- (D-\d+/D\d+):", prompt, re.MULTILINE)
        return {
            "summary": "개요를 정리했습니다.",
            "files": [prefix + "features/ghost.md"] if self.outline_bad_file and turn == 1 else files,
            "needs_human": self.outline_question,
            "questions": [{"requirement": "none", "text": "대상 사용자는 누구인가요?", "blocking": True}]
                         if self.outline_question else [],
            "directives_applied": [{"directive": item, "applied": True, "note": "반영함"} for item in directives],
            "proposals": [], "sources": self.sources,
        }


class ParentHarness:
    def __init__(self, env, repo: Path, queue: str, providers: FakeProviders) -> None:
        self.env = env
        self.repo = repo
        self.project = repo / "demo"
        self.queue = queue
        self.providers = providers
        self.child = StubFeatures()
        self.notices: list[tuple[NotifyInput, str]] = []

    @activity.defn(name="notify")
    async def notice(self, params: NotifyInput) -> dict[str, str]:
        templates = load_templates()["templates"]
        assert any(key in templates for key in template_keys(params)), params
        text = render(params)
        assert "${" not in text and "demo" in text, text
        if params.phase == "start":
            assert is_muted(params)
        self.notices.append((params, text))
        return {"outcome": "delivered"}

    def worker(self) -> Worker:
        return Worker(
            self.env.client, task_queue=self.queue, workflows=[SpecOutlineWorkflow, SpecCycleWorkflow, StubFeatureWorkflow],
            activities=[*PARENT_ACTIVITIES, activities.migrate_outline_layout_activity, activities.outline_activity,
                        activities.outline_check_activity, activities.commit_v2_spec_activity,
                        activities.integrated_review_activity, self.child.run, self.notice],
        )

    async def outline(self, number: int = 1, **kwargs) -> dict:
        result = await self.env.client.execute_workflow(
            SpecOutlineWorkflow.run, SpecOutlineInput("demo", str(self.repo), number, **kwargs),
            id=f"{self.queue}-outline-{number}", task_queue=self.queue,
        )
        assert git(self.repo, "status", "--porcelain") == ""
        return result

    async def cycle(self, number: int = 1, approval: str = "D-2", **kwargs) -> dict:
        result = await self.env.client.execute_workflow(
            SpecCycleWorkflow.run, SpecCycleInput("demo", str(self.repo), str(self.repo), number, approval, **kwargs),
            id=f"{self.queue}-cycle-{number}", task_queue=self.queue,
        )
        assert git(self.repo, "status", "--porcelain") == ""
        return result

    def mode(self) -> str:
        return modes.derive_mode(self.repo, "demo", spec_pr=DRAFT_PR)["mode"]


@pytest_asyncio.fixture(loop_scope="module")
async def harness(temporal_env, tmp_path, monkeypatch, fake_hc_cls, request, caplog):
    providers = FakeProviders(fake_hc_cls)
    # State (run dirs, results) must land in tmp_path too, or stale results from an earlier run are adopted.
    monkeypatch.setattr(pf_config, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(activities, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(activities, "run_interactive_node", providers.run)
    repo = tmp_path / "Specs"
    repo.mkdir()
    git(repo, "init", "-b", "demo")
    git(repo, "config", "user.name", "Test Author")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "commit.gpgsign", "false")
    put(repo, "demo/brief.md", "# 목표\n\n## 사용자 원문\n로그인이 필요해요.\n\n## 합의된 요약\n로그인\n\n"
        "## 범위 밖\n결제\n\n## 열린 질문\n없음\n\n## 대화 재개 지점\n개요 전\n")
    commit(repo, "demo/brief.md")
    caplog.set_level(logging.WARNING, logger="productforge.notice_templates")
    yield ParentHarness(temporal_env, repo, request.node.name, providers)
    assert not [r for phase in ("setup", "call") for r in caplog.get_records(phase)
                if r.name == "productforge.notice_templates"]


async def test_new_outline_prompts_for_layered_layout_and_fixes_mechanical_failure(harness):
    assert harness.mode() == "INTAKE"
    harness.providers.omit_contracts = True
    harness.providers.outline_bad_file = True
    direction(harness.repo, "D-1", "outline_revise", "confirmed")
    async with harness.worker():
        result = await harness.outline(directions=["D-1"])
    assert result["status"] == "outlined"
    assert specs.outline_check(harness.project) == []
    assert specs.shared_contracts(harness.project)["layout"] == "layered"
    assert "layout_migration" not in result
    assert harness.mode() == "OUTLINE_REVIEW"
    assert "`OUTLINE_REVIEW`" in (harness.project / "STATUS.md").read_text()
    calls = harness.providers.calls
    assert [c["node"] for c in calls] == ["outline", "outline-fix"]
    assert "ghost.md" in harness.providers.corrections[0]
    assert "Mechanical Outline Check Failures" in calls[1]["prompt"]
    assert "spec/contracts/index.md: missing" in calls[1]["prompt"]
    # The L1 examples stay word for word those of the author skill.
    skill = AUTHOR_SKILL.read_text(encoding="utf-8")
    examples = skill[skill.index("- **Korean examples for L1"):skill.index("### C. L2 overviews")].strip()
    assert "*Bad (" in examples and "*Good (" in examples
    for call in calls:
        assert examples in call["prompt"]
        assert ("A longer, clearer L1 is better than a shorter, denser one: "
                "never meet the length target by packing sentences.") in call["prompt"]
    for call in calls:  # the corrective write keeps the layout of the round, not of the half-written tree
        prompt = call["prompt"]
        for token in [LAYERED, "[features/<fid>/index.md](features/<fid>/index.md)", "`contracts/<name>.md`",
                      "features/<fid>/details/<name>.md", "easy-to-read Korean",
                      "### A. Write for two readers, in layers", "### B. L1 `spec/index.md`", "FORBIDDEN in L1",
                      "### C. L2 overviews", "### D. L3 machine contract", "### E. L4 details",
                      "### F. Leave implementation facts to Detail", "### G. Final self-check",
                      "2,000–4,000 Korean characters"]:
            assert token in prompt, token
        for token in [MIGRATION, "6–8k", "Use the split layout", "legacy outline"]:
            assert token not in prompt, token
    assert "D-1/D1: 사용자 지시 반영" in calls[0]["prompt"]
    assert specs.parse_directions(harness.project)[0]["status"] == "applied"
    history = await harness.env.client.get_workflow_handle(f"{harness.queue}-outline-1").fetch_history()
    await Replayer(workflows=[SpecOutlineWorkflow]).replay_workflow(history)


async def test_legacy_outline_prompt_preserves_existing_ac_verify_and_shows_evidence_requests(harness, tmp_path):
    # Reuse a legacy Specs repo, including existing AC/Verify and a prior cycle record.
    root = tmp_path / "legacy"
    root.mkdir()
    harness.repo = project(root, ["auth"], legacy=True)
    harness.project = harness.repo / "demo"
    legacy_cycle(harness.repo, 1, "D-2", features={"auth": {
        "result": "budget_exhausted", "reviews": 5, "findings": [], "branch": "wt/demo/auth-c1",
        "commit": "", "workflow_id": "pf-demo-c1-f-auth", "evidence_requests": ["src/handler.py"],
    }})
    # A later cycle under the same approval must not hide the earlier request.
    legacy_cycle(harness.repo, 2, "D-2", features={"auth": {
        "result": "budget_exhausted", "reviews": 5, "findings": [], "branch": "wt/demo/auth-c2",
        "commit": "", "workflow_id": "pf-demo-c2-f-auth",
    }})
    feature = harness.project / "spec/features/auth.md"
    before = feature.read_bytes()
    async with harness.worker():
        assert (await harness.outline())["status"] == "outlined"
    prompt = harness.providers.calls[0]["prompt"]
    for token in ["### A.", "### B.", "### C.", "### D.", "### E.", "10–15", "20–25", "6–8k", "## 설계 선택",
                  "Never shrink, summarize or delete existing AC/Verify", "one intent line under each REQ, no bullets",
                  "preserve its existing section numbers and titles", "only when a confirmed `outline_revise`",
                  "Do not rewrite untouched sentences in bulk", "src/handler.py", "easy-to-read Korean",
                  "one idea each"]:
        assert token in prompt
    assert LAYERED not in prompt and "map.md" not in prompt and "### A. Write for two readers" not in prompt
    assert "Target source (pinned)" not in prompt
    assert feature.read_bytes() == before
    assert not (harness.project / "spec/contracts.md").exists()
    assert specs.outline_check(harness.project) == []


async def test_outline_source_pin_creates_snapshot_and_populates_evidence_map(harness, tmp_path):
    put(harness.repo, "target/handler.py", "def run():\n    return True\n")
    sha = commit(harness.repo, "target/handler.py")
    source = {"repo": str(harness.repo), "commit": sha, "paths": ["target"]}
    harness.providers.sources = {"auth": ["target/handler.py", "demo/brief.md", "../untrusted"], "ghost": ["target/handler.py"]}
    async with harness.worker():
        result = await harness.outline(source=source)
    assert result["status"] == "outlined"
    prompt = harness.providers.calls[0]["prompt"]
    assert "Target source (pinned)" in prompt and sha in prompt
    path = source_pin.snapshot_path(source, project="demo", root=tmp_path)
    assert str(path) in prompt and git(path, "rev-parse", "HEAD") == sha
    assert source_pin.load_source_map("demo", "auth", root=tmp_path)["paths"] == ["target/handler.py"]
    assert source_pin.load_source_map("demo", "ghost", root=tmp_path) == {}


async def test_outline_source_invalid_before_provider(harness):
    async with harness.worker():
        with pytest.raises(WorkflowFailureError) as error:
            await harness.outline(source={"repo": str(harness.repo), "commit": "0" * 40, "paths": ["demo"]})
    assert error.value.cause.cause.non_retryable
    assert harness.providers.calls == []


async def test_outline_blocking_question_and_owner_adr_reach_next_outline(harness):
    harness.providers.outline_question = True
    async with harness.worker():
        first = await harness.outline()
        assert first["questions"] == ["Q-1"] and harness.mode() == "INTERVIEW"
        question = harness.project / "questions/Q-1.md"
        question.write_text(question.read_text().replace("status: open", "status: answered").replace("answer: null", "answer: 사용자입니다"))
        put(harness.repo, "demo/decisions/ADR-1.md", "---\nstatus: accepted\ncontext: 답변\ndecision: 사용자입니다\n"
            "consequences: 반영\nsource_question: questions/Q-1.md\n---\n# ADR-1: 사용자\n")
        commit(harness.repo, "demo/questions/Q-1.md", "demo/decisions/ADR-1.md")
        harness.providers.outline_question = False
        assert (await harness.outline(2))["status"] == "outlined"
    assert "Owner answer: 사용자입니다" in harness.providers.calls[-1]["prompt"]


@pytest.mark.parametrize("layout", ["split", "layered"])
async def test_parent_integrated_review_binds_pins_and_contracts_and_drives_ready(harness, layout):
    contracts = "`spec/contracts.md`" if layout == "split" else "`spec/contracts/index.md`"
    harness.providers.flat_despite_layered = layout == "split"
    if layout == "split":  # an existing split project keeps its layout; a new one is written layered
        put(harness.repo, "demo/spec/index.md", "# 데모\n\n[용어](ontology.md)와 [공유 계약](contracts.md)\n\n"
            "## 기능 지도\n\n| 기능 | 파일 | REQ 대역 | 설명 |\n|---|---|---|---|\n"
            "| `auth` | [인증](features/auth.md) | REQ-100..REQ-199 | 인증 |\n\n## 설계 선택\n없음\n")
        put(harness.repo, "demo/spec/contracts.md", "# 공통 규칙\n\n## 공유 계약\n오류 형식을 통일합니다.\n")
        put(harness.repo, "demo/spec/ontology.md", "# 용어집\n\n## 용어\n사용자: 운영자\n\n## 관계\n사용자가 로그인합니다.\n")
        put(harness.repo, "demo/spec/features/auth.md", "# 인증\n\n## REQ-100: 인증\n사용자가 로그인합니다.\n")
        commit(harness.repo, "demo/spec")
    async with harness.worker():
        assert (await harness.outline())["status"] == "outlined"
        # The child stub exercises the parent, not the provider Feature graph. Supply AC now.
        name = "demo/spec/" + specs.feature_requirements_path(layout, "auth")
        feature = harness.repo / name
        feature.write_text(feature.read_text() + "\n- AC-100-1: 성공합니다.\n  - Verify: 테스트\n")
        commit(harness.repo, name)
        direction(harness.repo, "D-2", "outline_approve", "confirmed")
        harness.providers.wrong_digest_echo = True
        assert harness.mode() == "CYCLE"
        result = await harness.cycle()
    assert result["gate"] == {"ready": True, "failures": []}
    assert result["decision"] == "converged" and harness.mode() == "READY"
    assert "`READY`" in (harness.project / "STATUS.md").read_text()
    recorded = specs.parse_cycles(harness.project)[0]
    assert result["integrated"] == recorded["integrated"]
    assert recorded["digest"] == gate.spec_digest(harness.project)
    prompt = harness.providers.calls[-1]["prompt"]
    pins = recorded["integrated"]["pins"]
    assert json.dumps(pins, indent=2, ensure_ascii=False) in prompt
    assert "Intent satisfaction" in prompt and prompt.count(contracts) >= 2
    layered_tokens = ["`spec/map.md`", "`spec/choices.md`", "fixable inside `spec/features/<fid>/`",
                      "readability of L1/L2 is advisory", "never as a failing finding"]
    if layout == "layered":
        assert all(token in prompt for token in layered_tokens)
        assert 'severity findings' not in prompt and "`spec/contracts.md`" not in prompt
    else:
        assert not any(token in prompt for token in layered_tokens)
        assert 'Report hard-to-read prose as `"low"` severity findings.' in prompt
    assert "digest mismatch" in harness.providers.corrections[0]
    assert all(not notice.thread for notice, _ in harness.notices)
    assert harness.notices[-1][0].status == "converged"


async def test_integrated_provider_checks_exact_input_and_echoes_pins(harness, tmp_path):
    root = tmp_path / "review"
    root.mkdir()
    repo = project(root, ["auth"])
    put(repo, "src/handler.py", "def run():\n    return True\n")
    sha = commit(repo, "src/handler.py")
    source = {"repo": str(repo), "commit": sha, "paths": ["src"]}
    prep = await activities.prepare_spec_cycle(PrepareCycleInput(str(repo), "demo", 1, "D-2", source=source), root=root)
    params = IntegratedReviewActivityInput(
        "wf-pinned-review", "demo", str(repo), 1, gate.spec_digest(repo / "demo"), sha,
        pins=prep["pins"], source=prep["source"],
    )
    harness.providers.wrong_digest_echo = True
    result = await activities.run_integrated_review(params, root=root)
    prompt = harness.providers.calls[0]["prompt"]
    assert json.dumps(params.pins, indent=2, ensure_ascii=False) in prompt
    assert prompt.count("`spec/contracts.md`") >= 2 and "Target source (pinned)" in prompt
    assert result["pins"] == params.pins and result["digest"] == params.digest
    assert "digest mismatch" in harness.providers.corrections[0]

    put(repo, "demo/brief.md", "# 바뀐 목표\n")
    with pytest.raises(ValueError, match="uncommitted changes"):
        await activities.run_integrated_review(params, root=root)
    assert len(harness.providers.calls) == 1


async def test_integrated_outline_finding_stops_cycle_with_no_feature_work(harness, tmp_path):
    root = tmp_path / "outline-stop"
    root.mkdir()
    harness.repo = project(root, ["auth"])
    harness.project = harness.repo / "demo"
    legacy_cycle(harness.repo, 1, "D-2", merged=["auth"], features={"auth": {
        "result": "pass", "reviews": 1, "findings": [], "branch": "wt/demo/auth-c1",
        "commit": "", "workflow_id": "pf-demo-old-1-f-auth",
    }})
    harness.providers.integrated_outline_finding = True
    async with harness.worker():
        result = await harness.cycle(2)
    assert result["detail"]["skipped"] and not harness.child.inputs
    assert (result["decision"], result["stop_reason"]) == ("stop", "outline")
    assert harness.mode() == "OUTLINE_REVIEW"
    assert "세션 규칙" in (harness.project / "STATUS.md").read_text()
    assert any("상세 작성 생략" in text for _, text in harness.notices)
    assert [call["role"] for call in harness.providers.calls] == ["spec_macro_review"]


def legacy_with_revision(harness: ParentHarness, root: Path, features: list[str]) -> None:
    root.mkdir()
    harness.repo = project(root, features, legacy=True)
    harness.project = harness.repo / "demo"
    direction(harness.repo, "D-3", "outline_revise", "confirmed")


async def test_layout_migration_commits_before_the_writer_and_drives_a_layered_cycle(harness, tmp_path):
    legacy_with_revision(harness, tmp_path / "migrate", ["auth", "search"])
    before = {fid: (harness.project / f"spec/features/{fid}.md").read_bytes() for fid in ("auth", "search")}
    start = git(harness.repo, "rev-parse", "HEAD")
    async with harness.worker():
        result = await harness.outline(directions=["D-3"], layout_migration="layered")
        assert result["status"] == "outlined", result
        migration = result["layout_migration"]
        subjects = git(harness.repo, "log", "--reverse", "--format=%s", f"{start}..HEAD").splitlines()
        assert subjects == ["spec(demo): migrate layout to layered", "spec(demo): outline r1",
                            "spec(demo): outline-records 1"]
        assert migration["layout"] == "layered"
        assert migration["commit"] == git(harness.repo, "rev-parse", "HEAD~2")
        assert {"demo/spec/map.md", "demo/spec/features/auth.md",
                "demo/spec/features/auth/requirements.md"} <= set(migration["files"])
        assert specs.outline_check(harness.project) == []
        assert specs.spec_layout(harness.project) == "layered"
        assert not (harness.project / "spec/features/auth.md").exists()
        for fid, text in before.items():
            assert (harness.project / f"spec/features/{fid}/requirements.md").read_bytes() == text
        assert specs.parse_directions(harness.project)[-1]["status"] == "applied"
        assert harness.mode() == "OUTLINE_REVIEW"
        prompt = harness.providers.calls[0]["prompt"]
        for token in [LAYERED, MIGRATION, "Do not undo or redo these moves", "Drop nothing",
                      "`toml spec-graph` blocks", "### A. Write for two readers, in layers"]:
            assert token in prompt, token
        flowed = " ".join(prompt.split())
        assert ("Do not move text out of requirements.md; splitting existing requirement text into details/ "
                "happens only later, under an owner-confirmed adjust direction.") in flowed
        assert "Detail's job" not in prompt and "6–8k" not in prompt
        history = await harness.env.client.get_workflow_handle(f"{harness.queue}-outline-1").fetch_history()
        await Replayer(workflows=[SpecOutlineWorkflow]).replay_workflow(history)

        direction(harness.repo, "D-4", "outline_approve", "confirmed")
        cycle = await harness.cycle(approval="D-4")
    assert cycle["merged"] == ["auth", "search"] and cycle["decision"] == "converged"
    assert cycle["detail"]["changed_features"] == ["auth", "search"]
    assert harness.mode() == "READY"


@pytest.mark.parametrize("case,message", [
    ("scope", "full Outline"), ("value", "must be '' or 'layered'"), ("layered", "already layered"),
    ("new", "has none"), ("no_direction", "outline_revise direction"), ("bad_direction", "expected 'outline_revise'"),
    ("dirty", "uncommitted changes"), ("broken", "outline check fails before migration"),
])
async def test_layout_migration_refusals_change_nothing(harness, tmp_path, case, message):
    legacy_with_revision(harness, tmp_path / case, ["auth"])
    kwargs: dict = {"directions": ["D-3"], "layout_migration": "layered"}
    if case == "scope":
        kwargs["scope"] = {"mode": "focused", "base_commit": git(harness.repo, "rev-parse", "HEAD"),
                           "edits": [{"path": "spec/index.md", "start": 1, "end": 1, "issue": "수정"}],
                           "verify": {"auth": "확인"}}
    elif case == "value":
        kwargs["layout_migration"] = "split"
    elif case == "layered":
        specs.migrate_to_layered(harness.project)
        commit(harness.repo, "demo/spec")
    elif case == "new":
        git(harness.repo, "rm", "-r", "-q", "demo/spec")
        git(harness.repo, "commit", "-m", "remove spec")
    elif case == "no_direction":
        kwargs["directions"] = []
    elif case == "bad_direction":
        kwargs["directions"] = ["D-2"]
    elif case == "dirty":
        put(harness.repo, "demo/spec/ontology.md", "# 저장하지 않은 편집\n")
    elif case == "broken":
        put(harness.repo, "demo/spec/notes.md", "# 연결되지 않은 문서\n")
        commit(harness.repo, "demo/spec/notes.md")
    head = git(harness.repo, "rev-parse", "HEAD")
    status = git(harness.repo, "status", "--porcelain")
    async with harness.worker():
        with pytest.raises(WorkflowFailureError) as error:
            await harness.env.client.execute_workflow(
                SpecOutlineWorkflow.run, SpecOutlineInput("demo", str(harness.repo), 1, **kwargs),
                id=f"refuse-{case}", task_queue=harness.queue)
    cause = error.value.cause
    cause = getattr(cause, "cause", None) or cause
    assert cause.non_retryable and message in str(cause), cause
    assert git(harness.repo, "rev-parse", "HEAD") == head
    assert git(harness.repo, "status", "--porcelain") == status
    assert harness.providers.calls == [] and harness.notices == []


async def test_unfinished_migration_keeps_its_instructions_until_the_overviews_are_written(harness, tmp_path):
    legacy_with_revision(harness, tmp_path / "unfinished", ["auth", "search"])
    harness.providers.outline_question = True
    async with harness.worker():
        first = await harness.outline(directions=["D-3"], layout_migration="layered")
        assert first["status"] == "needs_human" and first["layout_migration"]["layout"] == "layered"
        # A second migration is refused; the ordinary full Outline still carries the instructions.
        harness.providers.outline_question = False
        harness.providers.migration_index_only = True
        with pytest.raises(WorkflowFailureError):
            await harness.env.client.execute_workflow(
                SpecOutlineWorkflow.run,
                SpecOutlineInput("demo", str(harness.repo), 2, ["D-3"], layout_migration="layered"),
                id="migrate-again", task_queue=harness.queue)
        assert (await harness.outline(2, directions=["D-3"]))["status"] == "outlined"
        harness.providers.migration_index_only = False
        assert (await harness.outline(3))["status"] == "outlined"
        assert (await harness.outline(4))["status"] == "outlined"
    prompts = [call["prompt"] for call in harness.providers.calls]
    assert [MIGRATION in prompt for prompt in prompts] == [True, True, True, False]


async def test_layered_round_that_returns_to_a_flat_outline_fails_the_check(harness):
    harness.providers.flat_despite_layered = True
    async with harness.worker():
        result = await harness.outline()
    assert result["status"] == "check_failed"
    assert any("writes the layered layout" in failure for failure in result["failures"])
    assert [LAYERED in call["prompt"] for call in harness.providers.calls] == [True, True]
