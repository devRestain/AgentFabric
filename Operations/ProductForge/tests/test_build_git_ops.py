"""Tests for BUILD_LOOP target git helpers, node schemas, and activities."""

from __future__ import annotations

import json
import subprocess
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from productforge.build_activities import (
    build_check_env,
    run_build_macro_review,
    run_checks,
    run_eval_review,
    run_integrate,
    run_prepare,
    run_task_review,
    run_worker_task,
    topological_task_order,
    validate_target,
)
from productforge.config import get_executor_command, results_dir
from productforge.git_ops import (
    abort_merge,
    current_branch,
    diff_between,
    ensure_task_worktree,
    find_scope_violations,
    has_merge_in_progress,
    head_commit,
    is_ancestor,
    is_worktree_clean,
    merge_task_branch,
    unmerged_files,
    verify_task_branch,
)
from productforge.hc_client import make_pane_name
from productforge.models import (
    BuildSegmentState,
    EvalReviewInput,
    RunTaskReviewInput,
    RunWorkerTaskInput,
)
from productforge.schemas import (
    load_and_validate_result,
    resolve_schema_name,
    schema_json,
    validate_node_result,
)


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


def _make_stub_plan_and_acceptance(monkeypatch: pytest.MonkeyPatch) -> None:
    """Register in-memory T14 contract test doubles for productforge.plan and productforge.acceptance."""

    class PlanError(ValueError):
        pass

    plan_mod = types.ModuleType("productforge.plan")
    plan_mod.PlanError = PlanError  # type: ignore[attr-defined]

    def validate_plan(raw: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(raw, dict) or not raw.get("tasks"):
            raise PlanError("plan must contain non-empty tasks")
        spec = str(raw.get("spec") or "")
        if not spec.startswith("Specs@") or len(spec.removeprefix("Specs@")) != 40:
            raise PlanError("spec must be Specs@<40-hex sha>")
        out = dict(raw)
        out.setdefault("path", [])
        return out

    def spec_sha(plan: dict[str, Any]) -> str:
        return str(plan["spec"]).removeprefix("Specs@")

    def ready_tasks(plan: dict[str, Any], done: set[str], running: set[str]) -> list[str]:
        max_p = int(plan.get("max_parallel", 1))
        cap = max(0, max_p - len(running))
        out: list[str] = []
        for task in plan["tasks"]:
            tid = task["id"]
            if tid in done or tid in running:
                continue
            if all(dep in done for dep in task.get("depends_on", [])):
                out.append(tid)
                if len(out) >= cap:
                    break
        return out

    plan_mod.validate_plan = validate_plan  # type: ignore[attr-defined]
    plan_mod.spec_sha = spec_sha  # type: ignore[attr-defined]
    plan_mod.ready_tasks = ready_tasks  # type: ignore[attr-defined]

    acc_mod = types.ModuleType("productforge.acceptance")

    def load_spec_files(specs_repo: Path, sha: str, project: str) -> list[tuple[str, bytes]]:
        return [
            (
                f"{project}/spec/core.md",
                (
                    "## REQ-1: Core\n"
                    "- AC-1-1: Command works\n"
                    "  - Verify: `python3 -c 'print(1)'` prints 1\n"
                    "- AC-1-2: Clean output\n"
                    "  - Verify: Output is readable\n"
                ).encode("utf-8"),
            )
        ]

    def parse_acceptance(files: list[tuple[str, bytes]]) -> dict[str, dict[str, Any]]:
        return {
            "AC-1-1": {
                "id": "AC-1-1",
                "req": "REQ-1",
                "text": "Command works",
                "verify": "`python3 -c 'print(1)'` prints 1",
                "command": "python3 -c 'print(1)'",
                "expected": "prints 1",
            },
            "AC-1-2": {
                "id": "AC-1-2",
                "req": "REQ-1",
                "text": "Clean output",
                "verify": "Output is readable",
                "command": None,
                "expected": "Output is readable",
            },
        }

    def cited(plan: dict[str, Any], criteria: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        res: dict[str, dict[str, Any]] = {}
        for task in plan["tasks"]:
            for ac_id in task.get("ac", []):
                if ac_id not in criteria:
                    raise KeyError(f"Missing cited acceptance criterion: {ac_id}")
                res[ac_id] = criteria[ac_id]
        return res

    acc_mod.load_spec_files = load_spec_files  # type: ignore[attr-defined]
    acc_mod.parse_acceptance = parse_acceptance  # type: ignore[attr-defined]
    acc_mod.cited = cited  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "productforge.plan", plan_mod)
    monkeypatch.setitem(sys.modules, "productforge.acceptance", acc_mod)


# --- Git helper tests on temporary repos ---


@pytest.mark.asyncio
async def test_ensure_task_worktree_create_reconcile_and_errors(tmp_path: Path) -> None:
    repo, _, base_sha = _init_target_repo(tmp_path)
    wt_root = tmp_path / "worktrees"
    branch = "wt/pf/demo/t1"
    task_wt = wt_root / branch

    # 1. Fresh creation.
    created = await ensure_task_worktree(repo, branch, task_wt, base_sha)
    assert created["created"] is True
    assert created["reconciled"] is False
    assert created["head"] == base_sha
    assert await current_branch(task_wt) == branch

    # Make a commit on the task branch so reconcile preserves it.
    (task_wt / "src" / "feature.py").write_text("X = 42\n", encoding="utf-8")
    _git(task_wt, "add", "--", "src/feature.py")
    _git(task_wt, "commit", "-m", "feat: add feature")
    commit_sha = await head_commit(task_wt)

    # 2. Reconcile existing worktree (keeps commits intact).
    reconciled = await ensure_task_worktree(repo, branch, task_wt, base_sha)
    assert reconciled["created"] is False
    assert reconciled["reconciled"] is True
    assert reconciled["head"] == commit_sha

    # 3. Reconcile existing branch when worktree was removed.
    _git(repo, "worktree", "remove", str(task_wt))
    assert not task_wt.exists()
    reattached = await ensure_task_worktree(repo, branch, task_wt, base_sha)
    assert reattached["created"] is False
    assert reattached["reconciled"] is True
    assert reattached["head"] == commit_sha

    # 4. Reject non-git directory occupying target path.
    bad_dir = wt_root / "wt/pf/demo/t2"
    bad_dir.mkdir(parents=True)
    with pytest.raises(RuntimeError, match="not a Git worktree"):
        await ensure_task_worktree(repo, "wt/pf/demo/t2", bad_dir, base_sha)

    # 5. Reject worktree checked out on wrong branch.
    with pytest.raises(RuntimeError, match="expected 'wt/pf/demo/other'"):
        await ensure_task_worktree(repo, "wt/pf/demo/other", task_wt, base_sha)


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


def test_topological_task_order_and_build_check_env(tmp_path: Path) -> None:
    tasks = [
        {"id": "T2", "depends_on": ["T1"]},
        {"id": "T1", "depends_on": []},
        {"id": "T3", "depends_on": ["T1"]},
    ]
    assert [t["id"] for t in topological_task_order(tasks)] == ["T1", "T2", "T3"]

    with pytest.raises(ValueError, match="Cyclic"):
        topological_task_order(
            [{"id": "T1", "depends_on": ["T2"]}, {"id": "T2", "depends_on": ["T1"]}]
        )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    env = build_check_env(tmp_path, ["bin"])
    assert env["PATH"].split(":")[0] == str(bin_dir.resolve())

    with pytest.raises(ValueError, match="Invalid relative path"):
        build_check_env(tmp_path, ["../outside"])
    with pytest.raises(ValueError, match="Invalid relative path"):
        build_check_env(tmp_path, ["/usr/bin"])


# --- BUILD_LOOP schema tests ---


def test_build_node_schemas_and_korean_summary_enforcement() -> None:
    assert resolve_schema_name("worker-T1") == "worker"
    assert resolve_schema_name("task_review-T2") == "build_review"
    assert resolve_schema_name("build_macro_review") == "build_review"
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
            {"requirement": "REQ-1", "text": "Clarify behavior", "blocking": True, "raised_by": "pi-worker-high"}
        ],
    }
    assert validate_node_result("worker-T1", valid_worker_ns)["needs_spec"] is True
    with pytest.raises(ValueError, match="at least one question"):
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
            "judgments": [{"ac": "AC-1-2", "status": "met", "reason": "Observed clean output."}],
        },
    )["judgments"][0]["status"] == "met"

    # Duplicate AC in eval_review rejected.
    with pytest.raises(ValueError, match="duplicate judgment"):
        validate_node_result(
            "eval_review",
            {
                "summary": "중복 판정 테스트입니다.",
                "judgments": [
                    {"ac": "AC-1-1", "status": "met", "reason": "ok"},
                    {"ac": "AC-1-1", "status": "unmet", "reason": "dup"},
                ],
            },
        )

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
            "build_macro_review",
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
                "judgments": [{"ac": "AC-1-1", "status": "met", "reason": "ok"}],
            },
        ),
    ):
        with pytest.raises(ValueError, match="Korean"):
            validate_node_result(node, payload)


