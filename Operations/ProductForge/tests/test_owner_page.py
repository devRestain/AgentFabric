"""The Outline contract checks changed Outline pages, not the general gate."""
import re
import shutil
import subprocess

import pytest

from productforge import mermaid, specs
from productforge.spec_feature_graph import OutlineCheckInput, PrepareCycleInput
from productforge.spec_v2_activities import outline_check_activity, prepare_spec_cycle, prepare_spec_cycle_activity
from spec_tree import owner_page
from test_spec_v2_workflows import commit, direction, project, put


def test_owner_page_reports_all_located_rewrite_errors(monkeypatch):
    page = owner_page({"alpha": "저장", "beta": "저장"})
    page = page.replace("## 이번 버전의 범위", "### 소유자가 정하는 것\n\n고릅니다.\n\n### 문제가 생기면\n\n- 늦었을 때\n\n"
                        "### 소유자가 결정하는 것: 옛 제목\n\n고릅니다.\n\n## 2. 설명 없는 장\n\n끝.\n\n## 다른 곳에서 만나는 이름\n\n| 이 문서 | 다른 곳 |\n|---|---|\n"
                        "| 기능, 허브 | x |\n\n## 이번 버전의 범위")
    page = page.replace("| 이번에 만듭니다 | 하지 않습니다 |", "| 지금 됩니다 | 하지 않습니다 |")
    page += "\n## 더 읽을거리\n\n| a | b | c | d | e |\n|---|---|---|---|---|\n"
    page += "\n> [!WARNING] REQ-1 😀 ①\n\n![그림][파일] <b>설명</b>\n"
    calls = []

    def check(diagrams):
        calls.append(diagrams)
        return [{"line": 2, "message": "expected a node"}]

    monkeypatch.setattr(mermaid, "check_syntax", check)
    failures = specs.owner_page_failures(page.encode(), ["alpha", "gamma"], {"REQ-1"})
    assert calls == [["flowchart LR\n  A[시작] --> B[완료]"]]
    assert all(re.match(r"spec/Outline.md:[1-9][0-9]*: \S", failure) for failure in failures)
    for message in ("duplicate", "Move '## 이번 버전의 범위'", "different item name", "at most four columns", "listed in map.md",
                    "mapped feature 'gamma'", "Give this item a name", "name in bold", "End this chapter's explanation",
                    "Remove '허브'", "Write this heading as", "Use only these columns", "Add a table here with a '이번에 만듭니다' column",
                    "Replace the callout", "Replace the image", "instead of HTML", "instead of emoji", "circled numbers",
                    "Replace the record ID REQ-1", "Fix the Mermaid syntax: expected a node"):
        assert any(message in failure for failure in failures), (message, failures)
    diagram_line = page.splitlines().index("  A[시작] --> B[완료]") + 1
    assert f"spec/Outline.md:{diagram_line}: Fix the Mermaid syntax: expected a node" in failures


def test_owner_page_accepts_chapters_unlinked_features_and_hidden_link_targets(monkeypatch):
    page = owner_page({"alpha": "저장"}).replace("index.md)\n\n## 이번", "index.md), 읽기\n\n### 문제가 생기면\n\n- **늦었다면,** 알립니다.\n"
                                                "  - 한 번만 알립니다.\n\n### 참고\n\n- 자유로운 목록\n\n## 이번")
    page = page.replace("시작]", "시작<br/>첫 단계]").replace("```mermaid\nflowchart LR", "```Mermaid\ngraph LR")
    page = page.replace("한 번에 씁니다.", "F-16까지<br>한 번에 자주\n씁니다.")
    page = page.replace("## 더 읽을거리", "## 다른 곳에서 만나는 이름\n\n| 이 문서 | 다른 곳 |\n|---|---|\n| 저장, 읽기, 자주 씁니다 | store |\n\n## 더 읽을거리")
    page += "\n[근거](features/alpha/requirements.md#REQ-100)\n"
    monkeypatch.setattr(mermaid, "check_syntax", lambda diagrams: [None])
    assert specs.owner_page_failures(page.encode(), ["alpha"], {"F-1", "REQ-100"}) == []
    assert "graph LR" in specs.owner_flowchart(page)
    prose = page.replace("자세한 내용: ", "자세한 내용: 아래를 보세요 ")
    assert any("write only feature names" in failure for failure in specs.owner_page_failures(prose.encode(), ["alpha"], ()))


