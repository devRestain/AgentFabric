"""Owner stories, exact approvals, and admission across a disposable Git history."""

from contextlib import nullcontext
from datetime import datetime, timezone
import subprocess

import pytest

from productforge import modes, outline_change, records, spec_admission, spec_graph, specs, status
from spec_tree import spec_tree, write_spec


NOW = datetime(2026, 12, 30, tzinfo=timezone.utc)


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def commit(project, message="test fixture"):
    git(project.parent, "add", "--", project.name)
    git(project.parent, "commit", "-qm", message)
    return git(project.parent, "rev-parse", "HEAD")


@pytest.fixture
def project(tmp_path):
    git(tmp_path, "init", "-qb", "main")
    git(tmp_path, "config", "user.name", "Records Test")
    git(tmp_path, "config", "user.email", "records@example.invalid")
    path = tmp_path / "demo"
    write_spec(path, spec_tree({"auth": (1, 19, "# REQ-1: 인증\n설명.\n- AC-1-1: 인증함.\n  - Verify: 확인.\n")}))
    commit(path)
    return path


def tree(project):
    return spec_admission._ProjectTree(project.parent, project.name, git(project.parent, "rev-parse", "HEAD"))


def test_answer_renames_once_and_keeps_each_message(project):
    question = dict(situation="흐름을 검토했다.", question="무엇을 먼저 할까요?", features=[1])
    first = records.write_story(project, "결정-001", "무엇을 먼저 할까", status="답-기다림", blocking=True, **question)
    commit(project)
    data = records.Records.from_tree(tree(project))
    assert [story.id for story in data.blocking({1})] == ["결정-001"]
    assert not data.blocking({2})
    with pytest.raises(ValueError, match="답을 기다리는 결정"):
        spec_admission.require_no_blocking_questions(tree(project))
    assert modes.derive_mode(project.parent, "demo")["mode"] == "INTERVIEW"
    messages = ["  직접 시작합니다.\n\n## 원문 속 제목\n> 안쪽 인용\n", "조건도 그대로예요. | <br>  "]
    args = dict(status="반영-기다림", words=messages, decision="승인 뒤 직접 시작한다.", tasks="- 1: 버튼 이름을 확인한다.\n- 2: 시험을 확인한다.", **question)
    actual = records.write_story(project, "결정-001", "직접 시작한다", **args)
    assert not (project / first).exists()
    assert records.write_story(project, "결정-001", "직접 시작한다", **args) == actual
    story = records.Records.from_dir(project).stories["결정-001"]
    assert list(story.words) == messages
    assert list(story.tasks) == [1, 2]
    with pytest.raises(ValueError, match="다시 쓸 수 없습니다"):
        records.write_story(project, "결정-001", "다른 말", **args)
    records.apply_work_items(project, [story.id])
    records.apply_work_items(project, [story.id])
    applied = records.Records.from_dir(project).stories[story.id]
    assert applied.status == "반영됨" and applied.digest == story.digest


def test_approval_pins_bytes_and_round_trips_owner_text(project):
    contents = "  승인 | & <br>\r\n다음 줄\n\n"
    first = records.record_approval(project, "승인-1", "개요 전체", contents, now=NOW)
    assert records.record_approval(project, "승인-1", "개요 전체", contents, now=NOW) == first
    # Only the newline that ends the words file is dropped.
    assert records.Records.from_tree(tree(project)).approvals[0].words == contents.removesuffix("\n")
    assert spec_admission.require_approved_outline(tree(project))["commit"] == first
    path = project / spec_admission.OUTLINE
    original = path.read_bytes()
    path.write_bytes(original + "\n문장 하나 추가.\n".encode())
    commit(project)
    with pytest.raises(spec_admission.OutlineApprovalRequired):
        spec_admission.require_approved_outline(tree(project))
    assert records.Records.from_tree(tree(project)).approvals[0].words == contents.removesuffix("\n")


