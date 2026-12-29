"""The compact owner view and the exact, independently pinned PR body."""

import pytest

from productforge import records, spec_graph, specs, status
from productforge.gate import spec_digest
import record_tree as fixtures
from stub_spec_review import final_pass
from test_spec_v2_workflows import commit, git, project as init_git_project
from test_specs import cycle_record, make_project, write

STAMP = "2026-12-10T12:00:00Z"
HEAD = "e" * 40
CHOICE = "정확히 일치하는 문서부터 보여 줍니다. 결과를 다시 고를 수 있습니다."


def render(project, **changes):
    return status.render(project, **{"source_commit": HEAD, "observed_at": STAMP, **changes})


def inspected(project, n, outcome, *, date=STAMP, choice=None, resolves=None, approval="승인-2"):
    digest = spec_digest(project)
    out = cycle_record(n, decision=outcome, digest=digest, approval=approval, results={"search": "pass"})
    if outcome == "converged":
        out["integrated"]["pins"] = fixtures.review_pins(project, approval_id=approval)
        out["final"] = final_pass(digest)
    if choice:
        ref = "spec/기능/1-search/REQ-100-기본-요구.md"
        out["integrated"].update(verdict="fail", findings=[{"severity": "medium", "requirement": "REQ-100", "text": "정렬을 확인합니다.",
                                                            "level": "detail", "feature": "search"}], directions=[{
            "id": f"I-{n}-1", "resolves": [1], "rule": "찾은 문서의 순서", "check": "표시 순서를 확인한다.",
            "authority": {"kind": "feature", "path": ref, "heading": ""}, "references": [],
            "changes": [{"path": ref, "requirement": "REQ-100", "feature": "search", "action": "순서를 정한다."}],
            "needs_owner": False, "question": "", "decided": choice}], previous=[])
    if resolves:
        out["integrated"].setdefault("directions", [])
        out["integrated"]["previous"] = [{"id": resolves, "status": "resolved", "note": "반영 확인."}]
    path = write(project, f"cycles/C-{n}.md", specs.render_cycle_record(out, date=date))
    return path


def test_current_status_has_only_owner_information_and_fits_one_screen(tmp_path):
    repo = init_git_project(tmp_path, ["search"])
    project = repo / "demo"
    for n in range(1, 45):
        fixtures.open_question(project, n, blocking=(n == 44))
    fixtures.story(project, 45, title="제품에 이미 정한 동작", decision="결정 목록은 기능 문서에서 봅니다.")
    text = render(project)
    assert text.startswith("# 현재 상태\n")
    assert len(text.splitlines()) <= 40
    assert all(t not in text for t in ("<details>", "## 지금 유효한 결정", "## 사이클 결과", "제품에 이미 정한 동작"))
    assert "답을 기다리는 중" in text and "시험 이야기 44" in text and "작업을 멈춤" in text
    assert "다음:" in text and "외 36건" in text
    assert [line for line in text.splitlines() if line.startswith("## ")] == [
        "## 기다리는 일", "## 바뀐 개요 문장", "## 대신 정한 것"]


def test_choice_cutoff_and_short_status_vs_exact_pr(tmp_path):
    repo = init_git_project(tmp_path, ["search"])
    project = repo / "demo"
    inspected(project, 1, "continue", date="2026-12-07T01:00:00Z", choice="지난 승인 전에 정했습니다.")
    inspected(project, 2, "continue", date="2026-12-07T02:00:00Z", choice="승인 전에 정하고 승인 뒤 확인했습니다.", resolves="I-1-1")
    fixtures.approval(project, 3, date="2026-12-08T01:00:00Z")
    commit(repo, "demo")
    inspected(project, 3, "continue", approval="승인-3", choice=CHOICE, resolves="I-2-1")
    inspected(project, 4, "converged", approval="승인-3", resolves="I-3-1")
    head = commit(repo, "demo/cycles")
    text = render(project)
    body = status.render_pr_body(repo, "demo", head)
    for old in ("지난 승인 전에", "승인 전에 정하고"):
        assert old not in text and old not in body
    assert "C-3 (I-3-1): 정확히 일치하는 문서부터 보여 줍니다." in text
    assert "다시 고를 수" not in text and CHOICE in body
    assert "승인 요청 조건: 충족" in body


