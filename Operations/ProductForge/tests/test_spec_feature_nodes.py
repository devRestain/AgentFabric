"""Feature-loop provider nodes: working folders, prompts, caps, review modes, copy-back commits."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from productforge import executors as ex, records
from productforge import spec_feature_graph as graph, spec_feature_nodes as nodes, spec_v2_workflows, specs
from productforge.models import SpecFeatureInput, SpecFeatureState
from productforge.spec_v2_activities import feature_reference_tree_activity
from spec_tree import TERMS, feature_doc, req_doc, rule_doc, write_spec

PROJECT = "demo"
FID = "search"
FDIR = "기능/2-검색"
FDOC = "2-검색.md"
FREQ = "REQ-200-검색-기본.md"
FREQ_201 = "REQ-201-정렬.md"
FRULE = "기준/기준-2-01-한도.md"
HEAD_SUMMARY = "작업을 마쳤습니다."

FEATURE_SKELETON = req_doc("REQ-200", "검색 기본", "검색은 결과 목록을 돌려준다.\n", ground="개요 2장")
FEATURE_DETAILED = req_doc(
    "REQ-200",
    "검색 기본",
    "- AC-200-1: 결과를 돌려준다.\n  - Verify: `true`\n\n- [한도](기준/기준-2-01-한도.md)\n",
    ground="개요 2장",
)
FEATURE_GAP = FEATURE_DETAILED.replace("  - Verify: `true`\n", "")
OUTLINE_DOC = (
    "---\ntags: [구조/계약]\n---\n"
    "# 데모\n\n"
    "비공개 개요.\n\n"
    "예를 들어 사용자가 제목을 적으면 결과를 보여 줍니다.\n\n"
    "## 한눈에 보기\n\n"
    "```mermaid\nflowchart LR\n  A[인증] --> B[검색]\n```\n\n"
    "## 기능\n\n"
    "| 기능 | 하는 일 | 위치 |\n"
    "| --- | --- | --- |\n"
    "| [1. 인증](기능/1-인증/1-인증.md) | 인증을 맡습니다. | 1장 |\n"
    "| [2. 검색](기능/2-검색/2-검색.md) | 검색을 맡습니다. | 2장 |\n\n"
    "## 1. 인증\n\n"
    "기능 1이 사용자를 확인합니다.\n\n"
    "## 2. 검색\n\n"
    "기능 2가 문서를 찾습니다.\n\n"
    "## 이번 버전의 범위\n\n"
    "| 이번에 만듭니다 | 하지 않습니다 |\n"
    "| --- | --- |\n"
    "| 인증과 검색 | 기타 |\n\n"
    "## 더 읽을거리\n\n"
    "- [용어](용어.md): 말 뜻.\n"
)
DOCS = {
    "개요.md": OUTLINE_DOC,
    "용어.md": TERMS,
    "기능/1-인증/1-인증.md": feature_doc(
        1, "인증", fid="auth", band=(100, 199), summary="인증 비밀 개요.",
        req_links=[("REQ-100: 인증", "REQ-100-인증.md")],
    ),
    "기능/1-인증/REQ-100-인증.md": req_doc("REQ-100", "인증", "인증 비밀 본문.\n- AC-100-1: 인증한다.\n  - Verify: `true`\n", ground="개요 1장"),
    f"{FDIR}/{FDOC}": feature_doc(
        2, "검색", fid="search", band=(200, 299), summary="검색 개요.",
        req_links=[("REQ-200: 검색 기본", FREQ)],
        rule_links=[("기준-2-01: 한도", FRULE)],
    ),
    f"{FDIR}/{FREQ}": FEATURE_DETAILED,
    f"{FDIR}/{FRULE}": rule_doc("기준-2-01", "한도", "최대 20개."),
}
TREE = {name.removeprefix(f"{FDIR}/"): text for name, text in DOCS.items() if name.startswith(f"{FDIR}/")}


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


def make_repo(tmp_path: Path, *, search_text: str = FEATURE_DETAILED, extra_docs: dict[str, str] | None = None) -> Path:
    repo = tmp_path / "specs"
    repo.mkdir(parents=True)
    git(repo, "init", "-b", "wt-demo")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "t@example.invalid")
    project = repo / PROJECT
    docs = {**DOCS, f"{FDIR}/{FREQ}": search_text, **(extra_docs or {})}
    write_spec(project, docs)
    records.write_story(project, "결정-000", "처음 요청", status="유효", situation="비공개 요약")
    records.write_story(project, "결정-001", "로컬 저장", status="유효", situation="저장 위치", question="저장 위치는 어디인가?",
                        words=["로컬 저장소만 쓴다"], decision="로컬", features=[2])
    records.write_story(project, "결정-002", "빈 검색어는 빈 목록을 돌려준다", status="반영-기다림",
                        situation="검색의 빈 입력을 정했다.", words=["빈 검색어는 빈 목록을 돌려주세요."],
                        tasks="- 1: 빈 검색어 입력 시 빈 목록을 돌려준다.\n- 2: 결과는 최대 20개다.", features=[2])
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "init")
    if search_text == FEATURE_DETAILED and not extra_docs:
        assert specs.outline_check(project) == []
    return repo


def make_state(repo: Path, **changes: Any) -> SpecFeatureState:
    base = git(repo, "rev-parse", "HEAD")
    state: dict[str, Any] = {
        "workflow_id": "wf-f-search",
        "project": PROJECT,
        "feature": FID,
        "cycle": 1,
        "worktree": str(repo),
        "branch": "wt-demo",
        "base_commit": base,
        "review_budget": 5,
        "issue_cap": 10,
        "reviews": 0,
        "status": "running",
        "commit": base,
        "run_detail": False,
        "detail_reasons": [],
        "first_detail": False,
        "adjustments": [],
        "decisions": [],
        "review_baseline": "",
        "outline_approval": "승인-1",
        "source": {},
        "evidence": [],
        "workspace": "",
        "discard_edit": False,
        "diff_base": "",
        "reviewed_commit": "",
        "verified_commit": "",
        "review_modes": [],
        "detail_ran": False,
        "detail_summary": "",
        "findings_status": [],
        "outline_proposals": [],
        "adjustment_status": {},
        "adjustment_reasons": {},
        "sources": [],
        "evidence_requests": [],
        "issues": [],
        "addressed": [],
        "findings": [],
        "carried_findings": [],
        "verdict": "",
        "needs_human": False,
        "questions": [],
        "summary": "",
        "results_dir": "",
        "node_log": [],
    }
    state.update(changes)
    return state  # type: ignore[return-value]


@pytest.fixture
def launches(fake_hc_cls: type[Any], monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Record each pane launch with the folder tree as it is at launch time."""
    seen: list[dict[str, Any]] = []
    real = fake_hc_cls.run_bg

    async def run_bg(self, name, cwd, command):
        seen.append({"name": name, "cwd": Path(cwd), "command": list(command),
                     "tree": sorted(p.relative_to(cwd).as_posix() for p in Path(cwd).rglob("*"))})
        return await real(self, name, cwd, command)

    monkeypatch.setattr(fake_hc_cls, "run_bg", run_bg)
    return seen


def detail_result(**extra: Any) -> dict[str, Any]:
    return {"summary": HEAD_SUMMARY, "needs_human": False, "questions": [], "outline_proposals": [], **extra}


def writer(root: Path, state: SpecFeatureState, node: str, round_num: int, result: dict[str, Any], new_text: str | None):
    ws = nodes.node_workspace(state["workflow_id"], node, round_num, root=root)

    def on_send(hc: Any, pane: str, text: str) -> None:
        if new_text is not None:
            (ws.work_dir / FREQ).write_text(new_text, encoding="utf-8")
        ws.result_path.write_text(json.dumps(result), encoding="utf-8")

    return on_send


def prompt_of(root: Path, state: SpecFeatureState, node: str, round_num: int) -> str:
    run = root / "States" / "Operations" / "productforge" / "runs" / state["workflow_id"]
    return (run / "prompts" / f"{node}_r{round_num}.md").read_text(encoding="utf-8")


def test_a_writer_is_told_that_its_text_may_already_carry_out_the_items() -> None:
    assert nodes._started_from({}) == ""
    told = nodes._started_from({"started_from": "abc123"})
    assert "abc123" in told and "check it against each item" in told and "not accepted" in told


# --- pure rules ----------------------------------------------------------------------------


def issue(n: int, severity: str, status: str = "open") -> dict[str, Any]:
    return {"id": f"ISS-{n}", "severity": severity, "requirement": "REQ-200", "text": "x", "status": status}


def test_issue_cap_never_drops_a_high_and_fills_with_mediums_only() -> None:
    issues = [issue(1, "low"), issue(2, "medium"), issue(3, "high"), issue(4, "medium"), issue(5, "high"), issue(6, "medium")]
    kept, dropped = nodes.apply_issue_cap(issues, 3)
    assert [i["id"] for i in kept] == ["ISS-3", "ISS-5", "ISS-2"]
    assert dropped == {"low": 1, "medium": 2}
    many_high = [issue(n, "high") for n in range(1, 8)] + [issue(9, "medium")]
    kept, dropped = nodes.apply_issue_cap(many_high, 5)
    assert len(kept) == 7 and all(i["severity"] == "high" for i in kept)
    assert dropped == {"low": 0, "medium": 1}
    kept, _ = nodes.apply_issue_cap([issue(1, "medium")], 0)
    assert len(kept) == 1
    assert nodes.apply_issue_cap([issue(1, "low")], 10) == ([], {"low": 1, "medium": 0})


def test_adjustment_status_aggregates_per_direction_and_missing_reports_are_not_applied() -> None:
    directives = {"결정-002": ["결정-002/D1", "결정-002/D2"], "결정-004": ["결정-004/D1"]}
    reported = [
        {"directive": "결정-002/D1", "status": "applied", "reason": "반영"},
        {"directive": "결정-002/D2", "status": "not_needed", "reason": "해당 없음"},
        {"directive": "결정-004/D1", "status": "not_needed", "reason": "이미 있음"},
    ]
    statuses, entries = nodes.aggregate_adjustments(directives, reported)
    assert statuses == {"결정-002": "applied", "결정-004": "not_needed"}
    assert [e["reason"] for e in entries] == ["반영", "해당 없음", "이미 있음"]
    statuses, entries = nodes.aggregate_adjustments(directives, reported[:1])
    assert statuses == {"결정-002": "not_applied", "결정-004": "not_applied"}
    assert entries[1]["status"] == "not_applied" and entries[1]["reason"]
    mixed = [{"directive": "결정-002/D1", "status": "not_applied", "reason": "충돌"}, *reported[1:]]
    assert nodes.aggregate_adjustments(directives, mixed)[0]["결정-002"] == "not_applied"


