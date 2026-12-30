"""The approved Outline changes only by exact, owner-confirmed sentences with matching digest, or after it is reopened."""
import json
import re

import pytest

from productforge import (
    admission,
    config,
    integrated_review,
    mermaid,
    modes,
    records,
    source_pin,
    outline_change,
    spec_admission,
    spec_graph,
    spec_graph_inputs,
    spec_scope,
    specs,
    status,
)
from productforge.spec_feature_graph import CommitV2SpecInput, OutlineCheckInput, PrepareCycleInput
from productforge.spec_v2_activities import commit_v2_spec_activity, outline_check_activity, prepare_spec_cycle
from spec_tree import owner_page
import record_tree as fixtures
from test_spec_v2_workflows import commit, direction, git, project, put

OUTLINE = "demo/spec/개요.md"
OLD, NEW = "사용자가 기능을 씁니다.", "사용자가 기능을 하루에 한 번 씁니다."


def edit(repo, did, *pairs, status="반영-기다림", keep=True):
    body = "".join(f"\n```old\n{old}\n```\n\n```new\n{new}\n```\n" for old, new in pairs)
    path = fixtures.story(repo / "demo", int(did.rsplit("-", 1)[1]), status=status,
                          words=["하루에 한 번이면 됩니다."], tasks="- 1: 개요 문장 수정\n" + body)
    if keep:
        commit(repo, path.relative_to(repo).as_posix())
    return path


def text(repo):
    return (repo / OUTLINE).read_bytes().decode()


def tree(repo):
    return spec_admission._ProjectTree(repo, "demo", git(repo, "rev-parse", "HEAD"))


def shown_digest(shown: str) -> str:
    m = re.search(r"확인 값:\s*([0-9a-f]{12})", shown)
    assert m, shown
    return m[1]


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(mermaid, "check_syntax", lambda diagrams: [None] * len(diagrams))
    repo = project(tmp_path, ["alpha"], approval="")
    put(repo, OUTLINE, owner_page({"alpha": "alpha"}).replace("\n\n", "\r\n\r\n", 1))
    commit(repo, OUTLINE)
    direction(repo, "D-2", "outline_approve", "confirmed")
    return repo


def test_show_then_apply_requires_digest_and_commits_record_and_outline(repo, capsys):
    before = (repo / OUTLINE).read_bytes()
    edit(repo, "결정-003", (OLD, NEW), ("처음부터 끝까지", "끝까지"))
    head = git(repo, "rev-parse", "HEAD")
    assert outline_change.main(["show", str(repo / "demo"), "결정-003"]) == 0
    shown = capsys.readouterr().out
    digest = shown_digest(shown)
    assert all(piece in shown for piece in (OLD, NEW, "1. 이전", "2. 이후", "결정-003 승인’", f"확인 값: {digest}"))
    assert git(repo, "rev-parse", "HEAD") == head and (repo / OUTLINE).read_bytes() == before

    # Wrong digest, missing digest, and non-matching answers are refused.
    assert outline_change.main(["apply", str(repo / "demo"), "결정-003", "--digest", "000000000000", "--answer", "결정-003 승인"]) == 1
    assert outline_change.main(["apply", str(repo / "demo"), "결정-003", "--digest", digest, "--answer", "계속 진행해 주세요"]) == 1
    assert outline_change.main(["apply", str(repo / "demo"), "결정-003", "--digest", digest, "--answer", "결정-033 좋아요"]) == 1
    assert git(repo, "rev-parse", "HEAD") == head

    # Editing the record after show invalidates the shown digest.
    edit(repo, "결정-003", (OLD, "사용자가 기능을 매주 씁니다."), ("처음부터 끝까지", "끝까지"))
    assert outline_change.main(["apply", str(repo / "demo"), "결정-003", "--digest", digest, "--answer", "결정-003 승인."]) == 1
    assert (repo / OUTLINE).read_bytes() == before

    # Restore shown record and apply with exact digest.
    edit(repo, "결정-003", (OLD, NEW), ("처음부터 끝까지", "끝까지"))
    head = git(repo, "rev-parse", "HEAD")
    assert outline_change.main(["apply", str(repo / "demo"), "결정-003", "--digest", digest, "--answer", "결정-003 승인."]) == 0
    assert git(repo, "rev-parse", "HEAD^") == head and not git(repo, "status", "--porcelain")
    assert git(repo, "diff", "--name-only", "-z", "HEAD^").strip("\0").split("\0") == [OUTLINE, "demo/결정/결정-003-시험-이야기-3.md"]
    after = (repo / OUTLINE).read_bytes()
    assert after == before.replace(OLD.encode(), NEW.encode()).replace("처음부터 끝까지".encode(), "끝까지".encode())
    story = fixtures.read_story(repo / "demo", 3)
    assert story.status == "반영됨" and story.words == ("하루에 한 번이면 됩니다.", "결정-003 승인.")
    assert spec_admission.require_approved_outline(tree(repo))["id"] == "결정-003"
    assert modes.derive_mode(repo, "demo")["outline_approval"] == "결정-003"


