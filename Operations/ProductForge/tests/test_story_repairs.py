"""Decision stories across the commands and Cycle steps that write, deliver and close them."""

import pytest

from productforge import (config, integration_plan, mermaid, modes, outline_change, records, source_pin,
                          spec_admission, spec_cycle_method, spec_feature_nodes, spec_graph, spec_graph_inputs, specs, status)
from productforge.gate import spec_digest
from productforge.spec_feature_graph import CommitV2RecordsInput, PrepareCycleInput
from productforge.spec_v2_activities import _diff_changed_features, commit_v2_records_activity, prepare_spec_cycle
import record_tree as fx
from stub_spec_review import final_pass
from test_outline_change import NEW, OLD, OUTLINE, edit, shown_digest, tree
from test_specs import cycle_record
from test_spec_v2_workflows import commit, git, project
from test_status import inspected, render

EDIT = f"- 1: 개요 문장 수정\n```old\n{OLD}\n```\n```new\n{NEW}\n```"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(mermaid, "check_syntax", lambda blocks: [None] * len(blocks))
    root = project(tmp_path, ["alpha", "beta"], approval="")
    fx.approval(root / "demo", 1)
    commit(root, "demo/결정")
    return root


def read(repo):
    return records.Records.from_dir(repo / "demo")


def apply_edit(repo, sid):
    digest = shown_digest(outline_change.show(repo / "demo", sid))
    return outline_change.apply(repo / "demo", sid, f"{sid} 승인", digest=digest)


def cycle(repo, n=1, *, adjustments=None, **fields):
    out = cycle_record(n, approval="승인-1", results={"alpha": "pass", "beta": "pass"}, **fields)
    if adjustments:
        out["adjustments_status"] = adjustments
    path = repo / f"demo/cycles/C-{n}.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(specs.render_cycle_record(out, date="2026-12-30T00:00:00Z"))
    return out


# --- approval ---------------------------------------------------------------------


def test_reopening_with_an_older_number_still_removes_the_approval(repo):
    question = dict(situation="방향을 묻는다.", question="다시 조정할까요?")
    records.write_story(repo / "demo", "결정-001", "개요를 다시 볼까요", status="답-기다림", **question)
    commit(repo, "demo/결정")
    edit(repo, "결정-002", (OLD, NEW))
    apply_edit(repo, "결정-002")
    assert spec_admission.approved_outline(tree(repo))["id"] == "결정-002"
    records.write_story(repo / "demo", "결정-001", "개요를 다시 조정한다", status="반영-기다림",
                        words=["네, 다시 봅시다."], tasks=f"- 1: {records.REOPEN}", **question)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "answer")
    assert spec_admission.approved_outline(tree(repo)) is None

    def admit(method, **data):
        return spec_admission.validate_project_inputs({**data, "mode": "full"}, method, repo, "demo", git(repo, "rev-parse", "HEAD"),
                                                      graph_node_limit=64, criteria_limit=64, parallel_limit=8)

    with pytest.raises(spec_admission.OutlineApprovalRequired):
        admit("spec_cycle", cycle=1)
    admit("spec_outline", round=1)
    assert "승인 요청 조건: 미충족" in status.render_pr_body(repo, "demo", git(repo, "rev-parse", "HEAD"))


def test_outline_sentence_change_is_the_only_item_of_its_story(repo):
    with pytest.raises(ValueError, match="다른 할 일은 새 이야기"):
        fx.story(repo / "demo", 1, status="반영-기다림", words=["고치세요."], tasks=EDIT + "\n- 2: 알파의 기준을 고친다.")
    fx.story(repo / "demo", 1, status="반영-기다림", words=["고치세요."], tasks=EDIT)