# --- workspace + detail --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_first_detail_runs_in_its_own_working_folder(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path, search_text=FEATURE_SKELETON)
    root = tmp_path / "root"
    state = make_state(repo, run_detail=True, first_detail=True, detail_reasons=["첫 상세 작성"],
                       adjustments=["결정-002"], decisions=["결정-001"])
    hc = fake_hc_cls(boot_status={"app": "claude-code", "state": "idle"},
                     on_send=writer(root, state, "detail", 1, detail_result(
                         adjustments=[{"directive": "결정-002/D1", "status": "applied", "reason": "AC에 반영"},
                                      {"directive": "결정-002/D2", "status": "not_needed", "reason": "이 기능 범위가 아님"}],
                         findings_status=[], outline_proposals=["공유 용어 추가"]), FEATURE_DETAILED))
    out = await nodes.run_feature_detail(state, hc=hc, root=root)

    ws = nodes.node_workspace(state["workflow_id"], "detail", 1, root=root)
    assert ws.root.parent.name == "workspace"
    assert launches[0]["cwd"] == ws.root and hc.launched[0][1] == ws.root
    assert launches[0]["command"] == list(ex.resolve("spec_draft_full", terms=(await nodes.load_context(state, root=root)).terms).argv) and launches[0]["command"][0] == "claude"

    tree = launches[0]["tree"]
    assert f"work/{FREQ}" in tree and f"work/{FDOC}" in tree and "ctx/outline.md" in tree
    assert "ctx/용어.md" not in tree
    assert "ctx/feature.json" in tree and "ctx/directions.md" in tree and "ctx/decisions.md" in tree
    assert "source" not in tree
    everything = "\n".join(
        p.read_text(encoding="utf-8") for p in ws.root.rglob("*") if p.is_file() and p.suffix in {".md", ".json"} and "result" not in p.parts
    )
    assert "인증 비밀" not in everything
    assert "비공개 요약" not in everything
    assert not any(".git" in part for p in ws.root.rglob("*") for part in p.parts)
    outline = ws.root / "ctx/outline.md"
    assert "# 데모" in outline.read_text() and "REQ-200: 검색 기본" in outline.read_text()
    assert outline.stat().st_mode & 0o777 == 0o444

    prompt = prompt_of(root, state, "detail", 1)
    assert nodes.IMPROVEMENT_OPENING not in prompt and "first Detail" in prompt
    assert "결정-002/D1: 빈 검색어 입력 시 빈 목록을 돌려준다." in prompt and "결정-001" in prompt
    assert "로컬 저장소만 쓴다" in prompt and "Target source" not in prompt
    assert "인증 비밀" not in prompt and "비공개 요약" not in prompt
    assert str(repo) not in prompt

    assert out["workspace"] == str(ws.root) and out["detail_ran"] is True
    assert out["adjustment_status"] == {"결정-002": "applied"}
    assert out["adjustment_reasons"]["결정-002/D2"] == "이 기능 범위가 아님"
    assert out["outline_proposals"] == ["공유 용어 추가"] and out["needs_human"] is False


@pytest.mark.asyncio
async def test_improvement_detail_prompt_lists_reasons_findings_adrs_and_secondary_work(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path, search_text=FEATURE_GAP)
    root = tmp_path / "root"
    carried = [
        {"feature": "search", "severity": "high", "requirement": "REQ-200", "text": "빈 검색어 처리 누락", "level": "detail"},
        {"feature": "auth", "severity": "high", "requirement": "REQ-100", "text": "다른 기능 지적"},
        {"feature": "", "severity": "medium", "requirement": "none", "text": "기능 없는 지적"},
    ]
    state = make_state(repo, run_detail=True, detail_reasons=["이전 지적 반영", "결정-001 반영", "AC/Verify 보완"],
                       carried_findings=carried, decisions=["결정-001"])
    hc = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"},
                     on_send=writer(root, state, "detail", 1, detail_result(
                         findings_status=[{"requirement": "REQ-200", "status": "applied", "note": "반영함"}]), FEATURE_DETAILED))
    out = await nodes.run_feature_detail(state, hc=hc, root=root)
    prompt = prompt_of(root, state, "detail", 1)
    assert prompt.count(nodes.IMPROVEMENT_OPENING) == 1
    assert "- 이전 지적 반영" in prompt and "- 결정-001 반영" in prompt
    assert "빈 검색어 처리 누락" in prompt and "기능 없는 지적" in prompt and "다른 기능 지적" not in prompt
    assert "결정-001: 로컬 저장" in prompt
    assert "Secondary work: AC/Verify gaps" in prompt
    assert "Do NOT re-inspect" in prompt
    assert out["findings_status"] == [
        {"feature": "search", "requirement": "REQ-200", "status": "applied", "note": "반영함"}
    ]
    assert out["adjustment_status"] == {}
    findings = json.loads((nodes.node_workspace(state["workflow_id"], "detail", 1, root=root).root / "ctx" / "findings.json").read_text(encoding="utf-8"))
    assert [f["text"] for f in findings] == ["빈 검색어 처리 누락", "기능 없는 지적"]


@pytest.mark.asyncio
async def test_source_section_and_evidence_only_when_source_is_pinned(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    src = tmp_path / "target"
    src.mkdir()
    git(src, "init", "-b", "main")
    git(src, "config", "user.name", "T")
    git(src, "config", "user.email", "t@example.invalid")
    (src / "src").mkdir()
    (src / "src" / "a.py").write_text("print('a')\n", encoding="utf-8")
    (src / "src" / "b.py").write_text("print('b')\n", encoding="utf-8")
    (src / "other.txt").write_text("x\n", encoding="utf-8")
    git(src, "add", "-A")
    git(src, "commit", "-m", "s")
    source = {"repo": str(src), "commit": git(src, "rev-parse", "HEAD"), "paths": ["src"]}
    repo = make_repo(tmp_path)
    root = tmp_path / "root"
    state = make_state(repo, source=source, evidence=["src/a.py"])
    review_issue_result = {
        "summary": HEAD_SUMMARY, "issues": [], "needs_human": False, "questions": [],
        "sources": ["src/a.py", "src/b.py"], "evidence_requests": ["src/b.py"],
    }
    hc = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"},
                     on_send=writer(root, state, "find_fix", 1, review_issue_result, None))
    out = await nodes.run_feature_find_fix(state, hc=hc, root=root)
    ws = nodes.node_workspace(state["workflow_id"], "find_fix", 1, root=root)
    assert (ws.root / "source" / "src" / "a.py").read_text(encoding="utf-8") == "print('a')\n"
    assert not (ws.root / "source" / "src" / "b.py").exists()
    prompt = prompt_of(root, state, "find_fix", 1)
    assert "## Target source (pinned)" in prompt and "- `src/a.py`" in prompt and source["commit"][:12] in prompt
    assert str(src) not in prompt
    assert out["sources"] == ["src/a.py"] and out["evidence_requests"] == ["src/b.py"]

    (ws.root / "source/src/a.py").unlink()
    with pytest.raises(ValueError, match="admitted file set"):
        await nodes.run_feature_find_fix(state, hc=hc, root=root)

    missing = make_state(repo, workflow_id="wf-missing-source", source=source, evidence=["src/missing.py"])
    with pytest.raises(ValueError, match="admitted file set"):
        await nodes.run_feature_find_fix(missing, hc=hc, root=root)

    plain = make_state(repo, workflow_id="wf-plain")
    hc = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"},
                     on_send=writer(root, plain, "find_fix", 1, {**review_issue_result, "sources": [], "evidence_requests": []}, None))
    await nodes.run_feature_find_fix(plain, hc=hc, root=root)
    assert "Target source" not in prompt_of(root, plain, "find_fix", 1)
    assert not (nodes.node_workspace("wf-plain", "find_fix", 1, root=root).root / "source").exists()


# --- find_fix ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_find_fix_enforces_the_issue_cap_in_code_and_flags_edits_without_issues(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path)
    root = tmp_path / "root"
    reported = [issue(n, "high" if n % 5 == 0 else "medium") for n in range(1, 16)] + [issue(99, "low")]
    state = make_state(repo, issue_cap=4)
    result = {"summary": HEAD_SUMMARY, "issues": reported, "needs_human": False, "questions": []}
    hc = fake_hc_cls(boot_status={"app": "pi", "state": "idle"},
                     on_send=writer(root, state, "find_fix", 1, result, FEATURE_DETAILED + "\n보완\n"))
    out = await nodes.run_feature_find_fix(state, hc=hc, root=root)
    assert launches[0]["command"][0] == "pi"
    assert [i["id"] for i in out["issues"]] == ["ISS-5", "ISS-10", "ISS-15", "ISS-1"]
    assert out["discard_edit"] is False
    entry = out["node_log"][-1]
    assert entry["reported"] == 16 and entry["dropped"] == {"low": 1, "medium": 11}
    prompt = prompt_of(root, state, "find_fix", 1)
    assert "up to 4 issues" in prompt and "an edit without a reported issue is\n  discarded" in prompt

    clean = make_state(repo, workflow_id="wf-clean")
    hc = fake_hc_cls(boot_status={"app": "pi", "state": "idle"},
                     on_send=writer(root, clean, "find_fix", 1, {**result, "issues": [issue(1, "low")]}, None))
    out = await nodes.run_feature_find_fix(clean, hc=hc, root=root)
    assert out["issues"] == [] and out["discard_edit"] is True


# --- review modes --------------------------------------------------------------------------


def review_result(verdict: str = "pass", findings: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"summary": HEAD_SUMMARY, "verdict": verdict, "findings": findings or [], "needs_human": False, "questions": []}


@pytest.mark.asyncio
async def test_feature_review_launch_uses_the_admitted_executor(tmp_path, fake_hc_cls):
    repo = make_repo(tmp_path)
    root = tmp_path / "root"
    op = root / "Operations/ProductForge"
    for name in ("config", "souls", "worker-skills"):
        shutil.copytree(ex.operation_root() / name, op / name)
    (op / ex.BINDINGS_FILE).unlink()
    state = make_state(repo)
    state["role_bindings"] = {"spec_issue_review": ["claude:sonnet-5.6:xhigh", "claude:sonnet-5.6:high"]}
    hc = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                     on_send=writer(root, state, "feature_review", 1, review_result(), None))
    out = await nodes.run_feature_review(state, hc=hc, root=root)
    assert out["verdict"] == "pass"
    assert hc.prepared[0].executor == "claude:sonnet-5.6:xhigh"


