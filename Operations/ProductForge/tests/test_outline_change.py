"""The approved Outline changes only by exact, owner-confirmed sentences, or after it is reopened."""
import json

import pytest

from productforge import admission, config, integrated_review, mermaid, modes, outline_change, spec_admission, specs, status
from productforge.spec_feature_graph import CommitV2SpecInput, OutlineCheckInput, PrepareCycleInput
from productforge.spec_v2_activities import commit_v2_spec_activity, outline_check_activity, prepare_spec_cycle
from spec_tree import owner_page
from test_spec_v2_workflows import commit, direction, git, project, put

OUTLINE = "demo/spec/Outline.md"
OLD, NEW = "사용자가 기능을 씁니다.", "사용자가 기능을 하루에 한 번 씁니다."


def edit(repo, did, *pairs, status="draft", keep=False):
    body = "".join(f"\n```old\n{old}\n```\n\n```new\n{new}\n```\n" for old, new in pairs)
    put(repo, f"demo/directions/{did}.md", f"---\nkind: outline_edit\nstatus: {status}\nrecorded_by: blacksmith\n"
        f"date: 2026-12-07T00:00:00Z\n---\n## User words\n하루에 한 번이면 됩니다.\n\n## Directives\n\n## Outline edits\n{body}")
    if keep:
        commit(repo, f"demo/directions/{did}.md")


def text(repo):
    return (repo / OUTLINE).read_bytes().decode()


def tree(repo):
    return spec_admission._ProjectTree(repo, "demo", git(repo, "rev-parse", "HEAD"))


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(mermaid, "check_syntax", lambda diagrams: [None] * len(diagrams))
    repo = project(tmp_path, ["alpha"], approval="")
    put(repo, OUTLINE, owner_page({"alpha": "알파"}).replace("\n\n", "\r\n\r\n", 1))  # bytes outside the pairs stay
    commit(repo, OUTLINE)
    direction(repo, "D-2", "outline_approve", "confirmed")
    return repo


def test_show_then_apply_commits_record_and_outline_as_the_new_approval(repo, capsys):
    before = (repo / OUTLINE).read_bytes()
    edit(repo, "D-3", (OLD, NEW), ("처음부터 끝까지", "끝까지"))
    head = git(repo, "rev-parse", "HEAD")
    assert outline_change.main(["show", str(repo / "demo"), "D-3"]) == 0
    shown = capsys.readouterr().out
    assert all(text in shown for text in (OLD, NEW, "1. 이전", "2. 이후", "D-3라고 번호를"))
    assert git(repo, "rev-parse", "HEAD") == head and (repo / OUTLINE).read_bytes() == before

    apply = ["apply", str(repo / "demo"), "D-3", "--answer"]
    assert outline_change.main([*apply, "계속 진행해 주세요"]) == 1  # another "go on" is not an approval
    assert outline_change.main([*apply, "D-33 좋아요"]) == 1
    assert git(repo, "rev-parse", "HEAD") == head
    assert outline_change.main([*apply, "3번 바꿔 주세요"]) == 0
    assert git(repo, "rev-parse", "HEAD^") == head and not git(repo, "status", "--porcelain")
    assert git(repo, "diff", "--name-only", "-z", "HEAD^").strip("\0").split("\0") == ["demo/directions/D-3.md", OUTLINE]
    after = (repo / OUTLINE).read_bytes()
    assert after == before.replace(OLD.encode(), NEW.encode()).replace("처음부터 끝까지".encode(), "끝까지".encode())
    row = specs.parse_directions(repo / "demo")[-1]
    assert row["status"] == "confirmed" and row["user_words"].endswith("하루에 한 번이면 됩니다.\n\n3번 바꿔 주세요")
    assert specs.current_outline_approval([row])["id"] == "D-3"
    assert spec_admission.require_approved_outline(tree(repo))["id"] == "D-3"
    assert modes.derive_mode(repo, "demo")["outline_approval"] == "D-3"


@pytest.mark.asyncio
async def test_confirmed_sentence_change_starts_a_cycle_with_a_new_budget(repo, tmp_path):
    edit(repo, "D-3", (OLD, NEW), keep=True)  # a draft may already be committed
    outline_change.apply(repo / "demo", "D-3", "D-3 네")
    plan = await prepare_spec_cycle(PrepareCycleInput(str(repo), "demo", 1, "D-3"), root=tmp_path)
    assert plan["pins"]["outline_approval"] == "D-3" and "D-3" in plan["pins"]["directions"]
    assert plan["pins"]["outline_commit"] == git(repo, "rev-parse", "HEAD")
    with pytest.raises(spec_admission.OutlineApprovalRequired, match="D-3"):
        await prepare_spec_cycle(PrepareCycleInput(str(repo), "demo", 1, "D-2"), root=tmp_path)


