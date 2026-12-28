"""Offline acceptance evidence collector checks; judgments belong to the reviewer."""

from __future__ import annotations

import json
import os
import shlex
import signal
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from temporalio.converter import DataConverter

from productforge import config, evaluation
from productforge.build_activities import run_checks
from productforge.config import run_dir
from productforge.evaluation import EvalInput, run_evaluation
from test_admission import init


@pytest.fixture(autouse=True)
def forbid_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("The evidence collector must never connect to the network")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)


def criterion(ac="AC-1-1", command="true", expected="exits 0"):
    return {
        "id": ac, "req": "REQ-1", "text": "The command meets its acceptance criterion.",
        "verify": expected if command is None else f"`$ {command}` {expected}",
        "command": command, "expected": expected,
    }


def params(worktree: Path, criteria=None, path=None):
    return EvalInput(
        workflow_id="pf-demo-build-s1", project="demo", worktree=str(worktree),
        criteria=[criterion()] if criteria is None else criteria,
        path=[] if path is None else path, segment=1,
    )


def evidence(result):
    return json.loads(Path(result["evidence_file"]).read_text(encoding="utf-8"))


@pytest.mark.asyncio
async def test_runner_uses_nonlogin_bash_cwd_closed_stdin_and_records_nonzero_exit(tmp_path):
    worktree = tmp_path / "target with spaces"
    worktree.mkdir()
    command = 'if shopt -q login_shell; then exit 88; fi; a=(bash array); printf "%s|%s|" "${a[*]}" "$PWD"; cat; printf error >&2; exit 7'
    output = await run_evaluation(
        params(worktree, [criterion(command=command, expected="prints the directory and exits 7")]),
        root=tmp_path,
    )
    result, = output["results"]
    assert result["exit_code"] == 7
    assert result["stdout_tail"] == f"bash array|{worktree}|"
    assert result["stderr_tail"] == "error"
    # The runner records the failure; the evaluation gate bars a met judgment.
    assert result["status"] == "pending_review"
    assert output["summary_counts"] == {"pending_review": 1, "observable": 0}
    record = evidence(result)
    assert record["stdout"] == result["stdout_tail"]
    assert record["stderr"] == "error"
    assert record["exit_code"] == 7
    assert record["status"] == "pending_review"
    assert record["criterion"]["expected"] == "prints the directory and exits 7"
    assert record["segment"] == 1
    assert Path(result["evidence_file"]).name == "AC-1-1.json"


@pytest.mark.asyncio
async def test_timeout_kills_children_and_preserves_partial_output(tmp_path, monkeypatch):
    assert evaluation.COMMAND_TIMEOUT_SECONDS == 15 * 60
    monkeypatch.setattr(evaluation, "COMMAND_TIMEOUT_SECONDS", 0.2)
    output = await run_evaluation(
        params(tmp_path, [criterion(command="printf begun; printf diagnostic >&2; sleep 30 & wait")]),
        root=tmp_path,
    )
    result, = output["results"]
    assert result["exit_code"] == -signal.SIGKILL
    assert result["stdout_tail"] == "begun"
    assert result["stderr_tail"] == "diagnostic"
    assert evidence(result)["timed_out"] is True
    assert result["status"] == "pending_review"


@pytest.mark.asyncio
async def test_path_prefix_resolves_relative_to_worktree_in_declared_order(tmp_path):
    for directory, text in (("first bin", "first"), ("second", "second")):
        folder = tmp_path / directory
        folder.mkdir()
        executable = folder / "pf-test-tool"
        executable.write_text(f"#!/bin/sh\nprintf {text}\n")
        executable.chmod(0o755)
    output = await run_evaluation(
        params(tmp_path, [criterion(command="pf-test-tool")], path=["first bin", "second"]),
        root=tmp_path,
    )
    assert output["results"][0]["stdout_tail"] == "first"
    assert output["results"][0]["exit_code"] == 0


def _executable(path, script):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{script}\n")
    path.chmod(0o755)


def test_documented_worker_launch_uses_interactive_account_shell(tmp_path):
    skill = config.operation_root() / ".agents/skills/productforge-runtime/SKILL.md"
    launch = skill.read_text().split("```bash\n", 1)[1].split("\nhc get ", 1)[0]
    root, tools = tmp_path / "live root with spaces", tmp_path / "tools"
    account_shell = tmp_path / "account-shell"
    _executable(tools / "getent", 'test "$1" = passwd && test "$2" = "$(id -un)" || exit 19\n'
                f"printf '%s\\n' 'account:x:1000:1000::/home/account:{account_shell}'")
    _executable(tools / "hc", 'test "$1" = run || exit 20\nwhile [ "$1" != -- ]; do shift; done\nshift\nexec "$@"')
    _executable(account_shell, 'test "$1" = -ic && test "$#" = 2 || exit 21\n'
                f'export PATH={shlex.quote(str(tmp_path / "interactive tools"))}:"$PATH"\nexec /bin/bash -c "$2"')
    _executable(tmp_path / "interactive tools/pf-test-tool", 'printf "worker found tool"')
    _executable(root / "Runtimes/productforge/.venv/bin/python",
                'test "$*" = "-m productforge.worker --project demo" || exit 22\nexec pf-test-tool')
    # Run the documented snippet without herdr-core or account dotfiles.
    run = subprocess.run(["/bin/bash", "-c", launch], env={"R": str(root), "PROJECT": "demo", "PATH": f"{tools}:/usr/bin:/bin"},
                         capture_output=True, text=True, timeout=5, check=True)
    assert run.stdout == "worker found tool"


