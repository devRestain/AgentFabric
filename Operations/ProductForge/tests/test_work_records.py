from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil

import jsonschema
import pytest
from operationkit import core, work
from operationkit.canonical import canonical

from productforge import config, work_records as records

WORK_ID = "pf.example.b1"
RUN_ID = WORK_ID + ".r1"
GRAPH_ID = RUN_ID + ".s1.graph"
GRAPH_RUN_ID = RUN_ID + ".s1"
NOW = "2026-12-11T00:00:00Z"


def copy_core(root: Path):
    src = config.repo_root() / "Core"
    names = {"WorkSpec", "ArtifactReference", *records._ID_FIELDS}
    for relative in ["release/manifest.json", "contracts/catalog.json", *(f"schemas/{n}.schema.json" for n in names)]:
        path = root / "Core" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src / relative, path)
    adoption = root / "Operations/ProductForge/config/core-adoption.json"
    adoption.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(config.operation_root() / "config/core-adoption.json", adoption)


def sample_spec(pins):
    return work.admit_draft({
        "objective": "Keep the behavior.", "target_kind": "team", "target_name": "build",
        "acceptance_criteria": [{"criterion_id": "ac-1-1", "description": "AC-1-1: Keep 한글."}],
    }, work_id=WORK_ID, work_spec_revision=1, admission_receipt_id=WORK_ID + ".admitted",
        owner_operation_id="productforge", pins=pins)


def example_records(contract):
    pins = records.live_pins(contract)
    spec = sample_spec(pins)
    artifact = records.artifact_reference("pf.artifact", "r1", b"{}")
    graph_key = dict(graph_id=GRAPH_ID, graph_revision=1)
    node = records.graph_node(**graph_key, node_id="task", node_kind="task")
    end = records.graph_node(**graph_key, node_id="end", node_kind="terminal")
    edge = records.graph_edge(**graph_key, edge_id="e1", source_node_id="task", target_node_id="end", condition="success")
    graph = records.graph_spec(pins, **graph_key, start_node_id="task", max_steps=2, nodes=[node, end], edges=[edge])
    candidate = dict(executor_id="pf.executor", role_id="implement", role_version="1.0.0",
                     capability_id="productforge.implement", capability_version="1.0.0",
                     role_digest=core.core_digest("role"), capability_digest=core.core_digest("capability"))
    assignment = records.graph_assignment(pins, spec, candidate, **graph_key, node_id="task", work_run_id=RUN_ID,
                                          selection_authority="bounded_manager", selection_evidence_reference=artifact)
    checkpoint = records.graph_checkpoint(
        pins, graph, run_id=GRAPH_RUN_ID, state="completed", assignment_generation=1,
        checkpoint_revision=1, lock_digest=core.core_digest("lock"), policy_revision="1",
        node_state={"task": "success", "end": "success"}, edge_state={"e1": 1}, attempt_state={"task": 1},
        completed_node_ids=["task", "end"], effect_state="reconciled",
    )
    intent = records.execution_intent(effect_id="pf.effect", fencing_token="pf.fence", generation=1,
                                      content={"node_id": "task"}, work_run_id=RUN_ID, graph_run_id=GRAPH_RUN_ID,
                                      issued_at=NOW, expires_at="2026-12-11T00:10:00Z")
    evaluation = records.run_evaluation(spec, run_id=GRAPH_RUN_ID, work_run_id=RUN_ID,
                                        checkpoint_digest=checkpoint["checkpoint_digest"], evaluation_id=RUN_ID + ".eval",
                                        evaluator_id="pf.eval", evidence_references=[artifact], outcomes={"ac-1-1": "unmet"})
    assessment = records.completion_assessment(
        pins, spec, work_run_id=RUN_ID, graph_run_ids=[GRAPH_RUN_ID], assessment_id=RUN_ID + ".assessment",
        assessor_id="pf.eval", assessed_at=NOW, criterion_outcomes=[
            {"criterion_id": "ac-1-1", "outcome": "unmet", "evaluation_ids": [evaluation["evaluation_id"]],
             "evidence_references": [artifact]}
        ],
    )
    return {
        "WorkRun": records.work_run(pins, spec, work_run_id=RUN_ID, binding_reference=artifact, fencing_token="pf.fence"),
        "GraphSegment": records.graph_segment(pins, spec, graph, work_run_id=RUN_ID, graph_run_id=GRAPH_RUN_ID,
                                               segment_index=1, target_criterion_ids=["ac-1-1"]),
        "GraphSpec": graph, "GraphNode": node, "GraphEdge": edge, "GraphAssignment": assignment,
        "GraphCheckpoint": checkpoint, "ExecutionIntent": intent,
        "ExecutionReceipt": records.execution_receipt(intent, observed_at=NOW, outcome="outcome_unknown"),
        "RunEvaluation": evaluation, "CompletionAssessment": assessment,
        "RemainingWork": records.remaining_work(pins, assessment, remaining_work_id=RUN_ID + ".remaining",
                                                summaries={"ac-1-1": "Requires more evidence."}),
    }


def test_build_capacity_accounts_for_both_evidence_references(tmp_path):
    copy_core(tmp_path)
    contract = records.load_core(tmp_path)
    spec = sample_spec(records.live_pins(contract))
    spec["acceptance_criteria"] = [{"criterion_id": f"ac-1-{i}"} for i in range(1, 65)]
    with pytest.raises(ValueError, match="BUILD.*CompletionAssessment.*split"):
        records.require_build_assessment_capacity(contract, spec, "pf.eval")
    spec["acceptance_criteria"] = spec["acceptance_criteria"][:18]
    records.require_build_assessment_capacity(contract, spec, "pf.eval")


