"""Revision 2 mode precedence and the revision 1 record readers still in use."""

import json

import pytest

from productforge import modes
from productforge.gate import spec_digest
from test_specs import direction, make_project, question, write, write_cycle


T1 = "2026-12-04T01:00:00Z"
T2 = "2026-12-04T02:00:00Z"
T3 = "2026-12-04T03:00:00Z"
STAMP = "2026-12-01T10:00:00Z"
LATER = "2026-12-01T10:00:01+00:00"
STEERING = {"level": 0, "next": "advance", "recorded_by": "dialogue", "date": LATER}
STEERING_BODY = "\n## User words\n\n기능을 더 자세히 써 주세요.\n\n## Directives\n\n- D1: 동작을 구체화한다.\n"
CHANGE = {"lane": 1, "status": "open", "requirements": "REQ-3, REQ-7", "confirmed_by": "user"}
CHANGE_BODY = "\n## Request\n\n목록을 정렬해 주세요.\n\n## Lane\n\n동작 변경: 예. lane 1로 확인함.\n\n## Delta\n"
NONE = None
DRAFT = {"state": "open", "draft": True, "approved": False}
OPEN = {"state": "open", "draft": False, "approved": False}
APPROVED_OPEN = {"state": "open", "draft": False, "approved": True}
MERGED = {"state": "merged", "draft": False, "approved": True}


def record(path, fields, body=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\n" + "".join(f"{key}: {value}\n" for key, value in fields.items()) + "---\n" + body,
                    encoding="utf-8")
    return path


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path)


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
    write_cycle(project, 1, decision="converged", digest=spec_digest(project))
    assert_mode(project, "READY", "mark_ready", pr)
    write(project, "STATUS.md", "records outside spec/ keep the digest\n")
    assert_mode(project, "READY", "mark_ready", pr)
    write(project, "spec/features/search.md", "# 바뀜\n")
    result = assert_mode(project, "CYCLE", "cycle", pr)
    assert "changed after" in result["reasons"][0]


def test_latest_cycle_wins_numerically(project):
    approved(project)
    write_cycle(project, 9, decision="stop", stop_reason="error")
    write_cycle(project, 10, decision="converged", digest=spec_digest(project))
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
    (project / "spec/index.md").rename(project / "index.md")
    (project / "spec/index.md").symlink_to(project / "index.md")
    with pytest.raises(ValueError, match="symbolic"):
        modes.derive_mode(tmp_path, "real")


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


# --- revision 1 readers used by the running workflows ---------------------------


@pytest.mark.parametrize(("parser", "fields", "body"), [
    (modes.parse_steering, STEERING, STEERING_BODY),
    (modes.parse_change, CHANGE, CHANGE_BODY),
])
@pytest.mark.parametrize("damage", ["opening", "closing", "nested", "duplicate", "unknown", "missing"])
def test_malformed_front_matter_rejected(tmp_path, parser, fields, body, damage):
    path = record(tmp_path / "record.md", fields, body)
    text = path.read_text()
    if damage == "opening":
        text = text.removeprefix("---\n")
    elif damage == "closing":
        text = text.replace("\n---\n", "\n", 1)
    elif damage == "nested":
        text = text.replace("---\n", "---\n  invalid: nested\n", 1)
    elif damage == "duplicate":
        key = next(iter(fields))
        text = text.replace("---\n", f"---\n{key}: {fields[key]}\n", 1)
    elif damage == "unknown":
        text = text.replace("---\n", "---\nunknown: value\n", 1)
    else:
        key = next(iter(fields))
        text = text.replace(f"{key}: {fields[key]}\n", "", 1)
    path.write_text(text)
    with pytest.raises(ValueError):
        parser(path)


@pytest.mark.parametrize(("parser", "base", "body", "key", "value"), [
    (modes.parse_steering, STEERING, STEERING_BODY, "next", "stop"),
    (modes.parse_steering, STEERING, STEERING_BODY, "recorded_by", "manager"),
    (modes.parse_change, CHANGE, CHANGE_BODY, "lane", "0"),
    (modes.parse_change, CHANGE, CHANGE_BODY, "status", "closed"),
    (modes.parse_change, CHANGE, CHANGE_BODY, "confirmed_by", "manager"),
    (modes.parse_change, CHANGE, CHANGE_BODY, "requirements", "REQ-3, REQ-3"),
    (modes.parse_change, CHANGE, CHANGE_BODY, "requirements", "REQ-0"),
    (modes.parse_change, CHANGE, CHANGE_BODY, "requirements", "REQ-3,"),
])
def test_invalid_field_values(tmp_path, parser, base, body, key, value):
    with pytest.raises(ValueError):
        parser(record(tmp_path / "record.md", {**base, key: value}, body))


@pytest.mark.parametrize("parser,base,body", [(modes.parse_steering, STEERING, STEERING_BODY)])
@pytest.mark.parametrize("date", ["2026-12-01", "2026-12-01T10:00:00", "2026-12-01T10:00:00+09:00",
                                  "2026-02-30T10:00:00Z", "2026-12-01T25:00:00Z"])
def test_invalid_dates(tmp_path, parser, base, body, date):
    with pytest.raises(ValueError):
        parser(record(tmp_path / "record.md", {**base, "date": date}, body))


@pytest.mark.parametrize("body", ["", STEERING_BODY.replace("## User words", "## Words"),
                                  STEERING_BODY.replace("- D1:", "- D0:"),
                                  STEERING_BODY + "- D1: 중복\n",
                                  STEERING_BODY.replace("- D1: 동작을 구체화한다.", "")])
def test_invalid_steering_body(tmp_path, body):
    with pytest.raises(ValueError):
        modes.parse_steering(record(tmp_path / "S-1.md", STEERING, body))


def test_valid_records_preserve_typed_fields_and_words(tmp_path):
    parsed = modes.parse_steering(record(tmp_path / "S-1.md", STEERING, STEERING_BODY))
    assert parsed["user_words"] == "기능을 더 자세히 써 주세요."
    assert parsed["directives"] == [{"id": "D1", "text": "동작을 구체화한다."}]
    for lane in (1, 2):
        parsed = modes.parse_change(record(tmp_path / "CR-1.md", {**CHANGE, "lane": lane}, CHANGE_BODY))
        assert parsed["lane"] == lane
        assert parsed["requirements"] == ["REQ-3", "REQ-7"]
        assert parsed["delta"] == ""
    with pytest.raises(ValueError):
        modes.parse_change(record(tmp_path / "CR-1.md", {**CHANGE, "status": "applied"}, CHANGE_BODY))
    assert modes.parse_change(record(tmp_path / "CR-1.md", {**CHANGE, "status": "applied"},
                                     CHANGE_BODY + "정렬 기준을 추가함.\n"))["delta"]


@pytest.mark.parametrize("body", ["", CHANGE_BODY.replace("## Request", "## 요청"),
                                  CHANGE_BODY.replace("목록을 정렬해 주세요.", ""),
                                  CHANGE_BODY.replace("동작 변경: 예. lane 1로 확인함.", "")])
def test_invalid_change_body(tmp_path, body):
    with pytest.raises(ValueError):
        modes.parse_change(record(tmp_path / "CR-1.md", CHANGE, body))


def test_revision_1_record_values_may_be_json_quoted(tmp_path):
    parsed = modes.parse_steering(record(tmp_path / "S-1.md",
                                         {**STEERING, "next": '"advance"', "date": f'"{LATER}"'},
                                         STEERING_BODY))
    assert parsed["next"] == "advance" and parsed["date"] == LATER
