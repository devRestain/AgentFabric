"""Pure Core work record builders and ProductForge's immutable State writer."""

from __future__ import annotations

from copy import deepcopy
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

import jsonschema
from operationkit import core, work
from operationkit.canonical import canonical, sha256

from productforge import config
from productforge.models import OPERATION_ID

# Storage keys also disambiguate immutable revisions and graph-local ids.
_ID_FIELDS = {
    "WorkRun": ("work_run_id", "revision"),
    "GraphSegment": ("graph_run_id",),
    "GraphSpec": ("graph_id", "graph_revision"),
    "GraphNode": ("graph_id", "graph_revision", "node_id"),
    "GraphEdge": ("graph_id", "graph_revision", "edge_id"),
    "GraphAssignment": ("graph_id", "graph_revision", "node_id", "assignment_generation"),
    "GraphCheckpoint": ("run_id", "checkpoint_revision"),
    "ExecutionIntent": ("effect_id", "generation"),
    "ExecutionReceipt": ("effect_id", "generation", "outcome"),
    "RunEvaluation": ("evaluation_id",),
    "CompletionAssessment": ("assessment_id",),
    "RemainingWork": ("remaining_work_id",),
}


def load_core(root: Path | None = None) -> core.AdoptedCore:
    base = config.repo_root() if root is None else Path(root)
    return core.load_adopted_core(base / "Core", base / "Operations/ProductForge/config/core-adoption.json")


def live_pins(contract: core.AdoptedCore) -> dict:
    schema = contract.schema("WorkRun")
    return dict(contract.pins("kernel"), schema_version=schema["x-agentfabric-contract"]["profile_version"])


def _record(pins: dict, **fields) -> dict:
    return deepcopy({**fields, **pins, "owner_operation_id": OPERATION_ID})


def _spec_pin(spec: dict) -> dict:
    return {"work_spec_revision": spec["work_spec_revision"], "work_spec_digest": spec["spec_digest"]}


def _graph_pin(graph: dict) -> dict:
    return {key: graph[key] for key in ("graph_id", "graph_revision", "graph_digest")}


def artifact_reference(artifact_id: str, source_revision: str, data: bytes) -> dict:
    """Identify owner-local JSON without promising an export capability."""
    return {"artifact_id": artifact_id, "source_revision": source_revision,
            "owner_operation_id": OPERATION_ID, "media_type": "application/json",
            "content_digest": core.prefixed(sha256(data)), "size_bytes": len(data),
            "classification": "internal", "availability": "unavailable"}


def work_run(pins: dict, spec: dict, *, work_run_id: str, binding_reference: dict, fencing_token: str, **fields) -> dict:
    state = dict(revision=1, control_revision=1, generation=1, state="admitted", graph_run_ids=[],
                 segments_started=0, profile_invocations=0, repeated_gap_count=0, pending_action_ids=[],
                 unresolved_effect_ids=[])
    return _record(pins, **(state | fields), work_id=spec["work_id"], **_spec_pin(spec),
                   work_run_id=work_run_id, binding_reference=binding_reference, fencing_token=fencing_token)


def graph_segment(pins: dict, spec: dict, graph: dict, *, work_run_id: str, graph_run_id: str,
                  segment_index: int, target_criterion_ids: list[str], trigger_kind: str = "initial",
                  input_references: list[dict] | None = None, **trigger) -> dict:
    record = _record(pins, **_graph_pin(graph), **_spec_pin(spec), work_id=spec["work_id"],
                     work_run_id=work_run_id, graph_run_id=graph_run_id, segment_index=segment_index,
                     target_criterion_ids=target_criterion_ids, trigger_kind=trigger_kind,
                     input_references=spec.get("input_references", []) if input_references is None else input_references,
                     **trigger)
    return dict(record, segment_digest=core.core_digest(record))


def graph_spec(pins: dict, *, graph_id: str, graph_revision: int, start_node_id: str, max_steps: int,
               nodes: list[dict], edges: list[dict]) -> dict:
    record = _record(pins, graph_id=graph_id, graph_revision=graph_revision, start_node_id=start_node_id,
                     max_steps=max_steps, profile="graph_enabled", engine_id=config.WORK_ENGINE_ID,
                     engine_version=work.COMPILE_RULES_VERSION, input_semantic_term_ids=[], output_semantic_term_ids=[],
                     node_ids=sorted(node["node_id"] for node in nodes), edge_ids=sorted(edge["edge_id"] for edge in edges))
    return dict(record, graph_digest=work.graph_digest(record, nodes, edges))