def test_record_ids_are_definitions_not_mentions():
    spec = ["## REQ-1: 하나\n- AC-1-1: F-16과 REQ-7\n### F-2\n| X-3 | a |\n".encode()]
    assert specs.record_ids(["directions/D-4.md", "cycles/C-5.md"], spec, [b'{"id": "I-5-1"}']) == {
        "REQ-1", "AC-1-1", "F-2", "X-3", "D-4", "C-5", "I-5-1"}


@pytest.mark.parametrize(("run", "text"), [
    (lambda: (_ for _ in ()).throw(FileNotFoundError("node")), "executors install"),
    (lambda: (_ for _ in ()).throw(subprocess.TimeoutExpired("node", 5)), "5초"),
    (lambda: (_ for _ in ()).throw(subprocess.CalledProcessError(1, "node", stderr="missing module")), "executors install"),
    (lambda: (_ for _ in ()).throw(subprocess.CalledProcessError(3, "node", stderr="TypeError: x")), "TypeError: x"),
])
def test_mermaid_failures_name_their_own_cause(monkeypatch, run, text):
    monkeypatch.setattr(mermaid.subprocess, "run", lambda *_a, **_k: run())
    with pytest.raises(RuntimeError, match=text):
        mermaid.check_syntax(["flowchart LR"])


@pytest.mark.asyncio
async def test_outline_check_skips_only_the_approved_page_and_stops_without_mermaid(tmp_path, monkeypatch):
    repo = project(tmp_path, ["alpha"])
    put(repo, "demo/spec/choices.md", "# 설계 선택\n\n## 설계 선택\n\n기존 방식을 따릅니다.\n")
    head = commit(repo, "demo/spec/choices.md")
    monkeypatch.setattr(mermaid, "_runtime", lambda: tmp_path / "uninstalled")
    assert (await outline_check_activity(OutlineCheckInput(str(repo), "demo", head)))["passed"]
    put(repo, "demo/spec/Outline.md", owner_page({"alpha": "alpha"}))
    head = commit(repo, "demo/spec/Outline.md")
    with pytest.raises(RuntimeError, match="executors install"):
        await outline_check_activity(OutlineCheckInput(str(repo), "demo", head))
    # A later Work that leaves the refused page alone still has to pass the check.
    monkeypatch.setattr(mermaid, "check_syntax", lambda diagrams: [{"line": 1, "message": "broken"}])
    put(repo, "demo/spec/choices.md", "# 설계 선택\n\n## 설계 선택\n\n다른 방식을 따릅니다.\n")
    result = await outline_check_activity(OutlineCheckInput(str(repo), "demo", commit(repo, "demo/spec/choices.md")))
    assert any("broken" in failure for failure in result["failures"])


@pytest.mark.asyncio
async def test_cycle_requires_exact_approved_page(tmp_path):
    repo = project(tmp_path, ["alpha"])
    page = "demo/spec/Outline.md"
    put(repo, page, "# 다른 제목\n" + (repo / page).read_text().split("\n", 1)[1])
    commit(repo, page)
    result = await prepare_spec_cycle_activity(PrepareCycleInput(str(repo), "demo", 1, "D-2"))
    assert "지금의 Outline을 소유자에게 보여 주고 승인을 받으세요" in result["outline_approval_required"]
    assert "base_commit" not in result
    direction(repo, "D-3", "outline_approve", "confirmed")
    plan = await prepare_spec_cycle(PrepareCycleInput(str(repo), "demo", 1, "D-3"), root=tmp_path)
    assert plan["base_commit"] and plan["pins"]["outline_approval"] == "D-3"


def test_real_mermaid_checker_accepts_sample_style_and_locates_syntax_errors():
    if not shutil.which("node") or not (mermaid._runtime() / "node_modules/pele/package.json").is_file():
        pytest.skip("ProductForge Mermaid checker has not been installed")
    mermaid.check_installation()
    good = owner_page({"alpha": "저장"}).replace("A[시작] --> B[완료]", "A(받기<br/>확인) --> B{승인할까요?}\n"
                                             "  B -->|네| C[완료]\n  classDef owner fill:#FFE8B8\n  class B owner")
    assert not specs.owner_page_failures(good.encode(), ["alpha"], ())
    bad = good.replace("  B -->|네| C[완료]\n  classDef owner fill:#FFE8B8\n  class B owner", "  B -->")
    (failure,) = specs.owner_page_failures(bad.encode(), ["alpha"], ())
    assert failure.startswith(f"spec/Outline.md:{bad.splitlines().index('  B -->') + 1}: Fix the Mermaid syntax:")
    assert "Expecting 'NODE_STRING', got 'EOF'" in failure