@pytest.mark.parametrize(("pairs", "message"), [
    ([("없는 문장", "x")], "1번 이전 글이 Outline에 없습니다"),
    ([("기능", "x")], "여러 번"),
    ([(OLD, NEW), (OLD[2:], "x")], "겹칩니다"),
    ([("[알파](features/alpha/index.md)", "[베타](features/alpha/index.md)")], "기능 목록"),
    ([(OLD, "사용자가 피처를 씁니다.")], "피처"),
    ([("## 한눈에 보기", "## 요약")], "고칠 것"),
])
def test_refused_changes_leave_everything_alone(repo, pairs, message):
    before = text(repo)
    edit(repo, "D-3", *pairs)
    head = git(repo, "rev-parse", "HEAD")
    with pytest.raises(ValueError, match=message):
        outline_change.apply(repo / "demo", "D-3", "D-3")
    assert git(repo, "rev-parse", "HEAD") == head and text(repo) == before


def test_change_needs_the_approved_outline_a_clean_checkout_and_no_open_work(repo, tmp_path, monkeypatch):
    edit(repo, "D-3", (OLD, NEW))
    put(repo, "demo/brief.md", "# 목표\n\n다른 글입니다.\n")
    with pytest.raises(ValueError, match="demo/brief.md"):
        outline_change.show(repo / "demo", "D-3")
    git(repo, "checkout", "--", "demo/brief.md")

    from productforge import work_activities
    runs = {"pf.demo.b1": {"state": "completed"}, "pf.demo.b2": {"state": "blocked"}, "pf.other.b1": None}
    monkeypatch.setattr(work_activities, "_latest_run", lambda work, root: runs[work])
    for work in runs:
        (config.work_root(tmp_path) / work).mkdir(parents=True)
    assert outline_change.show(repo / "demo", "D-3")
    for state in ({"state": "running"}, None):  # None: admitted but not started
        runs["pf.demo.b2"] = state
        with pytest.raises(ValueError, match=r"pf\.demo\.b2"):
            outline_change.show(repo / "demo", "D-3")
    runs["pf.demo.b2"] = {"state": "failed"}

    git(repo, "add", "demo/directions/D-3.md")
    put(repo, OUTLINE, text(repo) + "덧붙임\n")
    commit(repo, OUTLINE)
    edit(repo, "D-4", (OLD, NEW))
    with pytest.raises(ValueError, match="승인된 것과 다릅니다"):
        outline_change.show(repo / "demo", "D-4")


def test_reopened_outline_has_no_sentence_change(repo):
    direction(repo, "D-3", "outline_revise", "confirmed")
    edit(repo, "D-4", (OLD, NEW))
    with pytest.raises(ValueError, match="승인된 Outline이 없습니다"):
        outline_change.show(repo / "demo", "D-4")


@pytest.mark.parametrize("body", ["", "```old\na\n```\n", "```new\na\n```\n```old\nb\n```\n", "```old\na\n```\n```new\na\n```\n",
                                  "```old\n\n```\n```new\na\n```\n", "```old\na\n```\nand\n```new\nb\n```\n", "```old\na\n"])
def test_malformed_pairs_are_refused(body):
    text = ("---\nkind: outline_edit\nstatus: draft\nrecorded_by: blacksmith\ndate: 2026-12-07T00:00:00Z\n---\n"
            f"## User words\n네\n\n## Directives\n\n## Outline edits\n{body}")
    with pytest.raises(ValueError, match="Outline edits"):
        specs._parse_direction("D-3.md", 3, text)


def rows(*items):
    return [{"n": n, "id": f"D-{n}", "kind": kind, "status": state, **more}
            for n, (kind, state, more) in enumerate(items, 1)]


def test_only_a_confirmed_reopening_unlocks_the_outline():
    approve, change = ("outline_approve", "confirmed", {}), ("outline_edit", "confirmed", {})
    plan = {"slice_plan": {"spec_adds": [], "spec_scope": {"edits": [{"path": "spec/choices.md"}]}}}
    naming = {"slice_plan": {"spec_adds": [], "spec_scope": {"edits": [{"path": "spec/Outline.md"}]}}}
    for items, locked in [
        ([], False), ([("outline_revise", "applied", {})], False), ([approve], True), ([approve, change], True),
        ([approve, ("outline_revise", "draft", {})], True), ([approve, ("outline_revise", "confirmed", {})], False),
        ([approve, ("outline_revise", "applied", {})], False), ([approve, ("outline_revise", "applied", {}), approve], True),
        ([approve, ("outline_revise", "confirmed", plan)], True), ([approve, ("outline_revise", "confirmed", naming)], False),
        ([approve, ("outline_edit", "draft", {})], True), ([approve, ("adjust", "queued", {})], True),
    ]:
        assert specs.outline_locked(rows(*items)) == locked, items


