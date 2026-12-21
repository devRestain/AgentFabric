"""Read-only proofs from collected BUILD Work and deterministic mailbox redaction."""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import errno
import json
import os
from pathlib import Path
import re
import stat
from string import Formatter
from time import monotonic

from operationkit import core, experience as kit, work
from operationkit.canonical import canonical, sha256
from operationkit.mailbox import Origin

from productforge import config, work_records
from productforge.experience_types import (
    Candidate, CandidatePins, Category, Cursor, EvaluationState, Hold, InlineEvidence,
    Proof, RecordPin, RedactionPolicy, ScanResult,
)
from productforge.models import OPERATION_ID

_REVISION = re.compile(r"r([1-9][0-9]{0,9})")
_DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
_ID = re.compile(r"[a-z][a-z0-9_-]*(?:\.[a-z0-9][a-z0-9_-]*)*")
_SAFE = ("public", "internal")
_STATES = ("satisfied", "unmet", "not_run")
_MAX_REVISION = 2147483647
_TAIL_CHARACTERS = 4000  # The Verify producer's recorded window, not an export limit.
_FAILURE_ROWS = {"cause_message": (str,)}
_TIMEOUT_ROWS = {"ac": (str,), "text": (str,), "command": (str,), "exit_code": (int, type(None)),
                 "stdout_tail": (str,), "stderr_tail": (str,)}
_Rows = tuple[tuple[tuple[str, kit.FieldValue], ...], ...]


@dataclass(frozen=True, slots=True)
class WorkCollected:
    """Pins from a verified admission and already retained Temporal result."""

    work_id: str = field(repr=False)
    revision: int
    result_digest: str  # sha256: digest of exact results/temporal.json bytes
    admitted_at: datetime


@dataclass(frozen=True, slots=True)
class _Settlement:
    proof: Proof
    rows: _Rows = field(repr=False)
    worktree: Path = field(repr=False)


def _digest(data: bytes) -> str:
    return "sha256:" + sha256(data)


def _label(domain: str, data: bytes) -> str:
    return domain + "." + sha256(domain.encode("ascii") + b"\0" + data)


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("inconsistent Experience source proof")


def _pairs(pairs: list[tuple]) -> dict:
    value = dict(pairs)
    _require(len(value) == len(pairs))
    return value


def _invalid_constant(_: str) -> None:
    raise ValueError("non-JSON constant")


def _json(raw: bytes):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_invalid_constant)


def _object(raw: bytes) -> dict:
    value = _json(raw)
    _require(isinstance(value, dict))
    return value


def _utc(value: datetime) -> datetime:
    _require(isinstance(value, datetime) and value.utcoffset() == timedelta(0))
    return value.astimezone(UTC)


def _timestamp(value: str) -> datetime:
    _require(isinstance(value, str) and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)", value) is not None)
    return _utc(datetime.fromisoformat(value))


@contextmanager
def _directory(root_fd: int, path: Path):
    # Check every component on the opened directory, including State's parents.
    fd = os.dup(root_fd)
    try:
        for part in path.parts:
            _require(part not in ("", ".", "..", "/"))
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _names(root_fd: int, path: Path) -> list[str]:
    try:
        with _directory(root_fd, path) as fd:
            return sorted(os.listdir(fd))
    except FileNotFoundError:
        return []


@dataclass(frozen=True, slots=True)
class _Read:
    row: dict
    raw: bytes
    pin: RecordPin


def _read(root_fd: int, path: Path) -> _Read:
    with _directory(root_fd, path.parent) as parent:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            _require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode))
            raw = stream.read()
    return _Read(_object(raw), raw, RecordPin(path.as_posix(), _digest(raw)))


def _time_left(deadline: float | None) -> None:
    if deadline is not None and monotonic() >= deadline:
        raise TimeoutError("Experience proof deadline reached")


def _run_id(value: str) -> str:
    return core.core_id(value, "pf-run")


def _evaluate_id(graph: str) -> str:
    return _run_id(f"{graph}.eval")


def _attempt_id(base: str, retry: int) -> str:
    return _run_id(f"{base}.limit{retry}") if retry else base


def _record_path(directory: Path, kind: str, key: str) -> Path:
    return directory / "records" / kind / f"{core.core_id(key, 'pf-record')}.json"


def _joined(row: dict, **pins) -> None:
    _require(all(type(row.get(k)) is type(v) and row[k] == v for k, v in pins.items()))


def _check_digest(row: dict, field: str) -> None:
    _require(row[field] == core.core_digest({k: v for k, v in row.items() if k != field}))


