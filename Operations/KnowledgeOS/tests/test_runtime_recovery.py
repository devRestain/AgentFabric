"""Timeout regressions using only the disposable Owner and worker-local Temporal server."""

from __future__ import annotations

import asyncio
import sys
import threading
import time

import numpy as np
import pytest
from temporalio.client import Client

from conftest import conforming_note
from knowledgeos import temporal_runtime
from knowledgeos.engine import Engine

CAPTURE = "00_Inbox/Timeout capture.md"
RUNTIME = {"activity_timeout_seconds": 2}


def _work(kos, receipt):
    status, work = kos.get(f"/api/works/{receipt['work_id']}")
    assert status == 200
    return work


def _delay(monkeypatch, operation, seconds):
    original = Engine._dispatch
    calls = []

    def dispatch(engine, payload):
        if payload["operation"] == operation:
            calls.append(payload["phase_id"])
            time.sleep(seconds)
        return original(engine, payload)

    monkeypatch.setattr(Engine, "_dispatch", dispatch)
    return calls


def test_recover_completed_commit_uses_durable_done(make_kos, vault, monkeypatch):
    """T1: simulate the receipt winning the old timeout race; do not repeat the commit."""
    vault.write(CAPTURE, "A capture without frontmatter.\n")
    calls = _delay(monkeypatch, "commit", 2.6)
    kos = make_kos(settings={"runtime": RUNTIME})
    # Deliberately disable both fences for this historical receipt race, not other tests.
    monkeypatch.setattr(kos.owner.engine.runtime, "assert_activity_current", lambda: None)
    receipt = kos.run("standardize.batch", {"path": CAPTURE, "apply": True})
    work = _work(kos, receipt)
    committed = work["runtime"]["phases"]["commit.0"]["result"]["done"]
    assert receipt["status"] == committed["status"] == "completed", receipt
    assert receipt["outcome"] == committed["outcome"]
    assert calls == ["commit.0"]
    assert kos.get("/api/unknowns")[1] == []


def test_recover_precommit_timeout_fails_without_unknown_or_vault_write(make_kos, vault, monkeypatch):
    """T2: a fenced composition has no commit or unresolved dispatch left to reconcile."""
    vault.write(CAPTURE, "A capture without frontmatter.\n")
    before = vault.snapshot()
    calls = _delay(monkeypatch, "compose", 2.6)
    kos = make_kos(settings={"runtime": RUNTIME})
    receipt = kos.run("standardize.batch", {"path": CAPTURE, "apply": True})
    assert receipt["status"] == "failed", receipt
    assert "nothing written" in receipt["notice"].lower(), receipt
    assert calls == ["s0.compose"]
    assert vault.snapshot() == before
    assert kos.get("/api/unknowns")[1] == []
    phases = _work(kos, receipt)["runtime"]["phases"]
    assert phases["s0.compose"]["state"] == "fenced"
    assert "commit.0" not in phases


def test_recover_waits_across_multiple_activity_windows(make_kos, vault, monkeypatch):
    """T4: recovery must not fail the Workflow while a timed-out dispatch holds its lock."""
    vault.write(CAPTURE, "A capture without frontmatter.\n")
    before = vault.snapshot()
    calls = _delay(monkeypatch, "compose", 5.0)
    kos = make_kos(settings={"runtime": RUNTIME})
    receipt = kos.run("standardize.batch", {"path": CAPTURE, "apply": True})
    assert receipt["status"] == "failed", receipt
    assert "nothing written" in receipt["notice"].lower(), receipt
    assert "Workflow execution failed" not in receipt["notice"], receipt
    assert calls == ["s0.compose"]
    assert vault.snapshot() == before
    assert kos.get("/api/unknowns")[1] == []


def test_recover_abandons_live_intent_once_with_nonempty_phases(make_kos, vault, monkeypatch):
    """T3/T4: bounded recovery retains a genuinely live intent instead of re-running it."""
    vault.write(CAPTURE, "A capture without frontmatter.\n")
    before = vault.snapshot()
    entered, release = threading.Event(), threading.Event()
    original = Engine._dispatch
    calls = []

    def dispatch(engine, payload):
        if payload["operation"] == "compose":
            calls.append(payload["phase_id"])
            entered.set()
            assert release.wait(30), "test did not release the abandoned dispatch"
        return original(engine, payload)

    monkeypatch.setattr(Engine, "_dispatch", dispatch)
    kos = make_kos(settings={"runtime": RUNTIME})
    try:
        status, admitted = kos.submit("standardize.batch", {"path": CAPTURE, "apply": True})
        assert status == 202 and entered.wait(10)
        receipt = kos.wait(admitted["request_id"], timeout=20)
        assert receipt["status"] == "unknown", receipt
        unknowns = kos.get("/api/unknowns")[1]
        matching = [row for row in unknowns if row["ref"].get("work_id") == receipt["work_id"]]
        assert len(matching) == 1, unknowns
        assert matching[0]["ref"]["phases"] == ["s0.compose"]
        assert calls == ["s0.compose"]
        assert vault.snapshot() == before
    finally:
        release.set()


