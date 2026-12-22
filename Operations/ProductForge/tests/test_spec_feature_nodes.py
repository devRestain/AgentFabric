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

from productforge import executors as ex
from productforge import spec_feature_graph as graph, spec_feature_nodes as nodes, spec_v2_workflows, specs
from productforge.models import SpecFeatureInput, SpecFeatureState
from productforge.spec_v2_activities import feature_reference_tree_activity

PROJECT = "demo"
FID = "search"
HEAD_SUMMARY = "작업을 마쳤습니다."

INDEX_LEGACY = """# demo

## 기능 지도

| 기능 | 파일 | REQ 대역 | 설명 |
|---|---|---|---|
| `auth` | [auth](features/auth.md) | REQ-100..REQ-199 | 인증 |
| `search` | [search](features/search.md) | REQ-200..REQ-299 | 검색 |

## 공유 계약

모든 오류는 공통 형식을 따른다.

## 설계 선택

비공개 설계 메모.
"""

INDEX_SPLIT = INDEX_LEGACY.split("## 공유 계약")[0] + "\n자세한 계약은 [contracts](contracts.md)를 본다.\n"
CONTRACTS_SPLIT = "# 계약\n\n## 공유 계약\n\n분리된 계약 문장.\n"

FEATURE_SKELETON = (
    "# 검색\n\n## REQ-200: 검색 기본\n\n검색은 결과 목록을 돌려준다.\n"
)
FEATURE_DETAILED = (
    "# 검색\n\n## REQ-200: 검색 기본\n- AC-200-1: 결과를 돌려준다.\n  - Verify: `true`\n"
)
FEATURE_GAP = "# 검색\n\n## REQ-200: 검색 기본\n- AC-200-1: 결과를 돌려준다.\n"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


def make_repo(tmp_path: Path, *, layout: str = "legacy", search_text: str = FEATURE_DETAILED) -> Path:
    repo = tmp_path / "specs"
    repo.mkdir(parents=True)
    git(repo, "init", "-b", "wt-demo")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "t@example.invalid")
    project = repo / PROJECT
    (project / "spec" / "features").mkdir(parents=True)
    (project / "directions").mkdir()
    (project / "questions").mkdir()
    (project / "decisions").mkdir()
    (project / "brief.md").write_text("# 개요\n비공개 요약\n", encoding="utf-8")
    index = INDEX_LEGACY if layout == "legacy" else INDEX_SPLIT
    (project / "spec" / "index.md").write_text(index, encoding="utf-8")
    if layout == "split":
        (project / "spec" / "contracts.md").write_text(CONTRACTS_SPLIT, encoding="utf-8")
    (project / "spec" / "ontology.md").write_text("# 용어\n\n## 용어\n- 항목: 단위\n", encoding="utf-8")
    (project / "spec" / "features" / "auth.md").write_text("# 인증 비밀\n\n## REQ-100: 인증\n", encoding="utf-8")
    (project / "spec" / "features" / "search.md").write_text(search_text, encoding="utf-8")
    (project / "directions" / "D-3.md").write_text(
        "---\nkind: adjust\nstatus: queued\nrecorded_by: blacksmith\ndate: 2026-12-04T00:02:00Z\n---\n"
        "## User words\n빈 검색어는 빈 목록을 돌려주세요.\n\n## Directives\n"
        "- D1: 빈 검색어 입력 시 빈 목록을 돌려준다.\n- D2: 결과는 최대 20개다.\n",
        encoding="utf-8",
    )
    (project / "questions" / "Q-1.md").write_text(
        "---\nblocking: true\nrequirement: REQ-210\nraised_by: spec_issue_review\nstatus: answered\n"
        "answer: 로컬 저장소만 쓴다\n---\n저장 위치는 어디인가?\n",
        encoding="utf-8",
    )
    (project / "decisions" / "ADR-1.md").write_text(
        "---\nstatus: accepted\ncontext: 저장 위치\ndecision: 로컬\nconsequences: 없음\n"
        "source_question: ../questions/Q-1.md\n---\n# ADR-1: 로컬 저장\n",
        encoding="utf-8",
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "init")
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
        "outline_approval": "D-2",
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
            (ws.work_dir / f"{FID}.md").write_text(new_text, encoding="utf-8")
        ws.result_path.write_text(json.dumps(result), encoding="utf-8")

    return on_send


def prompt_of(root: Path, state: SpecFeatureState, node: str, round_num: int) -> str:
    run = root / "States" / "Operations" / "productforge" / "runs" / state["workflow_id"]
    return (run / "prompts" / f"{node}_r{round_num}.md").read_text(encoding="utf-8")


# --- pure rules ----------------------------------------------------------------------------


def issue(n: int, severity: str, status: str = "open") -> dict[str, Any]:
    return {"id": f"ISS-{n}", "severity": severity, "requirement": "REQ-200", "text": "x", "status": status}


def test_issue_cap_never_drops_a_high_and_fills_with_mediums_only() -> None:
    issues = [issue(1, "low"), issue(2, "medium"), issue(3, "high"), issue(4, "medium"), issue(5, "high"), issue(6, "medium")]
    kept, dropped = nodes.apply_issue_cap(issues, 3)
    assert [i["id"] for i in kept] == ["ISS-3", "ISS-5", "ISS-2"]  # highs first, then mediums by reported order
    assert dropped == {"low": 1, "medium": 2}
    # Highs are kept even beyond the cap; mediums then get no room.
    many_high = [issue(n, "high") for n in range(1, 8)] + [issue(9, "medium")]
    kept, dropped = nodes.apply_issue_cap(many_high, 5)
    assert len(kept) == 7 and all(i["severity"] == "high" for i in kept)
    assert dropped == {"low": 0, "medium": 1}
    kept, _ = nodes.apply_issue_cap([issue(1, "medium")], 0)  # invalid cap falls back to the default
    assert len(kept) == 1
    assert nodes.apply_issue_cap([issue(1, "low")], 10) == ([], {"low": 1, "medium": 0})


def test_adjustment_status_aggregates_per_direction_and_missing_reports_are_not_applied() -> None:
    directives = {"D-3": ["D-3/D1", "D-3/D2"], "D-4": ["D-4/D1"]}
    reported = [
        {"directive": "D-3/D1", "status": "applied", "reason": "반영"},
        {"directive": "D-3/D2", "status": "not_needed", "reason": "해당 없음"},
        {"directive": "D-4/D1", "status": "not_needed", "reason": "이미 있음"},
    ]
    statuses, entries = nodes.aggregate_adjustments(directives, reported)
    assert statuses == {"D-3": "applied", "D-4": "not_needed"}
    assert [e["reason"] for e in entries] == ["반영", "해당 없음", "이미 있음"]
    statuses, entries = nodes.aggregate_adjustments(directives, reported[:1])
    assert statuses == {"D-3": "not_applied", "D-4": "not_applied"}
    assert entries[1]["status"] == "not_applied" and entries[1]["reason"]
    mixed = [{"directive": "D-3/D1", "status": "not_applied", "reason": "충돌"}, *reported[1:]]
    assert nodes.aggregate_adjustments(directives, mixed)[0]["D-3"] == "not_applied"