def test_later_segment_and_retry_width_change_the_build_split_point():
    contract = records.load_core()
    spec = sample_spec(records.live_pins(contract))
    spec["work_id"] = "pf.examplexxxxxxxxxx.b1"
    spec["acceptance_criteria"] = [{"criterion_id": f"ac-1-{i}"} for i in range(1, 20)]
    records.require_build_assessment_capacity(contract, spec, "pf.eval")
    spec["continuation_policy"] = {"max_segments": 3}
    with pytest.raises(ValueError, match="split off the last 1 of 19"):
        records.require_build_assessment_capacity(contract, spec, "pf.eval")
    spec["acceptance_criteria"].pop()
    records.require_build_assessment_capacity(contract, spec, "pf.eval")


def test_other_final_records_fit_wherever_the_assessment_fits():
    contract = records.load_core()
    pins = records.live_pins(contract)
    spec = sample_spec(pins)
    spec["work_id"] = "pf.x.b1"  # Shorter IDs admit more criteria, and so more gap text.
    ids = [f"ac-1-{i}" for i in range(1, 65)]
    while ids:
        spec["acceptance_criteria"] = [{"criterion_id": cid} for cid in ids]
        try:
            records.require_build_assessment_capacity(contract, spec, "pf.eval")
            break
        except ValueError:
            ids.pop()
    assert len(ids) > 18
    long_id = "pf." + "x" * 90
    refs = [records.artifact_reference(long_id, revision * 40, b"") for revision in "01"]
    rows = [dict(criterion_id=cid, outcome="not_run", evaluation_ids=[long_id], evidence_references=refs) for cid in ids]
    assessment = records.completion_assessment(pins, spec, criterion_outcomes=rows, work_run_id=long_id, graph_run_ids=[long_id],
                                               assessment_id=long_id, assessor_id="pf.eval", assessed_at=NOW)
    summaries = dict.fromkeys(ids, records.build_gap_summary('"' * 1000))
    records.validate_record("RemainingWork", records.remaining_work(pins, assessment, remaining_work_id=long_id,
                                                                    summaries=summaries), contract)
    records.validate_record("RunEvaluation", records.run_evaluation(
        spec, run_id=long_id, work_run_id=long_id, evaluation_id=long_id, evaluator_id="pf.eval", evidence_references=refs,
        checkpoint_digest=spec["spec_digest"], outcomes=dict.fromkeys(ids, "not_run")), contract)


def test_every_record_validates_and_writes_to_owner_state(tmp_path):
    copy_core(tmp_path)
    contract = records.load_core(tmp_path)
    values = example_records(contract)
    for name, record in values.items():
        jsonschema.Draft202012Validator(contract.schema(name)).validate(record)
        path = records.write_record(WORK_ID, name, record, root=tmp_path)
        assert path.parent == config.work_dir(WORK_ID, tmp_path) / "records" / name
        assert path.read_bytes() == canonical(record)
        inode = path.stat().st_ino
        assert records.write_record(WORK_ID, name, record, root=tmp_path) == path
        assert path.stat().st_ino == inode
    assert values["ExecutionReceipt"]["content_digest"] == values["ExecutionIntent"]["content_digest"]
    for kind, name in (("GraphCheckpoint", "checkpoint_digest"), ("GraphSegment", "segment_digest")):
        assert values[kind][name] == core.core_digest({k: v for k, v in values[kind].items() if k != name})
    remaining, assessment = values["RemainingWork"], values["CompletionAssessment"]
    other = records.remaining_work(records.live_pins(contract), assessment, remaining_work_id="pf.next-gaps",
                                   summaries={"ac-1-1": "Different wording."})
    assert remaining["gap_signature"] == other["gap_signature"]


def test_writer_refuses_invalid_oversized_and_conflicting_records(tmp_path):
    copy_core(tmp_path)
    contract = records.load_core(tmp_path)
    values = example_records(contract)
    run = values["WorkRun"]
    directory = config.work_dir(WORK_ID, tmp_path)
    with pytest.raises(ValueError, match=r"WorkRun schema violation"):
        records.write_record(WORK_ID, "WorkRun", dict(run, state="completed"), root=tmp_path)
    with pytest.raises(ValueError, match=r"does not match live Core"):
        records.write_record(WORK_ID, "WorkRun", dict(run, schema_version="2.0.0"), root=tmp_path)
    remaining = dict(values["RemainingWork"], gaps=[{"criterion_id": f"ac-1-{n}", "summary": "가" * 512} for n in range(1, 20)])
    with pytest.raises(ValueError, match=r"size limit"):
        records.write_record(WORK_ID, "RemainingWork", remaining, root=tmp_path)
    assert not directory.exists()

    def publish(state):
        try:
            return records.write_record(WORK_ID, "WorkRun", dict(run, state=state), root=tmp_path)
        except ValueError as error:
            assert str(error).startswith("refusing to overwrite ")
            return None

    with ThreadPoolExecutor(2) as pool:
        winners = [path for path in pool.map(publish, ["admitted", "running"]) if path is not None]
    assert len(winners) == 1
    assert winners[0].read_bytes() in {canonical(run), canonical(dict(run, state="running"))}
    assert len(list(winners[0].parent.iterdir())) == 1