class _Source:
    def __init__(self, fd: int, directory: Path, contract: core.AdoptedCore, *, deadline: float | None = None):
        self.fd, self.directory, self.contract = fd, directory, contract
        self.deadline = deadline
        self.pins: dict[str, RecordPin] = {}
        self.run_history: dict[int, _Read] = {}
        self.classification = "internal"

    def classify(self, row: dict) -> None:
        if "classification" in row and row["classification"] not in _SAFE:
            self.classification = "unsafe"

    def keep(self, read: _Read) -> dict:
        if read.pin.path in self.pins:
            _require(self.pins[read.pin.path] == read.pin)
        self.pins[read.pin.path] = read.pin
        self.classify(read.row)
        return read.row

    def open(self, path: Path) -> _Read:
        _time_left(self.deadline)
        result = _read(self.fd, path)
        _time_left(self.deadline)
        return result

    def read(self, path: Path) -> dict:
        return self.keep(self.open(path))

    def record(self, kind: str, key: str) -> dict:
        row = self.read(_record_path(self.directory, kind, key))
        work_records.validate_record(kind, row, self.contract)
        _joined(row, owner_operation_id=OPERATION_ID)
        return row

    def final_run(self, run_id: str) -> dict:
        directory = self.directory / "records/WorkRun"
        matches = self.run_history
        for name in _names(self.fd, directory):
            if not name.endswith(".json") or not name.startswith((f"{run_id}.", "pf-record.sha256-")):
                continue
            read = self.open(directory / name)
            row = read.row
            if row.get("work_run_id") != run_id:
                _require(not name.startswith(f"{run_id}."))
                continue
            revision = row["revision"]
            _require(type(revision) is int and 1 <= revision <= _MAX_REVISION and revision not in matches)
            _require(directory / name == _record_path(self.directory, "WorkRun", f"{run_id}.{revision}"))
            matches[revision] = read
        _require(bool(matches))
        row = self.keep(matches[max(matches)])
        work_records.validate_record("WorkRun", row, self.contract)
        return row

    def continued(self, final: dict) -> bool:
        previous = self.run_history.get(final["revision"] - 1)
        _require(previous is not None)
        row = self.keep(previous)
        work_records.validate_record("WorkRun", row, self.contract)
        _joined(row, work_run_id=final["work_run_id"], work_id=final["work_id"], state="running",
                work_spec_revision=final["work_spec_revision"], work_spec_digest=final["work_spec_digest"],
                graph_run_ids=final["graph_run_ids"], fencing_token=final["fencing_token"])
        _require("active_graph_run_id" not in row and not row["unresolved_effect_ids"])
        return row.get("latest_assessment_id") == final["latest_assessment_id"]

    def attempts(self, base: str, graph: str, final: dict, *, common: bool) -> tuple[int, dict, dict, dict] | None:
        # evaluate defaults to generation 1. The retry IDs are siblings of the
        # base ID (not nested in the previous retry); each predecessor must be
        # a settled provider-limit dispatch, never an intent-only or skipped run.
        generation = 1
        attempt = 0
        content_digest = None
        while True:
            effect = _attempt_id(base, attempt)
            key = f"{effect}.{generation}"
            artifact_id = core.core_id(f"{effect}.result", "pf-artifact")
            artifact_path = self.directory / "artifacts" / f"{artifact_id}.r1.json"
            try:
                intent = self.record("ExecutionIntent", key)
            except FileNotFoundError:
                if attempt == 0 or common:
                    # An intent-less dispatch (including a further .limitN) is not
                    # a settled evaluation. An orphan receipt is incomplete proof.
                    for outcome in ("failed", "succeeded", "outcome_unknown"):
                        try:
                            self.record("ExecutionReceipt", f"{key}.{outcome}")
                        except FileNotFoundError:
                            continue
                        raise ValueError("evaluation receipt without intent")
                    try:
                        self.open(artifact_path)
                    except FileNotFoundError:
                        return None
                    raise ValueError("evaluation result without intent")
                raise
            expected = dict(effect_id=effect, generation=generation, fencing_token=final["fencing_token"],
                            work_run_id=final["work_run_id"], graph_run_id=graph)
            _joined(intent, **expected)
            if common and content_digest is not None:
                _joined(intent, content_digest=content_digest)
            content_digest = intent["content_digest"]
            outcomes = ("failed", "succeeded", "outcome_unknown")
            receipts = []
            for outcome in outcomes:
                try:
                    receipt = self.record("ExecutionReceipt", f"{key}.{outcome}")
                except FileNotFoundError:
                    continue
                _joined(receipt, **expected, content_digest=intent["content_digest"], outcome=outcome)
                receipts.append(receipt)
            _require(len(receipts) == 1)
            receipt = receipts[0]
            if common and (receipt["outcome"] == "outcome_unknown" or
                           (receipt["outcome"] == "failed" and "result_digest" not in receipt)):
                return None  # Explicitly unknown or the producer's skipped dispatch.
            _require(receipt["outcome"] != "outcome_unknown")
            read = self.open(artifact_path)
            result = self.keep(read)
            _require(read.pin.digest == receipt["result_digest"])
            if "provider_limit" not in result:
                successor = _attempt_id(base, attempt + 1)
                for kind, suffix in [("ExecutionIntent", ""), *(("ExecutionReceipt", f".{o}") for o in outcomes)]:
                    try:
                        self.open(_record_path(self.directory, kind, f"{successor}.{generation}{suffix}"))
                    except FileNotFoundError:
                        continue
                    raise ValueError("evaluation has a retry after terminal settlement")
                return attempt + 1, receipt, result, work_records.artifact_reference(artifact_id, "r1", read.raw)
            _require(result["provider_limit"] is True and result["failed"] is True and receipt["outcome"] == "failed")
            attempt += 1


def _spec_pin(spec: dict) -> dict:
    return {"work_spec_revision": spec["work_spec_revision"], "work_spec_digest": spec["spec_digest"]}


def _criteria(spec: dict) -> set[str]:
    ids = [row["criterion_id"] for row in spec["acceptance_criteria"]]
    _require(1 <= len(ids) <= 64 and len(set(ids)) == len(ids) and
             all(re.fullmatch(r"ac-[0-9]+-[0-9]+", cid) for cid in ids))
    return set(ids)


def _binding_facts(receipt: dict, spec: dict) -> dict:
    resolution = receipt["resolution"]
    snapshot, definition = resolution["team"], resolution["definition"]
    _require(core.core_digest(snapshot) == resolution["team_digest"])
    _check_digest(definition, "definition_digest")
    method = snapshot["team"]["method"]
    _require(type(method["method_version"]) is int and method == {"method_id": "build", "method_version": 1})
    role = snapshot["team"]["evaluator_role"]
    _joined(definition, target_kind="team", target_name="build", method=method, evaluator_role=role)
    _require(role in snapshot["roles"])
    if "method_contract_ref" in spec:
        _joined(spec["method_contract_ref"], owner_operation_id=OPERATION_ID,
                method_id=method["method_id"], method_version=core.semver(method["method_version"]))
    executor = definition["evaluator_executor_id"]
    bindings = resolution["role_bindings"]
    _require(core.core_digest(bindings) == resolution["role_bindings_digest"])
    refs = bindings["roles"][role]
    _require(isinstance(refs, list) and bool(refs) and refs == definition["role_bindings"][role])
    harness, model, effort = refs[0].split(":")
    _require(executor == f"{harness}.{model.replace('.', '-')}.{effort}" and definition["executor_refs"][executor] == refs[0])
    # Only policy-enumerated identities can leave extract(); no current registry
    # lookup can substitute a different role or executor for the admitted one.
    return {"team_id": definition["target_name"], **method, "evaluator_role_id": role, "evaluator_executor_id": executor}


def _assessment(source: _Source, spec: dict, final: dict, graphs: list[str], *, link: bool) -> tuple[dict, dict]:
    aid = _run_id(f"{graphs[-1]}.assessment")
    row = source.record("CompletionAssessment", aid)
    _joined(row, assessment_id=aid, work_run_id=final["work_run_id"], graph_run_ids=graphs,
            work_id=spec["work_id"], **_spec_pin(spec))
    if link:
        _joined(final, latest_assessment_id=aid, latest_assessment_digest=core.core_digest(row))
    outcomes = {r["criterion_id"]: r["outcome"] for r in row["criterion_outcomes"]}
    for criterion in row["criterion_outcomes"]:
        for ref in criterion["evidence_references"]:
            source.classify(ref)
    _require(len(row["criterion_outcomes"]) == len(outcomes) and outcomes.keys() == _criteria(spec))
    return row, outcomes


