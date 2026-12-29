"""Revision 2 mode precedence."""

import json

import pytest

from productforge import modes, specs
from productforge.gate import spec_digest
from test_spec_v2_workflows import commit, git, project as git_project
from test_specs import STAMP, cycle_record, decision, direction as write_direction, make_project, question, write, write_cycle


T1 = "2026-12-04T01:00:00Z"
T2 = "2026-12-04T02:00:00Z"
T3 = "2026-12-04T03:00:00Z"
NONE = None
DRAFT = {"state": "open", "draft": True, "approved": False}
OPEN = {"state": "open", "draft": False, "approved": False}
APPROVED_OPEN = {"state": "open", "draft": False, "approved": True}
MERGED = {"state": "merged", "draft": False, "approved": True}


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path)


def direction(project, n, kind, status=None, **kwargs):
    path = write_direction(project, n, kind, status, **kwargs)
    if kind in {"outline_approve", "outline_revise"} and status != "draft":
        repo = project.parent
        if not (repo / ".git").exists():
            git(repo, "init", "-b", "demo")
            git(repo, "config", "user.name", "Test Author")
            git(repo, "config", "user.email", "test@example.invalid")
            git(repo, "config", "commit.gpgsign", "false")
        commit(repo, "demo/spec", f"demo/directions/D-{n}.md")
    return path


def approved(project, n=1):
    return direction(project, n, "outline_approve", date=T1)


def assert_mode(project, mode, action, pr=None):
    result = modes.derive_mode(project.parent, project.name, spec_pr=pr)
    assert set(result) == {"mode", "next_action", "reasons", "cycle", "outline_approval",
                           "pending_directions", "queued_adjustments"}
    assert (result["mode"], result["next_action"]) == (mode, action), result
    assert result["reasons"] and all(isinstance(reason, str) for reason in result["reasons"])
    return result


# --- INTAKE and legacy ----------------------------------------------------------


@pytest.mark.parametrize("pr", [NONE, DRAFT])
def test_intake_without_outline(tmp_path, pr):
    result = assert_mode(tmp_path / "demo", "INTAKE", "intake_or_outline", pr)
    assert result["cycle"] is None and result["outline_approval"] is None
    write(tmp_path / "demo", "brief.md", "https://example.invalid/1\n")
    write(tmp_path / "demo", "STATUS.md", "READY")
    assert_mode(tmp_path / "demo", "INTAKE", "intake_or_outline", pr)


@pytest.mark.parametrize(("pr", "mode", "action"), [
    (NONE, "INTAKE", "intake_or_outline"), (DRAFT, "INTAKE", "intake_or_outline"),
    (OPEN, "PENDING", "wait_for_approval"), (MERGED, "APPROVED", "wait_for_build_request"),
])
def test_legacy_layout_follows_pr_first(tmp_path, pr, mode, action):
    project = tmp_path / "demo"
    write(project, "spec/behavior.md", "## REQ-1: x\n")
    write(project, "levels/L0.md", "old")
    write(project, "steering/S-1.md", "old")
    result = assert_mode(project, mode, action, pr)
    if mode == "INTAKE":
        assert any("Legacy revision 1 layout (levels/, steering/)" in r for r in result["reasons"])


# --- OUTLINE_REVIEW -------------------------------------------------------------


@pytest.mark.parametrize("pr", [NONE, DRAFT])
def test_unapproved_outline_is_reviewed(project, pr):
    assert_mode(project, "OUTLINE_REVIEW", "outline_review", pr)


@pytest.mark.parametrize(("status", "action"), [("draft", "outline_review"), ("confirmed", "outline_round")])
@pytest.mark.parametrize("pr", [NONE, OPEN, MERGED])
def test_unapplied_revision_after_approval(project, status, action, pr):
    approved(project)
    direction(project, 2, "outline_revise", status)
    if status == "draft":
        modes_by_pr = [("CYCLE", "cycle"), ("PENDING", "wait_for_approval"), ("APPROVED", "wait_for_build_request")]
        mode, next_action = modes_by_pr[[NONE, OPEN, MERGED].index(pr)]
        assert assert_mode(project, mode, next_action, pr)["outline_approval"] == "D-1"
    else:
        result = assert_mode(project, "OUTLINE_REVIEW", action, pr)
        assert result["pending_directions"] == ["D-2"] and result["outline_approval"] is None