@pytest.mark.parametrize("command", ["retry", "next"])
def test_a_command_stopped_after_its_commit_is_finished_by_the_next_one(repo, monkeypatch, command):
    real = source_pin._git

    def stopped(path, *args, **kw):
        if args[0] == "restore":
            raise KeyboardInterrupt
        return real(path, *args, **kw)

    def stop(call):
        with monkeypatch.context() as patch:
            patch.setattr(source_pin, "_git", stopped)
            with pytest.raises(KeyboardInterrupt):
                call()
        assert git(repo, "status", "--porcelain")

    demo = repo / "demo"
    edit(repo, "결정-001", (OLD, NEW))
    digest = shown_digest(outline_change.show(demo, "결정-001"))
    for call in (lambda: outline_change.apply(demo, "결정-001", "결정-001 승인", digest=digest),
                 lambda: records.record_approval(demo, "승인-2", "개요 전체", "좋습니다")):
        stop(call)
        head = git(repo, "rev-parse", "HEAD")
        if command == "retry":
            assert call() == head
        else:
            assert records.main([str(demo), "next"]) == 0
        assert not git(repo, "status", "--porcelain") and git(repo, "rev-parse", "HEAD") == head
    assert modes.derive_mode(repo, "demo")["outline_approval"] == "승인-2"


def test_finishing_a_commit_never_touches_other_edits(repo):
    records.record_approval(repo / "demo", "승인-2", "개요 전체", "좋습니다")
    table = repo / "demo" / records.APPROVALS
    table.write_text("소유자가 고치는 중")
    records.settle_commit(repo)
    assert table.read_text() == "소유자가 고치는 중"
    git(repo, "checkout", "HEAD", "--", f"demo/{records.APPROVALS}")
    (repo / "demo/메모.md").write_text("x")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "ordinary commit")
    (repo / "demo/메모.md").unlink()
    git(repo, "rm", "-q", "--cached", "demo/메모.md")
    records.settle_commit(repo)
    assert not (repo / "demo/메모.md").exists()


# --- items and features -----------------------------------------------------------


def plan(*rows):
    return {"assignments": [{"feature": fid, "goal": "고친다", "directions": [], "adjustments": items} for fid, items in rows],
            "deferred": [], "summary": "요약입니다."}


def test_an_item_goes_to_the_features_it_names(repo):
    fx.story(repo / "demo", 1, status="반영-기다림", features=(1, 2), words=["둘 다"],
             tasks="- 1: 문구를 고친다.\n- 2 (기능 1, 2): 하루 단위로 고친다.\n- 3 (모든 기능): 이름을 맞춘다.")
    items = read(repo).queued()
    assert items[0]["directives"] == ["D1: 문구를 고친다.", "D2: 하루 단위로 고친다.", "D3: 이름을 맞춘다."]
    named, concerned = integration_plan.named_features(items, {1: "alpha", 2: "beta"}, ["alpha", "beta"])
    assert named == {"결정-001/D2": ["alpha", "beta"], "결정-001/D3": ["alpha", "beta"]}
    assert concerned == {"결정-001": ["alpha", "beta"]}
    rework = {**integration_plan.open_rework_items([], items, ["alpha", "beta"], []), "directive_features": named}
    one, two, three = (f"결정-001/D{n}" for n in (1, 2, 3))
    errors = integration_plan.validate_plan(plan(("alpha", [one, two, three])), rework, ["alpha", "beta"])
    assert [error.partition(":")[0] for error in errors] == [two, three]
    assert not integration_plan.validate_plan(plan(("alpha", [one, two, three]), ("beta", [two, three])), rework, ["alpha", "beta"])
    with pytest.raises(ValueError, match="결정-001 할 일 2: 개요에 없는 기능 번호"):
        integration_plan.named_features(items, {1: "alpha"}, ["alpha"])
    with pytest.raises(ValueError, match="서로 다른 번호"):
        fx.story(repo / "demo", 2, status="반영-기다림", words=["x"], tasks="- 1 (기능 1, 1): 고친다.")


@pytest.mark.asyncio
async def test_preparation_gives_the_manager_and_the_features_the_same_stories(repo):
    fx.story(repo / "demo", 1, status="반영-기다림", features=(2,), words=["x"], decision="하루 단위.",
             tasks="- 1: 문구를 고친다.\n- 2 (모든 기능): 이름을 맞춘다.")
    fx.story(repo / "demo", 2, status="반영-기다림", words=["y"], decision="아직 넣지 않는다.", tasks=["나중에 한다."])
    commit(repo, "demo")
    prepared = await prepare_spec_cycle(PrepareCycleInput(worktree=str(repo), project="demo", cycle=1, outline_approval="승인-1",
                                                          adjustments=["결정-001"], mode="full"), root=repo.parent)
    assert prepared["rework"]["directive_features"] == {"결정-001/D2": ["alpha", "beta"]}
    assert prepared["rework"]["story_features"] == {"결정-001": ["beta"]}
    # An item can name a feature that the story as a whole does not.
    assert prepared["feature_decisions"] == {"alpha": ["결정-001"], "beta": ["결정-001"]}


