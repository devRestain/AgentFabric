"""A new Work for a Cycle that ended without a record starts from the feature text the earlier Work left."""
from pathlib import Path

import pytest

from productforge.git_ops import set_aside_task_branch
from productforge.spec_feature_graph import PrepareCycleWorktreesInput
from productforge.spec_v2_activities import prepare_cycle_worktrees_activity
from test_spec_v2_workflows import CycleHarness, commit, direction, git, project, put, temporal_env  # noqa: F401

DIR = "기능/1-auth"
REQ = f"demo/spec/{DIR}/REQ-100-기본-요구.md"
TERMS = "demo/spec/용어.md"


async def prepare(repo, *, restart=True, approval="승인-2"):
    return (await prepare_cycle_worktrees_activity(PrepareCycleWorktreesInput(
        str(repo), str(repo), "demo", 1, git(repo, "rev-parse", "HEAD"), ["auth"],
        restart={"auth": DIR} if restart else {}, outline_approval=approval)))["worktrees"]["auth"]


async def left_by_an_earlier_work(tmp_path):
    repo = project(tmp_path, ["auth"])
    wt = Path((await prepare(repo))["worktree"])
    put(wt, REQ, (wt / REQ).read_text() + "\n먼저 쓴 내용\n")
    put(wt, f"demo/spec/{DIR}/기준/기준-1-01-순서.md", "새 기준\n")
    return repo, wt, commit(wt, "demo")


@pytest.mark.asyncio
@pytest.mark.parametrize("renamed", [False, True])
async def test_the_earlier_text_is_the_start_and_nothing_else_is_taken(tmp_path, renamed):
    repo, wt, _ = await left_by_an_earlier_work(tmp_path)
    put(wt, TERMS, (wt / TERMS).read_text() + "\n다른 폴더의 내용\n")
    tip, base = commit(wt, TERMS), git(repo, "rev-parse", "HEAD")
    if renamed:  # the attempt that set the branch aside was lost before it made the new one
        await set_aside_task_branch(repo, git(wt, "branch", "--show-current"), wt, base)
    row = await prepare(repo)
    assert row["started_from"] == tip[:12] and git(wt, "rev-parse", "HEAD^") == base
    assert git(wt, "rev-parse", f"HEAD:demo/spec/{DIR}") == git(repo, "rev-parse", f"{tip}:demo/spec/{DIR}")
    names = git(wt, "-c", "core.quotePath=false", "diff", "--name-only", base, "HEAD").splitlines()
    assert names and all(name.startswith(f"demo/spec/{DIR}/") for name in names)
    assert tip in git(wt, "log", "-1", "--format=%B") and git(wt, "status", "--porcelain") == ""
    assert git(repo, "rev-parse", f"{row['branch']}-kept-{tip[:12]}") == tip
    head, branches = row["head"], git(repo, "branch", "--list", "wt/*")
    again = await prepare(repo)  # a repeated activity neither makes another commit nor another kept branch
    assert (again["head"], again["started_from"]) == (head, tip[:12]) and git(repo, "branch", "--list", "wt/*") == branches


@pytest.mark.asyncio
async def test_a_text_removed_by_the_earlier_work_stays_removed(tmp_path):
    repo, wt, _ = await left_by_an_earlier_work(tmp_path)
    git(wt, "mv", REQ, REQ.replace("기본-요구", "새-이름"))
    git(wt, "commit", "-m", "rename")
    await prepare(repo)
    assert not (wt / REQ).exists() and (wt / REQ.replace("기본-요구", "새-이름")).is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["approval", "base", "no_writer"])
async def test_another_basis_starts_afresh(tmp_path, change):
    repo, wt, _ = await left_by_an_earlier_work(tmp_path)
    approval = "승인-2"
    if change == "approval":
        approval = "승인-3"
        direction(repo, approval, "outline_approve", "confirmed")
    elif change == "base":
        put(repo, REQ, (repo / REQ).read_text() + "\n소유자가 고친 내용\n")
        commit(repo, REQ)
    row = await prepare(repo, restart=change != "no_writer", approval=approval)
    assert "started_from" not in row and row["head"] == git(repo, "rev-parse", "HEAD") == git(wt, "rev-parse", "HEAD")


@pytest.mark.asyncio
async def test_a_new_answer_or_record_does_not_change_the_basis(tmp_path):
    repo, _, tip = await left_by_an_earlier_work(tmp_path)
    page = f"demo/spec/{DIR}/1-auth.md"
    put(repo, page, (repo / page).read_text().rstrip() + "\n\n## 지금 유효한 결정\n\n- 새 답\n")
    put(repo, "demo/메모.md", "기록\n")
    commit(repo, "demo")
    assert (await prepare(repo))["started_from"] == tip[:12]


@pytest.mark.asyncio(loop_scope="module")
async def test_the_next_work_tells_its_writer_and_reviews_as_usual(temporal_env, tmp_path):  # noqa: F811
    repo, _, tip = await left_by_an_earlier_work(tmp_path)
    harness = CycleHarness(temporal_env, repo, "cycle-restart")
    async with harness.worker():
        result = await harness.cycle(1)
    [params] = harness.child.inputs
    assert params.run_detail and params.started_from == tip[:12] and not params.review_baseline
    assert params.base_commit == result["base_commit"]  # the review diff covers the earlier text too
    assert result["merged"] == ["auth"] and "먼저 쓴 내용" in (repo / REQ).read_text()