@pytest.mark.asyncio
async def test_review_is_full_without_a_baseline_and_diff_with_one_with_exact_reviewed_head(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path, search_text=FEATURE_GAP)
    root = tmp_path / "root"
    baseline = git(repo, "rev-parse", "HEAD")
    (repo / PROJECT / "spec" / FDIR / FREQ).write_text(FEATURE_DETAILED, encoding="utf-8")
    git(repo, "commit", "-am", "edit")
    head = git(repo, "rev-parse", "HEAD")

    state = make_state(repo, base_commit=baseline, issues=[issue(1, "medium", "fixed")])
    hc = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                     on_send=writer(root, state, "feature_review", 1, review_result(), None))
    out = await nodes.run_feature_review(state, hc=hc, root=root)
    assert out["review_modes"] == ["full"] and out["reviewed_commit"] == head
    assert out["verified_commit"] == head and out["diff_base"] == head and out["reviews"] == 1
    ws = nodes.node_workspace(state["workflow_id"], "feature_review", 1, root=root)
    assert "ctx/review.diff" not in launches[-1]["tree"]
    assert (ws.work_dir / FREQ).read_text(encoding="utf-8") == FEATURE_DETAILED
    assert "Review mode: FULL FILE" in prompt_of(root, state, "feature_review", 1)

    state2 = make_state(repo, workflow_id="wf-diff", base_commit=baseline, diff_base=baseline,
                        issues=[issue(1, "medium", "fixed")])
    hc = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                     on_send=writer(root, state2, "feature_review", 1, review_result("fail", [
                         {"severity": "medium", "requirement": "REQ-200", "text": "기준 부족", "kind": "regression"}]), None))
    out2 = await nodes.run_feature_review(state2, hc=hc, root=root)
    assert out2["review_modes"] == ["diff"] and out2["diff_base"] == baseline
    assert out2["verdict"] == "fail" and out2["verified_commit"] == ""
    ws2 = nodes.node_workspace("wf-diff", "feature_review", 1, root=root)
    diff = (ws2.root / "ctx" / "review.diff").read_text(encoding="utf-8")
    assert "+- AC-200-1: 결과를 돌려준다." not in diff and "+  - Verify: `true`" in diff
    assert f"work/{FREQ}" in diff and PROJECT + "/spec" not in diff
    prompt = prompt_of(root, state2, "feature_review", 1)
    assert "Review mode: DIFF" in prompt and "preexisting_high" in prompt and "+1 -0 lines" in prompt

    state3 = make_state(repo, workflow_id="wf-bad", diff_base="0" * 40)
    hc = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                     on_send=writer(root, state3, "feature_review", 1, review_result(), None))
    assert (await nodes.run_feature_review(state3, hc=hc, root=root))["review_modes"] == ["full"]


@pytest.mark.asyncio
async def test_later_reviews_keep_diffing_against_the_commit_the_full_review_examined(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path)
    root = tmp_path / "root"
    full_head = git(repo, "rev-parse", "HEAD")
    (repo / PROJECT / "spec" / FDIR / FREQ).write_text(FEATURE_DETAILED + "\n수정 1\n", encoding="utf-8")
    git(repo, "commit", "-am", "fix1")
    findings = [{"severity": "medium", "requirement": "REQ-200", "text": "열린 지적"}]
    state = make_state(repo, reviews=1, diff_base=full_head, findings=findings, review_modes=["full"])
    hc = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                     on_send=writer(root, state, "feature_review", 2, review_result(), None))
    out = await nodes.run_feature_review(state, hc=hc, root=root)
    assert out["reviews"] == 2 and out["review_modes"] == ["full", "diff"] and out["diff_base"] == full_head
    prompt = prompt_of(root, state, "feature_review", 2)
    assert "열린 지적" in prompt and "Open findings of your previous review" in prompt and "Review 2/5" in prompt
    again = await nodes.run_feature_review(state, hc=hc, root=root)
    assert again["reviews"] == 2


@pytest.mark.asyncio
async def test_fix_gets_only_the_open_reviewer_findings(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path)
    root = tmp_path / "root"
    findings = [{"severity": "high", "requirement": "REQ-200", "text": "소넷 지적", "replacement": "교체 문구"}]
    state = make_state(repo, reviews=2, findings=findings, issues=[issue(7, "high")], carried_findings=[{"text": "과거"}])
    hc = fake_hc_cls(boot_status={"app": "pi", "state": "idle"},
                     on_send=writer(root, state, "fix", 2, {"summary": HEAD_SUMMARY, "addressed": ["REQ-200"],
                                                           "needs_human": False, "questions": []}, FEATURE_DETAILED + "\n고침\n"))
    out = await nodes.run_feature_fix(state, hc=hc, root=root)
    prompt = prompt_of(root, state, "fix", 2)
    assert "소넷 지적" in prompt and "교체 문구" in prompt and "ISS-7" not in prompt and "과거" not in prompt
    assert "Do not\nlook for new issues" in prompt
    assert out["addressed"] == ["REQ-200"]
    assert nodes.node_workspace(state["workflow_id"], "fix", 2, root=root).pane in hc.panes or hc.removed


@pytest.mark.asyncio
async def test_rebuild_keeps_a_valid_result_and_replaces_stale_edits(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path)
    root = tmp_path / "root"
    state = make_state(repo)
    ws = nodes.node_workspace(state["workflow_id"], "find_fix", 1, root=root)
    result = {"summary": HEAD_SUMMARY, "issues": [], "needs_human": False, "questions": []}
    hc = fake_hc_cls(boot_status={"app": "pi", "state": "idle"})
    ws.work_dir.mkdir(parents=True)
    (ws.work_dir / FREQ).write_text("미완성 편집", encoding="utf-8")
    (ws.work_dir / "stray.txt").write_text("x", encoding="utf-8")
    ws.result_path.parent.mkdir()
    hc._on_send = writer(root, state, "find_fix", 1, result, None)
    await nodes.run_feature_find_fix(state, hc=hc, root=root)
    assert (ws.work_dir / FREQ).read_text(encoding="utf-8") == FEATURE_DETAILED
    assert not (ws.work_dir / "stray.txt").exists()
    launched = len(hc.launched)
    (ws.work_dir / FREQ).write_text("작성된 편집", encoding="utf-8")
    ws.result_path.write_text(json.dumps(result), encoding="utf-8")
    await nodes.run_feature_find_fix(state, hc=hc, root=root)
    assert len(hc.launched) == launched and (ws.work_dir / FREQ).read_text(encoding="utf-8") == "작성된 편집"


# --- copy-back and commit ------------------------------------------------------------------


def tree_workspace(tmp_path: Path, files: dict[str, str]) -> Path:
    ws = tmp_path / "ws"
    (ws / "work" / "기준").mkdir(parents=True)
    for name, text in files.items():
        target = ws / "work" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return ws


def workspace_with(tmp_path: Path, requirements: str, *, extra: dict[str, str] | None = None) -> Path:
    return tree_workspace(tmp_path, {**TREE, FREQ: requirements, **(extra or {})})


async def commit(repo: Path, ws: Path, **kw: Any) -> dict[str, Any]:
    return await nodes.commit_feature_spec_changes(
        repo, PROJECT, FID, node=kw.pop("node", "find_fix"), cycle=kw.pop("cycle", 2), workspace=ws, **kw
    )


@pytest.mark.asyncio
async def test_copy_back_commits_exactly_the_feature_file_with_the_node_message(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    ws = workspace_with(tmp_path, FEATURE_DETAILED + "\n수정\n")
    res = await commit(repo, ws, node="fix", round_num=3)
    assert res["committed"] and res["changed"] and not res["scope_violation"]
    assert git(repo, "log", "-1", "--format=%s") == "spec(demo): fix search c2 r3"
    assert git(repo, "-c", "core.quotePath=false", "diff", "--name-only", "HEAD~1", "HEAD") == f"{PROJECT}/spec/{FDIR}/{FREQ}"
    assert res["commit"] == git(repo, "rev-parse", "HEAD")
    again = await commit(repo, ws, node="find_fix")
    assert not again["committed"] and again["commit"] == res["commit"]
    ws2 = workspace_with(tmp_path / "w2", FEATURE_DETAILED + "\n수정\n\n또\n")
    await commit(repo, ws2, node="detail")
    assert git(repo, "log", "-1", "--format=%s") == "spec(demo): detail search c2"


@pytest.mark.asyncio
async def test_feature_candidate_is_checked_before_commit_with_cycle_terms(tmp_path):
    repo = make_repo(tmp_path)
    base = git(repo, "rev-parse", "HEAD")
    terms = repo / PROJECT / "spec/용어.md"
    terms.write_text(terms.read_text().replace("피처", "다른말"))
    git(repo, "add", "--", str(terms))
    git(repo, "commit", "-m", "shared terms change")
    pin = git(repo, "rev-parse", "HEAD")
    ws = workspace_with(tmp_path, FEATURE_DETAILED + "\n피처를 씁니다.\n")
    rejected = await commit(repo, ws, terms_commit=base)
    assert not rejected["committed"] and "피처" in rejected["violation_detail"]
    assert git(repo, "rev-parse", "HEAD") == pin and (ws / "work" / FREQ).exists()
    assert (await commit(repo, ws, terms_commit=pin))["committed"]


@pytest.mark.asyncio
async def test_targeted_req_staging_stages_only_targeted_req_and_preserves_unstaged_files(
    tmp_path: Path, fake_hc_cls: type[Any]
) -> None:
    extra = {
        f"{FDIR}/{FDOC}": feature_doc(
            2, "검색", fid="search", band=(200, 299), summary="검색 개요.",
            req_links=[("REQ-200: 검색 기본", FREQ), ("REQ-201: 정렬", FREQ_201)],
            rule_links=[("기준-2-01: 한도", FRULE), ("기준-2-02: 정렬 기준", "기준/기준-2-02-정렬-기준.md")],
        ),
        f"{FDIR}/{FREQ_201}": req_doc(
            "REQ-201", "정렬",
            "- AC-201-1: [정렬 기준](기준/기준-2-02-정렬-기준.md)대로 정렬한다.\n  - Verify: `true`\n",
            ground="개요 2장",
        ),
        f"{FDIR}/기준/기준-2-02-정렬-기준.md": rule_doc("기준-2-02", "정렬 기준", "최신순으로 정렬한다."),
    }
    repo = make_repo(tmp_path, extra_docs=extra)
    root = tmp_path / "root"
    findings = [{"severity": "high", "requirement": "REQ-200", "text": "REQ-200만 고치세요."}]
    state = make_state(repo, reviews=1, findings=findings)
    ws = nodes.node_workspace(state["workflow_id"], "fix", 1, root=root)
    hc = fake_hc_cls(
        boot_status={"app": "pi", "state": "idle"},
        on_send=writer(
            root, state, "fix", 1,
            {"summary": HEAD_SUMMARY, "addressed": ["REQ-200"], "needs_human": False, "questions": []},
            FEATURE_DETAILED + "\n대상 REQ만 수정.\n",
        ),
    )
    await nodes.run_feature_fix(state, hc=hc, root=root)
    # Only REQ-200, 2-검색.md, and linked 기준-2-01 were staged in work/ (NOT REQ-201 or 기준-2-02).
    assert sorted(read_tree(ws.work_dir)) == sorted([FDOC, FREQ, FRULE])
    assert nodes._staging_manifest_path(ws.root).is_file()

    # Committing preserves unstaged REQ-201 and 기준-2-02 intact in the repository!
    committed = await commit(repo, ws.root, node="fix", round_num=1)
    assert committed["committed"] and not committed["scope_violation"]
    repo_files = read_tree(repo / PROJECT / "spec" / FDIR)
    assert set(repo_files) == {FDOC, FREQ, FREQ_201, FRULE, "기준/기준-2-02-정렬-기준.md"}
    assert "대상 REQ만 수정." in repo_files[FREQ]
    assert "최신순으로 정렬한다." in repo_files["기준/기준-2-02-정렬-기준.md"]


@pytest.mark.asyncio
async def test_discard_checks_scope_but_copies_nothing(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    head = git(repo, "rev-parse", "HEAD")
    res = await commit(repo, workspace_with(tmp_path, FEATURE_DETAILED + "\n무단 편집\n"), discard=True)
    assert res["discarded"] and not res["committed"] and git(repo, "rev-parse", "HEAD") == head
    assert git(repo, "status", "--porcelain") == ""
    bad = await commit(repo, workspace_with(tmp_path / "x", FEATURE_DETAILED, extra={"o.md": "x"}), discard=True)
    assert bad["scope_violation"]


@pytest.mark.asyncio
async def test_copy_back_refuses_a_dirty_feature_worktree_and_recovers_from_a_crashed_copy(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    (repo / PROJECT / "결정/결정-000-처음-요청.md").write_text("바뀜", encoding="utf-8")
    with pytest.raises(RuntimeError, match="unexpected changes"):
        await commit(repo, workspace_with(tmp_path, FEATURE_DETAILED + "\n수정\n"))
    git(repo, "checkout", "--", f"{PROJECT}/결정/결정-000-처음-요청.md")
    (repo / PROJECT / "spec" / FDIR / FREQ).write_text(FEATURE_DETAILED + "\n수정\n", encoding="utf-8")
    res = await commit(repo, workspace_with(tmp_path / "w", FEATURE_DETAILED + "\n수정\n"))
    assert res["committed"] and git(repo, "status", "--porcelain") == ""


@pytest.mark.asyncio
async def test_verified_commit_is_the_exact_head_that_the_passing_review_examined(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path)
    root = tmp_path / "root"
    res = await commit(repo, workspace_with(tmp_path, FEATURE_DETAILED + "\n수정\n"))
    state = make_state(repo, commit=res["commit"])
    hc = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                     on_send=writer(root, state, "feature_review", 1, review_result(), None))
    out = await nodes.run_feature_review(state, hc=hc, root=root)
    assert out["verified_commit"] == out["reviewed_commit"] == git(repo, "rev-parse", "HEAD") == res["commit"]


@pytest.mark.asyncio
async def test_review_tampering_with_the_read_only_workspace_is_a_scope_violation(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path)
    root = tmp_path / "root"
    state = make_state(repo)
    ws = nodes.node_workspace(state["workflow_id"], "feature_review", 1, root=root)

    def on_send(hc: Any, pane: str, text: str) -> None:
        (ws.work_dir / FREQ).write_text("자체 수정", encoding="utf-8")
        ws.result_path.write_text(json.dumps(review_result()), encoding="utf-8")

    out = await nodes.run_feature_review(state, hc=fake_hc_cls(boot_status={"app": "claude", "state": "idle"}, on_send=on_send), root=root)
    assert out["status"] == "scope_violation" and out["verdict"] == "fail" and out["verified_commit"] == ""


# --- combined fixes: review pinned to its SHA, ADR text in the node context -----------------


@pytest.mark.asyncio
async def test_retried_review_adopts_a_result_only_for_the_same_head_and_inputs(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path)
    root = tmp_path / "root"
    old_head = git(repo, "rev-parse", "HEAD")
    state = make_state(repo, issues=[issue(1, "medium", "fixed")])
    first = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                        on_send=writer(root, state, "feature_review", 1, review_result(), None))
    out = await nodes.run_feature_review(state, hc=first, root=root)
    assert out["verified_commit"] == old_head and len(first.launched) == 1
    ws = nodes.node_workspace(state["workflow_id"], "feature_review", 1, root=root)
    pin = json.loads(nodes.review_pin_path(ws).read_text(encoding="utf-8"))
    assert pin["head"] == old_head and pin["digest"].startswith("sha256:")
    assert not nodes.review_pin_path(ws).is_relative_to(ws.root)

    same = fake_hc_cls(boot_status={"app": "claude", "state": "idle"})
    assert (await nodes.run_feature_review(state, hc=same, root=root))["verified_commit"] == old_head
    assert same.launched == [] and same.sent == []

    git(repo, "commit", "--allow-empty", "-m", "drift")
    new_head = git(repo, "rev-parse", "HEAD")
    assert new_head != old_head
    retry = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                        on_send=writer(root, state, "feature_review", 1, review_result("fail", [
                            {"severity": "medium", "requirement": "REQ-200", "text": "새 검토 지적"}]), None))
    out = await nodes.run_feature_review(state, hc=retry, root=root)
    assert len(retry.launched) == 1
    assert out["verdict"] == "fail" and out["verified_commit"] == "" and out["reviewed_commit"] == new_head
    assert json.loads(nodes.review_pin_path(ws).read_text(encoding="utf-8"))["head"] == new_head

    state_b = make_state(repo, workflow_id="wf-pin-b", issues=[issue(1, "medium", "fixed")])
    ok = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                     on_send=writer(root, state_b, "feature_review", 1, review_result(), None))
    assert (await nodes.run_feature_review(state_b, hc=ok, root=root))["verified_commit"] == new_head


