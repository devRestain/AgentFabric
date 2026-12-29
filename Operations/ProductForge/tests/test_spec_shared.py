"""Shared task Git boundary and retry, without a provider."""
from dataclasses import replace
from pathlib import Path

import pytest

from productforge import integration_plan, schemas, spec_shared
from productforge.hc_client import PaneOutputError
from productforge.spec_feature_graph import MergePassedFeaturesInput, PrepareCycleWorktreesInput, SharedRepairInput
from productforge.spec_v2_activities import merge_passed_features_activity, prepare_cycle_worktrees_activity
from test_spec_v2_workflows import commit, direction, git, project, put


def inputs(repo, path, *, affected=()):
    return SharedRepairInput(str(repo), "demo", 1, git(repo, "rev-parse", "HEAD"), "pf.demo.shared", "executor",
                             {"I-1-1": {"affected_features": list(affected), "changes": [{"path": path}]}}, {}, {})


def pane(monkeypatch, edit):
    calls = []

    async def fake(*, cwd, **_kwargs):
        calls.append(cwd)
        edit(cwd)
        output = {"summary": "공유 설명을 바로잡았습니다."}
        schemas.validate_node_result("shared_repair", output)
        return output

    monkeypatch.setattr(spec_shared, "run_interactive_node", fake)
    return calls


