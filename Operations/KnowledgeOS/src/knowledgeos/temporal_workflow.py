"""Workflow history protocol v2 runs admitted Core work 3 segments with effects in Activities."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

with workflow.unsafe.imports_passed_through():
    # The sandbox must register this exact module for LangGraph's TypedDict hints.
    import operationkit.graphrun as graphrun  # noqa: PLR0402


WORKFLOW_TYPE = "knowledgeos.work.v2"


def start_phase(state: dict[str, Any], operation: str, *, temporal_activity_id: str | None = None, **fields: Any):
    return workflow.start_activity(
        "knowledgeos.phase", {**state, "operation": operation, **fields},
        start_to_close_timeout=timedelta(seconds=state["timeout"]),
        retry_policy=RetryPolicy(maximum_attempts=1),
        activity_id=temporal_activity_id or fields.get("phase_id", operation + "." + str(state.get("segment", 0))),
    )


async def phase(state: dict[str, Any], operation: str, **fields: Any) -> dict[str, Any]:
    return await start_phase(state, operation, **fields)


async def recover(state: dict[str, Any], operation: str, error: ActivityError,
                  phase_id: str, **fields: Any) -> dict[str, Any]:
    # Never retry the dispatch. Only observe the original Activity's exact receipt.
    deadline = workflow.now() + timedelta(seconds=state["timeout"] * 4)
    delay = 0.25
    for attempt in range(64):
        abandon = workflow.now() >= deadline or attempt == 63
        try:
            return await phase(state, operation, error=str(error), failed_phase=error.activity_id,
                               phase_id=phase_id, abandon=abandon,
                               temporal_activity_id=f"{phase_id}.wait.{attempt}", **fields)
        except ActivityError as busy:
            if not (isinstance(busy.cause, ApplicationError) and busy.cause.type == "PhaseStillRunning") or abandon:
                raise
            remaining = (deadline - workflow.now()).total_seconds()
            if remaining > 0:
                await workflow.sleep(min(delay, remaining))
            delay = min(delay * 2, max(0.25, state["timeout"] / 4))
    raise RuntimeError("unreachable recovery bound")


def cancelled() -> dict:
    return {"status": "cancelled", "notice": "Work cancelled at a safe Activity boundary"}


@workflow.defn(name=WORKFLOW_TYPE)
class WorkWorkflow:
    def __init__(self) -> None:
        self.cancel_requested = False
        self.stage = "admitted"
        self.segment: graphrun.Segment | None = None

    @workflow.signal
    def cancel(self) -> None:
        self.cancel_requested = True
        if self.segment is not None:
            self.segment.halt("cancelled")

    @workflow.query
    def progress(self) -> dict[str, Any]:
        return {"stage": self.stage, "cancel_requested": self.cancel_requested}

    async def execute_segment(self, state: dict, plan: dict) -> tuple[dict | None, int]:
        producer_done = None
        dispatched = 0
        unresolved_phases: list[str] = []

        async def run_node(call: graphrun.NodeCall) -> graphrun.NodeOutcome:
            nonlocal producer_done, dispatched
            if self.cancel_requested or call.quiescing():
                return graphrun.NodeOutcome("not_started", stop="cancelled")
            phase_id = f"s{state['segment']}.produce.{call.node_id}.n{call.step}.a{call.attempt}"
            effect = {"node_id": call.node_id, "handler_id": call.handler_id, "handler_version": call.handler_version,
                      "assignment_generation": call.generation, "step": call.step, "attempt": call.attempt}
            handle = start_phase(state, "produce", phase_id=phase_id, **effect)
            call.mark_started()
            try:
                result = await asyncio.shield(handle)
            except ActivityError as error:
                try:
                    result = await recover(state, "recover_node", error, phase_id + ".recover", **effect)
                except ActivityError:
                    result = {}
            if result.get("assignment_generation") != call.generation:
                result = {"done": {"status": "unknown", "notice": "Exact producer receipt unavailable; not re-run"},
                          "node_outcome": "unknown", "dispatched": True}
            if result["node_outcome"] == "unknown":
                unresolved_phases.append(phase_id)
            dispatched += int(result.get("dispatched", True))
            producer_done = result.get("done")
            return graphrun.NodeOutcome(result["node_outcome"], call.generation,
                                        producer_done["status"] if producer_done else None)

        self.segment = graphrun.compile_segment(plan, run_node, cap=1)
        if self.cancel_requested:
            self.segment.halt("cancelled")
        task = asyncio.create_task(self.segment.run())
        native_cancel = None
        try:
            try:
                result = await asyncio.shield(task)
            except asyncio.CancelledError as error:
                native_cancel = error
                self.cancel()
                result = await task
            snapshot = result.to_record()
        finally:
            self.segment = None
        done = producer_done or (cancelled() if self.cancel_requested else None)
        if done is None and (result.stop is not None or snapshot["status"] != "completed"):
            done = {"status": "failed", "notice": "GraphRun stopped before closing normally"}
        closed = await phase(state, "close_graph", snapshot=snapshot, disposition=done["status"] if done else None,
                             unresolved_phases=unresolved_phases)
        if native_cancel is not None:
            await phase(state, "settle", done=done or cancelled())
            raise native_cancel
        return closed.get("done") or done, dispatched

    @workflow.run
    async def run(self, state: dict[str, Any]) -> dict[str, Any]:
        used_segments = 0
        used_producers = 0
        gaps: dict[str, int] = {}
        try:
            admitted = await phase(state, "begin")
            if admitted.get("done"):
                return await phase(state, "settle", done=admitted["done"])
            budget = admitted["budget"]
            while True:
                if self.cancel_requested:
                    done = cancelled()
                    break
                self.stage = "composition"
                composed = await phase(state, "compose", phase_id=f"s{used_segments}.compose")
                if composed.get("done"):
                    done = composed["done"]
                    break
                opened = await phase(state, "open", accepted_digest=composed["accepted_digest"],
                                     phase_id=f"s{used_segments}.open")
                if opened.get("done"):
                    done = opened["done"]
                    break
                used_segments += 1
                state = {**state, "segment": opened["segment"], "segment_digest": opened["segment_digest"],
                         "accepted_digest": composed["accepted_digest"]}
                self.stage = "graph"
                done, dispatched = await self.execute_segment(state, opened["plan"])
                used_producers += dispatched
                if done or self.cancel_requested:
                    done = done or cancelled()
                    break
                self.stage = "evaluation"
                for operation in ("evaluate_static", "evaluate_model", "evaluate_commit"):
                    if self.cancel_requested:
                        result = {"done": cancelled()}
                        break
                    result = await phase(state, operation, phase_id=f"s{state['segment']}.{operation}")
                    if result.get("done"):
                        break
                if result.get("done"):
                    done = result["done"]
                    break
                assessment = result["assessment"]
                if self.cancel_requested:
                    done = cancelled()
                    break
                if assessment["status"] == "satisfied":
                    self.stage = "commit"
                    committed = await phase(state, "commit")
                    done = committed["done"]
                    if done["status"] == "completed" and admitted["team"] and not self.cancel_requested:
                        self.stage = "team_review"
                        # Advisory only: cancellation or review failure cannot undo a commit.
                        await phase(state, "review")
                    break
                remaining = result["remaining"]
                signature = remaining["gap_signature"]
                gaps[signature] = gaps.get(signature, 0) + 1
                stop = None
                if used_segments >= budget["segments"]:
                    stop = f"segment budget of {budget['segments']} used"
                elif used_producers >= budget["producer_invocations"]:
                    stop = f"producer budget of {budget['producer_invocations']} used"
                elif gaps[signature] > budget["same_gap_repeats"]:
                    stop = "the same gap remained after a successor"
                if stop or not admitted["team"]:
                    done = {"status": "unmet", "outcome": {"unmet": assessment["unmet"],
                            "remaining_work": remaining["public"]},
                            "notice": "Result did not pass evaluation (" + (stop or "Officer evaluation")
                                      + "); nothing written: " + ", ".join(assessment["unmet"])}
                    break
        except ActivityError as error:
            return await recover(state, "recover", error, "recover." + str(state.get("segment", 0)))
        self.stage = "settled"
        return await phase(state, "settle", done=done)


@workflow.defn(name="knowledgeos.action.v1")
class ActionWorkflow:
    @workflow.run
    async def run(self, state: dict[str, Any]) -> dict[str, Any]:
        try:
            return await phase(state, "action", phase_id="action." + state["action_id"])
        except ActivityError as error:
            return await recover(state, "recover_action", error, "recover_action." + state["action_id"])