@pytest.mark.asyncio
async def test_changed_review_inputs_or_a_missing_pin_discard_the_old_result_and_live_pane(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path)
    root = tmp_path / "root"
    state = make_state(repo, issues=[issue(1, "medium", "fixed")])
    first = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                        on_send=writer(root, state, "feature_review", 1, review_result(), None))
    await nodes.run_feature_review(state, hc=first, root=root)
    ws = nodes.node_workspace(state["workflow_id"], "feature_review", 1, root=root)

    changed = {**state, "issues": [issue(2, "high", "open")]}
    again = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                        on_send=writer(root, state, "feature_review", 1, review_result(), None))
    await nodes.run_feature_review(changed, hc=again, root=root)  # type: ignore[arg-type]
    assert len(again.launched) == 1

    nodes.review_pin_path(ws).unlink()
    assert ws.result_path.is_file()
    unpinned = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                           on_send=writer(root, state, "feature_review", 1, review_result(), None))
    await nodes.run_feature_review(changed, hc=unpinned, root=root)  # type: ignore[arg-type]
    assert len(unpinned.launched) == 1

    git(repo, "commit", "--allow-empty", "-m", "drift")
    pane = ws.pane
    live = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                       initial_pane={"name": pane, "address": "t1", "state": "live",
                                     "status": {"app": "claude", "state": "working"}, "turn": 1},
                       on_send=writer(root, state, "feature_review", 1, review_result(), None))
    await nodes.run_feature_review(changed, hc=live, root=root)  # type: ignore[arg-type]
    assert pane in live.killed and len(live.launched) == 1


@pytest.mark.asyncio
async def test_isolated_nodes_receive_the_valid_story_text_never_a_pointer_to_a_missing_file(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path)
    root = tmp_path / "root"
    project = repo / PROJECT
    records.write_story(project, "결정-003", "최신순으로 보여 준다", status="유효", situation="정렬 기준 불명확",
                        question="검색 결과 정렬 기준은?", words=["최신순으로 보여 주세요."],
                        decision="최신순으로 정렬한다. 인기순은 제공하지 않는다.", features=[2])
    git(repo, "add", "--", f"{PROJECT}/결정/결정-003-최신순으로-보여-준다.md")
    git(repo, "commit", "-m", "record sorting choice")

    text = nodes.format_decisions_context(project, ["결정-001", "결정-003"])
    for expected in ("결정-001: 로컬 저장", "> 로컬 저장소만 쓴다", "저장 위치", "최신순으로 정렬한다",
                     "검색 결과 정렬 기준은?", "정렬 기준 불명확", "인기순은 제공하지 않는다"):
        assert expected in text, expected
    assert "비공개 요약" not in text and "not a task" not in text

    for n, title in ((4, "맡은 결정"), (5, "참고할 결정")):
        records.write_story(project, f"결정-00{n}", title, status="반영-기다림", situation="아직 반영하지 않음",
                            words=["반영해 주세요."], tasks="- 1: 문구를 고친다.\n- 2: 이름을 고친다.", features=[2])
    seen = set()
    for node, run, result in (
        ("detail", nodes.run_feature_detail, detail_result(adjustments=[
            {"directive": "결정-004/D1", "status": "applied", "reason": "고침"}])),
        ("find_fix", nodes.run_feature_find_fix, FIND_RESULT),
        ("feature_review", nodes.run_feature_review, review_result()),
        ("fix", nodes.run_feature_fix, FIX_RESULT),
    ):
        extra: dict[str, Any] = {"run_detail": True} if node == "detail" else {}
        if node == "fix":
            extra = {"reviews": 1, "findings": [{"severity": "medium", "requirement": "REQ-200", "text": "지적"}]}
        state = make_state(repo, workflow_id=f"wf-story-{node}", goal="문구 정리", directives=["결정-004/D1"],
                           decisions=["결정-003", "결정-004", "결정-005"], adjustments=["결정-004"], **extra)
        hc = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"},
                         on_send=writer(root, state, node, 1, result, None))
        await run(state, hc=hc, root=root)
        ws = nodes.node_workspace(state["workflow_id"], node, 1, root=root)
        ctx_text = (ws.root / "ctx" / "decisions.md").read_text(encoding="utf-8")
        assert "최신순으로 정렬한다" in ctx_text and "인기순은 제공하지 않는다" in ctx_text
        assert "[결정-004: this feature's work in this Cycle is 결정-004/D1." in ctx_text
        assert "[결정-005: information, not a task." in ctx_text and "결정-005: 참고할 결정" in ctx_text
        assert ctx_text.strip() in prompt_of(root, state, node, 1)
        assert not (ws.root / "decisions").exists()
        seen.add(ctx_text)
    assert len(seen) == 1  # every turn reads the same stories


# --- scoped runs (`focused`, `micro`, review-only) -----------------------------------------

FEATURE_CRLF = (
    "---\r\n"
    "tags: [구조/요구사항]\r\n"
    "---\r\n"
    "# REQ-200: 검색 기본\r\n"
    "\r\n"
    "근거: 개요 2장\r\n"
    "- AC-200-1: 결과를 돌려준다.\r\n"
    "  - Verify: `true`\r\n"
    "\r\n"
    "최신순으로 정렬한다.\r\n"
    "[한도](기준/기준-2-01-한도.md)\r\n"
).encode("utf-8")


def _git_bytes(cwd: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True).stdout


def _make_crlf_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = make_repo(tmp_path)
    (repo / PROJECT / "spec" / FDIR / FREQ).write_bytes(FEATURE_CRLF)
    git(repo, "add", f"{PROJECT}/spec/{FDIR}/{FREQ}")
    git(repo, "commit", "-m", "crlf base")
    return repo, git(repo, "rev-parse", "HEAD")


