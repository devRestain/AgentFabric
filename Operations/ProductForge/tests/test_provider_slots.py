"""Provider slots (per-harness leases) and their use by `run_interactive_node(..., slot=True)`.

Everything here is offline (fake hc, tmp dirs).
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from operationkit.limits import Decision

from productforge import executors as ex
from productforge import hc_client
from productforge import provider_slots as slots
from productforge.hc_client import append_launch_log, make_pane_name, run_interactive_node
from spec_tree import DEMO_TERMS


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
async def test_projects_count_their_slots_separately(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(slots, "_project", "")
    hc = _Hc(live={"alpha-pane", "beta-pane"})
    slots.use_project("alpha")
    assert await slots.try_acquire_slot(hc, "claude", 1, "alpha-pane", root=tmp_path)
    assert not await slots.try_acquire_slot(hc, "claude", 1, "other-pane", root=tmp_path)
    slots.use_project("beta")
    assert await slots.try_acquire_slot(hc, "claude", 1, "beta-pane", root=tmp_path)
    assert slots.slot_usage("claude", tmp_path) == ["beta-pane"]
    # They share one provider account, so earlier turns of every project count as ahead.
    assert await slots.slots_ahead(hc, "claude", "beta-pane", root=tmp_path) == 1
    hc.live.discard("alpha-pane")
    hc.finished.add("alpha-pane")
    assert await slots.slots_ahead(hc, "claude", "beta-pane", root=tmp_path) == 0


@pytest.mark.asyncio
async def test_slots_enforce_max_panes_and_are_idempotent_per_pane(tmp_path: Path) -> None:
    hc = _Hc(live={"p1", "p2"})
    assert await slots.try_acquire_slot(hc, "pi", 2, "p1", root=tmp_path)
    assert await slots.try_acquire_slot(hc, "pi", 2, "p1", root=tmp_path)  # same pane: still one lease
    assert await slots.try_acquire_slot(hc, "pi", 2, "p2", root=tmp_path)
    assert not await slots.try_acquire_slot(hc, "pi", 2, "p3", root=tmp_path)  # both leases are live panes
    assert sorted(slots.slot_usage("pi", tmp_path)) == ["p1", "p2"]
    assert await slots.try_acquire_slot(hc, "claude", 1, "p3", root=tmp_path)  # slots are per harness
    slots.release_slot("pi", "p1", root=tmp_path)
    assert await slots.try_acquire_slot(hc, "pi", 2, "p3", root=tmp_path)


@pytest.mark.asyncio
async def test_a_lease_is_free_when_its_pane_is_not_live(tmp_path: Path) -> None:
    hc = _Hc(live={"alive"}, finished={"done"})
    for pane in ("alive", "done", "gone"):
        slots._write_lease("pi", pane, tmp_path, {})
    # the finished pane frees its slot at once; the pane that does not exist yet is still launching
    assert sorted(slots.slot_usage("pi", tmp_path)) == ["alive", "done", "gone"]
    assert not await slots.try_acquire_slot(hc, "pi", 2, "new", root=tmp_path)
    assert sorted(slots.slot_usage("pi", tmp_path)) == ["alive", "gone"]
    # a stale lease (no pane, older than the launch grace) is reclaimed
    lease = slots.slots_dir(tmp_path) / "pi" / "gone.json"
    data = json.loads(lease.read_text(encoding="utf-8"))
    data["acquired_at"] = time.time() - 10_000
    lease.write_text(json.dumps(data), encoding="utf-8")
    assert await slots.try_acquire_slot(hc, "pi", 2, "new", root=tmp_path)
    assert sorted(slots.slot_usage("pi", tmp_path)) == ["alive", "new"]


@pytest.mark.asyncio
async def test_unreadable_lease_files_are_discarded_and_zero_means_unlimited(tmp_path: Path) -> None:
    bad = slots.slots_dir(tmp_path) / "pi" / "junk.json"
    bad.parent.mkdir(parents=True)
    bad.write_text("{not json", encoding="utf-8")
    assert await slots.try_acquire_slot(_Hc(), "pi", 1, "p1", root=tmp_path)
    assert not bad.exists()
    assert await slots.try_acquire_slot(_Hc(), "pi", 0, "p9", root=tmp_path)
    assert "p9" not in slots.slot_usage("pi", tmp_path)


@pytest.mark.asyncio
async def test_concurrent_acquires_never_exceed_the_cap(tmp_path: Path) -> None:
    hc = _Hc(live={f"p{i}" for i in range(16)})
    results = await asyncio.gather(*[slots.try_acquire_slot(hc, "pi", 3, f"p{i}", root=tmp_path) for i in range(16)])
    assert sum(results) == 3
    assert len(slots.slot_usage("pi", tmp_path)) == 3


@pytest.mark.asyncio
async def test_adopt_slot_records_a_live_pane_even_over_the_cap(tmp_path: Path) -> None:
    hc = _Hc(live={"a", "b"})
    assert await slots.try_acquire_slot(hc, "pi", 1, "a", root=tmp_path)
    await slots.adopt_slot("pi", 1, "b", root=tmp_path)  # b is already running: it counts
    assert sorted(slots.slot_usage("pi", tmp_path)) == ["a", "b"]
    assert not await slots.try_acquire_slot(hc, "pi", 1, "c", root=tmp_path)


@pytest.mark.asyncio
async def test_slot_lock_serializes_across_file_descriptors(tmp_path: Path) -> None:
    order: list[str] = []

    async def holder(tag: str) -> None:
        async with slots._slot_lock("pi", tmp_path):
            order.append(f"{tag}+")
            await asyncio.sleep(0.05)
            order.append(f"{tag}-")

    await asyncio.gather(holder("a"), holder("b"))
    assert order in (["a+", "a-", "b+", "b-"], ["b+", "b-", "a+", "a-"])


# --------------------------------------------------------------------------- run_interactive_node


REVIEW_OK = {"summary": "검토를 마쳤습니다.", "verdict": "pass", "findings": [], "needs_human": False, "questions": []}


@pytest.fixture
def node(tmp_path: Path) -> dict[str, Path]:
    ws = tmp_path / "node" / "ws"
    (ws / "result").mkdir(parents=True)
    return {"ws": ws, "result": ws / "result", "root": tmp_path / "root", "run": tmp_path / "run"}


def _finish_on_send(result: Path, payload: dict[str, Any] = REVIEW_OK):
    def on_send(hc: Any, pane: str, text: str) -> None:
        result.parent.mkdir(parents=True, exist_ok=True)
        result.write_text(json.dumps(payload), encoding="utf-8")

    return on_send


@pytest.mark.asyncio
async def test_node_launches_the_registry_argv_in_the_given_folder(node: dict[str, Path], fake_hc_cls: type[Any]) -> None:
    result = node["result"] / "feature_review_r1.json"
    hc = fake_hc_cls(on_send=_finish_on_send(result), boot_status={"app": "claude-code", "state": "idle"})
    out = await run_interactive_node(
        "spec_issue_review", "feature_review", "prompt body", result,
        terms=DEMO_TERMS, workflow_id="wf-plain", round_num=1, cwd=node["ws"], run_dir=node["run"], hc=hc, check_files=False,
        trust_settle_delay=0.0,
    )
    assert out["verdict"] == "pass"
    (name, cwd, command), = hc.launched
    assert name == make_pane_name("wf-plain", "feature_review", 1)
    assert cwd == node["ws"]
    assert command == list(ex.resolve("spec_issue_review", terms=DEMO_TERMS).argv)  # exactly the registry argv, no wrapper
    assert hc.prepared and hc.prepared[0].role == "spec_issue_review"
    assert hc.killed == [name] and hc.removed == [name]
    log = json.loads((node["run"] / "launches.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert log["cwd"] == str(node["ws"]) and log["command"] == command
    assert not slots.slots_dir(node["root"]).exists()  # no slot without slot=True


@pytest.mark.asyncio
async def test_reconcile_adopts_a_valid_result_and_frees_the_slot(
    node: dict[str, Path], fake_hc_cls: type[Any]
) -> None:
    result = node["result"] / "feature_review_r1.json"
    result.write_text(json.dumps(REVIEW_OK), encoding="utf-8")
    pane = make_pane_name("wf-adopt", "feature_review", 1)
    slots._write_lease("claude", pane, node["root"], {})
    node["run"].mkdir(exist_ok=True)
    append_launch_log(node["run"] / "launches.jsonl", pane=pane, attempt=1, workflow_id="wf-adopt", node="feature_review", round_num=1,
                      role="spec_issue_review", command=["x"], cwd=node["ws"], terms=DEMO_TERMS.digest)
    hc = fake_hc_cls()
    out = await run_interactive_node(
        "spec_issue_review", "feature_review", "p", result,
        terms=DEMO_TERMS, workflow_id="wf-adopt", round_num=1, cwd=node["ws"], run_dir=node["run"], hc=hc, slot=True, slot_root=node["root"],
        check_files=False,
    )
    assert out["verdict"] == "pass" and hc.launched == []
    assert slots.slot_usage("claude", node["root"]) == []


@pytest.mark.asyncio
async def test_reconcile_reattaches_a_live_pane_and_holds_its_slot(
    node: dict[str, Path], fake_hc_cls: type[Any]
) -> None:
    result = node["result"] / "feature_review_r1.json"
    pane = make_pane_name("wf-re", "feature_review", 1)
    calls = {"n": 0}

    def on_wait(hc: Any, p: str) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            assert slots.slot_usage("claude", node["root"]) == [pane]  # adopted while it ran
            result.write_text(json.dumps(REVIEW_OK), encoding="utf-8")
            hc.panes[p]["status"] = {"app": "claude-code", "state": "done"}
            hc.panes[p]["turn"] = 1

    node["run"].mkdir(exist_ok=True)
    append_launch_log(node["run"] / "launches.jsonl", pane=pane, attempt=1, workflow_id="wf-re", node="feature_review", round_num=1,
                      role="spec_issue_review", command=["x"], cwd=node["ws"], terms=DEMO_TERMS.digest)
    hc = fake_hc_cls(
        initial_pane={"name": pane, "address": "t5", "state": "live", "status": {"app": "claude-code", "state": "working"}, "status_ms": 5, "turn": 0},
        on_wait=on_wait,
    )
    out = await run_interactive_node(
        "spec_issue_review", "feature_review", "p", result,
        terms=DEMO_TERMS, workflow_id="wf-re", round_num=1, cwd=node["ws"], run_dir=node["run"], hc=hc, slot=True,
        slot_root=node["root"], trust_settle_delay=0.0, check_files=False,
    )
    assert out["verdict"] == "pass" and hc.launched == []
    assert slots.slot_usage("claude", node["root"]) == []  # released with the pane


@pytest.mark.asyncio
async def test_launch_failure_releases_the_lease(
    node: dict[str, Path], fake_hc_cls: type[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    hc = fake_hc_cls()

    async def boom(name: str, cwd: Path, command: list[str]) -> dict[str, Any]:
        raise RuntimeError("hc run failed")

    monkeypatch.setattr(hc, "run_bg", boom)
    with pytest.raises(RuntimeError, match="hc run failed"):
        await run_interactive_node(
            "spec_issue_review", "feature_review", "p", node["result"] / "r.json",
            terms=DEMO_TERMS, workflow_id="wf-x", round_num=1, cwd=node["ws"], run_dir=node["run"], hc=hc, slot=True, slot_root=node["root"],
            check_files=False,
        )
    assert slots.slot_usage("claude", node["root"]) == []


@pytest.mark.asyncio
async def test_slot_wait_heartbeats_then_launches_once_a_slot_frees(
    node: dict[str, Path], fake_hc_cls: type[Any], monkeypatch: pytest.MonkeyPatch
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
        slots._write_lease("claude", name, node["root"], {})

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
        terms=DEMO_TERMS, workflow_id="wf-wait", round_num=1, cwd=node["ws"], run_dir=node["run"], hc=hc, slot=True,
        slot_root=node["root"], slot_poll=0.0, trust_settle_delay=0.0, check_files=False,
    )
    assert out["verdict"] == "pass"
    waits = [b for b in beats if b.get("stage") == "slot_wait"]
    assert len(waits) >= 3 and all(b["harness"] == "claude" for b in waits)
    assert len(hc.launched) == 1  # waiting launched nothing until the slot freed
    assert others[0] not in slots.slot_usage("claude", node["root"])


@pytest.mark.asyncio
async def test_default_path_without_slot_takes_no_lease(tmp_path: Path, fake_hc_cls: type[Any]) -> None:
    result = tmp_path / "run" / "results" / "feature_review_r1.json"
    hc = fake_hc_cls(on_send=_finish_on_send(result), boot_status={"app": "claude-code", "state": "idle"})
    out = await run_interactive_node(
        "spec_issue_review", "feature_review", "p", result,
        terms=DEMO_TERMS, workflow_id="wf-plain", round_num=1, cwd=tmp_path, run_dir=tmp_path / "run", hc=hc,
        command=["claude", "--model", "x"], trust_settle_delay=0.0, check_files=False,
    )
    assert out["verdict"] == "pass"
    assert hc.launched == [(make_pane_name("wf-plain", "feature_review", 1), tmp_path, ["claude", "--model", "x"])]
    assert not slots.slots_dir(tmp_path).exists()


@pytest.mark.asyncio
async def test_slot_needs_a_harness_when_nothing_names_one(tmp_path: Path, fake_hc_cls: type[Any]) -> None:
    with pytest.raises(ValueError, match="needs a harness"):
        await run_interactive_node(
            "spec_issue_review", "feature_review", "p", tmp_path / "r.json",
            terms=DEMO_TERMS, workflow_id="wf-s", round_num=1, cwd=tmp_path, run_dir=tmp_path / "run", hc=fake_hc_cls(),
            command=["x"], slot=True,
        )


@pytest.mark.asyncio
async def test_a_turn_waits_for_earlier_turns_or_reports_the_reset(tmp_path: Path, fake_hc_cls, monkeypatch) -> None:
    monkeypatch.setattr(slots, "_project", "demo")
    now = datetime.now(UTC)
    blocked = Decision("wait", None, now + timedelta(hours=3), (), now)
    hc = fake_hc_cls(boot_status={"app": "claude-code", "state": "idle"})
    result, seen = tmp_path / "result.json", []
    other = await hc.run_bg("other", tmp_path, ["x"])
    assert await slots.try_acquire_slot(hc, "claude", 4, other["name"], root=tmp_path)

    async def room(ahead: int) -> Decision:
        seen.append(ahead)
        if len(seen) == 2:
            hc.panes["other"]["state"] = "finished"
        return blocked if len(seen) < 3 else Decision("allow", "x", None, (), now)

    send = hc.send

    async def answer(pane, *args, **kwargs):
        result.write_text(json.dumps({"verdict": "pass", "summary": "검토했습니다.", "findings": [], "needs_human": False,
                                      "questions": []}))
        return await send(pane, *args, **kwargs)

    hc.send = answer

    async def run(name: str):
        return await run_interactive_node(
            "spec_issue_review", "feature_review", "Review", result, terms=DEMO_TERMS, workflow_id=name, round_num=1, cwd=tmp_path,
            run_dir=tmp_path / name, command=["fake"], harness="claude", hc=hc, slot=True, slot_root=tmp_path,
            slot_poll=0, turn_usage=room)

    assert (await run("waits"))["verdict"] == "pass"
    assert seen == [1, 1, 0]
    result.unlink()
    seen.clear()
    with pytest.raises(hc_client.ProviderLimitError) as limited:
        await run("alone")
    assert limited.value.reset == timedelta(hours=3) and seen == [0]
    assert len(hc.launched) == 2 and not slots.slot_usage("claude", tmp_path)[1:]


@pytest.mark.asyncio
async def test_a_lost_feature_closes_its_panes_and_frees_their_slots(tmp_path, fake_hc_cls):
    from productforge.spec_feature_nodes import close_feature_panes, node_workspace

    hc, mine, other = fake_hc_cls(), "pf.demo.b1.r1.s1.feature.auth.n3", "pf.demo.b1.r1.s1.feature.search.n4"
    panes = []
    for workflow_id, node, number in ((mine, "detail", 1), (mine, "fix", 2), (other, "fix", 1)):
        ws = node_workspace(workflow_id, node, number, root=tmp_path)
        ws.root.mkdir(parents=True)
        ws.root.with_name(f"{ws.root.name}.pin.json").write_text("{}")
        panes.append(ws.pane)
    for pane in panes[1:]:  # the Detail pane is already gone
        await hc.run_bg(pane, tmp_path, ["fake"])
        assert await slots.try_acquire_slot(hc, "pi", 4, pane, root=tmp_path)
    await close_feature_panes(mine, hc=hc, root=tmp_path)
    assert hc.killed == hc.removed == [panes[1]] and list(hc.panes) == [panes[2]]
    assert slots.slot_usage("pi", tmp_path) == [panes[2]]

    async def stays(pane):
        return None

    hc.kill = hc.rm = stays
    with pytest.raises(RuntimeError, match=panes[2]):
        await close_feature_panes(other, hc=hc, root=tmp_path)