def test_newest_pending_revision_decides_action(project):
    direction(project, 1, "outline_revise", "confirmed")
    direction(project, 2, "outline_revise", "draft")
    assert_mode(project, "OUTLINE_REVIEW", "outline_review")


def test_applied_revision_needs_new_approval(project):
    approved(project)
    direction(project, 2, "outline_revise", "applied")
    result = assert_mode(project, "OUTLINE_REVIEW", "outline_review")
    assert result["pending_directions"] == []
    direction(project, 3, "outline_approve")
    assert assert_mode(project, "CYCLE", "cycle")["outline_approval"] == "D-3"


def test_revision_before_approval_is_superseded(project):
    direction(project, 1, "outline_revise", "draft")
    approved(project, 2)
    assert assert_mode(project, "CYCLE", "cycle")["pending_directions"] == []


def test_outline_stop_until_new_approval(project):
    approved(project)
    write_cycle(project, 1, decision="stop", stop_reason="outline")
    result = assert_mode(project, "OUTLINE_REVIEW", "outline_review", DRAFT)
    assert result["cycle"] == 1 and result["outline_approval"] == "D-1"
    direction(project, 2, "outline_approve")
    assert_mode(project, "CYCLE", "cycle", DRAFT)


def test_outline_stop_resumes_when_the_owner_keeps_the_page(tmp_path, monkeypatch):
    repo = git_project(tmp_path, ["search"], approval="D-1")
    project = repo / "demo"
    digest = spec_digest(project)
    record = cycle_record(1, decision="stop", stop_reason="outline", digest=digest)
    record["integrated"]["pins"] = {"outline_approval": "D-1", "outline_commit": git(repo, "rev-parse", "HEAD"),
                                   "outline_digest": digest, "brief": "", "directions": {}, "decisions": {}}
    write(project, "cycles/C-1.md", specs.render_cycle_record(record, date=STAMP))
    question(project, 1)
    monkeypatch.setattr(modes, "open_directions", lambda _cycles: {"I-1-1": {"outline": True, "question_id": "Q-1"}})
    assert_mode(project, "INTERVIEW", "interview")
    question(project, 1, status="answered", answer="그대로 둡니다.")
    write(project, "spec/features/1-search/기준/기준-1-01-순서.md",
          "---\ntags: [층/기준]\n---\n# 기준-1-01: 순서\n\n먼저 찾습니다.\n")
    assert "다음 통합 검토" in assert_mode(project, "CYCLE", "cycle")["reasons"][0]

    monkeypatch.setattr(modes.registry, "spec_cycle_allowance", lambda: 1)
    assert "남은 사이클이 없습니다" in assert_mode(project, "HALTED", "report_halt")["reasons"][0]
    direction(project, 2, "adjust")
    assert_mode(project, "CYCLE", "cycle")  # A genuinely new adjust resets ordinary allowance.
    page = project / "spec/Outline.md"
    approved_page = page.read_bytes()
    page.write_bytes(approved_page + b"\nPage changed.\n")
    assert_mode(project, "OUTLINE_REVIEW", "outline_review")
    page.write_bytes(approved_page)
    direction(project, 3, "outline_revise")
    assert_mode(project, "OUTLINE_REVIEW", "outline_round")


def test_outline_stop_ignores_queued_adjustment(project):
    approved(project)
    write_cycle(project, 1, decision="stop", stop_reason="outline")
    direction(project, 2, "adjust")
    assert_mode(project, "OUTLINE_REVIEW", "outline_review")


# --- CYCLE, READY, HALTED -------------------------------------------------------