@pytest.mark.asyncio
async def test_scoped_detail_prompts_only_approved_relevant_issues_and_preserves_crlf(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo, base = _make_crlf_repo(tmp_path)
    root = tmp_path / "root"
    plan = {
        "mode": "focused",
        "base_commit": base,
        "edits": [
            {"path": f"spec/{FDIR}/{FREQ}", "start": 7, "end": 8, "issue": "승인된 검색 검증 보완"},
            {"path": "spec/기능/1-인증/REQ-100-인증.md", "start": 1, "end": 2, "issue": "다른 기능 비노출 이슈"},
        ],
        "verify": {FID: "검색 수정 검증", "auth": "인증 비노출 사유"},
    }
    state = make_state(
        repo,
        base_commit=base,
        run_detail=True,
        first_detail=True,
        detail_reasons=[nodes.AC_GAP_REASON],
        carried_findings=[
            {"feature": FID, "severity": "high", "requirement": "REQ-201", "text": "비승인 과거 지적"}
        ],
        scope=plan,
    )
    hc = fake_hc_cls(
        boot_status={"app": "antigravity", "state": "idle"},
        on_send=writer(root, state, "detail", 1, detail_result(), None),
    )
    await nodes.run_feature_detail(state, hc=hc, root=root)
    ws = nodes.node_workspace(state["workflow_id"], "detail", 1, root=root)
    assert (ws.work_dir / FREQ).read_bytes() == FEATURE_CRLF
    assert not (ws.root / "ctx" / "findings.json").exists()
    scope_ctx = json.loads((ws.root / "ctx" / "scope.json").read_text(encoding="utf-8"))
    assert len(scope_ctx["edits"]) == 1 and scope_ctx["edits"][0]["issue"] == "승인된 검색 검증 보완"
    assert scope_ctx["verify_reason"] == "검색 수정 검증"

    prompt = prompt_of(root, state, "detail", 1)
    assert "승인된 검색 검증 보완" in prompt
    assert "다른 기능 비노출 이슈" not in prompt and "인증 비노출 사유" not in prompt
    assert "비승인 과거 지적" not in prompt
    assert "first Detail" not in prompt and "Secondary work: AC/Verify gaps" not in prompt
    assert "CR`/`LF" in prompt and "scope_violation" in prompt

    ro_state = make_state(
        repo,
        workflow_id="wf-ro-detail",
        base_commit=base,
        run_detail=True,
        scope={"mode": "focused", "base_commit": base, "edits": [], "verify": {FID: "검토만"}},
    )
    hc_ro = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"})
    with pytest.raises(ValueError, match="no admitted edits"):
        await nodes.run_feature_detail(ro_state, hc=hc_ro, root=root)
    assert hc_ro.launched == []


@pytest.mark.asyncio
async def test_scoped_find_fix_and_disallowed_fix_are_refused(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo, base = _make_crlf_repo(tmp_path)
    root = tmp_path / "root"
    for mode in ("focused", "micro"):
        plan = {
            "mode": mode,
            "base_commit": base,
            "edits": [{"path": f"spec/{FDIR}/{FREQ}", "start": 7, "end": 8, "issue": "보완"}],
            "verify": {FID: "확인"},
        }
        state = make_state(repo, workflow_id=f"wf-ff-{mode}", base_commit=base, scope=plan)
        hc = fake_hc_cls(boot_status={"app": "pi", "state": "idle"})
        with pytest.raises(ValueError, match="find_fix is not permitted"):
            await nodes.run_feature_find_fix(state, hc=hc, root=root)
        assert hc.launched == []

    for label, plan in (
        ("review-only", {"mode": "focused", "base_commit": base, "edits": [], "verify": {FID: "검토만"}}),
        (
            "micro",
            {
                "mode": "micro",
                "base_commit": base,
                "edits": [{"path": f"spec/{FDIR}/{FREQ}", "start": 7, "end": 8, "issue": "보완"}],
                "verify": {FID: "마이크로"},
            },
        ),
    ):
        state = make_state(
            repo,
            workflow_id=f"wf-fix-{label}",
            base_commit=base,
            reviews=1,
            findings=[{"severity": "medium", "requirement": "REQ-200", "text": "지적"}],
            scope=plan,
        )
        hc = fake_hc_cls(boot_status={"app": "pi", "state": "idle"})
        with pytest.raises(ValueError, match="fix is not permitted"):
            await nodes.run_feature_fix(state, hc=hc, root=root)
        assert hc.launched == []

    allowed_plan = {
        "mode": "focused",
        "base_commit": base,
        "edits": [
            {"path": f"spec/{FDIR}/{FREQ}", "start": 7, "end": 8, "issue": "승인된 수정"},
            {"path": "spec/기능/1-인증/REQ-100-인증.md", "start": 1, "end": 2, "issue": "타 기능 수정"},
        ],
        "verify": {FID: "확인"},
    }
    fix_state = make_state(
        repo,
        workflow_id="wf-fix-focused",
        base_commit=base,
        reviews=1,
        findings=[{"severity": "medium", "requirement": "REQ-200", "text": "검증 보완"}],
        scope=allowed_plan,
    )
    hc_ok = fake_hc_cls(
        boot_status={"app": "pi", "state": "idle"},
        on_send=writer(
            root,
            fix_state,
            "fix",
            1,
            {"summary": HEAD_SUMMARY, "addressed": ["REQ-200"], "needs_human": False, "questions": []},
            None,
        ),
    )
    await nodes.run_feature_fix(fix_state, hc=hc_ok, root=root)
    prompt = prompt_of(root, fix_state, "fix", 1)
    assert "Admitted edit scope" in prompt and "승인된 수정" in prompt and "타 기능 수정" not in prompt
    assert "outside-scope blockers" in prompt


@pytest.mark.asyncio
async def test_scoped_review_checks_empty_diff_shared_reason_and_pins_reviewed_sha(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo, base = _make_crlf_repo(tmp_path)
    root = tmp_path / "root"

    ro_plan = {
        "mode": "focused",
        "base_commit": base,
        "edits": [],
        "verify": {FID: "공유 기준 오류 형식 변경", "auth": "비노출 사유"},
    }
    ro_state = make_state(
        repo,
        workflow_id="wf-rev-ro",
        base_commit=base,
        review_budget=5,
        issues=[issue(1, "high", "open")],
        carried_findings=[{"feature": FID, "severity": "high", "requirement": "REQ-201", "text": "비승인 지적"}],
        scope=ro_plan,
    )
    hc_ro = fake_hc_cls(
        boot_status={"app": "claude", "state": "idle"},
        on_send=writer(root, ro_state, "feature_review", 1, review_result(), None),
    )
    out = await nodes.run_feature_review(ro_state, hc=hc_ro, root=root)
    assert out["review_modes"] == ["diff"] and out["diff_base"] == base
    assert out["reviewed_commit"] == base and out["verified_commit"] == base
    ws = nodes.node_workspace(ro_state["workflow_id"], "feature_review", 1, root=root)
    assert (ws.root / "ctx" / "review.diff").read_text(encoding="utf-8") == ""
    assert (ws.work_dir / FREQ).read_bytes() == FEATURE_CRLF
    scope_ctx = json.loads((ws.root / "ctx" / "scope.json").read_text(encoding="utf-8"))
    assert scope_ctx["review_only"] is True and scope_ctx["can_fix"] is False
    assert scope_ctx["verify_reason"] == "공유 기준 오류 형식 변경"
    prompt = prompt_of(root, ro_state, "feature_review", 1)
    assert "Review mode: SCOPED DIFF" in prompt and "no change (empty diff)" in prompt
    assert "공유 기준 오류 형식 변경" in prompt and "비노출 사유" not in prompt
    assert "REVIEW-ONLY" in prompt and "REPORT IT ONLY" in prompt
    assert "Review 1/1" in prompt
    assert "ISS-1" not in prompt and "비승인 지적" not in prompt
    pin = json.loads(nodes.review_pin_path(ws).read_text(encoding="utf-8"))
    assert pin["head"] == base and pin["digest"].startswith("sha256:")

    changed_ro = {**ro_state, "scope": {**ro_plan, "verify": {FID: "다른 공유 기준 변경"}}}
    hc_relaunch = fake_hc_cls(
        boot_status={"app": "claude", "state": "idle"},
        on_send=writer(root, ro_state, "feature_review", 1, review_result(), None),
    )
    await nodes.run_feature_review(changed_ro, hc=hc_relaunch, root=root)  # type: ignore[arg-type]
    assert len(hc_relaunch.launched) == 1

    edited_bytes = FEATURE_CRLF.replace(b"`true`", b"`pytest -k search`", 1)
    (repo / PROJECT / "spec" / FDIR / FREQ).write_bytes(edited_bytes)
    git(repo, "commit", "-am", "detail edit")
    new_head = git(repo, "rev-parse", "HEAD")
    focused_plan = {
        "mode": "micro",
        "base_commit": new_head,
        "edits": [{"path": f"spec/{FDIR}/{FREQ}", "start": 7, "end": 8, "issue": "검증 명령 구체화"}],
        "verify": {FID: "마이크로 검증"},
    }
    ed_state = make_state(
        repo, workflow_id="wf-rev-micro", base_commit=new_head, diff_base="", review_baseline=base,
        review_budget=5, scope=focused_plan,
    )
    hc_ed = fake_hc_cls(
        boot_status={"app": "claude", "state": "idle"},
        on_send=writer(root, ed_state, "feature_review", 1, review_result(), None),
    )
    out2 = await nodes.run_feature_review(ed_state, hc=hc_ed, root=root)
    assert out2["review_modes"] == ["diff"] and out2["diff_base"] == base
    assert out2["reviewed_commit"] == new_head and out2["verified_commit"] == new_head
    ws2 = nodes.node_workspace(ed_state["workflow_id"], "feature_review", 1, root=root)
    diff_text = (ws2.root / "ctx" / "review.diff").read_text(encoding="utf-8")
    assert "+  - Verify: `pytest -k search`" in diff_text
    prompt2 = prompt_of(root, ed_state, "feature_review", 1)
    assert "검증 명령 구체화" in prompt2 and "MICRO mode" in prompt2 and "Review 1/1" in prompt2

    tamper_state = make_state(
        repo, workflow_id="wf-rev-tamper", base_commit=base, scope=focused_plan
    )
    ws_t = nodes.node_workspace(tamper_state["workflow_id"], "feature_review", 1, root=root)

    def flip_crlf(hc: Any, pane: str, text: str) -> None:
        (ws_t.work_dir / FREQ).write_bytes(edited_bytes.replace(b"\r\n", b"\n"))
        ws_t.result_path.write_text(json.dumps(review_result()), encoding="utf-8")

    out_t = await nodes.run_feature_review(
        tamper_state,
        hc=fake_hc_cls(boot_status={"app": "claude", "state": "idle"}, on_send=flip_crlf),
        root=root,
    )
    assert out_t["status"] == "scope_violation" and out_t["verdict"] == "fail" and out_t["verified_commit"] == ""


@pytest.mark.asyncio
async def test_scoped_commit_validates_cumulative_edits_against_base_blob_and_preserves_crlf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, base = _make_crlf_repo(tmp_path)
    plan = {
        "mode": "focused",
        "base_commit": base,
        "edits": [{"path": f"spec/{FDIR}/{FREQ}", "start": 7, "end": 8, "issue": "REQ-200 검증 보완"}],
        "verify": {FID: "확인"},
    }
    calls: list[tuple[str, str, list[dict[str, Any]]]] = []
    real_check = nodes._check_text_scope

    def spy_check(before: str, after: str, edits: list[dict[str, Any]]) -> None:
        calls.append((before, after, list(edits)))
        real_check(before, after, edits)

    monkeypatch.setattr(nodes, "_check_text_scope", spy_check)

    ws1 = tree_workspace(tmp_path / "1", TREE)
    detail_bytes = FEATURE_CRLF.replace(
        "  - Verify: `true`\r\n\r\n최신순으로".encode("utf-8"),
        "  - Verify: `pytest -k search`\r\n  - 비고: 빈 입력\r\n\r\n최신순으로".encode("utf-8"),
    )
    (ws1 / "work" / FREQ).write_bytes(detail_bytes)
    res1 = await commit(repo, ws1, node="detail", scope=plan)
    assert res1["committed"] and not res1["scope_violation"]
    assert _git_bytes(repo, "show", f"HEAD:{PROJECT}/spec/{FDIR}/{FREQ}") == detail_bytes
    assert (repo / PROJECT / "spec" / FDIR / FREQ).read_bytes() == detail_bytes
    assert calls[-1][0] == FEATURE_CRLF.decode("utf-8") and calls[-1][1] == detail_bytes.decode("utf-8")
    assert "\r\n" in calls[-1][0] and "\r\n" in calls[-1][1]

    ws2 = tree_workspace(tmp_path / "2", TREE)
    fix_bytes = detail_bytes.replace("빈 입력".encode("utf-8"), "빈 목록".encode("utf-8"))
    (ws2 / "work" / FREQ).write_bytes(fix_bytes)
    res2 = await commit(repo, ws2, node="fix", round_num=1, scope=plan)
    assert res2["committed"] and not res2["scope_violation"]
    assert calls[-1][0] == FEATURE_CRLF.decode("utf-8")
    assert _git_bytes(repo, "show", f"HEAD:{PROJECT}/spec/{FDIR}/{FREQ}") == fix_bytes
    head_after_fix = git(repo, "rev-parse", "HEAD")

    ws3 = tree_workspace(tmp_path / "3", TREE)
    bad_bytes = fix_bytes.replace("최신순으로 정렬한다.".encode("utf-8"), "무단 변경.".encode("utf-8"))
    (ws3 / "work" / FREQ).write_bytes(bad_bytes)
    res3 = await commit(repo, ws3, node="fix", round_num=2, scope=plan)
    assert res3["scope_violation"] and not res3["committed"] and res3.get("violation_detail")
    assert git(repo, "rev-parse", "HEAD") == head_after_fix
    assert git(repo, "status", "--porcelain") == ""
    assert (repo / PROJECT / "spec" / FDIR / FREQ).read_bytes() == fix_bytes

    ro_plan = {"mode": "focused", "base_commit": base, "edits": [], "verify": {FID: "검토만"}}
    res_ro = await commit(repo, ws3, node="detail", scope=ro_plan)
    assert res_ro["scope_violation"] and not res_ro["committed"]
    assert git(repo, "rev-parse", "HEAD") == head_after_fix
    assert git(repo, "status", "--porcelain") == ""


# --- the feature directory -----------------------------------------------------------------

def read_tree(base: Path) -> dict[str, str]:
    return {p.relative_to(base).as_posix(): p.read_text(encoding="utf-8") for p in base.rglob("*") if p.is_file()}


def responder(root: Path, state: SpecFeatureState, node: str, result: dict[str, Any], edit=None, round_num: int = 1):
    ws = nodes.node_workspace(state["workflow_id"], node, round_num, root=root)

    def on_send(hc: Any, pane: str, text: str) -> None:
        if edit is not None:
            edit(ws.work_dir)
        ws.result_path.write_text(json.dumps(result), encoding="utf-8")

    return on_send


FIND_RESULT = {"summary": HEAD_SUMMARY, "issues": [], "needs_human": False, "questions": []}
FIX_RESULT = {"summary": HEAD_SUMMARY, "addressed": [], "needs_human": False, "questions": []}
GRAPH_SKILL = "Follow the bound `pf-spec-graph` skill."


@pytest.mark.asyncio
async def test_a_name_another_feature_will_define_does_not_fail_this_feature(tmp_path):
    repo = make_repo(tmp_path)
    paths = [repo / PROJECT / "spec/기능/1-인증/REQ-100-인증.md", repo / PROJECT / f"spec/{FDIR}/{FREQ}"]
    for path in paths:
        path.write_text(path.read_text() + "\n`next_day`와 `own_name`을 읽는다.\n")
    git(repo, "add", *map(str, paths))
    git(repo, "commit", "-m", "shared names")
    state = make_state(repo, base_commit=git(repo, "rev-parse", "HEAD"))
    assert len((await nodes.load_context(state)).structure) == 2
    [left] = (await nodes.load_context({**state, "defined_elsewhere": {"next_day": "auth"}})).structure
    assert "'own_name'" in left["text"]

    awaited = {**state, "defines": ["next_day"], "defined_elsewhere": {"own_name": "auth"}}
    paths[1].write_text(paths[1].read_text().replace("`next_day`", "다음 날"))
    git(repo, "commit", "-am", "dropped the name")
    [left] = (await nodes.load_context(awaited)).structure
    assert "Define 'next_day'" in left["text"]
    rule = paths[1].parent / "기준" / "기준-2-02-다음-날.md"
    rule.write_text(rule_doc("기준-2-02", "다음 날", "다음 날은 하루 뒤다.", code_names=("next_day",)), encoding="utf-8")
    git(repo, "add", str(rule))
    git(repo, "commit", "-m", "defined")
    assert not any("Define 'next_day'" in row["text"] for row in (await nodes.load_context(awaited)).structure)


@pytest.mark.asyncio
async def test_managed_nodes_stage_only_task_and_exact_read_only_reference_pins(tmp_path, fake_hc_cls, monkeypatch):
    repo = make_repo(tmp_path)
    base = git(repo, "rev-parse", "HEAD")
    path = "spec/기능/1-인증/기준/기준-1-01-형식.md"
    rel = repo / PROJECT / path
    rel.parent.mkdir(parents=True, exist_ok=True)
    rel.write_text(rule_doc("기준-1-01", "형식", "empty != null"), encoding="utf-8")
    auth_req = repo / PROJECT / "spec/기능/1-인증/REQ-100-인증.md"
    auth_req.write_text(auth_req.read_text() + "\n- [형식](기준/기준-1-01-형식.md)\n")
    git(repo, "add", str(rel), str(auth_req))
    git(repo, "commit", "-m", "verified predecessor")
    verified = git(repo, "rev-parse", "HEAD")
    files = (await feature_reference_tree_activity({"worktree": str(repo), "project": PROJECT,
                                                   "feature": "auth", "commit": verified}))["files"]
    pins = [{"path": name, "commit": verified, "blob": meta["blob"]} for name, meta in files.items()]
    assert path in files and files[path]["size"] == len(rel.read_bytes())
    consumer = repo / PROJECT / f"spec/{FDIR}/{FREQ}"
    consumer.write_text(consumer.read_text() + "\n- [인증 형식](../1-인증/기준/기준-1-01-형식.md)\n")
    git(repo, "add", str(consumer))
    git(repo, "commit", "-m", "consumer link")
    external = {"commit": "1" * 40, "items": [{"id": "rule", "path": "Core/rule.json", "pointer": "/rule"}]}
    contract_calls = []

    def stage_contracts(_repository, packet, destination):
        assert packet == external
        destination.mkdir()
        staged = destination / "rule.json"
        staged.write_text('"contract"')
        staged.chmod(0o444)
        contract_calls.append(destination)
        return {"rule": staged}

    monkeypatch.setattr(nodes.spec_references, "stage_contract_references", stage_contracts, raising=False)
    direction = {"id": "I-1-1", "authority": {"kind": "feature", "path": path, "heading": "기준-1-01: 형식"},
                 "references": [{"path": "rule", "heading": ""}], "rule": "빈 목록을 쓴다.",
                 "changes": [], "resolves": [1], "check": "빈 값 표기를 비교한다.", "needs_owner": False, "question": ""}
    state = make_state(repo, base_commit=base, goal="빈 값 정합성", directives=["결정-002/D1"], adjustments=["결정-002"],
                       directions=[direction], contract_references=external,
                       references=[*pins, {"path": "Core/rule.json", "commit": external["commit"], "blob": "2" * 40}])
    ctx = await nodes.load_context({**state, "references": []})
    assert any("broken link" in row["text"] for row in ctx.structure)
    assert (await nodes.load_context(state)).structure == []
    root = tmp_path / "af"
    responses = {
        "detail": (nodes.run_feature_detail, detail_result()),
        "fix": (nodes.run_feature_fix, FIX_RESULT),
        "feature_review": (nodes.run_feature_review, {"summary": HEAD_SUMMARY, "verdict": "pass", "findings": [],
                                                      "needs_human": False, "questions": []}),
    }
    for node, (run, result) in responses.items():
        hc = fake_hc_cls(on_send=responder(root, state, node, result))
        await run(state, hc=hc, root=root)
        workspace = nodes.node_workspace(state["workflow_id"], node, 1, root=root).root
        task = workspace / "ctx/task.json"
        staged = workspace / "ctx/references" / path
        assert json.loads(task.read_text())["directions"] == [direction]
        assert task.stat().st_mode & 0o777 == staged.stat().st_mode & 0o777 == 0o444
        assert staged.read_bytes() == rel.read_bytes()
        assert not (workspace / f"ctx/references/spec/{FDIR}").exists()
        directives = (workspace / "ctx/directions.md").read_text()
        assert "결정-002/D1" in directives and "결정-002/D2" not in directives and "User words" not in directives
        assert "empty, omitted and null" in prompt_of(root, state, node, 1)
    assert len(contract_calls) == 3
    assert "at least `medium`" in prompt_of(root, state, "feature_review", 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("exceed_total", [False, True])
async def test_managed_reference_overflow_is_a_feature_result_not_a_provider_call(tmp_path, exceed_total):
    repo = make_repo(tmp_path)
    paths = [f"spec/ref-{i}.md" for i in range(9 if exceed_total else 1)]
    for path in paths:
        (repo / PROJECT / path).write_bytes(b"a" * (128 * 1024 + (not exceed_total)))
    git(repo, "add", "demo/spec")
    git(repo, "commit", "-m", "reference size fixture")
    commit_sha = git(repo, "rev-parse", "HEAD")
    refs = [{"commit": commit_sha, "path": path, "blob": git(repo, "rev-parse", f"HEAD:{PROJECT}/{path}")} for path in paths]
    state = make_state(repo, goal="관리 수정", references=refs)

    class NoProvider:
        async def get(self, _pane):
            return None

    out = await nodes.run_feature_detail(state, hc=NoProvider(), root=tmp_path / "af")
    assert out["status"] == "scope_violation" and out["reviews"] == 0
    assert "128 KiB per file or 1 MiB total" in out["findings"][-1]["text"]


@pytest.mark.asyncio
async def test_managed_review_only_runs_one_review_and_blocked_child_launches_no_graph(tmp_path, monkeypatch):
    async def no_notice(*_args, **_kwargs):
        pass

    monkeypatch.setattr(graph, "feature_notify", no_notice)
    monkeypatch.setattr(spec_v2_workflows, "feature_notify", no_notice)
    monkeypatch.setattr(spec_v2_workflows.workflow, "info", lambda: SimpleNamespace(workflow_id="blocked"))
    repo = make_repo(tmp_path)
    own = {"severity": "medium", "requirement": "REQ-200", "text": "입력 규칙을 맞춘다."}
    state = make_state(repo, review_only=True, run_detail=True, carried_findings=[own])
    calls = []

    async def review(_state):
        calls.append("review")
        return {"verdict": "fail", "findings": [own]}

    async def unexpected(_state):
        pytest.fail("review-only entered a writer")

    compiled = graph.build_spec_feature_graph(detail_fn=unexpected, find_fix_fn=unexpected,
                                               review_fn=review, fix_fn=unexpected).compile()
    final = await compiled.ainvoke(state)
    assert calls == ["review"] and final["reviews"] == 1 and final["status"] == "budget_exhausted"
    monkeypatch.setattr(spec_v2_workflows, "graph", unexpected)
    blocked = await spec_v2_workflows.SpecFeatureWorkflow().run(SpecFeatureInput(
        PROJECT, FID, 2, str(repo), "fixture", state["base_commit"], carried_findings=[own],
        role_bindings={"ignored": ["unused"]}, blocked_by=["auth"], goal="이어지는 작업",
    ))
    assert blocked["result"] == "prerequisite_failed" and blocked["findings"] == [own] and blocked["reviews"] == 0


@pytest.mark.asyncio
async def test_workspace_holds_the_feature_tree_and_only_linked_graph_nodes(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path)
    path = repo / PROJECT / f"spec/{FDIR}/{FREQ}"
    path.write_text(FEATURE_DETAILED + "\n결정-001을 따르며 [인증](../1-인증/REQ-100-인증.md)을 참조한다.\n")
    git(repo, "commit", "-am", "Link ADR and peer REQ")
    root = tmp_path / "root"
    state = make_state(repo, run_detail=True, first_detail=True)
    hc = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"},
                     on_send=responder(root, state, "detail", detail_result()))
    await nodes.run_feature_detail(state, hc=hc, root=root)
    ws = nodes.node_workspace(state["workflow_id"], "detail", 1, root=root)
    assert read_tree(ws.work_dir) == {**TREE, FREQ: path.read_text()}
    linked = read_tree(ws.root / "ctx/nodes")
    assert set(linked) == {"결정-001.md", "REQ-100.md"}
    assert "## 결정\n로컬" in linked["결정-001.md"]
    assert "# REQ-100: 인증" in linked["REQ-100.md"]
    assert all((ws.root / "ctx/nodes" / name).stat().st_mode & 0o777 == 0o444 for name in linked)
    feature = json.loads((ws.root / "ctx" / "feature.json").read_text(encoding="utf-8"))
    assert feature["band"] == "REQ-200..REQ-299" and feature["requirements"] == ["REQ-200"]

    prompt = prompt_of(root, state, "detail", 1)
    for expected in (GRAPH_SKILL, f"`work/{FDOC}` is an outline skeleton",
                     f"Never delete or rename `work/{FDOC}`",
                     f"{ws.root}/work/{FRULE}", f"{ws.root}/ctx/nodes/결정-001.md"):
        assert expected in prompt, expected


@pytest.mark.asyncio
async def test_graph_skill_is_the_authoring_reference_for_each_node(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    runs = (
        ("detail", nodes.run_feature_detail, detail_result(), {"run_detail": True}, "antigravity"),
        ("find_fix", nodes.run_feature_find_fix, FIND_RESULT, {}, "pi"),
        ("feature_review", nodes.run_feature_review, review_result(), {}, "claude"),
        ("fix", nodes.run_feature_fix, FIX_RESULT,
         {"reviews": 1, "findings": [{"severity": "medium", "requirement": "REQ-200", "text": "지적"}]}, "pi"),
    )
    repo = make_repo(tmp_path)
    root = tmp_path / "root"
    for node, run, result, extra, app in runs:
        state = make_state(repo, workflow_id=f"wf-{node}", adjustments=["결정-002"],
                           node_log=[{"node": "detail", "adjustments": [
                               {"directive": "결정-002/D1", "status": "applied", "reason": "r"},
                           ]}], **extra)
        hc = fake_hc_cls(boot_status={"app": app, "state": "idle"},
                         on_send=responder(root, state, node, result))
        await run(state, hc=hc, root=root)
        prompt = prompt_of(root, state, node, 1)
        assert GRAPH_SKILL in prompt and "## Layers inside your feature" not in prompt, node
        assert f"work/{FREQ}" in prompt and f"work/{FID}.md" not in prompt, node
        assert "L3/L4" not in prompt, node


@pytest.mark.asyncio
async def test_review_gets_run_diff_and_nonblocking_graph_notes(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path)
    root = tmp_path / "root"
    base = git(repo, "rev-parse", "HEAD")
    req_file = repo / PROJECT / "spec" / FDIR / FREQ
    req_file.write_text(TREE[FREQ] + "\n이번 실행의 문장.\n", encoding="utf-8")
    git(repo, "commit", "-am", "detail")
    state = make_state(repo, base_commit=base)
    hc = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                     on_send=responder(root, state, "feature_review", review_result()))
    out = await nodes.run_feature_review(state, hc=hc, root=root)
    assert out["review_modes"] == ["full"]
    ws = nodes.node_workspace(state["workflow_id"], "feature_review", 1, root=root)
    run_diff = (ws.root / "ctx" / "run.diff").read_text(encoding="utf-8")
    assert "+이번 실행의 문장." in run_diff and "+- AC-200-1" not in run_diff
    prompt = prompt_of(root, state, "feature_review", 1)
    assert GRAPH_SKILL in prompt and "`ctx/run.diff` shows the edits made in this run" in prompt
    assert "`ctx/graph-notes.md` contains non-blocking findings" in prompt
    # Single-use 기준-2-01 produces a non-blocking graph note!
    assert "기준-2-01" in (ws.root / "ctx/graph-notes.md").read_text()
    assert out["verdict"] == "pass" and out["findings"] == []


@pytest.mark.asyncio
async def test_review_diff_pin_and_tamper_check_cover_every_feature_file(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path)
    root = tmp_path / "root"
    baseline = git(repo, "rev-parse", "HEAD")
    directory = repo / PROJECT / "spec" / FDIR
    (directory / FRULE).unlink()
    new_rule = "기준/기준-2-01-형식.md"
    (directory / new_rule).write_text(rule_doc("기준-2-01", "형식", "목록 형식."), encoding="utf-8")
    (directory / FREQ).write_text(TREE[FREQ].replace(FRULE, new_rule), encoding="utf-8")
    (directory / FDOC).write_text(TREE[FDOC].replace(FRULE, new_rule) + "\n새 설명.\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "edit")

    state = make_state(repo, diff_base=baseline)
    hc = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                     on_send=responder(root, state, "feature_review", review_result()))
    out = await nodes.run_feature_review(state, hc=hc, root=root)
    assert out["review_modes"] == ["diff"] and out["verdict"] == "pass" and "status" not in out
    ws = nodes.node_workspace(state["workflow_id"], "feature_review", 1, root=root)
    diff = (ws.root / "ctx" / "review.diff").read_text(encoding="utf-8")
    for expected in (f"a/work/{FRULE}", "-최대 20개.", f"b/work/{new_rule}", "+목록 형식.",
                     f"b/work/{FDOC}", "+새 설명."):
        assert expected in diff, expected
    assert f"{PROJECT}/spec" not in diff

    ctx = await nodes.load_context(state)
    before = nodes.review_pin(ctx, mode="full", diff_base="", files={})
    ctx.tree[new_rule] += b"x"
    assert nodes.review_pin(ctx, mode="full", diff_base="", files={})["digest"] != before["digest"]

    for label, tamper in (
        ("edit", lambda work: (work / new_rule).write_text("바뀜", encoding="utf-8")),
        ("add", lambda work: (work / "notes.txt").write_text("x", encoding="utf-8")),
        ("delete", lambda work: (work / FDOC).unlink()),
    ):
        bad = make_state(repo, workflow_id=f"wf-tamper-{label}")
        hc = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                         on_send=responder(root, bad, "feature_review", review_result(), tamper))
        out = await nodes.run_feature_review(bad, hc=hc, root=root)
        assert out["status"] == "scope_violation" and out["verified_commit"] == "", label


@pytest.mark.asyncio
async def test_copy_back_creates_edits_renames_and_deletes_only_feature_files(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    prefix = f"{PROJECT}/spec/{FDIR}"
    files = {
        FDOC: TREE[FDOC],
        FREQ: TREE[FREQ] + "\n수정\n",
        "기준/기준-2-01-최대-결과.md": TREE[FRULE],
        "기준/기준-2-02-형식.md": rule_doc("기준-2-02", "형식", "목록."),
    }
    ws = tree_workspace(tmp_path, files)
    (ws / "stray.md").write_text("밖", encoding="utf-8")
    res = await commit(repo, ws, node="detail")
    assert res["committed"] and not res["scope_violation"] and res["commit"] == git(repo, "rev-parse", "HEAD")
    assert git(repo, "log", "-1", "--format=%s") == "spec(demo): detail search c2"
    assert sorted(git(repo, "-c", "core.quotePath=false", "diff", "--no-renames", "--name-only", "HEAD~1", "HEAD").splitlines()) == sorted([
        f"{prefix}/기준/기준-2-02-형식.md",
        f"{prefix}/{FRULE}",
        f"{prefix}/기준/기준-2-01-최대-결과.md",
        f"{prefix}/{FREQ}",
    ])
    assert read_tree(repo / prefix) == files and git(repo, "status", "--porcelain") == ""
    again = await commit(repo, ws)
    assert not again["committed"] and again["commit"] == res["commit"]

    ws2 = tree_workspace(tmp_path / "2", {k: v for k, v in files.items() if not k.startswith("기준/")})
    (ws2 / "work" / "기준").rmdir()
    discarded = await commit(repo, ws2, discard=True)
    assert discarded["discarded"] and git(repo, "rev-parse", "HEAD") == res["commit"]
    assert (await commit(repo, ws2))["committed"]
    assert sorted(read_tree(repo / prefix)) == sorted([FDOC, FREQ])
    assert git(repo, "status", "--porcelain") == ""


@pytest.mark.asyncio
async def test_copy_back_recovers_an_interrupted_copy_and_refuses_foreign_changes(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    directory = repo / PROJECT / "spec" / FDIR
    files = {FDOC: TREE[FDOC], FREQ: TREE[FREQ] + "\n수정\n",
             "기준/기준-2-01-형식.md": rule_doc("기준-2-01", "형식", "목록.")}
    ws = tree_workspace(tmp_path, files)
    other = repo / PROJECT / "spec/기능/1-인증/1-인증.md"
    other.write_text("침범", encoding="utf-8")
    with pytest.raises(RuntimeError, match="unexpected changes"):
        await commit(repo, ws)
    git(repo, "checkout", "--", str(other))
    git(repo, "rm", "-q", str(directory / FRULE))
    (directory / "기준").mkdir(exist_ok=True)
    (directory / "기준/기준-2-09-반.md").write_text("# 반\n", encoding="utf-8")
    assert (await commit(repo, ws))["committed"]
    assert read_tree(directory) == files and git(repo, "status", "--porcelain") == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "no_feature_doc", "extra_file", "non_markdown", "bad_name", "nested", "other_dir",
    "symlink_file", "symlink_rules", "symlink_work", "fifo", "empty", "binary", "too_large", "rules_file",
])
async def test_copy_back_rejects_anything_outside_the_allowlist(tmp_path: Path, case: str) -> None:
    repo = make_repo(tmp_path)
    head = git(repo, "rev-parse", "HEAD")
    ws = tree_workspace(tmp_path, {**TREE, FREQ: TREE[FREQ] + "\n수정\n"})
    work = ws / "work"
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "rule.md").write_text("비밀", encoding="utf-8")
    if case == "no_feature_doc":
        (work / FDOC).unlink()
    elif case == "extra_file":
        (work / "other.md").write_text("침범", encoding="utf-8")
    elif case == "non_markdown":
        (work / "기준" / "data.json").write_text("{}", encoding="utf-8")
    elif case == "bad_name":
        (work / "기준" / "Bad_Name.md").write_text("x", encoding="utf-8")
    elif case == "nested":
        (work / "기준" / "deeper").mkdir()
    elif case == "other_dir":
        (work / "sub").mkdir()
    elif case == "symlink_file":
        (work / FRULE).unlink()
        os.symlink(secret / "rule.md", work / FRULE)
    elif case == "symlink_rules":
        (work / FRULE).unlink()
        (work / "기준").rmdir()
        os.symlink(secret, work / "기준")
    elif case == "symlink_work":
        work.rename(ws / "real")
        os.symlink(ws / "real", work)
    elif case == "fifo":
        os.mkfifo(work / "기준" / "기준-2-09-pipe.md")
    elif case == "empty":
        (work / FRULE).write_text(" \n", encoding="utf-8")
    elif case == "binary":
        (work / FDOC).write_bytes(b"\xff\xfe")
    elif case == "too_large":
        (work / FRULE).write_bytes(b"x" * (nodes.MAX_FEATURE_BYTES + 1))
    else:
        (work / FRULE).unlink()
        (work / "기준").rmdir()
        (work / "기준").write_text("x", encoding="utf-8")
    for discard in (False, True):
        res = await commit(repo, ws, discard=discard)
        assert res["scope_violation"] and not res["committed"] and res["violating_files"]
    assert git(repo, "rev-parse", "HEAD") == head and git(repo, "status", "--porcelain") == ""


@pytest.mark.asyncio
async def test_scoped_run_changes_only_admitted_lines_of_existing_files(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path)
    root = tmp_path / "root"
    base = git(repo, "rev-parse", "HEAD")
    plan = {
        "mode": "focused",
        "base_commit": base,
        "edits": [{"path": f"spec/{FDIR}/{FRULE}", "start": 6, "end": 6, "issue": "한도 변경"}],
        "verify": {FID: "확인"},
    }
    state = make_state(repo, run_detail=True, scope=plan)
    hc = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"},
                     on_send=responder(root, state, "detail", detail_result()))
    await nodes.run_feature_detail(state, hc=hc, root=root)
    prompt = prompt_of(root, state, "detail", 1)
    assert f"`spec/{FDIR}/<name>` is `work/<name>`" in prompt
    assert "Create, rename and delete NO file" in prompt and "Move nothing between files" in prompt

    admitted = {**TREE, FRULE: TREE[FRULE].replace("최대 20개.", "최대 30개.")}
    rejected = {
        "new": {**admitted, "기준/기준-2-02-추가.md": rule_doc("기준-2-02", "추가", "추가.")},
        "removed": {k: v for k, v in TREE.items() if k != FRULE},
        "unadmitted": {**admitted, FDOC: TREE[FDOC] + "x\n"},
        "outside_range": {**TREE, FRULE: TREE[FRULE].replace("# 기준-2-01: 한도", "# 기준-2-01: 바뀐 제목")},
    }
    for label, files in rejected.items():
        res = await commit(repo, tree_workspace(tmp_path / label, files), node="detail", scope=plan)
        assert res["scope_violation"] and not res["committed"] and res["violation_detail"], label
    assert git(repo, "rev-parse", "HEAD") == base and git(repo, "status", "--porcelain") == ""
    res = await commit(repo, tree_workspace(tmp_path / "ok", admitted), node="detail", scope=plan)
    assert res["committed"] and git(repo, "-c", "core.quotePath=false", "diff", "--name-only", base, "HEAD").endswith(FRULE)


