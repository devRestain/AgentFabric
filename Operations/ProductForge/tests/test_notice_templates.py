"""Korean event coverage, editable configuration validation, and safe fallbacks."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import replace
from pathlib import Path

import pytest

from productforge import notice_templates as nt
from productforge.models import NotifyInput


# All (node, phase, status) combinations emitted by graph.py, build_graph.py, and workflows.py.
EVENTS = (
    [(node, "start", "running") for node in (
        "draft", "find_issues", "revise", "review", "macro_review", "readiness_gate",
        "apply_change", "change_review",
        "worker", "integrate", "checks", "task_review", "build_macro_review", "eval",
    )]
    + [(node, "end", status) for node in ("draft", "find_issues", "revise") for status in ("running", "needs_human")]
    + [("review", "end", status) for status in ("running", "ready", "budget_exhausted", "needs_human")]
    + [(node, "end", "running") for node in ("macro_review", "readiness_gate", "apply_change", "change_review")]
    + [(node, "end", status) for node in ("worker", "integrate", "task_review", "build_macro_review", "eval") for status in ("running", "needs_spec")]
    + [("checks", "end", "running")]
    + [("workflow", "end", status) for status in (
        "ready", "budget_exhausted", "needs_human", "ready_for_pr", "not_ready",
        "pass", "remaining_work", "needs_spec",
    )]
)


def sample_notice(**changes) -> NotifyInput:
    return replace(
        NotifyInput(
            notice_id="wf-hidden:review:2:end",
            workflow_id="wf-hidden",
            project="시범",
            task="핵심",
            node="review",
            round=2,
            phase="end",
            status="ready",
            verdict="pass",
            detail="Long English model summary must never be sent.",
            facts={"open_high_issues": 3, "questions": 2, "commit": "abcdef0",
                   "findings": 4, "digest": "123456abcdef", "gate_failures": 1,
                   "round": 2, "budget": 2, "step": 3, "steps": 3, "elapsed_min": 12,
                   "segment": 1, "tasks_done": 1, "tasks_total": 2,
                   "checks_passed": 2, "checks_total": 2,
                   "ac_met": 2, "ac_total": 2, "conflicts": 1},
            summary="검증 기준이 명확하며 모든 문제를 해결했습니다.",
        ),
        **changes,
    )


@pytest.mark.parametrize("node,phase,status", EVENTS)
def test_every_emitted_event_renders_its_own_korean_template(node, phase, status, caplog) -> None:
    templates = nt.load_templates()["templates"]
    event = f"{node}.{phase}"
    assert f"{event}.{status}" in templates or event in templates
    is_project_wide = (
        node in ("macro_review", "readiness_gate", "apply_change", "change_review",
                 "integrate", "checks", "build_macro_review", "eval")
        or (node == "workflow" and status in {"ready_for_pr", "not_ready", "pass", "remaining_work", "needs_spec"})
    )
    notice = sample_notice(node=node, phase=phase, status=status, task="" if is_project_wide else "핵심")
    text = nt.render(notice)
    assert ("시범" if is_project_wide else "시범/핵심") in text and re.search("[가-힣]", text)
    if is_project_wide:
        assert "/" not in text.splitlines()[0].split("·")[0].split("(")[0]
        assert "명세 명세" not in text
    if status == "ready_for_pr":
        assert "미충족" not in text and "0건" not in text
    assert len(text.splitlines()) == (3 if phase == "end" else 2)
    assert "12분 경과" in text
    if node != "workflow":
        assert ("▰▰▱" if phase == "start" else "▰▰▰") in text
    assert len(text) <= 2000
    assert "workflow:" not in text and "status:" not in text
    assert notice.workflow_id not in text and notice.detail not in text
    assert not re.search(r"[A-Za-z_]+", text.replace("abcdef0", "").replace("123456abcdef", ""))
    assert not caplog.records


def test_every_tracked_template_has_an_event_sample() -> None:
    templates = set(nt.load_templates()["templates"])
    selected = {
        f"{node}.{phase}.{status}" if f"{node}.{phase}.{status}" in templates else f"{node}.{phase}"
        for node, phase, status in EVENTS
    }
    assert templates == selected | {"default"}


def test_lookup_priority_label_translation_and_owner_edits(tmp_path, monkeypatch, caplog) -> None:
    data = nt.load_templates()
    data["templates"] = {
        "review.end.ready": "구체 ${status} ${verdict}",
        "review.end": "일반 ${status} ${verdict}",
        "default": "기본 ${project}/${task} ${status} ${verdict}",
    }
    path = tmp_path / "templates.json"
    monkeypatch.setattr(nt, "TEMPLATE_PATH", path)

    def save():
        path.write_text(json.dumps(data), encoding="utf-8")

    save()
    assert nt.render(sample_notice()) == "구체 명세 준비 완료 통과"
    assert nt.render(sample_notice(status="running", verdict="fail")) == "일반 진행 중 보완 필요"
    assert nt.render(sample_notice(status="custom", verdict="other")) == "일반 custom other"
    assert nt.render(sample_notice(node="unknown")) == "기본 시범/핵심 명세 준비 완료 통과"
    assert "fallback" in caplog.text
    data["templates"]["review.end.ready"] = "수정 ${project}"
    save()
    assert nt.render(sample_notice()) == "수정 시범"


@pytest.mark.parametrize("change", [
    lambda d: [],
    lambda d: {**d, "version": True},
    lambda d: {**d, "version": 2},
    lambda d: {**d, "labels": []},
    lambda d: {**d, "labels": {"status": {}}},
    lambda d: {**d, "labels": {"status": {"x": 1}, "verdict": {}}},
    lambda d: {**d, "labels": {"status": {"x": " "}, "verdict": {}}},
    lambda d: {**d, "templates": []},
    lambda d: {**d, "templates": {"review.end": "검토"}},
    lambda d: {**d, "templates": {"default": " "}},
    lambda d: {**d, "templates": {"default": 1}},
    lambda d: {**d, "templates": {"default": "기본", "review.end": "${detail}"}},
    lambda d: {k: v for k, v in d.items() if k != "progress"},
    lambda d: {**d, "progress": []},
    lambda d: {**d, "progress": {"done": "▰"}},
    lambda d: {**d, "progress": {"done": "▰", "todo": "▱", "other": "x"}},
    lambda d: {**d, "progress": {"done": "", "todo": "▱"}},
    lambda d: {**d, "progress": {"done": 1, "todo": "▱"}},
    lambda d: {**d, "progress": {"done": "xx", "todo": "▱"}},
    lambda d: {**d, "progress": {"done": " ", "todo": "▱"}},
    lambda d: {**d, "progress": {"done": "▰", "todo": "▰"}},
    lambda d: {**d, "templates": {"default": "기본", "review.end": "${invalid}"}},
    lambda d: {**d, "templates": {"default": "기본", "review.end": "${project"}},
    lambda d: {**d, "templates": {"default": "${questions}"}},
])
def test_rejects_invalid_configuration(tmp_path: Path, change) -> None:
    data = change(copy.deepcopy(nt.load_templates()))
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        nt.load_templates(path)


@pytest.mark.parametrize("contents", [None, "{", "[]"])
def test_missing_or_broken_file_never_breaks_rendering(tmp_path, monkeypatch, caplog, contents) -> None:
    path = tmp_path / "broken.json"
    if contents is not None:
        path.write_text(contents, encoding="utf-8")
    monkeypatch.setattr(nt, "TEMPLATE_PATH", path)
    text = nt.render(sample_notice())
    assert text.startswith("📌 시범/핵심 라운드 2")
    assert "fallback" in caplog.text
    assert sample_notice().detail not in text


def test_missing_fact_uses_default_with_translated_basic_fields(caplog) -> None:
    text = nt.render(sample_notice(node="find_issues", facts={}))
    assert text == "📌 시범/핵심 라운드 2 · 명세 준비 완료"
    assert "fallback" in caplog.text


def test_only_explicit_fact_placeholders_are_used_and_basic_fields_cannot_be_overridden() -> None:
    notice = sample_notice()
    notice.facts.update(project="영향 없음", status="영향 없음", detail="몰래 삽입", summary="몰래 삽입", bar="몰래 삽입")
    assert nt.render(notice).startswith("🧐 시범/핵심 라운드 2 검토 결과: 통과\n▰▰▰")
    assert "몰래 삽입" not in nt.render(notice)


def test_render_bounds_long_fields_and_preserves_links() -> None:
    notice = sample_notice(links=["https://example.test/pr/1"])
    assert nt.render(notice).endswith("\nhttps://example.test/pr/1")
    text = nt.render(replace(notice, project="긴" * 3000))
    assert len(text) <= 2000
    assert text.endswith("...[truncated]")


def test_old_notify_inputs_remain_compatible_with_independent_fact_defaults() -> None:
    a = NotifyInput("old", "wf", "draft", 1, "start")
    b = NotifyInput("old2", "wf", "draft", 1, "start")
    assert a.task == "" and a.facts == {}
    a.facts["questions"] = 1
    assert b.facts == {}
    assert a.summary == ""
    assert nt.render(replace(a, phase="end"))  # old payloads still render through fallback


@pytest.mark.parametrize("node,phase,status,expected", [
    ("macro_review", "start", "running", "🧐 시범 전체 명세 검토 시작"),
    ("macro_review", "end", "running", "🧐 시범 전체 명세 검토 결과: 통과 · 지적 4건"),
    ("workflow", "end", "ready_for_pr", "✅ 시범 명세 승인 요청 준비 완료 · 명세 123456abcdef"),
    ("workflow", "end", "not_ready", "⚠️ 시범 명세 승인 요청 보류 · 미충족 조건 1건"),
])
def test_project_wide_notices_use_only_project_name(node, phase, status, expected) -> None:
    notice = sample_notice(node=node, phase=phase, status=status, task="")
    assert nt.render(notice).splitlines()[0] == expected


@pytest.mark.parametrize("phase,step,steps,bar", [
    ("start", 1, 4, "▱▱▱▱"), ("end", 1, 4, "▰▱▱▱"),
    ("start", 4, 4, "▰▰▰▱"), ("end", 4, 4, "▰▰▰▰"),
    ("start", 1, 3, "▱▱▱"), ("end", 3, 3, "▰▰▰"),
    ("start", 1, 2, "▱▱"), ("end", 2, 2, "▰▰"),
    ("start", 1, 5, "▱▱▱▱▱"), ("end", 5, 5, "▰▰▰▰▰"),
    ("start", 1, 6, "▱▱▱▱▱▱"), ("end", 4, 6, "▰▰▰▰▱▱"), ("end", 6, 6, "▰▰▰▰▰▰"),
])
def test_progress_bar_counts_completed_steps(phase, step, steps, bar, caplog):
    notice = sample_notice(phase=phase)
    notice.facts.update(step=step, steps=steps)
    assert nt.render(notice).splitlines()[1].startswith(bar + " ")
    assert not caplog.records


@pytest.mark.parametrize("summary", ["", "  \n \t "])
def test_empty_summary_has_no_line_or_dangling_marker(summary):
    text = nt.render(sample_notice(summary=summary))
    assert len(text.splitlines()) == 2
    assert "└" not in text and "\n\n" not in text


def test_summary_whitespace_length_and_start_suppression():
    text = nt.render(sample_notice(summary="  첫 문장.\n\t둘째 문장.  "))
    assert text.splitlines()[2] == "└ 첫 문장. 둘째 문장."
    text = nt.render(sample_notice(summary="가" * 201))
    assert text.splitlines()[2] == "└ " + "가" * 199 + "…"
    assert nt.render(sample_notice(summary="가" * 200)).splitlines()[2] == "└ " + "가" * 200
    assert len(nt.render(sample_notice(phase="start")).splitlines()) == 2


def test_progress_markers_are_owner_editable(tmp_path, monkeypatch):
    data = nt.load_templates()
    data["progress"] = {"done": "●", "todo": "○"}
    path = tmp_path / "markers.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(nt, "TEMPLATE_PATH", path)
    assert nt.render(sample_notice(phase="start")).splitlines()[1].startswith("●●○ ")


@pytest.mark.parametrize("minutes,shown", [
    (0, "1분 미만"), (1, "1분"), (59, "59분"), (60, "1시간 0분"), (125, "2시간 5분"),
])
def test_elapsed_is_rendered_in_readable_units(minutes, shown, caplog):
    notice = sample_notice()
    notice.facts.update(elapsed_min=minutes)
    assert nt.render(notice).splitlines()[1].endswith(f"· {shown} 경과")
    assert not caplog.records


@pytest.mark.parametrize("change", [
    lambda d: {k: v for k, v in d.items() if k != "elapsed"},
    lambda d: {**d, "elapsed": {**d["elapsed"], "hours": "${hours}시간"}},
    lambda d: {**d, "elapsed": {**d["elapsed"], "minutes": ""}},
    lambda d: {**d, "elapsed": {**d["elapsed"], "under_minute": "${minutes}분"}},
])
def test_invalid_elapsed_forms_are_rejected(change, tmp_path):
    path = tmp_path / "elapsed.json"
    path.write_text(json.dumps(change(nt.load_templates())), encoding="utf-8")
    with pytest.raises(ValueError):
        nt.load_templates(path)


@pytest.mark.parametrize("status", ["ready_for_pr", "not_ready"])
def test_macro_end_has_no_round_line(status):
    notice = sample_notice(node="workflow", phase="end", status=status, task="")
    notice.facts.update(digest="12f998f130fe", gate_failures=0, step=2, steps=2)
    text = nt.render(notice)
    assert "라운드" not in text and "2/2단계 완료" in text


def test_shipped_templates_mute_every_start_notice():
    data = nt.load_templates()
    starts = {key for key in data["templates"] if key.endswith(".start")}
    assert starts and set(data["muted"]) == starts
    assert nt.is_muted(sample_notice(node="draft", phase="start", status="running"))
    assert not nt.is_muted(sample_notice())


@pytest.mark.parametrize("muted", ["draft.start", ["default"], [""], ["a", "a"], [1]])
def test_invalid_muted_lists_are_rejected(muted, tmp_path):
    data = nt.load_templates()
    data["muted"] = muted
    path = tmp_path / "muted.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        nt.load_templates(path)