def graph_node(*, graph_id: str, graph_revision: int, node_id: str, node_kind: str, max_attempts: int = 1, **fields) -> dict:
    return deepcopy(dict(graph_id=graph_id, graph_revision=graph_revision, node_id=node_id, node_kind=node_kind,
                         max_attempts=max_attempts, input_semantic_term_ids=[], output_semantic_term_ids=[], **fields))


def graph_edge(*, graph_id: str, graph_revision: int, edge_id: str, source_node_id: str, target_node_id: str,
               condition: str, max_traversals: int | None = None) -> dict:
    record = dict(graph_id=graph_id, graph_revision=graph_revision, edge_id=edge_id, source_node_id=source_node_id,
                  target_node_id=target_node_id, condition=condition)
    return record if max_traversals is None else dict(record, max_traversals=max_traversals)


def graph_assignment(pins: dict, spec: dict, candidate: dict, *, graph_id: str, graph_revision: int, node_id: str,
                     work_run_id: str, selection_authority: str, assignment_generation: int = 1,
                     selection_evidence_reference: dict | None = None) -> dict:
    fields = {} if selection_evidence_reference is None else {"selection_evidence_reference": selection_evidence_reference}
    return _record({key: pins[key] for key in ("semantic_version", "semantic_digest")}, **_spec_pin(spec),
                   **candidate, graph_id=graph_id, graph_revision=graph_revision, node_id=node_id,
                   work_run_id=work_run_id, admission_receipt_id=spec["admission_receipt_id"],
                   selection_authority=selection_authority, assignment_generation=assignment_generation, **fields)


def graph_checkpoint(pins: dict, graph: dict, *, node_state, edge_state, attempt_state, **fields) -> dict:
    record = _record(pins, **_graph_pin(graph), node_state_digest=core.core_digest(node_state),
                     edge_state_digest=core.core_digest(edge_state), attempt_state_digest=core.core_digest(attempt_state),
                     **fields)
    return dict(record, checkpoint_digest=core.core_digest(record))


def execution_intent(*, content, **fields) -> dict:
    return _record({}, content_digest=core.core_digest(content), **fields)


def execution_receipt(intent: dict, *, observed_at: str, outcome: str, result_digest: str | None = None) -> dict:
    keys = ("effect_id", "fencing_token", "generation", "content_digest", "work_run_id", "graph_run_id")
    record = _record({}, **{key: intent[key] for key in keys if key in intent}, observed_at=observed_at, outcome=outcome)
    return record if result_digest is None else dict(record, result_digest=result_digest)


def run_evaluation(spec: dict, *, outcomes: dict[str, str], criteria_revision: int = 1, **fields) -> dict:
    """Outcomes use Core assessment terms: satisfied, unmet, or not_run."""
    groups = {"satisfied": [], "unmet": [], "not_run": []}
    for criterion, outcome in sorted(outcomes.items()):
        if outcome not in groups:
            raise ValueError(f"{criterion}: unknown outcome {outcome!r}")
        groups[outcome].append(criterion)
    return _record({}, **_spec_pin(spec), criteria_revision=criteria_revision, criterion_ids=sorted(outcomes),
                   passed_criterion_ids=groups["satisfied"], failed_criterion_ids=groups["unmet"],
                   not_run_criterion_ids=groups["not_run"], **fields)


def completion_assessment(pins: dict, spec: dict, *, criterion_outcomes: list[dict], criteria_revision: int = 1, **fields) -> dict:
    expected = sorted(row["criterion_id"] for row in spec["acceptance_criteria"])
    if sorted(row["criterion_id"] for row in criterion_outcomes) != expected:
        raise ValueError("CompletionAssessment must cover every admitted criterion exactly once")
    complete = all(row["outcome"] == "satisfied" for row in criterion_outcomes)
    return _record(pins, **_spec_pin(spec), work_id=spec["work_id"], criteria_revision=criteria_revision,
                   completion_state="complete" if complete else "incomplete", criterion_outcomes=criterion_outcomes, **fields)


_BUILD_GAP_BYTES = 512


def build_gap_summary(reason: str) -> str:
    """Bound the JSON string payload, including escapes; the result artifact keeps the whole reason."""
    used = 0
    for i, char in enumerate(reason):
        used += len(canonical(char)) - 2  # exclude the surrounding quotes
        if used > _BUILD_GAP_BYTES:
            return reason[:i]
    return reason