# --- structure check after a writer (code-raised `gate` findings) --------------------


async def structure_review(
    tmp_path: Path, fake_hc_cls: type[Any], repo: Path, base: str, label: str, **extra: Any
) -> tuple[dict[str, Any], str]:
    """A review of the committed HEAD whose model verdict is `pass`."""
    root = tmp_path / "root"
    state = make_state(repo, workflow_id=f"wf-structure-{label}", base_commit=base, **extra)
    round_num = int(state["reviews"]) + 1
    hc = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                     on_send=responder(root, state, "feature_review", review_result(), round_num=round_num))
    out = await nodes.run_feature_review(state, hc=hc, root=root)
    return out, prompt_of(root, state, "feature_review", round_num)


@pytest.mark.asyncio
async def test_unlinked_rule_file_blocks_a_pass_and_reaches_the_next_writers(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path)
    root = tmp_path / "root"
    base = git(repo, "rev-parse", "HEAD")
    extra_rule = "기준/기준-2-02-추가.md"
    broken = {**TREE, extra_rule: rule_doc("기준-2-02", "추가", "추가 규칙.")}
    assert (await commit(repo, tree_workspace(tmp_path, broken), node="detail"))["committed"]

    state = make_state(repo, base_commit=base)
    hc = fake_hc_cls(boot_status={"app": "pi", "state": "idle"},
                     on_send=responder(root, state, "find_fix", FIND_RESULT))
    await nodes.run_feature_find_fix(state, hc=hc, root=root)
    prompt = prompt_of(root, state, "find_fix", 1)
    expected = f"Structure check: work/{extra_rule}: not reachable from spec/개요.md"
    assert "## Structure check failures" in prompt and expected in prompt
    assert "report each as a `high` issue" in prompt
    ws = nodes.node_workspace(state["workflow_id"], "find_fix", 1, root=root)
    assert expected in (ws.root / "ctx" / "findings.json").read_text(encoding="utf-8")

    out, _ = await structure_review(tmp_path, fake_hc_cls, repo, base, "first")
    assert out["verdict"] == "fail" and out["verified_commit"] == ""
    assert out["findings"] == [{"severity": "high", "requirement": "none", "kind": "gate", "text": expected}]
    assert out["node_log"][-1]["verdict"] == "fail" and "구조 검사" in out["summary"]

    again, prompt = await structure_review(
        tmp_path, fake_hc_cls, repo, base, "again", reviews=1, findings=out["findings"])
    assert expected not in prompt and again["verdict"] == "fail" and again["findings"] == out["findings"]

    linked = {**broken, FREQ: TREE[FREQ] + f"\n[추가]({extra_rule})\n"}
    assert (await commit(repo, tree_workspace(tmp_path / "2", linked), node="fix"))["committed"]
    fixed, _ = await structure_review(
        tmp_path, fake_hc_cls, repo, base, "fixed", reviews=1, findings=out["findings"])
    assert fixed["verdict"] == "pass" and fixed["findings"] == []
    assert fixed["verified_commit"] == git(repo, "rev-parse", "HEAD")