def test_injected_suspend_clock_fences_commit_receipt(make_kos, vault, monkeypatch):
    """T5: advancing the suspend-aware clock, without sleeping, prevents Vault effects."""
    vault.write(CAPTURE, "A capture without frontmatter.\n")
    before = vault.snapshot()
    now = [time.monotonic()]
    monkeypatch.setattr(temporal_runtime, "awake_clock", lambda: now[0], raising=False)
    original = Engine._dispatch

    def dispatch(engine, payload):
        if payload["operation"] == "commit":
            now[0] += 1000
        return original(engine, payload)

    monkeypatch.setattr(Engine, "_dispatch", dispatch)
    kos = make_kos(settings={"runtime": RUNTIME})
    receipt = kos.run("standardize.batch", {"path": CAPTURE, "apply": True})
    assert receipt["status"] == "failed", receipt
    assert vault.snapshot() == before
    commit = _work(kos, receipt)["runtime"]["phases"]["commit.0"]
    assert commit["state"] == "fenced" and "result" not in commit
    assert commit["fenced_at"] and commit["reason"]
    assert kos.get("/api/unknowns")[1] == []


def test_server_timeout_fences_vault_even_when_worker_clock_stands_still(make_kos, vault, monkeypatch):
    """T5: local deadline/cancellation alone cannot observe a server-ahead timeout."""
    vault.write(CAPTURE, "A capture without frontmatter.\n")
    before = vault.snapshot()
    monkeypatch.setattr(temporal_runtime, "awake_clock", lambda: 100.0, raising=False)
    original = Engine._dispatch

    def dispatch(engine, payload):
        if payload["operation"] == "commit":
            # Also keep the old local fence open, so the baseline exposes its missing server fence.
            temporal_runtime._WINDOW.deadline = float("inf")
            time.sleep(2.6)
        return original(engine, payload)

    monkeypatch.setattr(Engine, "_dispatch", dispatch)
    kos = make_kos(settings={"runtime": RUNTIME})
    receipt = kos.run("standardize.batch", {"path": CAPTURE, "apply": True})
    assert vault.snapshot() == before
    assert receipt["status"] == "failed", receipt
    assert _work(kos, receipt)["runtime"]["phases"]["commit.0"]["state"] == "fenced"
    assert kos.get("/api/unknowns")[1] == []


def test_server_timeout_fences_embedding_after_provider_returns(make_kos, vault, monkeypatch):
    """T5: a delayed embedding response may not commit vectors after server timeout."""
    vault.write(CAPTURE, conforming_note("capture", "unprocessed"))
    before = vault.snapshot()
    monkeypatch.setattr(temporal_runtime, "awake_clock", lambda: 100.0, raising=False)
    kos = make_kos(settings={"runtime": RUNTIME, "C3": {"semantic": {
        "ollama_url": "http://127.0.0.1:1", "model": "scripted", "timeout_seconds": 0.1}}})
    store = kos.owner.index.semantic_backend
    calls = []

    def embed(texts):
        calls.append(texts)
        temporal_runtime._WINDOW.deadline = float("inf")
        time.sleep(2.6)
        return np.ones((len(texts), 2), dtype=np.float32)

    monkeypatch.setattr(store.client, "embed", embed)
    receipt = kos.run("index.embed", {})
    assert len(calls) == 1
    assert not (store.root / "manifest.json").exists()
    assert list((store.root / "vectors").glob("*.npy")) == []
    assert vault.snapshot() == before
    assert receipt["status"] == "failed", receipt
    assert _work(kos, receipt)["runtime"]["phases"]["commit.0"]["state"] == "fenced"
    assert kos.get("/api/unknowns")[1] == []


def test_action_recovery_waits_without_workflow_failure_or_replay(make_kos, vault, monkeypatch, temporal_settings):
    """Action recovery keeps its conservative unknown policy but must finish its Workflow."""
    vault.write(CAPTURE, "A capture without frontmatter.\n")
    kos = make_kos(settings={"runtime": RUNTIME})
    preview = kos.run("standardize.preview", {"paths": [CAPTURE]})
    before = vault.snapshot()
    calls = _delay(monkeypatch, "action", 5.0)
    receipt = kos.run("standardize.confirm", {"preview_id": preview["outcome"]["preview_id"]})
    assert receipt["status"] == "unknown", receipt
    assert len(calls) == 1
    assert vault.snapshot() == before
    actions = [row for row in kos.owner.store.list("actions") if row.get("request_id") == receipt["request_id"]]
    assert len(actions) == 1 and actions[0]["state"] == "unknown"
    unknowns = [row for row in kos.get("/api/unknowns")[1] if row["kind"] == "action"]
    assert len(unknowns) == 1

    async def describe():
        client = await Client.connect(temporal_settings["address"], namespace=temporal_settings["namespace"])
        workflow_id = _work(kos, receipt)["runtime"]["workflow_id"] + ":" + actions[0]["action_id"]
        return await client.get_workflow_handle(workflow_id).describe()

    assert asyncio.run(describe()).status.name == "COMPLETED"


@pytest.mark.parametrize(("platform", "clock_name"), [("linux", "CLOCK_BOOTTIME"), ("darwin", "CLOCK_MONOTONIC")])
def test_awake_clock_uses_suspend_inclusive_platform_clock(monkeypatch, platform, clock_name):
    """T6: clock selection must request the suspend-inclusive OS clock, not monotonic()."""
    observed = []
    clock_id = getattr(time, clock_name)
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(time, "clock_gettime", lambda chosen: observed.append(chosen) or 123.5)
    assert temporal_runtime.awake_clock() == 123.5
    assert observed == [clock_id]