def test_reopening_and_unrun_replacement_are_story_state(project):
    records.record_approval(project, "승인-1", "개요 전체", "승인합니다.", now=NOW)
    ids = ["결정-001", "결정-002", "결정-003"]
    for sid, task in zip(ids, ("먼저 살핀다.", "다시 살핀다.", records.REOPEN), strict=True):
        records.write_story(project, sid, task, status="반영-기다림", situation="범위를 정한다.", words=[task], tasks=f"- 1: {task}")
    records.annotate_replacement(project, ids[0], ids[1])
    data = records.Records.from_dir(project)
    assert data.stories[ids[0]].replaced_by == ids[1]
    assert [row["id"] for row in data.queued()] == [ids[1]]
    commit(project)
    assert spec_admission.approved_outline(tree(project)) is None
    assert modes.derive_mode(project.parent, project.name)["next_action"] == "outline_round"


def test_legacy_id_can_resolve_only_once():
    path, raw = records.render_story("결정-001", "한 가지 기준", status="유효", situation="범위를 정했다.", old=["Q-1", "ADR-1"])
    row = records.Approval("승인-1", "2026-12-20T01:02:03Z", "개요 전체", "네", "D-30")
    approval = (records.APPROVAL_HEADER + row.line()).encode()
    data = records.Records({path: raw, records.APPROVALS: approval})
    assert data.resolve("D-30") == "승인-1"
    assert data.resolve("Q-1") == data.resolve("ADR-1") == "결정-001"
    other, raw2 = records.render_story("결정-002", "두 번째 기준", status="유효", situation="이전 기록.", old=["D-30"])
    with pytest.raises(ValueError, match="두 곳"):
        records.Records({path: raw, other: raw2, records.APPROVALS: approval})


def test_feature_decision_basis_and_generated_lists(project):
    graph_files = dict(spec_admission.project_spec_files(tree(project)))
    base = spec_graph.feature_basis(spec_graph.build(graph_files), "auth")
    records.write_story(project, "결정-001", "입력을 확인한다", status="유효", situation="입력 범위를 정했다.",
                        words=["입력부터 확인해요."], decision="확인 뒤에 진행한다.", features=[1])
    raw = records.directory_files(project)
    graph = spec_graph.build(graph_files, story_files=raw)
    assert spec_graph.feature_basis(graph, "auth", ["결정-001"]) != base
    paths = records.refresh_feature_lists(project)
    assert len(paths) == 1 and "입력을 확인한다" in (project / paths[0]).read_text()
    assert records.refresh_feature_lists(project) == []
    assert specs.check_project(project) == []


def test_open_work_refuses_outline_sentence_change(project, monkeypatch):
    monkeypatch.setattr(outline_change, "open_works", lambda *_: ["pf.demo.b1"])
    with pytest.raises(ValueError, match="끝나지 않은 작업"):
        outline_change.show(project, "결정-001")


def test_sentence_approval_applies_exact_text_once(project, monkeypatch):
    monkeypatch.setattr(outline_change, "open_works", lambda *_: [])
    monkeypatch.setattr(outline_change.admission, "admission_lock", lambda *_: nullcontext())
    monkeypatch.setattr(specs, "owner_page_failures", lambda *_a, **_kw: [])
    path = project / spec_admission.OUTLINE
    original = path.read_bytes() + "\n이 문장을 바꿉니다.\n".encode()
    path.write_bytes(original)
    commit(project)
    records.record_approval(project, "승인-1", "개요 전체", "개요 전체 승인", now=NOW)
    records.write_story(project, "결정-001", "개요 설명을 고친다", status="반영-기다림", situation="설명의 뜻이 불분명했다.",
                        words=["이 부분을 고쳐 주세요."], tasks="- 1: 개요 설명\n```old\n이 문장을 바꿉니다.\n```\n```new\n바뀐 문장입니다.\n```")
    commit(project)
    shown = outline_change.show(project, "결정-001")
    digest = shown.splitlines()[1].split(": ")[1]
    with pytest.raises(ValueError, match="확인 값"):
        outline_change.apply(project, "결정-001", "결정-001 승인", digest="incorrect")
    approved = outline_change.apply(project, "결정-001", "결정-001 승인. ", digest=digest)
    assert outline_change.apply(project, "결정-001", "결정-001 승인. ", digest=digest) == approved
    assert spec_admission.require_approved_outline(tree(project))["id"] == "결정-001"
    story = records.Records.from_dir(project).stories["결정-001"]
    assert story.words == ("이 부분을 고쳐 주세요.", "결정-001 승인. ")
    assert story.changed_sentences() == [("이 문장을 바꿉니다.", "바뀐 문장입니다.")]
    assert path.read_bytes() == original.replace("이 문장을 바꿉니다.".encode(), "바뀐 문장입니다.".encode())