def _prior(source: _Source, spec: dict, final: dict, graphs: list[str], *, failure: bool) -> dict:
    if len(graphs) == 1:
        if failure:
            _require("latest_assessment_id" not in final and "latest_assessment_digest" not in final)
        return {}
    # A continued BUILD's GraphSegment pins RemainingWork, which pins that
    # previous assessment, even when WorkRun now points at the current one.
    row, outcomes = _assessment(source, spec, final, graphs[:-1], link=failure)
    remaining = _remaining(source, graphs[-2], row, outcomes)
    segment = source.record("GraphSegment", graphs[-1])
    _joined(segment, trigger_kind="remaining_work", predecessor_graph_run_id=graphs[-2],
            trigger_reference_id=remaining["remaining_work_id"], trigger_digest=core.core_digest(remaining))
    counts = Counter(outcomes.values())
    return {f"prior_{state}": counts[state] for state in _STATES}


def _remaining(source: _Source, graph: str, assessment: dict, outcomes: dict) -> dict:
    rid = _run_id(f"{graph}.remaining")
    remaining = source.record("RemainingWork", rid)
    fields = ("assessment_id", "work_id", "work_run_id", "work_spec_revision", "work_spec_digest", "criteria_revision")
    gaps = {f"{state}_criterion_ids": sorted(cid for cid, outcome in outcomes.items() if outcome == state)
            for state in ("unmet", "not_run")}
    _joined(remaining, remaining_work_id=rid, assessment_digest=core.core_digest(assessment),
            **{k: assessment[k] for k in fields}, **gaps)
    _require(sorted(row["criterion_id"] for row in remaining["gaps"]) ==
             sorted(gaps["unmet_criterion_ids"] + gaps["not_run_criterion_ids"]))
    _require(remaining["gap_signature"] == core.core_digest(dict(gaps, criteria_revision=remaining["criteria_revision"])))
    return remaining


def _verify_timeout(source: _Source, spec: dict, final: dict, collected: dict, checkpoint: dict,
                    base: str, result: dict, result_ref: dict, executor: str, *, project: str | None,
                    worktree: Path | None) -> tuple[EvaluationState, dict, _Rows] | None:
    # The evaluate Activity input retains the *base* effect_id through .limitN
    # dispatches. Its evidence bundle and Evaluation ID therefore use the base.
    graph = checkpoint["run_id"]
    head = collected["integration_head"]
    _require(re.fullmatch(r"[a-f0-9]{40}", head) is not None)
    directory = Path("runs") / base
    read = source.open(directory / "evidence.json")
    bundle = source.keep(read)
    _joined(bundle, checkpoint_digest=checkpoint["checkpoint_digest"], graph_state=checkpoint["state"], integration_head=head)
    bundle_ref = work_records.artifact_reference(core.core_id(f"{base}.evidence", "pf-evidence"), head, read.raw)
    for ref in result["evidence_references"]:
        source.classify(ref)
    _require(result["evidence_references"] == [bundle_ref])

    criteria = _criteria(spec)
    descriptions = {row["criterion_id"]: row["description"] for row in spec["acceptance_criteria"]}
    observations, digests = bundle["command_evidence"], bundle["command_evidence_digests"]
    _require(isinstance(observations, list) and isinstance(digests, dict))
    seen, timed_out = set(), set()
    rows = []
    commands = 0
    for observation in observations:
        ac = observation["ac"]
        _require(re.fullmatch(r"AC-[0-9]+-[0-9]+", ac) is not None and ac.lower() in criteria and ac not in seen)
        seen.add(ac)
        read = source.open(directory / "evidence" / f"{ac}.json")
        raw = source.keep(read)
        _require(read.pin.digest == digests[ac])
        _joined(raw, workflow_id=base, segment=final["segments_started"])
        # Join exact typed data, never consult either record's evidence_file path.
        _joined(raw, **{k: observation[k] for k in ("ac", "command", "status", "exit_code")})
        command = observation["command"]
        if project is not None:
            _joined(raw, project=project, worktree=str(worktree),
                    **{k: observation[k] for k in ("stdout_tail", "stderr_tail")})
            _require(type(observation["exit_code"]) in (int, type(None)))
            for stream in ("stdout", "stderr"):
                tail = observation[f"{stream}_tail"]
                _require(type(tail) is str and len(tail) <= _TAIL_CHARACTERS)
                if command is not None:
                    _require(type(raw[stream]) is str and raw[stream][-_TAIL_CHARACTERS:] == tail)
                else:
                    _require(tail == "" and observation["exit_code"] is None)
        criterion = raw["criterion"]
        _joined(criterion, id=ac, command=command)
        _require(type(criterion["text"]) is str and descriptions[ac.lower()] == f"{ac}: {criterion['text']}")
        if command is None:
            _require(observation["status"] == "observable" and "timed_out" not in observation and "timed_out" not in raw)
            continue
        _require(type(command) is str and bool(command.strip()) and observation["status"] == "pending_review" and
                 type(observation["timed_out"]) is bool and type(observation["runner_error"]) in (str, type(None)))
        _joined(raw, timed_out=observation["timed_out"], runner_error=observation["runner_error"])
        commands += 1
        if observation["timed_out"]:
            _require(observation["runner_error"] is None)
            timed_out.add(ac.lower())
            if project is not None:
                rows.append(dict(ac=ac, text=criterion["text"], command=command, exit_code=observation["exit_code"],
                                 stdout_tail=observation["stdout_tail"], stderr_tail=observation["stderr_tail"]))
    _require({ac.lower() for ac in seen} == criteria and seen == digests.keys())
    if not timed_out:
        return None
    assessment, outcomes = _assessment(source, spec, final, final["graph_run_ids"], link=True)
    if assessment["completion_state"] == "complete" or source.continued(final):
        return None  # Deadline was in a segment that already elected to continue.
    evaluation = source.record("RunEvaluation", base)
    refs = [result_ref, bundle_ref]
    for ref in evaluation["evidence_references"]:
        source.classify(ref)
    _joined(evaluation, work_run_id=final["work_run_id"], run_id=graph, checkpoint_digest=checkpoint["checkpoint_digest"],
            evaluator_id=executor, evaluation_id=base, criteria_revision=assessment["criteria_revision"],
            criterion_ids=sorted(criteria), evidence_references=refs, **_spec_pin(spec))
    _joined(assessment, assessor_id=executor, completion_state="incomplete")
    judgments = result["judgments"]
    terms = {"met": "satisfied", "unmet": "unmet", "not_run": "not_run"}
    _require(len(judgments) == len(outcomes) and {r["ac"].lower(): terms[r["status"]] for r in judgments} == outcomes)
    for field, state in zip(("passed", "failed", "not_run"), _STATES, strict=True):
        _require(sorted(evaluation[f"{field}_criterion_ids"]) == sorted(cid for cid in criteria if outcomes[cid] == state))
    by_state = Counter(outcomes[cid] for cid in timed_out)
    if not (by_state["unmet"] or by_state["not_run"]):
        return None
    for row in assessment["criterion_outcomes"]:
        _joined(row, evidence_references=refs, evaluation_ids=[base])
    try:
        _remaining(source, graph, assessment, outcomes)
    except FileNotFoundError:
        if project is None:
            return None  # Legacy sweep cannot distinguish absent proof from a Director stop.
        raise
    facts = {"verify_deadline_seconds": 900, "timed_out_verify_commands": len(timed_out), "verify_commands": commands,
             "is_verify": True, **{f"timed_out_{state}": by_state[state] for state in _STATES}}
    return (EvaluationState.FAIL if by_state["unmet"] else EvaluationState.UNKNOWN, facts,
            tuple(tuple(row.items()) for row in sorted(rows, key=lambda row: row["ac"])))


