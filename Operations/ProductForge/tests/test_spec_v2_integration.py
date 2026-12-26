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
from productforge import admission, gate, modes, source_pin, specs, work_activities
from productforge import integrated_review, spec_v2_activities as activities
from productforge.hc_client import run_interactive_node
from productforge.models import MigrateLayoutInput, NotifyInput, WorkRunInput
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
        self.nonblocking_question = False
        self.omit_directive_report = False
        self.declined_directives: set[str] = set()
        self.integrated_outline_finding = False
        self.wrong_digest_echo = False
        self.sources: dict = {}
        self.flat_despite_layered = False
        self.layered_despite_flat = False
        self.migration_index_only = False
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
                full_review = "## Integration Directions" in prompt
                if full_review:
                    result.update(directions=[], previous=[])
                if self.integrated_outline_finding:
                    result.update(verdict="fail", findings=[{
                        "requirement": "none", "feature": "", "level": "outline", "severity": "medium",
                        "text": "공유 계약에 세션 규칙이 없습니다.",
                    }])
                    if full_review:
                        result["directions"] = [{
                            "resolves": [1], "rule": "개요 승인에서 세션 규칙을 확정합니다.",
                            "authority": {"kind": "shared", "path": "spec/contracts.md", "heading": "공유 계약"},
                            "references": [], "changes": [{"feature": "", "requirement": "none",
                                                           "path": "spec/contracts.md", "action": "세션 규칙을 명시합니다."}],
                            "check": "승인한 세션 규칙과 일치합니다.", "needs_owner": False, "question": "",
                        }]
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
        if not (spec / "map.md").is_file():
            if (spec / "contracts.md").is_file():
                (spec / "contracts.md").unlink()
            if (spec / "features").is_dir():
                for flat in (spec / "features").glob("*.md"):
                    flat.unlink()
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
        layered = (LAYERED in prompt and not self.flat_despite_layered) or self.layered_despite_flat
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
                        activities.migrate_outline_layout_activity, activities.outline_activity,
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
        # The legacy layout fixtures already have their project branch checked out.
        target = dict(kind="specs", repo=str(repo), integration_worktree=str(repo), integration_branch=project,
                      task_branch_prefix=f"wt/{project}/", worktree_root=str(repo.parent))
        admission.assert_spec_head(target, pin)
        return target

    monkeypatch.setattr(admission, "_spec_target", spec_target)
    # State (run dirs, results) must land in tmp_path too, or stale results from an earlier run are adopted.
    monkeypatch.setattr(pf_config, "repo_root", lambda: tmp_path)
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
        flowed = " ".join(prompt.split())
        for token in [LAYERED, "[features/<fid>/index.md](features/<fid>/index.md)", "`contracts/<name>.md`",
                      "features/<fid>/details/<name>.md", "easy-to-read Korean",
                      "### A. Write for two readers, in layers", "### B. L1 `spec/index.md`", "FORBIDDEN in L1",
                      "### C. L2 overviews", "### D. L3 machine contract",
                      "### E. L4 details (written by Detail only; Outline never creates them)",
                      "### F. Leave implementation facts to Detail", "### G. Final self-check",
                      "2,000–4,000 Korean characters"]:
            assert token in prompt, token
        for phrase in [
            "Never move text out of `requirements.md`",
            "Never create `details/` or any file in it.",
            "Moving existing text is allowed only among `index.md` documents, `contracts/` and `background/`",
            "A `RULE-` declaration never moves: its `###` heading and `toml spec-graph` block stay in `contracts/index.md`. Only prose bodies without spec-graph blocks may move to `contracts/<name>.md`.",
        ]:
            assert phrase in flowed, phrase
        for token in [MIGRATION, "6–8k", "Use the split layout", "legacy outline",
                      "Outline creates them only when moving existing text",
                      "link the `details/` document that holds it"]:
            assert token not in prompt, token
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
    harness.repo = project(root, ["auth"], legacy=True)
    harness.project = harness.repo / "demo"
    before = (harness.project / "spec/index.md").read_text()
    direction(harness.repo, "D-3", "outline_revise", "confirmed")
    head = git(harness.repo, "rev-parse", "HEAD")
    # The failed outline is valid as an edit to line 1, but its new links are broken.
    missing = [f"absent-spec-file-with-long-name-{n:02}.md" for n in range(16)]

    def edit_title(cwd, node, _prompt):
        title = ("# 개요 " + " ".join(f"[누락]({name})" for name in missing)) if node == "outline" else "# 확인된 개요"
        put(cwd, "demo/spec/index.md", title + "\n" + before.split("\n", 1)[1])

    harness.providers.outline_hook = edit_title
    scope = {"mode": "focused", "base_commit": head,
             "edits": [{"path": "spec/index.md", "start": 1, "end": 1, "issue": "제목 수정"}],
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
                  "This is a legacy outline.", "preserve its existing section numbers and titles",
                  "Keep this layout. This run has no `layout_migration`",
                  '`"needs_human": true` with a blocking question',
                  "Do not rewrite untouched sentences in bulk", "src/handler.py", "easy-to-read Korean",
                  "one idea each"]:
        assert token in prompt, token
    for forbidden in [LAYERED, "map.md", "### A. Write for two readers", "Use the split layout",
                      "Migrate only when", "only when a confirmed `outline_revise`"]:
        assert forbidden not in prompt, forbidden
    assert "Target source (pinned)" not in prompt
    assert feature.read_bytes() == before
    assert not (harness.project / "spec/contracts.md").exists()
    assert specs.outline_check(harness.project) == []