def test_refusal_with_number_is_not_approval(repo):
    edit(repo, "결정-003", (OLD, NEW))
    before = git(repo, "status", "--porcelain"), text(repo)
    digest = shown_digest(outline_change.show(repo / "demo", "결정-003"))
    with pytest.raises(ValueError):
        outline_change.apply(repo / "demo", "결정-003", "결정-003은 바꾸지 마세요.", digest=digest)
    assert (git(repo, "status", "--porcelain"), text(repo)) == before


@pytest.mark.parametrize("amend_old", [True, False])
def test_only_the_first_confirmation_can_approve_bytes(repo, amend_old):
    put(repo, OUTLINE, text(repo).replace(OLD, NEW))
    if amend_old:
        path = f"demo/{records.APPROVALS}"
        put(repo, path, (repo / path).read_text().replace("사용자 지시", "기록 보충"))
        commit(repo, OUTLINE, path)
    else:
        commit(repo, OUTLINE)
        edit(repo, "결정-003", (OLD, "다른 문장입니다."), status="반영됨", keep=True)
    with pytest.raises(ValueError if amend_old else spec_admission.OutlineApprovalRequired):
        spec_admission.require_approved_outline(tree(repo))
    if not amend_old:
        for pr in (None, {"state": "open", "draft": False, "approved": False}):
            assert modes.derive_mode(repo, "demo", spec_pr=pr)["next_action"] == "outline_review"


def test_a_record_without_the_owners_answer_approves_nothing(repo):
    put(repo, OUTLINE, text(repo).replace(OLD, NEW))
    edit(repo, "결정-003", (OLD, NEW), status="반영됨")
    commit(repo, "demo")
    with pytest.raises(spec_admission.OutlineApprovalRequired):
        spec_admission.require_approved_outline(tree(repo))


def test_failed_commit_keeps_the_draft_and_index(repo, monkeypatch):
    edit(repo, "결정-003", (OLD, NEW))
    record = fixtures.path(repo / "demo", 3)
    digest = shown_digest(outline_change.show(repo / "demo", "결정-003"))
    before = git(repo, "status", "--porcelain"), text(repo), record.read_bytes()
    original = source_pin._git

    def fail(repo, *args, **kwargs):
        if args[0] in {"commit", "commit-tree"}:
            raise ValueError("commit failed")
        return original(repo, *args, **kwargs)

    monkeypatch.setattr(source_pin, "_git", fail)
    with pytest.raises(ValueError, match="commit failed"):
        outline_change.apply(repo / "demo", "결정-003", "결정-003 승인", digest=digest)
    assert (git(repo, "status", "--porcelain"), text(repo), record.read_bytes()) == before


def test_apply_does_not_overwrite_a_moved_head(repo, monkeypatch):
    edit(repo, "결정-003", (OLD, NEW))
    digest = shown_digest(outline_change.show(repo / "demo", "결정-003"))
    original = source_pin._git

    def move(repo, *args, **kwargs):
        if args[0] == "update-ref":
            git(repo, "commit", "--allow-empty", "-m", "unrelated head move")
        return original(repo, *args, **kwargs)

    monkeypatch.setattr(source_pin, "_git", move)
    with pytest.raises(ValueError, match="update-ref"):
        outline_change.apply(repo / "demo", "결정-003", "결정-003 승인", digest=digest)
    assert git(repo, "log", "-1", "--format=%s") == "unrelated head move"
    assert OLD in text(repo) and fixtures.read_story(repo / "demo", 3).status == "반영-기다림"