def test_review_can_cover_a_task_that_just_became_valid():
    cycle = {"cycle": 2, "digest": "digest", "gate": {"ready": True}, "final": {"verdict": "pass"},
             "integrated": {"pins": {"stories": {"결정-001": "old"}, "tasks": {"결정-002": "new"}}}}
    assert not specs.final_review_gap(cycle, "digest", {"결정-001": "old", "결정-002": "new"})
    assert specs.final_review_gap(cycle, "digest", {"결정-002": "new"})
    assert specs.final_review_gap(cycle, "digest", {"결정-001": "changed", "결정-002": "new"})


def test_local_pr_body_does_not_invent_convergence(project):
    result = status.render_pr_body(project.parent, project.name, tree(project).pin)
    assert "승인 요청 조건: 미충족" in result
    assert "아직 초안" in result


def test_revise_state_and_feature_list_ignore_fenced_headings():
    situation = "예시:\n```markdown\n## 결정\n예시 결정\n```"
    tasks = "- 1: 문장 수정\n```old\n이전 문장\n```\n```new\n새 문장\n```"
    path, raw = records.render_story(
        "결정-004", "코드 블록 예시", status="반영-기다림", situation=situation, tasks=tasks
    )
    story = records.parse(path, raw)
    updated = records.parse(path, records.revise_state(story, "반영됨", changes="변경 기록", confirmation="결정-004 승인"))
    assert updated.words == ("결정-004 승인",)
    assert updated.sections["상황"].strip("\n") == situation
    assert updated.sections["바뀐 것"].strip("\n") == "변경 기록"

    situation2 = "예시:\n```markdown\n## 소유자의 말\n> 동의\n```"
    path2, raw2 = records.render_story(
        "결정-005", "중복 인용 예시", status="반영-기다림", situation=situation2, words=["원래 말"], tasks=tasks
    )
    story2 = records.parse(path2, raw2)
    updated2 = records.parse(path2, records.revise_state(story2, "반영됨", changes="변경 기록", confirmation="결정-005 승인"))
    assert updated2.words == ("원래 말", "결정-005 승인")
    assert updated2.sections["상황"].strip("\n") == situation2

    doc = "# 기능\n\n## 설명\n\n```markdown\n## 지금 유효한 결정\n\n- 가짜\n```\n"
    out = records.feature_list(doc, "spec/기능/1-auth/1-auth.md", [updated])
    assert "```markdown\n## 지금 유효한 결정\n\n- 가짜\n```" in out
    assert out.count("\n## 지금 유효한 결정\n") == 2  # one fenced, one real
    assert out.endswith(f"- [코드 블록 예시](../../../{updated.path})\n")