@pytest.mark.asyncio
async def test_checks_and_verify_inherit_worker_path(tmp_path, monkeypatch):
    worktree = tmp_path / "target"
    head = init(worktree, "integration")
    tools = tmp_path / "interactive tools"
    _executable(tools / "pf-test-tool", 'printf "%s" "$PWD"')
    _executable(tools / "bash", 'test "$1" = -c || exit 19\nexec /bin/bash "$@"')
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    target = {"integration_worktree": str(worktree), "integration_branch": "integration"}
    checks = await run_checks(target, head, [("task", "pf-test-tool")])
    assert checks["checks_passed"] and checks["checks"][0]["stdout_tail"] == str(worktree)
    verify = await run_evaluation(params(worktree, [criterion(command="pf-test-tool")]), root=tmp_path)
    assert verify["results"][0]["exit_code"] == 0
    assert verify["results"][0]["stdout_tail"] == str(worktree)


@pytest.mark.asyncio
async def test_tails_are_characters_and_evidence_retains_full_output(tmp_path):
    script = "import sys; sys.stdout.write('가'*6000); sys.stderr.write('e'*7000)"
    command = f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}"
    output = await run_evaluation(
        params(tmp_path, [criterion(command=command)]),
        root=tmp_path,
    )
    result, = output["results"]
    assert result["stdout_tail"] == "가" * 4000
    assert result["stderr_tail"] == "e" * 4000
    assert evidence(result)["stdout"] == "가" * 6000
    assert evidence(result)["stderr"] == "e" * 7000


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", ["/absolute", "../escape", "bin/../../escape", ""])
async def test_invalid_path_is_rejected_before_running_commands(tmp_path, prefix):
    with pytest.raises(ValueError, match="PATH"):
        await run_evaluation(
            params(tmp_path, [criterion(command="touch should-not-exist")], path=[prefix]),
            root=tmp_path,
        )
    assert not (tmp_path / "should-not-exist").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("second_id", ["AC-1-1", "../escape", "AC-1-2/../../escape"])
async def test_unsafe_or_duplicate_ac_is_rejected_before_effects(tmp_path, second_id):
    with pytest.raises(ValueError, match="identifiers"):
        await run_evaluation(params(tmp_path, [
            criterion(command="touch should-not-exist"), criterion(second_id),
        ]), root=tmp_path)
    assert not (tmp_path / "should-not-exist").exists()


@pytest.mark.asyncio
async def test_all_commands_pending_review_and_only_per_ac_evidence_is_written(tmp_path):
    criteria = [
        criterion(command="true"),
        criterion("AC-1-2", command="false"),
        criterion("AC-1-3", command=None, expected="A reviewer sees the label."),
    ]
    output = await run_evaluation(params(tmp_path, criteria), root=tmp_path)
    assert output["summary_counts"] == {"pending_review": 2, "observable": 1}
    assert [r["status"] for r in output["results"]] == [
        "pending_review", "pending_review", "observable",
    ]
    assert [r["exit_code"] for r in output["results"]] == [0, 1, None]
    evidence_dir = run_dir("pf-demo-build-s1", root=tmp_path) / "evidence"
    assert {p.name for p in evidence_dir.iterdir()} == {f"{c['id']}.json" for c in criteria}
    for result, item in zip(output["results"], criteria, strict=True):
        record = evidence(result)
        assert record["criterion"] == item
        assert record["status"] == result["status"]
        assert "probability" not in record
        assert "sufficiency_probability" not in record
        assert not any(key.startswith("system_one") for key in record)


@pytest.mark.asyncio
async def test_empty_input_has_no_evidence_or_judgment(tmp_path):
    output = await run_evaluation(params(tmp_path, []), root=tmp_path)
    assert output == {"results": [], "summary_counts": {"pending_review": 0, "observable": 0}}
    assert list((run_dir("pf-demo-build-s1", root=tmp_path) / "evidence").iterdir()) == []


@pytest.mark.asyncio
async def test_temporal_input_roundtrip_and_command_evidence(tmp_path):
    converter = DataConverter.default
    encoded = await converter.encode([params(tmp_path)])
    decoded, = await converter.decode(encoded, [EvalInput])
    output = await run_evaluation(decoded, root=tmp_path)
    result, = output["results"]
    assert result["status"] == "pending_review"
    assert result["exit_code"] == 0
    assert evidence(result)["criterion"] == criterion()


@pytest.mark.asyncio
async def test_runner_error_remains_pending_with_diagnostic_evidence(tmp_path, monkeypatch):
    async def unavailable(*args, **kwargs):
        raise OSError("synthetic runner error")

    monkeypatch.setattr(evaluation.asyncio, "create_subprocess_exec", unavailable)
    output = await run_evaluation(params(tmp_path), root=tmp_path)
    result, = output["results"]
    assert result["status"] == "pending_review"
    assert result["exit_code"] is None
    assert evidence(result)["runner_error"] == "OSError"