async def test_outline_source_pin_creates_snapshot_and_populates_evidence_map(harness, tmp_path):
    put(harness.repo, "target/handler.py", "def run():\n    return True\n")
    sha = commit(harness.repo, "target/handler.py")
    source = {"repo": str(harness.repo), "commit": sha, "paths": ["target"]}
    harness.providers.sources = {"auth": ["target/handler.py", "demo/brief.md", "../untrusted"], "ghost": ["target/handler.py"]}
    await activities.run_outline(OutlineActivityInput(harness.queue, "demo", str(harness.repo), source=source))
    prompt = harness.providers.calls[0]["prompt"]
    assert "Target source (pinned)" in prompt and sha in prompt
    path = source_pin.snapshot_path(source, project="demo", root=tmp_path)
    assert str(path) in prompt and git(path, "rev-parse", "HEAD") == sha
    assert source_pin.load_source_map("demo", "auth", root=tmp_path)["paths"] == ["target/handler.py"]
    assert source_pin.load_source_map("demo", "ghost", root=tmp_path) == {}


async def test_outline_source_invalid_before_provider(harness):
    with pytest.raises(ApplicationError, match="source.commit") as error:
        await activities.run_outline(OutlineActivityInput(harness.queue, "demo", str(harness.repo),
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


@pytest.mark.parametrize("layout", ["split", "layered"])
async def test_parent_integrated_review_binds_pins_and_contracts_and_drives_ready(harness, layout):
    contracts = "`spec/contracts.md`" if layout == "split" else "`spec/contracts/index.md`"
    if layout == "split":  # an established split project keeps its layout; a new one is written layered
        put(harness.repo, "demo/spec/index.md", "# 데모\n\n[용어](ontology.md)와 [공유 계약](contracts.md)\n\n"
            "## 기능 지도\n\n| 기능 | 파일 | REQ 대역 | 설명 |\n|---|---|---|---|\n"
            "| `auth` | [인증](features/auth.md) | REQ-100..REQ-199 | 인증 |\n\n## 설계 선택\n없음\n")
        put(harness.repo, "demo/spec/contracts.md", "# 공통 규칙\n\n## 공유 계약\n오류 형식을 통일합니다.\n")
        put(harness.repo, "demo/spec/ontology.md", "# 용어집\n\n## 용어\n사용자: 운영자\n\n## 관계\n사용자가 로그인합니다.\n")
        put(harness.repo, "demo/spec/features/auth.md", "# 인증\n\n## REQ-100: 인증\n사용자가 로그인합니다.\n")
        commit(harness.repo, "demo/spec")
        direction(harness.repo, "D-1", "outline_approve", "confirmed")
    async with harness.worker():
        assert (await harness.outline())["status"] == "outlined"
        if layout == "split":
            outline_prompt = harness.providers.calls[0]["prompt"]
            assert "Use the split layout" in outline_prompt
            assert "Keep this layout. This run has no `layout_migration`" in outline_prompt
            assert "This is a legacy outline" not in outline_prompt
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
    layered_tokens = [
        "`spec/map.md`", "`spec/choices.md`", "fixable inside `spec/features/<fid>/`",
        "each AC states one behavior", "concrete facts sit in details/",
        "each overview (index.md) matches its requirements", "All four are advisory",
        "readability of L1/L2 is advisory", "never as a failing finding",
        'Put that note in `"summary"` only: do not add it to `"findings"` and do not let it change the `"verdict"`.',
    ]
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
                "happens only later, under an owner-confirmed adjust direction. Create no `details/` files.") in flowed
        assert ("RULE `###` headings with their `toml spec-graph` blocks stay in `contracts/index.md`. "
                "Only prose bodies without spec-graph blocks may move into `contracts/<name>.md` (verbatim)") in flowed
        assert "contracts/index.md` and `ontology.md`" in flowed
        assert "Detail's job" not in prompt and "6–8k" not in prompt
        history = await harness.env.client.get_workflow_handle(f"{harness.queue}-outline-1").fetch_history()
        await Replayer(workflows=[WorkRunWorkflow], plugins=[LangGraphPlugin(graphs={})]).replay_workflow(history)

        direction(harness.repo, "D-4", "outline_approve", "confirmed")
        cycle = await harness.cycle(approval="D-4")
    assert cycle["merged"] == ["auth", "search"] and cycle["decision"] == "converged"
    assert cycle["detail"]["changed_features"] == ["auth", "search"]
    assert harness.mode() == "READY"


@pytest.mark.parametrize("case,message", [
    ("scope", "full Outline"), ("value", "must be 'layered'"), ("layered", "existing legacy or split outline"),
    ("new", "committed regular file"), ("no_direction", "confirmed unapplied outline_revise records"),
    ("bad_direction", "confirmed unapplied outline_revise records"),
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
    with pytest.raises(ValueError, match=message):
        if case in ("dirty", "broken"):
            await activities.migrate_outline_layout(MigrateLayoutInput(harness.queue, "demo", str(harness.repo), ["D-3"]))
        else:
            await harness.outline(**kwargs)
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
        with pytest.raises(ValueError, match="existing legacy or split outline"):
            await harness.outline(2, directions=["D-3"], layout_migration="layered")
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


async def test_new_project_round1_flat_result_keeps_round2_layered(harness):
    # Round 1 writes a flat draft and fails; Round 2 must still target layered, not legacy/split.
    harness.providers.flat_despite_layered = True
    async with harness.worker():
        first = await harness.outline(1)
        assert first["status"] == "check_failed"
        assert specs.spec_layout(harness.project) == "split"
        # Round 2 still rejects a flat outline, then succeeds when writing layered.
        second = await harness.outline(2)
        assert second["status"] == "check_failed"
        assert any("writes the layered layout" in failure for failure in second["failures"])
        harness.providers.flat_despite_layered = False
        third = await harness.outline(3)
    assert third["status"] == "outlined"
    assert specs.spec_layout(harness.project) == "layered"
    assert specs.outline_check(harness.project) == []
    assert all(LAYERED in call["prompt"] for call in harness.providers.calls)


async def test_new_project_round1_flat_needs_human_keeps_round2_layered_and_allows_migration(harness, tmp_path):
    # Round 1 writes a flat draft and stops on needs_human (skipping outline_check).
    harness.providers.flat_despite_layered = True
    harness.providers.outline_question = True
    async with harness.worker():
        first = await harness.outline(1)
        assert first["status"] == "needs_human"
        assert specs.spec_layout(harness.project) == "split"
        direction(harness.repo, "D-1", "outline_revise", "confirmed")
        harness.providers.flat_despite_layered = False
        harness.providers.outline_question = False
        # Without layout_migration, Round 2 still targets layered (unestablished flat draft).
        second = await harness.outline(2, directions=["D-1"])
    assert second["status"] == "outlined"
    assert specs.spec_layout(harness.project) == "layered"
    assert [LAYERED in call["prompt"] for call in harness.providers.calls] == [True, True]

    # Existing migration refusal rules stay unchanged: an unestablished valid flat draft can still
    # run layout_migration="layered" when confirmed outline_revise is supplied.
    unest = tmp_path / "unestablished-migrate"
    unest.mkdir()
    harness.repo = project(unest, ["auth"], legacy=True, approval="")
    harness.project = harness.repo / "demo"
    direction(harness.repo, "D-1", "outline_revise", "confirmed")
    async with harness.worker():
        migrated = await harness.outline(3, directions=["D-1"], layout_migration="layered")
    assert migrated["status"] == "outlined"
    assert migrated["layout_migration"]["layout"] == "layered"
    assert specs.spec_layout(harness.project) == "layered"


@pytest.mark.parametrize("first_needs_human", [False, True])
@pytest.mark.parametrize("established_by", ["approve", "cycle"])
async def test_established_flat_round_without_migration_keeps_target_on_followup(
    harness, tmp_path, established_by, first_needs_human
):
    root = tmp_path / f"flat-{established_by}"
    root.mkdir()
    harness.repo = project(root, ["auth"], legacy=(established_by == "approve"),
                           approval="D-2" if established_by == "approve" else "")
    harness.project = harness.repo / "demo"
    if established_by == "cycle":
        legacy_cycle(harness.repo, 1, "D-2")
    direction(harness.repo, "D-3", "outline_revise", "confirmed")
    harness.providers.layered_despite_flat = True
    harness.providers.outline_question = first_needs_human
    expected_layout = "legacy" if established_by == "approve" else "split"
    drift = f"keeps the {expected_layout} layout without layout_migration"
    async with harness.worker():
        first = await harness.outline(directions=["D-3"])
        assert first["status"] == ("needs_human" if first_needs_human else "check_failed")
        assert any(drift in failure for failure in first["failures"])
        assert specs.spec_layout(harness.project) == "layered"
        assert specs.parse_directions(harness.project)[-1]["status"] == "confirmed"
        harness.providers.outline_question = False
        # Leave the unauthorized (committed) spec tree in place for both Round 2 writes.
        second = await harness.outline(2, directions=["D-3"])
    assert second["status"] == "check_failed"
    assert any(drift in failure for failure in second["failures"])
    assert [call["node"] for call in harness.providers.calls] == (
        ["outline", "outline", "outline-fix"] if first_needs_human
        else ["outline", "outline-fix", "outline", "outline-fix"]
    )
    for call in harness.providers.calls:
        assert LAYERED not in call["prompt"]
        if call["node"] == "outline-fix":
            assert drift in call["prompt"]
    assert specs.parse_directions(harness.project)[-1]["status"] == "confirmed"


@pytest.mark.parametrize("layout", ["legacy", "split"])
async def test_outline_rejects_valid_flat_layout_transition(harness, tmp_path, layout):
    legacy = layout == "legacy"
    root = tmp_path / "flat-transition"
    root.mkdir()
    harness.repo = project(root, ["auth"], legacy=legacy)
    harness.project = harness.repo / "demo"
    direction(harness.repo, "D-3", "outline_revise", "confirmed")
    original = (harness.project / "spec/index.md").read_text(encoding="utf-8")

    def hook(cwd: Path, node: str, prompt: str) -> None:
        spec = cwd / "demo/spec"
        if legacy:
            intro, _, contract = original.partition("\n## 공유 계약")
            put(spec, "index.md", intro + "\n[공유 계약](contracts.md)\n")
            put(spec, "contracts.md", "# 공통 규칙\n\n## 공유 계약" + contract)
        else:
            (spec / "contracts.md").unlink(missing_ok=True)
            put(spec, "index.md", original.replace("[공유 계약](contracts.md)\n", "")
                + "\n## 공유 계약\n\n오류 형식을 통일합니다.\n")

    harness.providers.outline_hook = hook
    async with harness.worker():
        result = await harness.outline(directions=["D-3"])
        history = await harness.env.client.get_workflow_handle(f"{harness.queue}-outline-1").fetch_history()
    assert specs.outline_check(harness.project) == []
    assert specs.spec_layout(harness.project) == ("split" if legacy else "legacy")
    assert result["status"] == "check_failed"
    assert len(result["failures"]) == 1
    assert f"keeps the {layout} layout without layout_migration" in result["failures"][0]
    assert [call["node"] for call in harness.providers.calls] == ["outline", "outline-fix"]
    assert specs.parse_directions(harness.project)[-1]["status"] == "confirmed"
    await Replayer(workflows=[WorkRunWorkflow], plugins=[LangGraphPlugin(graphs={})]).replay_workflow(history)


async def test_migration_round_fails_on_requirements_edit_and_recovers_from_baseline_copy(harness, tmp_path):
    legacy_with_revision(harness, tmp_path / "mig-recover", ["auth"])
    before_req = (harness.project / "spec/features/auth.md").read_bytes()

    def hook(cwd: Path, node: str, prompt: str) -> None:
        req = cwd / "demo/spec/features/auth/requirements.md"
        if node == "outline":
            req.write_text(req.read_text(encoding="utf-8") + "\n임의로 수정한 줄\n", encoding="utf-8")
        else:
            match = re.search(r"\(restore exact bytes from ([^)]+)\)", prompt)
            assert match is not None, prompt
            req.write_bytes(Path(match.group(1)).read_bytes())

    harness.providers.outline_hook = hook
    async with harness.worker():
        result = await harness.outline(directions=["D-3"], layout_migration="layered")
    assert result["status"] == "outlined", result
    assert [c["node"] for c in harness.providers.calls] == ["outline", "outline-fix"]
    assert MIGRATION in harness.providers.calls[1]["prompt"]
    assert "spec/features/auth/requirements.md: changed during layout migration" in harness.providers.calls[1]["prompt"]
    assert (harness.project / "spec/features/auth/requirements.md").read_bytes() == before_req
    assert specs.parse_directions(harness.project)[-1]["status"] == "applied"


async def test_migration_round_rejects_moved_contract_and_changed_ontology_spec_graph_blocks(harness, tmp_path):
    legacy_with_revision(harness, tmp_path / "mig-graph", ["auth"])
    index_path = harness.project / "spec/index.md"
    index_path.write_text(
        index_path.read_text(encoding="utf-8")
        + "\n### 1. 오류 규칙\n공통 오류 규칙입니다.\n"
        + "```toml spec-graph\n"
        + 'id = "RULE-err"\n'
        + 'depends_on = ["TERM-feat"]\n'
        + "```\n",
        encoding="utf-8",
    )
    ontology_path = harness.project / "spec/ontology.md"
    ontology_path.write_text(
        "# 용어집\n\n## 용어\n\n### 기능\n한 가지 일입니다.\n"
        "```toml spec-graph\n"
        'id = "TERM-feat"\n'
        "```\n\n## 관계\n기능을 조합합니다.\n",
        encoding="utf-8",
    )
    commit(harness.repo, "demo/spec/index.md", "demo/spec/ontology.md")

    def hook(cwd: Path, node: str, prompt: str) -> None:
        spec = cwd / "demo/spec"
        put(spec, "contracts/index.md", "# 공유 계약\n\n## 공유 계약\n\n- [오류 규칙](errors.md)\n")
        put(spec, "contracts/errors.md",
            "# 오류 규칙\n\n### 1. 오류 규칙\n공통 오류 규칙입니다.\n"
            "```toml spec-graph\n"
            'id = "RULE-err"\ndepends_on = ["TERM-feat"]\n```\n')
        ont = spec / "ontology.md"
        ont.write_text(ont.read_text(encoding="utf-8").replace("TERM-feat", "TERM-edited"), encoding="utf-8")

    harness.providers.outline_hook = hook
    async with harness.worker():
        result = await harness.outline(directions=["D-3"], layout_migration="layered")
    assert result["status"] == "check_failed"
    assert any("spec/contracts/index.md: toml spec-graph blocks changed" in f for f in result["failures"])
    assert any("spec/contracts/errors.md: must not contain toml spec-graph" in f for f in result["failures"])
    assert any("spec/ontology.md: toml spec-graph blocks changed" in f for f in result["failures"])
    assert specs.parse_directions(harness.project)[-1]["status"] == "confirmed"


async def test_migration_round_surfaces_preservation_failure_on_needs_human(harness, tmp_path):
    legacy_with_revision(harness, tmp_path / "mig-human", ["auth"])
    harness.providers.outline_question = True

    def hook(cwd: Path, node: str, prompt: str) -> None:
        req = cwd / "demo/spec/features/auth/requirements.md"
        req.write_text(req.read_text(encoding="utf-8") + "\n손상된 줄\n", encoding="utf-8")

    harness.providers.outline_hook = hook
    async with harness.worker():
        result = await harness.outline(directions=["D-3"], layout_migration="layered")
    assert result["status"] == "needs_human"
    assert any("spec/features/auth/requirements.md: changed during layout migration" in f for f in result["failures"])
    assert specs.parse_directions(harness.project)[-1]["status"] == "confirmed"


@pytest.mark.parametrize("first_status,corrupt_first", [
    ("needs_human", False), ("check_failed", True), ("needs_human", True),
])
async def test_migration_preservation_survives_failed_and_blocked_rounds(
    harness, tmp_path, first_status, corrupt_first
):
    legacy_with_revision(harness, tmp_path / "migration-followup", ["auth"])
    harness.providers.outline_question = first_status == "needs_human"
    req = harness.project / "spec/features/auth/requirements.md"
    original = (harness.project / "spec/features/auth.md").read_bytes()
    damage = original + "\n손상된 요구사항\n".encode()
    drift = "spec/features/auth/requirements.md: changed during layout migration"
    rule = '\n### 1. 오류 규칙\n공통 오류 규칙입니다.\n```toml spec-graph\nid = "RULE-err"\n```\n'
    index = harness.project / "spec/index.md"
    index.write_text(index.read_text(encoding="utf-8") + rule, encoding="utf-8")
    commit(harness.repo, "demo/spec/index.md")

    def corrupt(cwd: Path, node: str, prompt: str) -> None:
        req.write_bytes(damage)

    def corrupt_in_followup(cwd: Path, node: str, prompt: str) -> None:
        corrupt(cwd, node, prompt)
        put(harness.project, "spec/contracts/index.md", "# 공유 계약\n\n## 공유 계약\n\n[오류 규칙](errors.md)\n")
        put(harness.project, "spec/contracts/errors.md", "# 오류 규칙\n" + rule)

    harness.providers.outline_hook = corrupt if corrupt_first else None
    async with harness.worker():
        first = await harness.outline(directions=["D-3"], layout_migration="layered")
        assert first["status"] == first_status
        assert any(drift in failure for failure in first["failures"]) == corrupt_first
        assert req.read_bytes() == (damage if corrupt_first else original)
        harness.providers.outline_question = False
        harness.providers.outline_hook = None if corrupt_first else corrupt_in_followup
        second = await harness.outline(2, directions=["D-3"])
        history = await harness.env.client.get_workflow_handle(f"{harness.queue}-outline-2").fetch_history()
    assert second["status"] == "check_failed" and "layout_migration" not in second
    assert any(drift in failure for failure in second["failures"])
    assert drift in harness.providers.calls[-1]["prompt"]
    assert first["layout_migration"]["commit"][:12] in harness.providers.calls[-1]["prompt"]
    if not corrupt_first:
        assert any("spec/contracts/index.md: toml spec-graph blocks changed" in f for f in second["failures"])
        assert any("spec/contracts/errors.md: must not contain toml spec-graph" in f for f in second["failures"])
    assert specs.parse_directions(harness.project)[-1]["status"] == "confirmed"
    await Replayer(workflows=[WorkRunWorkflow], plugins=[LangGraphPlugin(graphs={})]).replay_workflow(history)