# --- workspace + detail --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_first_detail_runs_in_its_own_working_folder(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path, search_text=FEATURE_SKELETON)
    root = tmp_path / "root"
    state = make_state(repo, run_detail=True, first_detail=True, detail_reasons=["첫 상세 작성"],
                       adjustments=["D-3"], decisions=["ADR-1"])
    hc = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"},
                     on_send=writer(root, state, "detail", 1, detail_result(
                         adjustments=[{"directive": "D-3/D1", "status": "applied", "reason": "AC에 반영"},
                                      {"directive": "D-3/D2", "status": "not_needed", "reason": "이 기능 범위가 아님"}],
                         findings_status=[], outline_proposals=["공유 용어 추가"]), FEATURE_DETAILED))
    out = await nodes.run_feature_detail(state, hc=hc, root=root)

    ws = nodes.node_workspace(state["workflow_id"], "detail", 1, root=root)
    assert ws.root.parent.name == "workspace"
    # The pane starts in the working folder with the plain registry argv (no wrapper).
    assert launches[0]["cwd"] == ws.root and hc.launched[0][1] == ws.root
    assert launches[0]["command"] == list(ex.resolve("spec_draft_full").argv) and launches[0]["command"][0] == "agy"

    tree = launches[0]["tree"]
    assert "work/search.md" in tree and "ctx/contracts.md" in tree and "ctx/ontology.md" in tree
    assert "ctx/feature.json" in tree and "ctx/directions.md" in tree and "ctx/decisions.md" in tree
    assert "source" not in tree
    everything = "\n".join(
        p.read_text(encoding="utf-8") for p in ws.root.rglob("*") if p.is_file() and p.suffix in {".md", ".json"} and "result" not in p.parts
    )
    assert "인증 비밀" not in everything  # no other feature
    assert "비공개 설계 메모" not in everything and "비공개 요약" not in everything  # no index body, no brief
    assert not any(".git" in part for p in ws.root.rglob("*") for part in p.parts)
    assert "모든 오류는 공통 형식을 따른다." in (ws.root / "ctx" / "contracts.md").read_text(encoding="utf-8")
    assert "# demo" not in (ws.root / "ctx" / "contracts.md").read_text(encoding="utf-8")

    prompt = prompt_of(root, state, "detail", 1)
    assert nodes.IMPROVEMENT_OPENING not in prompt and "first Detail" in prompt
    assert "D-3/D1: 빈 검색어 입력 시 빈 목록을 돌려준다." in prompt and "ADR-1" in prompt
    assert "로컬 저장소만 쓴다" in prompt and "Target source" not in prompt
    assert "인증 비밀" not in prompt and "비공개" not in prompt
    assert str(repo) not in prompt  # only workspace paths

    assert out["workspace"] == str(ws.root) and out["detail_ran"] is True
    assert out["adjustment_status"] == {"D-3": "applied"}
    assert out["adjustment_reasons"]["D-3/D2"] == "이 기능 범위가 아님"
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
    state = make_state(repo, run_detail=True, detail_reasons=["이전 지적 반영", "ADR-1 반영", "AC/Verify 보완"],
                       carried_findings=carried, decisions=["ADR-1"])
    hc = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"},
                     on_send=writer(root, state, "detail", 1, detail_result(
                         findings_status=[{"requirement": "REQ-200", "status": "applied", "note": "반영함"}]), FEATURE_DETAILED))
    out = await nodes.run_feature_detail(state, hc=hc, root=root)
    prompt = prompt_of(root, state, "detail", 1)
    assert prompt.count(nodes.IMPROVEMENT_OPENING) == 1
    assert "- 이전 지적 반영" in prompt and "- ADR-1 반영" in prompt
    assert "빈 검색어 처리 누락" in prompt and "기능 없는 지적" in prompt and "다른 기능 지적" not in prompt
    assert "ADR-1 (answers Q-1, REQ-210)" in prompt
    assert "Secondary work: AC/Verify gaps" in prompt and "lack an `AC-<n>-<m>`" in prompt
    assert "Do NOT re-inspect" in prompt
    assert out["findings_status"] == [
        {"feature": "search", "requirement": "REQ-200", "status": "applied", "note": "반영함"}
    ]
    assert out["adjustment_status"] == {}
    findings = json.loads((nodes.node_workspace(state["workflow_id"], "detail", 1, root=root).root / "ctx" / "findings.json").read_text(encoding="utf-8"))
    assert [f["text"] for f in findings] == ["빈 검색어 처리 누락", "기능 없는 지적"]


@pytest.mark.asyncio
async def test_legacy_and_split_layouts_give_only_the_shared_contract_section(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    for layout, expected, absent in (("legacy", "모든 오류는 공통 형식을 따른다.", "설계 선택"),
                                     ("split", "분리된 계약 문장.", "# 계약")):
        repo = make_repo(tmp_path / layout, layout=layout)
        (tmp_path / layout / "root").mkdir(parents=True)
        root = tmp_path / layout / "root"
        state = make_state(repo, run_detail=True, first_detail=True)
        hc = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"},
                         on_send=writer(root, state, "detail", 1, detail_result(), None))
        await nodes.run_feature_detail(state, hc=hc, root=root)
        text = (nodes.node_workspace(state["workflow_id"], "detail", 1, root=root).root / "ctx" / "contracts.md").read_text(encoding="utf-8")
        assert expected in text and absent not in text and "기능 지도" not in text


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
    # `sources` is a subset of what the node was given; a request never widens access.
    assert out["sources"] == ["src/a.py"] and out["evidence_requests"] == ["src/b.py"]

    (ws.root / "source/src/a.py").unlink()
    # Retrying a completed node cannot adopt its result against a different staged file set.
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
    (repo / PROJECT / "spec" / "features" / "search.md").write_text(FEATURE_DETAILED, encoding="utf-8")
    git(repo, "commit", "-am", "edit")
    head = git(repo, "rev-parse", "HEAD")

    # no baseline: first review is full-file; the full-review commit becomes the diff base.
    state = make_state(repo, base_commit=baseline, issues=[issue(1, "medium", "fixed")])
    hc = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                     on_send=writer(root, state, "feature_review", 1, review_result(), None))
    out = await nodes.run_feature_review(state, hc=hc, root=root)
    assert out["review_modes"] == ["full"] and out["reviewed_commit"] == head
    assert out["verified_commit"] == head and out["diff_base"] == head and out["reviews"] == 1
    ws = nodes.node_workspace(state["workflow_id"], "feature_review", 1, root=root)
    assert "ctx/review.diff" not in launches[-1]["tree"]
    assert (ws.work_dir / "search.md").read_text(encoding="utf-8") == FEATURE_DETAILED
    assert "Review mode: FULL FILE" in prompt_of(root, state, "feature_review", 1)

    # with a baseline (no Detail in this loop): diff mode, an exact diff of the file at the baseline.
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
    assert "work/search.md" in diff and PROJECT + "/spec" not in diff
    prompt = prompt_of(root, state2, "feature_review", 1)
    assert "Review mode: DIFF" in prompt and "preexisting_high" in prompt and "+1 -0 lines" in prompt

    # an unknown diff base falls back to a full-file review.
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
    (repo / PROJECT / "spec" / "features" / "search.md").write_text(FEATURE_DETAILED + "\n수정 1\n", encoding="utf-8")
    git(repo, "commit", "-am", "fix1")
    findings = [{"severity": "medium", "requirement": "REQ-200", "text": "열린 지적"}]
    state = make_state(repo, reviews=1, diff_base=full_head, findings=findings, review_modes=["full"])
    hc = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                     on_send=writer(root, state, "feature_review", 2, review_result(), None))
    out = await nodes.run_feature_review(state, hc=hc, root=root)
    assert out["reviews"] == 2 and out["review_modes"] == ["full", "diff"] and out["diff_base"] == full_head
    prompt = prompt_of(root, state, "feature_review", 2)
    assert "열린 지적" in prompt and "Open findings of your previous review" in prompt and "Review 2/5" in prompt
    # A rerun of the same Activity attempt derives the same review number: retries never count.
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
    (ws.work_dir / "search.md").write_text("미완성 편집", encoding="utf-8")
    (ws.work_dir / "stray.txt").write_text("x", encoding="utf-8")
    ws.result_path.parent.mkdir()
    # a stale half edit without a valid result is rebuilt from Git on the next attempt
    hc._on_send = writer(root, state, "find_fix", 1, result, None)
    await nodes.run_feature_find_fix(state, hc=hc, root=root)
    assert (ws.work_dir / "search.md").read_text(encoding="utf-8") == FEATURE_DETAILED
    assert not (ws.work_dir / "stray.txt").exists()
    # a valid result is adopted without rebuilding or launching again
    launched = len(hc.launched)
    (ws.work_dir / "search.md").write_text("작성된 편집", encoding="utf-8")
    ws.result_path.write_text(json.dumps(result), encoding="utf-8")
    await nodes.run_feature_find_fix(state, hc=hc, root=root)
    assert len(hc.launched) == launched and (ws.work_dir / "search.md").read_text(encoding="utf-8") == "작성된 편집"


# --- copy-back and commit ------------------------------------------------------------------