@pytest.mark.asyncio
async def test_clean_outline_head_is_checked(repo):
    put(repo, OUTLINE, text(repo).replace(OLD, NEW))
    commit(repo, OUTLINE)
    with pytest.raises(ValueError, match="승인된 Outline은 작업에서 바꿀 수 없습니다"):
        await commit_v2_spec_activity(CommitV2SpecInput(str(repo), "demo", "outline", 1))


def test_apply_refuses_if_outline_changed_after_show(repo):
    edit(repo, "결정-004", (OLD, NEW))
    digest = shown_digest(outline_change.show(repo / "demo", "결정-004"))
    # Even if Outline is validly changed and re-approved under an earlier D-3, D-4's old digest must fail.
    put(repo, OUTLINE, text(repo).replace("전체 과정", "모든 과정"))
    commit(repo, OUTLINE)
    direction(repo, "결정-003", "outline_approve", "confirmed")
    with pytest.raises(ValueError, match="확인 값이 맞지 않습니다"):
        outline_change.apply(repo / "demo", "결정-004", "결정-004 승인", digest=digest)


@pytest.mark.asyncio
async def test_confirmed_sentence_change_starts_a_cycle_with_a_new_budget(repo, tmp_path):
    edit(repo, "결정-003", (OLD, NEW), keep=True)
    digest = shown_digest(outline_change.show(repo / "demo", "결정-003"))
    outline_change.apply(repo / "demo", "결정-003", "결정-003 승인", digest=digest)
    plan = await prepare_spec_cycle(PrepareCycleInput(str(repo), "demo", 1, "결정-003"), root=tmp_path)
    assert plan["pins"]["outline_approval"] == "결정-003"
    assert plan["pins"]["outline_digest"] == specs.spec_digest(repo / "demo")
    assert plan["pins"]["outline_commit"] == git(repo, "rev-parse", "HEAD")
    with pytest.raises(spec_admission.OutlineApprovalRequired, match="결정-003"):
        await prepare_spec_cycle(PrepareCycleInput(str(repo), "demo", 1, "승인-2"), root=tmp_path)


@pytest.mark.parametrize(("pairs", "message"), [
    ([("없는 문장", "x")], "1번 이전 글이 개요에 없습니다"),
    ([("기능", "x")], "여러 번"),
    ([(OLD, NEW), (OLD[2:], "x")], "겹칩니다"),
    ([("[1. alpha](기능/1-alpha/1-alpha.md)", "[1. beta](기능/1-alpha/1-alpha.md)")], "기능 목록"),
    ([("alpha 일을 맡습니다.", "다른 일을 맡습니다.")], "기능 목록"),
    ([("| 1장 |", "| 2장 |")], "기능 목록"),
    ([(OLD, "사용자가 피처를 씁니다.")], "피처"),
    ([("## 1. 기능을 씁니다", "## 2. 기능을 씁니다")], "제목"),
    ([("## 한눈에 보기", "## 요약")], "제목"),
])
def test_refused_changes_leave_everything_alone(repo, pairs, message):
    before = text(repo)
    edit(repo, "결정-003", *pairs)
    head = git(repo, "rev-parse", "HEAD")
    digest = outline_change.confirm_digest(fixtures.read_story(repo / "demo", 3).authored.encode(), (repo / OUTLINE).read_bytes())
    with pytest.raises(ValueError, match=message):
        outline_change.apply(repo / "demo", "결정-003", "결정-003 승인", digest=digest)
    assert git(repo, "rev-parse", "HEAD") == head and text(repo) == before


