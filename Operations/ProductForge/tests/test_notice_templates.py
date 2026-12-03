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


# Revision 2 events: main-channel nodes and per-feature thread nodes with their end statuses.
OUTLINE_NODES = {
    "outline": ("running", "needs_human"),
    "outline_check": ("running", "check_failed"),
    "outline_done": ("running", "outlined", "check_failed", "needs_human"),
}
CYCLE_NODES = {
    "detail": ("running", "needs_human", "scope_violation"),
    "feature_start": ("running",),
    "merge": ("running", "conflict"),
    "integrated_review": ("running", "needs_human"),
    "readiness_gate": ("running", "ready"),
    "cycle_done": ("running", "continue", "converged", "stop", "needs_human"),
}
THREAD_NODES = {
    "find_issues": ("running", "needs_human"),
    "revise": ("running", "needs_human", "scope_violation"),
    "review": ("running", "ready", "pass", "budget_exhausted", "needs_human"),
    "fix": ("running", "needs_human", "scope_violation"),
    "feature_done": ("running", "ready", "pass", "budget_exhausted", "needs_human", "scope_violation", "conflict"),
}
V2_NODES = {**OUTLINE_NODES, **CYCLE_NODES, **THREAD_NODES}
# Manager notices (productforge.notify event); unlisted statuses use the node's generic template.
MANAGER_EVENTS = (
    ("pr", "draft"), ("pr", "ready"), ("pr", "open"), ("pr", "other"),
    ("park", "parked"), ("resume", "resumed"),
)


def manager_notice(node, status, **changes) -> NotifyInput:
    return replace(
        sample_notice(node=node, phase="end", status=status, task="", verdict=""),
        facts={}, round=0, **changes,
    )
V2_EVENTS = [
    (node, phase, status)
    for node, statuses in V2_NODES.items()
    for phase, status in [("start", "running"), *(("end", status) for status in statuses)]
]
V2_STATUSES = (
    "running", "needs_human", "ready", "outlined", "check_failed", "pass", "budget_exhausted",
    "scope_violation", "conflict", "continue", "converged", "stop",
)
V2_FACTS = {
    "cycle": 2, "features_total": 3, "features_run": 2, "features_passed": 1, "features_exhausted": 1,
    "merged": 1, "conflicts": 0, "review": 3, "review_budget": 5, "findings": 4, "questions": 1,
    "decision": "stop", "stop_reason": "no_progress", "failures": 2, "feature": "검색",
    "step": 2, "steps": 4, "elapsed_min": 7,
}


def v2_notice(node, phase, status, *, facts=None, **changes) -> NotifyInput:
    values = dict(V2_FACTS if facts is None else facts)
    if node in OUTLINE_NODES:
        values.pop("cycle", None)
    return replace(
        sample_notice(node=node, phase=phase, status=status, task="",
                      thread="검색" if node in THREAD_NODES else ""),
        facts=values,
        **changes,
    )


def selected_key(notice: NotifyInput) -> str:
    templates = nt.load_templates()["templates"]
    return next(key for key in nt.template_keys(notice) if key in templates)


def test_every_tracked_template_has_an_event_sample() -> None:
    templates = set(nt.load_templates()["templates"])
    first = {selected_key(sample_notice(node=node, phase=phase, status=status))
             for node, phase, status in EVENTS}
    second = {selected_key(v2_notice(*event)) for event in V2_EVENTS}
    third = {selected_key(manager_notice(node, status)) for node, status in MANAGER_EVENTS}
    assert templates == first | second | third | {"default"}
    assert not first & second and not third & (first | second)


@pytest.mark.parametrize("node,status", MANAGER_EVENTS)
def test_every_manager_event_renders_its_own_korean_template(node, status, caplog) -> None:
    notice = manager_notice(node, status, links=["https://example.test/pr/1"])
    lines = nt.render(notice).splitlines()
    assert "시범" in lines[0] and not re.search(r"[A-Za-z_]+", "".join(lines[:-1]))
    assert lines[1:] == ["└ " + notice.summary, "https://example.test/pr/1"]
    assert nt.render(replace(notice, summary="", links=[])) == lines[0]
    two = replace(notice, links=["https://example.test/pr/1", "https://example.test/pr/2"])
    assert nt.render(two).splitlines()[2:] == two.links
    assert not caplog.records


@pytest.mark.parametrize("status", ["draft", "ready", "open"])
def test_pull_request_templates_place_the_link_themselves(status) -> None:
    key = f"pr.end.{status}"
    assert "${link}" in nt.load_templates()["templates"][key]
    assert selected_key(manager_notice("pr", status)) == key


def test_each_pull_request_status_has_distinct_wording() -> None:
    heads = {nt.render(manager_notice("pr", status)).splitlines()[0] for status in ("draft", "ready", "open")}
    assert len(heads) == 3


@pytest.mark.parametrize("node,phase,status", V2_EVENTS)
def test_every_revision_2_event_renders_its_own_korean_template(node, phase, status, caplog) -> None:
    notice = v2_notice(node, phase, status)
    text = nt.render(notice)
    lines = text.splitlines()
    assert ("시범/검색" if node in THREAD_NODES else "시범") in lines[0]
    assert ("/" in lines[0].split(" 검토 결과")[0]) == (node in THREAD_NODES)
    assert re.search("[가-힣]", text) and not re.search(r"[A-Za-z_]+", text)
    assert "2/4단계 · 7분 경과" in text
    assert ("▰▱▱▱" if phase == "start" else "▰▰▱▱") in text
    assert ("사이클 2 ·" in text) == (node not in OUTLINE_NODES)
    assert (lines[-1] == "└ " + notice.summary) == (phase == "end")
    assert "? " not in text and len(text) <= 2000
    assert notice.workflow_id not in text and notice.detail not in text
    assert not caplog.records


