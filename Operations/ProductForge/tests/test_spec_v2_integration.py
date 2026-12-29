"""Exercise Outline and Cycle parent Activities with FakeHc, Git, gate, STATUS and notices."""

from __future__ import annotations

import json
import logging
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from operationkit import core
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.langgraph import LangGraphPlugin
from temporalio.worker import Replayer, Worker

import productforge.config as pf_config
from productforge import admission, gate, modes, source_pin, spec_graph, spec_scope, specs, work_activities
from productforge import integrated_review, mermaid, spec_v2_activities as activities
from spec_tree import TERMS, owner_page
from productforge.hc_client import run_interactive_node
from productforge.models import NotifyInput, WorkRunInput
from productforge.notice_templates import is_muted, load_templates, render, template_keys
from productforge.spec_feature_graph import IntegratedReviewActivityInput, OutlineActivityInput, PrepareCycleInput
from productforge.work_workflow import WorkRunWorkflow
from stub_feature_workflow import StubFeatureWorkflow
from test_spec_v2_workflows import (  # pytest loads these modules from the same tests/ directory
    PARENT_ACTIVITIES, StubFeatures, commit, direction, git, legacy_cycle, project, put,
    temporal_env,
)
from test_work_records import copy_core

pytestmark = pytest.mark.asyncio(loop_scope="module")
DRAFT_PR = {"state": "open", "draft": True, "approved": False}


class FakeProviders:
    def __init__(self, hc_cls: type) -> None:
        self.hc_cls = hc_cls
        self.calls: list[dict] = []
        self.corrections: list[str] = []
        self.omit_contracts = False
        self.outline_bad_file = False
        self.outline_question = False
        self.nonblocking_question = False
        self.omit_directive_report = False
        self.declined_directives: set[str] = set()
        self.integrated_outline_finding = False
        self.wrong_digest_echo = False
        self.sources: dict = {}
        self.outline_hook: Any = None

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
                from stub_spec_review import final_pass, review_data

                if node == "final_review":
                    result = final_pass(kwargs["expected_digest"], data=review_data(prompt), cwd=Path(kwargs["cwd"]))
                    result_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
                    return
                full_review = "open_directions" in review_data(prompt)
                if full_review:
                    result.update(directions=[], previous=[])
                if self.integrated_outline_finding:
                    result.update(verdict="fail", findings=[{
                        "requirement": "none", "feature": "", "level": "outline", "severity": "medium",
                        "text": "Outline에 세션 규칙이 없습니다.",
                    }])
                    if full_review:
                        result["directions"] = [{
                            "resolves": [1], "rule": "개요 승인에서 세션 규칙을 확정합니다.",
                            "authority": {"kind": "shared", "path": "spec/contracts/index.md", "heading": "공유 계약"},
                            "references": [], "changes": [{"feature": "", "requirement": "none",
                                                           "path": "spec/Outline.md", "action": "세션 규칙을 명시합니다."}],
                            "check": "승인한 세션 규칙과 일치합니다.", "needs_owner": True,
                            "question": "세션 규칙을 어떻게 할까요? 1. Outline을 그대로 둡니다: 인증 기능에서 세션을 뺍니다. 2. 세션 규칙을 더합니다.", "decided": "",
                        }]
            result_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")

        pane = self.hc_cls(boot_status={"app": "fake", "state": "idle"}, on_send=on_send)
        assert kwargs.pop("hc", None) is None
        return await run_interactive_node(role, node, prompt, result_path, hc=pane, trust_settle_delay=0, **kwargs)

    def outline(self, cwd: Path, node: str, prompt: str, turn: int) -> dict:
        prefix = "demo/spec/"
        spec = cwd / prefix
        if not (spec / "map.md").is_file():
            put(spec, "Outline.md", owner_page({"auth": "인증"}))
            put(spec, "map.md", "# 기능 지도\n\n## 기능 지도\n\n| 기능 | 파일 | REQ 대역 | 설명 |\n|---|---|---|---|\n"
                "| `auth` | [features/auth/index.md](features/auth/index.md) | REQ-100..REQ-199 | 인증 |\n")
            put(spec, "choices.md", "# 설계 선택\n\n## 설계 선택\n없음\n")
            put(spec, "용어.md", TERMS)
            put(spec, "features/auth/index.md", "# 인증\n\n로그인을 맡습니다.\n\n[요구사항](requirements.md)\n")
            put(spec, "features/auth/requirements.md", "# 인증\n\n## REQ-100: 인증\n사용자가 로그인합니다.\n근거: 인증\n")
        if not (spec / "contracts/index.md").is_file() and (not self.omit_contracts or node == "outline-fix"):
            put(spec, "contracts/index.md", "# 공통 규칙\n\n## 공유 계약\n오류 형식을 통일합니다.\n")
        if self.outline_hook is not None:
            self.outline_hook(cwd, node, prompt)
        plan = re.search(r"^## Scoped Edit Plan[^\n]*\n```json\n(.*?)\n```", prompt, re.M | re.S)
        files = ([f"demo/{edit['path']}" for edit in json.loads(plan[1])["edits"]] if plan else
                 [str(path.relative_to(cwd)) for path in (cwd / prefix).rglob("*.md")])
        directives = re.findall(r"^- (D-\d+/D\d+):", prompt, re.MULTILINE)
        return {
            "summary": "개요를 정리했습니다.",
            "files": [prefix + "features/ghost.md"] if self.outline_bad_file and turn == 1 else files,
            "needs_human": self.outline_question,
            "questions": [{"requirement": "none", "text": "대상 사용자는 누구인가요?", "blocking": self.outline_question}]
                         if self.outline_question or self.nonblocking_question else [],
            "directives_applied": [{"directive": item, "applied": item not in self.declined_directives, "note": "판정"}
                                   for item in directives if not self.omit_directive_report],
            "proposals": [], "sources": self.sources,
        }