@pytest.mark.asyncio
async def test_renamed_linked_rule_file_reports_only_the_feature_nodes(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path)
    auth_req = repo / PROJECT / "spec/기능/1-인증/REQ-100-인증.md"
    auth_req.write_text(auth_req.read_text() + f"\n[한도](../2-검색/{FRULE})\n", encoding="utf-8")
    git(repo, "commit", "-am", "other feature link")
    base = git(repo, "rev-parse", "HEAD")
    new_rule = "기준/기준-2-01-최대.md"
    renamed = {name: text for name, text in TREE.items() if name != FRULE}
    renamed[new_rule] = TREE[FRULE]

    assert (await commit(repo, tree_workspace(tmp_path, renamed), node="detail"))["committed"]
    out, _ = await structure_review(tmp_path, fake_hc_cls, repo, base, "stale-link")
    texts = [item["text"] for item in out["findings"]]
    assert out["verdict"] == "fail" and {item["kind"] for item in out["findings"]} == {"gate"}
    assert any(text.startswith(f"Structure check: work/{FREQ}:") and f"broken link: {FRULE}" in text
               for text in texts), texts
    assert any(f"work/{new_rule}: not reachable" in text for text in texts), texts

    renamed[FREQ] = TREE[FREQ].replace(FRULE, new_rule)
    renamed[FDOC] = TREE[FDOC].replace(FRULE, new_rule)
    assert (await commit(repo, tree_workspace(tmp_path / "2", renamed), node="fix"))["committed"]
    out, _ = await structure_review(tmp_path, fake_hc_cls, repo, base, "outside-link")
    assert out["verdict"] == "pass" and out["findings"] == []
    assert any("REQ-100-인증.md:" in failure and FRULE in failure
               for failure in specs.outline_check(repo / PROJECT))


