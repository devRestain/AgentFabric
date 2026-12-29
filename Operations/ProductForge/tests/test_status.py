"""Generated STATUS.md: determinism, Korean output and the CLI."""

import pytest

from productforge import specs, status
from productforge.gate import spec_digest
from spec_tree import owner_page
from test_modes import approved as commit_approval
from test_spec_v2_workflows import commit, git, project as init_git_project
from test_specs import (
    STAMP, cycle_record, decision, direction, extended_cycle_record, make_project, question, write, write_cycle,
)


COMMIT = "e" * 40
SECTIONS = ["현재 단계", "Outline 승인", "기능 목록", "사이클 결과", "열린 질문", "대기 중인 조정",
            "결정 기록", "명세 PR", "재개 지점"]


def full_project(root):
    project = make_project(root)
    commit_approval(project)
    write_cycle(project, 1)
    record = cycle_record(2, results={"save-note": "conflict"})
    record["detail"]["changed_features"] = ["save-note"]
    write(project, "cycles/C-2.md", specs.render_cycle_record(record, date=STAMP))
    direction(project, 2, "adjust", directives=["저장 알림을 | 추가한다."])
    question(project, 1, status="answered", answer="로컬")
    question(project, 2, blocking="false")
    decision(project, 1)
    return project


def render(project, **changes):
    return status.render(project, **{"source_commit": COMMIT, "observed_at": STAMP, **changes})


def section(text, name):
    return text.split(f"\n## {name}\n", 1)[1].split("\n## ", 1)[0]


def test_full_summary_is_korean_and_complete(tmp_path):
    project = full_project(tmp_path)
    pr = {"state": "open", "draft": True, "approved": False, "url": "https://example.invalid/pull/3"}
    text = render(project, pr=pr)
    assert text.startswith("# demo 진행 상태\n\n> ")
    assert "자동 생성한 요약" in text and "원본이 아니며" in text
    assert f"- 원본 커밋: `{COMMIT}`" in text and f"- 관찰 시각: {STAMP}" in text
    assert spec_digest(project) in text
    assert [line[3:] for line in text.splitlines() if line.startswith("## ")] == SECTIONS
    assert "(`CYCLE`)" in section(text, "현재 단계")
    assert "승인됨: D-1" in section(text, "Outline 승인")
    features = section(text, "기능 목록")
    assert "| `search` | REQ-100..REQ-199 | 2 | C-1 통과 |" in features
    assert "| `save-note` | REQ-200..REQ-299 | 1 | C-2 병합 충돌 |" in features
    cycles = section(text, "사이클 결과")
    assert "| C-1 | 다음 사이클 계속 | search | save-note(리뷰 횟수 소진) | 건너뜀 | 미충족 1건 |" in cycles
    assert "`wt/demo/save-note-c2`" in cycles
    assert "Q-2 (참고 질문, REQ-100)" in section(text, "열린 질문")
    assert "- Q-1 " not in section(text, "열린 질문")
    assert "저장 알림을 \\| 추가한다." in section(text, "대기 중인 조정")
    assert "ADR-1 (확정, Q-1에서): 저장 위치: 로컬에 저장합니다." in section(text, "결정 기록")
    assert "초안(draft)" in section(text, "명세 PR") and pr["url"] in section(text, "명세 PR")
    resume = section(text, "재개 지점")
    assert "(`cycle`)" in resume and "D-2" in resume


