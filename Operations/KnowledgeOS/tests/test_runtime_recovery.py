"""Timeout regressions using only the disposable Owner and worker-local Temporal server."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from conftest import conforming_note, enhance_scripts, manager_script, replay_work
from test_c11_surfaces import wait_until
from temporalio import activity
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.client import Client
from temporalio.exceptions import ActivityError, ApplicationError
from temporalio.service import RPCError, RPCStatusCode

from knowledgeos import semantic, temporal_runtime, temporal_workflow
from knowledgeos.capabilities import c2_standardize, c12_daily
from knowledgeos.engine import EffectContext, Engine
from knowledgeos.roles import RoleOutcomeUnknown
from knowledgeos.runtime_clock import DispatchFenced

CAPTURE = "00_Inbox/Timeout capture.md"
IDEA = "40_Knowledge/Ideas/Timeout idea.md"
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


def _unresolved_receipt(work, phase_id):
    phase = work["runtime"]["phases"][phase_id]
    receipt = phase["receipt"]
    assert receipt["outcome"] == "outcome_unknown"
    assert work["run_record"]["unresolved_effect_ids"] == [phase["intent"]["effect_id"]] == [receipt["effect_id"]]
    return receipt


def _wait_for_phase(kos, receipt, phase_id, state="fenced"):
    def observed():
        work = _work(kos, receipt)
        return work if work["runtime"]["phases"][phase_id]["state"] == state else None

    return wait_until(observed)


@pytest.mark.parametrize(("operation", "phase_id", "late_state"), [
    ("compose", "s0.compose", "fenced"), ("compose", "s0.compose", "completed"),
    ("commit", "commit.0", "fenced"), ("evaluate_model", "s0.evaluate_model", "fenced"),
])
def test_recover_abandons_live_intent_once_with_nonempty_phases(
        make_kos, vault, runner, monkeypatch, operation, phase_id, late_state):
    """Bounded recovery retains a live intent and its receipt even after the original returns."""
    if operation == "evaluate_model":
        vault.write(IDEA, conforming_note("idea", "seed"))
        enhance_scripts(runner, graph=("retriever", "synthesizer"))
        command, params = "enhance", {"mode": "develop", "path": IDEA}
    else:
        vault.write(CAPTURE, "A capture without frontmatter.\n")
        command, params = "standardize.batch", {"path": CAPTURE, "apply": True}
    before = vault.snapshot()
    entered, release = threading.Event(), threading.Event()
    original = Engine._dispatch
    calls = []

    def block():
        calls.append(activity.info().activity_id)
        entered.set()
        assert release.wait(40), "test did not release the abandoned dispatch"

    def dispatch(engine, payload):
        if payload["operation"] == operation and operation != "evaluate_model":
            block()
            if late_state == "completed":
                return {"accepted_digest": "irrelevant-late-result"}
        return original(engine, payload)

    def hung_eval(session):
        session.context["role_prompt"]()
        block()
        raise RoleOutcomeUnknown("late evaluation loss must not overwrite the retained assessment")

    runner.script("eval_officer", hung_eval)
    monkeypatch.setattr(Engine, "_dispatch", dispatch)
    kos = make_kos(settings={"runtime": RUNTIME})
    if late_state == "completed":
        runtime = kos.owner.engine.runtime
        check = runtime.assert_activity_current

        def fence():
            # Model the gap after a successful fence check but before writing a phase row.
            if activity.in_activity() and activity.info().activity_id == phase_id and release.is_set():
                return
            check()

        monkeypatch.setattr(runtime, "assert_activity_current", fence)
    try:
        status, admitted = kos.submit(command, params)
        assert status == 202 and entered.wait(10)
        receipt = kos.wait(admitted["request_id"], timeout=25)
        assert receipt["status"] == "unknown", receipt
        recovery_receipt = _unresolved_receipt(_work(kos, receipt), phase_id)
    finally:
        release.set()
    work = _wait_for_phase(kos, receipt, phase_id, late_state)
    assert work["status"] == "unknown" and _unresolved_receipt(work, phase_id) == recovery_receipt
    if operation == "evaluate_model":
        assert work["segments"][0]["evaluation"]["judgments"]
    [unknown] = kos.get("/api/unknowns")[1]
    assert unknown["kind"] == "runtime_phase" and unknown["ref"]["phases"] == [phase_id]
    assert calls == [phase_id] and vault.snapshot() == before


def test_abandoned_producer_closes_graph_before_settling_without_another_recovery(make_kos, vault, runner):
    vault.write(IDEA, conforming_note("idea", "seed"))
    before = vault.snapshot()
    enhance_scripts(runner, graph=("retriever", "synthesizer"))
    entered, release = threading.Event(), threading.Event()

    def hung(session):
        session.context["role_prompt"]()
        entered.set()
        assert release.wait(40), "test did not release the abandoned producer"

    runner.script("synthesizer", hung)
    kos = make_kos(settings={"runtime": RUNTIME})
    try:
        status, submitted = kos.submit("enhance", {"mode": "develop", "path": IDEA})
        assert status == 202 and entered.wait(10)
        receipt = kos.wait(submitted["request_id"], timeout=25)
        assert receipt["status"] == "unknown", receipt
        work = _work(kos, receipt)
        [unknown] = kos.get("/api/unknowns")[1]
        assert unknown["kind"] == "runtime_phase"
        [phase_id] = unknown["ref"]["phases"]
        assert ".produce.synthesizer." in phase_id and work["runtime"]["phases"][phase_id]["state"] == "intent"
        recovery_receipt = _unresolved_receipt(work, phase_id)
        [segment] = work["segments"]
        checkpoint = segment["checkpoint"]
        assert checkpoint["state"] == checkpoint["effect_state"] == "unknown"
        assert "active_graph_run_id" not in work["run_record"]
        assert segment["graph_progress"]["unresolved_effect_ids"] == [recovery_receipt["effect_id"]]
    finally:
        release.set()
    work = _wait_for_phase(kos, receipt, phase_id)
    assert _unresolved_receipt(work, phase_id) == recovery_receipt
    assert work["segments"][0]["checkpoint"] == checkpoint and kos.get("/api/unknowns")[1] == [unknown]
    history = replay_work(kos, receipt["work_id"])
    scheduled = [event.activity_task_scheduled_event_attributes.activity_id for event in history.events
                 if event.HasField("activity_task_scheduled_event_attributes")]
    waits = {activity_id.split(".wait.")[0] for activity_id in scheduled if ".wait." in activity_id}
    assert waits == {phase_id + ".recover"}  # one bounded node recovery series, no Work-level wait
    assert scheduled.index("close_graph.0") < scheduled.index("settle.0")
    assert len(runner.invoked("synthesizer")) == 1 and runner.invoked("eval_officer") == []
    assert vault.snapshot() == before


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


def test_fenced_partial_vault_commit_retains_applied_paths(make_kos, vault, monkeypatch):
    vault.write(CAPTURE, "A capture without frontmatter.\n")
    now = [time.monotonic()]
    monkeypatch.setattr(temporal_runtime, "awake_clock", lambda: now[0])
    original = Engine._dispatch
    first, second = "00_Inbox/Applied before fence.md", "00_Inbox/Forbidden after fence.md"

    def dispatch(engine, payload):
        if payload["operation"] == "commit":
            ctx = EffectContext(engine.owner, engine.owner.get_work(payload["work_id"]),
                                payload.get("request_id"), payload.get("actor"))
            assert ctx.create(first, b"Applied before timeout.\n") == first
            now[0] += 1000
            ctx.create(second, b"Must never be written.\n")
            pytest.fail("expired commit was allowed to continue")
        return original(engine, payload)

    monkeypatch.setattr(Engine, "_dispatch", dispatch)
    kos = make_kos(settings={"runtime": RUNTIME})
    receipt = kos.run("standardize.batch", {"path": CAPTURE, "apply": True})
    assert receipt["status"] == "unknown", receipt
    assert vault.path(first).is_file() and not vault.path(second).exists()
    unknowns = kos.get("/api/unknowns")[1]
    assert len(unknowns) == 1
    assert unknowns[0]["ref"]["phases"] == ["commit.0"]
    assert unknowns[0]["ref"]["paths"] == [first]
    assert _work(kos, receipt)["runtime"]["phases"]["commit.0"]["state"] == "fenced"


def test_fenced_partial_index_keeps_checkpoint_and_next_run_continues(make_kos, vault, monkeypatch):
    vault.write(CAPTURE, conforming_note("capture", "unprocessed"))
    vault.write("00_Inbox/Second embedding.md", conforming_note("capture", "unprocessed"))
    now = [time.monotonic()]
    monkeypatch.setattr(temporal_runtime, "awake_clock", lambda: now[0])
    monkeypatch.setattr(semantic, "CHECKPOINT_NOTES", 1)
    kos = make_kos(settings={"runtime": RUNTIME, "C3": {"semantic": {
        "ollama_url": "http://127.0.0.1:1", "model": "scripted", "timeout_seconds": 0.1}}})
    store = kos.owner.index.semantic_backend
    calls = []

    def embed(texts):
        calls.append(texts)
        if len(calls) == 2:
            now[0] += 1000
        return np.ones((len(texts), 2), dtype=np.float32)

    monkeypatch.setattr(store.client, "embed", embed)
    receipt = kos.run("index.embed", {})
    assert receipt["status"] == "failed", receipt
    assert "existing vectors kept" in receipt["notice"].lower()
    assert "next run" in receipt["notice"].lower()
    assert "nothing written" not in receipt["notice"].lower()
    manifest = json.loads((store.root / "manifest.json").read_bytes())
    assert len(manifest["notes"]) == 1
    assert len(store.plan(kos.owner.index.refresh()).embed) == 1
    assert kos.get("/api/unknowns")[1] == []
    resumed = kos.run("index.embed", {})
    assert resumed["status"] == "completed", resumed
    assert resumed["outcome"]["embedded"] == 1
    assert len(calls) == 3


def test_recover_failed_commit_done_does_not_duplicate_unknown(make_kos, vault, monkeypatch):
    vault.write(CAPTURE, "A capture without frontmatter.\n")
    original = Engine._dispatch

    def dispatch(engine, payload):
        if payload["operation"] == "commit":
            time.sleep(2.6)
            raise OSError("scripted commit response lost")
        return original(engine, payload)

    monkeypatch.setattr(Engine, "_dispatch", dispatch)
    kos = make_kos(settings={"runtime": RUNTIME})
    monkeypatch.setattr(kos.owner.engine.runtime, "assert_activity_current", lambda: None)
    receipt = kos.run("standardize.batch", {"path": CAPTURE, "apply": True})
    assert receipt["status"] == "unknown", receipt
    assert "scripted commit response lost" in receipt["notice"]
    assert len(kos.get("/api/unknowns")[1]) == 1
    assert _work(kos, receipt)["runtime"]["phases"]["commit.0"]["state"] == "completed"


@pytest.mark.parametrize("late_error", [None, RuntimeError, RoleOutcomeUnknown])
@pytest.mark.parametrize("close_window", [False, True], ids=["recovery-fence", "activity-fence"])
def test_recover_completed_commit_preserves_review_only_unknown(make_kos, vault, runner, monkeypatch, late_error,
                                                              close_window):
    vault.write(IDEA, conforming_note("idea", "seed"))
    graph = ("retriever", "synthesizer")
    enhance_scripts(runner, graph=graph)
    complete_manager = manager_script(graph=graph)
    entered, release = threading.Event(), threading.Event()
    calls = []

    def manager(session):
        complete_manager(session)
        if session.binding.submission_tool == "submit_team_review":
            assert session.accepted
            calls.append(session.binding.step_id)
            entered.set()
            assert release.wait(20), "test did not release TeamReview after recovery"
            if late_error:
                raise late_error("late review result")

    runner.script("thinking_manager", manager)
    kos = make_kos()
    engine = kos.owner.engine
    assert_current = engine.runtime.assert_activity_current

    def assert_activity_current():
        if close_window and release.is_set() and activity.in_activity() and activity.info().activity_id == "review.0":
            raise DispatchFenced("scripted TeamReview Activity fence")
        assert_current()

    monkeypatch.setattr(engine.runtime, "assert_activity_current", assert_activity_current)
    try:
        status, admitted = kos.submit("enhance", {"mode": "develop", "path": IDEA})
        assert status == 202 and entered.wait(10), admitted
        status, running = kos.get(f"/api/requests/{admitted['request_id']}")
        assert status == 200
        work_id = running["work_id"]
        work = _work(kos, running)
        committed = work["runtime"]["phases"]["commit.0"]["result"]["done"]
        assert committed["status"] == "completed"
        assert work["runtime"]["phases"]["review.0"]["state"] == "intent"
        # Force observe-only recovery past the Work lock while the original is still
        # live. Use a distinct ID from the Workflow's own recovery and no timeout race.
        payload = engine.runtime.payload(work_id, admitted["request_id"], None)
        result = engine.activity({**payload, "operation": "recover", "phase_id": "test-recover.0", "abandon": True})
        assert result == {**committed, "work_id": work_id}
        recovered = _work(kos, running)
        advisory = recovered["runtime"]["phases"]["review.0"]
        assert advisory["advisory"] and advisory["receipt"]["outcome"] == "outcome_unknown"
        assert recovered["team_review"]["status"] == "unknown"
    finally:
        release.set()

    receipt = kos.wait(admitted["request_id"])
    work = _work(kos, receipt)
    assert receipt["status"] == work["status"] == "completed"
    assert receipt["outcome"] == committed["outcome"]
    assert work["team_review"] == recovered["team_review"]
    fenced = work["runtime"]["phases"]["review.0"]
    assert fenced["state"] == "fenced" and fenced["fenced_at"]
    assert fenced["reason"] == ("scripted TeamReview Activity fence" if close_window else
                                "TeamReview already settled; no late result admitted")
    assert fenced["advisory"] and fenced["receipt"] == advisory["receipt"]
    assert "result" not in fenced
    assert work["run_record"]["unresolved_effect_ids"] == []
    assert kos.get("/api/unknowns")[1] == []
    assert not any(row["kind"] == "team_review" for row in kos.owner.store.read_stream("feedback"))
    assert not any(row["signal"] == "teamreview_proposal" for row in kos.get("/api/experience")[1])
    assert calls == ["review"]


def test_on_time_unknown_team_review_preserves_commit_and_records_one_unknown(make_kos, vault, runner):
    vault.write(IDEA, conforming_note("idea", "seed"))
    graph = ("retriever", "synthesizer")
    enhance_scripts(runner, graph=graph)
    complete_manager = manager_script(graph=graph)
    calls = []

    def manager(session):
        complete_manager(session)
        if session.binding.submission_tool == "submit_team_review":
            assert session.accepted
            calls.append(session.binding.step_id)
            raise RoleOutcomeUnknown("review response lost")

    runner.script("thinking_manager", manager)
    kos = make_kos()
    receipt = kos.run("enhance", {"mode": "develop", "path": IDEA})
    work = _work(kos, receipt)
    phases = work["runtime"]["phases"]
    committed = phases["commit.0"]["result"]["done"]
    assert receipt["status"] == work["status"] == committed["status"] == "completed"
    assert receipt["outcome"] == committed["outcome"]
    assert work["team_review"]["status"] == "unknown" and work["team_review"]["reason"] == "review response lost"
    assert work["team_review"]["proposals"] == []
    phase = phases["review.0"]
    assert phase["state"] == "completed" and phase["advisory"] and phase["receipt"]["outcome"] == "outcome_unknown"
    assert work["run_record"]["unresolved_effect_ids"] == []

    replay_work(kos, work["work_id"])
    [unknown] = kos.get("/api/unknowns")[1]
    assert unknown["kind"] == "role_invocation"
    assert unknown["ref"] == {"work_id": work["work_id"], "role": "thinking_manager", "step": "team_review"}
    assert calls == ["review"]


def test_generation_stale_worker_cannot_write_even_a_fenced_receipt(make_kos, vault, monkeypatch):
    vault.write(CAPTURE, "A capture without frontmatter.\n")
    before = vault.snapshot()
    original = Engine._dispatch

    def dispatch(engine, payload):
        if payload["operation"] == "commit":
            engine.owner.update_work(payload["work_id"], lambda row: row["runtime"].update(generation=2))
        return original(engine, payload)

    monkeypatch.setattr(Engine, "_dispatch", dispatch)
    kos = make_kos(settings={"runtime": RUNTIME})
    status, admitted = kos.submit("standardize.batch", {"path": CAPTURE, "apply": True})
    assert status == 202
    receipt = kos.wait(admitted["request_id"])
    work = kos.get("/api/works")[1][0]
    retained = kos.owner.get_work(work["work_id"])["runtime"]["phases"]["commit.0"]
    assert retained["state"] == "intent" and "result" not in retained and "fenced_at" not in retained
    assert vault.snapshot() == before
    assert receipt["status"] == "failed"


@pytest.mark.parametrize("failure", ["unavailable", "blocked"])
def test_server_fence_failure_is_closed_and_bounded(make_kos, vault, monkeypatch, failure):
    vault.write(CAPTURE, "A capture without frontmatter.\n")
    before = vault.snapshot()
    kos = make_kos(settings={"runtime": RUNTIME})
    runtime = kos.owner.engine.runtime
    original_dispatch, original_probe = Engine._dispatch, runtime._activity_started
    failing = [False]

    def dispatch(engine, payload):
        if payload["operation"] == "commit":
            failing[0] = True
        return original_dispatch(engine, payload)

    async def probe(info, deadline):
        if failing[0] and info.activity_id == "commit.0":
            if failure == "unavailable":
                raise OSError("scripted server unavailable")
            await asyncio.Event().wait()
        return await original_probe(info, deadline)

    monkeypatch.setattr(Engine, "_dispatch", dispatch)
    monkeypatch.setattr(runtime, "_activity_started", probe)
    receipt = kos.run("standardize.batch", {"path": CAPTURE, "apply": True})
    assert receipt["status"] == "failed", receipt
    assert vault.snapshot() == before
    assert _work(kos, receipt)["runtime"]["phases"]["commit.0"]["state"] == "fenced"
    assert kos.get("/api/unknowns")[1] == []


@pytest.mark.parametrize(("scenario", "expected_calls", "committed"), [
    ("cancelled", 2, True), ("transient_unavailable", 2, True),
    ("permanent", 1, False), ("negative", 1, False),
    ("deadline", 1, False), ("unavailable", 2, False),
    ("short_budget", 1, False), ("expired_during_backoff", 1, False),
])
def test_RUN_5_server_fence_retries_only_transient_reads_within_window(
        make_kos, vault, monkeypatch, scenario, expected_calls, committed):
    from temporalio.api.workflowservice.v1 import DescribeWorkflowExecutionResponse

    vault.write(CAPTURE, "A capture without frontmatter.\n")
    before = vault.snapshot()
    now = [time.monotonic()]
    monkeypatch.setattr(temporal_runtime, "awake_clock", lambda: now[0])
    kos = make_kos(settings={"runtime": {"activity_timeout_seconds": 5}})
    service = kos.owner.engine.runtime.client.workflow_service
    original = service.describe_workflow_execution
    candidate = False
    calls = []
    delays = []

    async def sleep(seconds):
        delays.append(seconds)
        now[0] += 1 if scenario == "expired_during_backoff" else seconds

    monkeypatch.setattr(temporal_runtime, "sleep", sleep)

    async def describe(request, **kwargs):
        nonlocal candidate
        if candidate:
            calls.append((request, kwargs))
            if scenario == "negative":
                candidate = False
                return DescribeWorkflowExecutionResponse()
            if scenario == "permanent":
                candidate = False
                raise RPCError("permanent refusal", RPCStatusCode.PERMISSION_DENIED, b"")
            if scenario == "deadline":
                candidate = False
                now[0] += 1
                raise RPCError("deadline exceeded", RPCStatusCode.DEADLINE_EXCEEDED, b"")
            if scenario == "unavailable" or len(calls) == 1:
                code = RPCStatusCode.CANCELLED if scenario == "cancelled" else RPCStatusCode.UNAVAILABLE
                raise RPCError("transient read error", code, b"")
            candidate = False
        return await original(request, **kwargs)

    original_dispatch = Engine._dispatch

    def dispatch(engine, payload):
        nonlocal candidate
        if payload["operation"] == "commit":
            if scenario in ("deadline", "expired_during_backoff"):
                now[0] = temporal_runtime._WINDOW.deadline - 0.5
            elif scenario == "short_budget":
                now[0] = temporal_runtime._WINDOW.deadline - temporal_runtime.SERVER_FENCE_BACKOFF / 2
            candidate = True
            try:
                return original_dispatch(engine, payload)
            finally:
                candidate = False
        return original_dispatch(engine, payload)

    monkeypatch.setattr(service, "describe_workflow_execution", describe)
    monkeypatch.setattr(Engine, "_dispatch", dispatch)
    receipt = kos.run("standardize.batch", {"path": CAPTURE, "apply": True})
    assert len(calls) == expected_calls and all(not options["retry"] for _, options in calls)
    assert all(request == calls[0][0] for request, _ in calls)
    if scenario in ("deadline", "expired_during_backoff"):
        assert calls[0][1]["timeout"] == timedelta(seconds=0.5)
    if scenario in ("cancelled", "transient_unavailable", "unavailable", "expired_during_backoff"):
        [delay] = delays
        assert 0 < delay <= 0.1
    else:
        assert delays == []
    assert receipt["status"] == ("completed" if committed else "failed"), receipt
    assert (vault.snapshot() != before) == committed
    assert _work(kos, receipt)["runtime"]["phases"]["commit.0"]["state"] == (
        "completed" if committed else "fenced")
    assert kos.get("/api/unknowns")[1] == []


def test_recovery_history_is_bounded_at_production_activity_window(monkeypatch):
    """A 600s window must not spend thousands of Activities polling a retained lock."""
    elapsed = [0.0]
    calls = []

    def error():
        return ActivityError("original phase timed out", scheduled_event_id=1, started_event_id=2,
                             identity="scripted", activity_type="knowledgeos.phase",
                             activity_id="commit.0", retry_state=None)

    async def phase(state, operation, **fields):
        calls.append(fields)
        if fields.get("abandon"):
            return {"status": "unknown"}
        raise error() from ApplicationError("lock held", type="PhaseStillRunning")

    async def sleep(seconds):
        elapsed[0] += seconds.total_seconds() if isinstance(seconds, timedelta) else seconds

    epoch = datetime(2026, 11, 29, tzinfo=UTC)
    monkeypatch.setattr(temporal_workflow, "phase", phase)
    monkeypatch.setattr(temporal_workflow.workflow, "sleep", sleep)
    monkeypatch.setattr(temporal_workflow.workflow, "now", lambda: epoch + timedelta(seconds=elapsed[0]))
    result = asyncio.run(temporal_workflow.recover({"timeout": 600}, "recover", error(), "recover.0"))
    assert result["status"] == "unknown"
    assert elapsed[0] >= 2400
    assert len(calls) <= 64, f"recovery would schedule {len(calls)} Activities"
    assert calls[-1]["abandon"]
    assert len({call["temporal_activity_id"] for call in calls}) == len(calls)


@pytest.mark.parametrize("journal_state", ["applied", "pending"])
def test_fenced_commit_uses_durable_journal_when_work_effect_summary_is_missing(
        make_kos, vault, monkeypatch, journal_state):
    """The Vault write may succeed before either its journal outcome or Work summary is saved."""
    vault.write(CAPTURE, "A capture without frontmatter.\n")
    before = vault.read(CAPTURE)
    now = [time.monotonic()]
    monkeypatch.setattr(temporal_runtime, "awake_clock", lambda: now[0])
    kos = make_kos(settings={"runtime": RUNTIME})
    original_journal = kos.owner.journal

    def journal(work_id, request_id=None):
        record = original_journal(work_id, request_id)

        def interrupted(kind, entry):
            if kind == "outcome" and entry.get("state") == "applied":
                if journal_state == "applied":
                    record(kind, entry)
                now[0] += 1000
                raise OSError("interrupted after Vault write, before Work effect summary")
            record(kind, entry)

        return interrupted

    monkeypatch.setattr(kos.owner, "journal", journal)
    receipt = kos.run("standardize.batch", {"path": CAPTURE, "apply": True})
    assert vault.read(CAPTURE) != before
    work = _work(kos, receipt)
    assert work["effects"] == []
    assert work["runtime"]["phases"]["commit.0"]["state"] == "fenced"
    assert receipt["status"] == "unknown", receipt
    unknowns = kos.get("/api/unknowns")[1]
    assert len(unknowns) == 1
    assert unknowns[0]["ref"]["phases"] == ["commit.0"]
    assert unknowns[0]["ref"]["paths"] == [CAPTURE]
    assert "nothing written" not in receipt["notice"].lower()


def test_late_digest_commit_does_not_dispatch_notification(make_kos, monkeypatch):
    deliveries = []
    kos = make_kos(settings={"runtime": RUNTIME}, notifier=lambda notice: deliveries.append(notice) or True)
    # Actionable without lifecycle/proposal Vault writes: these used to bypass EffectContext._guard.
    kos.owner.add_unknown("notice", {"notice_id": "scripted-uncertain-delivery"})
    _delay(monkeypatch, "commit", 2.6)
    receipt = kos.run("digest.run", {}, actor="schedule/digest")
    assert receipt["command"] == "digest.run" and receipt["actor"] == "schedule/digest"
    assert deliveries == []
    assert [notice for notice in kos.get("/api/notices")[1] if notice["kind"] == "digest"] == []
    assert kos.owner.store.get("digest", "cursor") is None
    assert receipt["status"] == "failed", receipt
    assert _work(kos, receipt)["runtime"]["phases"]["commit.0"]["state"] == "fenced"


def test_abandoned_action_handler_cannot_overwrite_unknown_settlement(make_kos, vault, monkeypatch):
    vault.write(CAPTURE, "A capture without frontmatter.\n")
    kos = make_kos(settings={"runtime": RUNTIME})
    preview = kos.run("standardize.preview", {"paths": [CAPTURE]})
    before = vault.snapshot()
    entered, release = threading.Event(), threading.Event()

    def blocked_apply(ctx, artifact, mode):
        # The real _confirm handler returns a completed no-op after this delayed local step.
        entered.set()
        assert release.wait(30), "test did not release abandoned action handler"
        return [], []

    monkeypatch.setattr(c2_standardize, "_apply", blocked_apply)
    try:
        status, admitted = kos.submit("standardize.confirm", {"preview_id": preview["outcome"]["preview_id"]})
        assert status == 202 and entered.wait(10)
        receipt = kos.wait(admitted["request_id"], timeout=25)
        assert receipt["status"] == "unknown", receipt
        [action] = [row for row in kos.owner.store.list("actions") if row.get("request_id") == receipt["request_id"]]
        phase_id = "action." + action["action_id"]
        recovery_receipt = _unresolved_receipt(_work(kos, receipt), phase_id)
    finally:
        release.set()
    work = _wait_for_phase(kos, receipt, phase_id)
    assert work["status"] == "unknown" and _unresolved_receipt(work, phase_id) == recovery_receipt
    assert kos.owner.store.get("actions", action["action_id"]) == action and action["state"] == "unknown"
    assert kos.get(f"/api/requests/{receipt['request_id']}")[1] == receipt
    assert vault.snapshot() == before
    assert len([row for row in kos.get("/api/unknowns")[1] if row["kind"] == "action"]) == 1


def test_daily_reminder_rechecks_fence_after_locked_vault_scan(make_kos, vault, clock, monkeypatch):
    due = clock.now().date().isoformat()
    vault.write("40_Knowledge/Ideas/Actionable reminder.md", conforming_note(
        "idea", "seed", body=f"- [ ] #task Review the timeout fix 📅 {due}\n"))
    deliveries = []
    kos = make_kos(settings={"runtime": RUNTIME}, notifier=lambda notice: deliveries.append(notice) or True)
    original_reminder = c12_daily._reminder
    original_paths = kos.owner.vault.iter_paths
    scanning = [False]

    def reminder(*args, **kwargs):
        scanning[0] = True
        try:
            return original_reminder(*args, **kwargs)
        finally:
            scanning[0] = False

    def paths(*args, **kwargs):
        if scanning[0]:
            time.sleep(2.6)
        yield from original_paths(*args, **kwargs)

    monkeypatch.setattr(c12_daily, "_reminder", reminder)
    monkeypatch.setattr(kos.owner.vault, "iter_paths", paths)
    receipt = kos.run("daily.run", {})
    # Recovery may legitimately alert about the already-created daily note's partial commit.
    assert [notice for notice in deliveries if notice["kind"] == "daily"] == []
    assert [notice for notice in kos.get("/api/notices")[1] if notice["kind"] == "daily"] == []
    assert receipt["status"] == "unknown", receipt  # Daily note was created before timeout.
    assert _work(kos, receipt)["runtime"]["phases"]["commit.0"]["state"] == "fenced"


@pytest.mark.parametrize("mismatch", ["activity_id", "attempt", "state"])
def test_server_fence_requires_exact_started_activity_identity(make_kos, vault, monkeypatch, mismatch):
    vault.write(CAPTURE, "A capture without frontmatter.\n")
    before = vault.snapshot()
    kos = make_kos(settings={"runtime": RUNTIME})
    runtime = kos.owner.engine.runtime
    service = runtime.client.workflow_service
    original = service.describe_workflow_execution
    requests = []

    async def describe(request, **kwargs):
        response = await original(request, **kwargs)
        for pending in response.pending_activities:
            if pending.activity_id != "commit.0":
                continue
            requests.append((request.namespace, request.execution.workflow_id, request.execution.run_id))
            if mismatch == "activity_id":
                pending.activity_id = "another-activity"
            elif mismatch == "attempt":
                pending.attempt += 1
            else:
                pending.state = PendingActivityState.PENDING_ACTIVITY_STATE_SCHEDULED
        return response

    monkeypatch.setattr(service, "describe_workflow_execution", describe)
    receipt = kos.run("standardize.batch", {"path": CAPTURE, "apply": True})
    work = _work(kos, receipt)
    observation = runtime.describe(work["work_id"])
    assert requests and all(identity == (runtime.namespace, work["runtime"]["workflow_id"], observation["run_id"])
                            for identity in requests)
    assert receipt["status"] == "failed", receipt
    assert vault.snapshot() == before
    assert not (kos.owner.config.state / "semantic").exists()
    assert kos.get("/api/unknowns")[1] == []


@pytest.mark.parametrize("delivery", ["delivered", "unknown"])
def test_fenced_digest_keeps_recorded_inflight_delivery_truthfully(make_kos, delivery):
    calls = []

    def notifier(notice):
        if notice["kind"] == "digest":
            calls.append(notice["notice_id"])
            time.sleep(2.6)
            return delivery
        return "delivered"

    kos = make_kos(settings={"runtime": RUNTIME}, notifier=notifier)
    # Actionable State-only attention: no lifecycle or proposal Vault writes in this commit.
    kos.owner.add_unknown("notice", {"notice_id": "scripted-attention-only"})
    receipt = kos.run("digest.run", {}, actor="schedule/digest")
    assert receipt["command"] == "digest.run" and receipt["actor"] == "schedule/digest"
    matching = [notice for notice in kos.get("/api/notices")[1]
                if notice.get("item_id") == "digest/" + receipt["request_id"]]
    assert len(matching) == 1
    notice = matching[0]
    assert notice["delivery"] == delivery
    assert calls == [notice["notice_id"]]
    assert _work(kos, receipt)["effects"] == []
    assert _work(kos, receipt)["runtime"]["phases"]["commit.0"]["state"] == "fenced"
    assert receipt["status"] == "failed", receipt
    assert receipt["outcome"]["notice_id"] == notice["notice_id"]
    assert receipt["outcome"]["delivery"] == delivery
    assert "recorded notice retained" in receipt["notice"].lower()
    assert delivery in receipt["notice"].lower()
    assert "nothing written" not in receipt["notice"].lower()
    unknowns = kos.get("/api/unknowns")[1]
    assert [row for row in unknowns if row["kind"] == "runtime_phase"] == []
    notice_unknowns = [row for row in unknowns if row["kind"] == "notice"
                       and row["ref"].get("notice_id") == notice["notice_id"]]
    assert len(notice_unknowns) == (1 if delivery == "unknown" else 0)
    status, duplicate = kos.submit("digest.run", {}, actor="schedule/digest", request_id=receipt["request_id"])
    assert status == 200 and duplicate == receipt
    assert calls == [notice["notice_id"]]


@pytest.mark.parametrize(("platform", "clock_name"), [("linux", "CLOCK_BOOTTIME"), ("darwin", "CLOCK_MONOTONIC")])
def test_awake_clock_uses_suspend_inclusive_platform_clock(monkeypatch, platform, clock_name):
    """T6: clock selection must request the suspend-inclusive OS clock, not monotonic()."""
    observed = []
    clock_id = getattr(time, clock_name)
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(time, "clock_gettime", lambda chosen: observed.append(chosen) or 123.5)
    assert temporal_runtime.awake_clock() == 123.5
    assert observed == [clock_id]


@pytest.mark.parametrize(("platform", "expected"), [("linux", 30.0), ("darwin", 30.0), ("win32", 0.0)])
def test_SUR_11_suspended_seconds_is_the_gap_between_suspend_inclusive_and_awake_clocks(monkeypatch, platform, expected):
    """Darwin's monotonic() excludes sleep and CLOCK_MONOTONIC includes it; Linux uses BOOTTIME."""
    from knowledgeos import runtime_clock

    including = {getattr(time, "CLOCK_BOOTTIME", -1): 130.0, time.CLOCK_MONOTONIC: 130.0 if platform == "darwin" else 100.0}
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(time, "clock_gettime", lambda chosen: including[chosen])
    monkeypatch.setattr(time, "monotonic", lambda: 100.0)
    assert runtime_clock.suspended_seconds() == expected


def test_SUR_11_before_work_runs_before_any_activity_of_the_work(make_kos):
    seen = []

    def before_work():
        seen.append([sorted(((row.get("runtime") or {}).get("phases") or {}))
                     for row in kos.owner.store.list("works")])

    kos = make_kos(before_work=before_work)
    receipt = kos.run("digest.run", {}, actor="schedule/digest")
    assert receipt["status"] == "completed", receipt
    assert seen == [[[]]]
    work = kos.owner.get_work(receipt["work_id"])
    assert "begin.0" in work["runtime"]["phases"]