class ParentHarness:
    def __init__(self, env, repo: Path, queue: str, providers: FakeProviders, *, root: Path, primary: Path) -> None:
        self.env = env
        self.root = root
        self.checkout = self.repo = repo
        self.primary = primary
        self.queue = queue
        self.project = repo / "demo"
        self.providers = providers
        self.child = StubFeatures()
        self.notices: list[tuple[NotifyInput, str]] = []
        self.usage_checks: list[dict] = []
        self.work_id = ""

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

    @activity.defn(name="observe_usage")
    async def usage(self, refs: dict) -> dict:
        self.usage_checks.append(refs)
        if "-outline-" in activity.info().workflow_id:
            assert refs == {"antigravity.neon.xhigh": "antigravity:neon:xhigh"}
        return {"decisions": {key: {"kind": "allow"} for key in refs}}

    def worker(self) -> Worker:
        return Worker(
            self.env.client, task_queue=self.queue, workflows=[WorkRunWorkflow, StubFeatureWorkflow],
            plugins=[LangGraphPlugin(graphs={})],
            activities=[*PARENT_ACTIVITIES, activities.prepare_spec_cycle_activity,
                        activities.outline_activity,
                        activities.outline_check_activity, activities.commit_v2_spec_activity,
                        activities.integrated_review_activity, self.child.run, self.notice, self.usage,
                        work_activities.load_work_admission, work_activities.work_branch_lock,
                        work_activities.work_integration_head, work_activities.write_work_state,
                        work_activities.write_work_usage],
        )

    async def execute(self, method: str, number: int, constraints: dict, max_segments: int) -> dict:
        specs_link = self.root / "Vaults/Specs"
        specs_link.unlink(missing_ok=True)
        specs_link.symlink_to(self.primary if self.repo == self.checkout else self.repo, target_is_directory=True)
        head = git(self.repo, "rev-parse", "HEAD")
        # Distinct fixture repositories share one Temporal namespace and child ID space.
        serial = int(core.core_digest(self.queue).split(":")[1][:10], 16) + number
        work_id = f"pf.demo.b{serial}" if method == "spec_cycle" else None
        draft = {
            "objective": "Refine the specification.", "target_kind": "team", "target_name": "spec",
            "method_contract_ref": {"owner_operation_id": "productforge", "method_id": method, "method_version": 1},
            "input_references": [{"kind": "specs", "ref": f"Specs@{head}"}],
            "constraints": json.dumps(constraints),
        }
        fields = admission.spec_criteria(draft, "demo", root=self.root)
        admitted = admission.admit({**draft, **fields, "continuation_policy": {"max_segments": max_segments}},
                                   "demo", work_id=work_id, root=self.root)
        self.work_id = admitted["work_id"]
        result = await self.env.client.execute_workflow(
            WorkRunWorkflow.run, WorkRunInput(self.work_id, admitted["revision"]),
            id=f"{self.queue}-{method.removeprefix('spec_')}-{number}", task_queue=self.queue,
        )
        assert git(self.repo, "status", "--porcelain") == ""
        return result

    async def outline(self, number: int = 1, **kwargs) -> dict:
        return await self.execute("spec_outline", number,
                                  {"round": number, "mode": "scoped" if kwargs.get("scope") else "full", **kwargs}, 2)

    async def cycle(self, number: int = 1, approval: str = "D-2") -> dict:
        return await self.execute("spec_cycle", number, {"cycle": number, "mode": "full", "outline_approval": approval}, 3)

    def records(self, kind: str) -> list[dict]:
        directory = pf_config.work_dir(self.work_id, self.root) / "records" / kind
        return [json.loads(path.read_bytes()) for path in sorted(directory.glob("*.json"))]

    def mode(self) -> str:
        return modes.derive_mode(self.repo, "demo", spec_pr=DRAFT_PR)["mode"]