def _record_limit(contract: core.AdoptedCore, schema: dict) -> int:
    limit = contract.limits["max_state_record_bytes"]
    return min(schema["x-agentfabric-contract"].get("max_bytes", limit), limit)


def require_build_assessment_capacity(contract: core.AdoptedCore, spec: dict, assessor: str) -> None:
    """Size all three final records at the last admitted segment, before publishing the Work."""
    pins = live_pins(contract)
    run = core.core_id(f"{spec['work_id']}.r{spec['work_spec_revision']}", "pf-run")
    segments = spec.get("continuation_policy", {}).get("max_segments", 1)
    graphs = [core.core_id(f"{run}.s{i}", "pf-run") for i in range(1, segments + 1)]
    graph = graphs[-1]
    evaluation = core.core_id(f"{graph}.eval", "pf-run")
    # Only the result ID follows .limitN retries (at most 6h / 5min). Hash
    # fallback can shorten an ID, so compare every possible suffix width.
    attempts = [core.core_id(evaluation + suffix, "pf-run") for suffix in ("", ".limit1", ".limit99")]
    result = max((core.core_id(f"{eid}.result", "pf-artifact") for eid in attempts), key=len)
    refs = [artifact_reference(result, "r1", b""),
            artifact_reference(core.core_id(f"{evaluation}.evidence", "pf-evidence"), "0" * 40, b"")]
    for ref in refs:
        ref["size_bytes"] = 4294967295
    limits = {kind: _record_limit(contract, contract.schema(kind))
              for kind in ("CompletionAssessment", "RemainingWork", "RunEvaluation")}

    def oversized(criteria: list[dict]) -> str | None:
        ids = [row["criterion_id"] for row in criteria]
        # 'satisfied' is longest; one 'not_run' costs two fewer bytes, exactly
        # offset by 'incomplete'. All gaps maximize RemainingWork separately.
        rows = [dict(criterion_id=cid, outcome="satisfied", evaluation_ids=[evaluation], evidence_references=refs)
                for cid in ids]
        assessment = completion_assessment(
            pins, dict(spec, acceptance_criteria=criteria), criterion_outcomes=rows, work_run_id=run,
            graph_run_ids=graphs, assessment_id=core.core_id(f"{graph}.assessment", "pf-run"),
            assessor_id=assessor, assessed_at="2000-01-01T00:00:00.000000+00:00")
        if len(canonical(assessment)) > limits["CompletionAssessment"]:
            return "CompletionAssessment"
        for row in assessment["criterion_outcomes"]:
            row["outcome"] = "not_run"
        assessment["completion_state"] = "incomplete"
        gaps = remaining_work(pins, assessment, remaining_work_id=core.core_id(f"{graph}.remaining", "pf-run"),
                              summaries=dict.fromkeys(ids, "x" * _BUILD_GAP_BYTES))
        if len(canonical(gaps)) > limits["RemainingWork"]:
            return "RemainingWork"
        record = run_evaluation(spec, run_id=graph, work_run_id=run, evaluation_id=evaluation, evaluator_id=assessor,
                                checkpoint_digest=spec["spec_digest"], evidence_references=refs,
                                outcomes=dict.fromkeys(ids, "not_run"))
        if len(canonical(record)) > limits["RunEvaluation"]:
            return "RunEvaluation"
        return None

    criteria = spec["acceptance_criteria"]
    if kind := oversized(criteria):
        keep = len(criteria) - 1
        while keep and oversized(criteria[:keep]):
            keep -= 1
        raise ValueError(f"BUILD {kind} exceeds the Core {limits[kind]}-byte limit; "
                         f"split off the last {len(criteria) - keep} of {len(criteria)} criteria")


def require_cycle_assessment_capacity(contract: core.AdoptedCore, criteria: list[dict], revision: int, segments: int) -> None:
    """Refuse a Cycle whose all-satisfied assessment could exceed the Core byte limit."""
    # Reserve the full identifier lengths and size_bytes width allowed by Core;
    # each criterion repeats one citation to the compact per-segment proof.
    ident = "x" * 96
    proof = artifact_reference(ident, "r1", b"")
    proof["size_bytes"] = 4294967295
    spec = {"work_id": ident, "work_spec_revision": revision, "spec_digest": proof["content_digest"],
            "acceptance_criteria": criteria}
    rows = [{"criterion_id": row["criterion_id"], "outcome": "satisfied", "evaluation_ids": [ident],
             "evidence_references": [proof]} for row in criteria]
    record = completion_assessment(live_pins(contract), spec, criterion_outcomes=rows, work_run_id=ident,
                                   graph_run_ids=[ident] * segments, assessment_id=ident, assessor_id=ident,
                                   assessed_at="2000-01-01T00:00:00.000000+00:00")
    limit = min(contract.schema("CompletionAssessment")["x-agentfabric-contract"]["max_bytes"],
                contract.limits["max_state_record_bytes"])
    if len(canonical(record)) > limit:
        raise ValueError(f"Cycle criteria cannot fit a CompletionAssessment within the Core {limit}-byte limit")


