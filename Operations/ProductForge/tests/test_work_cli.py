"""Offline collection of early failures and guarded BUILD task cleanup."""

from argparse import Namespace
import json
from pathlib import Path
import shlex
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

from operationkit.canonical import canonical
import pytest

from productforge import config, work
from test_admission import SAMPLE_ID, git, init


@pytest.mark.asyncio
async def test_collect_reports_failure_without_workrun_or_readable_admission(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "repo_root", lambda: tmp_path)
    target = work._Work(SAMPLE_ID, 1)
    run_id = "fixture-run"
    result = dict(work_id=SAMPLE_ID, outcome="failed", segments=0, integration_head="", assessment_ref=None,
                  questions=[], summary="승인 기록을 확인하지 못했습니다.")
    describe = AsyncMock(return_value=({"status": "COMPLETED"}, run_id))
    monkeypatch.setattr(target, "describe", describe)
    handle = SimpleNamespace(result=AsyncMock(return_value=dict(result, outcome="complete")))
    client = SimpleNamespace(get_workflow_handle=lambda workflow_id, **kwargs: handle)
    with pytest.raises(ValueError, match="no WorkRun record"):
        await target.collect(client)
    assert not target.result_file.exists()

    handle.result.return_value = result
    await target.collect(client)
    report = json.loads(capsys.readouterr().out)
    assert report["outcome"] == "failed" and report["summary"] == result["summary"]
    assert report["work_run_record"] is False and report["unresolved_effect_ids"] is None
    assert report["run_id"] == run_id == target.retained_run_id()
    assert target.result_file.read_bytes() == canonical(result)
    handle.result.assert_awaited_with(follow_runs=False)

    monkeypatch.setattr(work.Client, "connect", AsyncMock(side_effect=AssertionError("no recollection RPC")))
    await work._run(Namespace(command="collect", work_id=SAMPLE_ID, revision=1))
    assert json.loads(capsys.readouterr().out) == report


@pytest.mark.parametrize("case", ["unmerged", "dirty", "moved", "integration_rewound"])
def test_cleanup_preserves_unsafe_task_checkout(tmp_path, case):
    checkout = tmp_path / "target"
    base = init(checkout, "integration")
    target = {"integration_worktree": str(checkout), "integration_branch": "integration",
              "repo": str(checkout), "worktree_root": str(tmp_path)}
    task = "wt/integration/task"
    path = Path(target["worktree_root"]) / task
    git(checkout, "worktree", "add", "-b", task, str(path), base)
    git(path, "commit", "-qm", "Task", "--allow-empty")
    task_head = git(path, "rev-parse", "HEAD")
    integration_head = base
    reason = "not proven merged"
    if case != "unmerged":
        git(checkout, "merge", "--no-ff", "-m", "Integrate", task_head)
        integration_head = git(checkout, "rev-parse", "HEAD")
    if case == "dirty":
        (path / "unfinished.txt").write_text("Preserve me.")
        reason = "modified or untracked files"
    if case == "moved":
        git(path, "commit", "-qm", "Later work", "--allow-empty")
        reason = "no longer points to its recorded head"
    if case == "integration_rewound":
        git(checkout, "reset", "--hard", base)

    current = git(path, "rev-parse", "HEAD")
    with pytest.raises(ValueError, match=reason):
        work._remove_task(target, integration_head, task, task_head)
    assert path.is_dir()
    assert git(checkout, "rev-parse", f"refs/heads/{task}") == current


@pytest.mark.parametrize("cycle", [None, 7])
def test_only_a_spec_cycle_has_a_feature_order(tmp_path, monkeypatch, cycle):
    target = work._Work(SAMPLE_ID, 1, root=tmp_path)
    inputs = {} if cycle is None else {"cycle": cycle}
    monkeypatch.setattr(target, "load_admission", lambda: {"receipt": {"resolution": {"method_inputs": inputs}}})
    if cycle is None:
        with pytest.raises(ValueError, match="only a Spec Cycle"):
            target.progress(wait=False)
    else:
        config.work_dir(SAMPLE_ID, tmp_path).mkdir(parents=True)
        assert target.progress(wait=False) == "C-7의 작업 순서는 아직 정해지지 않았습니다."


@pytest.mark.asyncio
async def test_start_prints_the_order_command_for_a_spec_cycle(tmp_path, monkeypatch, capsys):
    target = work._Work(SAMPLE_ID, 1, root=tmp_path)
    target.directory.mkdir(parents=True)
    monkeypatch.setattr(target, "load_admission", lambda: {"receipt": {"resolution": {"method_inputs": {"cycle": 7}}}})
    client = SimpleNamespace(start_workflow=AsyncMock(return_value=SimpleNamespace(result_run_id="run-1")))
    await target.start(client, config.load_runtime_binding(), "/bin/temporal", "demo")
    _, wake, order = capsys.readouterr().out.splitlines()
    assert "--outlive-parent" in wake
    argv = shlex.split(order)
    name = argv[argv.index("--name") + 1]
    assert ".order." in name and len(name) <= 32
    assert argv[argv.index("--") + 1:] == [sys.executable, "-m", "productforge.work", "progress", SAMPLE_ID, "--revision", "1", "--wait"]