# --- Activity end-to-end tests with temporary repos and FakeHc ---


@pytest.mark.asyncio
async def test_prepare_validates_plan_target_and_loads_criteria(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_stub_plan_and_acceptance(monkeypatch)
    repo, int_wt, base_sha = _init_target_repo(tmp_path)
    specs_repo = tmp_path / "specs"
    specs_repo.mkdir()
    spec_commit = "a" * 40

    state: BuildSegmentState = {
        "workflow_id": "pf-demo-build-s1",
        "project": "demo",
        "plan": {
            "spec": f"Specs@{spec_commit}",
            "project": "demo",
            "lane": 0,
            "segment": 1,
            "max_parallel": 2,
            "path": [],
            "tasks": [
                {
                    "id": "T1",
                    "goal": "Implement core",
                    "req": ["REQ-1"],
                    "ac": ["AC-1-1", "AC-1-2"],
                    "scope": ["src/"],
                    "executor": "pi-worker-high",
                    "depends_on": [],
                    "check": "true",
                }
            ],
        },
        "specs_repo": str(specs_repo),
        "target": {
            "kind": "external",
            "repo": str(repo),
            "integration_worktree": str(int_wt),
            "integration_branch": "pf/demo",
            "task_branch_prefix": "wt/pf/demo/",
            "worktree_root": str(tmp_path / "worktrees"),
        },
        "segment": 1,
        "spec_sha": "",
        "criteria": {},
        "criteria_order": [],
        "base_commit": "",
        "integration_head": "",
        "total_steps": 5,
        "tasks": {},
        "integrate_ok": False,
        "integrate_summary": "",
        "integrate_conflicts": 0,
        "merged_tasks": [],
        "checks": [],
        "checks_passed": False,
        "task_reviews": {},
        "macro_review": None,
        "eval_raw": None,
        "eval_review": None,
        "acceptance": {},
        "findings": [],
        "questions": [],
        "needs_spec": False,
        "status": "running",
        "summary": "",
    }

    upd = await run_prepare(state)
    assert upd["spec_sha"] == spec_commit
    assert upd["base_commit"] == base_sha
    assert upd["criteria_order"] == ["AC-1-1", "AC-1-2"]
    assert upd["total_steps"] == 5

    # Wrong integration branch fails fast.
    bad_branch_state = {**state, "target": {**state["target"], "integration_branch": "main"}}
    with pytest.raises(ValueError, match="expected 'main'"):
        await run_prepare(bad_branch_state)  # type: ignore[arg-type]

    # Invalid target fails fast.
    with pytest.raises(ValueError, match="target.kind"):
        validate_target({"kind": "invalid"})


@pytest.mark.asyncio
async def test_run_worker_task_scope_violation_and_worker_loss_reconcile(
    tmp_path: Path, fake_hc_cls: type[Any]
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
        "executor": "pi-worker-high",
        "depends_on": [],
        "check": "true",
    }
    params = RunWorkerTaskInput(
        workflow_id=wf_id,
        project="demo",
        segment=1,
        task=task,
        criteria=[{"id": "AC-1-1", "req": "REQ-1", "text": "Works", "verify": "`true`", "command": "true", "expected": ""}],
        spec_sha="a" * 40,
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
    first = await run_worker_task(params, hc=hc1, root=root)
    assert len(hc1.launched) == 1
    assert hc1.launched[0][2] == get_executor_command("pi-worker-high")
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
    reconciled = await run_worker_task(params, hc=hc2, root=root)
    assert hc2.launched == []
    assert hc2.sent == []
    assert hc2.killed == [pane_name]
    assert hc2.removed == [pane_name]
    assert reconciled["commits"] == first["commits"]
    assert reconciled["scope_violations"] == ["README.md"]


@pytest.mark.asyncio
@pytest.mark.parametrize("resolve_conflict", [True, False])
async def test_run_integrate_conflict_resolved_and_unresolved_on_real_repo(
    tmp_path: Path, fake_hc_cls: type[Any], resolve_conflict: bool
) -> None:
    repo, int_wt, base_sha = _init_target_repo(tmp_path)
    root = tmp_path / "state-root"
    wf_id = f"pf-demo-int-{resolve_conflict}"
    wt_root = tmp_path / "worktrees"

    b1 = "wt/pf/demo/t1"
    wt1 = wt_root / b1
    await ensure_task_worktree(repo, b1, wt1, base_sha)
    (wt1 / "src" / "app.py").write_text("VALUE = 10\n", encoding="utf-8")
    _git(wt1, "add", "--", "src/app.py")
    _git(wt1, "commit", "-m", "T1")
    head1 = await head_commit(wt1)

    b2 = "wt/pf/demo/t2"
    wt2 = wt_root / b2
    await ensure_task_worktree(repo, b2, wt2, base_sha)
    (wt2 / "src" / "app.py").write_text("VALUE = 20\n", encoding="utf-8")
    _git(wt2, "add", "--", "src/app.py")
    _git(wt2, "commit", "-m", "T2")
    head2 = await head_commit(wt2)

    res_path = results_dir(wf_id, root=root) / "integrate_r2.json"

    def on_conflict_send(hc_inst: Any, pane: str, text: str) -> None:
        # Merge MUST still be in progress when pi-worker-medium runs!
        assert (int_wt / ".git").exists()
        check_mh = subprocess.run(
            ["git", "-C", str(int_wt), "rev-parse", "--verify", "--quiet", "MERGE_HEAD"],
            capture_output=True,
        )
        assert check_mh.returncode == 0
        res_path.parent.mkdir(parents=True, exist_ok=True)
        if resolve_conflict:
            (int_wt / "src" / "app.py").write_text("VALUE = 30\n", encoding="utf-8")
            _git(int_wt, "add", "--", "src/app.py")
            _git(int_wt, "commit", "-m", "build(demo): merge T2 resolved")
            merge_sha = _git(int_wt, "rev-parse", "HEAD")
            res_path.write_text(
                json.dumps(
                    {
                        "summary": "병합 충돌을 해결하고 커밋했습니다.",
                        "resolved": True,
                        "commit": merge_sha,
                        "unresolved_files": [],
                        "needs_spec": False,
                        "questions": [],
                    }
                ),
                encoding="utf-8",
            )
        else:
            res_path.write_text(
                json.dumps(
                    {
                        "summary": "두 구현이 충돌해 자동 병합을 중단했습니다.",
                        "resolved": False,
                        "commit": None,
                        "unresolved_files": ["src/app.py"],
                        "needs_spec": False,
                        "questions": [],
                    }
                ),
                encoding="utf-8",
            )

    hc = fake_hc_cls(boot_status={"app": "pi", "state": "idle"}, on_send=on_conflict_send)
    state: BuildSegmentState = {
        "workflow_id": wf_id,
        "project": "demo",
        "plan": {
            "spec": "Specs@" + "a" * 40,
            "project": "demo",
            "segment": 1,
            "tasks": [
                {"id": "T1", "goal": "Part 1", "req": ["REQ-1"], "ac": ["AC-1-1"], "depends_on": []},
                {"id": "T2", "goal": "Part 2", "req": ["REQ-1"], "ac": ["AC-1-2"], "depends_on": []},
            ],
        },
        "specs_repo": str(tmp_path),
        "target": {
            "kind": "external",
            "repo": str(repo),
            "integration_worktree": str(int_wt),
            "integration_branch": "pf/demo",
            "task_branch_prefix": "wt/pf/demo/",
            "worktree_root": str(wt_root),
        },
        "segment": 1,
        "spec_sha": "a" * 40,
        "criteria": {},
        "criteria_order": [],
        "base_commit": base_sha,
        "integration_head": base_sha,
        "total_steps": 6,
        "tasks": {
            "T1": {"task_id": "T1", "branch": b1, "worktree": str(wt1), "branch_head": head1},
            "T2": {"task_id": "T2", "branch": b2, "worktree": str(wt2), "branch_head": head2},
        },
        "integrate_ok": False,
        "integrate_summary": "",
        "integrate_conflicts": 0,
        "merged_tasks": [],
        "checks": [],
        "checks_passed": False,
        "task_reviews": {},
        "macro_review": None,
        "eval_raw": None,
        "eval_review": None,
        "acceptance": {},
        "findings": [],
        "questions": [],
        "needs_spec": False,
        "status": "running",
        "summary": "",
    }

    upd = await run_integrate(state, hc=hc, root=root)
    assert len(hc.launched) == 1
    assert hc.launched[0][2] == get_executor_command("pi-worker-medium")
    assert upd["integrate_conflicts"] == 1
    assert await has_merge_in_progress(int_wt) is False
    assert await is_worktree_clean(int_wt) is True

    if resolve_conflict:
        assert upd["integrate_ok"] is True
        assert await is_ancestor(int_wt, head1, "HEAD") is True
        assert await is_ancestor(int_wt, head2, "HEAD") is True
        assert (int_wt / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 30\n"
    else:
        assert upd["integrate_ok"] is False
        assert await is_ancestor(int_wt, head2, "HEAD") is False
        assert len(upd["findings"]) == 1
        assert "src/app.py" in upd["findings"][0]["text"]


@pytest.mark.asyncio
async def test_run_checks_review_macro_and_eval_review_activities(
    tmp_path: Path, fake_hc_cls: type[Any]
) -> None:
    repo, int_wt, base_sha = _init_target_repo(tmp_path)
    root = tmp_path / "state-root"
    wf_id = "pf-demo-act-s1"

    # Add an executable tool under bin/ to verify PATH prefixing in run_checks.
    tool = int_wt / "bin" / "mycheck"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\necho tool-ok\nexit 0\n", encoding="utf-8")
    tool.chmod(0o755)
    (int_wt / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    _git(int_wt, "add", "--", "bin/mycheck", "src/app.py")
    _git(int_wt, "commit", "-m", "add check tool")
    head_sha = await head_commit(int_wt)

    state: BuildSegmentState = {
        "workflow_id": wf_id,
        "project": "demo",
        "plan": {
            "spec": "Specs@" + "a" * 40,
            "project": "demo",
            "segment": 1,
            "path": ["bin"],
            "check": "mycheck",
            "tasks": [
                {
                    "id": "T1",
                    "goal": "Implement app",
                    "req": ["REQ-1"],
                    "ac": ["AC-1-1"],
                    "scope": ["src/"],
                    "executor": "pi-worker-high",
                    "depends_on": [],
                    "check": "mycheck && false",
                }
            ],
        },
        "specs_repo": str(tmp_path),
        "target": {
            "kind": "external",
            "repo": str(repo),
            "integration_worktree": str(int_wt),
            "integration_branch": "pf/demo",
            "task_branch_prefix": "wt/pf/demo/",
            "worktree_root": str(tmp_path / "worktrees"),
        },
        "segment": 1,
        "spec_sha": "a" * 40,
        "criteria": {
            "AC-1-1": {
                "id": "AC-1-1",
                "req": "REQ-1",
                "text": "Works",
                "verify": "`mycheck` prints tool-ok",
                "command": "mycheck",
                "expected": "prints tool-ok",
            }
        },
        "criteria_order": ["AC-1-1"],
        "base_commit": base_sha,
        "integration_head": head_sha,
        "total_steps": 6,
        "tasks": {
            "T1": {
                "task_id": "T1",
                "worktree": str(int_wt),
                "branch_head": head_sha,
                "changed_paths": ["src/app.py"],
                "scope_violations": [],
                "commit_violations": [],
            }
        },
        "integrate_ok": True,
        "integrate_summary": "",
        "integrate_conflicts": 0,
        "merged_tasks": [],
        "checks": [],
        "checks_passed": False,
        "task_reviews": {},
        "macro_review": None,
        "eval_raw": None,
        "eval_review": None,
        "acceptance": {},
        "findings": [],
        "questions": [],
        "needs_spec": False,
        "status": "running",
        "summary": "",
    }

    chk_upd = await run_checks(state)
    assert chk_upd["checks_passed"] is False
    assert [c["scope"] for c in chk_upd["checks"]] == ["T1", "plan"]
    assert chk_upd["checks"][0]["exit_code"] == 1
    assert "tool-ok" in chk_upd["checks"][0]["stdout_tail"]
    assert chk_upd["checks"][1]["exit_code"] == 0
    state.update(chk_upd)

    # Task review -> round_reviewer (Sonnet).
    tr_res_path = results_dir(wf_id, root=root) / "task_review-T1_r1.json"

    def on_tr_send(hc_inst: Any, pane: str, text: str) -> None:
        tr_res_path.parent.mkdir(parents=True, exist_ok=True)
        tr_res_path.write_text(
            json.dumps(
                {
                    "summary": "작업 변경 사항이 기준에 부합합니다.",
                    "verdict": "pass",
                    "findings": [],
                    "needs_spec": False,
                    "questions": [],
                }
            ),
            encoding="utf-8",
        )

    hc_tr = fake_hc_cls(boot_status={"app": "claude-code", "state": "idle"}, on_send=on_tr_send)
    tr = await run_task_review(
        RunTaskReviewInput(
            workflow_id=wf_id,
            project="demo",
            segment=1,
            task=state["plan"]["tasks"][0],
            task_result=state["tasks"]["T1"],
            criteria=[state["criteria"]["AC-1-1"]],
            checks=state["checks"],
            spec_sha=state["spec_sha"],
            integration_worktree=str(int_wt),
            base_commit=base_sha,
        ),
        hc=hc_tr,
        root=root,
    )
    assert hc_tr.launched[0][2] == get_executor_command("round_reviewer")
    assert tr["verdict"] == "pass"
    state["task_reviews"]["T1"] = tr

    # Build macro review -> macro_reviewer (Opus).
    mr_res_path = results_dir(wf_id, root=root) / "build_macro_review_r1.json"

    def on_mr_send(hc_inst: Any, pane: str, text: str) -> None:
        mr_res_path.parent.mkdir(parents=True, exist_ok=True)
        mr_res_path.write_text(
            json.dumps(
                {
                    "summary": "통합 구현에 결함이 없습니다.",
                    "verdict": "pass",
                    "findings": [],
                    "needs_spec": False,
                    "questions": [],
                }
            ),
            encoding="utf-8",
        )

    hc_mr = fake_hc_cls(boot_status={"app": "claude-code", "state": "idle"}, on_send=on_mr_send)
    mr_upd = await run_build_macro_review(state, hc=hc_mr, root=root)
    assert hc_mr.launched[0][2] == get_executor_command("macro_reviewer")
    assert mr_upd["macro_review"]["verdict"] == "pass"

    # Eval review -> round_reviewer (Sonnet).
    er_res_path = results_dir(wf_id, root=root) / "eval_review_r1.json"

    def on_er_send(hc_inst: Any, pane: str, text: str) -> None:
        er_res_path.parent.mkdir(parents=True, exist_ok=True)
        er_res_path.write_text(
            json.dumps(
                {
                    "summary": "증빙을 검토해 인수 기준 충족으로 판정했습니다.",
                    "judgments": [{"ac": "AC-1-1", "status": "met", "reason": "Verified from output"}],
                }
            ),
            encoding="utf-8",
        )

    hc_er = fake_hc_cls(boot_status={"app": "claude-code", "state": "idle"}, on_send=on_er_send)
    er = await run_eval_review(
        EvalReviewInput(
            workflow_id=wf_id,
            project="demo",
            segment=1,
            worktree=str(int_wt),
            pending=[{"ac": "AC-1-1", "status": "unsettled", "evidence_file": "/tmp/ev.json"}],
            criteria=state["criteria"],
        ),
        hc=hc_er,
        root=root,
    )
    assert hc_er.launched[0][2] == get_executor_command("round_reviewer")
    assert er["judgments"] == [{"ac": "AC-1-1", "status": "met", "reason": "Verified from output"}]