def test_any_revision_2_status_and_verdict_renders_without_optional_facts(caplog) -> None:
    for node in V2_NODES:
        for phase in ("start", "end"):
            for status in V2_STATUSES:
                for verdict in ("pass", "fail", "skipped", ""):
                    # readiness_gate shares its name with revision 1 and is told apart by cycle facts.
                    facts = {"cycle": 1} if node == "readiness_gate" else {}
                    notice = v2_notice(node, phase, status, facts=facts, verdict=verdict, summary="")
                    text = nt.render(notice)
                    assert "시범" in text and "$" not in text and "? " not in text
                    assert not caplog.records, (node, phase, status, verdict)


def test_review_notice_shows_count_and_feature_thread_wording() -> None:
    text = nt.render(v2_notice("review", "end", "running", verdict="fail", summary=""))
    assert text.splitlines() == [
        "🧐 시범/검색 검토 결과: 보완 필요", "검토 3/5", "지적 4건",
        "▰▰▱▱ 사이클 2 · 2/4단계 · 7분 경과",
    ]
    # The feature name falls back to the thread id when no feature fact is given.
    notice = v2_notice("feature_done", "end", "pass", facts={}, summary="")
    assert nt.render(replace(notice, thread="search")) == "✅ 시범/search 기능 검증 통과"


@pytest.mark.parametrize("node", ["review", "feature_done"])
def test_a_passed_feature_reads_the_same_as_ready_or_pass(node) -> None:
    assert nt.render(v2_notice(node, "end", "ready")) == nt.render(v2_notice(node, "end", "pass"))
    assert nt.render(v2_notice(node, "end", "ready")).startswith("✅ ")


@pytest.mark.parametrize("reason,shown", [
    ("outline", "개요 검토 필요"), ("question", "사용자 답변 필요"), ("no_progress", "진전 없음"),
    ("cycle_budget", "사이클 한도 도달"), ("error", "실행 오류"), ("", None), ("other", None),
])
def test_stop_reason_is_translated_or_omitted(reason, shown, caplog) -> None:
    notice = v2_notice("cycle_done", "end", "stop")
    notice.facts["stop_reason"] = reason
    text = nt.render(notice)
    assert text.startswith("⏸️ 시범 사이클 중단\n")
    assert (f"중단 사유: {shown}" in text) if shown else ("중단 사유" not in text)
    assert not caplog.records


@pytest.mark.parametrize("change", [{"steps": 7}, {"step": None}, {"elapsed_min": -1}])
def test_unusable_optional_values_drop_only_their_line(change, caplog) -> None:
    notice = v2_notice("merge", "end", "running", summary="")
    notice.facts.update(change)
    assert nt.render(notice) == "🔀 시범 통과 기능 병합 완료\n병합 1개\n충돌 0건"
    assert not caplog.records


def test_thread_starter_and_name_come_from_owner_templates(tmp_path, monkeypatch, caplog) -> None:
    starter = nt.render_thread_starter("시범", "검색")
    assert starter.startswith("🧵 시범/검색 기능 스레드\n") and not re.search(r"[A-Za-z_]", starter)
    assert nt.render_thread_name("시범", "검색") == "시범 · 검색"
    long_name = nt.render_thread_name("a" * 90, "b" * 90)
    assert len(long_name) == 100
    assert not caplog.records
    data = nt.load_templates()
    data["thread"] = {"starter": "시작 ${feature}", "name": "이름\t${project}"}
    path = tmp_path / "thread.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(nt, "TEMPLATE_PATH", path)
    assert nt.render_thread_starter("시범", "검색") == "시작 검색"
    assert nt.render_thread_name("시범", "검색") == "이름 시범"
    path.write_text("{", encoding="utf-8")
    assert nt.render_thread_starter("시범", "검색") == "📌 시범/검색"
    assert nt.render_thread_name("시범", "검색") == "시범/검색"
    assert "fallback" in caplog.text


@pytest.mark.parametrize("change", [
    lambda d: {k: v for k, v in d.items() if k != "thread"},
    lambda d: {**d, "thread": {"starter": "시작"}},
    lambda d: {**d, "thread": {**d["thread"], "name": " "}},
    lambda d: {**d, "thread": {**d["thread"], "name": "두\n줄"}},
    lambda d: {**d, "thread": {**d["thread"], "starter": "${task}"}},
    lambda d: {**d, "templates": {"default": "기본", "merge.end": "? 병합 ${merged}"}},
    lambda d: {**d, "labels": {**d["labels"], "other": {}}},
])
def test_invalid_thread_and_optional_configuration_is_rejected(change, tmp_path) -> None:
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(change(nt.load_templates())), encoding="utf-8")
    with pytest.raises(ValueError):
        nt.load_templates(path)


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
    starts = {key.removeprefix("feature.").removeprefix("cycle.")
              for key in data["templates"] if key.endswith(".start")}
    assert starts and set(data["muted"]) == starts
    assert all(nt.is_muted(v2_notice(node, "start", "running")) for node in V2_NODES)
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
