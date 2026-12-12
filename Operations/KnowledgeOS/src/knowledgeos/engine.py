"""Owner Admission, role and effect boundaries for the Temporal Work workflow."""

from __future__ import annotations

import importlib
import logging
import re
import threading
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from operationkit.canonical import canonical, digest

from . import core_records as records
from . import roles, work_graph
from .capabilities import Done, Refused
from .evidence import Evidence
from .notes import Note, parse
from .roles import AuthorityViolation, RoleOutcomeUnknown, RoleSession, RoleUnavailable
from .runtime_clock import Cancelled, DispatchFenced, PhaseStillRunning
from .util import iso
from .vault import PreimageMismatch

if TYPE_CHECKING:
    from .owner import Owner

log = logging.getLogger("knowledgeos.engine")

TERMINAL_WORK = ("completed", "unmet", "failed", "cancelled", "unknown")
TEAM_SEGMENTS = 2
TEAM_PRODUCERS = 6
SAME_GAP_REPEATS = 1
MAX_PROPOSALS = 3
EVAL_ROLE = "eval_officer"
# Graph fields that would address the EvalOfficer (Blueprint §4.3): an authority violation.
EVAL_FIELDS = {"instruction", "instructions", "input", "inputs", "route", "model_route", "prompt", "criteria", "position"}
TEXT_LIMIT = 600
LIST_LIMIT = 50
_ROLE_PHASE: ContextVar[dict[str, Any] | None] = ContextVar("role_phase", default=None)


def bounded(value: Any) -> Any:
    """A size-bounded copy for role views: long strings cut, long lists and maps truncated."""
    if isinstance(value, str):
        return value if len(value) <= TEXT_LIMIT else value[:TEXT_LIMIT] + "…"
    if isinstance(value, list):
        return [bounded(item) for item in value[:LIST_LIMIT]]
    if isinstance(value, dict):
        return {str(key): bounded(item) for key, item in list(value.items())[:LIST_LIMIT]}
    return value


def rejected(session: RoleSession) -> str:
    """Why a session ended without a valid submission."""
    return "; ".join(session.diagnostics or ["no submission was made"])


class StepContext:
    """What a static step or check may use: the Work, its snapshots and read-only Owner services."""

    def __init__(self, owner: Owner, work: dict[str, Any]):
        self.owner = owner
        self.work = work
        self.work_id: str = work["work_id"]
        self.workspec: dict[str, Any] = work["workspec"]
        self.params: dict[str, Any] = self.workspec["params"]
        self.mode: str = self.workspec["mode"]
        self.capability: str = self.workspec["capability"]
        self.clock = owner.clock
        self.memo: dict[str, Any] = {}  # scratch space shared by the checks of one evaluation

    def inputs(self) -> list[dict[str, Any]]:
        """Snapshotted inputs ``{path, sha, blob, note_id, policy, title}`` in admission order."""
        return list(self.workspec["inputs"])

    def snapshot(self, path: str) -> Note:
        """The exact bytes admitted for ``path``, parsed. Edits after admission are not seen."""
        for item in self.workspec["inputs"]:
            if item["path"] == path:
                data = self.owner.store.get_blob(item["blob"])
                if data is None:
                    raise LookupError(f"snapshot for {path} is missing from State")
                return parse(path, data)
        raise KeyError(f"{path} is not an input of {self.work_id}")

    @property
    def evidence(self) -> Evidence:
        """This Work's evidence handles (``knowledgeos.evidence``)."""
        return Evidence(self.owner, self.work_id)

    def put_blob(self, data: bytes) -> str:
        return self.owner.store.put_blob(data)

    def blob(self, sha: str) -> bytes:
        data = self.owner.store.get_blob(sha)
        if data is None:
            raise LookupError(f"blob {sha} missing from State")
        return data

    def setting(self, key: str, default: Any = None) -> Any:
        return self.owner.setting(self.capability, key, default)

    def first_seen(self, path: str) -> str:
        return self.owner.first_seen(path)


class EffectContext(StepContext):
    """Owner effects for one Work: every Vault write records intent first (Blueprint §6.5)."""

    def __init__(self, owner: Owner, work: dict[str, Any], request_id: str | None, actor: str | None):
        super().__init__(owner, work)
        self.request_id = request_id
        self.actor = actor
        self.record = owner.journal(self.work_id, request_id)

    def _guard(self) -> None:
        self.owner.engine.assert_current(self.work_id)
        self.owner.engine._check_cancel(self.work_id)
        if self.owner.get_work(self.work_id)["status"] not in ("running", "awaiting_confirmation"):
            raise Refused("Work is no longer admitted for effects")

    def _note_effect(self, op: str, path: str, state: str, **extra: Any) -> None:
        entry = {"op": op, "path": path, "state": state, "at": iso(self.clock.now()), **extra}
        self.owner.update_work(self.work_id, lambda work: work["effects"].append(entry))

    def replace(self, path: str, preimage: str, data: bytes) -> bool:
        """Exact-preimage atomic replace. False (nothing written) when the file changed."""
        self._guard()
        try:
            self.owner.vault.replace(path, preimage, data, self.record)
        except PreimageMismatch:
            self._note_effect("replace", path, "not_applied", preimage=preimage)
            return False
        self._note_effect("replace", path, "applied", preimage=preimage, result=self.owner.store.put_blob(data))
        return True

    def create(self, path: str, data: bytes, exact: bool = False) -> str | None:
        self._guard()
        try:
            final = self.owner.vault.create(path, data, self.record, exact=exact)
        except PreimageMismatch:
            self._note_effect("create", path, "not_applied")
            return None
        self._note_effect("create", final, "applied")
        return final

    def move(self, path: str, preimage: str, new_path: str, data: bytes) -> str | None:
        self._guard()
        try:
            final = self.owner.vault.move(path, preimage, new_path, data, self.record)
        except PreimageMismatch:
            self._note_effect("move", path, "not_applied", to=new_path)
            return None
        self._note_effect("move", path, "applied", to=final)
        return final

    def delete_own(self, path: str, preimage: str | None) -> bool:
        self._guard()
        try:
            self.owner.vault.delete_own(path, preimage, self.record)
        except PreimageMismatch:
            self._note_effect("delete", path, "not_applied")
            return False
        self._note_effect("delete", path, "applied")
        return True


class ActionEffects(EffectContext):
    """Vault effects of one admitted human action.

    The originating Work is already terminal, so the fence is the pending action's identity
    (still ``received`` under the same running request). Exact preimages stay in the Vault.
    """

    def __init__(self, owner: Owner, work: dict[str, Any], request_id: str | None, actor: str | None,
                 action_id: str):
        super().__init__(owner, work, request_id, actor)
        self.action_id = action_id

    def _guard(self) -> None:
        action = self.owner.store.get("actions", self.action_id)
        if not action or action.get("state") != "received" or action.get("request_id") != self.request_id:
            raise Refused("human action is no longer pending; no effect admitted")


class StepFailed(Exception):
    """A role step failed visibly (route unavailable, runner error). Never retried or rerouted."""

    def __init__(self, role: str, reason: str, invocation: dict[str, Any] | None = None):
        super().__init__(f"{role}: {reason}")
        self.role = role
        self.reason = reason
        self.invocation = invocation


class StepUnknown(StepFailed):
    """A role invocation whose outcome cannot be observed. Never re-run."""



