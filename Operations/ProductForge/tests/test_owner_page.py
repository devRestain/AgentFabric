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


def test_owner_page_reports_all_located_errors(monkeypatch):
    page = owner_page({"alpha": "alpha", "beta": "beta"})
    # Drop 기능 2 mention, reference nonexistent 기능 9, link a REQ, break scope table, add banned syntax.
    page = page.replace("기능 1, 기능 2이", "기능 1과 기능 9가")
    page = page.replace(
        "## 이번 버전의 범위",
        "### 소유자가 정하는 것\n\n고릅니다.\n\n### 문제가 생기면\n\n- 늦었을 때\n\n"
        "### 소유자가 결정하는 것: 옛 제목\n\n고릅니다.\n\n"
        "[요구](features/1-alpha/REQ-1-저장.md)\n\n"
        "## 이번 버전의 범위",
    )
    page = page.replace("| 이번에 만듭니다 | 하지 않습니다 |", "| 지금 됩니다 | 하지 않습니다 |")
    page += "\n## 더 읽을거리\n\n| a | b | c | d | e |\n|---|---|---|---|---|\n"
    page += "\n> [!WARNING] REQ-1 😀 ①\n\n![그림][파일] <b>설명</b>\n"
    calls = []

    def check(diagrams):
        calls.append(diagrams)
        return [{"line": 2, "message": "expected a node"}]

    monkeypatch.setattr(mermaid, "check_syntax", check)
    failures = specs.owner_page_failures(page.encode(), {"REQ-1"})
    assert calls == [["flowchart LR\n  A[시작] --> B[완료]"]]
    assert all(re.match(r"spec/Outline.md:[1-9][0-9]*: \S", failure) for failure in failures)
    for message in (
        "duplicate",
        "기능 9",
        "기능 2",
        "must not link to a requirement or 기준",
        "at most four columns",
        "Give this item a name",
        "name in bold",
        "Write this heading as",
        "Use only these columns",
        "Add a table here with a '이번에 만듭니다' column",
        "Replace the callout",
        "Replace the image",
        "instead of HTML",
        "instead of emoji",
        "circled numbers",
        "Replace the record ID REQ-1",
        "Fix the Mermaid syntax: expected a node",
    ):
        assert any(message in failure for failure in failures), (message, failures)
    diagram_line = page.splitlines().index("  A[시작] --> B[완료]") + 1
    assert f"spec/Outline.md:{diagram_line}: Fix the Mermaid syntax: expected a node" in failures


def test_owner_page_accepts_valid_page_and_checks_table_links(monkeypatch):
    page = owner_page({"alpha": "저장"})
    page = page.replace("시작]", "시작<br/>첫 단계]").replace("```mermaid\nflowchart LR", "```Mermaid\ngraph LR")
    page = page.replace(
        "## 이번 버전의 범위",
        "### 문제가 생기면\n\n- **늦었다면,** 알립니다.\n  - 한 번만 알립니다.\n\n## 이번 버전의 범위",
    )
    monkeypatch.setattr(mermaid, "check_syntax", lambda diagrams: [None])
    files = {"Outline.md": page.encode(), "용어.md": "# 용어\n".encode(), "features/1-저장/1-저장.md": "# 1. 저장\n".encode()}
    assert specs.owner_page_failures(page.encode(), {"REQ-100"}, files=files) == []
    assert "graph LR" in specs.owner_flowchart(page)

    # Missing target file in `## 기능` table fails when files mapping is supplied.
    broken = specs.owner_page_failures(page.encode(), set(), files={"Outline.md": page.encode(), "용어.md": "# 용어\n".encode()})
    assert any("broken link" in f for f in broken)


def test_record_ids_are_definitions_not_mentions():
    spec = ["# REQ-1: 하나\n- AC-1-1: F-16과 REQ-7\n# 기준-1-02: 규칙\n| X-3 | a |\n".encode()]
    assert specs.record_ids(["directions/D-4.md", "cycles/C-5.md"], spec, [b'{"id": "I-5-1"}']) == {
        "REQ-1",
        "AC-1-1",
        "기준-1-02",
        "X-3",
        "D-4",
        "C-5",
        "I-5-1",
    }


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
    fdoc = "demo/spec/features/1-alpha/1-alpha.md"
    put(repo, fdoc, (repo / fdoc).read_text(encoding="utf-8") + "\n추가 설명.\n")
    head = commit(repo, fdoc)
    monkeypatch.setattr(mermaid, "_runtime", lambda: tmp_path / "uninstalled")
    assert (await outline_check_activity(OutlineCheckInput(str(repo), "demo", head)))["passed"]
    put(repo, "demo/spec/Outline.md", owner_page({"alpha": "alpha"}).replace("사용자가 기능을 씁니다.", "사용자가 씁니다."))
    head = commit(repo, "demo/spec/Outline.md")
    with pytest.raises(RuntimeError, match="executors install"):
        await outline_check_activity(OutlineCheckInput(str(repo), "demo", head))
    monkeypatch.setattr(mermaid, "check_syntax", lambda diagrams: [{"line": 1, "message": "broken"}])
    put(repo, fdoc, (repo / fdoc).read_text(encoding="utf-8") + "\n다른 설명.\n")
    result = await outline_check_activity(OutlineCheckInput(str(repo), "demo", commit(repo, fdoc)))
    assert any("broken" in failure for failure in result["failures"])


@pytest.mark.asyncio
async def test_cycle_requires_exact_approved_page(tmp_path):
    repo = project(tmp_path, ["alpha"])
    page = "demo/spec/Outline.md"
    put(repo, page, (repo / page).read_text(encoding="utf-8").replace("# 데모", "# 다른 제목"))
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
    good = owner_page({"alpha": "저장"}).replace(
        "A[시작] --> B[완료]",
        "A(받기<br/>확인) --> B{승인할까요?}\n  B -->|네| C[완료]\n  classDef owner fill:#FFE8B8\n  class B owner",
    )
    assert not specs.owner_page_failures(good.encode(), ())
    bad = good.replace("  B -->|네| C[완료]\n  classDef owner fill:#FFE8B8\n  class B owner", "  B -->")
    (failure,) = specs.owner_page_failures(bad.encode(), ())
    assert failure.startswith(f"spec/Outline.md:{bad.splitlines().index('  B -->') + 1}: Fix the Mermaid syntax:")
    assert "Expecting 'NODE_STRING', got 'EOF'" in failure