def remaining_work(pins: dict, assessment: dict, *, remaining_work_id: str, summaries: dict[str, str]) -> dict:
    signature = {"criteria_revision": assessment["criteria_revision"]}
    for outcome in ("unmet", "not_run"):
        signature[f"{outcome}_criterion_ids"] = sorted(row["criterion_id"] for row in assessment["criterion_outcomes"]
                                                       if row["outcome"] == outcome)
    criteria = sorted(signature["unmet_criterion_ids"] + signature["not_run_criterion_ids"])
    if not criteria or set(criteria) != summaries.keys():
        raise ValueError("RemainingWork summaries must match the non-satisfied criteria")
    keys = ("assessment_id", "work_id", "work_run_id", "work_spec_revision", "work_spec_digest")
    return _record(pins, **{key: assessment[key] for key in keys}, **signature,
                   assessment_digest=core.core_digest(assessment), remaining_work_id=remaining_work_id,
                   gap_signature=core.core_digest(signature),
                   gaps=[{"criterion_id": cid, "summary": summaries[cid]} for cid in criteria])


def validate_record(record_type: str, record: dict, contract: core.AdoptedCore) -> bytes:
    """Validate a record against the live frozen schema and its size and pin rules."""
    if record_type not in _ID_FIELDS:
        raise ValueError(f"unsupported work record type: {record_type!r}")
    schema = contract.schema(record_type)
    try:
        jsonschema.Draft202012Validator(schema, format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER).validate(record)
    except jsonschema.ValidationError as error:
        raise ValueError(f"{record_type} schema violation at {error.json_path}: {error.message}") from error
    for key, pin in live_pins(contract).items():
        if key in record and record[key] != pin:
            raise ValueError(f"{record_type}.{key} does not match live Core")
    data = canonical(record)
    limit = _record_limit(contract, schema)
    if len(data) > limit:
        raise ValueError(f"{record_type} exceeds the live Core size limit ({limit} bytes)")
    return data


def publish_json(path: Path, data: bytes) -> None:
    """Publish whole canonical bytes without replacing another writer's file."""
    if path.parent.resolve() != path.parent:
        raise ValueError(f"State path must not traverse symlinks: {path.parent}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(prefix=".pending-", dir=path.parent) as pending:
        pending.write(data)
        pending.flush()
        os.fsync(pending.fileno())
        try:
            os.link(pending.name, path)
        except FileExistsError:
            if path.is_symlink() or not path.is_file() or path.read_bytes() != data:
                raise ValueError(f"refusing to overwrite {path}") from None
            return
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def artifact_path(work_id: str, ref: dict, root: Path | None = None) -> Path:
    artifact_id, revision = ref["artifact_id"], ref["source_revision"]
    if core.core_id(artifact_id, "pf-artifact") != artifact_id or not re.fullmatch(r"[a-zA-Z0-9_.:-]+", revision):
        raise ValueError("Invalid work artifact identity")
    return config.work_dir(work_id, root) / "artifacts" / f"{artifact_id}.{revision}.json"


def write_record(work_id: str, record_type: str, record: dict, *, root: Path | None = None) -> Path:
    """Validate and atomically publish a single immutable record under its Work."""
    base = config.repo_root() if root is None else Path(root).resolve()
    directory = config.work_dir(work_id, base)
    data = validate_record(record_type, record, load_core(base))
    if record.get("work_id", work_id) != work_id or record.get("owner_operation_id", OPERATION_ID) != OPERATION_ID:
        raise ValueError(f"{record_type} does not belong to Work {work_id}")
    key = ".".join(str(record[field]) for field in _ID_FIELDS[record_type])
    record_id = core.core_id(key, "pf-record")
    path = directory / "records" / record_type / f"{record_id}.json"
    publish_json(path, data)
    return path