def test_change_needs_the_approved_outline_a_clean_checkout_and_no_open_work(repo, tmp_path, monkeypatch):
    edit(repo, "결정-003", (OLD, NEW))
    put(repo, "demo/결정/결정-000-처음-요청.md", "# 목표\n\n다른 글입니다.\n")
    with pytest.raises(ValueError, match="demo/결정/결정-000-처음-요청.md"):
        outline_change.show(repo / "demo", "결정-003")
    git(repo, "checkout", "--", "demo/결정/결정-000-처음-요청.md")

    from productforge import work_activities

    runs = {"pf.demo.b1": {"state": "completed"}, "pf.demo.b2": {"state": "blocked"}, "pf.other.b1": None}
    monkeypatch.setattr(work_activities, "latest_run_row", lambda work, root: runs[work])
    for work in runs:
        (config.work_root(tmp_path) / work).mkdir(parents=True)
    assert outline_change.show(repo / "demo", "결정-003")
    for state in ({"state": "running"}, None):
        runs["pf.demo.b2"] = state
        with pytest.raises(ValueError, match=r"pf\.demo\.b2"):
            outline_change.show(repo / "demo", "결정-003")
    runs["pf.demo.b2"] = {"state": "failed"}

    git(repo, "add", "demo/결정/결정-003-시험-이야기-3.md")
    put(repo, OUTLINE, text(repo) + "덧붙임\n")
    commit(repo, OUTLINE)
    edit(repo, "결정-004", (OLD, NEW))
    with pytest.raises(ValueError, match="승인된 것과 다릅니다"):
        outline_change.show(repo / "demo", "결정-004")


def test_reopened_outline_has_no_sentence_change(repo):
    direction(repo, "결정-003", "outline_revise", "confirmed")
    edit(repo, "결정-004", (OLD, NEW))
    with pytest.raises(ValueError, match="승인된 Outline이 없습니다"):
        outline_change.show(repo / "demo", "결정-004")


@pytest.mark.parametrize(
    "body",
    [
        "",
        "```old\na\n```\n",
        "```new\na\n```\n```old\nb\n```\n",
        "```old\na\n```\n```new\na\n```\n",
        "```old\n\n```\n```new\na\n```\n",
        "```old\na\n```\nand\n```new\nb\n```\n",
        "```old\na\n",
    ],
)
def test_malformed_pairs_are_refused(body):
    with pytest.raises(ValueError):
        records.render_story("결정-003", "개요 문장을 고친다", status="반영-기다림",
                             situation="질문에 답합니다.", words=["네"], tasks="- 1: 문장 수정\n" + body if body else "")


@pytest.mark.asyncio
async def test_outline_work_may_not_change_the_approved_outline(repo):
    async def write(content):
        put(repo, OUTLINE, content)
        return await commit_v2_spec_activity(CommitV2SpecInput(str(repo), "demo", "outline", 1))

    approved = text(repo)
    with pytest.raises(ValueError, match="승인된 Outline은 작업에서 바꿀 수 없습니다"):
        await write(approved.replace(OLD, NEW))
    git(repo, "checkout", "--", "demo/spec")
    direction(repo, "결정-003", "outline_revise", "confirmed")
    assert (await write(approved.replace(OLD, NEW)))["committed"]


def validate(repo, method, **data):
    return spec_admission.validate_project_inputs(
        data, method, repo, "demo", git(repo, "rev-parse", "HEAD"),
        graph_node_limit=50, criteria_limit=50, parallel_limit=2,
    )


def test_admission_locks_outline_work_and_cycle_needs_the_approved_bytes(repo):
    with pytest.raises(ValueError, match="승인된 Outline은 바꿀 수 없습니다"):
        validate(repo, "spec_outline", round=1, mode="full")
    scope = {
        "mode": "focused",
        "base_commit": git(repo, "rev-parse", "HEAD"),
        "verify": {},
        "edits": [{"path": "spec/개요.md", "start": 1, "end": 1, "issue": "제목"}],
    }
    with pytest.raises(ValueError, match="승인된 Outline은 바꿀 수 없습니다"):
        validate(repo, "spec_outline", round=1, mode="scoped", scope=scope)
    assert validate(repo, "spec_cycle", cycle=1, mode="full")[0]["outline_approval"] == "승인-2"
    put(repo, OUTLINE, text(repo).replace(OLD, NEW))
    commit(repo, OUTLINE)
    with pytest.raises(ValueError, match="승인된 것과 다릅니다"):
        validate(repo, "spec_cycle", cycle=1, mode="full")
    with pytest.raises(ValueError, match="승인된 것과 다릅니다"):
        admission._require_current_review(repo, "demo", git(repo, "rev-parse", "HEAD"), repo, "HEAD")
    direction(repo, "결정-003", "outline_revise", "confirmed")
    assert validate(repo, "spec_outline", round=1, mode="full")[0]["directions"] == ["결정-003"]


