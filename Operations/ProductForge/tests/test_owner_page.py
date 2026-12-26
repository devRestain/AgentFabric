"""The owner page contract checks changed Outline pages, not the general gate."""
import re
import shutil

import pytest

from productforge import mermaid, specs
from productforge.spec_feature_graph import OutlineCheckInput, PrepareCycleInput
from productforge.spec_v2_activities import outline_check_activity, prepare_spec_cycle, prepare_spec_cycle_activity
from spec_tree import owner_page
from test_spec_v2_workflows import commit, direction, git, project, put


def test_owner_page_reports_all_located_rewrite_errors(monkeypatch):
    page = owner_page({"alpha": "저장", "beta": "저장"})
    page = page.replace("| 핵심 | 내용 |\n|---|---|\n| 누구 | 사용자 |\n\n", "")
    page = page.replace("| 단계 | 결과 |\n|---|---|\n| 시작 | 끝 |", "표 없음")
    page = page.replace("## 이번 버전에서 되는 것", "## 하지 않는 일")
    page += "\n## 더 읽을거리\n\n## 다른 제목\n\n| a | b | c | d | e |\n|---|---|---|---|---|\n"
    page += "\n> [!WARNING] REQ-1 😀 ①\n\n![그림][파일] <b>설명</b>\n"
    calls = []

    def check(diagrams):
        calls.append(diagrams)
        return [{"line": 2, "message": "expected a node"}]

    monkeypatch.setattr(mermaid, "check_syntax", check)
    failures = specs.owner_page_failures(page.encode(), ["alpha", "gamma"])
    assert calls == [["flowchart LR\n  A[시작] --> B[완료]"]]
    assert all(re.match(r"spec/index.md:[1-9][0-9]*: \S", failure) for failure in failures)
    for message in ("summary table", "step table", "duplicate", "owner-page headings", "Add the '## 이번 버전에서 되는 것'",
                    "different row name", "at most four columns", "listed in map.md", "mapped feature 'gamma'",
                    "Replace the callout", "Replace the image", "instead of HTML", "Remove emoji", "circled numbers",
                    "visible record or requirement IDs", "Fix the Mermaid syntax: expected a node"):
        assert any(message in failure for failure in failures), failures
    diagram_line = page.splitlines().index("  A[시작] --> B[완료]") + 1
    assert f"spec/index.md:{diagram_line}: Fix the Mermaid syntax: expected a node" in failures


def test_owner_page_accepts_group_column_unlinked_rows_and_hidden_link_targets(monkeypatch):
    page = owner_page({"alpha": "저장"})
    page = page.replace("\n## 소유자가 결정하는 것", "| | 읽기 | 기존 방식 유지 |\n\n## 소유자가 결정하는 것")
    page = page.replace("시작]", "시작<br/>첫 단계]")
    page += "\n[근거](features/alpha/requirements.md#REQ-100)\n"
    monkeypatch.setattr(mermaid, "check_syntax", lambda diagrams: [None])
    assert specs.owner_page_failures(page.encode(), ["alpha"]) == []


@pytest.mark.asyncio
async def test_outline_check_grandfathers_unchanged_page_and_stops_without_mermaid(tmp_path, monkeypatch):
    repo = project(tmp_path, ["alpha"])
    baseline = git(repo, "rev-parse", "HEAD")
    put(repo, "demo/spec/choices.md", "# 설계 선택\n\n## 설계 선택\n\n기존 방식을 따릅니다.\n")
    head = commit(repo, "demo/spec/choices.md")
    monkeypatch.setattr(mermaid, "_runtime", lambda: tmp_path / "uninstalled")
    assert (await outline_check_activity(OutlineCheckInput(str(repo), "demo", head, base_commit=baseline)))["passed"]
    put(repo, "demo/spec/index.md", owner_page({"alpha": "alpha"}))
    head = commit(repo, "demo/spec/index.md")
    with pytest.raises(RuntimeError, match="executors install"):
        await outline_check_activity(OutlineCheckInput(str(repo), "demo", head, base_commit=baseline))


@pytest.mark.asyncio
async def test_cycle_requires_exact_approved_page(tmp_path):
    repo = project(tmp_path, ["alpha"])
    page = "demo/spec/index.md"
    put(repo, page, "# 다른 제목\n" + (repo / page).read_text().split("\n", 1)[1])
    commit(repo, page)
    result = await prepare_spec_cycle_activity(PrepareCycleInput(str(repo), "demo", 1, "D-2"))
    assert "현재 제품 개요를 소유자에게 보여 주고 승인을 받으세요" in result["outline_approval_required"]
    assert "base_commit" not in result
    direction(repo, "D-3", "outline_approve", "confirmed")
    assert (await prepare_spec_cycle(PrepareCycleInput(str(repo), "demo", 1, "D-3"), root=tmp_path))["outline_approved"]


def test_real_mermaid_checker_accepts_sample_style_and_locates_syntax_errors():
    if not shutil.which("node") or not (mermaid._runtime() / "node_modules/pele/package.json").is_file():
        pytest.skip("ProductForge Mermaid checker has not been installed")
    mermaid.check_installation()
    good = owner_page({"alpha": "저장"}).replace("A[시작] --> B[완료]", "A(받기<br/>확인) --> B{승인할까요?}\n"
                                             "  B -->|네| C[완료]\n  classDef owner fill:#FFE8B8\n  class B owner")
    assert not specs.owner_page_failures(good.encode(), ["alpha"])
    bad = good.replace("  B -->|네| C[완료]\n  classDef owner fill:#FFE8B8\n  class B owner", "  B -->")
    (failure,) = specs.owner_page_failures(bad.encode(), ["alpha"])
    assert failure.startswith(f"spec/index.md:{bad.splitlines().index('  B -->') + 1}: Fix the Mermaid syntax:")
    assert "Expecting 'NODE_STRING', got 'EOF'" in failure
