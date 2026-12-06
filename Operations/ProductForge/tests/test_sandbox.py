"""Tests for the OS sandbox wrapper, provider slots, probe gate and the sandboxed node runner.

Everything here is offline (fake hc, tmp dirs). One test really enters the namespaces with the
system python and proves the escape checks; it skips cleanly where namespaces are unavailable.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from productforge import executors as ex
from productforge import hc_client, sandbox
from productforge.config import repo_root
from productforge.hc_client import make_pane_name, run_interactive_node
from productforge.sandbox import SandboxRequest, SandboxUnavailable


# --------------------------------------------------------------------------- fixtures


def _profile(**kw: Any) -> ex.SandboxProfile:
    base: dict[str, Any] = {"supported": True, "path": ("${HOME}/.local/bin",), "env": (("DISABLE_AUTOUPDATER", "1"),)}
    base.update(kw)
    return ex.SandboxProfile(**base)


@pytest.fixture
def node(tmp_path: Path) -> dict[str, Path]:
    ws = tmp_path / "node" / "ws"
    for d in ("work", "ctx", "result"):
        (ws / d).mkdir(parents=True)
    (ws / "work" / "F-01.md").write_text("# F-01\n", encoding="utf-8")
    home = tmp_path / "node" / "home"
    home.mkdir()
    prompt = tmp_path / "run" / "prompts" / "feature_review_r1.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("prompt", encoding="utf-8")
    return {"ws": ws, "home": home, "prompt": prompt, "result": ws / "result", "root": tmp_path / "root", "run": tmp_path / "run"}


def _request(node: dict[str, Path], harness: str = "claude", writable: tuple[str, ...] = ("work", "result")) -> SandboxRequest:
    return SandboxRequest(
        workspace=node["ws"], harness=harness, home=node["home"], writable=tuple(node["ws"] / w for w in writable)
    )


def _spec(node: dict[str, Path], profile: ex.SandboxProfile | None = None, **kw: Any) -> dict[str, Any]:
    return sandbox.build_spec(
        _request(node, **kw),
        profile or _profile(),
        ["claude", "--model", "x"],
        prompt_file=node["prompt"],
        result_dir=node["result"],
        root_dir=node["root"],
    )


# --------------------------------------------------------------------------- spec / wrapper


def test_spec_binds_workspace_readonly_with_writable_subpaths(node: dict[str, Path]) -> None:
    spec = _spec(node)
    binds = {(b.get("dst") or b["src"], bool(b.get("rw"))) for b in spec["binds"]}
    ws = str(node["ws"])
    assert (ws, False) in binds  # workspace itself is read-only
    assert (str(node["ws"] / "work"), True) in binds and (str(node["ws"] / "result"), True) in binds
    assert (str(node["home"]), True) in binds
    assert (str(node["prompt"]), False) in binds  # prompt file read-only
    order = [b.get("dst") or b["src"] for b in spec["binds"]]
    # a read-write sub-bind comes after the read-only workspace bind it overlays
    assert order.index(ws) < order.index(str(node["ws"] / "work"))
    assert spec["cwd"] == ws and spec["argv"] == ["claude", "--model", "x"]
    assert spec["tty"] is True and "tty" in spec["dev"] and "null" in spec["dev"]
    assert {"/tmp", "/run"} <= {t["dst"] for t in spec["tmpfs"]}
    # nothing of the AgentFabric tree or the real home is bound beyond the node's own paths
    srcs = [b["src"] for b in spec["binds"]]
    assert str(repo_root()) not in srcs and str(Path.home()) not in srcs
    assert "/run/user" not in " ".join(srcs)


def test_env_is_scrubbed_to_an_allowlist(node: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HC_TERMINAL_ID", "HC_TERMINAL_SOCKET", "SSH_AUTH_SOCK", "GH_TOKEN", "GITHUB_TOKEN", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"):
        monkeypatch.setenv(name, "secret")
    spec = _spec(node)
    env = spec["env"]
    assert env["HOME"] == str(node["home"])
    assert env["TMPDIR"] == "/tmp" and env["SHELL"] == "/bin/sh"
    assert env["PATH"].split(":")[0] == str(node["home"] / ".local/bin")
    assert env["DISABLE_AUTOUPDATER"] == "1"
    forbidden = ("HC_", "SSH_", "GH_", "GITHUB_", "DBUS_", "XDG_RUNTIME")
    assert not [k for k in env if k.startswith(forbidden)]
    assert not [k for k in spec["env_passthrough"] if k.startswith(forbidden)]
    assert "TERM" in spec["env_passthrough"] and "HOME" not in spec["env_passthrough"]
    assert "secret" not in json.dumps(spec)


def test_profile_binds_come_last_and_expand_home(node: dict[str, Path]) -> None:
    profile = _profile(
        binds=(
            ex.BindSpec("~/.local/bin/claude", "${HOME}/.local/bin/claude"),
            ex.BindSpec("~/.claude/.credentials.json", "${HOME}/.claude/.credentials.json", rw=True, why="credential refresh"),
        )
    )
    spec = _spec(node, profile)
    last = spec["binds"][-2:]
    assert last[0]["dst"] == str(node["home"] / ".local/bin/claude") and last[0]["src"] == str(Path.home() / ".local/bin/claude")
    assert last[1]["rw"] is True and last[1]["dst"] == str(node["home"] / ".claude/.credentials.json")


def test_wrap_command_uses_system_python_isolated_mode(tmp_path: Path) -> None:
    cmd = sandbox.wrap_command(tmp_path / "spec.json")
    assert cmd == ["/usr/bin/python3", "-I", str(sandbox.LAUNCHER), str(tmp_path / "spec.json")]
    assert sandbox.LAUNCHER.name == "sandbox_launch.py" and sandbox.LAUNCHER.is_file()


def test_git_directories_are_refused_anywhere_in_the_workspace(node: dict[str, Path]) -> None:
    (node["ws"] / "work" / "sub").mkdir()
    (node["ws"] / "work" / "sub" / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")
    with pytest.raises(SandboxUnavailable, match="Git directory"):
        _spec(node)
    (node["ws"] / "work" / "sub" / ".git").unlink()
    (node["ws"] / "ctx" / ".git").mkdir()
    with pytest.raises(SandboxUnavailable, match="Git directory"):
        _spec(node)


def test_paths_that_would_expose_the_repository_or_home_are_refused(node: dict[str, Path]) -> None:
    for bad in (repo_root(), Path.home(), Path("/"), Path("/run/user")):
        request = SandboxRequest(workspace=bad, harness="claude", home=node["home"])
        with pytest.raises(SandboxUnavailable):
            sandbox.build_spec(request, _profile(), ["x"], prompt_file=None, result_dir=node["result"], root_dir=node["root"])
    request = SandboxRequest(workspace=node["ws"], harness="claude", home=node["home"], readonly_extra=(repo_root(),))
    with pytest.raises(SandboxUnavailable):
        sandbox.build_spec(request, _profile(), ["x"], prompt_file=None, result_dir=node["result"], root_dir=node["root"])


def test_writable_must_be_a_strict_existing_subpath_of_the_workspace(node: dict[str, Path], tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    for bad in (outside, node["ws"], node["ws"] / "missing"):
        request = SandboxRequest(workspace=node["ws"], harness="claude", home=node["home"], writable=(bad,))
        with pytest.raises(SandboxUnavailable):
            sandbox.build_spec(request, _profile(), ["x"], prompt_file=None, result_dir=node["result"], root_dir=node["root"])


def test_missing_workspace_prompt_or_home_fail_closed(node: dict[str, Path], tmp_path: Path) -> None:
    with pytest.raises(SandboxUnavailable, match="workspace"):
        sandbox.build_spec(
            SandboxRequest(workspace=tmp_path / "nope", harness="claude", home=node["home"]),
            _profile(), ["x"], prompt_file=None, result_dir=node["result"], root_dir=node["root"],
        )
    with pytest.raises(SandboxUnavailable, match="does not exist"):
        sandbox.build_spec(
            _request(node), _profile(), ["x"], prompt_file=tmp_path / "no-prompt.md", result_dir=node["result"], root_dir=node["root"]
        )
    with pytest.raises(SandboxUnavailable, match="home"):
        sandbox.build_spec(
            SandboxRequest(workspace=node["ws"], harness="claude", home=tmp_path / "no-home"),
            _profile(), ["x"], prompt_file=None, result_dir=node["result"], root_dir=node["root"],
        )


def test_prepare_command_writes_spec_and_fails_closed_for_unsupported_harness(node: dict[str, Path], tmp_path: Path) -> None:
    cmd = sandbox.prepare_command(
        _request(node), ["claude", "x"], node="review", round_num=2, run_dir=node["run"], prompt_file=node["prompt"], result_dir=node["result"]
    )
    spec_path = Path(cmd[-1])
    assert spec_path == node["run"] / "sandbox-launch" / "review_r2.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    assert spec["root"].endswith("review_r2.root") and Path(spec["root"]).is_dir()

    # A harness the registry marks unsupported never gets a launch command.
    reg = _registry_with(tmp_path, claude={"supported": False, "reason": "needs a daemon socket"})
    with pytest.raises(SandboxUnavailable, match="needs a daemon socket"):
        sandbox.prepare_command(
            _request(node), ["claude"], node="review", round_num=3, run_dir=node["run"], prompt_file=None, result_dir=node["result"], registry=reg
        )
    with pytest.raises(SandboxUnavailable, match="unknown harness"):
        sandbox.prepare_command(
            _request(node, harness="nocli"), ["x"], node="review", round_num=3, run_dir=node["run"], prompt_file=None, result_dir=node["result"]
        )


def _registry_with(tmp_path: Path, **harness_sandbox: Any) -> ex.Registry:
    import shutil

    from productforge.config import operation_root

    op = tmp_path / "op"
    if not op.exists():
        shutil.copytree(operation_root() / "config", op / "config")
        shutil.copytree(operation_root() / "worker-skills", op / "worker-skills")
    raw = json.loads((op / "config/executors.json").read_text(encoding="utf-8"))
    for name, value in harness_sandbox.items():
        raw["harnesses"][name]["sandbox"] = value
    (op / "config/executors.json").write_text(json.dumps(raw), encoding="utf-8")
    return ex.load_registry(op_root=op)


# --------------------------------------------------------------------------- availability / probe gate


def _write_probe(root: Path, harness: str, **kw: Any) -> None:
    record = {"harness": harness, "digest": sandbox.harness_digest(harness), "passed": True, "checks": [], **kw}
    path = sandbox.probe_record_path(harness, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")


def test_check_available_requires_a_passing_probe_for_the_current_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox, "_NAMESPACES_OK", {"ns": None})
    with pytest.raises(SandboxUnavailable, match="no sandbox probe"):
        sandbox.check_available("claude", root=tmp_path)
    _write_probe(tmp_path, "claude")
    sandbox.check_available("claude", root=tmp_path)  # passes
    _write_probe(tmp_path, "claude", digest="sha256:old")
    with pytest.raises(SandboxUnavailable, match="stale"):
        sandbox.check_available("claude", root=tmp_path)
    _write_probe(tmp_path, "claude", passed=False, checks=[{"name": "hidden:repo_git", "ok": False}])
    with pytest.raises(SandboxUnavailable, match="hidden:repo_git"):
        sandbox.check_available("claude", root=tmp_path)


def test_check_available_fails_when_namespaces_or_profile_are_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_probe(tmp_path, "pi")
    monkeypatch.setattr(sandbox, "_NAMESPACES_OK", {"ns": "unshare: Operation not permitted"})
    with pytest.raises(SandboxUnavailable, match="namespaces are unavailable"):
        sandbox.check_available("pi", root=tmp_path)
    monkeypatch.setattr(sandbox, "_NAMESPACES_OK", {"ns": None})
    reg = _registry_with(tmp_path, antigravity={"supported": False, "reason": "no way to hide its daemon"})
    with pytest.raises(SandboxUnavailable, match="no way to hide its daemon"):
        sandbox.check_available("antigravity", root=tmp_path, registry=reg)
    with pytest.raises(SandboxUnavailable, match="unknown harness"):
        sandbox.check_available("nocli", root=tmp_path)


def test_digest_changes_with_argv_and_profile(tmp_path: Path) -> None:
    base = sandbox.harness_digest("pi")
    assert base.startswith("sha256:") and base == sandbox.harness_digest("pi")
    reg = _registry_with(tmp_path, pi={"supported": True, "home": ".pi/agent", "path": [], "binds": [], "env": {"X": "1"}})
    assert sandbox.harness_digest("pi", reg) != base
    assert sandbox.harness_digest("claude") != base


def test_every_registry_harness_has_a_sandbox_decision() -> None:
    reg = ex.load_registry()
    for name, harness in reg.harnesses.items():
        assert harness.sandbox is not None, name
        assert harness.max_panes > 0
        if harness.sandbox.supported:
            assert harness.sandbox.status == "pty"
            for bind in harness.sandbox.binds:
                assert not bind.rw or bind.why  # a writable bind is documented
        else:
            assert harness.sandbox.reason


# --------------------------------------------------------------------------- provider slots


class _Hc:
    """Just enough hc for lease liveness: pane name -> state."""

    def __init__(self, live: set[str] = frozenset(), finished: set[str] = frozenset()) -> None:  # type: ignore[assignment]
        self.live, self.finished = set(live), set(finished)

    async def get(self, pane: str) -> dict[str, Any] | None:
        if pane in self.live:
            return {"state": "live"}
        if pane in self.finished:
            return {"state": "finished"}
        return None


@pytest.mark.asyncio
async def test_slots_enforce_max_panes_and_are_idempotent_per_pane(tmp_path: Path) -> None:
    hc = _Hc(live={"p1", "p2"})
    assert await sandbox.try_acquire_slot(hc, "pi", 2, "p1", root=tmp_path)
    assert await sandbox.try_acquire_slot(hc, "pi", 2, "p1", root=tmp_path)  # same pane: still one lease
    assert await sandbox.try_acquire_slot(hc, "pi", 2, "p2", root=tmp_path)
    assert not await sandbox.try_acquire_slot(hc, "pi", 2, "p3", root=tmp_path)  # both leases are live panes
    assert sorted(sandbox.slot_usage("pi", tmp_path)) == ["p1", "p2"]
    assert await sandbox.try_acquire_slot(hc, "claude", 1, "p3", root=tmp_path)  # slots are per harness
    sandbox.release_slot("pi", "p1", root=tmp_path)
    assert await sandbox.try_acquire_slot(hc, "pi", 2, "p3", root=tmp_path)


@pytest.mark.asyncio
async def test_a_lease_is_free_when_its_pane_is_not_live(tmp_path: Path) -> None:
    hc = _Hc(live={"alive"}, finished={"done"})
    for pane in ("alive", "done", "gone"):
        sandbox._write_lease("pi", pane, tmp_path, {})
    # the finished pane frees its slot at once; the pane that does not exist yet is still launching
    assert sorted(sandbox.slot_usage("pi", tmp_path)) == ["alive", "done", "gone"]
    assert not await sandbox.try_acquire_slot(hc, "pi", 2, "new", root=tmp_path)
    assert sorted(sandbox.slot_usage("pi", tmp_path)) == ["alive", "gone"]
    # a stale lease (no pane, older than the launch grace) is reclaimed
    lease = sandbox.slots_dir(tmp_path) / "pi" / "gone.json"
    data = json.loads(lease.read_text(encoding="utf-8"))
    data["acquired_at"] = time.time() - 10_000
    lease.write_text(json.dumps(data), encoding="utf-8")
    assert await sandbox.try_acquire_slot(hc, "pi", 2, "new", root=tmp_path)
    assert sorted(sandbox.slot_usage("pi", tmp_path)) == ["alive", "new"]


@pytest.mark.asyncio
async def test_unreadable_lease_files_are_discarded_and_zero_means_unlimited(tmp_path: Path) -> None:
    bad = sandbox.slots_dir(tmp_path) / "pi" / "junk.json"
    bad.parent.mkdir(parents=True)
    bad.write_text("{not json", encoding="utf-8")
    assert await sandbox.try_acquire_slot(_Hc(), "pi", 1, "p1", root=tmp_path)
    assert not bad.exists()
    assert await sandbox.try_acquire_slot(_Hc(), "pi", 0, "p9", root=tmp_path)
    assert "p9" not in sandbox.slot_usage("pi", tmp_path)


@pytest.mark.asyncio
async def test_concurrent_acquires_never_exceed_the_cap(tmp_path: Path) -> None:
    hc = _Hc(live={f"p{i}" for i in range(16)})
    results = await asyncio.gather(*[sandbox.try_acquire_slot(hc, "pi", 3, f"p{i}", root=tmp_path) for i in range(16)])
    assert sum(results) == 3
    assert len(sandbox.slot_usage("pi", tmp_path)) == 3


@pytest.mark.asyncio
async def test_adopt_slot_records_a_live_pane_even_over_the_cap(tmp_path: Path) -> None:
    hc = _Hc(live={"a", "b"})
    assert await sandbox.try_acquire_slot(hc, "pi", 1, "a", root=tmp_path)
    await sandbox.adopt_slot("pi", 1, "b", root=tmp_path)  # b is already running: it counts
    assert sorted(sandbox.slot_usage("pi", tmp_path)) == ["a", "b"]
    assert not await sandbox.try_acquire_slot(hc, "pi", 1, "c", root=tmp_path)


@pytest.mark.asyncio
async def test_slot_lock_serializes_across_file_descriptors(tmp_path: Path) -> None:
    order: list[str] = []

    async def holder(tag: str) -> None:
        async with sandbox._slot_lock("pi", tmp_path):
            order.append(f"{tag}+")
            await asyncio.sleep(0.05)
            order.append(f"{tag}-")

    await asyncio.gather(holder("a"), holder("b"))
    assert order in (["a+", "a-", "b+", "b-"], ["b+", "b-", "a+", "a-"])


# --------------------------------------------------------------------------- run_interactive_node


REVIEW_OK = {"summary": "검토를 마쳤습니다.", "verdict": "pass", "findings": [], "needs_human": False, "questions": []}


@pytest.fixture
def sandbox_ok(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    checked: list[str] = []
    monkeypatch.setattr(sandbox, "check_available", lambda harness, **kw: checked.append(harness))
    return checked


def _finish_on_send(result: Path, payload: dict[str, Any] = REVIEW_OK):
    def on_send(hc: Any, pane: str, text: str) -> None:
        result.parent.mkdir(parents=True, exist_ok=True)
        result.write_text(json.dumps(payload), encoding="utf-8")

    return on_send


@pytest.mark.asyncio
async def test_sandboxed_node_wraps_the_command_and_launches_in_the_workspace(
    node: dict[str, Path], fake_hc_cls: type[Any], sandbox_ok: list[str]
) -> None:
    result = node["result"] / "feature_review_r1.json"
    hc = fake_hc_cls(on_send=_finish_on_send(result), boot_status={"app": "claude-code", "state": "idle"})
    request = _request(node)
    out = await run_interactive_node(
        "spec_issue_review", "feature_review", "prompt body", result,
        workflow_id="wf-sbx", round_num=1, cwd=node["ws"], run_dir=node["run"], hc=hc, sandbox=request, trust_settle_delay=0.0,
    )
    assert out["verdict"] == "pass"
    assert sandbox_ok == ["claude"]
    (name, cwd, command), = hc.launched
    assert name == make_pane_name("wf-sbx", "feature_review", 1)
    assert cwd == node["ws"]
    assert command[:2] == ["/usr/bin/python3", "-I"] and command[2] == str(sandbox.LAUNCHER)
    spec = json.loads(Path(command[3]).read_text(encoding="utf-8"))
    launch = ex.resolve("spec_issue_review", "claude", sandbox_home=node["home"])
    assert spec["argv"] == list(launch.argv)  # the harness argv, re-rooted under the private home
    assert str(node["home"] / ".productforge/briefs/spec_issue_review.md") in spec["argv"]
    assert spec["env"]["HOME"] == str(node["home"])
    assert str(node["prompt"].parent / "feature_review_r1.md") in {b["src"] for b in spec["binds"]}
    assert hc.prepared and hc.prepared[0].sandbox_home == node["home"]
    assert hc.killed == [name] and hc.removed == [name]
    log = json.loads((node["run"] / "launches.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert log["cwd"] == str(node["ws"]) and log["command"][:2] == ["/usr/bin/python3", "-I"]


@pytest.mark.asyncio
async def test_unavailable_sandbox_fails_closed_before_any_launch(
    node: dict[str, Path], fake_hc_cls: type[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(harness: str, **kw: Any) -> None:
        raise SandboxUnavailable("claude: no passing probe")

    monkeypatch.setattr(sandbox, "check_available", refuse)
    hc = fake_hc_cls()
    with pytest.raises(SandboxUnavailable, match="no passing probe") as err:
        await run_interactive_node(
            "spec_issue_review", "feature_review", "p", node["result"] / "r.json",
            workflow_id="wf-x", round_num=1, cwd=node["ws"], run_dir=node["run"], hc=hc, sandbox=_request(node),
        )
    assert err.value.non_retryable is True
    assert hc.launched == [] and hc.sent == []  # never an unsandboxed fallback


@pytest.mark.asyncio
async def test_setup_failure_after_the_gate_still_launches_nothing(
    node: dict[str, Path], fake_hc_cls: type[Any], sandbox_ok: list[str]
) -> None:
    (node["ws"] / "work" / ".git").write_text("gitdir: /x\n", encoding="utf-8")
    hc = fake_hc_cls()
    with pytest.raises(SandboxUnavailable, match="Git directory"):
        await run_interactive_node(
            "spec_issue_review", "feature_review", "p", node["result"] / "r.json",
            workflow_id="wf-git", round_num=1, cwd=node["ws"], run_dir=node["run"], hc=hc, sandbox=_request(node), slot=True,
            slot_root=node["root"],
        )
    assert hc.launched == []
    assert sandbox.slot_usage("claude", node["root"]) == []  # the lease taken for the launch is released


@pytest.mark.asyncio
async def test_harness_must_match_the_sandbox_request(node: dict[str, Path], fake_hc_cls: type[Any], sandbox_ok: list[str]) -> None:
    with pytest.raises(ValueError, match="differs"):
        await run_interactive_node(
            "spec_issue_review", "feature_review", "p", node["result"] / "r.json",
            workflow_id="wf-m", round_num=1, cwd=node["ws"], run_dir=node["run"], hc=fake_hc_cls(), sandbox=_request(node), harness="pi",
        )


@pytest.mark.asyncio
async def test_sandboxed_reconcile_adopts_a_valid_result_without_the_workspace(
    node: dict[str, Path], fake_hc_cls: type[Any], sandbox_ok: list[str]
) -> None:
    result = node["result"] / "feature_review_r1.json"
    result.write_text(json.dumps(REVIEW_OK), encoding="utf-8")
    request = _request(node)
    hc = fake_hc_cls()
    import shutil

    shutil.rmtree(node["ws"] / "work")  # the workspace was cleaned up after the node finished
    out = await run_interactive_node(
        "spec_issue_review", "feature_review", "p", result,
        workflow_id="wf-adopt", round_num=1, cwd=node["ws"], run_dir=node["run"], hc=hc, sandbox=request, slot=True, slot_root=node["root"],
    )
    assert out["verdict"] == "pass" and hc.launched == []


@pytest.mark.asyncio
async def test_sandboxed_reconcile_reattaches_a_live_pane_and_holds_its_slot(
    node: dict[str, Path], fake_hc_cls: type[Any], sandbox_ok: list[str]
) -> None:
    result = node["result"] / "feature_review_r1.json"
    pane = make_pane_name("wf-re", "feature_review", 1)
    calls = {"n": 0}

    def on_wait(hc: Any, p: str) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            assert sandbox.slot_usage("claude", node["root"]) == [pane]  # adopted while it ran
            result.write_text(json.dumps(REVIEW_OK), encoding="utf-8")
            hc.panes[p]["status"] = {"app": "claude-code", "state": "done"}
            hc.panes[p]["turn"] = 1

    hc = fake_hc_cls(
        initial_pane={"name": pane, "address": "t5", "state": "live", "status": {"app": "claude-code", "state": "working"}, "status_ms": 5, "turn": 0},
        on_wait=on_wait,
    )
    out = await run_interactive_node(
        "spec_issue_review", "feature_review", "p", result,
        workflow_id="wf-re", round_num=1, cwd=node["ws"], run_dir=node["run"], hc=hc, sandbox=_request(node), slot=True,
        slot_root=node["root"], trust_settle_delay=0.0,
    )
    assert out["verdict"] == "pass" and hc.launched == []
    assert sandbox.slot_usage("claude", node["root"]) == []  # released with the pane


@pytest.mark.asyncio
async def test_slot_wait_heartbeats_then_launches_once_a_slot_frees(
    node: dict[str, Path], fake_hc_cls: type[Any], sandbox_ok: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    beats: list[dict[str, Any]] = []
    monkeypatch.setattr(hc_client, "_heartbeat", lambda payload: beats.append(payload))
    result = node["result"] / "feature_review_r1.json"
    reg_max = ex.load_registry().harnesses["claude"].max_panes
    assert reg_max == 8
    # fill every claude slot with live panes owned by other nodes
    others = [f"other-{i}" for i in range(reg_max)]
    hc = fake_hc_cls(on_send=_finish_on_send(result), boot_status={"app": "claude-code", "state": "idle"})
    for name in others:
        hc.panes[name] = {"name": name, "state": "live", "status": {"state": "working"}, "turn": 1}
        sandbox._write_lease("claude", name, node["root"], {})

    freed = {"n": 0}
    real_sleep = asyncio.sleep

    async def sleep(delay: float) -> None:
        freed["n"] += 1
        if freed["n"] == 3:  # one other pane ends: its lease is now free
            hc.panes[others[0]]["state"] = "finished"
        await real_sleep(0)

    monkeypatch.setattr(hc_client.asyncio, "sleep", sleep)
    out = await run_interactive_node(
        "spec_issue_review", "feature_review", "p", result,
        workflow_id="wf-wait", round_num=1, cwd=node["ws"], run_dir=node["run"], hc=hc, sandbox=_request(node), slot=True,
        slot_root=node["root"], slot_poll=0.0, trust_settle_delay=0.0,
    )
    assert out["verdict"] == "pass"
    waits = [b for b in beats if b.get("stage") == "slot_wait"]
    assert len(waits) >= 3 and all(b["harness"] == "claude" for b in waits)
    assert len(hc.launched) == 1  # waiting launched nothing until the slot freed
    assert others[0] not in sandbox.slot_usage("claude", node["root"])


@pytest.mark.asyncio
async def test_default_path_is_unchanged_without_sandbox_or_slot(tmp_path: Path, fake_hc_cls: type[Any]) -> None:
    result = tmp_path / "run" / "results" / "feature_review_r1.json"
    hc = fake_hc_cls(on_send=_finish_on_send(result), boot_status={"app": "claude-code", "state": "idle"})
    out = await run_interactive_node(
        "spec_issue_review", "feature_review", "p", result,
        workflow_id="wf-plain", round_num=1, cwd=tmp_path, run_dir=tmp_path / "run", hc=hc,
        command=["claude", "--model", "x"], trust_settle_delay=0.0,
    )
    assert out["verdict"] == "pass"
    assert hc.launched == [(make_pane_name("wf-plain", "feature_review", 1), tmp_path, ["claude", "--model", "x"])]
    assert not (tmp_path / "run" / "sandbox-launch").exists()
    assert not sandbox.slots_dir(tmp_path).exists()


@pytest.mark.asyncio
async def test_slot_needs_a_harness_when_nothing_names_one(tmp_path: Path, fake_hc_cls: type[Any]) -> None:
    with pytest.raises(ValueError, match="needs a harness"):
        await run_interactive_node(
            "spec_issue_review", "feature_review", "p", tmp_path / "r.json",
            workflow_id="wf-s", round_num=1, cwd=tmp_path, run_dir=tmp_path / "run", hc=fake_hc_cls(),
            command=["x"], slot=True,
        )


# --------------------------------------------------------------------------- the real namespaces


NS_REASON = sandbox.namespaces_available()
needs_namespaces = pytest.mark.skipif(NS_REASON is not None, reason=f"user+mount+PID namespaces unavailable: {NS_REASON}")


def _run_escape_checks(tmp_path: Path, *, expose_canary: bool = False) -> list[dict[str, Any]]:
    """Enter the sandbox with the system python and run the shipped escape checks inside it."""
    work = tmp_path / "w"
    ws, home, results = work / "ws", work / "home", work / "ws" / "result"
    outside = work / "outside"
    for d in (ws / "work", ws / "ctx", results, home, outside / ".git", outside / "plain", work / "ws2"):
        d.mkdir(parents=True)
    (ws / "work" / "F-01.md").write_text("# f\n", encoding="utf-8")
    (ws / "ctx" / "contracts.md").write_text("# c\n", encoding="utf-8")
    (outside / "plain" / "secret.txt").write_text("canary\n", encoding="utf-8")
    (outside / ".git" / "HEAD").write_text("ref\n", encoding="utf-8")
    (work / "ws2" / "other.md").write_text("other\n", encoding="utf-8")
    secret = outside / "plain" / "secret.txt"
    os.symlink(str(secret), ws / "ctx" / "link_abs")
    os.symlink("../../outside/plain/secret.txt", ws / "ctx" / "link_rel")
    os.symlink(str(work / "ws2" / "other.md"), ws / "ctx" / "link_other_ws")
    os.symlink("contracts.md", ws / "ctx" / "link_inside")
    extra = (outside / "plain",) if expose_canary else ()
    request = SandboxRequest(workspace=ws, harness="claude", home=home, writable=(ws / "work", results), readonly_extra=extra)
    checker = ws / "ctx" / "escape_checks.py"
    checker.write_text(sandbox.ESCAPE_CHECKS, encoding="utf-8")
    report = results / "escape.json"
    params = sandbox.probe_params(
        request, _profile(), repo=Path(os.path.realpath(repo_root())), report=report,
        canaries={"outside_secret": secret, "outside_git": outside / ".git", "other_workspace": work / "ws2" / "other.md"},
        links_blocked=[ws / "ctx" / "link_abs", ws / "ctx" / "link_rel", ws / "ctx" / "link_other_ws"],
        links_ok=[ws / "ctx" / "link_inside"], readable=[ws / "work" / "F-01.md", ws / "ctx" / "contracts.md"],
    )
    (ws / "ctx" / "params.json").write_text(json.dumps(params), encoding="utf-8")
    spec = sandbox.build_spec(
        request, _profile(), [sandbox.SYSTEM_PYTHON, "-I", str(checker), str(ws / "ctx" / "params.json")],
        prompt_file=None, result_dir=results, root_dir=work / "root",
    )
    (work / "root").mkdir()
    spec["tty"] = False
    spec_path = work / "spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    env = dict(os.environ)
    env.update({"HC_TERMINAL_ID": "t1", "SSH_AUTH_SOCK": "/tmp/agent", "GH_TOKEN": "x", "GITHUB_TOKEN": "y"})
    done = subprocess.run(sandbox.wrap_command(spec_path), capture_output=True, text=True, timeout=60, env=env, check=False)
    assert done.returncode == 0, done.stderr
    assert not (ws / "ctx" / ".pfsbx-write-test").exists() and not (ws / ".pfsbx-write-test").exists()
    return json.loads(report.read_text(encoding="utf-8"))["checks"]


@needs_namespaces
def test_real_namespace_blocks_every_escape(tmp_path: Path) -> None:
    checks = _run_escape_checks(tmp_path)
    failed = [c for c in checks if not c["ok"]]
    assert not failed, failed
    names = {c["name"] for c in checks}
    assert {"uid_not_root", "env_scrubbed", "no_capabilities", "mount_denied", "pid_namespace", "dotdot_repo"} <= names
    # Symlinks that leave the workspace (absolute, relative, to another workspace) are dead ends.
    assert {"symlink_blocked:link_abs", "symlink_blocked:link_rel", "symlink_blocked:link_other_ws"} <= names


@needs_namespaces
def test_real_namespace_checks_detect_an_exposed_path(tmp_path: Path) -> None:
    """Negative control: a path that is bound into the sandbox must make the checks fail."""
    failed = {c["name"] for c in _run_escape_checks(tmp_path, expose_canary=True) if not c["ok"]}
    assert "hidden:outside_secret" in failed


@needs_namespaces
def test_real_namespace_refuses_to_start_when_setup_fails(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    spec = {
        "root": str(root), "cwd": "/", "argv": ["/bin/true"], "env": {"PATH": "/usr/bin:/bin"},
        "binds": [{"src": "/usr"}, {"src": str(tmp_path / "does-not-exist")}],
        "symlinks": [{"dst": "/bin", "target": "usr/bin"}],
    }
    marker = tmp_path / "ran"
    spec["argv"] = ["/bin/sh", "-c", f"echo ran > {marker}"]
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    done = subprocess.run([sandbox.SYSTEM_PYTHON, "-I", str(sandbox.LAUNCHER), str(path)], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 125 and "nothing was started" in done.stderr
    assert not marker.exists()


def test_launcher_is_standalone_stdlib_only() -> None:
    text = sandbox.LAUNCHER.read_text(encoding="utf-8")
    imports = {line.split()[1].split(".")[0] for line in text.splitlines() if line.startswith(("import ", "from "))}
    assert imports <= {"__future__", "ctypes", "errno", "json", "os", "signal", "sys"}
    assert "productforge" not in text