@pytest.mark.parametrize("pr", [NONE, DRAFT])
def test_first_and_continued_cycle(project, pr):
    approved(project)
    assert assert_mode(project, "CYCLE", "cycle", pr)["cycle"] is None
    write_cycle(project, 1)
    assert assert_mode(project, "CYCLE", "cycle", pr)["cycle"] == 1


@pytest.mark.parametrize("pr", [NONE, DRAFT])
def test_converged_current_digest_is_ready(project, pr):
    approved(project)
    from stub_spec_review import final_pass

    digest = spec_digest(project)
    write_cycle(project, 1, decision="converged", digest=digest)
    assert_mode(project, "CYCLE", "cycle", pr)
    record = dict(cycle_record(1, decision="converged", digest=digest), final=final_pass(digest))
    write(project, "cycles/C-1.md", specs.render_cycle_record(record, date=STAMP))
    assert_mode(project, "READY", "mark_ready", pr)
    write(project, "STATUS.md", "records outside spec/ keep the digest\n")
    assert_mode(project, "READY", "mark_ready", pr)
    write(project, "spec/features/1-검색/기준/기준-1-02-순서.md",
          "---\ntags: [층/기준]\n---\n# 기준-1-02: 바뀜\n")
    result = assert_mode(project, "CYCLE", "cycle", pr)
    assert "명세가 바뀌었습니다" in result["reasons"][0]


@pytest.mark.parametrize("status", ["status: accepted", "status: |\n  accepted"], ids=["scalar", "block"])
def test_adr_accepted_after_convergence_needs_another_final_review(project, status):
    approved(project)
    from stub_spec_review import final_pass

    digest = spec_digest(project)
    write(project, "cycles/C-1.md", specs.render_cycle_record(
        dict(cycle_record(1, decision="converged", digest=digest), final=final_pass(digest)), date=STAMP))
    question(project, 1, status="answered", answer="로컬")
    adr = decision(project, 1)
    accepted = adr.read_text()
    adr.write_text(accepted.replace("status: accepted", "status: proposed"))
    assert_mode(project, "READY", "mark_ready")
    adr.write_text(accepted.replace("status: accepted", status))
    assert specs.parse_decisions(project)[0]["status"] == "accepted"
    assert "결정 기록이 바뀌었습니다" in assert_mode(project, "CYCLE", "cycle")["reasons"][0]


def test_latest_cycle_wins_numerically(project):
    approved(project)
    write_cycle(project, 9, decision="stop", stop_reason="error")
    from stub_spec_review import final_pass

    digest = spec_digest(project)
    record = dict(cycle_record(10, decision="converged", digest=digest), final=final_pass(digest))
    write(project, "cycles/C-10.md", specs.render_cycle_record(record, date=STAMP))
    assert assert_mode(project, "READY", "mark_ready")["cycle"] == 10


@pytest.mark.parametrize("reason", ["no_progress", "cycle_budget", "error"])
@pytest.mark.parametrize("pr", [NONE, DRAFT])
def test_halted_until_adjusted(project, reason, pr):
    approved(project)
    write_cycle(project, 1, decision="stop", stop_reason=reason)
    assert_mode(project, "HALTED", "report_halt", pr)
    direction(project, 2, "adjust", "applied")
    assert_mode(project, "HALTED", "report_halt", pr)
    direction(project, 3, "adjust")
    assert assert_mode(project, "CYCLE", "cycle", pr)["queued_adjustments"] == ["D-3"]


def test_halted_invalid_integration_directions_explain_owner_confirmed_retry(project):
    approved(project)
    record = cycle_record(1, decision="stop", stop_reason="invalid_directions", digest=spec_digest(project))
    record["integrated"].update(verdict="fail", directions=[], previous=[])
    write(project, "cycles/C-1.md", specs.render_cycle_record(record, date=STAMP))
    mode = assert_mode(project, "HALTED", "report_halt")
    assert "valid directions" in mode["reasons"][0] and "owner" in mode["reasons"][0]


def test_new_approval_leaves_halt_and_convergence(project):
    approved(project)
    write_cycle(project, 1, decision="converged", digest=spec_digest(project))
    direction(project, 2, "outline_approve")
    assert_mode(project, "CYCLE", "cycle")