def test_status_replays_open_directions_and_shows_latest_goals_deferrals_and_budget(tmp_path):
    project = make_project(tmp_path)
    commit_approval(project)
    digest = spec_digest(project)
    feature = "search"
    path = "spec/features/1-검색/REQ-100-제목으로-찾기.md"
    item = {"resolves": [1], "rule": "검색 규칙을 한곳에서 정합니다.",
            "authority": {"kind": "feature", "path": path, "heading": "REQ-100"}, "references": [],
            "changes": [{"feature": feature, "requirement": "REQ-100", "path": path, "action": "표현을 맞춥니다."}],
            "check": "일치 여부를 확인합니다.", "needs_owner": False, "question": ""}
    old = cycle_record(1, digest=digest)
    old["integrated"].update(verdict="fail", directions=[dict(item, id="I-1-1"), dict(item, id="I-1-2")],
                             findings=[{"level": "detail", "severity": "medium", "feature": feature,
                                        "requirement": "REQ-100", "text": "다시 확인합니다."}])
    latest = cycle_record(2, digest=digest)
    goal = "저장 결과가 일치합니다. " * 12
    latest["inputs"]["plan"] = {
        "assignments": [{"feature": "save-note", "goal": goal, "directions": [], "adjustments": []}],
        "deferred": [{"item": "I-1-1", "reason": "관련 변경을 다음 사이클에 함께 반영합니다."}],
        "summary": "저장을 먼저 고칩니다.", "order": ["save-note"],
        "predecessors": {"save-note": []}, "references": {"save-note": []},
    }
    latest["integrated"].update(verdict="fail", directions=[], previous=[
        {"id": "I-1-1", "status": "partial", "note": "일부 확인했습니다."},
        {"id": "I-1-2", "status": "obsolete", "note": "경로가 없어졌습니다."},
    ])
    for row in (old, latest):
        write(project, f"cycles/C-{row['cycle']}.md", specs.render_cycle_record(row, date=STAMP))
    text = section(render(project), "사이클 결과")
    assert "열린 통합 방향: 1건" in text and "`I-1-1` (일부 반영)" in text
    assert "종료된 통합 방향 `I-1-2`: 경로가 없어졌습니다." in text
    assert "`save-note` 목표: 저장 결과가 일치합니다." in text and goal not in text and "…" in text
    assert "`I-1-1` 보류: 관련 변경을 다음 사이클에 함께 반영합니다." in text
    assert "남은 사이클 예산: 1회" in text