@pytest.mark.asyncio
async def test_outline_work_may_not_change_the_approved_outline(repo):
    async def write(content):
        put(repo, OUTLINE, content)
        return await commit_v2_spec_activity(CommitV2SpecInput(str(repo), "demo", "outline", "outline", 1))

    approved = text(repo)
    with pytest.raises(ValueError, match="승인된 Outline은 작업에서 바꿀 수 없습니다"):
        await write(approved.replace(OLD, NEW))
    git(repo, "checkout", "--", "demo/spec")
    direction(repo, "D-3", "outline_revise", "confirmed")
    assert (await write(approved.replace(OLD, NEW)))["committed"]


def validate(repo, method, **data):
    return spec_admission.validate_project_inputs(data, method, repo, "demo", git(repo, "rev-parse", "HEAD"),
                                                  graph_node_limit=50, criteria_limit=50, parallel_limit=2)


def test_admission_locks_outline_work_and_cycle_needs_the_approved_bytes(repo):
    with pytest.raises(ValueError, match="승인된 Outline은 바꿀 수 없습니다"):
        validate(repo, "spec_outline", round=1, mode="full")
    scope = {"mode": "focused", "base_commit": git(repo, "rev-parse", "HEAD"), "verify": {},
             "edits": [{"path": "spec/Outline.md", "start": 1, "end": 1, "issue": "제목"}]}
    with pytest.raises(ValueError, match="승인된 Outline은 바꿀 수 없습니다"):
        validate(repo, "spec_outline", round=1, mode="scoped", scope=scope)
    assert validate(repo, "spec_cycle", cycle=1, mode="full")[0]["outline_approval"] == "D-2"
    put(repo, OUTLINE, text(repo).replace(OLD, NEW))
    commit(repo, OUTLINE)
    with pytest.raises(ValueError, match="승인된 것과 다릅니다"):
        validate(repo, "spec_cycle", cycle=1, mode="full")
    with pytest.raises(ValueError, match="승인된 것과 다릅니다"):  # BUILD and planned BUILD share this check
        admission._require_current_review(repo, "demo", git(repo, "rev-parse", "HEAD"), repo, "HEAD")
    direction(repo, "D-3", "outline_revise", "confirmed")
    assert validate(repo, "spec_outline", round=1, mode="full")[0]["directions"] == ["D-3"]


@pytest.mark.asyncio
async def test_words_added_by_an_outline_work_are_checked(repo):
    base = git(repo, "rev-parse", "HEAD")
    put(repo, "demo/spec/choices.md", "# 설계 선택\n\n## 설계 선택\n\n피처를 나눕니다.\n")
    head = commit(repo, "demo/spec/choices.md")
    result = await outline_check_activity(OutlineCheckInput(str(repo), "demo", head, base_commit=base))
    assert any("choices.md:5" in row and "피처" in row and "기능" in row for row in result["failures"])
    assert (await outline_check_activity(OutlineCheckInput(str(repo), "demo", head, base_commit=head)))["failures"] == [
        row for row in result["failures"] if "피처" not in row]


def test_status_lists_every_sentence_changed_since_the_first_approval(repo):
    edit(repo, "D-3", (OLD, NEW))
    outline_change.apply(repo / "demo", "D-3", "D-3")
    direction(repo, "D-4", "outline_revise", "applied")
    direction(repo, "D-5", "outline_approve", "confirmed")
    shown = status.render(repo / "demo", source_commit="abc", observed_at="2026-12-08T00:00:00Z")
    section = shown.split("## 승인 뒤 바뀐 Outline 문장\n")[1].split("\n## ")[0]
    assert f"이전: {OLD}" in section and f"이후: {NEW}" in section
    assert section.index("- D-3 (") < section.index("- D-5 (") and "전체를 다시 승인" in section


def test_owner_question_puts_keeping_the_outline_first():
    ok = "세션을 어떻게 할까요? 1. Outline을 그대로 둡니다: 기능에서 뺍니다. 2. 문장을 바꿉니다."
    assert integrated_review._KEEP_OUTLINE.search(ok)
    for bad in ("어떻게 할까요?", "1. 문장을 바꿉니다. 2. Outline을 그대로 둡니다: 뺍니다.", "1. Outline을 그대로 둡니다:"):
        assert not integrated_review._KEEP_OUTLINE.search(bad), bad