def test_answered_question_stop_continues(project):
    approved(project)
    write_cycle(project, 1, decision="stop", stop_reason="question")
    question(project)
    assert_mode(project, "INTERVIEW", "interview")
    question(project, status="answered", answer="로컬")
    assert_mode(project, "CYCLE", "cycle")


# --- PENDING, APPROVED, INTERVIEW -----------------------------------------------


@pytest.mark.parametrize("pr", [OPEN, APPROVED_OPEN])
def test_ready_for_review_pr_is_pending(project, pr):
    approved(project)
    write_cycle(project, 1, decision="converged", digest=spec_digest(project))
    assert_mode(project, "PENDING", "wait_for_approval", pr)


@pytest.mark.parametrize("pr", [OPEN, MERGED])
def test_queued_adjustment_overrides_pr(project, pr):
    approved(project)
    write_cycle(project, 1, decision="converged", digest=spec_digest(project))
    direction(project, 2, "adjust")
    assert_mode(project, "CYCLE", "cycle", pr)


def test_merged_is_approved_never_build(project):
    approved(project)
    write_cycle(project, 1, decision="converged", digest=spec_digest(project))
    direction(project, 2, "adjust", "applied")
    assert_mode(project, "APPROVED", "wait_for_build_request", MERGED)


@pytest.mark.parametrize("pr", [NONE, DRAFT, OPEN, MERGED])
def test_blocking_question_precedes_everything_but_park(project, pr):
    direction(project, 1, "outline_revise", "confirmed")
    question(project)
    assert_mode(project, "INTERVIEW", "interview", pr)
    direction(project, 2, "park", date=T2)
    assert_mode(project, "PARKED", "resume_or_switch", pr)


@pytest.mark.parametrize("fields", [{"blocking": "false"}, {"status": "answered", "answer": "답"}])
def test_nonblocking_and_answered_questions_do_not_interview(project, fields):
    question(project, **fields)
    assert_mode(project, "OUTLINE_REVIEW", "outline_review")


# --- PARKED ---------------------------------------------------------------------


@pytest.mark.parametrize("pr", [NONE, DRAFT, OPEN, MERGED])
def test_park_until_resume(project, pr):
    approved(project)
    direction(project, 2, "park", date=T2)
    assert_mode(project, "PARKED", "resume_or_switch", pr)
    direction(project, 3, "resume", date=T3)
    assert modes.derive_mode(project.parent, "demo", spec_pr=pr)["mode"] != "PARKED"
    direction(project, 4, "park", date=T3)
    assert_mode(project, "PARKED", "resume_or_switch", pr)


def test_newer_cycle_or_merge_lifts_park(project):
    approved(project)
    write_cycle(project, 1, date=T1)
    direction(project, 2, "park", date=T2)
    assert_mode(project, "PARKED", "resume_or_switch")
    assert_mode(project, "PARKED", "resume_or_switch", {**MERGED, "merged_at": T1})
    assert_mode(project, "PARKED", "resume_or_switch", {**MERGED, "merged_at": None})
    assert_mode(project, "APPROVED", "wait_for_build_request", {**MERGED, "merged_at": T3})
    write_cycle(project, 2, date="2026-12-04T02:00:00.5+00:00")
    assert_mode(project, "CYCLE", "cycle")


# --- fail closed ----------------------------------------------------------------


@pytest.mark.parametrize("pr", [
    {}, {"state": "open", "approved": False}, {**DRAFT, "state": "closed"},
    {**DRAFT, "approved": "true"}, {**DRAFT, "draft": 1}, [], {**DRAFT, "other": 1},
    {**MERGED, "merged_at": "yesterday"}, {**MERGED, "merged_at": 5},
])
def test_invalid_pr_states_rejected(tmp_path, pr):
    with pytest.raises(ValueError):
        modes.derive_mode(tmp_path, "demo", spec_pr=pr)


@pytest.mark.parametrize("name", ["directions/D-1.md", "cycles/C-1.md", "questions/Q-1.md",
                                  "directions/extra.md"])