@pytest.mark.asyncio
async def test_outline_does_not_commit_a_forbidden_word(repo):
    direction(repo, "결정-003", "outline_revise", "confirmed")
    pin = git(repo, "rev-parse", "HEAD")
    put(repo, OUTLINE, text(repo).replace(OLD, "사용자가 피처를 씁니다."))
    result = await commit_v2_spec_activity(CommitV2SpecInput(str(repo), "demo", "outline", 1, admitted_commit=pin))
    assert not result["committed"] and "피처" in "\n".join(result["failures"])
    assert git(repo, "rev-parse", "HEAD") == pin


@pytest.mark.asyncio
async def test_outline_allows_new_chapter_before_detail(repo, tmp_path):
    put(repo, OUTLINE, text(repo).replace("## 이번 버전의 범위", "## 2. 새 장\n\n나중에 기능을 설명합니다.\n\n## 이번 버전의 범위"))
    head = commit(repo, OUTLINE)
    result = await outline_check_activity(OutlineCheckInput(str(repo), "demo", head))
    assert not any("not cited by any requirement" in failure for failure in result["failures"])
    direction(repo, "결정-003", "outline_approve", "confirmed")
    plan = await prepare_spec_cycle(PrepareCycleInput(str(repo), "demo", 1, "승인-3"), root=tmp_path)
    assert plan["verify_scope"] == ["alpha"]


@pytest.mark.asyncio
async def test_words_added_by_an_outline_work_are_checked(repo):
    base = git(repo, "rev-parse", "HEAD")
    fdoc = "demo/spec/기능/1-alpha/1-alpha.md"
    put(repo, fdoc, (repo / fdoc).read_text(encoding="utf-8") + "\n피처를 나눕니다.\n")
    head = commit(repo, fdoc)
    result = await outline_check_activity(OutlineCheckInput(str(repo), "demo", head, base_commit=base))
    assert any("1-alpha.md" in row and "피처" in row and "기능" in row for row in result["failures"])
    assert (await outline_check_activity(OutlineCheckInput(str(repo), "demo", head, base_commit=head)))["failures"] == [
        row for row in result["failures"] if "피처" not in row
    ]


def test_status_and_pr_list_sentence_changes_only_after_latest_whole_approval(repo):
    edit(repo, "결정-003", (OLD, NEW))
    digest = shown_digest(outline_change.show(repo / "demo", "결정-003"))
    outline_change.apply(repo / "demo", "결정-003", "결정-003 승인", digest=digest)
    direction(repo, "결정-004", "outline_revise", "applied")
    direction(repo, "승인-5", "outline_approve", "confirmed")
    new = "사용자가 기능을 이틀에 한 번 씁니다."
    edit(repo, "결정-006", (NEW, new))
    digest = shown_digest(outline_change.show(repo / "demo", "결정-006"))
    head = outline_change.apply(repo / "demo", "결정-006", "결정-006 승인", digest=digest)
    shown = status.render(repo / "demo", source_commit=head, observed_at="2026-12-08T00:00:00Z")
    pr = status.render_pr_body(repo, "demo", head)
    assert "결정-003" not in shown and "결정-003" not in pr
    assert "이틀에" in shown and NEW not in shown and new not in shown
    assert NEW in pr and new in pr