def test_ready_pr_body_uses_clean_pushed_head_and_optional_review_records(tmp_path, capsys, monkeypatch):
    vaults = tmp_path / "Vaults"
    vaults.mkdir()
    repo = init_git_project(vaults, ["search"], approval="")
    project = repo / "demo"
    write(project, "spec/Outline.md", owner_page({"search": "찾기"}))
    (project / "spec/features/1-search").rename(project / "spec/features/1-찾기")
    fdoc = project / "spec/features/1-찾기/1-search.md"
    fdoc.rename(project / "spec/features/1-찾기/1-찾기.md")
    (project / "spec/features/1-찾기/1-찾기.md").write_text(
        (project / "spec/features/1-찾기/1-찾기.md").read_text(encoding="utf-8").replace("# 1. search", "# 1. 찾기"),
        encoding="utf-8",
    )
    direction(project, 2, "outline_approve")
    digest = spec_digest(project)
    write_cycle(project, 1, digest=digest, approval="D-2")
    record = cycle_record(2, decision="converged", digest=digest, approval="D-2", results={"search": "pass"})
    record["integrated"]["findings"] = [
        {"level": "detail", "severity": "low", "feature": "search", "requirement": "REQ-100", "text": "예시를 보완할 수 있습니다."}
    ]
    write(project, "cycles/C-2.md", specs.render_cycle_record(record, date=STAMP))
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
    args = ["pr-body", "demo"]

    assert status.main(args) == 0
    body = capsys.readouterr().out
    assert f"Specs@{head}" in body and "```mermaid\nflowchart LR\n" in body
    assert "예시를 보완할 수 있습니다." in body and "승인 요청 조건: 미충족" in body
    assert "- 최종 검토: 기록 없음" in body
    assert all(label not in body for label in ("대신 정한 것", "Outline과 근거"))

    # Exercise rendering at the parsed-record boundary.
    parse = specs._parse_cycle_file
    change = {"feature": "search", "path": "spec/features/1-search/REQ-100-기본-요구.md", "requirement": "REQ-100"}

    def reviewed(n, name, blob):
        cycle = parse(n, name, blob)
        if n == 1:
            cycle["outline_approval"] = "D-1"  # The latest approval is where the direction was judged resolved.
            cycle["integrated"]["directions"] = [
                {"id": did, "decided": choice, "rule": "검색 순서를 정합니다.", "changes": [change]}
                for did, choice in (("I-1-1", "정확한 말부터 찾습니다. 빠르기 때문입니다."),
                                    ("I-1-2", "아직 해결되지 않은 결정"))
            ]
        else:
            cycle["integrated"]["previous"] = [{"id": "I-1-1", "status": "resolved", "note": "확인했습니다."}]
            cycle["integrated"]["pins"] = {"brief": git(repo, "rev-parse", f"{head}:demo/brief.md")}
            cycle["final"] = {"verdict": "pass", "summary": "찾기 동작을 확인했습니다.", "findings": [], "directions": [],
                              "base_commit": "", "changed_nodes": ["page:search"], "digest": digest,
                              "items": [{"id": "page:search", "status": "met", "evidence": ["REQ-100"], "note": "검색"}]}
        return cycle

    monkeypatch.setattr(specs, "_parse_cycle_file", reviewed)
    assert status.main(args) == 0
    body = capsys.readouterr().out
    assert "| 기능: 1. 찾기 | 충족 | REQ-100 | 검색 |" in body
    assert "최종 검토 C-2: 통과" in body and "대신 정한 것\n\n- I-1-1: 정확한 말부터" in body
    assert "아직 해결되지 않은 결정" not in body and "승인 요청 조건: 충족" in body
    assert not status.decided_directions([reviewed(n, f"C-{n}.md", (checkout / f"demo/cycles/C-{n}.md").read_bytes())
                                         for n in (1, 2)], [
        {"id": "D-3", "kind": "adjust", "status": "applied", "directives": ["D1: I-1-1 대신 가나다 순으로 찾습니다."]}
    ])
    git(repo, "update-ref", "refs/heads/main", head)  # An earlier merged spec already showed its choices.
    assert "대신 정한 것" not in status.render_pr_body(repo, "demo", head)
    git(repo, "update-ref", "refs/heads/main", f"{head}^")
    generated = render(checkout / "demo")
    assert "C-2: 통과 (전체 읽기, 대상 노드 1개). 찾기 동작을 확인했습니다." in section(generated, "최종 검토")
    assert "- I-1-1: 정확한 말부터" in section(generated, "대신 정한 것")

    changed = write(checkout / "demo", "draft.txt", "dirty")
    assert status.main(args) == 1 and not capsys.readouterr().out
    changed.unlink()
    git(repo, "update-ref", "refs/remotes/origin/demo", f"{head}^")
    assert status.main(args) == 1 and not capsys.readouterr().out

    question(checkout / "demo")
    asked = commit(checkout, "demo")
    with pytest.raises(ValueError, match="차단 질문"):
        status.render_pr_body(repo, "demo", asked)
    question(checkout / "demo", status="answered", answer="로컬")
    adr = decision(checkout / "demo")
    adr.write_text(adr.read_text().replace("status: accepted", "status: |\n  accepted"))
    changed_head = commit(checkout, "demo")
    body = status.render_pr_body(repo, "demo", changed_head)
    assert "승인 요청 조건: 미충족" in body and "승인된 결정 기록이 바뀌었습니다" in body


def test_same_inputs_give_same_bytes(tmp_path):
    first = full_project(tmp_path / "one")
    second = full_project(tmp_path / "two")
    text = render(first)
    assert render(first).encode() == text.encode() == render(second).encode()
    write(first, "STATUS.md", text)
    assert render(first) == text
    assert str(tmp_path) not in text
    assert render(first, observed_at="2026-12-05T00:00:00+00:00") != text