def _retained(read, directory: Path, event: WorkCollected) -> tuple[dict, dict, dict]:
    """Check the exact retained revision without loading Core or reading Specs."""
    result = read(directory / "results/temporal.json")
    _require(result.pin.digest == event.result_digest)
    collected = result.row
    _joined(collected, work_id=event.work_id)
    _require(type(collected["segments"]) is int and collected["segments"] >= 0 and
             collected["outcome"] in ("complete", "failed", "return_to_director") and type(collected["questions"]) is list)
    spec = read(directory / "workspec.json").row
    receipt = read(directory / "receipt.json").row
    draft = read(directory / "draft.json").row
    _joined(spec, work_id=event.work_id, work_spec_revision=event.revision, owner_operation_id=OPERATION_ID)
    _require(not work.verify_admission(spec, receipt) and receipt["draft_digest"] == core.core_digest(draft) and
             _timestamp(receipt["admitted_at"]) == _utc(event.admitted_at))
    return collected, spec, receipt


def _potential(collected: dict, spec: dict) -> bool:
    return (collected["outcome"] in ("failed", "return_to_director") and collected["segments"] > 0 and
            (spec["target_kind"], spec["target_name"]) == ("team", "build"))


def _source(source: _Source, work_id: str, revision: int, eligible_from: datetime,
            *, retained: tuple[dict, dict, dict] | None = None) -> Proof | _Settlement | None:
    directory = source.directory / f"r{revision}"
    project = worktree = None
    if retained is None:  # Temporary #84 caller; it exports facts only.
        try:
            collected = source.read(directory / "results/temporal.json")
        except FileNotFoundError:
            return None  # Normal: Director has not collected this revision.
        if collected["outcome"] not in ("failed", "return_to_director") or collected["segments"] == 0:
            return None
        receipt = source.read(directory / "receipt.json")
        if _timestamp(receipt["admitted_at"]) < eligible_from:
            return None
        spec = source.read(directory / "workspec.json")
        if (spec["target_kind"], spec["target_name"]) != ("team", "build"):
            return None
    else:
        collected, spec, receipt = retained
    outcome = collected["outcome"]
    for ref in spec.get("input_references", ()):
        source.classify(ref)
    _joined(spec, work_id=work_id, work_spec_revision=revision, owner_operation_id=OPERATION_ID)
    _require(not work.verify_admission(spec, receipt))
    start = source.read(directory / "temporal-start.json")
    _require(all(isinstance(start[key], str) and start[key] for key in ("workflow_id", "run_id")))
    _joined(collected, work_id=work_id)
    run_id = _run_id(f"{work_id}.r{revision}")
    final = source.final_run(run_id)
    failure = outcome == "failed"
    _joined(final, work_id=work_id, owner_operation_id=OPERATION_ID, state="failed" if failure else "blocked",
            **_spec_pin(spec))
    graphs = final["graph_run_ids"]
    segments = final["segments_started"]
    if final["unresolved_effect_ids"]:
        return None
    _require("active_graph_run_id" not in final and type(collected["segments"]) is int
             and collected["segments"] == segments == len(graphs) and segments >= 1)
    if retained is not None:
        resolution = receipt["resolution"]
        project = config.validate_project_id(resolution["project"])
        worktree = Path(resolution["target"]["integration_worktree"])
        _require(worktree.is_absolute() and worktree != Path(worktree.anchor) and ".." not in worktree.parts)
        _joined(start, workflow_id=f"pf-{work_id}-r{revision}")
        binding_ref = final["binding_reference"]
        artifact_id = core.core_id(f"{run_id}.binding", "pf-artifact")
        binding = source.open(source.directory / "artifacts" / f"{artifact_id}.r1.json")
        _require(binding_ref == work_records.artifact_reference(artifact_id, "r1", binding.raw))
        _joined(source.keep(binding), workflow_id=start["workflow_id"], temporal_run_id=start["run_id"],
                receipt_digest=core.core_digest(receipt))
        expected = (_record_path(Path(), "CompletionAssessment", final["latest_assessment_id"]).as_posix()
                    if "latest_assessment_id" in final else None)
        _joined(collected, assessment_ref=expected)
    graph = graphs[-1]
    _require(graph == _run_id(f"{run_id}.s{segments}"))
    if not failure and (final.get("latest_assessment_id") != _run_id(f"{graph}.assessment") or
                        (retained is not None and collected["questions"])):
        return None  # No current evaluation, or evaluation returned for a Director decision.
    base = _evaluate_id(graph)
    attempts = source.attempts(base, graph, final, common=retained is not None)
    if attempts is None:
        return None
    tries, settled, result, artifact = attempts
    segment = source.record("GraphSegment", graph)
    _joined(segment, work_id=work_id, work_run_id=run_id, graph_run_id=graph, segment_index=segments, **_spec_pin(spec))
    checkpoint_path = _record_path(source.directory, "GraphCheckpoint", f"{graph}.1")
    checkpoint = source.open(checkpoint_path)
    cp = source.keep(checkpoint)
    work_records.validate_record("GraphCheckpoint", cp, source.contract)
    _check_digest(cp, "checkpoint_digest")
    source.classify(final["binding_reference"])
    _joined(cp, run_id=graph, owner_operation_id=OPERATION_ID, checkpoint_revision=1,
            lock_digest=final["binding_reference"]["content_digest"],
            **{k: segment[k] for k in ("graph_id", "graph_revision", "graph_digest")})
    _require(cp["state"] in ("completed", "failed") and not cp.get("active_node_ids") and cp["effect_state"] != "unknown")

    facts = _binding_facts(receipt, spec)
    rows = ()
    if failure:
        if not (settled["outcome"] == "failed" and result.get("failed") is True):
            return None
        try:
            source.record("CompletionAssessment", _run_id(f"{graph}.assessment"))
        except FileNotFoundError:
            pass
        else:
            return None
        if retained is not None:
            # _Run.settle produces precisely this failure artifact from
            # ApplicationError.message, never from the outer Work result.
            _shape(result, ("failed", "summary"))
            _require(type(result["summary"]) is str)
            rows = ((("cause_message", result["summary"]),),)
        category, evaluation = Category.FAILURE, EvaluationState.NOT_EVALUATED
    else:
        if settled["outcome"] != "succeeded" or result.get("failed", False) is not False:
            return None
        timeout = _verify_timeout(source, spec, final, collected, cp, base, result, artifact, facts["evaluator_executor_id"],
                                  project=project, worktree=worktree)
        if timeout is None:
            return None
        category, (evaluation, extra, rows) = Category.TIMEOUT, timeout
        facts.update(extra)
    facts.update(_prior(source, spec, final, graphs, failure=failure),
                 segment_index=segments, segments_started=segments, effect_kind="evaluate",
                 effect_generation=settled["generation"], evaluation_attempts=tries,
                 checkpoint_record_id=_label("checkpoint", checkpoint.raw), classification=source.classification)
    proof = Proof((run_id, final["revision"]), category, _timestamp(settled["observed_at"]), evaluation,
                  checkpoint.pin, cp["checkpoint_revision"], tuple(sorted(source.pins.values(), key=lambda p: p.path)),
                  tuple(sorted(facts.items())))
    return proof if retained is None else _Settlement(proof, rows, worktree)