@pytest.mark.asyncio
async def test_every_item_of_a_feature_has_its_story_in_the_context_of_that_feature(repo):
    """2026-12-30, C-24: "Q-18 답변을 반영합니다" came with an applied story that the feature could not read."""
    demo = repo / "demo"
    asked = {"question": "어느 쪽인가요?", "words": ["앞의 것"], "decision": "앞의 것으로 합니다.", "features": (1,)}
    fx.story(demo, 1, status="유효", old=["Q-1"], **asked)
    for n, status in ((2, "반영됨"), (3, "반영-기다림"), (4, "반영-기다림"), (5, "반영됨")):
        # 결정-014 had no lasting decision, so once applied it is in no context at all.
        fx.story(demo, n, status=status, old=[f"Q-{n}"], tasks=["고친다."], **{**asked, "decision": "" if n == 2 else asked["decision"]})
    # An earlier Manager put the item of 결정-005 off; it was applied since.
    late = {"question": "Q-5", "adr": "결정-005", "feature": "alpha", "requirement": "none", "severity": "medium",
            "level": "detail", "text": "Q-5 답변을 반영합니다."}
    kept = {"feature": "alpha", "requirement": "REQ-100", "severity": "medium", "level": "detail", "text": "경계가 빠졌습니다."}
    plan_row = {"summary": "모두 미룹니다.", "order": [], "predecessors": {}, "references": {}, "assignments": [], "deferred": [{"item": "alpha", "reason": "다음에 합니다.", "cause": "limit",
                                                 "findings": [late, kept]}]}
    record = cycle(repo, decision="continue")
    record["questions"], record["inputs"]["plan"] = [f"Q-{n}" for n in range(1, 6)], plan_row
    (demo / "cycles/C-1.md").write_text(specs.render_cycle_record(record, date="2026-12-30T00:00:00Z"))
    commit(repo, "demo")
    prepared = await prepare_spec_cycle(PrepareCycleInput(worktree=str(repo), project="demo", cycle=2, outline_approval="승인-1",
                                                          adjustments=["결정-003"], mode="full"), root=repo.parent)
    rework, stories = prepared["rework"], prepared["feature_decisions"]
    items = [(fid, item["adr"]) for fid, rows in rework["own_items"].items() for item in rows if "adr" in item]
    items += [(fid, item.split("/")[0]) for item, fids in rework.get("directive_features", {}).items() for fid in fids]
    items += [(row["feature"], row["adr"]) for row in [*prepared["answered"], *prepared["carried_findings"]] if "adr" in row]
    assert ("alpha", "결정-001") in items and all(sid in stories[fid] for fid, sid in items)
    assert not {"결정-002", "결정-004", "결정-005"} & {sid for _, sid in items}
    assert kept in rework["own_items"]["alpha"] and kept in prepared["carried_findings"]


@pytest.mark.parametrize("decision", ["하루 단위.", ""])
def test_a_feature_keeps_one_set_of_stories_when_a_story_is_applied(repo, decision):
    demo = repo / "demo"
    fx.story(demo, 1, status="반영-기다림", features=(1,), words=["x"], decision=decision, tasks=["고친다."])
    fx.story(demo, 2, status="반영-기다림", features=(1,), words=["y"], tasks=["나중에 한다."])
    commit(repo, "demo/결정")
    numbers = {"alpha": 1, "beta": 2, "gamma": 3}

    def stories(pinned, delivered):
        return {fid: read(repo).for_feature(n, fid, pinned, delivered) for fid, n in numbers.items()}

    # The Manager gives the item to beta, which the story does not name; alpha is named but gets none.
    plan = {"feature_decisions": stories(["결정-001"], {}), "adjustments": ["결정-001"], "scope": {},
            "managed_assignments": {"beta": {"adjustments": ["결정-001/D1"]}}, "detail_reasons": {"beta": ["x"]}}
    used = {fid: spec_cycle_method._feature_stories(plan, fid) for fid in numbers}
    assert used == {"alpha": ["결정-001"], "beta": ["결정-001"], "gamma": []}
    before = {fid: basis(repo, fid, used[fid]) for fid in ("alpha", "beta")}
    cycle(repo, decision="continue", adjustments={"결정-001": {
        "status": "applied", "features": {"beta": "applied"}, "directives": {"D1": "applied"}}})
    records.apply_work_items(demo, ["결정-001"])
    commit(repo, "demo")
    after = stories([], integration_plan.delivered_stories(specs.parse_cycles(demo), read(repo)))
    assert after == used and {fid: basis(repo, fid, after[fid]) for fid in before} == before