def test_feature_edited_by_halted_detail_awaits_reverification(tmp_path):
    project = make_project(tmp_path)
    direction(project, 1, "outline_approve")
    write_cycle(project, 1, results={"search": "pass", "save-note": "pass"},
                digest=spec_digest(project))
    write_cycle(project, 2, decision="stop", stop_reason="question", results={})

    features = section(render(project), "기능 목록")
    assert "| `search` | REQ-100..REQ-199 | 2 | C-2 재검증 대기 |" in features
    assert "| `save-note` | REQ-200..REQ-299 | 1 | C-1 통과 |" in features

    write_cycle(project, 3, results={"search": "pass"}, digest=spec_digest(project))

    features = section(render(project), "기능 목록")
    assert "| `search` | REQ-100..REQ-199 | 2 | C-3 통과 |" in features


def test_skipped_detail_still_reports_precycle_changes(tmp_path):
    project = make_project(tmp_path)
    direction(project, 1, "outline_approve")
    digest = spec_digest(project)
    write_cycle(project, 1, results={"search": "pass", "save-note": "pass"}, digest=digest)
    record = cycle_record(2, results={"save-note": "pass"}, digest=digest)
    record["detail"].update(scope=[], skipped=True, changed_features=["search"])
    write(project, "cycles/C-2.md", specs.render_cycle_record(record, date=STAMP))
    features = section(render(project), "기능 목록")
    assert "| `search` | REQ-100..REQ-199 | 2 | C-2 재검증 대기 |" in features
    assert "| `save-note` | REQ-200..REQ-299 | 1 | C-2 통과 |" in features


def test_merged_detail_pass_and_queued_adjustment_progress(tmp_path):
    project = make_project(tmp_path)
    direction(project, 1, "outline_approve")
    direction(project, 2, "adjust")
    direction(project, 3, "adjust", "applied")
    record = extended_cycle_record()
    record["adjustments_status"]["D-2"]["features"]["save-note"] = "not_applied"
    record["adjustments_status"]["D-3"] = {"status": "queued", "features": {"search": "not_applied"}}
    write(project, "cycles/C-1.md", specs.render_cycle_record(record, date=STAMP))
    assert "| `search` | REQ-100..REQ-199 | 2 | C-1 통과 |" in section(render(project), "기능 목록")
    write_cycle(project, 2, results={"save-note": "outline_proposal"})
    latest = cycle_record(3, results={})
    latest["detail"]["changed_features"] = []
    write(project, "cycles/C-3.md", specs.render_cycle_record(latest, date=STAMP))
    features = section(render(project), "기능 목록")
    assert "C-2 재검증 대기" in features
    assert "C-2 Outline 변경 제안" in features
    adjustments = section(render(project), "대기 중인 조정")
    assert "C-1 기능별 반영 상태: `save-note` 미반영, `search` 반영 불필요" in adjustments
    assert "D-3" not in adjustments


@pytest.mark.parametrize(("pr", "label", "mode"), [
    (None, "아직 없음", "CYCLE"),
    ({"state": "none", "draft": False, "approved": False}, "아직 없음", "CYCLE"),
    ({"state": "merged", "draft": False, "approved": True}, "병합됨", "APPROVED"),
    ({"state": "open", "draft": False, "approved": True}, "승인됨, 병합 전", "PENDING"),
])
def test_pr_states(tmp_path, pr, label, mode):
    project = make_project(tmp_path)
    commit_approval(project)
    text = render(project, pr=pr)
    assert label in section(text, "명세 PR") and f"(`{mode}`)" in text


def test_intake_shows_brief_resume_note(tmp_path):
    project = tmp_path / "demo"
    write(project, "brief.md", "## 사용자 원문\n말\n## 대화 재개 지점\n대상 사용자를 정하는 중\n")
    text = render(project)
    assert "(`INTAKE`)" in text and "아직 Outline이 없습니다." in text
    assert "`spec/` 다이제스트: 아직 없음" in text
    assert "> 대상 사용자를 정하는 중" in section(text, "재개 지점")