def _private_id(identity: tuple[str, int]) -> str:
    return _label("local", canonical(identity))


def _cursor(value: Cursor) -> tuple[str, int] | None:
    raw = value.json_text.encode("utf-8")
    key = _json(raw)
    _require(canonical(key) == raw)
    if key is None:
        return None
    _require(isinstance(key, list) and len(key) == 2 and type(key[1]) is int and 1 <= key[1] <= _MAX_REVISION)
    config.work_dir(key[0])  # Validate the private Work key, without reading State.
    return key[0], key[1]


def scan_sources(root: Path, cursor: Cursor, *, eligible_from: datetime, max_proofs: int) -> ScanResult:
    """Visit higher keys in this sweep; missing/invalid proofs are retried next sweep."""
    eligible_from, after = _utc(eligible_from), _cursor(cursor)
    _require(type(max_proofs) is int and max_proofs >= 0)
    if max_proofs == 0:
        return ScanResult((), cursor, (), False)
    proofs, deferred = [], []
    work_root = config.work_root(root).relative_to(root)
    state_root = config.state_root(root).relative_to(root)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    contract = None
    try:
        for work_id in _names(fd, work_root):
            if not config.WORK_ID_RE.fullmatch(work_id) or (after and work_id < after[0]):
                continue
            try:
                directory = config.work_dir(work_id, root).relative_to(config.state_root(root))
            except ValueError:
                continue
            work_dir = work_root / work_id
            try:
                names = _names(fd, work_dir)
            except NotADirectoryError:
                # The owned Work name exists but isn't a real directory.
                deferred.append(_private_id((work_id, 0)))
                continue
            revisions = sorted(int(match[1]) for name in names if (match := _REVISION.fullmatch(name)))
            for revision in revisions:
                key = work_id, revision
                if revision > _MAX_REVISION or (after is not None and key <= after):
                    continue
                if contract is None:
                    contract = work_records.load_core(root)
                with _directory(fd, state_root) as state_fd:
                    try:
                        proof = _source(_Source(state_fd, directory, contract), work_id, revision, eligible_from)
                    except (FileNotFoundError, NotADirectoryError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                        deferred.append(_private_id(key))
                    except OSError as error:
                        if error.errno not in (errno.ELOOP, errno.EISDIR, errno.EACCES, errno.EPERM):
                            raise
                        deferred.append(_private_id(key))
                    else:
                        if proof is not None:
                            proofs.append(proof)
                cursor = Cursor(canonical(key).decode("utf-8"))
                if len(proofs) == max_proofs:
                    return ScanResult(tuple(proofs), cursor, tuple(deferred), False)
        return ScanResult(tuple(proofs), cursor, tuple(deferred), True)
    finally:
        os.close(fd)


_JSON_TYPES = {"string": str, "integer": int, "boolean": bool, "array": list, "object": dict}
_LOCATION = frozenset("team_id method_id method_version evaluator_role_id evaluator_executor_id segment_index "
                      "segments_started effect_kind effect_generation evaluation_attempts".split())
_PRIOR = frozenset(f"prior_{state}" for state in _STATES)
_TIMEOUT = frozenset({"is_verify", "verify_deadline_seconds", "verify_commands", "timed_out_verify_commands",
                      *(f"timed_out_{state}" for state in _STATES)})
_LABEL_FACTS = frozenset({"team_id", "method_id", "evaluator_role_id", "evaluator_executor_id", "effect_kind", "classification"})


def _shape(value, fields) -> None:
    _require(isinstance(value, dict) and value.keys() == set(fields))


def _rule(rule: dict) -> None:
    _require(isinstance(rule, dict) and set(rule) <= {"type", "enum", "minimum", "maximum", "pattern"})
    kind = rule["type"]
    typ = _JSON_TYPES[kind]
    if "enum" in rule:
        _require(isinstance(rule["enum"], list) and bool(rule["enum"]) and
                 all(type(value) is typ for value in rule["enum"]) and len(set(rule["enum"])) == len(rule["enum"]))
    if "minimum" in rule or "maximum" in rule:
        _require(typ is int and type(rule["minimum"]) is type(rule["maximum"]) is int and
                 rule["minimum"] <= rule["maximum"])
    if "pattern" in rule:
        _require(typ is str and isinstance(rule["pattern"], str))
        re.compile(rule["pattern"])


def _fact_rules(rules: dict) -> None:
    for name, rule in rules.items():
        _rule(rule)
        if name in _LABEL_FACTS:
            _require(rule["type"] == "string" and all(_ID.fullmatch(value) and len(value) <= 96 for value in rule["enum"]))
        elif name == "checkpoint_record_id":
            _joined(rule, type="string", pattern=r"checkpoint\.[0-9a-f]{64}")
        elif name == "is_verify":
            _joined(rule, type="boolean", enum=[True])
        else:
            _require(rule["type"] == "integer" and ("enum" in rule or "minimum" in rule))


def _value(rule: dict, value) -> None:
    _require(type(value) is _JSON_TYPES[rule["type"]])
    if "enum" in rule:
        _require(value in rule["enum"])
    if "minimum" in rule:
        _require(rule["minimum"] <= value <= rule["maximum"])
    if "pattern" in rule:
        _require(re.fullmatch(rule["pattern"], value) is not None)


def _template(entry: dict, available: frozenset) -> set[str]:
    _shape(entry, ("text", "placeholders"))
    text, placeholders = entry["text"], entry["placeholders"]
    _require(isinstance(text, str) and bool(text.strip()) and isinstance(placeholders, list) and
             len(placeholders) == len(set(placeholders)))
    used = set()
    for _, name, spec, conversion in Formatter().parse(text):
        if name is not None:
            _require(name in available and not spec and conversion is None)
            used.add(name)
    _require(set(placeholders) == used)
    return used


def _paths(value, path: str = ""):
    yield path or "/", value
    if isinstance(value, dict):
        for key, child in value.items():
            yield from _paths(child, f"{path}/{key}")
    elif isinstance(value, list):
        for child in value:
            yield from _paths(child, f"{path}/*")


def _payload(*, owner: str, instance: str, event: str, source_revision: str, checkpoint_id: str,
             checkpoint_digest: str, occurred_at: str, category: str, evaluation: str, summary: str,
             observation: str, evidence: tuple[InlineEvidence, ...], pins: CandidatePins,
             extractor_version: str, policy_version: str) -> dict:
    identity = [owner, instance, event, source_revision]
    candidate_id = "candidate." + sha256(canonical(identity))[:32]
    references = []
    for item in evidence:
        text = item.text.encode("utf-8")
        references.append(dict(artifact_id=item.artifact_id, owner_operation_id=owner, source_revision="r1",
                               media_type="text/plain", content_digest=_digest(text), size_bytes=len(text),
                               classification="internal", availability="unavailable"))
    body = dict(owner_operation_id=owner, source_instance_id=instance, source_event_id=event,
                source_revision=source_revision,
                source_record=dict(owner_operation_id=owner, record_kind="graph_checkpoint", record_id=checkpoint_id,
                                   source_revision=source_revision, content_digest=checkpoint_digest),
                category=category, classification="internal", observation_summary=summary, occurred_at=occurred_at,
                outcome_state="failed" if category == Category.FAILURE else "timed_out", evaluation_state=evaluation,
                content=dict(observation=observation, evidence=[dict(artifact_id=e.artifact_id, text=e.text) for e in evidence]),
                evidence_references=references, extractor_version=extractor_version, redaction_policy_version=policy_version,
                core_version=pins.core_version, core_digest=pins.core_digest, schema_version=pins.schema_version,
                semantic_version=pins.semantic_version, semantic_digest=pins.semantic_digest,
                semantic_term_ids=list(pins.semantic_term_ids))
    return dict(body, candidate_id=candidate_id, idempotency_key="submission." + candidate_id,
                candidate_fingerprint=core.core_digest(body))


def _wire_rules(policy: dict, category: dict) -> dict:
    _require(not (policy["output_fields"].keys() & category["output_fields"].keys()))
    return policy["output_fields"] | category["output_fields"]


def _check_wire(rules: dict, payload: dict) -> None:
    paths = set()
    for path, value in _paths(payload):
        _value(rules[path], value)
        paths.add(path)
    _require(paths == rules.keys())


def _policy(raw: bytes) -> dict:
    policy = _object(raw)
    _shape(policy, ("format_version", "extractor_version", "redaction_policy_version", "semantic_term_ids",
                    "attempt_count_basis", "allowed_projects", "required_facts", "optional_facts", "location", "prior",
                    "output_fields", "categories"))
    _joined(policy, format_version=2)
    projects = policy["allowed_projects"]
    _require(type(projects) is list and len(set(projects)) == len(projects))
    for project in projects:
        config.validate_project_id(project)
    version, policy_id = policy["extractor_version"], policy["redaction_policy_version"]
    _require(_VERSION.fullmatch(version) is not None and len(version) <= 32 and
             _ID.fullmatch(policy_id) is not None and len(policy_id) <= 64)
    terms = policy["semantic_term_ids"]
    _require(isinstance(terms, list) and terms == sorted(set(terms)) and 1 <= len(terms) <= 4 and all(
        term in {f"agentfabric.core.{suffix}" for suffix in
                 ("experience_candidate", "run_outcome", "run_evaluation", "evidence_availability")} for term in terms))
    _require(isinstance(policy["attempt_count_basis"], str) and bool(policy["attempt_count_basis"].strip()))
    _shape(policy["required_facts"], _LOCATION | {"checkpoint_record_id", "classification"})
    _shape(policy["optional_facts"], _PRIOR)
    _fact_rules(policy["required_facts"] | policy["optional_facts"])
    _require(_template(policy["location"], _LOCATION) == _LOCATION and _template(policy["prior"], _PRIOR) == _PRIOR)
    _shape(policy["categories"], Category)
    for category, entry in policy["categories"].items():
        _shape(entry, ("required_facts", "output_fields", "summary", "observation", "evidence", "row_label"))
        _require(type(entry["row_label"]) is str and bool(entry["row_label"].strip()) and
                 "\n" not in entry["row_label"])
        _shape(entry["required_facts"], _TIMEOUT if category == Category.TIMEOUT else ())
        _shape(entry["output_fields"], ("/category", "/outcome_state", "/evaluation_state"))
        _fact_rules(entry["required_facts"])
        _require(set().union(*(_template(entry[name], _TIMEOUT if category == Category.TIMEOUT else frozenset())
                               for name in ("summary", "observation", "evidence"))) == entry["required_facts"].keys())
        wire_rules = _wire_rules(policy, entry)
        for rule in wire_rules.values():
            _rule(rule)
        # Exercise the same wire builder when loading the policy so a missing
        # field or invalid fixed metadata fails before the journal is opened.
        evaluations = ("not_evaluated",) if category == Category.FAILURE else ("fail", "unknown")
        for evaluation in evaluations:
            example = _payload(owner=OPERATION_ID, instance="opaque", event="event." + "0" * 64,
                               source_revision="r1", checkpoint_id="checkpoint." + "0" * 64,
                               checkpoint_digest="sha256:" + "0" * 64, occurred_at="2026-01-01T00:00:00Z",
                               category=category, evaluation=evaluation, summary="Example", observation="Example",
                               evidence=(InlineEvidence("evidence." + "0" * 64, "Example"),),
                               pins=CandidatePins("0.0.0", "sha256:" + "0" * 64, "0.0.0", "0.0.0",
                                                  "sha256:" + "0" * 64, tuple(terms), 65536),
                               extractor_version=version, policy_version=policy_id)
            _check_wire(wire_rules, example)
    return policy


_POLICY_ERRORS = (ValueError, KeyError, TypeError, AttributeError, re.error, RecursionError, OverflowError)


def load_policy(raw: bytes) -> RedactionPolicy:
    """Fail closed on undeclared vocabulary; keep the exact approved bytes."""
    try:
        _require(type(raw) is bytes)
        policy = _policy(raw)
        return RedactionPolicy(raw, policy["extractor_version"], policy["redaction_policy_version"])
    except _POLICY_ERRORS:
        raise ValueError("invalid Experience redaction policy") from None


def _consistent(proof: Proof, facts: dict) -> None:
    prior = facts.keys() & _PRIOR
    _require(facts["segment_index"] == facts["segments_started"] and
             (prior == _PRIOR if facts["segment_index"] > 1 else not prior) and
             (not prior or 1 <= sum(facts[k] for k in prior) <= 64))
    if proof.category == Category.FAILURE:
        _require(proof.evaluation == EvaluationState.NOT_EVALUATED)
    else:
        counts = [facts[f"timed_out_{state}"] for state in _STATES]
        _require(0 < sum(counts) == facts["timed_out_verify_commands"] <= facts["verify_commands"] and
                 facts["is_verify"] is True and facts["verify_deadline_seconds"] == 900 and
                 (proof.evaluation == EvaluationState.FAIL if counts[1] else
                  counts[2] > 0 and proof.evaluation == EvaluationState.UNKNOWN))


def _render(entry: dict, facts: dict) -> str:
    return entry["text"].format_map({key: str(facts[key]).lower() if type(facts[key]) is bool else facts[key]
                                    for key in entry["placeholders"]})


def _facts(proof: Proof, parsed: dict, entry: dict) -> dict:
    facts = dict(proof.facts)
    _require(len(facts) == len(proof.facts))
    required = parsed["required_facts"] | entry["required_facts"]
    permitted = required | parsed["optional_facts"]
    _require(required.keys() <= facts.keys() <= permitted.keys())
    for name, value in facts.items():
        _value(permitted[name], value)
    _consistent(proof, facts)
    _require(proof.checkpoint in proof.records and type(proof.checkpoint_revision) is int and
             1 <= proof.checkpoint_revision <= _MAX_REVISION and type(proof.identity[1]) is int and
             1 <= proof.identity[1] <= _MAX_REVISION)
    return facts


def _observation(parsed: dict, entry: dict, facts: dict) -> str:
    parts = [_render(entry["observation"], facts), _render(parsed["location"], facts)]
    if _PRIOR <= facts.keys():
        parts.append(_render(parsed["prior"], facts))
    return " ".join(parts)


def extract(proof: Proof, origin: Origin, pins: CandidatePins, policy: RedactionPolicy) -> Candidate | Hold:
    """Build the complete redacted account, without reading files or invoking tools."""
    identity = _private_id(proof.identity)
    try:
        parsed = _policy(policy.raw)
        _require(policy.extractor_version == parsed["extractor_version"] and
                 policy.redaction_policy_version == parsed["redaction_policy_version"])
        entry = parsed["categories"][proof.category]
        if dict(proof.facts).get("classification") != "internal":
            return Hold("unsafe_classification", identity)
        facts = _facts(proof, parsed, entry)
        _require(origin.operation_id == OPERATION_ID and not config.WORK_ID_RE.match(origin.instance) and
                 tuple(parsed["semantic_term_ids"]) == pins.semantic_term_ids)
        _require(all(_VERSION.fullmatch(v) and len(v) <= 32 for v in
                     (pins.core_version, pins.semantic_version, pins.schema_version)) and
                 all(_DIGEST.fullmatch(d) for d in (pins.core_digest, pins.semantic_digest, proof.checkpoint.digest)))
        occurred_at = _utc(proof.occurred_at)
        source_revision = f"r{proof.checkpoint_revision}"
        event = _label("event", canonical([proof.checkpoint.digest, proof.identity[1], origin.instance]))
        summary = _render(entry["summary"], facts)
        evidence = (InlineEvidence(_label("evidence", canonical([event, "settlement"])), _render(entry["evidence"], facts)),)
        observation = _observation(parsed, entry, facts)
        _require(type(pins.max_payload_bytes) is int and pins.max_payload_bytes > 0)
        if not summary.strip() or not observation.strip() or any(not e.text.strip() for e in evidence):
            return Hold("invalid_account", identity)
        if len(summary) > 512 or len(observation) > 65536 or any(len(e.text) > 65536 for e in evidence):
            return Hold("account_too_large", identity)
        payload = _payload(owner=origin.operation_id, instance=origin.instance, event=event, source_revision=source_revision,
                           checkpoint_id=facts["checkpoint_record_id"], checkpoint_digest=proof.checkpoint.digest,
                           occurred_at=occurred_at.isoformat().replace("+00:00", "Z"), category=str(proof.category),
                           evaluation=str(proof.evaluation), summary=summary, observation=observation, evidence=evidence,
                           pins=pins, extractor_version=policy.extractor_version, policy_version=policy.redaction_policy_version)
        _require(payload["classification"] == "internal" and all(ref["classification"] == "internal" for ref in
                                                                 payload["evidence_references"]))
        data = canonical(payload)
        if len(data) > min(pins.max_payload_bytes, 65536):
            return Hold("account_too_large", identity)
        _check_wire(_wire_rules(parsed, entry), payload)
        return Candidate(event, payload["candidate_id"], occurred_at, data, evidence)
    except _POLICY_ERRORS:
        return Hold("invalid_account", identity)


@contextmanager
def _owned_state(root: Path):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with _directory(fd, config.state_root(root).relative_to(root)) as state_fd:
            yield state_fd
    finally:
        os.close(fd)


def _work_pins(root: Path, event: WorkCollected) -> tuple[Path, str, str]:
    state = config.state_root(root)
    directory = config.work_revision_dir(event.work_id, event.revision, root).relative_to(state)
    _require(_DIGEST.fullmatch(event.result_digest) is not None)
    key = canonical([event.work_id, event.revision])
    return directory, _label("collected", key), key.decode("utf-8")


def _row_data(rows: list, category: str) -> None:
    rules = _FAILURE_ROWS if category == Category.FAILURE else _TIMEOUT_ROWS
    _require(type(rows) is list and 1 <= len(rows) <= (1 if category == Category.FAILURE else 64))
    for row in rows:
        _shape(row, rules)
        _require(all(type(row[key]) in types for key, types in rules.items()))
    if category == Category.TIMEOUT:
        ids = [row["ac"] for row in rows]
        _require(ids == sorted(set(ids)) and all(re.fullmatch(r"AC-[0-9]+-[0-9]+", ac) for ac in ids) and
                 all(row["command"].strip() for row in rows))


def _account(settlement: _Settlement, instance: str, parsed: dict) -> kit.Account | kit.Hold:
    proof = settlement.proof
    entry = parsed["categories"][proof.category]
    if dict(proof.facts).get("classification") != "internal":
        return kit.Hold("unsafe_classification")
    facts = _facts(proof, parsed, entry)
    rows = [dict(row) for row in settlement.rows]
    _row_data(rows, proof.category)
    if proof.category == Category.FAILURE:
        message = rows[0]["cause_message"]
        if message.startswith("Schema validation failed at ") or "failed schema validation after corrective prompt" in message:
            return kit.Hold("model_quoting_failure")
    else:
        _require(len(rows) == facts["timed_out_verify_commands"])
    _require(len(instance) <= 96 and _ID.fullmatch(instance) is not None and not config.WORK_ID_RE.fullmatch(instance))
    event = _label("event", canonical([proof.checkpoint.digest, proof.identity[1], instance]))
    home = Path.home()
    roots = ((settlement.worktree, "<WORKTREE>"),)
    if home != settlement.worktree and home != Path(home.anchor):
        roots += ((home, "<HOME>"),)
    return kit.Account(
        source_event_id=event,
        source_record=dict(owner_operation_id=OPERATION_ID, record_kind="graph_checkpoint",
                           record_id=facts["checkpoint_record_id"], source_revision=f"r{proof.checkpoint_revision}",
                           content_digest=proof.checkpoint.digest),
        proof_digest=_digest(canonical([[pin.path, pin.digest] for pin in proof.records])),
        occurred_at=_utc(proof.occurred_at), category=str(proof.category),
        outcome_state="failed" if proof.category == Category.FAILURE else "timed_out",
        evaluation_state=str(proof.evaluation), classification="internal", semantic_term_ids=tuple(parsed["semantic_term_ids"]),
        summary=_render(entry["summary"], facts), observation=_observation(parsed, entry, facts),
        evidence=(kit.Evidence("settlement", _render(entry["evidence"], facts) + " " + entry["row_label"], settlement.rows),),
        mask_roots=roots,
    )


class ProductForgeAdapter:
    """Read a single known Work revision; the common sender owns all delivery."""

    def __init__(self, root: Path | None = None):
        self.root = config.repo_root() if root is None else root

    def load_policy(self, raw: bytes) -> kit.Policy:
        try:
            parsed = _policy(raw)
            return kit.Policy(parsed["extractor_version"], parsed["redaction_policy_version"], parsed)
        except _POLICY_ERRORS:
            raise ValueError("invalid Experience redaction policy") from None

    def capture(self, event_source: WorkCollected, *, deadline: float) -> kit.EventRef | kit.Skip | kit.Defer:
        _time_left(deadline)
        try:
            directory, key, locator = _work_pins(self.root, event_source)
            with _owned_state(self.root) as fd:
                def read(path):
                    _time_left(deadline)
                    return _read(fd, path)

                collected, spec, _ = _retained(read, directory, event_source)
            _time_left(deadline)
            if not _potential(collected, spec):
                return kit.Skip("not_eligible")
            return kit.EventRef(key, event_source.result_digest, _utc(event_source.admitted_at), locator)
        except TimeoutError:
            raise
        except (*_POLICY_ERRORS, OSError):
            return kit.Defer("retention_unverified")

    def extract(self, ref: kit.EventRef, *, instance_id: str, policy: kit.Policy,
                deadline: float) -> kit.Account | kit.Skip | kit.Hold | kit.Defer:
        _time_left(deadline)
        # Core availability is not a defect in any particular locator.
        contract = work_records.load_core(self.root)
        _time_left(deadline)
        try:
            work_id, revision = _json(ref.locator.encode("utf-8"))
            event = WorkCollected(work_id, revision, ref.source_digest, ref.eligible_at)
            directory, key, locator = _work_pins(self.root, event)
            _require((ref.key, ref.locator) == (key, locator))
            with _owned_state(self.root) as fd:
                source = _Source(fd, directory.parent, contract, deadline=deadline)

                def read(path):
                    item = source.open(path)
                    source.keep(item)
                    return item

                retained = _retained(read, directory, event)
                collected, spec, receipt = retained
                if not _potential(collected, spec):
                    return kit.Skip("not_eligible")
                project = config.validate_project_id(receipt["resolution"]["project"])
                parsed = policy.compiled
                if project not in parsed["allowed_projects"]:
                    return kit.Skip("project_not_allowed")
                settlement = _source(source, work_id, revision, ref.eligible_at, retained=retained)
            _time_left(deadline)
        except TimeoutError:
            raise
        except (*_POLICY_ERRORS, OSError):
            return kit.Defer("proof_pending")
        if settlement is None:
            return kit.Skip("not_eligible")
        try:
            return _account(settlement, instance_id, parsed)
        except _POLICY_ERRORS:
            return kit.Hold("invalid_account")

    def check(self, payload: Mapping, *, policy: kit.Policy) -> None:
        """Check Kit's assembled account, including the canonical designated rows."""
        try:
            parsed = policy.compiled
            category = payload["category"]
            entry = parsed["categories"][category]
            _check_wire(_wire_rules(parsed, entry), dict(payload))
            _require(payload["semantic_term_ids"] == parsed["semantic_term_ids"] and
                     payload["extractor_version"] == policy.extractor_version and
                     payload["redaction_policy_version"] == policy.redaction_version)
            inline, = payload["content"]["evidence"]
            ref, = payload["evidence_references"]
            text = inline["text"]
            proof_text, sep, encoded = text.rpartition("\n")
            _require(sep and proof_text.endswith(" " + entry["row_label"]))
            rows = _json(encoded.encode("utf-8"))
            _row_data(rows, category)
            _require(canonical(rows) == encoded.encode("utf-8"))
            for value in (payload["observation_summary"], payload["content"]["observation"], proof_text,
                          *(value for row in rows for value in row.values() if type(value) is str)):
                _require(kit.mask_text(value) == value)
            artifact = "evidence." + sha256(canonical([payload["source_event_id"], "settlement"]))
            data = text.encode("utf-8")
            _require(inline["artifact_id"] == artifact)
            _joined(ref, artifact_id=artifact, size_bytes=len(data), content_digest=_digest(data))
        except _POLICY_ERRORS:
            raise ValueError("invalid Experience disclosure") from None