def test_a_named_feature_without_a_verdict_keeps_an_unmanaged_item_open():
    features = {"alpha": {"adjustments": {"결정-001": "applied"}, "detail_ran": True}}
    state = {"adjustments": ["결정-001"], "detail_scope": ["alpha"], "verify_scope": ["alpha"], "scope": {},
             "all_features": ["alpha", "beta"]}
    assert spec_cycle_method._adjustment_status(state, features, {"alpha"})["결정-001"]["status"] == "applied"
    state["directive_features"] = {"결정-001/D1": ["alpha", "beta"]}
    assert spec_cycle_method._adjustment_status(state, features, {"alpha"})["결정-001"]["status"] == "queued"


def test_the_change_log_names_only_features_that_reported(repo):
    fx.story(repo / "demo", 1, status="반영-기다림", features=(1, 2), words=["둘 다"], tasks=["고친다."])
    cycle(repo, decision="continue", adjustments={"결정-001": {
        "status": "applied", "features": {"alpha": "applied"}, "directives": {"D1": "applied"}}})
    records.apply_work_items(repo / "demo", ["결정-001"])
    assert read(repo).stories["결정-001"].sections["바뀐 것"].strip() == "- C-1: 할 일 1 반영 확인 (기능 1)."


def test_a_replaced_item_is_withdrawn_and_the_rest_closes_the_story(repo):
    demo = repo / "demo"
    fx.story(demo, 1, status="반영-기다림", features=(1,), words=["x"], decision="최근 순, 20건.",
             tasks=["최근 순으로 정렬한다.", "한 쪽에 20건을 보여 준다."])
    fx.story(demo, 2, status="반영-기다림", features=(1,), words=["50건으로"], tasks=["한 쪽에 50건을 보여 준다."])
    replace = [str(demo), "replace", "결정-001", "결정-002", "--part"]
    assert records.main([*replace, "정렬 설명"]) == 0  # a note
    assert len(read(repo).stories["결정-001"].tasks) == 2 and not read(repo).stories["결정-001"].dropped
    assert records.main([*replace, "할 일 9"]) == 1
    for _ in range(2):
        assert records.main([*replace, "할 일 2"]) == 0
    items = read(repo).queued()
    assert integration_plan.open_adjust_directives(items, []) == {
        "결정-001/D1": "최근 순으로 정렬한다.", "결정-002/D1": "한 쪽에 50건을 보여 준다."}
    items_shown, assigned = spec_feature_nodes.format_adjust_context(demo, ["결정-001"])
    assert "20건" not in items_shown and assigned == {"결정-001": ["결정-001/D1"]}
    shown = spec_feature_nodes.format_decisions_context(demo, ["결정-001"], assigned)
    assert "20건을" not in shown and "- 2: 이제 결정-002에서 정합니다." in shown
    assert "20건을" in read(repo).stories["결정-001"].sections["할 일"]  # the record keeps the text
    assert integration_plan.adjustment_completed(items[0], {"결정-001/D1": "applied"})
    assert records.main([*replace, "할 일 1"]) == 0
    assert read(repo).stories["결정-001"].status == "반영됨"
    assert records.main([*replace, "할 일 1"]) == 0


def test_replacing_an_item_that_a_cycle_carried_out_is_a_note(repo):
    demo = repo / "demo"
    fx.story(demo, 1, status="반영-기다림", words=["x"], tasks=["I-1-1 대신 이름순으로 정한다.", "건수를 정한다."])
    fx.story(demo, 2, words=["y"], decision="다시 정한다.")
    cycle(repo, decision="continue", adjustments={"결정-001": {
        "status": "queued", "features": {"alpha": "applied"}, "directives": {"D1": "applied", "D2": "not_applied"}}})
    records.annotate_replacement(demo, "결정-001", "결정-002", part="할 일 1")
    story = read(repo).stories["결정-001"]
    assert story.status == "반영-기다림" and not story.dropped
    records.annotate_replacement(demo, "결정-001", "결정-002", part="할 일 2")
    assert read(repo).stories["결정-001"].status == "반영됨"