def workspace_with(tmp_path: Path, text: str | None, *, extra: dict[str, str] | None = None) -> Path:
    ws = tmp_path / "ws"
    (ws / "work").mkdir(parents=True)
    if text is not None:
        (ws / "work" / f"{FID}.md").write_text(text, encoding="utf-8")
    for name, body in (extra or {}).items():
        (ws / "work" / name).write_text(body, encoding="utf-8")
    return ws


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
    assert git(repo, "diff", "--name-only", "HEAD~1", "HEAD") == f"{PROJECT}/spec/features/{FID}.md"
    assert res["commit"] == git(repo, "rev-parse", "HEAD")
    # no round -> no suffix; identical retry creates no second commit
    again = await commit(repo, ws, node="find_fix")
    assert not again["committed"] and again["commit"] == res["commit"]
    ws2 = workspace_with(tmp_path / "w2", FEATURE_DETAILED + "\n수정\n\n또\n")
    await commit(repo, ws2, node="detail")
    assert git(repo, "log", "-1", "--format=%s") == "spec(demo): detail search c2"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["extra_file", "missing", "symlink", "empty", "binary", "subdir"])
async def test_copy_back_reports_scope_violations_without_committing(tmp_path: Path, case: str) -> None:
    repo = make_repo(tmp_path)
    head = git(repo, "rev-parse", "HEAD")
    if case == "extra_file":
        ws = workspace_with(tmp_path, FEATURE_DETAILED + "x", extra={"auth.md": "침범"})
    elif case == "missing":
        ws = workspace_with(tmp_path, None)
    elif case == "empty":
        ws = workspace_with(tmp_path, "  \n")
    elif case == "binary":
        ws = workspace_with(tmp_path, None)
        (ws / "work" / f"{FID}.md").write_bytes(b"\xff\xfe\x00")
    elif case == "subdir":
        ws = workspace_with(tmp_path, FEATURE_DETAILED + "x")
        (ws / "work" / "nested").mkdir()
    else:
        ws = workspace_with(tmp_path, None)
        (tmp_path / "secret.md").write_text("비밀", encoding="utf-8")
        os.symlink(tmp_path / "secret.md", ws / "work" / f"{FID}.md")
    res = await commit(repo, ws)
    assert res["scope_violation"] and not res["committed"] and res["violating_files"]
    assert git(repo, "rev-parse", "HEAD") == head and git(repo, "status", "--porcelain") == ""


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
    (repo / PROJECT / "brief.md").write_text("바뀜", encoding="utf-8")
    with pytest.raises(RuntimeError, match="unexpected changes"):
        await commit(repo, workspace_with(tmp_path, FEATURE_DETAILED + "\n수정\n"))
    git(repo, "checkout", "--", f"{PROJECT}/brief.md")
    # crash after the copy but before the commit: the feature file is already dirty with the same text
    (repo / PROJECT / "spec" / "features" / f"{FID}.md").write_text(FEATURE_DETAILED + "\n수정\n", encoding="utf-8")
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
        (ws.work_dir / f"{FID}.md").write_text("자체 수정", encoding="utf-8")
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
    assert not nodes.review_pin_path(ws).is_relative_to(ws.root)  # trusted record, not in the working folder

    # Same HEAD and inputs (an Activity retry): the earlier valid result is adopted, nothing launches.
    same = fake_hc_cls(boot_status={"app": "claude", "state": "idle"})
    assert (await nodes.run_feature_review(state, hc=same, root=root))["verified_commit"] == old_head
    assert same.launched == [] and same.sent == []

    # HEAD moves between attempts while the feature file stays byte-identical.
    git(repo, "commit", "--allow-empty", "-m", "drift")
    new_head = git(repo, "rev-parse", "HEAD")
    assert new_head != old_head
    retry = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                        on_send=writer(root, state, "feature_review", 1, review_result("fail", [
                            {"severity": "medium", "requirement": "REQ-200", "text": "새 검토 지적"}]), None))
    out = await nodes.run_feature_review(state, hc=retry, root=root)
    assert len(retry.launched) == 1  # the old pass was discarded and the review relaunched
    assert out["verdict"] == "fail" and out["verified_commit"] == "" and out["reviewed_commit"] == new_head
    assert json.loads(nodes.review_pin_path(ws).read_text(encoding="utf-8"))["head"] == new_head

    # A passing relaunch reports the pinned (new) SHA, never the older one.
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

    # Different review input (same HEAD, other reported issue) is another digest: relaunch.
    changed = {**state, "issues": [issue(2, "high", "open")]}
    again = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                        on_send=writer(root, state, "feature_review", 1, review_result(), None))
    await nodes.run_feature_review(changed, hc=again, root=root)  # type: ignore[arg-type]
    assert len(again.launched) == 1

    # A result with no pin record cannot be proven to match these inputs: relaunch as well.
    nodes.review_pin_path(ws).unlink()
    assert ws.result_path.is_file()
    unpinned = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                           on_send=writer(root, state, "feature_review", 1, review_result(), None))
    await nodes.run_feature_review(changed, hc=unpinned, root=root)  # type: ignore[arg-type]
    assert len(unpinned.launched) == 1

    # A live pane reviewing an older HEAD is killed, not reattached.
    git(repo, "commit", "--allow-empty", "-m", "drift")
    pane = ws.pane
    live = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                       initial_pane={"name": pane, "address": "t1", "state": "live",
                                     "status": {"app": "claude", "state": "working"}, "turn": 1},
                       on_send=writer(root, state, "feature_review", 1, review_result(), None))
    await nodes.run_feature_review(changed, hc=live, root=root)  # type: ignore[arg-type]
    assert pane in live.killed and len(live.launched) == 1


@pytest.mark.asyncio
async def test_isolated_nodes_receive_the_accepted_adr_text_never_a_pointer_to_a_missing_file(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_repo(tmp_path)
    root = tmp_path / "root"
    project = repo / PROJECT
    # ADR-2 is accepted but its question carries no recorded answer: the ADR text must carry it.
    (project / "questions" / "Q-2.md").write_text(
        "---\nblocking: true\nrequirement: REQ-220\nraised_by: spec_issue_review\nstatus: open\n"
        "answer: null\n---\n검색 결과 정렬 기준은?\n", encoding="utf-8")
    (project / "decisions" / "ADR-2.md").write_text(
        "---\nstatus: accepted\ncontext: 정렬 기준 불명확\ndecision: 최신순으로 정렬한다\n"
        "consequences: 인기순은 제공하지 않는다\nsource_question: ../questions/Q-2.md\n---\n# ADR-2: 정렬\n",
        encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "adr")

    text = nodes.format_decisions_context(project, ["ADR-1", "ADR-2"], (200, 299))
    for expected in ("ADR-1 (answers Q-1, REQ-210)", "Owner answer: 로컬 저장소만 쓴다", "Decision context: 저장 위치",
                     "Decision: 로컬", "Consequences: 없음",
                     "ADR-2 (answers Q-2, REQ-220)", "Question: 검색 결과 정렬 기준은?",
                     "Decision context: 정렬 기준 불명확", "Decision: 최신순으로 정렬한다",
                     "Consequences: 인기순은 제공하지 않는다"):
        assert expected in text, expected
    assert "see the decision record" not in text and "decisions/ADR" not in text
    assert text.count("Owner answer:") == 1  # an unanswered question shows no empty answer line

    for node, run in (("detail", nodes.run_feature_detail), ("find_fix", nodes.run_feature_find_fix),
                      ("feature_review", nodes.run_feature_review)):
        extra = {"run_detail": True} if node == "detail" else {}
        extra["issues"] = [issue(1, "medium", "fixed")] if node == "feature_review" else []
        state = make_state(repo, workflow_id=f"wf-adr-{node}", decisions=["ADR-2"], **extra)
        result = {"detail": detail_result(), "find_fix": {"summary": HEAD_SUMMARY, "issues": [], "needs_human": False,
                                                             "questions": []},
                  "feature_review": review_result()}[node]
        hc = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"},
                         on_send=writer(root, state, node, 1, result, None))
        await run(state, hc=hc, root=root)
        ws = nodes.node_workspace(state["workflow_id"], node, 1, root=root)
        ctx_text = (ws.root / "ctx" / "decisions.md").read_text(encoding="utf-8")
        assert "Decision: 최신순으로 정렬한다" in ctx_text and "Consequences: 인기순은 제공하지 않는다" in ctx_text
        assert "최신순으로 정렬한다" in prompt_of(root, state, node, 1)
        assert not (ws.root / "decisions").exists()


# --- scoped runs (`focused`, `micro`, review-only) -----------------------------------------