@pytest.mark.asyncio
async def test_pass_reuse_follows_basis_across_outline_edit_and_reopened_approval(tmp_path, monkeypatch):
    """B4.2: Only features whose rested-on text changed re-check after outline_edit or reopened outline_approve."""
    monkeypatch.setattr(config, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(mermaid, "check_syntax", lambda diagrams: [None] * len(diagrams))
    r = project(tmp_path, ["alpha", "beta"], approval="")
    # Give alpha 개요 1장 and beta 개요 2장 so editing chapter 1 only invalidates alpha!
    two_ch_outline = (
        "---\ntags: [구조/계약]\n---\n# 데모\n\n사용자가 기능을 씁니다.\n\n"
        "예를 들어 사용자가 기록을 남기면 처리합니다.\n\n"
        "## 한눈에 보기\n\n```mermaid\nflowchart LR\n  A[1] --> B[2]\n```\n\n"
        "## 기능\n\n| 기능 | 하는 일 | 위치 |\n| --- | --- | --- |\n"
        "| [1. alpha](기능/1-alpha/1-alpha.md) | 알파 일을 맡습니다. | 1장 |\n"
        "| [2. beta](기능/2-beta/2-beta.md) | 베타 일을 맡습니다. | 2장 |\n\n"
        "## 1. 첫 단계\n\n기능 1이 하루에 한 번 돌립니다.\n\n"
        "## 2. 둘째 단계\n\n기능 2가 결과를 정리합니다.\n\n"
        "## 이번 버전의 범위\n\n| 이번에 만듭니다 | 하지 않습니다 |\n| --- | --- |\n| 전체 | 기타 |\n\n"
        "## 더 읽을거리\n\n- [용어](용어.md): 말 뜻.\n"
    )
    put(r, OUTLINE, two_ch_outline)
    beta_req = "demo/spec/기능/2-beta/REQ-200-기본-요구.md"
    put(r, beta_req, (r / beta_req).read_text(encoding="utf-8").replace("근거: 개요 1장", "근거: 개요 2장"))
    commit(r, OUTLINE, beta_req)
    direction(r, "D-2", "outline_approve", "confirmed")
    c1_head = git(r, "rev-parse", "HEAD")

    # Compute exact bases for alpha and beta at C-1 and record C-1 as passed & merged.
    files_map, adrs_map = spec_graph_inputs.committed(r, "demo", c1_head)
    g = spec_graph_inputs.inputs(files_map, adrs_map, "demo").build()
    b_alpha = spec_scope.basis_digest(feature_basis=spec_graph.feature_basis(g, "alpha"), source_commit="", evidence=[])
    b_beta = spec_scope.basis_digest(feature_basis=spec_graph.feature_basis(g, "beta"), source_commit="", evidence=[])
    c1 = {
        "cycle": 1, "workflow_id": "wf-1", "base_commit": c1_head, "final_commit": c1_head,
        "outline_approval": "승인-2", "digest": "sha256:" + "0" * 64,
        "inputs": {"carried_from": "", "findings": [], "adjustments": [], "carry_source_questions": [],
                   "excluded_findings": 0, "answered": []},
        "detail": {"commit": c1_head, "scope": ["alpha", "beta"], "reasons": {}, "skipped": False,
                   "outline_proposals": [], "changed_features": []},
        "adjustments_status": {},
        "features": {
            "alpha": {"result": "pass", "reviews": 1, "findings": [], "branch": "wt/demo/alpha-c1",
                      "commit": c1_head, "workflow_id": "wf-a", "detail_ran": True,
                      "verified_commit": c1_head, "basis": b_alpha, "review_modes": ["full"],
                      "adjustments": {}, "evidence_requests": []},
            "beta": {"result": "pass", "reviews": 1, "findings": [], "branch": "wt/demo/beta-c1",
                     "commit": c1_head, "workflow_id": "wf-b", "detail_ran": True,
                     "verified_commit": c1_head, "basis": b_beta, "review_modes": ["full"],
                     "adjustments": {}, "evidence_requests": []},
        },
        "merged": ["alpha", "beta"],
        "integrated": {"verdict": "pass", "digest": "sha256:" + "0" * 64, "findings": [], "directions": []},
        "gate": {"ready": True, "failures": []}, "questions": [],
        "decision": "converged", "stop_reason": "", "summary": "통과.",
    }
    put(r, "demo/cycles/C-1.md", specs.render_cycle_record(c1, date="2026-12-07T00:00:00Z"))
    commit(r, "demo/cycles/C-1.md")

    # 1) Apply outline_edit changing ONLY chapter 1 (cited by alpha, not beta).
    edit(r, "결정-003", ("기능 1이 하루에 한 번 돌립니다.", "기능 1이 매시간 돌립니다."))
    digest = shown_digest(outline_change.show(r / "demo", "결정-003"))
    outline_change.apply(r / "demo", "결정-003", "결정-003 승인", digest=digest)

    plan = await prepare_spec_cycle(PrepareCycleInput(str(r), "demo", 2, "결정-003", mode="full"), root=tmp_path)
    assert plan["valid_passed_features"] == ["beta"]
    assert plan["verify_scope"] == ["alpha"]
    assert plan["consumed_budget"] == 0

    # 2) Reopen whole Outline with outline_revise + new outline_approve D-5 touching ONLY chapter 1 again.
    direction(r, "결정-004", "outline_revise", "applied")
    put(r, OUTLINE, text(r).replace("기능 1이 매시간 돌립니다.", "기능 1이 10분마다 돌립니다."))
    commit(r, OUTLINE)
    direction(r, "D-5", "outline_approve", "confirmed")
    plan2 = await prepare_spec_cycle(PrepareCycleInput(str(r), "demo", 2, "승인-5", mode="full"), root=tmp_path)
    assert plan2["valid_passed_features"] == ["beta"]
    assert plan2["verify_scope"] == ["alpha"]
    assert plan2["consumed_budget"] == 0


def test_owner_question_puts_keeping_the_outline_first():
    ok = "세션을 어떻게 할까요? 1. Outline을 그대로 둡니다: 기능에서 뺍니다. 2. 문장을 바꿉니다."
    assert integrated_review._KEEP_OUTLINE.search(ok)
    for bad in ("어떻게 할까요?", "1. 문장을 바꿉니다. 2. Outline을 그대로 둡니다: 뺍니다.", "1. Outline을 그대로 둡니다:"):
        assert not integrated_review._KEEP_OUTLINE.search(bad), bad


def test_applied_sentence_change_cannot_be_replaced_whole(repo):
    edit(repo, "결정-003", (OLD, NEW))
    digest = shown_digest(outline_change.show(repo / "demo", "결정-003"))
    outline_change.apply(repo / "demo", "결정-003", "결정-003 승인", digest=digest)
    edit(repo, "결정-004", (NEW, "사용자가 기능을 매주 씁니다."))
    with pytest.raises(ValueError, match="--part"):
        records.annotate_replacement(repo / "demo", "결정-003", "결정-004")
    assert spec_admission.require_approved_outline(tree(repo))["id"] == "결정-003"


def test_apply_retry_ignores_trailing_whitespace_or_newline(repo):
    edit(repo, "결정-003", (OLD, NEW))
    digest = shown_digest(outline_change.show(repo / "demo", "결정-003"))
    first = outline_change.apply(repo / "demo", "결정-003", "결정-003 승인\n", digest=digest)
    assert outline_change.apply(repo / "demo", "결정-003", "결정-003 승인", digest=digest) == first


def test_open_works_reads_runs_that_ended_under_an_earlier_core(tmp_path):
    def run(work, *states):
        for revision, state in enumerate(states, 1):
            path = config.work_dir(work, tmp_path) / f"records/WorkRun/{revision}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"work_id": work, "work_spec_revision": 1, "revision": revision,
                                        "state": state, "core_version": "1.8.3"}))

    run("pf.demo.b1", "running", "completed")
    run("pf.demo.b2", "blocked")
    assert outline_change.open_works("demo", tmp_path) == []
    run("pf.demo.b3", "completed", "running")
    config.work_dir("pf.demo.b4", tmp_path).mkdir(parents=True)
    assert outline_change.open_works("demo", tmp_path) == ["pf.demo.b3", "pf.demo.b4"]