def test_whole_replacement_reads_naturally_for_every_number(repo):
    fx.story(repo / "demo", 1, words=["x"], decision="하나.")
    fx.story(repo / "demo", 2, words=["y"], decision="둘.")
    records.annotate_replacement(repo / "demo", "결정-001", "결정-002")
    assert read(repo).stories["결정-001"].sections["바뀐 것"].strip() == "- 이제 결정-002에서 정합니다."


# --- digest, basis and the generated list -------------------------------------------


def basis(repo, fid, stories_read=()):
    files, stories = spec_graph_inputs.committed(repo, "demo", git(repo, "rev-parse", "HEAD"))
    return spec_graph.feature_basis(spec_graph.build(files, story_files=stories), fid, stories_read)


@pytest.mark.asyncio
async def test_the_record_step_refreshes_lists_without_undoing_convergence(repo):
    demo = repo / "demo"
    fx.story(demo, 1, status="반영-기다림", features=(1,), words=["x"], decision="하루 단위.", tasks=["고친다."])
    base = commit(repo, "demo")
    digest = spec_digest(demo)
    sets = {"alpha": ["결정-001"], "beta": []}
    before = {fid: basis(repo, fid, sets[fid]) for fid in sets}
    out = cycle_record(1, decision="converged", digest=digest, approval="승인-1", results={"alpha": "pass", "beta": "pass"})
    out["integrated"]["pins"] = fx.review_pins(demo, approval_id="승인-1", tasks=["결정-001"])
    out["final"] = final_pass(digest)
    out["adjustments_status"] = {"결정-001": {"status": "applied", "features": {"alpha": "applied"}, "directives": {"D1": "applied"}}}
    (demo / "cycles").mkdir()
    (demo / "cycles/C-1.md").write_text(specs.render_cycle_record(out, date="2026-12-30T00:00:00Z"))
    records.apply_work_items(demo, ["결정-001"])
    step = CommitV2RecordsInput(worktree=str(repo), project="demo", label="cycle-records", round=1, expected_parent=base)
    done = await commit_v2_records_activity(step)
    assert await commit_v2_records_activity(step) == done  # a retry adopts the same commit
    document = next(name for name in done["files"] if name.startswith("demo/spec/"))
    assert "시험 이야기 1" in (repo / document).read_text()
    assert records.refresh_feature_lists(demo) == []
    assert spec_digest(demo) == digest and modes.derive_mode(repo, "demo")["mode"] == "READY"
    assert {fid: basis(repo, fid, sets[fid]) for fid in sets} == before
    assert await _diff_changed_features(repo, "demo", base, done["commit"]) == []
    path = repo / document
    path.write_text(path.read_text().replace("\n## 지금", "\n글을 고쳤다.\n\n## 지금", 1))
    assert spec_digest(demo) != digest
    with pytest.raises(RuntimeError, match="disallowed"):
        await commit_v2_records_activity(CommitV2RecordsInput(worktree=str(repo), project="demo", label="cycle-records", round=2))


def test_only_waiting_stories_of_this_cycle_are_read(repo):
    fx.story(repo / "demo", 1, status="반영-기다림", features=(2,), words=["x"], decision="하루 단위.", tasks=["고친다."])
    data = read(repo)
    assert data.for_feature(2, "beta", [], {}) == [] and data.for_feature(2, "beta", ["결정-001"], {}) == ["결정-001"]
    assert data.for_feature(1, "alpha", ["결정-001"], {}) == []


# --- exact words and questions -------------------------------------------------------