@pytest_asyncio.fixture(loop_scope="module")
async def harness(temporal_env, tmp_path, monkeypatch, fake_hc_cls, request, caplog):
    providers = FakeProviders(fake_hc_cls)
    for name in ("config", "souls", "worker-skills"):
        shutil.copytree(pf_config.operation_root() / name, tmp_path / "Operations/ProductForge" / name)
    copy_core(tmp_path)
    git(tmp_path, "init", "-b", "main")
    git(tmp_path, "-c", "user.name=Test Author", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
        "commit", "--allow-empty", "-m", "AgentFabric pin without contract references")
    (tmp_path / "Vaults").mkdir()
    checkout = tmp_path / "Tmp/worktrees/Vaults/Specs/demo"
    checkout.parent.mkdir(parents=True)
    resolve_target = admission._spec_target

    def spec_target(repo, project, root, pin):
        if repo == tmp_path / "Specs":
            return resolve_target(repo, project, root, pin)
        # These fixtures already have their project branch checked out.
        target = dict(kind="specs", repo=str(repo), integration_worktree=str(repo), integration_branch=project,
                      task_branch_prefix=f"wt/{project}/", worktree_root=str(repo.parent))
        admission.assert_spec_head(target, pin)
        return target

    monkeypatch.setattr(admission, "_spec_target", spec_target)
    # State (run dirs, results) must land in tmp_path too, or stale results from an earlier run are adopted.
    monkeypatch.setattr(pf_config, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(mermaid, "check_syntax", lambda diagrams: [None] * len(diagrams))
    for module in (activities, integrated_review):
        monkeypatch.setattr(module, "repo_root", lambda: tmp_path)
        monkeypatch.setattr(module, "run_interactive_node", providers.run)
    repo = tmp_path / "Specs"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Test Author")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "commit.gpgsign", "false")
    put(repo, "demo/brief.md", "# 목표\n\n## 사용자 원문\n로그인이 필요해요.\n\n## 합의된 요약\n로그인\n\n"
        "## 범위 밖\n결제\n\n## 열린 질문\n없음\n\n## 대화 재개 지점\n개요 전\n")
    commit(repo, "demo/brief.md")
    git(repo, "worktree", "add", "-b", "demo", str(checkout))
    caplog.set_level(logging.WARNING, logger="productforge.notice_templates")
    yield ParentHarness(temporal_env, checkout, request.node.name, providers, root=tmp_path, primary=repo)
    assert not [r for phase in ("setup", "call") for r in caplog.get_records(phase)
                if r.name == "productforge.notice_templates"]


async def test_new_outline_prompts_for_the_spec_tree_and_fixes_mechanical_failure(harness):
    assert harness.mode() == "INTAKE"
    harness.providers.omit_contracts = True
    harness.providers.outline_bad_file = True
    def fix_graph(cwd, node, _prompt):
        anchor = "#용어" if node == "outline-fix" else "#없는-제목"
        page = cwd / "demo/spec/Outline.md"
        page_text = page.read_text()
        if node == "outline" and "승인 시간" not in page_text:
            page.write_text(page_text.replace("\n## 이번 버전의 범위", "\n### 소유자가 정하는 것: 승인 시간\n\n아침입니다.\n\n"
                                              "### 문제가 생기면\n\n- **승인 지연,** 기다립니다.\n\n## 이번 버전의 범위")
                            .replace("사용자가 기능을 씁니다.", "사용자가 기능을 씁니다. 😀"))
        elif node == "outline-fix":
            page.write_text(page_text.replace(" 😀", ""))
        grounds = "근거: 승인 시간\n근거: 승인 지연\n" if node == "outline-fix" else ""
        put(cwd, "demo/spec/features/auth/requirements.md", "# 인증\n\n## REQ-100: 인증\n"
            f"[로그인](../../용어.md{anchor})\n근거: 인증\n{grounds}")
    harness.providers.outline_hook = fix_graph
    direction(harness.repo, "D-1", "outline_revise", "confirmed")
    async with harness.worker():
        result = await harness.outline(directions=["D-1"])
    assert result["status"] == "outlined"
    assert specs.outline_check(harness.project) == []
    assert result["outcome"] == "complete" and result["segments"] == 2
    assert result["commit"] == result["integration_head"] == git(harness.repo, "rev-parse", "HEAD")
    assert len(harness.usage_checks) == 2
    assert {row["selection_authority"] for row in harness.records("GraphAssignment")} == {"operation_fixed"}
    assert [row["trigger_kind"] for row in harness.records("GraphSegment")] == ["initial", "remaining_work"]
    first_check, final_check = harness.records("RunEvaluation")
    assert first_check["evaluator_id"] == final_check["evaluator_id"] == "productforge.outline-check.v1"
    assert first_check["failed_criterion_ids"] == ["outline-check"]
    assert final_check["passed_criterion_ids"] == ["directions-applied", "outline-check"]
    assert {row["outcome"] for row in harness.records("ExecutionReceipt")} == {"succeeded"}
    assert {row["effect_id"] for row in harness.records("ExecutionReceipt")} == {
        row["effect_id"] for row in harness.records("ExecutionIntent")}
    assert harness.mode() == "OUTLINE_REVIEW"
    assert "`OUTLINE_REVIEW`" in (harness.project / "STATUS.md").read_text()
    calls = harness.providers.calls
    assert [c["node"] for c in calls] == ["outline", "outline-fix"]
    assert [(n.node, n.phase, n.status) for n, _ in harness.notices] == [
        ("outline", "start", "running"), ("outline", "end", "running"),
        ("outline_check", "start", "running"), ("outline_check", "end", "check_failed"),
        ("outline", "start", "running"), ("outline", "end", "running"),
        ("outline_check", "start", "running"), ("outline_check", "end", "pass"),
        ("outline_done", "end", "outlined"),
    ]
    assert "ghost.md" in harness.providers.corrections[0]
    assert "Mechanical Outline Check Failures" in calls[1]["prompt"]
    assert "spec/contracts/index.md: missing" in calls[1]["prompt"]
    assert "spec/Outline.md:3: Write the meaning in words instead of emoji" in calls[1]["prompt"]
    assert "spec/features/auth/requirements.md:4: broken link: ../../용어.md#없는-제목" in calls[1]["prompt"]
    page_lines = (harness.project / "spec/Outline.md").read_text().splitlines()
    for start in ("### 소유자가 정하는 것: 승인 시간", "- **승인 지연,**"):
        line = next(n for n, text in enumerate(page_lines, 1) if text.startswith(start))
        assert f"spec/Outline.md:{line}: Name this owner item" in calls[1]["prompt"]
    for call in calls:
        prompt = call["prompt"]
        for token in ("`pf-spec-author`", "`pf-spec-graph`",
                      "기능 | 파일 | REQ 대역 | 설명", "[features/<fid>/index.md](features/<fid>/index.md)",
                      "`external.md`", "features/<fid>/facts.md", "## 설계 선택", "## 공유 계약"):
            assert token in prompt, token
        assert "## 한눈에 보기" not in prompt  # page form is supplied by the role brief
    assert "D-1/D1: 사용자 지시 반영" in calls[0]["prompt"]
    assert specs.parse_directions(harness.project)[0]["status"] == "applied"
    history = await harness.env.client.get_workflow_handle(f"{harness.queue}-outline-1").fetch_history()
    scheduled = [event.activity_task_scheduled_event_attributes for event in history.events
                 if event.HasField("activity_task_scheduled_event_attributes")]
    effects = [entry for entry in scheduled if entry.activity_type.name in {"v2_outline", "v2_commit_spec"}]
    assert len(effects) == 4
    assert all((effect.schedule_to_close_timeout.ToSeconds(), effect.heartbeat_timeout.ToSeconds(),
                effect.retry_policy.maximum_attempts) == (10800, 45, 3) for effect in effects)
    await Replayer(workflows=[WorkRunWorkflow], plugins=[LangGraphPlugin(graphs={})]).replay_workflow(history)


async def test_exact_scoped_correction_survives_bounded_remaining_work_summary(harness, tmp_path):
    root = tmp_path / "scoped"
    root.mkdir()
    harness.repo = project(root, ["auth"])
    harness.project = harness.repo / "demo"
    before = owner_page({"auth": "auth"})
    put(harness.repo, "demo/spec/Outline.md", before)
    commit(harness.repo, "demo/spec/Outline.md")
    direction(harness.repo, "D-3", "outline_revise", "confirmed")
    head = git(harness.repo, "rev-parse", "HEAD")
    # The failed outline is valid as an edit to line 1, but its new links are broken.
    missing = [f"absent-spec-file-with-long-name-{n:02}.md" for n in range(16)]

    def edit_title(cwd, node, _prompt):
        title = ("# 개요 " + " ".join(f"[누락]({name})" for name in missing)) if node == "outline" else "# 확인된 개요"
        put(cwd, "demo/spec/Outline.md", title + "\n" + before.split("\n", 1)[1])

    harness.providers.outline_hook = edit_title
    scope = {"mode": "focused", "base_commit": head,
             "edits": [{"path": "spec/Outline.md", "start": 1, "end": 1, "issue": "제목 수정"}],
             "verify": {"auth": "제목 검증"}}
    async with harness.worker():
        result = await harness.outline(scope=scope)
    assert result["status"] == "outlined"
    summary = next(g["summary"] for g in harness.records("RemainingWork")[0]["gaps"] if g["criterion_id"] == "outline-check")
    assert len(summary) == 512 and missing[-1] not in summary
    assert all(name in harness.providers.calls[-1]["prompt"] for name in missing)
    assert git(harness.repo, "log", "--reverse", "--format=%s", f"{head}..HEAD").splitlines() == [
        "spec(demo): outline r1", "spec(demo): outline-fix r1", "spec(demo): outline-records 1"]


@pytest.mark.parametrize("explicit", [False, True])
async def test_outline_directions_default_to_applied_unless_explicitly_declined(harness, explicit):
    direction(harness.repo, "D-1", "outline_revise", "confirmed")
    direction(harness.repo, "D-2", "outline_revise", "confirmed")
    harness.providers.omit_directive_report = not explicit
    harness.providers.declined_directives = {"D-1/D1"}
    async with harness.worker():
        result = await harness.outline()
    assert (result["status"], result["outcome"], result["segments"]) == (
        "outlined", "return_to_director" if explicit else "complete", 1,
    )
    assert result["failures"] == []
    assert result["unapplied_directions"] == (["D-1"] if explicit else [])
    assert [row["status"] for row in specs.parse_directions(harness.project)] == [
        "confirmed" if explicit else "applied", "applied",
    ]
    [evaluated] = harness.records("RunEvaluation")
    assert evaluated["failed_criterion_ids"] == (["directions-applied"] if explicit else [])
    assert harness.records("RemainingWork") == []


@pytest.mark.parametrize("blocking", [False, True])
async def test_only_blocking_outline_question_stops_round(harness, blocking):
    direction(harness.repo, "D-1", "outline_revise", "confirmed")
    harness.providers.outline_question = blocking
    harness.providers.nonblocking_question = not blocking
    async with harness.worker():
        result = await harness.outline()
    assert (result["status"], result["outcome"], result["segments"]) == (
        ("needs_human", "return_to_director", 1) if blocking else ("outlined", "complete", 1)
    )
    assert result["question_ids"] == ["Q-1"] and result["questions"][0]["blocking"] is blocking
    assert specs.parse_questions(harness.project)[0]["blocking"] is blocking
    assert specs.parse_directions(harness.project)[0]["status"] == ("confirmed" if blocking else "applied")
    assert harness.records("RemainingWork") == []
    assert any(n.node == "outline_check" for n, _ in harness.notices) is not blocking
    assert all(n.node != "workflow" for n, _ in harness.notices)


async def test_outline_prompt_preserves_existing_ac_verify_and_shows_evidence_requests(harness, tmp_path):
    # Reuse a Specs repo with existing AC/Verify and a prior cycle record.
    root = tmp_path / "existing"
    root.mkdir()
    harness.repo = project(root, ["auth"])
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
    direction(harness.repo, "D-3", "outline_revise", "confirmed")
    feature = harness.project / "spec/features/auth/requirements.md"
    before = feature.read_bytes()
    async with harness.worker():
        assert (await harness.outline())["status"] == "outlined"
    prompt = harness.providers.calls[0]["prompt"]
    assert "`pf-spec-author`" in prompt and "src/handler.py" in prompt
    assert "Target source (pinned)" not in prompt
    assert feature.read_bytes() == before
    assert specs.outline_check(harness.project) == []


async def test_outline_source_pin_creates_snapshot_and_populates_evidence_map(harness, tmp_path):
    put(harness.repo, "target/handler.py", "def run():\n    return True\n")
    sha = commit(harness.repo, "target/handler.py")
    source = {"repo": str(harness.repo), "commit": sha, "paths": ["target"]}
    harness.providers.sources = {"auth": ["target/handler.py", "demo/brief.md", "../untrusted"], "ghost": ["target/handler.py"]}
    await activities.run_outline(OutlineActivityInput(harness.queue, "demo", str(harness.repo), source=source,
                                                           admitted_commit=sha))
    prompt = harness.providers.calls[0]["prompt"]
    assert "Target source (pinned)" in prompt and sha in prompt
    path = source_pin.snapshot_path(source, project="demo", root=tmp_path)
    assert str(path) in prompt and git(path, "rev-parse", "HEAD") == sha
    assert source_pin.load_source_map("demo", "auth", root=tmp_path)["paths"] == ["target/handler.py"]
    assert source_pin.load_source_map("demo", "ghost", root=tmp_path) == {}


async def test_outline_source_invalid_before_provider(harness):
    with pytest.raises(ApplicationError, match="source.commit") as error:
        await activities.run_outline(OutlineActivityInput(harness.queue, "demo", str(harness.repo), admitted_commit=git(harness.repo, "rev-parse", "HEAD"),
                                     source={"repo": str(harness.repo), "commit": "0" * 40, "paths": ["demo"]}))
    assert error.value.non_retryable and harness.providers.calls == []


async def test_outline_blocking_question_and_owner_adr_reach_next_outline(harness):
    harness.providers.outline_question = True
    async with harness.worker():
        first = await harness.outline()
        assert first["question_ids"] == ["Q-1"] and harness.mode() == "INTERVIEW"
        question = harness.project / "questions/Q-1.md"
        question.write_text(question.read_text().replace("status: open", "status: answered").replace("answer: null", "answer: 사용자입니다"))
        put(harness.repo, "demo/decisions/ADR-1.md", "---\nstatus: accepted\ncontext: 답변\ndecision: 읽는 사람은 사용자 한 명입니다.\n"
            "consequences: 반영\nsource_question: questions/Q-1.md\n---\n# ADR-1: 사용자\n")
        commit(harness.repo, "demo/questions/Q-1.md", "demo/decisions/ADR-1.md")
        harness.providers.outline_question = False
        assert (await harness.outline(2))["status"] == "outlined"
    assert "Owner answer: 사용자입니다\nDecision: 읽는 사람은 사용자 한 명입니다." in harness.providers.calls[-1]["prompt"]


async def test_parent_integrated_review_binds_pins_and_contracts_and_drives_ready(harness):
    async with harness.worker():
        assert (await harness.outline())["status"] == "outlined"
        # The child stub exercises the parent, not the provider Feature graph. Supply AC now.
        name = "demo/spec/features/auth/requirements.md"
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
    from stub_spec_review import review_data

    integrated, final = harness.providers.calls[-2:]
    assert review_data(integrated["prompt"])["intent_pins"] == recorded["integrated"]["pins"]
    assert final["node"] == "final_review" and final["cwd"] != integrated["cwd"]
    assert recorded["final"]["verdict"] == "pass" and recorded["final"]["digest"] == recorded["digest"]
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
    from stub_spec_review import review_data

    data = review_data(prompt)
    assert data["intent_pins"] == params.pins
    assert data["source"]["commit"] == sha and data["source"]["paths"] == ["src"]
    assert "pf-spec-macro-review" in prompt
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
    head = git(harness.repo, "rev-parse", "HEAD")
    graph = spec_graph.build(dict(specs._snapshot(harness.project)))
    basis = spec_scope.basis_digest(feature_basis=spec_graph.feature_basis(graph, "auth"),
                                   decisions={}, source_commit="", evidence=[])
    legacy_cycle(harness.repo, 1, "D-2", merged=["auth"], features={"auth": {
        "result": "pass", "reviews": 1, "findings": [], "branch": "wt/demo/auth-c1",
        "commit": head, "verified_commit": head, "basis": basis, "workflow_id": "pf-demo-1-f-auth",
    }})
    harness.providers.integrated_outline_finding = True
    async with harness.worker():
        result = await harness.cycle(2)
    assert result["detail"]["skipped"] and not harness.child.inputs
    assert (result["decision"], result["stop_reason"]) == ("stop", "outline")
    assert harness.mode() == "INTERVIEW"
    assert "세션 규칙" in (harness.project / "STATUS.md").read_text()
    assert any("상세 작성 생략" in text for _, text in harness.notices)
    assert [call["role"] for call in harness.providers.calls] == ["spec_macro_review"]
