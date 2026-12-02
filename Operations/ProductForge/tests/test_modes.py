"""Mode precedence and strict read-only lifecycle record parsing."""

import json

import pytest

from productforge import modes


STAMP = "2026-12-01T10:00:00Z"
LATER = "2026-12-01T10:00:01+00:00"
LEVEL = {"level": 0, "result": "ready", "digest": "sha256:" + "a" * 64,
         "workflow_id": "pf-demo-spec-l0", "date": STAMP}
STEERING = {"level": 0, "next": "advance", "recorded_by": "dialogue", "date": LATER}
STEERING_BODY = "\n## User words\n\n기능을 더 자세히 써 주세요.\n\n## Directives\n\n- D1: 동작을 구체화한다.\n"
CHANGE = {"lane": 1, "status": "open", "requirements": "REQ-3, REQ-7", "confirmed_by": "user"}
CHANGE_BODY = "\n## Request\n\n목록을 정렬해 주세요.\n\n## Lane\n\n동작 변경: 예. lane 1로 확인함.\n\n## Delta\n"
QUESTION = {"blocking": "true", "requirement": "REQ-1", "raised_by": "reviewer",
            "status": "open", "answer": "null"}


def record(path, fields, body=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\n" + "".join(f"{key}: {value}\n" for key, value in fields.items()) + "---\n" + body,
                    encoding="utf-8")
    return path


def level(root, number=0, **changes):
    return record(root / "demo" / "levels" / f"L{number}.md", {**LEVEL, "level": number, **changes})


def steering(root, number=1, **changes):
    return record(root / "demo" / "steering" / f"S-{number}.md", {**STEERING, **changes}, STEERING_BODY)


def assert_mode(root, mode, number, action=None, pr=None):
    result = modes.derive_mode(root, "demo", spec_pr=pr)
    assert set(result) == {"mode", "level", "next_action", "reasons"}
    assert result["mode"] == mode
    assert result["level"] == number
    if action:
        assert result["next_action"] == action
    assert result["reasons"] and all(isinstance(reason, str) for reason in result["reasons"])


def test_no_level_starts_zero_and_status_is_ignored(tmp_path):
    record(tmp_path / "demo" / "STATUS.md", {"level": 2, "level_result": "ready"})
    steering(tmp_path, level=1)
    assert_mode(tmp_path, "SPEC", 0, "spec_round")


@pytest.mark.parametrize("number", [0, 1])
def test_ready_requires_steering(tmp_path, number):
    level(tmp_path, number)
    assert_mode(tmp_path, "STEER", number)


@pytest.mark.parametrize("date", ["2026-11-30T10:00:00Z", STAMP])
def test_old_or_same_time_steering_does_not_satisfy_boundary(tmp_path, date):
    level(tmp_path)
    steering(tmp_path, date=date)
    assert_mode(tmp_path, "STEER", 0)


def test_later_steering_for_another_level_does_not_satisfy_boundary(tmp_path):
    level(tmp_path, 1)
    steering(tmp_path)
    assert_mode(tmp_path, "STEER", 1)


@pytest.mark.parametrize(("next_step", "expected", "action"), [
    ("advance", 1, "spec_round"), ("repeat", 0, "spec_round"), ("finish", 0, "macro_review_and_pr"),
])
def test_steering_routes(tmp_path, next_step, expected, action):
    level(tmp_path)
    steering(tmp_path, next=next_step)
    assert_mode(tmp_path, "SPEC", expected, action)


def test_repeated_round_requires_newer_steering(tmp_path):
    level(tmp_path, date="2026-12-01T10:01:00Z")
    steering(tmp_path, next="repeat")
    assert_mode(tmp_path, "STEER", 0)


def test_timestamp_comparison_uses_instants_not_lexical_order(tmp_path):
    level(tmp_path, date="2026-12-01T10:00:00.100000Z")
    steering(tmp_path, date="2026-12-01T10:00:00.2+00:00")
    assert_mode(tmp_path, "SPEC", 1)


def test_highest_level_record_wins_regardless_of_date(tmp_path):
    level(tmp_path, 0, date="2026-12-01T20:00:00Z")
    level(tmp_path, 2)
    assert_mode(tmp_path, "SPEC", 2, "macro_review_and_pr")


def test_last_steering_is_numeric_record_order(tmp_path):
    level(tmp_path)
    steering(tmp_path, number=9, next="advance")
    steering(tmp_path, number=10, next="repeat")
    assert_mode(tmp_path, "SPEC", 0, "spec_round")


@pytest.mark.parametrize("result", ["budget_exhausted", "needs_human"])
@pytest.mark.parametrize("number", [0, 1, 2])
def test_nonready_level_continues_spec(tmp_path, result, number):
    level(tmp_path, number, result=result)
    assert_mode(tmp_path, "SPEC", number, "spec_round")