@pytest.mark.parametrize("words", ["세로\x0b탭", "쪽\x0c나눔", "nel\x85x", "줄\u2028## 결정", "줄\u2028```", "cr만\r다음", "a | b <br>\n둘째"])
def test_unusual_line_characters_stay_in_the_owners_words(words):
    path, raw = records.render_story("결정-001", "제목", status="유효", situation="상황.", words=[words, "둘째"], decision="결론.")
    story = records.parse(path, raw)
    assert story.words == (words, "둘째")
    assert records.parse(path, records.revise_state(story, "유효", changes="- x", confirmation=words)).words[-1] == words
    row = records.Approval("승인-1", "2026-12-30T00:00:00Z", "Work 시작", words)
    assert records.parse_approvals((records.APPROVAL_HEADER + row.line()).encode())[0].words == words


@pytest.mark.parametrize("text, kept", [
    ("어디에 둘까요?\n\n## 선택지\n- 로컬\n- 원격", "### 선택지"), ("이대로 둘까요?\n```\n## 코드", "```\n## 코드\n```"), ("???", "???")])
def test_a_reviewers_markdown_does_not_lose_the_question(repo, text, kept):
    first = records.record_question(repo / "demo", text, "REQ-100", "정합성", blocking=True)
    assert kept in read(repo).stories[first].sections["질문"]
    assert records.record_question(repo / "demo", text, "REQ-100", "정합성", blocking=True) == first


def test_a_question_title_ends_at_a_word(repo):
    text = "검색 결과를 최근에 고친 순서로 보여 줄지 아니면 이름 순서로 보여 줄지 소유자가 정해 주셔야 합니다."
    sid = records.record_question(repo / "demo", text, "none", "정합성", blocking=False)
    title = read(repo).stories[sid].title
    assert len(title) <= 40 and text.startswith(title + " ")


# --- the owner view -------------------------------------------------------------------


@pytest.mark.parametrize("reason, why, following", [
    ("cycle_budget", "예산을 다 써서", "추가 Cycle"), ("usage_limited", "사용량 한도", "사용량이 다시 찬 뒤"),
    ("interrupted", "실행이 끊겨", "Cycle을 다시 시작합니다"),
    ("question", "소유자의 답을", "받은 답을 반영해"), ("outline", "개요와 어긋나는", "개요를 고칠지"),
])
def test_status_says_why_the_cycle_stopped_and_what_helps(repo, reason, why, following):
    cycle(repo, decision="stop", stop_reason=reason)
    commit(repo, "demo/cycles")
    now, then = render(repo / "demo").splitlines()[2:4]
    assert now.startswith("- 지금: ") and "C-1에서" in now and why in now and following in then
    assert set(status._STOPS) == set(specs.STOP_REASONS)


def test_an_adjustment_after_the_stop_is_what_comes_next(repo):
    cycle(repo, decision="stop", stop_reason="cycle_budget")
    fx.story(repo / "demo", 1, status="반영-기다림", words=["x"], tasks=["고친다."])
    commit(repo, "demo")
    now, then = render(repo / "demo").splitlines()[2:4]
    assert "예산을 다 써서" in now and "대기 중인 할 일" in then


def test_pr_link_is_in_the_first_part(repo):
    pr = {"state": "open", "draft": True, "approved": False, "url": "https://example.invalid/pull/1"}
    assert "https://example.invalid/pull/1" in render(repo / "demo", pr=pr).partition("\n## ")[0]


@pytest.mark.parametrize("words", ["PR #15를 병합했어. `#9는`", "\\#15를", "```\n#1은\n```\n> #2는", "[a](#req-1) (#114로)"])
def test_a_number_with_a_particle_is_no_tag_and_the_words_stay_exact(tmp_path, words):
    path, raw = records.render_story("결정-001", "번호", status="유효", situation="#96으로 옮긴다", words=[words], decision="한다")
    story = records.parse(path, raw)
    assert story.words == (words,)
    assert raw.decode().startswith("---\ntags: [운영/결정]\n") and "\\#96으로" in raw.decode()
    assert records._HASHTAG.search(raw.decode().split("```")[-1].replace("`#9는`", "").split("## 결정")[0].replace("\\#", "")) is None
    row = records.Approval("승인-1", "2026-12-30T00:00:00Z", "Work 시작", words)
    assert records.parse_approvals((f"---\n{records.TAGS}\n---\n{records.APPROVAL_HEADER}" + row.line()).encode()) == [row]
    assert records.parse(path, records.revise_state(story, "바뀜", replaced_by="결정-002")).words == (words,)