@pytest.mark.asyncio
async def test_shared_commit_survives_lost_response_and_merges_exact_candidate_first(tmp_path, monkeypatch):
    repo = project(tmp_path, ["auth"])
    path = "demo/spec/용어.md"
    params = inputs(repo, "spec/용어.md")
    calls = pane(monkeypatch, lambda cwd: put(cwd, path, (cwd / path).read_text() + "\n공유 내용 보완\n"))
    first = await spec_shared.run_shared_repair(params, root=tmp_path)
    # Lose the response after committing; retry and reconcile rather than launching or committing again.
    assert await spec_shared.run_shared_repair(params, root=tmp_path) == first
    candidate = first["commit"]
    assert len(calls) == 1 and git(repo, "rev-parse", candidate + "^") == params.base_commit
    assert git(repo, "rev-parse", "HEAD") == params.base_commit
    prepare = PrepareCycleWorktreesInput(str(repo), str(repo), "demo", 1, params.base_commit, ["auth"], candidate)
    prepared = await prepare_cycle_worktrees_activity(prepare)
    retried = await prepare_cycle_worktrees_activity(prepare)
    assert retried["worktrees"]["auth"]["head"] == candidate
    child = prepared["worktrees"]["auth"]
    wt = Path(child["worktree"])
    assert git(wt, "rev-parse", "HEAD") == candidate and git(repo, "rev-parse", "HEAD") == params.base_commit
    assert prepared["spec_inventory"]["spec/용어.md"]["blob"] == git(repo, "rev-parse", f"{candidate}:{path}")
    req = "demo/spec/features/1-auth/REQ-100-기본-요구.md"
    put(wt, req, (wt / req).read_text() + "\n기능 내용 보완\n")
    verified = commit(wt, req)
    # Advance the task branch: merge uses the pinned SHA, not the moving branch name.
    git(calls[0], "commit", "--allow-empty", "-m", "unreviewed")
    merge = MergePassedFeaturesInput(str(repo), "demo", 1, [{"feature": "auth", "branch": child["branch"],
        "verified_commit": verified}], base_commit=params.base_commit, shared_commit=candidate)
    result = await merge_passed_features_activity(merge)
    chain = git(repo, "rev-list", "--first-parent", "--reverse", "--parents", f"{params.base_commit}..HEAD").splitlines()
    assert [line.split()[2] for line in chain] == [candidate, verified]
    assert await merge_passed_features_activity(merge) == result
    assert result["merged"] == ["auth"] and result["commit"] == git(repo, "rev-parse", "HEAD")
    assert result["stale_passes"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fresh", [False, True])
async def test_merge_invalidates_a_pass_if_shared_terms_change_its_basis(tmp_path, monkeypatch, fresh):
    from productforge import spec_graph, spec_graph_inputs, spec_scope

    repo = project(tmp_path, ["auth"])
    path = "demo/spec/용어.md"
    params = inputs(repo, "spec/용어.md")
    files, adrs = spec_graph_inputs.committed(repo, "demo", params.base_commit)
    graph = spec_graph_inputs.inputs(files, adrs, "demo").build()
    basis = spec_scope.basis_digest(feature_basis=spec_graph.feature_basis(graph, "auth"),
                                    decisions={}, source_commit="", evidence=[])
    pane(monkeypatch, lambda cwd: put(cwd, path, (cwd / path).read_text().replace("| 기능 |", "| 기능 |", 1)
                                    .replace("| 기능 |", "| 기능 | 새 뜻 ", 1)))
    candidate = (await spec_shared.run_shared_repair(params, root=tmp_path))["commit"]
    row, prior = [], {"auth": basis}
    if fresh:  # Written and reviewed in this Cycle, still with the words at its base.
        prepared = await prepare_cycle_worktrees_activity(PrepareCycleWorktreesInput(
            str(repo), str(repo), "demo", 1, params.base_commit, ["auth"], candidate))
        child = prepared["worktrees"]["auth"]
        req = "demo/spec/features/1-auth/REQ-100-기본-요구.md"
        put(Path(child["worktree"]), req, (Path(child["worktree"]) / req).read_text() + "\n기능 내용 보완\n")
        row, prior = [{"feature": "auth", "branch": child["branch"], "verified_commit": commit(Path(child["worktree"]), req)}], {}
    result = await merge_passed_features_activity(MergePassedFeaturesInput(
        str(repo), "demo", 1, row, base_commit=params.base_commit, shared_commit=candidate, prior_bases=prior,
    ))
    assert result["stale_passes"] == ["auth"]


@pytest.mark.asyncio
async def test_merge_refuses_moved_parent_before_integrating_shared_commit(tmp_path, monkeypatch):
    repo = project(tmp_path, ["auth"])
    path = "demo/spec/용어.md"
    params = inputs(repo, "spec/용어.md")
    pane(monkeypatch, lambda cwd: put(cwd, path, (cwd / path).read_text() + "\n공유 내용 보완\n"))
    candidate = (await spec_shared.run_shared_repair(params, root=tmp_path))["commit"]
    git(repo, "commit", "--allow-empty", "-m", "different parent")
    moved = git(repo, "rev-parse", "HEAD")
    with pytest.raises(ValueError, match="head changed"):
        await prepare_cycle_worktrees_activity(PrepareCycleWorktreesInput(
            str(repo), str(repo), "demo", 1, params.base_commit, ["auth"], candidate,
        ))
    with pytest.raises(ValueError, match="integration parent moved"):
        await merge_passed_features_activity(MergePassedFeaturesInput(
            str(repo), "demo", 1, base_commit=params.base_commit, shared_commit=candidate,
        ))
    assert git(repo, "rev-parse", "HEAD") == moved


@pytest.mark.asyncio
async def test_shared_repair_edits_terms_and_refuses_outline_or_disallowed_paths(tmp_path, monkeypatch):
    repo = project(tmp_path, ["auth"])
    path = "demo/spec/용어.md"
    params = inputs(repo, "spec/용어.md", affected=["auth"])
    pane(monkeypatch, lambda cwd: put(cwd, path, (cwd / path).read_text(encoding="utf-8") + "\n- 인증: 신원 확인.\n"))
    result = await spec_shared.run_shared_repair(params, root=tmp_path)
    assert "신원 확인" in git(repo, "show", f"{result['commit']}:{path}")
    assert git(repo, "rev-parse", "HEAD") == params.base_commit

    # Outline.md cannot be edited via shared repair.
    with pytest.raises(ValueError, match="허용되지 않는 경로"):
        await spec_shared.run_shared_repair(inputs(repo, "spec/Outline.md"), root=tmp_path)


@pytest.mark.asyncio
async def test_shared_draft_cannot_introduce_new_outline_failures(tmp_path, monkeypatch):
    repo = project(tmp_path, ["auth"])
    params = inputs(repo, "spec/용어.md")
    path = "demo/spec/용어.md"
    pane(monkeypatch, lambda cwd: put(cwd, path, (cwd / path).read_text().replace("## 헷갈리기", "## 기타")))
    with pytest.raises(ValueError, match="헷갈리기 쉬운 말"):
        await spec_shared.run_shared_repair(params, root=tmp_path)


@pytest.mark.asyncio
async def test_failed_shared_draft_does_not_block_the_next_work(tmp_path, monkeypatch):
    repo = project(tmp_path, ["auth"])
    path = "demo/spec/용어.md"

    async def refused(*, cwd, **_kwargs):
        put(cwd, "demo/spec/Outline.md", "# 잘못 고친 페이지\n")
        raise PaneOutputError("shared_repair", "pane", "지정되지 않은 파일을 바꿨습니다")

    monkeypatch.setattr(spec_shared, "run_interactive_node", refused)
    assert "errors" in await spec_shared.run_shared_repair(inputs(repo, "spec/용어.md"), root=tmp_path)
    direction(repo, "D-3", "adjust", "queued")  # The owner's new direction moves the base of the same cycle number.
    pane(monkeypatch, lambda cwd: put(cwd, path, (cwd / path).read_text() + "\n공유 내용 보완\n"))
    params = replace(inputs(repo, "spec/용어.md"), workflow_id="pf.demo.next")
    result = await spec_shared.run_shared_repair(params, root=tmp_path)
    assert git(repo, "rev-parse", result["commit"] + "^") == params.base_commit


def test_direction_split_retains_only_owned_edits_and_waits_for_shared_answers():
    changes = [{"path": "spec/용어.md", "feature": ""}, {"path": "spec/features/1-auth/1-auth.md", "feature": "auth"}]
    direction = {"outline": False, "status": "partial", "changes": changes, "affected_features": ["auth"],
                 "needs_owner": True, "question_id": "Q-1"}
    original = {"I-1-1": direction}
    assert integration_plan.split_directions(original) == ({}, {})
    shared, features = integration_plan.split_directions(original, answered_questions=["Q-1"])
    assert shared["I-1-1"]["changes"] == changes[:1] and shared["I-1-1"]["affected_features"] == ["auth"]
    assert features["I-1-1"]["changes"] == changes[1:] and direction["changes"] == changes