FEATURE_CRLF = (
    "# 검색\r\n"
    "\r\n"
    "## REQ-200: 검색 기본\r\n"
    "- AC-200-1: 결과를 돌려준다.\r\n"
    "  - Verify: `true`\r\n"
    "\r\n"
    "## REQ-201: 정렬\r\n"
    "- AC-201-1: 최신순으로 정렬한다.\r\n"
    "  - Verify: `true`\r\n"
).encode("utf-8")


def _git_bytes(cwd: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True).stdout


def _make_crlf_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = make_repo(tmp_path)
    (repo / PROJECT / "spec" / "features" / f"{FID}.md").write_bytes(FEATURE_CRLF)
    git(repo, "add", f"{PROJECT}/spec/features/{FID}.md")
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
            {"path": f"spec/features/{FID}.md", "start": 4, "end": 5, "issue": "승인된 검색 검증 보완"},
            {"path": "spec/features/auth.md", "start": 1, "end": 2, "issue": "다른 기능 비노출 이슈"},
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
    assert (ws.work_dir / f"{FID}.md").read_bytes() == FEATURE_CRLF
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

    # Review-only scope (no edits for this feature) refuses Detail without launching a pane.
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
            "edits": [{"path": f"spec/features/{FID}.md", "start": 4, "end": 5, "issue": "보완"}],
            "verify": {FID: "확인"},
        }
        state = make_state(repo, workflow_id=f"wf-ff-{mode}", base_commit=base, scope=plan)
        hc = fake_hc_cls(boot_status={"app": "pi", "state": "idle"})
        with pytest.raises(ValueError, match="find_fix is not permitted"):
            await nodes.run_feature_find_fix(state, hc=hc, root=root)
        assert hc.launched == []

    # Review-only focused and micro scopes refuse `fix` without launching a pane.
    for label, plan in (
        ("review-only", {"mode": "focused", "base_commit": base, "edits": [], "verify": {FID: "검토만"}}),
        (
            "micro",
            {
                "mode": "micro",
                "base_commit": base,
                "edits": [{"path": f"spec/features/{FID}.md", "start": 4, "end": 5, "issue": "보완"}],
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

    # Focused scope WITH edit allowance permits `fix` and prompts strict admitted boundary.
    allowed_plan = {
        "mode": "focused",
        "base_commit": base,
        "edits": [
            {"path": f"spec/features/{FID}.md", "start": 4, "end": 5, "issue": "승인된 수정"},
            {"path": "spec/features/auth.md", "start": 1, "end": 2, "issue": "타 기능 수정"},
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

    # Review-only child with empty diff (HEAD == scope.base_commit).
    ro_plan = {
        "mode": "focused",
        "base_commit": base,
        "edits": [],
        "verify": {FID: "공유 계약 오류 형식 변경", "auth": "비노출 사유"},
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
    assert (ws.work_dir / f"{FID}.md").read_bytes() == FEATURE_CRLF
    scope_ctx = json.loads((ws.root / "ctx" / "scope.json").read_text(encoding="utf-8"))
    assert scope_ctx["review_only"] is True and scope_ctx["can_fix"] is False
    assert scope_ctx["verify_reason"] == "공유 계약 오류 형식 변경"
    prompt = prompt_of(root, ro_state, "feature_review", 1)
    assert "Review mode: SCOPED DIFF" in prompt and "no change (empty diff)" in prompt
    assert "공유 계약 오류 형식 변경" in prompt and "비노출 사유" not in prompt
    assert "REVIEW-ONLY" in prompt and "REPORT IT ONLY" in prompt
    assert "Review 1/1" in prompt
    assert "ISS-1" not in prompt and "비승인 지적" not in prompt
    pin = json.loads(nodes.review_pin_path(ws).read_text(encoding="utf-8"))
    assert pin["head"] == base and pin["digest"].startswith("sha256:")

    # Changing the verify reason invalidates the cached review pin and forces a relaunch.
    changed_ro = {**ro_state, "scope": {**ro_plan, "verify": {FID: "다른 공유 계약 변경"}}}
    hc_relaunch = fake_hc_cls(
        boot_status={"app": "claude", "state": "idle"},
        on_send=writer(root, ro_state, "feature_review", 1, review_result(), None),
    )
    await nodes.run_feature_review(changed_ro, hc=hc_relaunch, root=root)  # type: ignore[arg-type]
    assert len(hc_relaunch.launched) == 1

    # Changes already present at scope admission are still reviewed against the prior pass.
    edited_bytes = FEATURE_CRLF.replace(b"`true`\r\n\r\n## REQ-201", b"`pytest -k search`\r\n\r\n## REQ-201")
    (repo / PROJECT / "spec" / "features" / f"{FID}.md").write_bytes(edited_bytes)
    git(repo, "commit", "-am", "detail edit")
    new_head = git(repo, "rev-parse", "HEAD")
    focused_plan = {
        "mode": "micro",
        "base_commit": new_head,
        "edits": [{"path": f"spec/features/{FID}.md", "start": 4, "end": 5, "issue": "검증 명령 구체화"}],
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

    # Tampering with CR/LF bytes during read-only review is caught as scope_violation.
    tamper_state = make_state(
        repo, workflow_id="wf-rev-tamper", base_commit=base, scope=focused_plan
    )
    ws_t = nodes.node_workspace(tamper_state["workflow_id"], "feature_review", 1, root=root)

    def flip_crlf(hc: Any, pane: str, text: str) -> None:
        (ws_t.work_dir / f"{FID}.md").write_bytes(edited_bytes.replace(b"\r\n", b"\n"))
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
        "edits": [{"path": f"spec/features/{FID}.md", "start": 4, "end": 5, "issue": "REQ-200 검증 보완"}],
        "verify": {FID: "확인"},
    }
    calls: list[tuple[str, str, list[dict[str, Any]]]] = []
    real_check = nodes._check_text_scope

    def spy_check(before: str, after: str, edits: list[dict[str, Any]]) -> None:
        calls.append((before, after, list(edits)))
        real_check(before, after, edits)

    monkeypatch.setattr(nodes, "_check_text_scope", spy_check)

    # 1. Valid in-scope CRLF edit in detail commits exact raw CRLF bytes with no silent edits.
    ws1 = tmp_path / "ws1"
    (ws1 / "work").mkdir(parents=True)
    detail_bytes = FEATURE_CRLF.replace(
        "  - Verify: `true`\r\n\r\n## REQ-201".encode("utf-8"),
        "  - Verify: `pytest -k search`\r\n  - 비고: 빈 입력\r\n\r\n## REQ-201".encode("utf-8"),
    )
    (ws1 / "work" / f"{FID}.md").write_bytes(detail_bytes)
    res1 = await commit(repo, ws1, node="detail", scope=plan)
    assert res1["committed"] and not res1["scope_violation"]
    assert _git_bytes(repo, "show", f"HEAD:{PROJECT}/spec/features/{FID}.md") == detail_bytes
    assert (repo / PROJECT / "spec" / "features" / f"{FID}.md").read_bytes() == detail_bytes
    assert calls[-1][0] == FEATURE_CRLF.decode("utf-8") and calls[-1][1] == detail_bytes.decode("utf-8")
    assert "\r\n" in calls[-1][0] and "\r\n" in calls[-1][1]

    # 2. Cumulative valid edit in fix is checked against `scope.base_commit` (NOT HEAD after detail).
    ws2 = tmp_path / "ws2"
    (ws2 / "work").mkdir(parents=True)
    fix_bytes = detail_bytes.replace("빈 입력".encode("utf-8"), "빈 목록".encode("utf-8"))
    (ws2 / "work" / f"{FID}.md").write_bytes(fix_bytes)
    res2 = await commit(repo, ws2, node="fix", round_num=1, scope=plan)
    assert res2["committed"] and not res2["scope_violation"]
    assert calls[-1][0] == FEATURE_CRLF.decode("utf-8")
    assert _git_bytes(repo, "show", f"HEAD:{PROJECT}/spec/features/{FID}.md") == fix_bytes
    head_after_fix = git(repo, "rev-parse", "HEAD")

    # 3. Out-of-scope edit in fix is rejected BEFORE copying to feature worktree or committing.
    ws3 = tmp_path / "ws3"
    (ws3 / "work").mkdir(parents=True)
    bad_bytes = fix_bytes.replace(
        "최신순으로 정렬한다.".encode("utf-8"),
        "무단 변경.".encode("utf-8"),
    )
    (ws3 / "work" / f"{FID}.md").write_bytes(bad_bytes)
    res3 = await commit(repo, ws3, node="fix", round_num=2, scope=plan)
    assert res3["scope_violation"] and not res3["committed"] and res3.get("violation_detail")
    assert git(repo, "rev-parse", "HEAD") == head_after_fix
    assert git(repo, "status", "--porcelain") == ""
    assert (repo / PROJECT / "spec" / "features" / f"{FID}.md").read_bytes() == fix_bytes

    # 4. Review-only scope (no edits for this feature) rejects any write without touching worktree.
    ro_plan = {"mode": "focused", "base_commit": base, "edits": [], "verify": {FID: "검토만"}}
    res_ro = await commit(repo, ws3, node="detail", scope=ro_plan)
    assert res_ro["scope_violation"] and not res_ro["committed"]
    assert git(repo, "rev-parse", "HEAD") == head_after_fix
    assert git(repo, "status", "--porcelain") == ""


# --- layered layout: the feature is a directory --------------------------------------------

LAYERED_DOCS = {
    "index.md": (
        "# 데모\n\n비공개 개요.\n\n- [지도](map.md)\n- [선택](choices.md)\n- [용어](ontology.md)\n"
        "- [계약](contracts/index.md)\n- [배경](background/history.md)\n"
    ),
    "map.md": (
        "# 기능 지도\n\n## 기능 지도\n\n| 기능 | 파일 | REQ 대역 | 설명 |\n|---|---|---|---|\n"
        "| `auth` | [features/auth/index.md](features/auth/index.md) | REQ-100..REQ-199 | 인증 |\n"
        "| `search` | [features/search/index.md](features/search/index.md) | REQ-200..REQ-299 | 검색 |\n"
    ),
    "choices.md": "# 설계 선택\n\n## 설계 선택\n\n비공개 설계 메모.\n",
    "ontology.md": "# 용어\n\n## 용어\n- 항목: 단위\n\n## 관계\n- 항목은 목록에 속한다.\n",
    "contracts/index.md": "# 계약\n\n## 공유 계약\n\n- **오류 형식**: [형식](errors.md)을 따른다.\n",
    "contracts/errors.md": "# 오류\n\n오류 상세 규칙.\n",
    "background/history.md": "# 배경\n\n비공개 배경.\n",
    "features/auth/index.md": "# 인증 비밀\n\n- [요구사항](requirements.md)\n",
    "features/auth/requirements.md": "# 인증 비밀\n\n## REQ-100: 인증\n",
    "features/search/index.md": "# 검색\n\n검색 개요.\n\n- [요구사항](requirements.md)\n",
    "features/search/requirements.md": FEATURE_DETAILED + "\n- [한도](details/limits.md)\n",
    "features/search/details/limits.md": "# 한도\n\n최대 20개.\n",
}
TREE = {name.removeprefix("features/search/"): text for name, text in LAYERED_DOCS.items()
        if name.startswith("features/search/")}


def make_layered_repo(tmp_path: Path) -> Path:
    repo = make_repo(tmp_path)
    spec = repo / PROJECT / "spec"
    for old in ("features/auth.md", "features/search.md"):
        (spec / old).unlink()
    for name, text in LAYERED_DOCS.items():
        (spec / name).parent.mkdir(parents=True, exist_ok=True)
        (spec / name).write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "layered")
    assert specs.outline_check(repo / PROJECT) == []
    return repo


def read_tree(base: Path) -> dict[str, str]:
    return {p.relative_to(base).as_posix(): p.read_text(encoding="utf-8") for p in base.rglob("*") if p.is_file()}


def layered_workspace(tmp_path: Path, files: dict[str, str]) -> Path:
    ws = tmp_path / "lws"
    (ws / "work" / "details").mkdir(parents=True)
    for name, text in files.items():
        (ws / "work" / name).parent.mkdir(parents=True, exist_ok=True)
        (ws / "work" / name).write_text(text, encoding="utf-8")
    return ws


def responder(root: Path, state: SpecFeatureState, node: str, result: dict[str, Any], edit=None, round_num: int = 1):
    ws = nodes.node_workspace(state["workflow_id"], node, round_num, root=root)

    def on_send(hc: Any, pane: str, text: str) -> None:
        if edit is not None:
            edit(ws.work_dir)
        ws.result_path.write_text(json.dumps(result), encoding="utf-8")

    return on_send


FIND_RESULT = {"summary": HEAD_SUMMARY, "issues": [], "needs_human": False, "questions": []}
FIX_RESULT = {"summary": HEAD_SUMMARY, "addressed": [], "needs_human": False, "questions": []}
ADVISORY = "readability of L1/L2 is advisory"
LAYERS = "## Layers inside your feature"


@pytest.mark.asyncio
async def test_managed_nodes_stage_only_task_and_exact_read_only_reference_pins(tmp_path, fake_hc_cls, monkeypatch):
    repo = make_layered_repo(tmp_path)
    base = git(repo, "rev-parse", "HEAD")
    path = "spec/features/auth/details/format.md"
    rel = repo / PROJECT / path
    rel.parent.mkdir()
    rel.write_text("# 참조\n\nempty != null\n", encoding="utf-8")
    auth_req = repo / PROJECT / "spec/features/auth/requirements.md"
    auth_req.write_text(auth_req.read_text() + "\n- [형식](details/format.md)\n")
    git(repo, "add", str(rel), str(auth_req))
    git(repo, "commit", "-m", "verified predecessor")
    verified = git(repo, "rev-parse", "HEAD")
    files = (await feature_reference_tree_activity({"worktree": str(repo), "project": PROJECT,
                                                   "feature": "auth", "commit": verified}))["files"]
    pins = [{"path": name, "commit": verified, "blob": meta["blob"]} for name, meta in files.items()]
    assert path in files and files[path]["size"] == len(rel.read_bytes())
    consumer = repo / PROJECT / "spec/features/search/requirements.md"
    consumer.write_text(consumer.read_text() + "\n- [인증 형식](../auth/details/format.md)\n")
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
    direction = {"id": "I-1-1", "authority": {"kind": "feature", "path": path, "heading": "참조"},
                 "references": [{"path": "rule", "heading": ""}], "rule": "빈 목록을 쓴다.",
                 "changes": [], "resolves": [1], "check": "빈 값 표기를 비교한다.", "needs_owner": False, "question": ""}
    state = make_state(repo, base_commit=base, goal="빈 값 정합성", directives=["D-3/D1"], adjustments=["D-3"],
                       directions=[direction], contract_references=external,
                       references=[*pins, {"path": "Core/rule.json", "commit": external["commit"], "blob": "2" * 40}])
    ctx = await nodes.load_context(state)
    assert any("broken link" in row["text"] for row in await nodes.structure_findings(ctx, base))
    assert await nodes.structure_findings(ctx, base, pins) == []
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
        assert not (workspace / "ctx/references/spec/features/search").exists()
        directives = (workspace / "ctx/directions.md").read_text()
        assert "D-3/D1" in directives and "D-3/D2" not in directives and "User words" not in directives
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
    commit = git(repo, "rev-parse", "HEAD")
    refs = [{"commit": commit, "path": path, "blob": git(repo, "rev-parse", f"HEAD:{PROJECT}/{path}")} for path in paths]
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
async def test_layered_workspace_holds_the_feature_tree_and_contract_details(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_layered_repo(tmp_path)
    root = tmp_path / "root"
    state = make_state(repo, run_detail=True, first_detail=True)
    hc = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"},
                     on_send=responder(root, state, "detail", detail_result()))
    await nodes.run_feature_detail(state, hc=hc, root=root)
    ws = nodes.node_workspace(state["workflow_id"], "detail", 1, root=root)
    assert read_tree(ws.work_dir) == TREE
    contracts = (ws.root / "ctx" / "contracts.md").read_text(encoding="utf-8")
    assert contracts.startswith("## 공유 계약") and "[형식](errors.md)" in contracts
    assert read_tree(ws.root / "ctx" / "contracts") == {"errors.md": LAYERED_DOCS["contracts/errors.md"]}
    assert not (ws.root / "ctx" / "contracts" / "errors.md").stat().st_mode & 0o222
    assert not (ws.root / "ctx" / "background").exists()
    everything = "\n".join(read_tree(ws.root).values())
    assert "비공개" not in everything and "인증 비밀" not in everything
    feature = json.loads((ws.root / "ctx" / "feature.json").read_text(encoding="utf-8"))
    assert feature["band"] == "REQ-200..REQ-299" and feature["requirements"] == ["REQ-200"]

    prompt = prompt_of(root, state, "detail", 1)
    for expected in (LAYERS, "`requirements.md` is an outline skeleton", "`details/<name>.md` files, with the source",
                     "ONLY as `work/details/<name>.md`", "Never delete or rename `work/index.md`",
                     f"{ws.root}/work/details/limits.md", f"{ws.root}/ctx/contracts/errors.md",
                     "Never drop a condition, exception or source"):
        assert expected in prompt, expected
    assert f"work/{FID}.md" not in prompt and ADVISORY not in prompt


@pytest.mark.asyncio
async def test_layer_prompt_sections_appear_only_for_layered_features(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    runs = (
        ("detail", nodes.run_feature_detail, detail_result(), {"run_detail": True}, "antigravity"),
        ("find_fix", nodes.run_feature_find_fix, FIND_RESULT, {}, "pi"),
        ("feature_review", nodes.run_feature_review, review_result(), {}, "claude"),
        ("fix", nodes.run_feature_fix, FIX_RESULT,
         {"reviews": 1, "findings": [{"severity": "medium", "requirement": "REQ-200", "text": "지적"}]}, "pi"),
    )
    expected = {"detail": (True, False), "find_fix": (True, True), "feature_review": (False, True), "fix": (True, False)}
    layered_repo, flat_repo = make_layered_repo(tmp_path / "l"), make_repo(tmp_path / "f")
    root = tmp_path / "root"
    for node, run, result, extra, app in runs:
        for repo, layered in ((layered_repo, True), (flat_repo, False)):
            state = make_state(repo, workflow_id=f"wf-{node}-{int(layered)}", **extra)
            hc = fake_hc_cls(boot_status={"app": app, "state": "idle"},
                             on_send=responder(root, state, node, result))
            await run(state, hc=hc, root=root)
            prompt = prompt_of(root, state, node, 1)
            found = (LAYERS in prompt, ADVISORY in prompt)
            assert found == (expected[node] if layered else (False, False)), (node, layered, found)
            assert (f"work/{FID}.md" in prompt) is (not layered), (node, layered)
            assert ("work/requirements.md" in prompt) is layered, (node, layered)


@pytest.mark.asyncio
async def test_only_layered_improvement_detail_lets_an_adjust_directive_separate_layers(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    layered_repo, flat_repo = make_layered_repo(tmp_path / "l"), make_repo(tmp_path / "f")
    root = tmp_path / "root"
    heading = "### Separating layers (only when an owner adjustment asks)"
    for label, repo, first, present in (
        ("improve", layered_repo, False, True),
        ("first", layered_repo, True, False),
        ("flat", flat_repo, False, False),
    ):
        state = make_state(repo, workflow_id=f"wf-sep-{label}", run_detail=True, first_detail=first,
                           adjustments=["D-3"])
        hc = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"},
                         on_send=responder(root, state, "detail", detail_result()))
        await nodes.run_feature_detail(state, hc=hc, root=root)
        prompt = prompt_of(root, state, "detail", 1)
        assert (heading in prompt) is present, label
        if present:
            # The general ban stays; the exception follows it and is conditional on the directive.
            assert prompt.index("Do NOT re-inspect, re-structure") < prompt.index(heading)
            for expected in ("is NOT a\nforbidden re-structure", "verbatim or make it more precise",
                             "never drop a condition, exception or source", "from the AC or REQ",
                             "Without such a directive the rule above stands"):
                assert expected in prompt, expected


@pytest.mark.asyncio
async def test_layered_writers_place_new_facts_in_details_and_move_existing_text_only_when_directed(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_layered_repo(tmp_path)
    root = tmp_path / "root"
    findings = [{"severity": "medium", "requirement": "REQ-200", "text": "지적"}]

    def detail_log(status: str) -> list[dict[str, Any]]:
        return [{"node": "detail", "adjustments": [
            {"directive": "D-3/D1", "status": status, "reason": "r"},
            {"directive": "D-3/D2", "status": "not_needed", "reason": "r"},
        ]}]

    runs = (("find_fix", nodes.run_feature_find_fix, FIND_RESULT, {}),
            ("fix", nodes.run_feature_fix, FIX_RESULT, {"reviews": 1, "findings": findings}))
    for node, run, result, extra in runs:
        for label, log in (("none", []), ("unapplied", detail_log("not_applied")), ("applied", detail_log("applied"))):
            state = make_state(repo, workflow_id=f"wf-move-{node}-{label}", adjustments=["D-3"] if log else [],
                               node_log=log, **extra)
            hc = fake_hc_cls(boot_status={"app": "pi", "state": "idle"},
                             on_send=responder(root, state, node, result))
            await run(state, hc=hc, root=root)
            prompt = prompt_of(root, state, node, 1)
            for expected in ("that you newly add go into `details/<name>.md`",
                             "Existing text (what `requirements.md` already holds when you start) stays",
                             "### Moving existing text in this node"):
                assert expected in prompt, (node, label, expected)
            assert "Move concrete" not in prompt
            if label == "applied":
                assert "applied these owner `adjust` directives in this run: D-3/D1." in prompt
                assert "D-3/D1: 빈 검색어 입력 시 빈 목록을 돌려준다." in prompt
                assert "No owner `adjust` directive was applied" not in prompt
            else:
                assert "No owner `adjust` directive was applied in this run: move NO existing text" in prompt
                assert "빈 검색어 입력" not in prompt
            if node == "find_fix":
                assert "are advisory, for old and new text alike" in prompt
                assert "report no `high` or `medium` issue only because AC text packs several behaviors" in prompt


@pytest.mark.asyncio
async def test_layered_review_limits_the_advisory_layer_check_to_text_of_this_run(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_layered_repo(tmp_path)
    root = tmp_path / "root"
    base = git(repo, "rev-parse", "HEAD")
    requirements = repo / PROJECT / "spec" / "features" / FID / "requirements.md"
    requirements.write_text(TREE["requirements.md"] + "\n이번 실행의 문장.\n", encoding="utf-8")
    git(repo, "commit", "-am", "detail")
    state = make_state(repo, base_commit=base)  # no earlier baseline: a full review
    hc = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                     on_send=responder(root, state, "feature_review", review_result()))
    out = await nodes.run_feature_review(state, hc=hc, root=root)
    assert out["review_modes"] == ["full"]
    ws = nodes.node_workspace(state["workflow_id"], "feature_review", 1, root=root)
    run_diff = (ws.root / "ctx" / "run.diff").read_text(encoding="utf-8")
    assert "+이번 실행의 문장." in run_diff and "+- AC-200-1" not in run_diff
    prompt = prompt_of(root, state, "feature_review", 1)
    for expected in ('Two layer checks are advisory: "one behavior per AC" and "concrete facts in `details/`"',
                     "only in text added or changed in this run (`ctx/run.diff`)",
                     "non-blocking `low` notes: never `medium` or `high`, never a reason to fail",
                     "unverifiable AC/Verify, contract or ontology violations, band errors"):
        assert expected in prompt, expected
    # Neither layer check is also stated as something the review requires.
    assert "check that AC text stays one behavior per AC" not in prompt


@pytest.mark.asyncio
async def test_layered_review_diff_pin_and_tamper_check_cover_every_feature_file(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_layered_repo(tmp_path)
    root = tmp_path / "root"
    baseline = git(repo, "rev-parse", "HEAD")
    directory = repo / PROJECT / "spec" / "features" / FID
    (directory / "details" / "limits.md").unlink()
    (directory / "details" / "format.md").write_text("# 형식\n\n목록 형식.\n", encoding="utf-8")
    (directory / "index.md").write_text(TREE["index.md"] + "\n새 설명.\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "edit")

    state = make_state(repo, diff_base=baseline)
    hc = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                     on_send=responder(root, state, "feature_review", review_result()))
    out = await nodes.run_feature_review(state, hc=hc, root=root)
    assert out["review_modes"] == ["diff"] and out["verdict"] == "pass" and "status" not in out
    ws = nodes.node_workspace(state["workflow_id"], "feature_review", 1, root=root)
    diff = (ws.root / "ctx" / "review.diff").read_text(encoding="utf-8")
    for expected in ("a/work/details/limits.md", "-최대 20개.", "b/work/details/format.md", "+목록 형식.",
                     "b/work/index.md", "+새 설명."):
        assert expected in diff, expected
    assert f"{PROJECT}/spec" not in diff

    ctx = await nodes.load_context(state)
    before = nodes.review_pin(ctx, mode="full", diff_base="", files={})
    ctx.tree["details/format.md"] += b"x"
    assert nodes.review_pin(ctx, mode="full", diff_base="", files={})["digest"] != before["digest"]

    for label, tamper in (
        ("edit", lambda work: (work / "details" / "format.md").write_text("바뀜", encoding="utf-8")),
        ("add", lambda work: (work / "notes.txt").write_text("x", encoding="utf-8")),
        ("delete", lambda work: (work / "index.md").unlink()),
    ):
        bad = make_state(repo, workflow_id=f"wf-tamper-{label}")
        hc = fake_hc_cls(boot_status={"app": "claude", "state": "idle"},
                         on_send=responder(root, bad, "feature_review", review_result(), tamper))
        out = await nodes.run_feature_review(bad, hc=hc, root=root)
        assert out["status"] == "scope_violation" and out["verified_commit"] == "", label


@pytest.mark.asyncio
async def test_layered_copy_back_creates_edits_renames_and_deletes_only_feature_files(tmp_path: Path) -> None:
    repo = make_layered_repo(tmp_path)
    prefix = f"{PROJECT}/spec/features/{FID}"
    files = {
        "index.md": TREE["index.md"],
        "requirements.md": TREE["requirements.md"] + "\n수정\n",
        "details/max-results.md": TREE["details/limits.md"],  # rename
        "details/format.md": "# 형식\n\n목록.\n",
    }
    ws = layered_workspace(tmp_path, files)
    # Files outside work/ are never copied anywhere.
    (ws / "stray.md").write_text("밖", encoding="utf-8")
    res = await commit(repo, ws, node="detail")
    assert res["committed"] and not res["scope_violation"] and res["commit"] == git(repo, "rev-parse", "HEAD")
    assert git(repo, "log", "-1", "--format=%s") == "spec(demo): detail search c2"
    assert sorted(git(repo, "diff", "--no-renames", "--name-only", "HEAD~1", "HEAD").splitlines()) == [
        f"{prefix}/details/format.md", f"{prefix}/details/limits.md",
        f"{prefix}/details/max-results.md", f"{prefix}/requirements.md",
    ]
    assert read_tree(repo / prefix) == files and git(repo, "status", "--porcelain") == ""
    again = await commit(repo, ws)
    assert not again["committed"] and again["commit"] == res["commit"]

    # Deleting every details file, including the directory itself, is allowed.
    ws2 = layered_workspace(tmp_path / "2", {k: v for k, v in files.items() if not k.startswith("details/")})
    (ws2 / "work" / "details").rmdir()
    discarded = await commit(repo, ws2, discard=True)
    assert discarded["discarded"] and git(repo, "rev-parse", "HEAD") == res["commit"]
    assert (await commit(repo, ws2))["committed"]
    assert sorted(read_tree(repo / prefix)) == ["index.md", "requirements.md"]
    assert git(repo, "status", "--porcelain") == ""


@pytest.mark.asyncio
async def test_layered_copy_back_recovers_an_interrupted_copy_and_refuses_foreign_changes(tmp_path: Path) -> None:
    repo = make_layered_repo(tmp_path)
    directory = repo / PROJECT / "spec" / "features" / FID
    files = {"index.md": TREE["index.md"], "requirements.md": TREE["requirements.md"] + "\n수정\n",
             "details/format.md": "# 형식\n"}
    ws = layered_workspace(tmp_path, files)
    other = repo / PROJECT / "spec" / "features" / "auth" / "index.md"
    other.write_text("침범", encoding="utf-8")
    with pytest.raises(RuntimeError, match="unexpected changes"):
        await commit(repo, ws)
    git(repo, "checkout", "--", str(other))
    # Crash after a staged deletion and a partial copy, before the commit.
    git(repo, "rm", "-q", str(directory / "details" / "limits.md"))
    (directory / "details").mkdir(exist_ok=True)
    (directory / "details" / "half.md").write_text("# 반\n", encoding="utf-8")
    assert (await commit(repo, ws))["committed"]
    assert read_tree(directory) == files and git(repo, "status", "--porcelain") == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "no_index", "no_requirements", "extra_file", "non_markdown", "bad_name", "nested", "other_dir",
    "symlink_file", "symlink_details", "symlink_work", "fifo", "empty", "binary", "too_large", "details_file",
])
async def test_layered_copy_back_rejects_anything_outside_the_allowlist(tmp_path: Path, case: str) -> None:
    repo = make_layered_repo(tmp_path)
    head = git(repo, "rev-parse", "HEAD")
    ws = layered_workspace(tmp_path, {**TREE, "requirements.md": TREE["requirements.md"] + "\n수정\n"})
    work = ws / "work"
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "limits.md").write_text("비밀", encoding="utf-8")
    if case == "no_index":
        (work / "index.md").unlink()
    elif case == "no_requirements":
        (work / "requirements.md").rename(work / "details" / "requirements.md")
    elif case == "extra_file":
        (work / "map.md").write_text("침범", encoding="utf-8")
    elif case == "non_markdown":
        (work / "details" / "data.json").write_text("{}", encoding="utf-8")
    elif case == "bad_name":
        (work / "details" / "Bad_Name.md").write_text("x", encoding="utf-8")
    elif case == "nested":
        (work / "details" / "deeper").mkdir()
    elif case == "other_dir":
        (work / "contracts").mkdir()
    elif case == "symlink_file":
        (work / "details" / "limits.md").unlink()
        os.symlink(secret / "limits.md", work / "details" / "limits.md")
    elif case == "symlink_details":
        (work / "details" / "limits.md").unlink()
        (work / "details").rmdir()
        os.symlink(secret, work / "details")
    elif case == "symlink_work":
        work.rename(ws / "real")
        os.symlink(ws / "real", work)
    elif case == "fifo":
        os.mkfifo(work / "details" / "pipe.md")
    elif case == "empty":
        (work / "details" / "limits.md").write_text(" \n", encoding="utf-8")
    elif case == "binary":
        (work / "index.md").write_bytes(b"\xff\xfe")
    elif case == "too_large":
        (work / "details" / "limits.md").write_bytes(b"x" * (nodes.MAX_FEATURE_BYTES + 1))
    else:
        (work / "details" / "limits.md").unlink()
        (work / "details").rmdir()
        (work / "details").write_text("x", encoding="utf-8")
    for discard in (False, True):
        res = await commit(repo, ws, discard=discard)
        assert res["scope_violation"] and not res["committed"] and res["violating_files"]
    assert git(repo, "rev-parse", "HEAD") == head and git(repo, "status", "--porcelain") == ""


def admit_layered_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand in for layered path admission, which `spec_feature_graph`/`spec_boundary` own."""
    from productforge import spec_boundary, spec_feature_graph

    def edits(scope: Any, feature: str, project: str = "") -> list[dict[str, Any]]:
        return [dict(item) for item in (scope or {}).get("edits", [])
                if item["path"].startswith(f"spec/features/{feature}/")]

    monkeypatch.setattr(nodes, "feature_scope_edits", edits)
    monkeypatch.setattr(spec_feature_graph, "feature_scope_edits", edits)
    monkeypatch.setattr(spec_boundary, "_parse_spec_path", lambda value: (value, FID))


@pytest.mark.asyncio
async def test_layered_scoped_run_changes_only_admitted_lines_of_existing_files(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    admit_layered_scope(monkeypatch)
    repo = make_layered_repo(tmp_path)
    root = tmp_path / "root"
    base = git(repo, "rev-parse", "HEAD")
    plan = {
        "mode": "focused",
        "base_commit": base,
        "edits": [{"path": f"spec/features/{FID}/details/limits.md", "start": 3, "end": 3, "issue": "한도 변경"}],
        "verify": {FID: "확인"},
    }
    state = make_state(repo, run_detail=True, scope=plan)
    hc = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"},
                     on_send=responder(root, state, "detail", detail_result()))
    await nodes.run_feature_detail(state, hc=hc, root=root)
    prompt = prompt_of(root, state, "detail", 1)
    assert f"`spec/features/{FID}/<name>` is `work/<name>`" in prompt
    assert "Create, rename and delete NO file" in prompt and "Move nothing between files" in prompt
    assert "ONLY as `work/details/<name>.md`" not in prompt and "Move concrete" not in prompt
    assert "Separating layers" not in prompt

    admitted = {**TREE, "details/limits.md": "# 한도\n\n최대 30개.\n"}
    rejected = {
        "new": {**admitted, "details/extra.md": "# 추가\n"},
        "removed": {k: v for k, v in TREE.items() if k != "details/limits.md"},
        "unadmitted": {**admitted, "index.md": TREE["index.md"] + "x\n"},
        "outside_range": {**TREE, "details/limits.md": "# 바뀐 제목\n\n최대 20개.\n"},
    }
    for label, files in rejected.items():
        res = await commit(repo, layered_workspace(tmp_path / label, files), node="detail", scope=plan)
        assert res["scope_violation"] and not res["committed"] and res["violation_detail"], label
    assert git(repo, "rev-parse", "HEAD") == base and git(repo, "status", "--porcelain") == ""
    res = await commit(repo, layered_workspace(tmp_path / "ok", admitted), node="detail", scope=plan)
    assert res["committed"] and git(repo, "diff", "--name-only", base, "HEAD").endswith("details/limits.md")


# --- layered structure check after a writer (code-raised `gate` findings) --------------------

OUTSIDE_LINK = "\n[한도](../features/search/details/limits.md)\n"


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
async def test_unlinked_details_file_blocks_a_pass_and_reaches_the_next_writers(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_layered_repo(tmp_path)
    root = tmp_path / "root"
    base = git(repo, "rev-parse", "HEAD")
    broken = {**TREE, "details/extra.md": "# 추가\n"}
    assert (await commit(repo, layered_workspace(tmp_path, broken), node="detail"))["committed"]

    state = make_state(repo, base_commit=base)
    hc = fake_hc_cls(boot_status={"app": "pi", "state": "idle"},
                     on_send=responder(root, state, "find_fix", FIND_RESULT))
    await nodes.run_feature_find_fix(state, hc=hc, root=root)
    prompt = prompt_of(root, state, "find_fix", 1)
    expected = "Structure check: work/details/extra.md: not reachable from spec/index.md"
    assert "## Structure check failures" in prompt and expected in prompt
    assert "report each as a `high` issue" in prompt
    ws = nodes.node_workspace(state["workflow_id"], "find_fix", 1, root=root)
    assert expected in (ws.root / "ctx" / "findings.json").read_text(encoding="utf-8")

    out, _ = await structure_review(tmp_path, fake_hc_cls, repo, base, "first")
    assert out["verdict"] == "fail" and out["verified_commit"] == ""
    assert out["findings"] == [{"severity": "high", "requirement": "none", "kind": "gate", "text": expected}]
    assert out["node_log"][-1]["verdict"] == "fail" and "구조 검사" in out["summary"]

    # A later review does not ask the model to verify what code checks itself.
    again, prompt = await structure_review(
        tmp_path, fake_hc_cls, repo, base, "again", reviews=1, findings=out["findings"])
    assert expected not in prompt and again["verdict"] == "fail" and again["findings"] == out["findings"]

    linked = {**broken, "requirements.md": TREE["requirements.md"] + "\n[추가](details/extra.md)\n"}
    assert (await commit(repo, layered_workspace(tmp_path / "2", linked), node="fix"))["committed"]
    fixed, _ = await structure_review(
        tmp_path, fake_hc_cls, repo, base, "fixed", reviews=1, findings=out["findings"])
    assert fixed["verdict"] == "pass" and fixed["findings"] == []
    assert fixed["verified_commit"] == git(repo, "rev-parse", "HEAD")


@pytest.mark.asyncio
async def test_renamed_linked_details_file_is_reported_inside_and_outside_the_feature(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_layered_repo(tmp_path)
    history = repo / PROJECT / "spec" / "background" / "history.md"
    history.write_text(LAYERED_DOCS["background/history.md"] + OUTSIDE_LINK, encoding="utf-8")
    git(repo, "commit", "-am", "outline link")
    base = git(repo, "rev-parse", "HEAD")
    renamed = {name: text for name, text in TREE.items() if name != "details/limits.md"}
    renamed["details/max.md"] = TREE["details/limits.md"]

    # The feature's own link still names the old file.
    assert (await commit(repo, layered_workspace(tmp_path, renamed), node="detail"))["committed"]
    out, _ = await structure_review(tmp_path, fake_hc_cls, repo, base, "stale-link")
    texts = [item["text"] for item in out["findings"]]
    assert out["verdict"] == "fail" and {item["kind"] for item in out["findings"]} == {"gate"}
    assert any(text.startswith("Structure check: work/requirements.md:") and "broken link: details/limits.md" in text
               for text in texts), texts
    assert any("work/details/max.md: not reachable" in text for text in texts), texts

    # Relinked inside the feature, the Outline-owned link alone stays broken and still counts.
    renamed["requirements.md"] = TREE["requirements.md"].replace("details/limits.md", "details/max.md")
    assert (await commit(repo, layered_workspace(tmp_path / "2", renamed), node="fix"))["committed"]
    out, _ = await structure_review(tmp_path, fake_hc_cls, repo, base, "outside-link")
    [finding] = out["findings"]
    assert out["verdict"] == "fail" and out["verified_commit"] == ""
    assert "spec/background/history.md:" in finding["text"] and "details/limits.md" in finding["text"]
    assert "outside your feature" in finding["text"]


@pytest.mark.asyncio
async def test_structure_failures_the_base_tree_already_has_are_not_the_features(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_layered_repo(tmp_path)
    requirements = repo / PROJECT / "spec" / "features" / FID / "requirements.md"
    old = TREE["requirements.md"] + "\n[없음](details/gone.md)\n"
    requirements.write_text(old, encoding="utf-8")
    git(repo, "commit", "-am", "already broken")
    base = git(repo, "rev-parse", "HEAD")
    assert specs.outline_check(repo / PROJECT)

    shifted = {**TREE, "requirements.md": old.replace("\n", "\n\n새 줄.\n", 1)}  # moves the broken link down
    assert (await commit(repo, layered_workspace(tmp_path, shifted), node="detail"))["committed"]
    out, _ = await structure_review(tmp_path, fake_hc_cls, repo, base, "shifted")
    assert out["verdict"] == "pass" and out["findings"] == []

    # A second copy of the same broken link is new.
    doubled = {**shifted, "requirements.md": shifted["requirements.md"] + "\n[또](details/gone.md)\n"}
    assert (await commit(repo, layered_workspace(tmp_path / "2", doubled), node="fix"))["committed"]
    out, _ = await structure_review(tmp_path, fake_hc_cls, repo, base, "doubled")
    assert out["verdict"] == "fail" and len(out["findings"]) == 1


@pytest.mark.asyncio
async def test_a_stale_overview_is_advisory_in_feature_review_and_find_fix_prompts(
    tmp_path: Path, fake_hc_cls: type[Any], launches: list[dict[str, Any]]
) -> None:
    repo = make_layered_repo(tmp_path)
    root = tmp_path / "root"
    _, review = await structure_review(
        tmp_path, fake_hc_cls, repo, git(repo, "rev-parse", "HEAD"), "advisory")
    state = make_state(repo)
    hc = fake_hc_cls(boot_status={"app": "pi", "state": "idle"},
                     on_send=responder(root, state, "find_fix", FIND_RESULT))
    await nodes.run_feature_find_fix(state, hc=hc, root=root)
    find = prompt_of(root, state, "find_fix", 1)

    for prompt in (review, find):
        assert "Whether `index.md` still matches the requirements is advisory too" in prompt
        assert "check that `index.md` matches the requirements" not in prompt
    assert "report a stale overview only as a non-blocking `low` note" in review
    assert "do not count it as a contradiction" in review
    assert "a stale overview is no `high` or `medium` issue and not a contradiction" in find
    assert "## Structure check failures" not in find