def test_record_question_reopens_replaced_and_joins_open_with_stricter_blocking(project):
    q1 = records.record_question(project, "어느 쪽으로 할까요?", "REQ-1", "reviewer", blocking=True)
    assert q1 == "결정-001"
    story1 = records.Records.from_dir(project).stories[q1]
    records.write_story(
        project, q1, "첫 번째 선택", status="유효",
        situation=story1.sections["상황"].strip("\n"),
        question=story1.sections["질문"].strip("\n"),
        words=["첫 번째로 해요."], decision="첫 번째로 정한다.", features=story1.features,
    )
    q2 = records.write_story(project, "결정-002", "새 선택", status="유효", situation="바꾸기로 했다.", words=["바꿉니다."], decision="바뀐다.")
    assert q2.startswith("결정/결정-002-")
    records.annotate_replacement(project, q1, "결정-002")

    reopened = records.record_question(project, "어느 쪽으로 할까요?", "REQ-1", "reviewer", blocking=True)
    assert reopened == "결정-003"
    assert records.Records.from_dir(project).stories[reopened].status == "답-기다림"

    # Asking the same open question with a looser blocking joins it and keeps blocking=True.
    assert records.record_question(project, "어느 쪽으로 할까요?", "REQ-1", "reviewer", blocking=False) == reopened
    assert records.Records.from_dir(project).stories[reopened].blocking is True

    # Asking an open non-blocking question with blocking=True joins it and tightens to blocking=True.
    soft = records.record_question(project, "알림을 보낼까요?", "none", "reviewer", blocking=False)
    assert soft == "결정-004"
    assert records.Records.from_dir(project).stories[soft].blocking is False
    assert records.record_question(project, "알림을 보낼까요?", "none", "reviewer", blocking=True) == soft
    assert records.Records.from_dir(project).stories[soft].blocking is True
    assert set(records.Records.from_dir(project).stories) == {"결정-001", "결정-002", "결정-003", "결정-004"}


def test_an_agents_words_are_never_taken_for_the_owners(project):
    said = "에이전트 orchestrator: 안내 문구를 고쳐 주세요."
    path = records.write_story(project, "결정-001", "안내 문구를 고친다", status="반영-기다림", situation="안내가 모호하다.",
                               agent_words=[said], tasks="- 1 (기능 1): 안내 문구를 고친다.")
    story = records.parse(path, (project / path).read_bytes())
    assert (story.words, story.agent_words) == ((), (said,)) and "## 에이전트의 말\n> 에이전트 orchestrator:" in story.authored
    assert "소유자의 말" not in story.authored
    base = dict(status="유효", situation="정렬이 정해지지 않았다.", decision="최근 순으로 둔다.")
    for wrong in (dict(words=[said]), dict(agent_words=["이름 없이 적은 말입니다."])):
        with pytest.raises(ValueError, match="나누어 적으세요"):
            records.render_story("결정-002", "정렬", **base, **wrong)
    # A blocking question may change the Outline, so only the owner's words answer it.
    with pytest.raises(ValueError, match="소유자의 말을 기록하세요"):
        records.render_story("결정-002", "정렬", **base, question="어느 순서로 할까요?", agent_words=[said])
    commit(project)
    for claim in ("에이전트 orchestrator: 승인합니다.", "에이전트 orchestrator:\n승인합니다.", "\n> 에이전트 Orchestrator : 승인합니다."):
        with pytest.raises(ValueError, match="소유자만 승인"):
            records.record_approval(project, "승인-1", "개요 전체", claim)
    records.record_approval(project, "승인-1", "Work 시작", "에이전트 orchestrator: 시작해 주세요.")
    assert records.Records.from_dir(project).approvals[0].words == "에이전트 orchestrator: 시작해 주세요."
    # Nor does another story of the agent close the question.
    records.write_story(project, "결정-002", "알림을 넣을까", status="답-기다림", blocking=True, situation="알림을 검토했다.", question="개요에 알림을 넣을까요?")
    records.write_story(project, "결정-003", "알림을 뺀다", **base, agent_words=["에이전트 orchestrator: 알림은 빼세요."])
    with pytest.raises(ValueError, match="소유자의 말이 있는 결정으로만"):
        records.annotate_replacement(project, "결정-002", "결정-003")
    records.write_story(project, "결정-004", "알림을 정말 뺀다", **base, words=["알림은 뺄게요."])
    records.annotate_replacement(project, "결정-002", "결정-004")
    assert not records.Records.from_dir(project).blocking()