@pytest.mark.parametrize(("state", "approved", "expected"), [
    ("none", False, "STEER"), ("none", True, "STEER"),
    ("open", False, "PENDING"), ("open", True, "STEER"),
    ("merged", False, "APPROVED"), ("merged", True, "APPROVED"),
])
def test_every_pr_state_and_steering_precedence(tmp_path, state, approved, expected):
    level(tmp_path)
    assert_mode(tmp_path, expected, 0 if expected == "STEER" else None,
                pr={"state": state, "approved": approved})


@pytest.mark.parametrize("state", ["open", "merged"])
def test_blocking_question_precedes_pr_and_steering(tmp_path, state):
    level(tmp_path)
    record(tmp_path / "demo" / "questions" / "Q-1.md", QUESTION, "무엇을 만들까요?\n")
    assert_mode(tmp_path, "INTERVIEW", None, pr={"state": state, "approved": False})


@pytest.mark.parametrize("fields", [
    {**QUESTION, "blocking": "false"},
    {**QUESTION, "status": "answered", "answer": '"사용자 답변"'},
])
def test_nonblocking_and_answered_questions_allow_spec(tmp_path, fields):
    record(tmp_path / "demo" / "questions" / "Q-1.md", fields, "질문\n")
    assert_mode(tmp_path, "SPEC", 0)


@pytest.mark.parametrize("pr", [{}, {"state": "closed", "approved": False},
                                  {"state": "open", "approved": "true"}, [],
                                  {"state": "open", "approved": False, "other": 1}])
def test_invalid_pr_states_rejected(tmp_path, pr):
    with pytest.raises(ValueError):
        modes.derive_mode(tmp_path, "demo", spec_pr=pr)


@pytest.mark.parametrize("fields", [{**QUESTION, "blocking": "maybe"},
                                     {**QUESTION, "answer": '""'},
                                     {**QUESTION, "status": "answered"}])
def test_malformed_question_is_not_silently_ignored(tmp_path, fields):
    record(tmp_path / "demo" / "questions" / "Q-1.md", fields, "질문\n")
    with pytest.raises(ValueError):
        modes.derive_mode(tmp_path, "demo")


@pytest.mark.parametrize(("parser", "fields", "body"), [
    (modes.parse_level, LEVEL, ""),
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
    (modes.parse_level, LEVEL, "", "level", "3"),
    (modes.parse_level, LEVEL, "", "result", "in_progress"),
    (modes.parse_level, LEVEL, "", "digest", "sha256:bad"),
    (modes.parse_level, LEVEL, "", "workflow_id", "../escape"),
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


@pytest.mark.parametrize("parser,base,body", [
    (modes.parse_level, LEVEL, ""), (modes.parse_steering, STEERING, STEERING_BODY),
])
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
    parsed = modes.parse_level(record(tmp_path / "L0.md", LEVEL))
    assert parsed == LEVEL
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


def test_invalid_project_and_record_names_and_links(tmp_path):
    for project in ("../escape", "main", "wt"):
        with pytest.raises(ValueError):
            modes.derive_mode(tmp_path, project)
    path = level(tmp_path)
    path.rename(path.with_name("L1.md"))
    with pytest.raises(ValueError, match="match"):
        modes.derive_mode(tmp_path, "demo")
    path.with_name("L1.md").unlink()
    record(path.with_name("wrong.md"), LEVEL)
    with pytest.raises(ValueError):
        modes.derive_mode(tmp_path, "demo")
    path.with_name("wrong.md").unlink()
    path.symlink_to(record(tmp_path / "outside.md", LEVEL))
    with pytest.raises(ValueError):
        modes.derive_mode(tmp_path, "demo")


def test_cli_reads_pr_and_never_writes(tmp_path, capsys):
    level(tmp_path)
    pr_file = tmp_path / "pr.json"
    pr_file.write_text(json.dumps({"state": "merged", "approved": True}))
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    assert modes.main(["demo", "--specs-root", str(tmp_path), "--pr-json", str(pr_file)]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["mode"] == "APPROVED"
    assert output["next_action"] == "wait_for_build_request"
    assert before == {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    pr_file.write_text("{")
    assert modes.main(["demo", "--specs-root", str(tmp_path), "--pr-json", str(pr_file)]) == 1
    assert capsys.readouterr().err


def test_level_record_values_may_be_json_quoted(tmp_path):
    # Observed live: SpecRoundWorkflow writes quoted scalars (result: "ready").
    path = tmp_path / "L0.md"
    path.write_text(
        '---\nlevel: 0\nresult: "ready"\ndigest: "sha256:' + "a" * 64 + '"\n'
        'workflow_id: "pf-notes-spec-l0-1"\ndate: "2026-11-30T17:05:04.286899+00:00"\n---\n',
        encoding="utf-8",
    )
    record = modes.parse_level(path)
    assert record["result"] == "ready" and record["level"] == 0
