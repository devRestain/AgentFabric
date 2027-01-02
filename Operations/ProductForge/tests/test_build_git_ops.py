"""Git helpers and task effects on isolated build checkouts."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from productforge.build_activities import _requirement_context, run_integrate, run_worker_task
from productforge import branch_locks, config
from productforge.config import results_dir, run_dir
from productforge import executors
from productforge import git_ops
from productforge.git_ops import (
    abort_merge, diff_between, ensure_task_worktree, find_scope_violations,
    has_merge_in_progress, head_commit, is_worktree_clean, merge_task_branch,
    prepare_task_dependencies, resolve_reachable_commit_sha, unmerged_files, verify_task_branch,
)
from productforge.hc_client import ProviderLimitError, make_pane_name
from productforge.models import RunWorkerTaskInput
from productforge.schemas import resolve_schema_name, schema_json, validate_node_result, eval_target_criteria
from spec_tree import DEMO_TERMS


def _assert_requirement_prompt(root, workflow_id, node, sections, long):
    prompt = (run_dir(workflow_id, root=root) / f"prompts/{node}_r1.md").read_text()
    assert "normative spec at `Specs@" + "a" * 40 + "`" in prompt
    assert "do not look for other spec copies" in prompt
    assert "UNRELATED REQUIREMENT" not in prompt
    selected = "\n".join(sections.values())
    if long:
        path = run_dir(workflow_id, root=root) / f"requirements/{node}_s1.md"
        assert str(path) in prompt
        assert path.read_text() == selected
        assert selected not in prompt
        assert len(prompt) < 20_000
    else:
        assert selected in prompt
        assert not (run_dir(workflow_id, root=root) / "requirements").exists()

def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()

def _init_target_repo(tmp_path: Path, integration_branch: str = "pf/demo") -> tuple[Path, Path, str]:
    repo = tmp_path / "target-repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test Author")
    _git(repo, "config", "user.email", "test@example.invalid")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "README.md").write_text("# Target\n", encoding="utf-8")
    _git(repo, "add", "--", "src/app.py", "README.md")
    _git(repo, "commit", "-m", "initial commit")

    int_wt = tmp_path / "worktrees" / integration_branch
    int_wt.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", "-b", integration_branch, str(int_wt), "main")
    base_sha = _git(int_wt, "rev-parse", "HEAD")
    return repo, int_wt, base_sha

def test_find_scope_violations_directory_and_exact_file_matching() -> None:
    scope = ["src/x/", "tests/test_x.py"]
    changed = [
        "src/x/a.py",
        "src/x/sub/b.py",
        "tests/test_x.py",
        "src/xyz/sneaky.py",
        "tests/test_x.py.bak",
        "README.md",
    ]
    assert find_scope_violations(changed, scope) == [
        "README.md",
        "src/xyz/sneaky.py",
        "tests/test_x.py.bak",
    ]

@pytest.mark.asyncio
async def test_verify_task_branch_commits_and_scope_violations(tmp_path: Path) -> None:
    repo, _, base_sha = _init_target_repo(tmp_path)
    branch = "wt/pf/demo/t1"
    task_wt = tmp_path / "worktrees" / branch
    await ensure_task_worktree(repo, branch, task_wt, base_sha)

    (task_wt / "src" / "in_scope.py").write_text("A = 1\n", encoding="utf-8")
    (task_wt / "README.md").write_text("# Modified out of scope\n", encoding="utf-8")
    _git(task_wt, "add", "--", "src/in_scope.py", "README.md")
    _git(task_wt, "commit", "-m", "feat: implement T1")
    real_sha = await head_commit(task_wt)

    check = await verify_task_branch(
        task_wt,
        base_commit=base_sha,
        claimed_commits=[real_sha[:10], "deadbeef", base_sha],
        scope=["src/"],
    )
    assert check["branch_head"] == real_sha
    assert check["verified_commits"] == [real_sha]
    assert check["missing_commits"] == ["deadbeef", base_sha]
    assert check["changed_paths"] == ["README.md", "src/in_scope.py"]
    assert check["scope_violations"] == ["README.md"]

@pytest.mark.asyncio
async def test_merge_task_branch_clean_idempotent_conflict_and_abort(tmp_path: Path) -> None:
    repo, int_wt, base_sha = _init_target_repo(tmp_path)
    wt_root = tmp_path / "worktrees"

    # Branch T1 edits src/app.py cleanly.
    b1 = "wt/pf/demo/t1"
    wt1 = wt_root / b1
    await ensure_task_worktree(repo, b1, wt1, base_sha)
    (wt1 / "src" / "app.py").write_text("VALUE = 10\n", encoding="utf-8")
    _git(wt1, "add", "--", "src/app.py")
    _git(wt1, "commit", "-m", "T1 sets VALUE=10")

    # Branch T2 also edits src/app.py from base_sha -> conflict!
    b2 = "wt/pf/demo/t2"
    wt2 = wt_root / b2
    await ensure_task_worktree(repo, b2, wt2, base_sha)
    (wt2 / "src" / "app.py").write_text("VALUE = 20\n", encoding="utf-8")
    _git(wt2, "add", "--", "src/app.py")
    _git(wt2, "commit", "-m", "T2 sets VALUE=20")

    # 1. Clean --no-ff merge of T1.
    m1 = await merge_task_branch(int_wt, b1, message="build(demo): merge T1 (segment 1)")
    assert m1["merged"] is True
    assert m1["already_merged"] is False
    assert m1["conflicted"] is False
    # Verify --no-ff created a 2-parent merge commit.
    parents = _git(int_wt, "rev-list", "--parents", "-n", "1", "HEAD").split()
    assert len(parents) == 3

    # 2. Idempotent retry of T1 sees already_merged=True.
    m1_again = await merge_task_branch(int_wt, b1, message="build(demo): merge T1 (segment 1)")
    assert m1_again["merged"] is True
    assert m1_again["already_merged"] is True

    # 3. Merging T2 conflicts and leaves merge in progress.
    m2 = await merge_task_branch(int_wt, b2, message="build(demo): merge T2 (segment 1)")
    assert m2["merged"] is False
    assert m2["conflicted"] is True
    assert m2["resumed"] is False
    assert m2["conflicted_files"] == ["src/app.py"]
    assert await has_merge_in_progress(int_wt) is True
    assert await unmerged_files(int_wt) == ["src/app.py"]

    # 4. Retrying merge_task_branch while T2's merge is in progress:
    #    T1 (already merged) skips cleanly, and T2 reports resumed=True.
    m1_during_t2_conflict = await merge_task_branch(int_wt, b1, message="build(demo): merge T1 (segment 1)")
    assert m1_during_t2_conflict["merged"] is True
    assert m1_during_t2_conflict["already_merged"] is True
    m2_resume = await merge_task_branch(int_wt, b2, message="build(demo): merge T2 (segment 1)")
    assert m2_resume["conflicted"] is True
    assert m2_resume["resumed"] is True

    # 5. Aborting merge restores clean integration worktree.
    assert await abort_merge(int_wt) is True
    assert await has_merge_in_progress(int_wt) is False
    assert await is_worktree_clean(int_wt) is True
    assert await abort_merge(int_wt) is False

    # 6. diff_between shows T1 changes cleanly.
    diff_text = await diff_between(int_wt, base_sha, "HEAD")
    assert "VALUE = 10" in diff_text

def test_build_node_schemas_and_korean_summary_enforcement() -> None:
    assert resolve_schema_name("worker-T1") == "worker"
    assert resolve_schema_name("task_review-T2") == "build_review"
    assert resolve_schema_name("integrate-T1") == "integrate"
    assert resolve_schema_name("eval_review") == "eval_review"

    for name in ("worker", "integrate", "build_review", "eval_review"):
        parsed = json.loads(schema_json(name))
        assert parsed["type"] == "object"

    # Valid worker result.
    valid_worker = {
        "summary": "핵심 모듈을 구현하고 점검을 통과했습니다.",
        "commits": ["a1b2c3d"],
        "checks": [{"command": "pytest", "exit_code": 0}],
        "needs_spec": False,
        "questions": [],
    }
    assert validate_node_result("worker-T1", valid_worker)["commits"] == ["a1b2c3d"]

    # Worker without commits when needs_spec=False rejected.
    with pytest.raises(ValueError, match="at least one commit SHA"):
        validate_node_result("worker-T1", {**valid_worker, "commits": []})

    # Worker with needs_spec=True allows empty commits but requires >=1 question.
    valid_worker_ns = {
        "summary": "명세 모호함으로 구현을 중단했습니다.",
        "commits": [],
        "checks": [],
        "needs_spec": True,
        "questions": [
            {"requirement": "REQ-1", "text": "Clarify behavior", "blocking": True, "raised_by": "build_implement"}
        ],
    }
    assert validate_node_result("worker-T1", valid_worker_ns)["needs_spec"] is True
    with pytest.raises(ValueError, match="at least one blocking question"):
        validate_node_result("worker-T1", {**valid_worker_ns, "questions": []})

    # Valid build_review and eval_review.
    assert validate_node_result(
        "task_review-T1",
        {
            "summary": "요구사항과 범위를 모두 충족했습니다.",
            "verdict": "pass",
            "findings": [],
            "needs_spec": False,
            "questions": [],
        },
    )["verdict"] == "pass"

    assert validate_node_result(
        "eval_review",
        {
            "summary": "보류 기준을 증빙으로 확인해 충족 판정했습니다.",
            "findings": [], "judgments": [{"ac": "AC-1-2", "status": "met", "reason": "Observed clean output."}],
        },
    )["judgments"][0]["status"] == "met"

    token = eval_target_criteria.set({"AC-1-1": False})
    try:
        with pytest.raises(ValueError, match="judge exactly"):
            validate_node_result("eval_review", {"summary": "판정 누락입니다.", "judgments": [], "findings": []})
        judgment = {"ac": "AC-1-1", "status": "not_run", "reason": "No evidence"}
        payload = {"summary": "증빙이 없습니다.", "judgments": [judgment], "findings": []}
        assert validate_node_result("eval_review", payload)["judgments"] == [judgment]
        with pytest.raises(ValueError, match="duplicate criterion judgment"):
            validate_node_result("eval_review", {**payload, "judgments": [judgment, judgment]})
    finally:
        eval_target_criteria.reset(token)

    # Korean summary enforced across all build schemas.
    for node, payload in (
        ("worker-T1", {**valid_worker, "summary": "Implemented module cleanly."}),
        (
            "integrate",
            {
                "summary": "Resolved conflict.",
                "resolved": True,
                "commit": "abcdef1",
                "unresolved_files": [],
                "needs_spec": False,
                "questions": [],
            },
        ),
        (
            "task_review-T1",
            {
                "summary": "Looks good.",
                "verdict": "pass",
                "findings": [],
                "needs_spec": False,
                "questions": [],
            },
        ),
        (
            "eval_review",
            {
                "summary": "All criteria met.",
                "findings": [], "judgments": [{"ac": "AC-1-1", "status": "met", "reason": "ok"}],
            },
        ),
    ):
        with pytest.raises(ValueError, match="Korean"):
            validate_node_result(node, payload)

@pytest.mark.asyncio
@pytest.mark.parametrize("long", [False, True])
async def test_run_worker_task_scope_violation_and_worker_loss_reconcile(
    tmp_path: Path, fake_hc_cls: type[Any], long: bool
) -> None:
    repo, int_wt, base_sha = _init_target_repo(tmp_path)
    root = tmp_path / "state-root"
    wf_id = "pf-demo-build-s1"
    target = {
        "kind": "external",
        "repo": str(repo),
        "integration_worktree": str(int_wt),
        "integration_branch": "pf/demo",
        "task_branch_prefix": "wt/pf/demo/",
        "worktree_root": str(tmp_path / "worktrees"),
    }
    task = {
        "id": "T1",
        "goal": "Implement module",
        "req": ["REQ-1"],
        "ac": ["AC-1-1"],
        "scope": ["src/"],
        "executor": "build_implement",
        "depends_on": [],
        "check": "true",
    }
    params = RunWorkerTaskInput(
        workflow_id=wf_id,
        project="demo",
        segment=1,
        task=task,
        criteria=[{"id": "AC-1-1", "req": "REQ-1", "text": "Works", "verify": "`$ true`", "command": "true", "expected": "exit 0"}],
        spec_sha="a" * 40,
        requirement_sections={"REQ-1": "## REQ-1: Core\n" + "Exact whitespace. " * (4000 if long else 1)},
        target=target,
        base_commit=base_sha,
    )
    res_path = results_dir(wf_id, root=root) / "worker-T1_r1.json"
    task_wt = tmp_path / "worktrees" / "wt/pf/demo/t1"

    def on_send(hc_inst: Any, pane: str, text: str) -> None:
        (task_wt / "src" / "app.py").write_text("VALUE = 99\n", encoding="utf-8")
        (task_wt / "README.md").write_text("# Touched outside scope\n", encoding="utf-8")
        _git(task_wt, "add", "--", "src/app.py", "README.md")
        _git(task_wt, "commit", "-m", "feat(demo): implement T1")
        sha = _git(task_wt, "rev-parse", "HEAD")
        res_path.parent.mkdir(parents=True, exist_ok=True)
        res_path.write_text(
            json.dumps(
                {
                    "summary": "핵심 기능을 구현하고 커밋했습니다.",
                    "commits": [sha],
                    "checks": [{"command": "true", "exit_code": 0}],
                    "needs_spec": False,
                    "questions": [],
                }
            ),
            encoding="utf-8",
        )

    hc1 = fake_hc_cls(boot_status={"app": "pi", "state": "idle"}, on_send=on_send)
    first = await run_worker_task(params, terms=DEMO_TERMS, hc=hc1, root=root)
    _assert_requirement_prompt(root, wf_id, "worker-T1", params.requirement_sections, long)
    assert first["start_commit"] == base_sha
    assert len(hc1.launched) == 1
    assert hc1.launched[0][2] == list(executors.resolve("build_implement", terms=DEMO_TERMS).argv)
    assert first["commit_violations"] == []
    assert first["scope_violations"] == ["README.md"]  # recorded, not fatal!
    assert first["changed_paths"] == ["README.md", "src/app.py"]

    # Simulate worker loss after result file was written, with an orphan live pane still present:
    # reconcile must adopt the existing valid result without relaunching!
    pane_name = make_pane_name(wf_id, "worker-T1", 1)
    hc2 = fake_hc_cls(
        initial_pane={
            "name": pane_name,
            "address": "t808",
            "state": "live",
            "status": {"app": "pi", "state": "idle"},
            "turn": 1,
        }
    )
    reconciled = await run_worker_task(params, terms=DEMO_TERMS, hc=hc2, root=root)
    assert hc2.launched == []
    assert hc2.sent == []
    assert hc2.killed == [pane_name]
    assert hc2.removed == [pane_name]
    assert reconciled["commits"] == first["commits"]
    assert reconciled["scope_violations"] == ["README.md"]

@pytest.mark.asyncio
async def test_dependency_preparation_reconciles_partial_and_completed_merges(
    tmp_path: Path,
) -> None:
    repo, _, base = _init_target_repo(tmp_path)
    branches = ["wt/pf/demo/t1", "wt/pf/demo/t2"]
    for idx, branch in enumerate(branches):
        wt = tmp_path / "worktrees" / branch
        await ensure_task_worktree(repo, branch, wt, base)
        (wt / f"part{idx}.py").write_text(f"PART = {idx}\n")
        _git(wt, "add", "--", f"part{idx}.py")
        _git(wt, "commit", "-m", f"dependency {idx}")
    wt = tmp_path / "worktrees/wt/pf/demo/t3"
    await ensure_task_worktree(repo, "wt/pf/demo/t3", wt, base)
    # Crash after only the first merge: the next attempt must finish preparation.
    _git(wt, "merge", "--no-ff", "--no-edit", branches[0])
    partial = await head_commit(wt)
    prepared = await prepare_task_dependencies(wt, base, branches)
    start = prepared["start_commit"]
    assert prepared["ok"] is True
    assert start != partial
    assert _git(wt, "rev-list", "--first-parent", "--count", f"{base}..HEAD") == "2"
    assert await prepare_task_dependencies(wt, base, branches) == prepared
    assert await head_commit(wt) == start
    assert (wt / "part0.py").exists() and (wt / "part1.py").exists()

@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["resolve", "short_sha", "recover", "out_of_scope", "extra_commit", "extra_commit_dirty",
                                  "dirty", "lost_lock", "diverged", "unrelated_head", "wrong_checkout", "cas_race",
                                  "unresolved", "needs_spec", "bad_output", "limit", "spec_dirty", "limit_dirty",
                                  "wrong_head", "unreviewed"])
async def test_integration_uses_only_exact_reviewed_heads_and_conflict_paths(tmp_path, fake_hc_cls, mode, monkeypatch):
    repo, integration, base = _init_target_repo(tmp_path)
    root = tmp_path / "state"
    for directory in ("config", "souls", "worker-skills"):
        shutil.copytree(config.operation_root() / directory, root / "Operations/ProductForge" / directory)
    target = {"repo": str(repo), "integration_worktree": str(integration), "integration_branch": "pf/demo"}
    owner = {"work_id": "pf.demo.work", "work_spec_revision": 1, "fence": "pf.fence.original"}
    assert branch_locks.change(target, owner, root=root) is None
    approved = []
    for index in range(2):
        branch = f"wt/pf/demo/task{index}"
        checkout = tmp_path / "worktrees" / branch
        await ensure_task_worktree(repo, branch, checkout, base)
        (checkout / "src/app.py").write_text(f"VALUE = {index + 2}\n")
        if index == 1:
            (checkout / "automatic.txt").write_text("Cleanly merged file\n")
            _git(checkout, "add", "--", "automatic.txt")
        _git(checkout, "add", "--", "src/app.py")
        _git(checkout, "commit", "-qm", "Task change")
        head = await head_commit(checkout)
        approved.append({"implementation": {"task_id": f"task{index}", "branch": branch, "branch_head": head,
                                              "changed_paths": ["src/app.py"], "failed": False,
                                              "scope_violations": [], "commit_violations": []},
                         "review": {"verdict": "pass", "reviewed_head": head, "needs_spec": False},
                         "criterion_ids": [f"ac-1-{index + 1}"]})
    attempts = approved if mode not in ("unreviewed", "wrong_head") else approved[:1]
    if mode == "unreviewed":
        attempts[0]["review"]["verdict"] = "fail"
    if mode == "wrong_head":
        _git(repo, "update-ref", f"refs/heads/{attempts[0]['implementation']['branch']}", base)

    observed = recorded = None
    outside_edit = integration / "README.md"
    retry_modes = ("recover", "unrelated_head", "wrong_checkout")
    pending_failures = ("unresolved", "needs_spec", "bad_output", "limit", "spec_dirty", "limit_dirty")
    summary = "충돌 처리를 확인했습니다."
    question = {"requirement": "REQ-1", "blocking": True, "text": "Which behavior should be kept?"}
    marker = "integrator's unstaged edit\n"

    def answer(hc, *_):
        nonlocal observed, recorded
        resolve = mode not in pending_failures or (mode == "limit" and len(hc.launched) == 2)
        if resolve:
            (integration / "src/app.py").write_text("VALUE = 5\n")
            _git(integration, "add", "--", "src/app.py")
            if mode in ("out_of_scope", "lost_lock", "cas_race"):
                outside_edit.write_text("Unreviewed change\n")
                _git(integration, "add", "--", "README.md")
            _git(integration, "commit", "--no-edit")
            recorded = _git(integration, "rev-parse", "HEAD")
        else:
            (integration / "src/app.py").write_text(marker)
            if mode in ("spec_dirty", "limit_dirty"):
                outside_edit.write_text("Outside uncommitted edit\n")
        path = config.results_dir("pf.demo.conflict", root) / "integrate_r2.json"
        needs_spec = mode in ("needs_spec", "spec_dirty")
        report = dict(summary=summary, resolved=resolve, commit=recorded[:7] if mode == "short_sha" else recorded,
                      unresolved_files=[] if resolve else ["src/app.py"], needs_spec=needs_spec,
                      questions=[question] if needs_spec else [])
        if mode in ("limit", "limit_dirty") and not resolve:
            report = {"error": {"type": "rate_limit_error"}}
        elif mode == "bad_output":
            report = {"unexpected": True}
        path.write_text(json.dumps(report))
        if mode in ("extra_commit", "extra_commit_dirty", "unrelated_head"):
            _git(integration, "commit", "--allow-empty", "-m", "Outside the recorded merge")
        if mode in ("extra_commit_dirty", "dirty", "unrelated_head"):
            outside_edit.write_text("Outside uncommitted edit\n")
        if mode == "lost_lock":
            branch_locks.change(target, owner, root=root, release=True)
        if mode == "diverged":
            tree = _git(integration, "rev-parse", "HEAD^{tree}")
            unrelated = _git(integration, "commit-tree", tree, "-m", "Unrelated root")
            _git(integration, "update-ref", "HEAD", unrelated)
        if mode == "wrong_checkout":
            _git(integration, "switch", "--detach")
        observed = _git(integration, "rev-parse", "HEAD")

    hc = fake_hc_cls(boot_status={"state": "idle", "app": "pi"}, on_send=answer)
    criteria = {f"ac-1-{i}": dict(id=f"AC-1-{i}", text=f"Behavior {i}.", verify=f"Inspect case {i}.") for i in range(1, 4)}
    kwargs = dict(workflow_id="pf.demo.conflict", project="demo", segment=1, target=target, base_commit=base,
                  approved=attempts, criteria=criteria, criterion_ids=[],
                  executor_ref="pi:gpt-6.2-sol:high", directive="Resolve only the conflict.",
                  role_bindings={"build_integrate": ["pi:gpt-6.2-sol:high"]}, lock_owner=owner, hc=hc)
    directory = config.run_dir(kwargs["workflow_id"], root)
    if mode in retry_modes:
        send = hc.send

        async def lose_response(*args, **kwargs):
            await send(*args, **kwargs)  # own merge and result survive the Activity failure
            raise RuntimeError("Lost integrator response")

        hc.send = lose_response
        with pytest.raises(RuntimeError, match="Lost integrator response"):
            await run_integrate(**kwargs, terms=DEMO_TERMS, root=root)
    if mode == "cas_race":
        git = branch_locks._git

        def concurrent_commit(repo, *args, **options):
            nonlocal observed
            if args[:2] == ("update-ref", "refs/heads/pf/demo"):
                outside_edit.write_text("Concurrent commit\n")
                _git(integration, "commit", "-qm", "Outside commit before CAS", "--", "README.md")
                observed = _git(integration, "rev-parse", "HEAD")
            return git(repo, *args, **options)

        monkeypatch.setattr(branch_locks, "_git", concurrent_commit)
        with pytest.raises(branch_locks.RollbackRefused, match="git update-ref failed"):
            await run_integrate(**kwargs, terms=DEMO_TERMS, root=root)
        assert await head_commit(integration) == observed != recorded
        assert outside_edit.read_text() == "Concurrent commit\n"
        refusal, = (directory / "merge-2.rollback-failed").glob("*.json")
        assert json.loads(refusal.read_bytes())["observed_head"] == observed
        backup = json.loads((directory / "merge-2.rollback.json").read_bytes())
        assert _git(integration, "rev-parse", backup["backup_ref"]) == recorded
    elif mode in pending_failures:
        if mode in ("limit", "limit_dirty"):
            with pytest.raises(ProviderLimitError, match="usage limit"):
                await run_integrate(**kwargs, terms=DEMO_TERMS, root=root)
        else:
            result = await run_integrate(**kwargs, terms=DEMO_TERMS, root=root)
            assert not result["integrate_ok"] and result["integration_head"] == observed
            if mode == "bad_output":
                assert "failed schema validation" in result["summary"]
            else:
                assert result["summary"] == summary
            assert result["questions"] == ([dict(question, raised_by="build_integrate")]
                                           if mode in ("needs_spec", "spec_dirty") else [])
            assert await run_integrate(**kwargs, terms=DEMO_TERMS, root=root) == result
        assert await head_commit(integration) == observed and len(hc.launched) == 1
        if mode.endswith("_dirty"):
            assert await has_merge_in_progress(integration)
            assert (integration / "src/app.py").read_text() == marker
            assert outside_edit.read_text() == "Outside uncommitted edit\n"
            saved = json.loads((directory / "merge-2.abort-failed.json").read_bytes())
            assert "outside the merge paths" in saved["reason"]
            if mode == "limit_dirty":
                with pytest.raises(ProviderLimitError, match="usage limit"):
                    await run_integrate(**kwargs, terms=DEMO_TERMS, root=root)
                assert len(hc.launched) == 1
            else:
                assert result["cleanup_blocked"]
            branch_locks.change(target, owner, release=True, root=root)
            next_owner = {**owner, "work_id": "pf.demo.next"}
            contender = {"holder": owner, "kind": "lock"}
            assert branch_locks.change(target, next_owner, root=root) == contender
            assert branch_locks.change(target, next_owner, root=root, stale={"contender": contender}) == contender
            lock_dir = config.work_root(root) / "branch-locks"
            blocker, = (lock_dir / "cleanup-blocked").glob("*/*/*.json")
            assert json.loads(blocker.read_bytes()) == saved
            reclaim, = (lock_dir / "reclaim-blocked").glob("*/*.json")
            assert "merge in progress" in json.loads(reclaim.read_bytes())["reason"]
        else:
            assert not await has_merge_in_progress(integration) and await is_worktree_clean(integration)
            assert (integration / "src/app.py").read_text() == "VALUE = 2\n"
            assert not (integration / "automatic.txt").exists()
            snapshots = directory / "merge-2.abort"
            manifest, = snapshots.glob("*.json")
            saved = json.loads(manifest.read_bytes())
            assert saved["pre_merge"] == observed and set(saved["files"]) == {"src/app.py", "automatic.txt"}
            assert (snapshots / "blobs" / saved["files"]["src/app.py"]["blob"]).read_text() == marker
            assert (snapshots / "blobs" / saved["index"]["src/app.py"]["2"]["blob"]).read_text() == "VALUE = 2\n"
            assert (snapshots / "blobs" / saved["index"]["automatic.txt"]["0"]["blob"]).read_text() == "Cleanly merged file\n"
            if mode == "limit":
                assert (await run_integrate(**kwargs, terms=DEMO_TERMS, root=root))["integrate_ok"]
                assert len(hc.launched) == 2
    elif mode in ("resolve", "short_sha", "recover"):
        result = await run_integrate(**kwargs, terms=DEMO_TERMS, root=root)
        assert result["integrate_ok"] and result["integration_head"] == recorded
        assert json.loads((directory / "merge-2.output.json").read_bytes())["commit"] == recorded
        assert hc.prepared[0].role == "build_integrate"
        prompt = (directory / "prompts/integrate_r2.md").read_text()
        assert all(text in prompt for text in ("Behavior 1.", "Inspect case 1.", "Behavior 2.", "Inspect case 2."))
        assert "Behavior 3." not in prompt
        assert (integration / "src/app.py").read_text() == "VALUE = 5\n"
        assert await run_integrate(**kwargs, terms=DEMO_TERMS, root=root) == result
        assert len(hc.launched) == 1
    elif mode == "out_of_scope":
        result = await run_integrate(**kwargs, terms=DEMO_TERMS, root=root)
        assert not result["integrate_ok"] and "outside the recorded conflict set" in result["summary"]
        assert result["integration_head"] == result["merged_tasks"][0]["commit"] == await head_commit(integration)
        backup = json.loads((directory / "merge-2.rollback.json").read_bytes())
        assert backup == {"backup_ref": f"refs/productforge/rollback/{owner['work_id']}/1", "discarded_head": recorded,
                          "owner": owner, "pre_merge": result["integration_head"]}
        assert _git(integration, "rev-parse", backup["backup_ref"]) == recorded
        assert (integration / "src/app.py").read_text() == "VALUE = 2\n"
        assert await is_worktree_clean(integration)
        assert await run_integrate(**kwargs, terms=DEMO_TERMS, root=root) == result
        assert len(hc.launched) == 1
    elif mode not in ("unreviewed", "wrong_head"):
        expected = {
            "extra_commit": "not exactly the recorded merge output", "extra_commit_dirty": "uncommitted changes",
            "dirty": "uncommitted changes",
            "lost_lock": "no longer holds", "diverged": "not exactly the recorded merge output",
            "unrelated_head": "head moved outside the recorded merge intent",
            "wrong_checkout": "checkout no longer matches the recorded merge intent",
        }[mode]
        for _ in range(2):
            with pytest.raises(branch_locks.RollbackRefused, match=expected):
                await run_integrate(**kwargs, terms=DEMO_TERMS, root=root)
        assert await head_commit(integration) == observed
        assert not _git(integration, "for-each-ref", f"refs/productforge/rollback/{owner['work_id']}")
        if mode in ("extra_commit_dirty", "dirty", "unrelated_head"):
            assert outside_edit.read_text() == "Outside uncommitted edit\n"
        record, = (directory / "merge-2.rollback-failed").glob("*.json")
        data = json.loads(record.read_bytes())
        assert data["owner"] == owner and data["observed_head"] == observed and expected in data["reason"]
    else:
        with pytest.raises((RuntimeError, ValueError), match="review"):
            await run_integrate(**kwargs, terms=DEMO_TERMS, root=root)
        assert not hc.launched and await head_commit(integration) == base


@pytest.mark.asyncio
@pytest.mark.parametrize("mismatch,reason", [
    ("lock", "no longer holds"), ("branch", "admitted branch"),
    ("head", "pre-merge commit"), ("merge_head", "reviewed commit"),
    ("abort", "Cannot merge"),
])
async def test_abort_refuses_unsafe_merge_without_changing_checkout(tmp_path, mismatch, reason):
    repo, checkout, base = _init_target_repo(tmp_path)
    target = {"repo": str(repo), "integration_worktree": str(checkout), "integration_branch": "pf/demo"}
    owner = {"work_id": "pf.demo.work", "work_spec_revision": 1, "fence": "pf.fence.original"}
    if mismatch != "lock":
        assert branch_locks.change(target, owner, root=tmp_path) is None
    branch = "wt/pf/demo/task"
    task = tmp_path / "worktrees" / branch
    await ensure_task_worktree(repo, branch, task, base)
    for path, value in ((checkout, 2), (task, 3)):
        (path / "src/app.py").write_text(f"VALUE = {value}\n")
        _git(path, "commit", "-qm", "Change value", "--", "src/app.py")
    before, reviewed = await head_commit(checkout), await head_commit(task)
    merge = await merge_task_branch(checkout, branch, expected_head=reviewed, message="Conflict probe")
    assert merge["conflicted"]
    merge_path = Path(_git(checkout, "rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD"))
    file = checkout / "src/app.py"
    if mismatch == "branch":
        _git(checkout, "update-ref", "--no-deref", "HEAD", before)
    elif mismatch == "head":
        _git(checkout, "update-ref", "HEAD", base, before)
    elif mismatch == "merge_head":
        merge_path.write_text(base + "\n")
    elif mismatch == "abort":
        file.write_text("Staged resolution\n")
        _git(checkout, "add", "--", "src/app.py")
        file.write_text("Unstaged edits after resolution\n")
    observed, pending, content = await head_commit(checkout), merge_path.read_bytes(), file.read_bytes()
    record = config.run_dir("pf.demo.probe", tmp_path) / "merge-1"
    assert branch_locks.abort_pending_merge(target, owner, before, reviewed, merge["conflicted_files"],
                                            record, root=tmp_path) is False
    assert reason in json.loads(record.with_suffix(".abort-failed.json").read_bytes())["reason"]
    assert await head_commit(checkout) == observed and merge_path.read_bytes() == pending and file.read_bytes() == content
    assert bool(list(record.with_suffix(".abort").glob("*.json"))) == (mismatch == "abort")


@pytest.mark.asyncio
async def test_reported_commit_sha_must_be_reachable_from_integration_head(tmp_path):
    _, checkout, base = _init_target_repo(tmp_path)
    tree = _git(checkout, "rev-parse", "HEAD^{tree}")
    unreachable = _git(checkout, "commit-tree", tree, "-p", base, "-m", "Unreachable commit")
    assert await resolve_reachable_commit_sha(checkout, base[:7].upper()) == base
    assert await resolve_reachable_commit_sha(checkout, unreachable[:7]) is None
    assert await resolve_reachable_commit_sha(checkout, "HEAD") is None


def test_branch_waiters_acquire_in_admission_order_not_poll_order(tmp_path):
    repo, integration, _ = _init_target_repo(tmp_path)
    target = {"repo": str(repo), "integration_worktree": str(integration), "integration_branch": "pf/demo"}
    root = tmp_path / "state"

    def lock(n, **kwargs):
        owner = {"work_id": f"pf.demo.b{n}", "work_spec_revision": 1, "fence": f"pf.fence.{n}"}
        return branch_locks.change(target, owner, root=root, admitted_at=f"2026-12-12T00:00:0{n}Z", **kwargs)

    assert lock(1) is None
    assert lock(3)["holder"]["work_id"] == "pf.demo.b1"  # newer Work arrives first
    assert lock(2)["holder"]["work_id"] == "pf.demo.b1"
    assert lock(1, release=True) is None
    for _ in range(2):
        contender = lock(3)  # newer Work is also first to notice the release
        assert contender["kind"] == "waiter" and contender["holder"]["work_id"] == "pf.demo.b2"
    assert lock(2) is None
    assert lock(3)["kind"] == "lock"
    assert lock(2, release=True) is None
    assert lock(3) is None
    assert lock(3, release=True) is None
    assert not list((config.work_root(root) / "branch-locks/waiting").glob("*/*.json"))


@pytest.mark.parametrize("size", [60_000, 60_001])
def test_requirement_prompt_limit_counts_all_selected_sections(tmp_path, size):
    # Neither section alone exceeds the limit; the combined selection can.
    sections = {"REQ-1": "a" * 30_000, "REQ-2": "b" * (size - 30_001),
                "REQ-9": "UNRELATED REQUIREMENT" * 10_000}
    context = _requirement_context(sections, ["REQ-2", "REQ-1", "REQ-2"], "a" * 40,
                                   tmp_path, "eval_review", 1)
    expected = sections["REQ-2"] + "\n" + sections["REQ-1"]
    assert len(expected) == size
    assert "UNRELATED REQUIREMENT" not in context
    if size == 60_000:
        assert expected in context
        assert not (tmp_path / "requirements").exists()
    else:
        path = tmp_path / "requirements/eval_review_s1.md"
        assert str(path) in context
        assert path.read_bytes() == expected.encode()
        assert len(context) < 1000

def test_build_path_imports_without_system_one_or_typesafe():
    # Use a fresh interpreter so another test's change-level tool imports cannot hide
    # a build dependency in sys.modules. Reject transitive imports too.
    code = """