def test_legacy_blocking_and_pending_revision(tmp_path):
    legacy = tmp_path / "old"
    write(legacy, "levels/L0.md", "old")
    assert "이전 방식" in render(legacy)
    project = make_project(tmp_path)
    direction(project, 1, "outline_revise", "confirmed", directives=["검색을 나눈다."])
    text = render(project)
    assert "수정 지시 D-1 (확정, 반영 전)" in text and "D1: 검색을 나눈다." in text
    question(project)
    assert "답이 필요한 질문: Q-1" in section(render(project), "재개 지점")


def test_open_question_without_a_requirement(tmp_path):
    project = make_project(tmp_path)
    path = question(project)
    path.write_text(path.read_text().replace("requirement: REQ-100", "requirement: none"))
    assert "Q-1 (진행을 막는 질문, 관련 요구사항 없음)" in section(render(project), "열린 질문")


def test_unfinished_outline_is_reported_but_bad_records_raise(tmp_path):
    project = make_project(tmp_path)
    write(project, "spec/Outline.md", "# 미완성\n")
    assert "기능 목록을 읽을 수 없습니다" in render(project)
    write(project, "directions/D-1.md", "broken")
    with pytest.raises(ValueError):
        render(project)


@pytest.mark.parametrize("changes", [
    {"source_commit": ""}, {"source_commit": "a b"}, {"observed_at": "now"},
    {"pr": {"state": "open"}}, {"pr": []},
    {"pr": {"state": "none", "draft": False, "approved": False, "url": "two words"}},
])
def test_invalid_inputs(tmp_path, changes):
    with pytest.raises(ValueError):
        render(make_project(tmp_path), **changes)


def test_cli_prints_or_writes(tmp_path, capsys):
    project = full_project(tmp_path)
    arguments = ["render", "--specs", str(tmp_path), "--project", "demo", "--source-commit", COMMIT,
                 "--observed-at", STAMP, "--pr-state", "open", "--pr-draft", "false",
                 "--pr-approved", "false", "--pr-url", "https://example.invalid/pull/3"]
    expected = render(project, pr={"state": "open", "draft": False, "approved": False,
                                   "url": "https://example.invalid/pull/3"})
    assert status.main(arguments) == 0
    assert capsys.readouterr().out == expected
    assert not (project / "STATUS.md").exists()
    assert status.main([*arguments, "--write"]) == 0
    assert (project / "STATUS.md").read_bytes() == expected.encode()
    assert sorted(path.name for path in project.iterdir() if path.is_file()) == ["STATUS.md"]


def test_cli_errors(tmp_path, capsys):
    base = ["render", "--specs", str(tmp_path), "--source-commit", COMMIT, "--observed-at", STAMP]
    assert status.main([*base, "--project", "demo"]) == 1
    assert status.main([*base, "--project", "../x"]) == 1
    assert capsys.readouterr().err
    for extra in (["--pr-url", "https://example.invalid"], ["--pr-state", "open"]):
        with pytest.raises(SystemExit):
            status.main([*base, "--project", "demo", *extra])


def test_feature_list_uses_the_map_and_overview_title(tmp_path):
    project = make_project(tmp_path)
    direction(project, 1, "outline_approve")
    write_cycle(project, 1)

    features = section(render(project), "기능 목록")
    assert "제목: 검색 서비스" in features
    assert "| `search` | REQ-100..REQ-199 | 2 | C-1 통과 | 문서를 찾습니다. |" in features
    assert "| `save-note` | REQ-200..REQ-299 | 1 | C-1 리뷰 횟수 소진 |" in features

    (project / "spec/features/2-메모-저장/REQ-200-저장.md").write_text("---\ntags: [층/요구사항]\n---\n## 깨진 제목\n", encoding="utf-8")
    assert "| `save-note` | REQ-200..REQ-299 | 읽을 수 없음 |" in section(render(project), "기능 목록")


def test_untitled_decision_shows_its_text(tmp_path):
    project = full_project(tmp_path)
    record = project / "decisions/ADR-1.md"
    record.write_text(record.read_text().replace("\n# ADR-1: 저장 위치\n", ""))
    assert "ADR-1 (확정, Q-1에서): 로컬에 저장합니다." in section(render(project), "결정 기록")