def test_malformed_record_is_never_skipped(project, name):
    direction(project, 2, "park")
    write(project, name, "broken")
    with pytest.raises(ValueError):
        modes.derive_mode(project.parent, "demo", spec_pr=MERGED)


def test_invalid_project_and_links(tmp_path):
    for name in ("../escape", "main", "wt", "_contract"):
        with pytest.raises(ValueError):
            modes.derive_mode(tmp_path, name)
    project = make_project(tmp_path, "real")
    (tmp_path / "demo").symlink_to(project)
    with pytest.raises(ValueError, match="symbolic"):
        modes.derive_mode(tmp_path, "demo")
    (project / "spec/Outline.md").rename(project / "Outline.md")
    (project / "spec/Outline.md").symlink_to(project / "Outline.md")
    with pytest.raises(ValueError, match="symbolic"):
        modes.derive_mode(tmp_path, "real")


def test_cli_returns_live_decisions_without_the_conversation(project, tmp_path, capsys):
    question(project, 1, status="answered", answer="로컬")
    question(project, 2, status="answered", answer="둘 다")
    decision(project, 1)
    write(project, "decisions/ADR-2.md",
          '---\nstatus: accepted\ncontext: "탐색"\ndecision: "읽기는 Obsidian, 결정은 \\"Herdr\\"에서 합니다."\n'
          'consequences: "없음"\nsource_question: ../questions/Q-2.md\n---\n\n## 제외한 선택지\n- 웹 화면\n')
    assert modes.main(["demo", "--specs-root", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["decisions"] == [
        {"id": "ADR-1", "source_question": "Q-1", "decision": "로컬에 저장합니다."},
        {"id": "ADR-2", "source_question": "Q-2",
         "decision": '읽기는 Obsidian, 결정은 "Herdr"에서 합니다.'}]
    old = project / "decisions/ADR-1.md"
    accepted = old.read_text()
    for status in ("superseded", "proposed"):
        old.write_text(accepted.replace("status: accepted", f"status: {status}"))
        assert modes.main(["demo", "--specs-root", str(tmp_path)]) == 0
        assert [item["id"] for item in json.loads(capsys.readouterr().out)["decisions"]] == ["ADR-2"]
    old.write_text(accepted.replace("decision: 로컬에 저장합니다.", 'decision: |\n  "로컬"'))
    assert modes.main(["demo", "--specs-root", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["decisions"][0]["decision"] == '"로컬"'


@pytest.mark.parametrize("pr", [NONE, DRAFT, OPEN, MERGED])
def test_exploration_hold_stops_a_converged_project(project, pr):
    approved(project)
    write_cycle(project, 1, decision="converged", digest=spec_digest(project),
                results={"search": "pass", "save-note": "pass"})
    assert modes.derive_mode(project.parent, "demo", spec_pr=pr)["mode"] != "INTERVIEW"
    question(project, 9)
    assert modes.derive_mode(project.parent, "demo", spec_pr=pr)["mode"] == "INTERVIEW"


def test_cli_reads_pr_and_never_writes(project, tmp_path, capsys):
    approved(project)
    pr_file = tmp_path / "pr.json"
    pr_file.write_text(json.dumps(MERGED))
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    assert modes.main(["demo", "--specs-root", str(tmp_path), "--pr-json", str(pr_file)]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["mode"] == "APPROVED" and output["next_action"] == "wait_for_build_request"
    assert output["outline_approval"] == "D-1"
    assert before == {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    pr_file.write_text("{")
    assert modes.main(["demo", "--specs-root", str(tmp_path), "--pr-json", str(pr_file)]) == 1
    assert capsys.readouterr().err


def test_feature_document_must_not_be_a_link(project, tmp_path):
    (project / "spec/features/1-검색/1-검색.md").rename(tmp_path / "1-검색.md")
    (project / "spec/features/1-검색/1-검색.md").symlink_to(tmp_path / "1-검색.md")
    with pytest.raises(ValueError, match="symbolic links"):
        modes.derive_mode(project.parent, project.name)