import ast
import importlib
import importlib.abc
import inspect
import sys

forbidden = ("productforge.system_one", "typesafe_sdk")
def is_forbidden(name):
    return any(name == prefix or name.startswith(prefix + ".") for prefix in forbidden)

class RejectSystemOne(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        assert not is_forbidden(fullname), "Build path imported " + fullname
        return None

sys.meta_path.insert(0, RejectSystemOne())
for name in ("evaluation", "build_activities", "git_ops", "models", "schemas", "worker", "work_workflow"):
    module = importlib.import_module("productforge." + name)
    # Also cover imports inside functions that were not executed on import.
    for node in ast.walk(ast.parse(inspect.getsource(module))):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""] + [
                (node.module + "." if node.module else "") + alias.name
                for alias in node.names
            ]
        else:
            continue
        assert not any(is_forbidden(value) for value in names), (name, names)
assert not any(is_forbidden(name) for name in sys.modules)
"""
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.asyncio
async def test_a_leftover_worktree_moves_forward_only_without_its_own_work(tmp_path: Path) -> None:
    repo, _, _ = _init_target_repo(tmp_path)
    old = _git(repo, "rev-parse", "HEAD")
    (repo / "merged.txt").write_text("merged\n")
    _git(repo, "add", "merged.txt")
    _git(repo, "commit", "-m", "merged by the earlier run")
    base = _git(repo, "rev-parse", "HEAD")
    for name in ("clean", "gone", "dirty", "ahead"):
        _git(repo, "branch", f"wt/demo/{name}", old)
        _git(repo, "worktree", "add", str(tmp_path / name), f"wt/demo/{name}")
    _git(repo, "worktree", "remove", str(tmp_path / "gone"))
    (tmp_path / "dirty/draft.txt").write_text("draft\n")
    (tmp_path / "ahead/own.txt").write_text("own\n")
    _git(tmp_path / "ahead", "add", "own.txt")
    _git(tmp_path / "ahead", "commit", "-m", "own work")
    own = _git(tmp_path / "ahead", "rev-parse", "HEAD")
    for name in ("clean", "gone"):
        task = await ensure_task_worktree(repo, f"wt/demo/{name}", tmp_path / name, base)
        assert task["head"] == base and (tmp_path / name / "merged.txt").is_file()
    for name, head in (("dirty", old), ("ahead", own)):
        with pytest.raises(RuntimeError, match="does not descend"):
            await ensure_task_worktree(repo, f"wt/demo/{name}", tmp_path / name, base)
        assert _git(tmp_path / name, "rev-parse", "HEAD") == head


@pytest.mark.asyncio
async def test_unmerged_work_of_a_stopped_run_is_kept_aside(tmp_path: Path) -> None:
    repo, _, _ = _init_target_repo(tmp_path)
    branch, wt = "wt/demo/auth-c2", tmp_path / "auth"
    old = _git(repo, "rev-parse", "HEAD")
    await ensure_task_worktree(repo, branch, wt, old)
    (wt / "own.txt").write_text("own\n")
    _git(wt, "add", "own.txt")
    _git(wt, "commit", "-m", "own work")
    own = _git(wt, "rev-parse", "HEAD")
    _git(repo, "commit", "--allow-empty", "-m", "owner record")
    base = _git(repo, "rev-parse", "HEAD")
    (wt / "draft.txt").write_text("draft\n")
    with pytest.raises(RuntimeError, match="not a clean checkout"):
        await git_ops.set_aside_task_branch(repo, branch, wt, base)
    (wt / "draft.txt").unlink()
    kept = await git_ops.set_aside_task_branch(repo, branch, wt, base)
    assert _git(repo, "rev-parse", kept) == own
    assert (await ensure_task_worktree(repo, branch, wt, base))["head"] == base
    assert await git_ops.set_aside_task_branch(repo, branch, wt, base) == ""
    (wt / "draft.txt").write_text("unfinished\n")
    with pytest.raises(RuntimeError, match="not a clean checkout"):
        await git_ops.set_aside_task_branch(repo, branch, wt, base)
    assert (wt / "draft.txt").read_text() == "unfinished\n"


@pytest.mark.asyncio
async def test_parallel_tasks_add_their_worktrees_one_at_a_time(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    for args in (["init", "-q", str(repo)], ["-C", str(repo), "-c", "user.name=a", "-c", "user.email=a@example.invalid",
                                             "commit", "-q", "--allow-empty", "-m", "base"]):
        subprocess.run(["git", *args], check=True)
    run, active, most = git_ops._run_git, 0, 0

    async def observed(worktree, *args):
        nonlocal active, most
        adding = args[:2] == ("worktree", "add")
        active += adding
        most = max(most, active)
        try:
            return await run(worktree, *args)
        finally:
            active -= adding

    monkeypatch.setattr(git_ops, "_run_git", observed)
    made = await asyncio.gather(*(git_ops.ensure_task_worktree(repo, f"wt/t{n}", tmp_path / f"t{n}", "HEAD") for n in range(4)))
    assert most == 1 and all(row["created"] for row in made)