def test_pr_requires_clean_pushed_head_and_current_owner_records(tmp_path, capsys, monkeypatch):
    vaults = tmp_path / "Vaults"
    vaults.mkdir()
    repo = init_git_project(vaults, ["search"])
    project = repo / "demo"
    inspected(project, 1, "converged")
    row = specs.parse_cycles(project)[0]
    page_item = spec_graph.page_items(dict((name, raw) for name, raw in specs._snapshot(project)))[0]
    row["final"]["items"] = [{"id": f"page:{page_item.key}", "status": "met", "evidence": ["REQ-100"], "note": "검색 확인"}]
    write(project, "cycles/C-1.md", specs.render_cycle_record(row, date=STAMP))
    head = commit(repo, "demo")
    git(repo, "remote", "add", "origin", "not-contacted")
    git(repo, "update-ref", "refs/remotes/origin/demo", head)
    git(repo, "branch", "--set-upstream-to=origin/demo", "demo")
    git(repo, "branch", "main", f"{head}^")
    git(repo, "switch", "main")
    checkout = tmp_path / "Tmp/worktrees/Vaults/Specs/demo"
    checkout.parent.mkdir(parents=True)
    git(repo, "worktree", "add", str(checkout), "demo")
    monkeypatch.setattr(status, "repo_root", lambda: tmp_path)
    assert status.main(["pr-body", "demo"]) == 0
    body = capsys.readouterr().out
    assert f"Specs@{head}" in body and "승인 요청 조건: 충족" in body
    assert "## 최종 검토" in body and f"| {page_item.name} | 충족 | REQ-100 | 검색 확인 |" in body
    dirty = write(checkout / "demo", "draft.txt", "dirty")
    assert status.main(["pr-body", "demo"]) == 1 and not capsys.readouterr().out
    dirty.unlink()
    git(repo, "update-ref", "refs/remotes/origin/demo", f"{head}^")
    assert status.main(["pr-body", "demo"]) == 1 and not capsys.readouterr().out
    fixtures.open_question(checkout / "demo")
    asked = commit(checkout, "demo")
    assert "답을 기다리는 결정" in status.render_pr_body(repo, "demo", asked)
    fixtures.answer_question(checkout / "demo")
    reviewed = commit(checkout, "demo")
    body = status.render_pr_body(repo, "demo", reviewed)
    assert "승인 요청 조건: 미충족" in body and "결정 이야기가 바뀌었거나" in body


def test_review_is_not_ready_while_new_tasks_wait(tmp_path):
    repo = init_git_project(tmp_path, ["search"])
    project = repo / "demo"
    inspected(project, 1, "converged")
    fixtures.story(project, 1, status="반영-기다림", tasks=["검색을 고친다."])
    head = commit(repo, "demo")
    assert "반영을 기다리는 결정이 있습니다." in status.render_pr_body(repo, "demo", head)


@pytest.mark.parametrize("changes", [
    {"source_commit": ""}, {"source_commit": "a b"}, {"observed_at": "now"},
    {"pr": {"state": "open"}}, {"pr": []},
    {"pr": {"state": "none", "draft": False, "approved": False, "url": "two words"}},
])
def test_invalid_inputs(tmp_path, changes):
    with pytest.raises(ValueError):
        render(make_project(tmp_path), **changes)


def test_unfinished_outline_can_render_but_bad_records_raise(tmp_path):
    project = make_project(tmp_path)
    write(project, "spec/개요.md", "# 미완성\n")
    assert "개요 확인 중" in render(project)
    write(project, "결정/결정-001-시험-이야기-1.md", "broken")
    with pytest.raises(ValueError):
        render(project)


def test_cli_prints_or_writes_same_bytes(tmp_path, capsys):
    project = make_project(tmp_path)
    args = ["render", "--specs", str(tmp_path), "--project", "demo", "--source-commit", HEAD, "--observed-at", STAMP]
    expected = render(project)
    assert status.main(args) == 0 and capsys.readouterr().out == expected
    assert not (project / records.STATUS_PATH).exists()
    assert status.main([*args, "--write"]) == 0
    assert (project / records.STATUS_PATH).read_bytes() == expected.encode()
    assert render(project) == expected and str(tmp_path) not in expected
    assert status.main([*args, "--project", "../x"]) == 1
