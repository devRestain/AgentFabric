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
    row["final"]["findings"] = [{"feature": "search", "level": "detail", "severity": "low", "requirement": "REQ-100",
                                 "text": "링크 이름이\n옛말입니다."}]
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
    assert "## 남은 참고 사항" in body and ": 링크 이름이 옛말입니다.\n" in body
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


def test_review_is_not_ready_while_sentence_edit_waits(tmp_path):
    repo = init_git_project(tmp_path, ["search"])
    project = repo / "demo"
    inspected(project, 1, "converged")
    fixtures.story(
        project, 1, status="반영-기다림", words=["바꾸겠습니다."],
        tasks=["문장 수정\n```old\n이전\n```\n```new\n이후\n```"],
    )
    head = commit(repo, "demo")
    body = status.render_pr_body(repo, "demo", head)
    assert "승인 요청 조건: 미충족" in body
    assert "승인을 기다리는 개요 문장 수정이 있습니다" in body
    assert "결정-001" in body


def test_new_sentence_change_after_converted_approval_is_shown(tmp_path):
    repo = init_git_project(tmp_path, ["search"])
    project = repo / "demo"
    outline_path = project / "spec/개요.md"
    outline_path.write_bytes(outline_path.read_bytes().replace(
        "제품이 정리해 보여 줍니다.".encode(), "정리해 보여 줍니다.".encode()
    ))
    earlier_changes = "이전\n```text\n제품이 정리해 보여 줍니다.\n```\n이후\n```text\n정리해 보여 줍니다.\n```"
    earlier_path, earlier_raw = records.render_story(
        "결정-001", "승인 전 문장 수정", status="반영됨", situation="변환 승인 전 수정.",
        words=["결정-001 승인"], tasks="- 1: 아주 옛 수정\n```old\n제품이 정리해 보여 줍니다.\n```\n```new\n정리해 보여 줍니다.\n```",
        changes=earlier_changes,
    )
    (project / earlier_path).write_bytes(earlier_raw)
    commit(repo, "demo")

    approval_row = records.Approval("승인-3", "2026-12-08T01:00:00Z", "개요 전체", "승인합니다.", "D-1")
    approvals_path = project / records.APPROVALS
    approvals_path.write_bytes(approvals_path.read_bytes() + approval_row.line().encode())
    converted_changes = "이전\n```text\n옛 문장\n```\n이후\n```text\n바뀐 옛 문장\n```\n- 원래 반영 시각: 2026-12-09T00:00:00Z"
    old_path, old_raw = records.render_story(
        "결정-002", "변환 문장 수정", status="반영됨", situation="변환 전 수정.",
        words=["네"], tasks="- 1: 옛 수정\n```old\n옛 문장\n```\n```new\n바뀐 옛 문장\n```",
        changes=converted_changes, old=["D-33"],
    )
    (project / old_path).write_bytes(old_raw)
    commit(repo, "demo")

    outline_path = project / "spec/개요.md"
    outline_path.write_bytes(outline_path.read_bytes().replace("사용자가 기능을 씁니다.".encode(), "사용자가 기능을 매주 씁니다.".encode()))
    new_changes = "이전\n```text\n사용자가 기능을 씁니다.\n```\n이후\n```text\n사용자가 기능을 매주 씁니다.\n```"
    new_path, new_raw = records.render_story(
        "결정-003", "새 문장 수정", status="반영됨", situation="변환 뒤 수정.",
        words=["결정-003 승인"], tasks="- 1: 새 수정\n```old\n사용자가 기능을 씁니다.\n```\n```new\n사용자가 기능을 매주 씁니다.\n```",
        changes=new_changes,
    )
    (project / new_path).write_bytes(new_raw)
    head = commit(repo, "demo")

    shown = status.render(project, source_commit=head, observed_at=STAMP)
    body = status.render_pr_body(repo, "demo", head)
    assert "승인 전 문장 수정" not in shown and "승인 전 문장 수정" not in body
    assert "변환 문장 수정" in shown and "새 문장 수정" in shown
    assert "변환 문장 수정" in body and "새 문장 수정" in body
    assert "사용자가 기능을 매주 씁니다." in body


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