class Engine:
    def __init__(self, owner: Owner):
        self.owner = owner
        self._cancel: set[str] = set()
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self.runtime = None

    def start(self) -> None:
        if self.runtime is None:
            from .temporal_runtime import TemporalRuntime

            self.runtime = TemporalRuntime(self)

    def close(self) -> None:
        if self.runtime is not None:
            self.runtime.close()

    def admit(self, work: dict, capability: dict) -> None:
        """Freeze exact domain and Core execution authority before persisting Work."""
        if self.runtime is None:
            raise RuntimeError("Temporal runtime has not been started")
        spec = work["workspec"]
        target = spec["target"]
        if spec["target_kind"] == "team":
            work["team"] = self._admit_team(spec, self.owner.registry.teams[target], capability)
        elif target not in self.owner.registry.officers:
            raise ValueError(f"Officer {target} is not registered")
        work["admission"] = work_graph.admit(self.owner, work, work.get("team"), capability, self.runtime.binding)
        work["runtime"] = self.runtime.new_pin(work["work_id"])

    def prepare_work(self, work_id: str) -> None:
        """Bind the admitted Work before releasing the Owner's admission/shutdown lock."""
        if self.runtime is None:
            raise RuntimeError("Temporal runtime has not been started")
        self.runtime.pin(work_id)

    def prepare_shutdown(self) -> None:
        if self.runtime is not None:
            self.runtime.prepare_shutdown()


    def _assert_generation(self, work_id: str) -> None:
        work = self.owner.get_work(work_id)
        pin = (work or {}).get("runtime") or {}
        if pin.get("generation") != self.runtime.generations.get(work_id):
            raise RuntimeError("stale Owner worker generation; no effect or commit admitted")

    def assert_current(self, work_id: str) -> None:
        self._assert_generation(work_id)
        self.runtime.assert_activity_current()

    def _work_lock(self, work_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(work_id, threading.Lock())

    @contextmanager
    def _phase_lock(self, work_id: str, payload: dict):
        lock = self._work_lock(work_id)
        operation = payload["operation"]
        closing_unknown = operation == "close_graph" and payload["unresolved_phases"]
        settling_unknown = False
        if operation == "settle" and payload["done"]["status"] == "unknown":
            segments = self.owner.get_work(work_id)["segments"]
            settling_unknown = bool(segments and segments[-1].get("graph_progress", {}).get("unresolved_effect_ids"))
        if closing_unknown or settling_unknown:
            # The producer was already classified as unknown. Close the graph, then settle
            # the Work without waiting on the same original Activity again.
            acquired = lock.acquire(blocking=False)
        elif operation in ("recover", "recover_node", "recover_action"):
            acquired = lock.acquire(timeout=0.05)
            if not acquired and not payload.get("abandon"):
                raise PhaseStillRunning("Original phase still running; recovery has not dispatched")
        else:
            acquired = lock.acquire()
        try:
            yield
        finally:
            if acquired:
                lock.release()

    # ------------------------------------------------------------ records

    def _now(self) -> str:
        return iso(self.owner.clock.now())

    def _set_status(self, work_id: str, status: str, **fields: Any) -> dict[str, Any]:
        now = self._now()
        previous = None

        def change(work: dict[str, Any]) -> None:
            nonlocal previous
            previous = work["status"]
            work["status"] = status
            work["updated_at"] = now
            work.update(fields)

        work = self.owner.update_work(work_id, change)
        if previous != status:
            from .learning import on_work_status

            on_work_status(self.owner, work)
        return work

    def _open_segment(self, work: dict, steps: list[str], inventory: dict, plan: dict) -> dict:
        index = len(work["segments"])
        lineage = work_graph.segment_record(self.owner, work, inventory["GraphSpec"][0])
        segment = {"index": index, "graph": {"steps": steps, "evaluation": "after_last"},
                   "composed_by": "manager" if work.get("team") else "director",
                   "records": inventory, "segment": lineage, "steps": [], "checkpoint": None,
                   "evaluation": None, "assessment": None}
        self.assert_current(work["work_id"])
        self._check_cancel(work["work_id"])
        def open_segment(row):
            row["segments"].append(segment)
            del row["accepted_graph"]
        self.owner.update_work(work["work_id"], open_segment)
        return {"segment": index, "segment_digest": lineage["segment_digest"], "plan": plan}

    def _record_step(self, work_id: str, segment: int, step: dict[str, Any]) -> None:
        self.assert_current(work_id)
        def change(work: dict[str, Any]) -> None:
            steps = work["segments"][segment]["steps"]
            for index, existing in enumerate(steps):
                if existing["step_id"] == step["step_id"]:
                    steps[index] = step
                    return
            steps.append(step)

        self.owner.update_work(work_id, change)

    def _check_cancel(self, work_id: str) -> None:
        work = self.owner.get_work(work_id) or {}
        if work_id in self._cancel or (work.get("runtime") or {}).get("cancel_requested"):
            raise Cancelled(work_id)

    # ------------------------------------------------------------ entry points

    def run(self, work_id: str, request_id: str | None = None, actor: str | None = None) -> Done:
        """Start or reattach the sole durable Workflow, never an in-process fallback."""
        if self.runtime is None:
            raise RuntimeError("Temporal runtime has not been started")
        return self.runtime.run(work_id, request_id, actor)

    def resume(
        self,
        work_id: str,
        action: str,
        fn: Callable[[EffectContext, Any], Done],
        request_id: str | None,
        actor: str | None,
    ) -> Done:
        """Apply a human action (confirm, cancel, ...) to a Work awaiting confirmation.

        The decision is recorded as a HumanActionResponse before the effect.
        """
        if self.runtime is None:
            raise RuntimeError("Temporal runtime has not been started")
        existing = self.reattach_action(request_id)
        if existing is not None:
            return existing
        with self._work_lock(work_id):
            work = self.owner.get_work(work_id)
            if work is None:
                raise Refused(f"no Work {work_id}")
            if work["status"] != "awaiting_confirmation":
                raise Refused(f"Work {work_id} is {work['status']}, not awaiting confirmation")
            if not work.get("admission"):
                raise Refused("legacy Work requires disposition under its original runtime binding")
            self.runtime.pin(work_id)
            if "<locals>" in fn.__qualname__ or not fn.__module__.startswith("knowledgeos.capabilities."):
                raise ValueError("human action handler must be a declared module-scope capability function")
            action_id = self.owner.record_action(work_id, request_id, action, "received")
            payload = {**self.runtime.payload(work_id, request_id, actor), "action": action,
                       "action_id": action_id, "handler": fn.__module__ + ":" + fn.__qualname__}
            self.owner.store.update("actions", action_id, lambda row: row.update(runtime_payload=payload))
            if request_id:
                self.owner._update_receipt(request_id, status="admitted", work_id=work_id)
        return self.runtime.action(payload)

    def reattach_action(self, request_id: str | None) -> Done | None:
        if request_id is None:
            return None
        for action in self.owner.store.list("actions"):
            payload = action.get("runtime_payload")
            if action.get("request_id") == request_id and payload:
                self.runtime.pin(payload["work_id"])
                return self.runtime.action(payload)
        return None

    def cancel(self, work_id: str) -> str:
        """Request cancellation. Returns the resulting Work status (or ``cancelling``)."""
        work = self.owner.get_work(work_id)
        if work is None:
            raise Refused(f"no Work {work_id}")
        if work["status"] in TERMINAL_WORK:
            raise Refused(f"Work {work_id} is already {work['status']}")
        if work["status"] == "awaiting_confirmation":
            with self._work_lock(work_id):
                self._set_status(work_id, "cancelled", notice="cancelled; nothing written")
            return "cancelled"
        if not work.get("admission"):
            raise Refused("legacy Work requires disposition under its original runtime binding")
        self.runtime.pin(work_id)
        self._cancel.add(work_id)
        self.owner.update_work(work_id, lambda record: record["runtime"].update(cancel_requested=True))
        try:
            self.runtime.cancel(work_id)
        except Exception:  # noqa: BLE001 - SDK boundary; durable cancellation remains queued.
            # Durable admission survives SDK/server downtime; the next Activity observes it.
            log.warning("cancel signal delivery pending for %s", work_id)
        return "cancelling"

    # ------------------------------------------------------------ Officer flow


    def _done(self, work_id: str, done: Done) -> dict[str, Any]:
        done.work_id = work_id
        status = done.work_status or done.status
        fields = {"outcome": done.outcome, "notice": done.notice}
        if status == "completed":
            work = self.owner.get_work(work_id)
            committed = canonical(asdict(done))
            result = records.artifact(work, f"{work_id}.result", committed)
            refs, unsupported = records.output_references(self.owner, work)
            self.owner.store.put_blob(committed)
            fields.update(result_reference=result, output_references=[result, *refs], unsupported_records=unsupported)
        elif status in ("cancelled", "failed", "unknown"):
            self._record_stopped_evaluation(work_id)
        self._set_status(work_id, status, **fields)
        self._cancel.discard(work_id)
        return asdict(done)

    def _assert_action_pending(self, payload: dict[str, Any]) -> None:
        action = self.owner.store.get("actions", payload["action_id"])
        if not action or action["state"] != "received" or action.get("request_id") != payload.get("request_id"):
            raise DispatchFenced("Action has already settled; no late result admitted")

    def _commit_effect_evidence(self, work: dict[str, Any], commit: dict[str, Any]) -> tuple[list[str], bool]:
        paths = {effect[key] for effect in work["effects"][commit.get("effect_offset", 0):]
                 if effect["state"] == "applied" for key in ("path", "to") if effect.get(key)}
        try:
            journal = self.owner.store.read_stream("effects")[commit.get("journal_offset", 0):]
        except OSError:
            # An unreadable journal is not evidence that nothing was written.
            return sorted(paths), True
        latest = {}
        for entry in journal:
            if entry.get("work_id") == work["work_id"]:
                latest[entry["effect_id"]] = entry
        uncertain = False
        for entry in latest.values():
            if entry.get("kind") == "outcome" and entry.get("state") == "not_applied":
                continue
            # Applied outcomes and intents lacking an outcome both survive a gap before
            # EffectContext._note_effect. Neither may be declared "nothing written".
            uncertain = True
            paths.update(entry[key] for key in ("path", "to") if entry.get(key))
        return sorted(paths), uncertain

    def _phase_failure(self, payload: dict[str, Any], error: Exception) -> dict[str, Any]:
        work_id, operation = payload["work_id"], payload["operation"]
        if isinstance(error, Cancelled):
            done = Done(status="cancelled", notice="Work cancelled at a safe Activity boundary")
        elif isinstance(error, StepUnknown):
            self.owner.add_unknown("role_invocation", {"work_id": work_id,
                "request_id": payload.get("request_id"), "role": error.role})
            done = Done(status="unknown", notice=f"{error.role} outcome unknown ({error.reason}); not re-run")
        elif operation in ("commit", "action"):
            kind = "action" if operation == "action" else "runtime_phase"
            self.owner.add_unknown(kind, {"work_id": work_id, "phase": payload["phase_id"],
                "action_id": payload.get("action_id"), "request_id": payload.get("request_id")})
            done = Done(status="unknown", notice=f"{operation} outcome unknown ({error}); not re-run")
        elif isinstance(error, StepFailed):
            done = Done(status="failed", notice=f"{error.role} failed: {error.reason}; not retried or rerouted")
        else:
            log.exception("Work %s phase %s failed", work_id, operation)
            done = Done(status="failed", notice=f"Work failed: {error}")
        if operation == "action":
            self.owner.record_action(work_id, payload.get("request_id"), payload["action"], "unknown", payload["action_id"])
            return self._done(work_id, done)
        result = {"done": asdict(done)}
        if operation == "produce":
            result.update(node_outcome="unknown" if done.status == "unknown" else "failure",
                          dispatched=not isinstance(error, Cancelled) or bool(payload.get("role_prompt_possible")))
        return result

    def activity(self, payload: dict[str, Any]) -> dict[str, Any]:
        """One durable boundary, with a stable intent before any model/tool/effect dispatch."""
        work_id, operation = payload["work_id"], payload["operation"]
        phase_id = payload.get("phase_id", operation + "." + str(payload.get("segment", 0)))
        payload = {**payload, "phase_id": phase_id}
        with self._phase_lock(work_id, payload):
            work = self.owner.get_work(work_id)
            pin = (work or {}).get("runtime") or {}
            if pin.get("binding_digest") != payload["binding_digest"] or payload["binding_digest"] != self.runtime.binding_digest:
                raise RuntimeError("runtime binding changed; no dispatch admitted")
            self.assert_current(work_id)
            resolution = work_graph.verify(work, records.prefixed(pin["binding_digest"]))
            retained = pin["phases"].get(phase_id)
            # Observe-only retries include different Temporal Activity IDs and an abandon flag.
            payload_digest = records.core_digest({key: value for key, value in payload.items() if key != "abandon"})
            if retained and retained.get("state") == "completed":
                if (retained.get("payload_digest") != payload_digest or
                        retained["result_digest"] != digest(retained["result"])):
                    raise ValueError("retained phase receipt does not match this invocation")
                return retained["result"]
            if retained:
                done = Done(status="unknown", notice=f"{phase_id} has an unresolved intent; not re-run")
                self.owner.add_unknown("runtime_phase", {"work_id": work_id, "phase": phase_id})
                if operation == "action":
                    return self._done(work_id, done)
                if operation == "produce":
                    return {"done": asdict(done), "node_outcome": "unknown",
                            "assignment_generation": payload["assignment_generation"]}
                return {"done": asdict(done)}
            # An observe-only node recovery has no new effect. It classifies the exact original intent.
            if operation == "recover_node":
                return self._recover_node(work, payload)
            intent = {"phase_id": phase_id, "operation": operation, "state": "intent",
                      "generation": pin["generation"], "started_at": self._now(), "payload_digest": payload_digest,
                      "effect_offset": len(work["effects"])}
            if operation in ("compose", "evaluate_model", "review", "produce", "commit", "action"):
                now = self.owner.clock.now()
                intent["intent"] = records.execution_intent(
                    work, {**payload, "owner_generation": pin["generation"]}, iso(now),
                    iso(now + timedelta(seconds=payload["timeout"])))
                if operation in resolution["invocations"]:
                    # Count admitted Activity envelopes, not corrective turns or role tools.
                    cap = resolution["invocations"][operation]
                    # Fixed Officers do not invoke a Manager or model evaluator.
                    if cap and sum(p["operation"] == operation for p in pin["phases"].values()) >= cap:
                        raise ValueError(f"admitted {operation} invocation budget exhausted")
            if operation == "commit":
                intent["journal_offset"] = len(self.owner.store.read_stream("effects"))
            def store_phase(value, *, review=None):
                def change(row):
                    if row["runtime"]["generation"] != intent["generation"]:
                        raise RuntimeError("stale Owner worker generation; no phase write admitted")
                    phases = row["runtime"]["phases"]
                    # Recovery can settle an advisory review while the original holds the Work lock.
                    # A fence may close the dispatch, but must not replace the receipt or review.
                    retained = phases.get(phase_id, {})
                    if operation == "review" and retained.get("advisory") and value["state"] != "fenced":
                        raise DispatchFenced("TeamReview already settled; no late result admitted")
                    evidence = {key: retained[key] for key in ("receipt", "advisory") if key in retained}
                    phases[phase_id] = {**value, **evidence}
                    if review is not None:
                        row["team_review"] = review
                return self.owner.update_work(work_id, change)

            store_phase(intent)
            try:
                try:
                    if operation not in ("begin", "settle", "recover", "action", "recover_action", "close_graph"):
                        self._check_cancel(work_id)
                    role_phase = _ROLE_PHASE.set(intent)
                    try:
                        result = self._dispatch(payload)
                    finally:
                        _ROLE_PHASE.reset(role_phase)
                except DispatchFenced:
                    raise
                except Exception as error:  # noqa: BLE001 - Registry boundary; retain failure receipts.
                    self.assert_current(work_id)
                    if operation == "action":
                        with self.owner.store.lock("actions/" + payload["action_id"]):
                            self.assert_current(work_id)
                            self._assert_action_pending(payload)
                            result = self._phase_failure(payload, error)
                    else:
                        result = self._phase_failure({**payload, "role_prompt_possible": intent.get("role_prompt_possible")}, error)
                self.assert_current(work_id)
                review = result.pop("team_review", None) if operation == "review" else None
                if operation == "produce":
                    result["assignment_generation"] = payload["assignment_generation"]
                receipt = {**intent, "state": "completed", "ended_at": self._now(), "result": result,
                           "result_digest": digest(result)}
                if "intent" in intent:
                    done = (result.get("done") or result).get("status")
                    outcome = result.get("node_outcome") or done
                    state = ("outcome_unknown" if outcome == "unknown" else
                             "failed" if outcome in ("failed", "failure", "cancelled", "refused", "unmet") else "succeeded")
                    # Advisory review ambiguity is retained separately and cannot undo committed Work.
                    if review is not None and review["status"] == "unknown":
                        state = "outcome_unknown"
                        receipt["advisory"] = True
                    receipt["receipt"] = records.execution_receipt(intent["intent"], receipt["ended_at"], state, result)
                settled = store_phase(receipt, review=review)
            except DispatchFenced as error:
                # A replaced generation has no authority to alter even its own old intent.
                self._assert_generation(work_id)
                fenced = {**intent, "state": "fenced", "fenced_at": self._now(), "reason": str(error)}
                store_phase(fenced)
                raise
            if review is not None:
                from .learning import on_team_review

                manager = settled["team"]["manager"]
                if review["status"] == "unknown":
                    self.owner.add_unknown("role_invocation", {"work_id": work_id, "role": manager,
                                                               "step": "team_review"})
                on_team_review(self.owner, work_id, manager, review)
            return result

    def _dispatch(self, payload: dict[str, Any]) -> dict[str, Any]:
        work_id, operation = payload["work_id"], payload["operation"]
        work = self.owner.get_work(work_id)
        spec = work["workspec"]
        segment = payload.get("segment", 0)
        team = work.get("team")
        hooks = self.owner.registry.teams.get(spec["target"]) if spec["target_kind"] == "team" else None
        officer = self.owner.registry.officers.get(spec["target"]) if spec["target_kind"] == "officer" else None
        resolution = work["admission"]["receipt"]["resolution"]
        if operation == "begin":
            self._set_status(work_id, "running")
            return {"team": team is not None, "budget": resolution["budget"]}
        if operation == "compose":
            selected = self._compose(work_id, team) if team else [officer.name]
            if isinstance(selected, Done):
                return {"done": asdict(selected)}
            inventory, _ = work_graph.build(self.owner, work, selected)
            accepted = {"steps": selected, "inventory": inventory}
            key = records.core_digest(accepted)
            self.assert_current(work_id)
            self.owner.update_work(work_id, lambda row: row.update(accepted_graph=accepted))
            return {"accepted_digest": key}
        if operation == "open":
            accepted = work["accepted_graph"]
            steps = accepted["steps"]
            if payload["accepted_digest"] != records.core_digest(accepted):
                raise ValueError("accepted graph inventory changed before open")
            if team:
                remaining = work.get("remaining_work") if work["segments"] else None
                left = team["budget"]["producer_invocations"] - self._producers_used(work)
                self._check_composition_budget(work, team, remaining, left)
                problems = graph_problems({"steps": steps, "evaluation": "after_last"}, team, left, remaining)
                if problems:
                    raise ValueError("Graph admission failed: " + "; ".join(problems))
            elif steps != [officer.name] or work["segments"]:
                raise ValueError("Officer graph does not match its owner admission")
            inventory, plan = work_graph.build(self.owner, work, steps)
            if inventory != accepted["inventory"]:
                raise ValueError("admitted graph or assignments changed before open")
            return self._open_segment(work, steps, inventory, plan)
        if operation == "produce":
            role = self._graph_role(work, payload)
            if self._producers_used(work) > resolution["budget"]["producer_invocations"]:
                raise ValueError("producer budget exhausted")
            self._check_cancel(work_id)
            if team and team["pool"][role]["runtime"] == "model":
                artifact = self._run_model_step(work_id, segment, role, team, hooks)
                return {"node_outcome": "success" if artifact is not None else "failure", "dispatched": True}
            fn = hooks["static"][role] if team else officer.step
            self.run_static_step(work_id, segment, role, fn)
            return {"node_outcome": "success", "dispatched": True}
        if operation == "close_graph":
            self._close_graph(work, payload)
            return {}
        if operation in ("evaluate_static", "evaluate_model", "evaluate_commit", "commit", "review"):
            current = self._bound_segment(work, payload)
            if not current["checkpoint"] or current["checkpoint"]["effect_state"] == "unknown":
                raise ValueError("evaluation and finalization require a definitely closed graph")
        if operation == "evaluate_static":
            artifact = self._team_result(work_id, team, hooks) if team else self.last_artifact(work)
            self._evaluation_static(work_id, segment, artifact)
            return {}
        if operation == "evaluate_model":
            self._evaluation_model(work_id, segment)
            return {}
        if operation == "evaluate_commit":
            assessment = self._evaluation_commit(work_id, segment)
            current = self.owner.get_work(work_id)
            remaining = current.get("remaining_work")
            return {"assessment": assessment, "remaining": (
                {**remaining, "public": public_remaining(current)} if remaining else None)}
        if operation == "commit":
            assessment = current["records"].get("CompletionAssessment", [])
            if not assessment or assessment[0]["completion_state"] != "complete" or work["run_record"]["unresolved_effect_ids"]:
                raise ValueError("commit requires a complete independent assessment and settled effects")
            artifact = self.owner.store.get_json_blob(current["evaluation_input"]["artifact_blob"])
            finish = hooks["finish"] if team else officer.finish
            self.assert_current(work_id)
            done = finish(EffectContext(self.owner, work, payload.get("request_id"), payload.get("actor")), artifact)
            return {"done": asdict(done)}
        if operation == "review":
            return {"team_review": self._team_review(work_id, team)}
        if operation == "settle":
            return self._done(work_id, Done(**payload["done"]))
        if operation == "recover":
            phases = work["runtime"]["phases"]
            unfinished = [p for p in phases.values()
                          if (p["state"] == "intent" and p["operation"] not in ("recover", "settle", "recover_action"))
                          or (p["state"] == "fenced" and p.get("role_prompt_possible"))]
            commit = phases.get(f"commit.{segment}", {})
            committed = commit.get("result", {}).get("done") if commit.get("state") == "completed" else None
            if committed:
                if unfinished and all(p["operation"] == "review" for p in unfinished):
                    self._recover_team_review(work, unfinished)
                done = Done(**committed)
            elif unfinished:
                self.owner.add_unknown("runtime_phase", {"work_id": work_id,
                                                       "phases": [p["phase_id"] for p in unfinished]})
                for original in unfinished:
                    self._record_recovery_receipt(work, original, "outcome_unknown")
                done = Done(status="unknown", notice="Activity outcome unknown; retained intent is not re-run")
            else:
                paths, uncertain = (self._commit_effect_evidence(work, commit)
                                    if commit.get("state") == "fenced" else ([], False))
                recorded_notice = (next((notice for notice in self.owner.store.list("notices")
                    if notice.get("kind") == "digest" and notice.get("item_id") == "digest/" + work["request_id"]), None)
                    if commit.get("state") == "fenced" and spec["command"] == "digest.run" else None)
                if paths or uncertain:
                    self.owner.add_unknown("runtime_phase", {"work_id": work_id,
                        "phases": [commit["phase_id"]], "paths": paths})
                    done = Done(status="unknown", outcome={"paths": paths},
                                notice="Commit fenced with applied or unresolved Vault effects; inspect paths; not re-run")
                elif recorded_notice:
                    delivery = recorded_notice["delivery"]
                    done = Done(status="failed", outcome={"notice_id": recorded_notice["notice_id"], "delivery": delivery},
                                notice=f"Activity timed out; recorded notice retained (delivery: {delivery}); not re-sent")
                elif commit.get("state") == "fenced" and spec["command"] == "index.embed":
                    done = Done(status="failed", notice="Embedding timed out; existing vectors kept; next run continues")
                else:
                    done = Done(status="failed", notice="Activity timed out; nothing written")
                original = phases.get(payload.get("failed_phase"), {})
                if original.get("state") == "fenced":
                    self._record_recovery_receipt(work, original, "outcome_unknown" if done.status == "unknown" else "failed")
            return self._done(work_id, done)
        if operation == "action":
            self._assert_action_pending(payload)
            if work["status"] != "awaiting_confirmation":
                raise ValueError("human action is not pending on this Work")
            module, name = payload["handler"].split(":", 1)
            fn = getattr(importlib.import_module(module), name)
            artifact = self.last_artifact(work)
            self.assert_current(work_id)
            done = fn(EffectContext(self.owner, work, payload.get("request_id"), payload.get("actor")), artifact)
            with self.owner.store.lock("actions/" + payload["action_id"]):
                # Recovery may have abandoned the Work lock while the handler was blocked.
                # Check its server window and pending identity before either settlement write.
                self.assert_current(work_id)
                self._assert_action_pending(payload)
                state = "applied" if done.status == "completed" else "not_applied"
                self.owner.record_action(work_id, payload.get("request_id"), payload["action"], state, payload["action_id"])
                return self._done(work_id, done)
        if operation == "recover_action":
            with self.owner.store.lock("actions/" + payload["action_id"]):
                self.assert_current(work_id)
                original = work["runtime"]["phases"].get(payload["failed_phase"], {})
                if original.get("state") == "completed" and original["result_digest"] == digest(original["result"]):
                    return original["result"]
                self.owner.record_action(work_id, payload.get("request_id"), payload["action"], "unknown", payload["action_id"])
                self.owner.add_unknown("action", {"work_id": work_id, "action_id": payload["action_id"]})
                self._record_recovery_receipt(work, original, "outcome_unknown")
                return self._done(work_id, Done(status="unknown", notice="Action outcome unknown; not re-run"))
        raise ValueError(f"unknown runtime phase {operation}")

    @staticmethod
    def _bound_segment(work: dict, payload: dict) -> dict:
        index = payload["segment"]
        if index != len(work["segments"]) - 1 or index < 0:
            raise ValueError("stale GraphSegment")
        segment = work["segments"][index]
        lineage = segment["segment"]
        if (payload["segment_digest"] != lineage["segment_digest"] or
                records.core_digest({k: v for k, v in lineage.items() if k != "segment_digest"}) != lineage["segment_digest"]):
            raise ValueError("GraphSegment digest changed after open")
        inventory = {k: segment["records"][k] for k in ("GraphSpec", "GraphNode", "GraphEdge", "GraphAssignment")}
        if payload["accepted_digest"] != records.core_digest({"steps": segment["graph"]["steps"], "inventory": inventory}):
            raise ValueError("executing graph inventory changed after open")
        return segment

    def _graph_role(self, work: dict, payload: dict) -> str:
        segment = self._bound_segment(work, payload)
        node = payload["node_id"]
        role = next((name for name in segment["graph"]["steps"] if records.core_name(name) == node), None)
        assignment = next((row for row in segment["records"]["GraphAssignment"] if row["node_id"] == node), None)
        if role is None or assignment is None:
            raise ValueError("no assigned producer for this node")
        expected = work["admission"]["receipt"]["resolution"]["profiles"][role]
        if (payload["handler_id"] != work_graph.handler(role)
                or self.runtime.handlers.get(payload["handler_id"]) != payload["handler_version"]
                or payload["handler_version"] != work_graph.HANDLER_VERSION
                or assignment["assignment_generation"] != payload["assignment_generation"]
                or assignment["executor_id"] != expected["selected"]
                or payload["step"] != segment["graph"]["steps"].index(role) + 2 or payload["attempt"] != 1):
            raise ValueError("producer handler, executor, generation or invocation identity changed")
        return role

    def _recover_node(self, work: dict, payload: dict) -> dict:
        """Observe the original producer in place; never settle the Work before the graph closes."""
        self._graph_role(work, payload)
        original = {k: v for k, v in payload.items() if k not in ("failed_phase", "error", "abandon")}
        original.update(operation="produce", phase_id=payload["failed_phase"])
        phase = work["runtime"]["phases"].get(original["phase_id"], {})
        if phase and phase["payload_digest"] != records.core_digest(original):
            raise ValueError("producer recovery does not match the original effect")
        if phase.get("state") == "completed" and phase["result_digest"] == digest(phase["result"]):
            return phase["result"]
        if phase.get("state") == "fenced" and not phase.get("role_prompt_possible"):
            status = "failed"
            notice = "Activity timed out; nothing written"
            outcome = "failure"
        else:
            status = outcome = "unknown"
            notice = "Activity outcome unknown; retained intent is not re-run"
            self.owner.add_unknown("runtime_phase", {"work_id": work["work_id"], "phases": [original["phase_id"]]})
        result = {"done": asdict(Done(status=status, notice=notice)), "node_outcome": outcome, "dispatched": True,
                  "assignment_generation": payload["assignment_generation"]}
        self._record_recovery_receipt(work, phase, "failed" if status == "failed" else "outcome_unknown")
        return result

    def _record_recovery_receipt(self, work: dict, phase: dict, outcome: str) -> None:
        if not phase.get("intent") or phase.get("receipt"):
            return
        receipt = records.execution_receipt(phase["intent"], self._now(), outcome)
        # The original can fence between observation and this write. Correlate by exact
        # intent, without replacing an existing receipt or recreating a missing intent.
        def correlate(row):
            current = row["runtime"]["phases"].get(phase["phase_id"], {})
            if current.get("intent") == phase["intent"] and not current.get("receipt"):
                current["receipt"] = receipt
        self.assert_current(work["work_id"])
        self.owner.update_work(work["work_id"], correlate)

    def _recover_team_review(self, work: dict, phases: list[dict]) -> None:
        """Settle the advisory receipt and review together, against the original intent."""
        now = self._now()

        def settle(row):
            pin = row["runtime"]
            if pin["generation"] != work["runtime"]["generation"]:
                raise RuntimeError("stale Owner worker generation; no review settlement admitted")
            for phase in phases:
                current = pin["phases"].get(phase["phase_id"], {})
                if current.get("intent") != phase["intent"] or current.get("receipt"):
                    continue
                current.update(receipt=records.execution_receipt(phase["intent"], now, "outcome_unknown"), advisory=True)
                row["team_review"] = {"status": "unknown", "reason": "Worker stopped during TeamReview; not re-run",
                                      "ratings": {}, "proposals": [], "recorded_at": now, "invocation": None}

        self.assert_current(work["work_id"])
        self.owner.update_work(work["work_id"], settle)

    def _close_graph(self, work: dict, payload: dict) -> None:
        current = self._bound_segment(work, payload)
        index, snapshot, disposition = payload["segment"], payload["snapshot"], payload["disposition"]
        graph_run = current["segment"]["graph_run_id"]
        effects = [{"intent": p["intent"], "receipt": p.get("receipt")}
                   for p in work["runtime"]["phases"].values()
                   if p.get("intent", {}).get("graph_run_id") == graph_run]
        unresolved = [records.effect_id(work, phase_id) for phase_id in payload["unresolved_phases"]]
        progress = {"progress": snapshot, "stop": disposition, "effects": effects, "unresolved_effect_ids": unresolved}
        checkpoint = records.graph_checkpoint(work, index, progress)
        core = records.adopted_core(self.owner.config.root)
        records.validate(core, "GraphCheckpoint", checkpoint)
        assessment = records.stopped_assessment(work, index, self._now()) if disposition else None
        if assessment:
            records.validate(core, "CompletionAssessment", assessment)
        self.assert_current(work["work_id"])

        def change(row):
            segment = row["segments"][index]
            segment.update(checkpoint=checkpoint, graph_progress=progress)
            if assessment:
                segment["records"]["CompletionAssessment"] = [assessment]

        self.owner.update_work(work["work_id"], change)

    def run_static_step(
        self, work_id: str, segment: int, role: str, fn: Callable[[StepContext], dict[str, Any]]
    ) -> dict[str, Any]:
        """Run Owner code as one step and store its artifact as a State blob."""
        step: dict[str, Any] = {
            "step_id": f"s{segment}-{role}",
            "role": role,
            "runtime": "static",
            "status": "running",
            "started_at": self._now(),
            "ended_at": None,
            "artifact": None,
            "invocation": None,
            "error": None,
        }
        self._record_step(work_id, segment, step)
        try:
            artifact = fn(StepContext(self.owner, self.owner.get_work(work_id)))
        except Exception as error:
            step.update(status="failed", ended_at=self._now(), error=str(error))
            self._record_step(work_id, segment, step)
            raise
        step.update(
            status="completed",
            ended_at=self._now(),
            artifact={"blob": self.owner.store.put_json_blob(artifact), "digest": digest(artifact)},
        )
        self._record_step(work_id, segment, step)
        return artifact

    def last_artifact(self, work: dict[str, Any]) -> Any:
        """The artifact of the last completed producing step of the last segment."""
        for segment in reversed(work["segments"]):
            for step in reversed(segment["steps"]):
                if step["status"] == "completed" and step.get("artifact"):
                    return self.owner.store.get_json_blob(step["artifact"]["blob"])
        return None

    # ------------------------------------------------------------ evaluation

    def _record_stopped_evaluation(self, work_id: str) -> None:
        """Keep settled judgments when Work stops after a graph closes, without opening a successor."""
        work = self.owner.get_work(work_id)
        if not work.get("admission") or not work["segments"]:
            return
        index = len(work["segments"]) - 1
        current = work["segments"][index]
        if not current["checkpoint"] or "CompletionAssessment" in current["records"]:
            return
        phases = work["runtime"]["phases"]
        static_phase = phases.get(f"s{index}.evaluate_static", {})
        model_receipt = phases.get(f"s{index}.evaluate_model", {}).get("receipt") or {}
        prepared = current.get("evaluation_input", {}) if static_phase.get("state") == "completed" else {}
        static = prepared.get("judgments", [])
        model = current.get("evaluation_model", {}) if model_receipt.get("outcome") == "succeeded" else {}
        judgments = static + self._lower(model.get("judgments", []), [j for j in static if j["runtime"] == "static"])
        if judgments:
            evaluation = {"officer": work["workspec"].get("evaluation", {}), "invocation": model.get("invocation"),
                          **(current.get("evaluation") or {}), "judgments": judgments}
            current["evaluation"] = evaluation
            inventory = records.evaluation_records(self.owner, work, index, self._now(), stopped=True)
        else:
            evaluation = current.get("evaluation")
            assessment = records.stopped_assessment(work, index, self._now())
            records.validate(records.adopted_core(self.owner.config.root), "CompletionAssessment", assessment)
            inventory = {"CompletionAssessment": [assessment]}
        self.assert_current(work_id)

        def record(row):
            segment = row["segments"][index]
            if "CompletionAssessment" not in segment["records"]:
                segment["evaluation"] = evaluation
                segment["records"].update(inventory)

        self.owner.update_work(work_id, record)

    def _evaluation_static(self, work_id: str, segment: int, artifact: Any) -> None:
        """Prepare static judgments only after the actual graph checkpoint closed."""
        work = self.owner.get_work(work_id)
        ctx = StepContext(self.owner, work)
        criteria = work["workspec"]["criteria"]
        failed = self._failed_step_criteria(work, segment)
        judgments: list[dict[str, Any]] = []
        semantic = []
        if artifact is None:
            judgments = [{"criterion": c["id"], "target": None, "verdict": "unmet",
                          "reason": failed.get(c["id"], "no result artifact to evaluate"), "runtime": "owner"}
                         for c in criteria]
        else:
            for criterion in criteria:
                if criterion.get("runtime") != "static":
                    continue
                check = self.owner.registry.checks[criterion["id"]]
                try:
                    found = list(check(ctx, artifact))
                except Exception as error:  # noqa: BLE001 - A failed criterion plugin is an unmet judgment.
                    found = [{"target": None, "verdict": "unmet", "reason": f"check failed: {error}"}]
                if not found:
                    found = [{"target": None, "verdict": "satisfied", "reason": "nothing to check"}]
                judgments.extend({**judgment, "criterion": criterion["id"], "runtime": "static"} for judgment in found)
            judgments.extend(
                {"criterion": criterion, "target": None, "verdict": "unmet", "reason": reason, "runtime": "owner"}
                for criterion, reason in failed.items()
            )
            semantic = [c["id"] for c in criteria if c.get("runtime") != "static" and c["id"] not in failed]
        prepared = {"artifact_blob": self.owner.store.put_json_blob(artifact),
                    "judgments": judgments, "semantic_ids": semantic}
        self.owner.update_work(work_id, lambda row: row["segments"][segment].update(
            evaluation_input=prepared))

    def _evaluation_model(self, work_id: str, segment: int) -> None:
        work = self.owner.get_work(work_id)
        prepared = work["segments"][segment]["evaluation_input"]
        criteria = [c for c in work["workspec"]["criteria"] if c["id"] in prepared["semantic_ids"]]
        model, invocation = [], None
        if criteria:
            artifact = self.owner.store.get_json_blob(prepared["artifact_blob"])
            static = [j for j in prepared["judgments"] if j["runtime"] == "static"]
            model, invocation = self._model_judgments(work, segment, artifact, criteria, static)
        self.owner.update_work(work_id, lambda row: row["segments"][segment].update(
            evaluation_model={"judgments": model, "invocation": invocation}))

    def _evaluation_commit(self, work_id: str, segment: int) -> dict[str, Any]:
        work = self.owner.get_work(work_id)
        current = work["segments"][segment]
        prepared, model = current["evaluation_input"], current["evaluation_model"]
        static = [j for j in prepared["judgments"] if j["runtime"] == "static"]
        judgments = prepared["judgments"] + self._lower(model["judgments"], static)
        assessment = self.compile_assessment(work["workspec"]["criteria"], judgments)
        evaluation = {"officer": work["workspec"].get("evaluation", {}),
                      "judgments": judgments, "invocation": model["invocation"]}
        remaining = self._remaining_work(assessment, judgments, segment)

        current.update(evaluation=evaluation, assessment=assessment)
        core_inventory = records.evaluation_records(self.owner, work, segment, self._now())

        def change(record: dict[str, Any]) -> None:
            segment_row = record["segments"][segment]
            segment_row.update(evaluation=evaluation, assessment=assessment)
            segment_row["records"].update(core_inventory)
            record["remaining_work"] = remaining

        self.assert_current(work_id)
        self.owner.update_work(work_id, change)
        if work.get("team"):
            from .learning import on_assessment

            on_assessment(self.owner, work_id, work["team"]["manager"], segment,
                          current["graph"]["steps"], assessment)
        return assessment

    @staticmethod
    def compile_assessment(criteria: list[dict[str, Any]], judgments: list[dict[str, Any]]) -> dict[str, Any]:
        """Owner-compiled CompletionAssessment: a criterion is satisfied only if all its judgments are."""
        unmet = []
        for criterion in criteria:
            verdicts = [j["verdict"] for j in judgments if j["criterion"] == criterion["id"]]
            if not verdicts or any(verdict != "satisfied" for verdict in verdicts):
                unmet.append(criterion["id"])
        return {"status": "unmet" if unmet else "satisfied", "unmet": unmet}

    @staticmethod
    def _remaining_work(
        assessment: dict[str, Any], judgments: list[dict[str, Any]], segment: int
    ) -> dict[str, Any] | None:
        """RemainingWork: the unmet criteria with their targets and reasons, or None."""
        if assessment["status"] == "satisfied":
            return None
        gaps = []
        for criterion in assessment["unmet"]:
            failing = [j for j in judgments if j["criterion"] == criterion and j["verdict"] != "satisfied"]
            targets = sorted({j["target"] for j in failing if j.get("target")})
            gaps.append({"criterion": criterion, "targets": targets, "reasons": [j["reason"] for j in failing][:3]})
        signature = digest({"criteria_revision": 1, "criterion_ids": sorted(assessment["unmet"])})
        return {"criteria": assessment["unmet"], "gaps": gaps, "segment": segment, "gap_signature": signature}

    @staticmethod
    def _failed_step_criteria(work: dict[str, Any], segment: int) -> dict[str, str]:
        """Criteria addressed by teammate steps that failed in this segment, with the reason."""
        team = work.get("team")
        if not team:
            return {}
        admitted = {criterion["id"] for criterion in work["workspec"]["criteria"]}
        failed: dict[str, str] = {}
        for step in work["segments"][segment]["steps"]:
            if step["status"] != "failed":
                continue
            for criterion in team["pool"].get(step["role"], {}).get("addresses", []):
                if criterion in admitted:
                    failed.setdefault(criterion, f"step {step['role']} failed: {step.get('error')}")
        return failed

    @staticmethod
    def _lower(model: list[dict[str, Any]], static: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The Owner may only lower a model judgment where a static check failed for its target."""
        failed_targets = {j.get("target") for j in static if j["verdict"] != "satisfied"}
        lowered = []
        for judgment in model:
            if judgment["verdict"] == "satisfied" and judgment.get("target") in failed_targets:
                judgment = {
                    **judgment,
                    "verdict": "unmet",
                    "lowered_from": "satisfied",
                    "reason": f"{judgment['reason']} (lowered: a static check failed for this target)",
                }
            lowered.append(judgment)
        return lowered

    def _model_judgments(
        self,
        work: dict[str, Any],
        segment: int,
        artifact: Any,
        criteria: list[dict[str, Any]],
        static_judgments: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        """The model EvalOfficer (``kos-eval``) judges the semantic criteria from the criteria,
        the static check results and bounded artifact excerpts with their cited evidence. It
        never sees Manager rationale or teammate self-assessment."""
        work_id = work["work_id"]
        pin = work["workspec"].get("evaluation") or {}
        role = pin.get("role", EVAL_ROLE)
        ids = [criterion["id"] for criterion in criteria]
        evidence = Evidence(self.owner, work_id)
        known = set(evidence.table())
        cited = evidence.handles_in(artifact)
        view_criteria = [{"id": c["id"], "text": c.get("text", "")} for c in criteria]
        static = [{k: j.get(k) for k in ("criterion", "target", "verdict", "reason")} for j in static_judgments]

        def tools(binding: roles.RoleBinding) -> dict[str, Callable[..., Any]]:
            def view() -> dict[str, Any]:
                evidence.assert_disclosure()
                return {
                    "criteria": view_criteria,
                    "static_results": static,
                    "artifact": bounded(artifact),
                    "evidence": evidence.excerpts(cited),
                }

            return {"eval_view": view, "feedback": lambda: self._feedback(binding.role)}

        try:
            session = self._invoke(role, f"s{segment}-eval", work_id, "submit_evaluation", tools,
                                   lambda payload: evaluation_problems(payload, ids, known))
        except StepFailed as failure:
            status = "unknown" if isinstance(failure, StepUnknown) else "failed"
            failed = {"officer": pin, "status": status, "error": failure.reason, "invocation": failure.invocation}
            self.assert_current(work_id)
            self.owner.update_work(work_id, lambda record: record["segments"][segment].update(evaluation=failed))
            raise
        invocation = session.context["invocation"]
        if not session.accepted:
            reason = "the EvalOfficer's submission failed validation: " + rejected(session)
            return [
                {"criterion": cid, "target": None, "verdict": "unmet", "reason": reason, "runtime": "model"}
                for cid in ids
            ], invocation
        return [
            {
                "criterion": j["criterion"],
                "target": j.get("target"),
                "verdict": j["verdict"],
                "reason": j.get("reason", ""),
                "runtime": "model",
            }
            for j in session.submission["judgments"]
        ], invocation

    # ------------------------------------------------------------ role sessions

    def _invoke(
        self,
        role: str,
        step_id: str,
        work_id: str,
        submission: str | None,
        tools: Callable[[roles.RoleBinding], dict[str, Callable[..., Any]]],
        validate: Callable[[Any], list[str]],
    ) -> RoleSession:
        """Bind a role to this Work step, take its identity once, and run one session.

        An unavailable profile, route or credential (or any runner error) fails the step
        visibly; an unobservable outcome is unknown. Neither is retried or rerouted.
        """
        runner = self.owner.runner
        self.assert_current(work_id)
        work = self.owner.get_work(work_id)
        resolution = work["admission"]["receipt"]["resolution"]
        declaration = resolution["role_declarations"][role]
        if self.owner.catalog.role(role) != declaration:
            raise StepFailed(role, "admitted role declarations changed; revised admission required")
        invocation: dict[str, Any] | None = None
        try:
            if runner is None:
                raise RoleUnavailable("no role runner is configured")
            executor = resolution["model_bindings"][role]["selected"]
            binding = roles.binding(self.owner.catalog, role, work_id, step_id, submission,
                                    executor=executor, declaration=declaration)
            invocation = dict(runner.identity(binding))
            brief = resolution["brief_digests"].get(role)
            if brief is not None and invocation.get("soul_digest") != brief:
                raise RoleUnavailable("admitted role brief changed; revised admission required")

            def role_window() -> None:
                self._check_cancel(work_id)
                self._assert_generation(work_id)
                self.runtime.assert_activity_window()

            def role_fence() -> None:
                role_window()
                self.assert_current(work_id)
                self._check_cancel(work_id)

            def role_prompt() -> None:
                # The durable generic intent already covers process loss before a receipt. When
                # closing it as fenced, preserve whether pi may have accepted a prompt.
                if (phase := _ROLE_PHASE.get()) is not None:
                    phase["role_prompt_possible"] = True

            session = RoleSession(binding, tools(binding), validate, context={
                "invocation": invocation, "role_window": role_window, "role_fence": role_fence,
                "role_prompt": role_prompt, "role_deadline": self.runtime.role_deadline(),
            })
            roles.run_session(runner, session)
            self.assert_current(work_id)
        except (Cancelled, DispatchFenced):
            raise
        except RoleOutcomeUnknown as error:
            raise StepUnknown(role, str(error), invocation) from error
        except RoleUnavailable as error:
            raise StepFailed(role, f"unavailable: {error}", invocation) from error
        except Exception as error:
            log.exception("role %s failed in %s", role, work_id)
            raise StepFailed(role, f"{type(error).__name__}: {error}", invocation) from error
        return session

    def _feedback(self, role: str) -> dict[str, Any]:
        """Tool ``feedback``: outcomes of this role's own earlier outputs (C9 records them)."""
        items = [
            {key: value for key, value in entry.items() if key != "role"}
            for entry in self.owner.store.read_stream("feedback")
            if entry.get("role") == role
        ]
        return {"items": bounded(items[-20:])}

    # ------------------------------------------------------------ Team flow


    def _admit_team(self, spec: dict[str, Any], hooks: dict[str, Any], capability: dict) -> dict[str, Any]:
        """Resolve the mode and producer pool before the Workflow starts."""
        target = capability.get("target", {})
        criteria = {criterion["id"] for criterion in spec["criteria"]}
        pool = {name: {**entry, "addresses": [cid for cid in entry.get("addresses", []) if cid in criteria]}
                for name, entry in target.get("pool", {}).items()}
        missing = [n for n, e in pool.items() if e.get("runtime") == "static" and n not in hooks.get("static", {})]
        if not target.get("manager") or not pool or missing or "finish" not in hooks:
            raise RuntimeError(f"Team {spec['target']} is not fully declared (manager, pool, static steps, finish)")
        budget = spec.get("budget") or {}
        team = {
            "name": spec["target"],
            "manager": target["manager"],
            "pool": pool,
            "final": next((name for name, entry in pool.items() if entry.get("final")), None),
            "budget": {
                "segments": int(budget.get("segments", TEAM_SEGMENTS)),
                "producer_invocations": int(budget.get("producer_invocations", TEAM_PRODUCERS)),
                "same_gap_repeats": int(budget.get("same_gap_repeats", SAME_GAP_REPEATS)),
            },
        }
        return team

    @staticmethod
    def _producers_used(work: dict[str, Any]) -> int:
        return sum(p["operation"] == "produce" and p.get("result", {}).get("dispatched", True)
                   for p in work["runtime"]["phases"].values())

    @staticmethod
    def _check_composition_budget(work: dict, team: dict, remaining: dict | None, left: int) -> None:
        budget = team["budget"]
        if len(work["segments"]) >= budget["segments"] or left < 1:
            raise ValueError("segment or producer budget exhausted")
        if remaining:
            latest = records.prefixed(remaining["gap_signature"])
            repeats = sum(row["gap_signature"] == latest for segment in work["segments"]
                          for row in segment["records"].get("RemainingWork", []))
            if repeats > budget["same_gap_repeats"]:
                raise ValueError("same-gap successor budget exhausted")

    def _team_view(self, work_id: str, team: dict[str, Any], phase: str) -> dict[str, Any]:
        """Tool ``team_view``: pool, budget, prior segments and RemainingWork. No note content."""
        work = self.owner.get_work(work_id) or {}
        spec = work["workspec"]
        return {
            "phase": phase,
            "capability": spec["capability"],
            "team": team["name"],
            "mode": spec["mode"],
            "pool": [
                {"id": name, "runtime": entry["runtime"], "addresses": entry.get("addresses", [])}
                for name, entry in team["pool"].items()
            ],
            "final": team["final"],
            "criteria": [{"id": c["id"], "runtime": c.get("runtime"), "text": c.get("text", "")} for c in spec["criteria"]],
            "budget": {
                "segments": {"total": team["budget"]["segments"], "used": len(work["segments"])},
                "producer_invocations": {
                    "total": team["budget"]["producer_invocations"],
                    "used": self._producers_used(work),
                },
            },
            "segments": [
                {
                    "index": segment["index"],
                    "steps": [{"teammate": step["role"], "status": step["status"]} for step in segment["steps"]],
                    "assessment": segment["assessment"],
                }
                for segment in work["segments"]
            ],
            "remaining_work": public_remaining(work),
        }

    def _compose(self, work_id: str, team: dict[str, Any]) -> list[str] | Done:
        """The Manager proposes a Graph; the Owner validates it. An authority violation is
        rejected without a corrective turn and no segment starts."""
        work = self.owner.get_work(work_id) or {}
        index = len(work["segments"])
        remaining = work["remaining_work"] if index else None
        left = team["budget"]["producer_invocations"] - self._producers_used(work)
        self._check_composition_budget(work, team, remaining, left)

        def tools(binding: roles.RoleBinding) -> dict[str, Callable[..., Any]]:
            return {
                "team_view": lambda: self._team_view(work_id, team, "graph"),
                "feedback": lambda: self._feedback(binding.role),
            }

        # Check the registered envelope before entering the Manager session. Errors in
        # the Owner's definitions are not correctable Manager decisions.
        work_graph.build(self.owner, work, list(team["pool"]))

        def validate(payload):
            problems = graph_problems(payload, team, left, remaining)
            if not problems:
                work_graph.build(self.owner, work, payload["steps"])
            return bounded(problems)

        try:
            session = self._invoke(team["manager"], f"s{index}-manager", work_id, "submit_graph", tools, validate)
        except StepFailed as failure:
            status = "unknown" if isinstance(failure, StepUnknown) else "failed"
            self._note_composition(work_id, index, status, failure.invocation, [failure.reason])
            raise
        invocation = session.context["invocation"]
        if session.violation:
            self._note_composition(work_id, index, "rejected", invocation, session.diagnostics, violation=True)
            return Done(
                status="failed",
                notice=f"Graph proposal rejected ({session.violation}); no segment started",
            )
        if not session.accepted:
            self._note_composition(work_id, index, "failed", invocation, session.diagnostics)
            notice = f"{team['manager']} proposed no valid Graph: " + rejected(session)
            if remaining:
                return Done(status="unmet", outcome={"unmet": remaining["criteria"],
                                                     "remaining_work": public_remaining(work)}, notice=notice)
            return Done(status="failed", notice=notice)
        self._note_composition(work_id, index, "accepted", invocation, [], attempts=session.attempts)
        return list(session.submission["steps"])

    def _note_composition(
        self, work_id: str, index: int, status: str, invocation: dict[str, Any] | None, diagnostics: list[str],
        **extra: Any,
    ) -> None:
        self.assert_current(work_id)
        entry = {"segment": index, "status": status, "invocation": invocation, "diagnostics": diagnostics,
                 "at": self._now(), **extra}
        self.owner.update_work(work_id, lambda work: work.setdefault("compositions", []).append(entry))


    def _run_model_step(
        self, work_id: str, segment: int, role: str, team: dict[str, Any], hooks: dict[str, Any]
    ) -> Any:
        """One model teammate session; its handoff is validated with one corrective turn."""
        step_id = f"s{segment}-{role}"
        step: dict[str, Any] = {
            "step_id": step_id,
            "role": role,
            "runtime": "model",
            "status": "running",
            "started_at": self._now(),
            "ended_at": None,
            "artifact": None,
            "invocation": None,
            "attempts": 0,
            "error": None,
        }
        self._record_step(work_id, segment, step)
        validator = hooks.get("validate", {}).get(role)

        def validate(payload: Any) -> list[str]:
            if validator is None:
                return [] if isinstance(payload, dict) else ["the handoff must be a JSON object"]
            return list(validator(StepContext(self.owner, self.owner.get_work(work_id)), payload))

        def tools(binding: roles.RoleBinding) -> dict[str, Callable[..., Any]]:
            evidence = Evidence(self.owner, work_id)
            by = binding.step_id
            granted: dict[str, Callable[..., Any]] = {
                "work_context": lambda: self._work_context(work_id, segment, binding, hooks),
                "read": lambda handle=None: evidence.read(handle, by=by),
                "search": lambda query=None, limit=10: evidence.search(query, by=by, limit=limit),
                "related": lambda handle=None, limit=10: evidence.related(handle, by=by, limit=limit),
                "feedback": lambda: self._feedback(binding.role),
            }
            # Team-specific tools ``fn(ctx, step_id, **args)``; the role binding (config/roles.json)
            # still decides exposure.
            for name, fn in hooks.get("tools", {}).items():
                granted[name] = lambda fn=fn, **args: fn(StepContext(self.owner, self.owner.get_work(work_id)), by, **args)
            return granted

        try:
            session = self._invoke(role, step_id, work_id, team["pool"][role].get("submission"), tools, validate)
        except StepFailed as failure:
            step.update(
                status="unknown" if isinstance(failure, StepUnknown) else "failed",
                ended_at=self._now(),
                invocation=failure.invocation,
                error=failure.reason,
            )
            self._record_step(work_id, segment, step)
            raise
        step.update(ended_at=self._now(), invocation=session.context["invocation"], attempts=session.attempts,
                    corrective=bool(session.corrective))
        if not session.accepted:
            step.update(status="failed", error="submission failed validation twice: " + rejected(session))
            self._record_step(work_id, segment, step)
            return None
        artifact = session.submission
        step.update(
            status="completed",
            artifact={"blob": self.owner.store.put_json_blob(artifact), "digest": digest(artifact)},
        )
        self._record_step(work_id, segment, step)
        return artifact

    def _handoffs(self, work: dict[str, Any], before: str | None = None) -> list[dict[str, Any]]:
        """Completed teammate handoffs in order (all segments), stopping at step ``before``."""
        found = []
        for segment in work["segments"]:
            for step in segment["steps"]:
                if step["step_id"] == before:
                    return found
                if step["status"] == "completed" and step.get("artifact"):
                    found.append(
                        {
                            "teammate": step["role"],
                            "segment": segment["index"],
                            "handoff": self.owner.store.get_json_blob(step["artifact"]["blob"]),
                        }
                    )
        return found

    def _work_context(
        self, work_id: str, segment: int, binding: roles.RoleBinding, hooks: dict[str, Any]
    ) -> dict[str, Any]:
        """Tool ``work_context``: the Work objective, mode, focal handles, earlier handoffs and,
        in a successor segment, the RemainingWork it addresses. No paths, IDs or digests."""
        work = self.owner.get_work(work_id) or {}
        spec = work["workspec"]
        view: dict[str, Any] = {
            "capability": spec["capability"],
            "mode": spec["mode"],
            "teammate": binding.role,
            "submission": binding.submission_tool,
        }
        context = hooks.get("context")
        if context is not None:
            view.update(context(StepContext(self.owner, work), binding.step_id))
        view["handoffs"] = bounded(self._handoffs(self.owner.get_work(work_id) or work, binding.step_id))
        if segment and work.get("remaining_work"):
            view["remaining_work"] = public_remaining(work)
        Evidence(self.owner, work_id).assert_disclosure()
        return view

    def _team_result(self, work_id: str, team: dict[str, Any], hooks: dict[str, Any]) -> Any:
        """The artifact the EvalOfficer assesses: by default the final teammate's latest handoff.

        A teammate whose latest step failed contributes nothing."""
        work = self.owner.get_work(work_id) or {}
        latest: dict[str, Any] = {}
        for segment in work["segments"]:
            for step in segment["steps"]:
                if step["status"] == "completed" and step.get("artifact"):
                    latest[step["role"]] = self.owner.store.get_json_blob(step["artifact"]["blob"])
                else:
                    latest.pop(step["role"], None)
        result = hooks.get("result")
        if result is not None:
            return result(StepContext(self.owner, work), latest)
        if team["final"]:
            return latest.get(team["final"])
        return latest or None

    def _team_review(self, work_id: str, team: dict[str, Any]) -> dict[str, Any]:
        """Collect the Manager's advisory review for settlement with the Activity receipt."""
        work = self.owner.get_work(work_id) or {}
        required: list[str] = []
        allowed: list[str] = []
        for segment in work["segments"]:
            for step in segment["steps"]:
                if step["role"] not in allowed:
                    allowed.append(step["role"])
                if step["status"] == "completed" and step.get("artifact") and step["role"] not in required:
                    required.append(step["role"])

        def tools(binding: roles.RoleBinding) -> dict[str, Callable[..., Any]]:
            return {
                "team_view": lambda: {**self._team_view(work_id, team, "team_review"), "producing": required},
                "feedback": lambda: self._feedback(binding.role),
            }

        review: dict[str, Any]
        try:
            session = self._invoke(team["manager"], "review", work_id, "submit_team_review", tools,
                                   lambda payload: review_problems(payload, required, allowed))
        except StepFailed as failure:
            review = {"status": "unknown" if isinstance(failure, StepUnknown) else "failed",
                      "reason": failure.reason, "ratings": {},
                      "proposals": [], "recorded_at": self._now(), "invocation": failure.invocation}
        else:
            if session.accepted:
                payload = session.submission
                review = {
                    "status": "recorded",
                    "ratings": {
                        name: {"rating": value["rating"], "note": value.get("note", "")}
                        for name, value in payload["ratings"].items()
                    },
                    "proposals": [{"text": item["text"], "considered": False} for item in payload.get("proposals", [])],
                    "recorded_at": self._now(),
                    "invocation": session.context["invocation"],
                }
            else:
                review = {"status": "failed", "reason": rejected(session), "ratings": {},
                          "proposals": [], "recorded_at": self._now(), "invocation": session.context["invocation"]}
        return review


# ---------------------------------------------------------------- Owner validation


def public_remaining(work: dict[str, Any]) -> dict[str, Any] | None:
    """RemainingWork as roles see it: criteria with text and the gaps (targets are handles)."""
    remaining = work.get("remaining_work")
    if not remaining:
        return None
    texts = {c["id"]: c.get("text", "") for c in work["workspec"]["criteria"]}
    return {
        "criteria": [{"id": cid, "text": texts.get(cid, "")} for cid in remaining["criteria"]],
        "gaps": [
            {"criterion": gap["criterion"], "targets": gap["targets"], "reasons": bounded(gap["reasons"])}
            for gap in remaining["gaps"]
        ],
    }


def graph_problems(
    payload: Any, team: dict[str, Any], left: int, remaining: dict[str, Any] | None
) -> list[str]:
    """Validate a Manager Graph proposal ``{"steps": [...], "evaluation": "after_last"}``.

    Anything addressing the EvalOfficer raises ``AuthorityViolation`` (no corrective turn).
    """
    if not isinstance(payload, dict):
        return ['submit {"steps": ["<teammate id>", ...], "evaluation": "after_last"}']
    for key in payload:
        name = str(key).lower()
        if key not in ("steps", "evaluation") and ("eval" in name or name in EVAL_FIELDS):
            raise AuthorityViolation("extra field attempts to direct the EvalOfficer")
    if "evaluation" in payload and payload["evaluation"] != "after_last":
        raise AuthorityViolation("the evaluation's position, instructions, inputs and route belong to the Owner")
    steps = payload.get("steps")
    if isinstance(steps, list):
        for item in steps:
            text = item if isinstance(item, str) else canonical(item).decode("utf-8")
            if "eval" in text.lower():
                raise AuthorityViolation("the EvalOfficer is placed by the Owner, not by the Manager")
    problems = []
    if set(payload) - {"steps", "evaluation"}:
        problems.append("only steps and evaluation fields are allowed")
    if "evaluation" not in payload:
        problems.append('evaluation must be "after_last"')
    if not isinstance(steps, list) or not steps or not all(isinstance(item, str) for item in steps):
        problems.append("steps must be a non-empty list of teammate IDs")
        return problems
    pool = team["pool"]
    outside = [item if re.fullmatch(r"[a-z][a-z0-9_]{0,39}", item) else "invalid ID"
               for item in steps[:LIST_LIMIT] if item not in pool]
    if outside:
        problems.append(f"not in the admitted pool: {', '.join(outside)} (pool: {', '.join(pool)})")
    if len(set(steps)) != len(steps):
        problems.append("each teammate appears at most once per segment")
    if team["final"] and steps[-1] != team["final"]:
        problems.append(f"{team['final']} must be the last producer")
    if len(steps) > left:
        problems.append(f"{len(steps)} steps exceed the remaining producer budget of {left}")
    if remaining:
        gap = set(remaining["criteria"])
        idle = [item for item in steps if item in pool and item != team["final"]
                and not gap & set(pool[item].get("addresses", []))]
        if idle:
            problems.append(
                f"a successor addresses only RemainingWork ({', '.join(remaining['criteria'])}); "
                f"{', '.join(idle)} does not address it"
            )
    return problems


def evaluation_problems(payload: Any, criteria: list[str], handles: set[str]) -> list[str]:
    """Validate an EvalOfficer submission ``{"judgments": [...]}`` for the given criteria."""
    if not isinstance(payload, dict) or set(payload) != {"judgments"} or not isinstance(payload["judgments"], list):
        return ['submit {"judgments": [{"criterion", "target", "verdict", "reason"}, ...]}']
    problems = []
    judged = set()
    for number, judgment in enumerate(payload["judgments"], start=1):
        where = f"judgment {number}"
        if not isinstance(judgment, dict):
            problems.append(f"{where}: must be an object")
            continue
        extra = set(judgment) - {"criterion", "target", "verdict", "reason"}
        if extra:
            problems.append(f"{where}: unknown fields {', '.join(sorted(map(str, extra)))}")
        if judgment.get("criterion") not in criteria:
            problems.append(f"{where}: criterion must be one of {', '.join(criteria)}")
        else:
            judged.add(judgment["criterion"])
        if judgment.get("verdict") not in ("satisfied", "unmet"):
            problems.append(f"{where}: verdict must be satisfied or unmet")
        target = judgment.get("target")
        if target is not None and target not in handles:
            problems.append(f"{where}: target must be an evidence handle of this Work or null")
        if not isinstance(judgment.get("reason", ""), str):
            problems.append(f"{where}: reason must be text")
    missing = [criterion for criterion in criteria if criterion not in judged]
    if missing:
        problems.append(f"judge every semantic criterion: missing {', '.join(missing)}")
    return problems


def review_problems(payload: Any, required: list[str], allowed: list[str]) -> list[str]:
    """Validate a TeamReview ``{"ratings": {...}, "proposals": [{"text"}]}`` (≤ 3 proposals)."""
    if not isinstance(payload, dict) or not isinstance(payload.get("ratings"), dict):
        return ['submit {"ratings": {"<teammate>": {"rating": 1-5, "note": "..."}}, "proposals": [{"text": "..."}]}']
    problems = []
    extra = set(payload) - {"ratings", "proposals"}
    if extra:
        problems.append(f"unknown fields: {', '.join(sorted(map(str, extra)))}")
    ratings = payload["ratings"]
    missing = [name for name in required if name not in ratings]
    if missing:
        problems.append(f"rate every producing teammate: missing {', '.join(missing)}")
    outside = [str(name) for name in ratings if name not in allowed]
    if outside:
        problems.append(f"not a teammate of this Work: {', '.join(outside)}")
    for name, value in ratings.items():
        if not isinstance(value, dict) or set(value) - {"rating", "note"}:
            problems.append(f"{name}: a rating is {{\"rating\": 1-5, \"note\": \"...\"}}")
            continue
        rating = value.get("rating")
        if not isinstance(rating, int) or isinstance(rating, bool) or not 1 <= rating <= 5:
            problems.append(f"{name}: rating must be an integer from 1 to 5")
        if not isinstance(value.get("note", ""), str):
            problems.append(f"{name}: note must be text")
    proposals = payload.get("proposals", [])
    if not isinstance(proposals, list) or len(proposals) > MAX_PROPOSALS:
        problems.append(f"proposals must be a list of at most {MAX_PROPOSALS}")
    else:
        for number, item in enumerate(proposals, start=1):
            if not isinstance(item, dict) or set(item) != {"text"} or not isinstance(item["text"], str) \
                    or not item["text"].strip():
                problems.append(f"proposal {number}: must be {{\"text\": \"...\"}}")
    return problems
