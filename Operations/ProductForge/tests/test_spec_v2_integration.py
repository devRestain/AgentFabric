"""End-to-end revision 2 integration: real records, gate, STATUS, modes, Git, Worker and templates.

Only the provider panes and Discord delivery are fake. The real `run_interactive_node`
drives an in-memory hc pane that writes spec files and JSON results, so result schemas,
the executor registry and the corrective prompt stay in the loop. Owner records are
written the way `spec-git` step 2 does: records, `specs check`, STATUS, explicit commit.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import operationkit
import pytest
import pytest_asyncio
from temporalio import activity
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment

import productforge
import productforge.config as pf_config
import productforge.gate as gate
import productforge.modes as modes
import productforge.spec_v2_activities as v2_activities
import productforge.specs as specs
import productforge.worker as pf_worker
from productforge.hc_client import run_interactive_node
from productforge.models import NotifyInput, SpecCycleInput, SpecOutlineInput
from productforge.notice_templates import is_muted, load_templates, render, template_keys
from productforge.spec_v2_workflows import SpecCycleWorkflow, SpecOutlineWorkflow

PROJECT = "demo"
FEATURES = {"auth": (100, "로그인"), "search": (200, "검색")}
# One event loop for the shared time-skipping server, the Worker fixture and the tests.
pytestmark = pytest.mark.asyncio(loop_scope="module")
DRAFT_PR = {"state": "open", "draft": True, "approved": False}
# Template keys that only revision 2 events use; `default` and revision 1 keys never match.
REVISION_2_KEY = re.compile(
    r"\A(?:outline|outline_check|outline_done|detail|feature_start|merge|integrated_review|"
    r"cycle_done|feature_done|fix|feature\.[a-z_]+|cycle\.readiness_gate)\."
)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


def _cli(module: str, *args: str) -> str:
    """Run a ProductForge CLI from the same sources as this test."""
    sources = [str(Path(package.__file__).resolve().parents[1]) for package in (productforge, operationkit)]
    done = subprocess.run(
        [sys.executable, "-m", module, *args], capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sources), "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert done.returncode == 0, f"{module} {args} exited {done.returncode}: {done.stderr}"
    return done.stdout


# --- Provider documents in the impl.md section 1 formats --------------------------


def _index_text() -> str:
    rows = "\n".join(
        f"| `{fid}` | [features/{fid}.md](features/{fid}.md) | REQ-{low}..REQ-{low + 99} | {name} 기능 |"
        for fid, (low, name) in FEATURES.items()
    )
    return (
        "# 데모 서비스\n\n용어는 [용어집](ontology.md)을 따릅니다.\n\n## 기능 지도\n\n"
        "| 기능 | 파일 | REQ 대역 | 설명 |\n|---|---|---|---|\n"
        f"{rows}\n\n## 공유 계약\n\n- 모든 기능은 같은 오류 형식을 씁니다.\n"
    )


def _ontology_text() -> str:
    return "# 용어집\n\n## 용어\n\n- 사용자(user): 서비스를 쓰는 사람\n\n## 관계\n\n- 사용자는 로그인한 뒤 검색합니다.\n"


def _skeleton_text(fid: str) -> str:
    low, name = FEATURES[fid]
    return f"# {name}\n\n[용어집](../ontology.md)\n\n## REQ-{low}: {name} 기본 흐름\n\n{name}을 할 수 있습니다.\n"


def _detail_text(fid: str, cycle: int) -> str:
    low, _ = FEATURES[fid]
    return (
        _skeleton_text(fid)
        + f"\n- AC-{low}-1: 올바른 입력이면 성공합니다. (사이클 {cycle})\n"
        + "  - Verify: `make check` 명령이 0으로 끝납니다.\n"
    )


def _finding(requirement: str, text: str, severity: str = "high") -> dict[str, str]:
    return {"severity": severity, "requirement": requirement, "text": text}


class Providers:
    """Scripted provider panes: each call writes real files and one JSON result."""

    def __init__(self, hc_cls: type) -> None:
        self.hc_cls = hc_cls
        self.calls: list[dict[str, Any]] = []
        self.corrections: list[str] = []
        # Nodes whose default provider reports without editing any file.
        self.idle: set[str] = set()
        # Overrides keyed by "<node>" or "<node>:<feature>"; each returns result fields.
        self.script: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {}

    async def run(self, role: str, node: str, prompt: str, result_path: Path, **kwargs: Any) -> dict[str, Any]:
        cwd = Path(kwargs["cwd"])
        workflow_id = kwargs["workflow_id"]
        feature = workflow_id.rsplit("-f-", 1)[1] if "-f-" in workflow_id else ""
        call = {
            "role": role, "node": node, "prompt": prompt, "cwd": cwd, "feature": feature,
            "workflow_id": workflow_id, "round": kwargs["round_num"],
            "digest": kwargs.get("expected_digest"), "turn": 0,
        }
        self.calls.append(call)

        def on_send(_hc: Any, _pane: str, text: str) -> None:
            call["turn"] += 1
            if call["turn"] > 1:
                self.corrections.append(text)
            result = self._result(call)
            Path(result_path).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")

        pane = self.hc_cls(boot_status={"app": "fake", "state": "idle"}, on_send=on_send)
        assert kwargs.pop("hc", None) is None
        return await run_interactive_node(
            role, node, prompt, result_path, hc=pane, trust_settle_delay=0, **kwargs,
        )

    def of(self, node: str, *, feature: str = "", workflow_id: str = "") -> list[dict[str, Any]]:
        return [
            call for call in self.calls
            if call["node"] == node
            and (not feature or call["feature"] == feature)
            and (not workflow_id or call["workflow_id"].startswith(workflow_id))
        ]

    def _result(self, call: dict[str, Any]) -> dict[str, Any]:
        base = call["node"].split("-", 1)[0]
        keys = [f"{call['node']}:{call['feature']}", f"{base}:{call['feature']}", call["node"], base]
        override = next((self.script[key] for key in keys if key in self.script), None)
        default = getattr(self, f"_{base}")(call)
        return {**default, **(override(call) if override else {})}

    def _outline(self, call: dict[str, Any]) -> dict[str, Any]:
        spec = call["cwd"] / PROJECT / "spec"
        (spec / "features").mkdir(parents=True, exist_ok=True)
        documents = {"index.md": _index_text(), "ontology.md": _ontology_text()}
        documents.update({f"features/{fid}.md": _skeleton_text(fid) for fid in FEATURES})
        for name, text in documents.items():
            if not (spec / name).exists():
                (spec / name).write_text(text, encoding="utf-8")
        directives = re.findall(r"^- (D-\d+/D\d+):", call["prompt"], re.MULTILINE)
        return {
            "summary": "두 기능의 개요를 정리했습니다.",
            "files": [f"{PROJECT}/spec/{name}" for name in documents],
            "needs_human": False,
            "questions": [],
            "directives_applied": [{"directive": item, "applied": True, "note": "반영함"} for item in directives],
            "proposals": [],
        }

    def _detail(self, call: dict[str, Any]) -> dict[str, Any]:
        files = []
        assigned = [] if "detail" in self.idle else re.findall(r"^- `([a-z-]+)` -> ", call["prompt"], re.MULTILINE)
        for fid in assigned:
            path = call["cwd"] / PROJECT / "spec" / "features" / f"{fid}.md"
            text = path.read_text(encoding="utf-8")
            # First detail adds criteria; later ones touch only features named by the inputs.
            if "AC-" not in text:
                path.write_text(_detail_text(fid, call["round"]), encoding="utf-8")
                files.append(f"{PROJECT}/spec/features/{fid}.md")
            elif f'"feature": "{fid}"' in call["prompt"] or f"{fid} 조정" in call["prompt"]:
                path.write_text(text + f"\n사이클 {call['round']}에서 보완했습니다.\n", encoding="utf-8")
                files.append(f"{PROJECT}/spec/features/{fid}.md")
        return {
            "summary": "기능별 인수 기준을 작성했습니다.", "files": files,
            "needs_human": False, "questions": [], "outline_proposals": [],
        }

    def _feature_issues(self, call: dict[str, Any]) -> dict[str, Any]:
        return {"summary": "눈에 띄는 문제를 정리했습니다.", "issues": []}

    def _edit_feature(self, call: dict[str, Any]) -> list[str]:
        relative = f"{PROJECT}/spec/features/{call['feature']}.md"
        path = call["cwd"] / relative
        path.write_text(
            path.read_text(encoding="utf-8") + f"\n{call['workflow_id']} {call['node']} {call['round']} 수정\n",
            encoding="utf-8",
        )
        return [relative]

    def _feature_revise(self, call: dict[str, Any]) -> dict[str, Any]:
        return {
            "summary": "기능 문서를 다듬었습니다.", "files": self._edit_feature(call),
            "addressed": [], "needs_human": False, "questions": [],
        }

    def _fix(self, call: dict[str, Any]) -> dict[str, Any]:
        return {
            "summary": "검토 지적을 반영했습니다.", "files": self._edit_feature(call),
            "addressed": ["검토 지적"], "needs_human": False, "questions": [],
        }

    def _feature_review(self, call: dict[str, Any]) -> dict[str, Any]:
        return {
            "summary": "기능 검토를 통과했습니다.", "verdict": "pass", "findings": [],
            "needs_human": False, "questions": [],
        }

    def _integrated_review(self, call: dict[str, Any]) -> dict[str, Any]:
        return {
            "summary": "통합 명세가 의도를 충족합니다.", "verdict": "pass",
            "digest": call["digest"], "findings": [],
        }


class Notices:
    """Fake delivery: records every NotifyInput and renders it with the real templates."""

    def __init__(self) -> None:
        self.interrupt_after_detail: int | None = None
        self.inputs: list[NotifyInput] = []
        self.rendered: list[tuple[NotifyInput, str | None, str]] = []

        @activity.defn(name="notify")
        async def fake_notify(notice: NotifyInput) -> dict[str, Any]:
            templates = load_templates()["templates"]
            key = next((key for key in template_keys(notice) if key in templates), None)
            self.inputs.append(notice)
            self.rendered.append((notice, key, render(notice)))
            if notice.node == "detail" and notice.phase == "end" and notice.round == self.interrupt_after_detail:
                raise ApplicationError("interrupted after Detail commit", non_retryable=True)
            return {"notice_id": notice.notice_id, "outcome": "delivered"}

        self.activity = fake_notify

    def assert_revision_2(self) -> None:
        assert self.rendered, "no notice was emitted"
        for notice, key, text in self.rendered:
            event = f"{notice.node}.{notice.phase}.{notice.status}"
            assert key is not None and REVISION_2_KEY.match(key), f"{event} resolved to {key!r}"
            assert text.strip() and "${" not in text, f"{event} rendered badly: {text!r}"
            assert PROJECT in text, f"{event} lost the project: {text!r}"
            if notice.phase == "start":
                assert is_muted(notice), f"{event} should be muted"
        identifiers = [notice.notice_id for notice in self.inputs]
        assert len(set(identifiers)) == len(identifiers), "notice ids repeat"


class Specs:
    """A Specs repository with the persistent project branch checkout spec-git creates."""

    def __init__(self, root: Path, env: WorkflowEnvironment, task_queue: str) -> None:
        self.root = root
        self.env = env
        self.task_queue = task_queue
        self.repo = root / "Vaults" / "Specs"
        self.repo.mkdir(parents=True)
        _git(self.repo, "init", "-b", "main")
        _git(self.repo, "config", "user.name", "Test Author")
        _git(self.repo, "config", "user.email", "test@example.invalid")
        _git(self.repo, "config", "commit.gpgsign", "false")
        (self.repo / "AGENTS.md").write_text("# Specs\n", encoding="utf-8")
        (self.repo / "README.md").write_text("# 명세 저장소\n", encoding="utf-8")
        _git(self.repo, "add", "--", "AGENTS.md", "README.md")
        _git(self.repo, "commit", "-m", "init main")
        _git(self.repo, "branch", PROJECT, "main")
        self.wt = root / "Tmp" / "worktrees" / "Vaults" / "Specs" / PROJECT
        _git(self.repo, "worktree", "add", str(self.wt), PROJECT)
        self.project = self.wt / PROJECT
        self.project.mkdir()
        self.commit_records({
            "brief.md": "# 데모 브리프\n\n## 사용자 원문\n로그인과 검색이 필요해요.\n\n## 합의된 요약\n"
                        "로그인한 사용자가 검색합니다.\n\n## 범위 밖\n결제\n\n## 열린 질문\n없음\n\n"
                        "## 대화 재개 지점\n개요 작성 전\n",
        })

    # Owner records (blacksmith), as spec-git step 2.
    def commit_records(self, files: dict[str, str]) -> None:
        for name, text in files.items():
            path = self.project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        _cli("productforge.specs", "check", str(self.project))
        _cli(
            "productforge.status", "render", "--specs", str(self.wt), "--project", PROJECT,
            "--source-commit", self.head(), "--observed-at", "2026-12-04T00:00:00Z", "--write",
        )
        paths = [f"{PROJECT}/{name}" for name in [*files, "STATUS.md"]]
        _git(self.wt, "add", "--", *paths)
        _git(self.wt, "commit", "-m", f"docs({PROJECT}): owner records")
        self.assert_clean()

    def direction(self, kind: str, status: str, words: str, directives: tuple[str, ...] = ()) -> str:
        number = int(_cli("productforge.specs", "next", str(self.project), "D"))
        body = "".join(f"- D{index}: {text}\n" for index, text in enumerate(directives, 1))
        self.commit_records({
            f"directions/D-{number}.md": f"---\nkind: {kind}\nstatus: {status}\nrecorded_by: blacksmith\n"
                                         f"date: 2026-12-04T00:{number:02d}:00Z\n---\n"
                                         f"## User words\n{words}\n\n## Directives\n{body}",
        })
        return f"D-{number}"

    def answer(self, question: str, answer: str) -> None:
        path = self.project / "questions" / f"{question}.md"
        text = path.read_text(encoding="utf-8")
        text = text.replace("status: open", "status: answered").replace("answer: null", f"answer: {answer}")
        number = int(_cli("productforge.specs", "next", str(self.project), "ADR"))
        self.commit_records({
            f"questions/{question}.md": text,
            f"decisions/ADR-{number}.md": f"---\nstatus: accepted\ncontext: 질문에 답함\ndecision: {answer}\n"
                                          f"consequences: 명세에 반영\nsource_question: questions/{question}.md\n"
                                          f"---\n# ADR-{number}: 사용자 결정\n",
        })

    def head(self) -> str:
        return _git(self.wt, "rev-parse", "HEAD")

    def assert_clean(self) -> None:
        assert _git(self.wt, "status", "--porcelain", "-uall") == ""

    def mode(self, spec_pr: dict | None = None) -> dict:
        return modes.derive_mode(self.wt, PROJECT, spec_pr=spec_pr)

    def cycles(self) -> list[dict]:
        return specs.parse_cycles(self.project)

    async def outline(self, round_num: int = 1, directions: tuple[str, ...] = ()) -> dict[str, Any]:
        result = await self.env.client.execute_workflow(
            SpecOutlineWorkflow.run,
            SpecOutlineInput(project=PROJECT, worktree=str(self.wt), round=round_num, directions=list(directions)),
            id=f"{self.task_queue}-outline-{round_num}",
            task_queue=self.task_queue,
        )
        self.assert_clean()
        _cli("productforge.specs", "check", str(self.project))
        return result

    async def cycle(self, number: int, **overrides: Any) -> dict[str, Any]:
        """Start a cycle with the inputs the Manager takes from the derived mode."""
        mode = self.mode()
        assert mode["mode"] == "CYCLE", mode
        params = SpecCycleInput(
            project=PROJECT, worktree=str(self.wt), specs_repo=str(self.repo), cycle=number,
            outline_approval=mode["outline_approval"], adjustments=mode["queued_adjustments"],
        )
        for name, value in overrides.items():
            setattr(params, name, value)
        result = await self.env.client.execute_workflow(
            SpecCycleWorkflow.run, params,
            id=f"{self.task_queue}-cycle-{number}", task_queue=self.task_queue,
        )
        self.assert_clean()
        _cli("productforge.specs", "check", str(self.project))
        record = self.cycles()[-1]
        assert record["cycle"] == number
        assert {key: value for key, value in record.items() if key not in ("date", "digest")} == {
            key: value for key, value in result.items() if key != "commit"
        }
        assert result["commit"] == self.head()
        return result

    async def approved_outline(self) -> str:
        assert (await self.outline())["status"] == "outlined"
        return self.direction("outline_approve", "confirmed", "이 개요로 진행해 주세요.")


@pytest_asyncio.fixture(scope="module")
async def temporal_env():
    async with await WorkflowEnvironment.start_time_skipping() as env:
        yield env


@pytest_asyncio.fixture
async def harness(
    temporal_env: WorkflowEnvironment,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_hc_cls: type,
    caplog: pytest.LogCaptureFixture,
    request: pytest.FixtureRequest,
):
    providers = Providers(fake_hc_cls)
    notices = Notices()
    # Run records and prompts go to the temporary root, never the checkout's States/.
    monkeypatch.setattr(pf_config, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(v2_activities, "run_interactive_node", providers.run)
    monkeypatch.setattr(pf_worker, "notify_activity", notices.activity)
    task_queue = "tq-int-" + re.sub(r"[^a-z0-9]+", "-", request.node.name.lower()).strip("-")[:60]
    caplog.set_level(logging.WARNING, logger="productforge.notice_templates")
    async with pf_worker.create_worker(temporal_env.client, task_queue=task_queue):
        yield Specs(tmp_path, temporal_env, task_queue), providers, notices
    notices.assert_revision_2()
    fallbacks = [
        record.getMessage()
        for phase in ("setup", "call")
        for record in caplog.get_records(phase)
        if record.name == "productforge.notice_templates"
    ]
    assert fallbacks == []


# --- (a) + (b): first outline, then a converging cycle ------------------------------


async def test_first_outline_then_converged_cycle_reaches_ready_with_draft_pr(harness) -> None:
    repo, providers, notices = harness
    assert repo.mode()["mode"] == "INTAKE"

    outline = await repo.outline()

    assert outline["status"] == "outlined" and outline["failures"] == [] and outline["questions"] == []
    assert outline["commit"] == repo.head()
    assert specs.outline_check(repo.project) == []
    assert _git(repo.wt, "ls-files", f"{PROJECT}/STATUS.md") == f"{PROJECT}/STATUS.md"
    status = (repo.project / "STATUS.md").read_text(encoding="utf-8")
    assert "`OUTLINE_REVIEW`" in status and "`auth`" in status and "`search`" in status
    assert _cli("productforge.specs", "check", str(repo.project)).strip() == "OK"
    mode = repo.mode(DRAFT_PR)
    assert (mode["mode"], mode["next_action"]) == ("OUTLINE_REVIEW", "outline_review")

    approval = repo.direction("outline_approve", "confirmed", "이 개요로 진행해 주세요.")
    result = await repo.cycle(1)

    assert result["outline_approval"] == approval
    assert {fid: item["result"] for fid, item in result["features"].items()} == {"auth": "pass", "search": "pass"}
    assert result["merged"] == ["auth", "search"]
    assert result["integrated"] == {"verdict": "pass", "digest": gate.spec_digest(repo.project), "findings": []}
    assert result["gate"] == {"ready": True, "failures": []}
    assert (result["decision"], result["stop_reason"]) == ("converged", "")
    for fid in FEATURES:
        branch = f"wt/{PROJECT}/{fid}-c1"
        _git(repo.wt, "merge-base", "--is-ancestor", branch, "HEAD")
        assert (repo.root / "Tmp" / "worktrees" / "Vaults" / "Specs" / branch).is_dir()
        assert f"-f-{fid} feature_revise 1 수정" in (repo.project / "spec" / "features" / f"{fid}.md").read_text(encoding="utf-8")
    parsed = specs.parse_cycles(repo.project)
    assert [item["cycle"] for item in parsed] == [1]
    assert parsed[0]["digest"] == gate.spec_digest(repo.project)
    mode = repo.mode(DRAFT_PR)
    assert (mode["mode"], mode["next_action"]) == ("READY", "mark_ready")
    assert "`READY`" in (repo.project / "STATUS.md").read_text(encoding="utf-8")
    assert repo.mode({"state": "open", "draft": False, "approved": False})["mode"] == "PENDING"
    assert {call["role"] for call in providers.calls} == {
        "spec_draft_full", "spec_issue_finder", "spec_draft_detail", "spec_issue_review", "spec_macro_review",
    }
    assert providers.corrections == []
    assert notices.inputs[-1].status == "converged"


# --- (c): exhausted feature is kept out and carried into the next cycle ----------------


async def test_exhausted_feature_is_not_merged_and_its_findings_reach_cycle_2(harness) -> None:
    repo, providers, notices = harness
    await repo.approved_outline()
    review_text = "검색 결과가 없을 때의 기준이 없습니다."
    integrated_text = "검색 기능이 로그인 흐름과 이어지지 않습니다."
    providers.script["feature_review:search"] = lambda call: {
        "summary": "검색 기준이 아직 부족합니다.", "verdict": "fail",
        "findings": [_finding("REQ-200", f"{review_text} ({call['round']}번째)")],
    }
    providers.script["integrated_review"] = lambda call: {
        "summary": "검색 보완이 더 필요합니다.", "verdict": "fail",
        "findings": [{**_finding("REQ-200", integrated_text), "level": "detail", "feature": "search"}],
    }

    first = await repo.cycle(1)

    assert first["features"]["search"]["result"] == "budget_exhausted"
    assert first["features"]["search"]["reviews"] == 5
    assert len(providers.of("feature_review", feature="search")) == 5
    assert len(providers.of("fix", feature="search")) == 4
    assert first["merged"] == ["auth"]
    assert (first["decision"], first["stop_reason"]) == ("continue", "")
    kept = first["features"]["search"]["branch"]
    assert kept == f"wt/{PROJECT}/search-c1"
    assert _git(repo.repo, "rev-parse", kept) == first["features"]["search"]["commit"]
    assert (repo.root / "Tmp" / "worktrees" / "Vaults" / "Specs" / kept).is_dir()
    assert "수정" not in (repo.project / "spec" / "features" / "search.md").read_text(encoding="utf-8")
    assert repo.mode(DRAFT_PR)["mode"] == "CYCLE"

    providers.script.clear()
    second = await repo.cycle(2)

    detail_prompt = providers.of("detail", workflow_id=second["workflow_id"])[0]["prompt"]
    assert f"{review_text} (5번째)" in detail_prompt and integrated_text in detail_prompt
    finder_prompt = providers.of("feature_issues", feature="search", workflow_id=second["workflow_id"])[0]["prompt"]
    assert f"{review_text} (5번째)" in finder_prompt
    assert second["inputs"]["carried_from"] == "C-1"
    assert {item["text"] for item in second["inputs"]["findings"]} == {f"{review_text} (5번째)", integrated_text}
    assert second["features"]["search"]["result"] == "pass"
    assert second["features"]["search"]["branch"] == f"wt/{PROJECT}/search-c2"
    assert "search" in second["merged"]
    assert (second["decision"], second["gate"]) == ("converged", {"ready": True, "failures": []})
    assert [item["cycle"] for item in repo.cycles()] == [1, 2]
    assert repo.mode(DRAFT_PR)["mode"] == "READY"
    assert any(n.status == "budget_exhausted" and n.thread == "search" for n in notices.inputs)


# --- (d): a queued adjustment is consumed and marked applied --------------------------


async def test_queued_adjustment_after_convergence_is_consumed_and_applied(harness) -> None:
    repo, providers, _ = harness
    await repo.approved_outline()
    assert (await repo.cycle(1))["decision"] == "converged"

    adjust = repo.direction("adjust", "queued", "검색에 빈 입력 처리를 넣어 주세요.", ("search 조정: 빈 입력 기준 추가",))
    mode = repo.mode(DRAFT_PR)
    assert (mode["mode"], mode["queued_adjustments"]) == ("CYCLE", [adjust])
    assert adjust in (repo.project / "STATUS.md").read_text(encoding="utf-8")

    result = await repo.cycle(2)

    prompt = providers.of("detail", workflow_id=result["workflow_id"])[0]["prompt"]
    assert f"{adjust}/D1: search 조정: 빈 입력 기준 추가" in prompt
    assert result["inputs"]["adjustments"] == [adjust]
    assert result["detail"]["changed_features"] == ["search"]
    assert list(result["features"]) == ["search"]
    assert result["decision"] == "converged"
    directions = {item["id"]: item["status"] for item in specs.parse_directions(repo.project)}
    assert directions[adjust] == "applied"
    mode = repo.mode(DRAFT_PR)
    assert (mode["mode"], mode["queued_adjustments"]) == ("READY", [])


# --- (e): an outline-level integrated finding returns to outline review --------------


async def test_outline_level_integrated_finding_stops_and_returns_to_outline_review(harness) -> None:
    repo, providers, notices = harness
    await repo.approved_outline()
    providers.script["integrated_review"] = lambda call: {
        "summary": "공유 계약을 개요에서 다시 정해야 합니다.", "verdict": "fail",
        "findings": [{**_finding("none", "두 기능의 세션 계약이 없습니다."), "level": "outline", "feature": ""}],
    }

    result = await repo.cycle(1)

    assert (result["decision"], result["stop_reason"]) == ("stop", "outline")
    mode = repo.mode(DRAFT_PR)
    assert (mode["mode"], mode["next_action"]) == ("OUTLINE_REVIEW", "outline_review")
    assert "세션 계약" in (repo.project / "STATUS.md").read_text(encoding="utf-8")
    assert notices.inputs[-1].facts["stop_reason"] == "outline"

    revision = repo.direction("outline_revise", "confirmed", "세션 계약을 정해 주세요.", ("공유 계약에 세션 추가",))
    assert repo.mode(DRAFT_PR)["next_action"] == "outline_round"
    outline = await repo.outline(2, (revision,))
    assert outline["status"] == "outlined"
    assert f"{revision}/D1" in providers.of("outline")[-1]["prompt"]
    assert repo.mode(DRAFT_PR)["mode"] == "OUTLINE_REVIEW"
    repo.direction("outline_approve", "confirmed", "이제 좋아요.")
    providers.script.clear()
    assert (await repo.cycle(2))["decision"] == "converged"


# --- Regressions found while integrating -------------------------------------------


def _blocking(requirement: str, text: str, blocking: bool = True) -> dict[str, Any]:
    return {"requirement": requirement, "text": text, "blocking": blocking}


@pytest.mark.parametrize("node", ["outline", "detail"])
async def test_writer_declaring_a_missing_file_gets_the_corrective_prompt(harness, node: str) -> None:
    repo, providers, _ = harness
    providers.script[node] = lambda call: (
        {"files": [f"{PROJECT}/spec/features/ghost.md"]} if call["turn"] == 1 else {}
    )

    if node == "outline":
        assert (await repo.outline())["status"] == "outlined"
    else:
        await repo.approved_outline()
        assert (await repo.cycle(1))["decision"] == "converged"

    assert len(providers.corrections) == 1 and "ghost.md" in providers.corrections[0]
    assert len(providers.of(node)) == 1


async def test_needs_human_without_a_blocking_question_is_corrected(harness) -> None:
    repo, providers, _ = harness
    await repo.approved_outline()
    providers.script["detail"] = lambda call: {
        "files": [], "needs_human": True,
        "questions": [_blocking("none", "세션 시간은 얼마인가요?", blocking=call["turn"] > 1)],
    }

    result = await repo.cycle(1)

    assert len(providers.corrections) == 1 and "blocking" in providers.corrections[0]
    assert (result["decision"], result["stop_reason"]) == ("stop", "question")
    assert repo.mode()["mode"] == "INTERVIEW"


async def test_answered_outline_question_reaches_the_next_outline_round(harness) -> None:
    repo, providers, _ = harness
    providers.script["outline"] = lambda call: {
        "needs_human": True, "questions": [_blocking("none", "대상 사용자는 누구인가요?")],
    }
    first = await repo.outline()
    assert first["status"] == "needs_human" and repo.mode()["mode"] == "INTERVIEW"
    questions = specs.parse_questions(repo.project)
    assert [item["status"] for item in questions] == ["open"]
    repo.answer(questions[0]["id"], "일반 사용자입니다.")
    assert repo.mode()["mode"] == "OUTLINE_REVIEW"
    providers.script.clear()

    assert (await repo.outline(2))["status"] == "outlined"

    assert "Owner answer: 일반 사용자입니다." in providers.of("outline")[-1]["prompt"]


async def test_findings_survive_a_cycle_halted_by_a_detail_question(harness) -> None:
    repo, providers, _ = harness
    await repo.approved_outline()
    text = "검색 결과 정렬 기준이 없습니다."
    providers.script["feature_review:search"] = lambda call: {
        "verdict": "fail", "findings": [_finding("REQ-200", text)],
    }
    assert (await repo.cycle(1))["decision"] == "continue"
    providers.script["detail"] = lambda call: {
        "files": [], "needs_human": True, "questions": [_blocking("REQ-200", "정렬은 최신순인가요?")],
    }
    halted = await repo.cycle(2)
    assert (halted["decision"], halted["stop_reason"]) == ("stop", "question")
    assert halted["features"] == {} and repo.mode()["mode"] == "INTERVIEW"

    repo.answer(halted["questions"][0], "최신순입니다.")
    del providers.script["detail"]
    providers.script["feature_review:search"] = lambda call: (
        {"verdict": "fail", "findings": [_finding("REQ-200", "문장 하나가 모호합니다.", "medium")]}
        if call["round"] < 2 else {}
    )
    providers.script["integrated_review"] = lambda call: {"verdict": "fail"}
    result = await repo.cycle(3, cycle_budget=5)

    prompt = providers.of("detail", workflow_id=result["workflow_id"])[0]["prompt"]
    assert text in prompt and "Owner answer: 최신순입니다." in prompt
    for node in ("feature_issues", "feature_revise", "feature_review", "fix"):
        call = providers.of(node, feature="search", workflow_id=result["workflow_id"])[0]
        assert "Owner answer: 최신순입니다." in call["prompt"], node
    assert result["inputs"]["carried_from"] == "C-1"
    assert result["features"]["search"]["result"] == "pass"
    assert result["decision"] == "continue"


async def test_first_verification_after_a_halted_first_cycle_is_not_no_progress(harness) -> None:
    repo, providers, _ = harness
    await repo.approved_outline()
    providers.script["detail"] = lambda call: {
        "files": [], "needs_human": True, "questions": [_blocking("none", "대상 사용자는 누구인가요?")],
    }
    halted = await repo.cycle(1)
    repo.answer(halted["questions"][0], "일반 사용자입니다.")
    del providers.script["detail"]
    providers.script["feature_review"] = lambda call: {
        "verdict": "fail", "findings": [_finding("none", "기준이 부족합니다.")],
    }

    result = await repo.cycle(2)

    assert (result["decision"], result["stop_reason"]) == ("continue", "")


async def test_feature_changed_by_a_halted_detail_is_verified_again(harness) -> None:
    repo, providers, _ = harness
    await repo.approved_outline()
    assert (await repo.cycle(1))["decision"] == "converged"
    repo.direction("adjust", "queued", "검색을 바꿔 주세요.", ("search 조정: 정렬 추가",))

    def change_then_ask(call: dict[str, Any]) -> dict[str, Any]:
        path = call["cwd"] / PROJECT / "spec" / "features" / "search.md"
        path.write_text(path.read_text(encoding="utf-8") + "\n정렬을 추가합니다.\n", encoding="utf-8")
        return {"files": [f"{PROJECT}/spec/features/search.md"], "needs_human": True,
                "questions": [_blocking("REQ-200", "정렬 방향은 무엇인가요?")]}

    providers.script["detail"] = change_then_ask
    halted = await repo.cycle(2)
    assert halted["detail"]["changed_features"] == ["search"] and halted["features"] == {}
    repo.answer(halted["questions"][0], "내림차순입니다.")
    # The resumed detail changes nothing; the unverified edit must still be verified.
    del providers.script["detail"]
    providers.idle.add("detail")

    result = await repo.cycle(3)

    assert result["detail"]["changed_features"] == []
    assert list(result["features"]) == ["search"]
    assert result["decision"] == "converged"


@pytest.mark.parametrize("legacy_record", [False, True])
async def test_feature_changed_by_an_interrupted_cycle_is_verified_again(harness, legacy_record) -> None:
    repo, providers, notices = harness
    approval = await repo.approved_outline()
    first = await repo.cycle(1)
    assert first["decision"] == "converged"
    assert first["final_commit"] != first["detail"]["commit"]  # verification edited both features
    assert _git(repo.wt, "diff", "--name-only", first["final_commit"], first["commit"], "--", f"{PROJECT}/spec") == ""
    if legacy_record:
        record = repo.cycles()[-1]
        del record["final_commit"]
        repo.commit_records({"cycles/C-1.md": specs.render_cycle_record(record, date=record["date"])})

    def change_search(call: dict[str, Any]) -> dict[str, Any]:
        relative = f"{PROJECT}/spec/features/search.md"
        path = call["cwd"] / relative
        path.write_text(path.read_text(encoding="utf-8") + "\n검색 결과를 정렬합니다.\n", encoding="utf-8")
        return {"files": [relative]}

    providers.script["detail"] = change_search
    notices.interrupt_after_detail = 2
    with pytest.raises(WorkflowFailureError) as failed:
        await repo.env.client.execute_workflow(
            SpecCycleWorkflow.run,
            SpecCycleInput(
                project=PROJECT, worktree=str(repo.wt), specs_repo=str(repo.repo),
                cycle=2, outline_approval=approval, features=["search"],
            ),
            id=f"{repo.task_queue}-interrupted-cycle",
            task_queue=repo.task_queue,
        )
    assert failed.value.cause.cause.message == "interrupted after Detail commit"
    notices.interrupt_after_detail = None
    repo.assert_clean()
    assert [record["cycle"] for record in repo.cycles()] == [1]
    assert "검색 결과를 정렬합니다." in (repo.project / "spec/features/search.md").read_text(encoding="utf-8")

    del providers.script["detail"]
    providers.idle.add("detail")
    repo.direction("adjust", "queued", "로그인을 검토해 주세요.", ("auth 조정: 형식 점검",))
    result = await repo.cycle(2, features=["auth"])

    assert result["detail"]["commit"] == result["base_commit"]
    assert result["detail"]["changed_features"] == ["search"]
    assert list(result["features"]) == ["search"]
    assert result["decision"] == "converged"


async def test_restricted_cycle_also_verifies_other_features_detail_changed(harness) -> None:
    repo, providers, _ = harness
    await repo.approved_outline()
    assert (await repo.cycle(1))["decision"] == "converged"
    repo.direction("adjust", "queued", "검색을 바꿔 주세요.", ("search 조정: 정렬 추가",))

    def change_both(call: dict[str, Any]) -> dict[str, Any]:
        files = []
        for fid in FEATURES:
            path = call["cwd"] / PROJECT / "spec" / "features" / f"{fid}.md"
            path.write_text(path.read_text(encoding="utf-8") + "\n정렬을 반영합니다.\n", encoding="utf-8")
            files.append(f"{PROJECT}/spec/features/{fid}.md")
        return {"files": files}

    providers.script["detail"] = change_both
    result = await repo.cycle(2, features=["search"])

    assert sorted(result["features"]) == ["auth", "search"]
    assert result["decision"] == "converged"


async def test_cycle_gate_rejects_an_approval_older_than_an_outline_revision(harness) -> None:
    repo, providers, _ = harness
    approval = await repo.approved_outline()
    revision = repo.direction("outline_revise", "confirmed", "로그인을 바꿔 주세요.", ("로그인 흐름 수정",))
    assert (await repo.outline(2, (revision,)))["status"] == "outlined"
    assert repo.mode()["mode"] == "OUTLINE_REVIEW"

    result = await repo.env.client.execute_workflow(
        SpecCycleWorkflow.run,
        SpecCycleInput(project=PROJECT, worktree=str(repo.wt), specs_repo=str(repo.repo),
                       cycle=1, outline_approval=approval),
        id=f"{repo.task_queue}-cycle-1", task_queue=repo.task_queue,
    )

    assert result["gate"]["ready"] is False
    assert any("outline_approve" in failure for failure in result["gate"]["failures"])
    assert result["decision"] != "converged"