@pytest.mark.asyncio
async def test_graph_failures_of_the_feature_block_a_pass_even_if_already_present(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path)
    req_file = repo / PROJECT / "spec" / FDIR / FREQ
    old = TREE[FREQ] + "\n[없음](기준/기준-2-09-없음.md)\n"
    req_file.write_text(old, encoding="utf-8")
    git(repo, "commit", "-am", "already broken")
    base = git(repo, "rev-parse", "HEAD")
    assert specs.outline_check(repo / PROJECT)

    shifted = {**TREE, FREQ: old.replace("# REQ-200: 검색 기본\n", "# REQ-200: 검색 기본\n\n새 줄.\n", 1)}
    assert (await commit(repo, tree_workspace(tmp_path, shifted), node="detail"))["committed"]
    out, _ = await structure_review(tmp_path, fake_hc_cls, repo, base, "shifted")
    assert out["verdict"] == "fail" and len(out["findings"]) == 1
    assert "broken link: 기준/기준-2-09-없음.md" in out["findings"][0]["text"]

    doubled = {**shifted, FREQ: shifted[FREQ] + "\n[또](기준/기준-2-09-없음.md)\n"}
    assert (await commit(repo, tree_workspace(tmp_path / "2", doubled), node="fix"))["committed"]
    out, _ = await structure_review(tmp_path, fake_hc_cls, repo, base, "doubled")
    assert out["verdict"] == "fail" and len(out["findings"]) == 2


@pytest.mark.asyncio
async def test_valid_graph_does_not_create_fixable_failures_in_writer_prompts(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path)
    root = tmp_path / "root"
    _, review = await structure_review(
        tmp_path, fake_hc_cls, repo, git(repo, "rev-parse", "HEAD"), "advisory")
    state = make_state(repo)
    hc = fake_hc_cls(boot_status={"app": "pi", "state": "idle"},
                     on_send=responder(root, state, "find_fix", FIND_RESULT))
    await nodes.run_feature_find_fix(state, hc=hc, root=root)
    find = prompt_of(root, state, "find_fix", 1)

    for prompt in (review, find):
        assert GRAPH_SKILL in prompt and "## Layers inside your feature" not in prompt
    assert "## Structure check failures" not in find
