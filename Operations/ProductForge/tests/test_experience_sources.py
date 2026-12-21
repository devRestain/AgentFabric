import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import errno
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from time import monotonic
from types import SimpleNamespace

import jsonschema
import pytest
from operationkit import core, experience as kit, mailbox, work
from operationkit.canonical import canonical
from operationkit.mailbox import Origin

from productforge import admission, config, experience_sources as sources, registry, work_records as records
from productforge.build_method import CAPABILITIES
from productforge.experience_types import Candidate, CandidatePins, Category, Cursor, EvaluationState, Hold
from test_admission import example  # pytest fixture
from test_work_records import WORK_ID, copy_core

NOW = datetime(2026, 12, 14, 10, tzinfo=UTC)
HEAD = "b" * 40
ROLE = "build_eval"
EXECUTOR = "claude.opus-5-5.high"
FENCE = "pf.fence.fixture"
SENSITIVE = "owner-secret/customer-title https://private.example"
ORIGIN = Origin("opaque.repo", "productforge", "opaque.principal", "opaque.instance")
POLICY_PATH = config.operation_root() / "config/experience-redaction.json"


def write(path, value, *, raw=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(canonical(value) if raw is None else raw)
    return path


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


@pytest.fixture(scope="module")
def resolution():
    reg = registry.load_registry()
    team, team_digest = admission.team_snapshot(reg)
    bindings = registry.scope_bindings(reg.bindings, team["roles"])
    definition = registry.resolve_team("build", CAPABILITIES, registry=reg)
    assert definition["evaluator_executor_id"] == EXECUTOR
    return dict(team=team, team_digest=team_digest, definition=definition,
                role_bindings={"version": 1, "roles": dict(bindings.roles)}, role_bindings_digest=bindings.digest,
                project="private-project", specs_repo="/private/specs",
                target={"integration_worktree": "/fixture/checkout"})


@pytest.fixture
def worktree(tmp_path):
    copy_core(tmp_path)
    return tmp_path


@pytest.fixture
def policy():
    return sources.load_policy(POLICY_PATH.read_bytes())


def pins_for(policy):
    root = config.repo_root()
    schema = json.loads((root / "Core/schemas/ExperienceCandidate.schema.json").read_bytes())
    terms = tuple(json.loads(policy.raw)["semantic_term_ids"])
    live = records.live_pins(records.load_core(root))
    return CandidatePins(live["core_version"], live["core_digest"], schema["x-agentfabric-contract"]["profile_version"],
                         live["semantic_version"], live["semantic_digest"], terms, 65536)


def fixture(root, resolution, *, work_id="pf.private-project.b1", revision=1, admitted=NOW, kind="failure",
            prior=False, retries=0, end_state="unmet", continued=False, diagnostic=SENSITIVE, verify_rows=None):
    contract = records.load_core(root)
    pins = records.live_pins(contract)
    command_rows = {1: (-9, SENSITIVE, "")} if verify_rows is None else verify_rows
    criterion_numbers = sorted({1, 2, *command_rows}, reverse=True)
    acs = [{"criterion_id": f"ac-1-{i}", "description": f"AC-1-{i}: {SENSITIVE}"} for i in criterion_numbers]
    draft = dict(target_kind="team", target_name="build", objective=SENSITIVE, acceptance_criteria=acs)
    spec = work.admit_draft(draft, work_id=work_id, work_spec_revision=revision, owner_operation_id="productforge",
                            admission_receipt_id=core.core_id(f"{work_id}.r{revision}.admission", "pf-admission"), pins=pins)
    receipt = work.admission_receipt(spec, draft=draft, resolution=resolution, admitted_at=admitted, actor="productforge.admission")
    d = config.work_revision_dir(work_id, revision, root)
    run = core.core_id(f"{work_id}.r{revision}", "pf-run")
    graphs = [core.core_id(f"{run}.s{i}", "pf-run") for i in range(1, int(prior) + 2)]
    workflow_id = f"pf-{work_id}-r{revision}"
    files = {
        "draft": write(d / "draft.json", draft), "spec": write(d / "workspec.json", spec),
        "admission": write(d / "receipt.json", receipt),
        "start": write(d / "temporal-start.json", {"workflow_id": workflow_id, "run_id": "fixture-temporal"}),
    }

    def record(kind, row):
        return records.write_record(work_id, kind, row, root=root)

    def artifact(ident, data):
        ref = records.artifact_reference(core.core_id(ident, "pf-artifact"), "r1", data)
        return ref, write(records.artifact_path(work_id, ref, root), None, raw=data)

    binding, files["binding"] = artifact(run + ".binding", canonical({"workflow_id": workflow_id,
        "temporal_run_id": "fixture-temporal", "receipt_digest": core.core_digest(receipt)}))
    previous = remaining = None
    for i, graph in enumerate(graphs, 1):
        g = dict(graph_id=core.core_id(graph + ".graph", "pf-graph"), graph_revision=1, graph_digest=core.core_digest(graph))
        trigger = {} if i == 1 else dict(trigger_kind="remaining_work", predecessor_graph_run_id=graphs[i-2],
                                         trigger_reference_id=remaining["remaining_work_id"], trigger_digest=core.core_digest(remaining))
        files["segment"] = record("GraphSegment", records.graph_segment(
            pins, spec, g, work_run_id=run, graph_run_id=graph, segment_index=i,
            target_criterion_ids=[ac["criterion_id"] for ac in acs], **trigger))
        cp = records.graph_checkpoint(pins, g, node_state=[], edge_state=[], attempt_state=[], run_id=graph,
                                      checkpoint_revision=1, state="completed", assignment_generation=1,
                                      lock_digest=binding["content_digest"], policy_revision="1", completed_node_ids=[],
                                      active_node_ids=[], effect_state="reconciled")
        files[f"checkpoint{i}"] = record("GraphCheckpoint", cp)
        if i < len(graphs):
            previous = records.completion_assessment(
                pins, spec, criterion_outcomes=[dict(criterion_id=ac["criterion_id"], outcome=state,
                    evaluation_ids=[graph + ".eval"], evidence_references=[binding])
                    for ac in acs for state in ["unmet" if ac["criterion_id"] == "ac-1-2" else "satisfied"]], work_run_id=run,
                graph_run_ids=graphs[:i], assessment_id=core.core_id(graph + ".assessment", "pf-run"),
                assessor_id=EXECUTOR, assessed_at=NOW.isoformat())
            record("CompletionAssessment", previous)
            remaining = records.remaining_work(pins, previous, remaining_work_id=core.core_id(graph + ".remaining", "pf-run"),
                                               summaries={"ac-1-2": SENSITIVE})
            record("RemainingWork", remaining)

    base = core.core_id(graph + ".eval", "pf-run")
    result = {"failed": True, "summary": diagnostic}
    assessment = previous
    if kind == "timeout":
        verify_dir = config.run_dir(base, root)
        observations, digests = [], {}
        for i in criterion_numbers:
            command = f"printf {SENSITIVE!r}" if i in command_rows else None
            exit_code, stdout, stderr = command_rows.get(i, (None, "", ""))
            ac = f"AC-1-{i}"
            observed = dict(ac=ac, command=command, status="pending_review" if command else "observable",
                            exit_code=exit_code, stdout_tail=stdout[-4000:], stderr_tail=stderr[-4000:],
                            evidence_file="/not/a/path/to/read")
            if command:
                observed.update(timed_out=True, runner_error=None)
            raw = dict(observed, workflow_id=base, segment=len(graphs), project=resolution["project"],
                       worktree=resolution["target"]["integration_worktree"],
                       criterion={"id": ac, "req": "REQ-1", "text": SENSITIVE, "command": command})
            if command:
                raw.update(stdout=stdout, stderr=stderr)
            data = json.dumps(raw, ensure_ascii=False, indent=2).encode() + b"\n"
            files[f"verify{i}"] = write(verify_dir / "evidence" / f"{ac}.json", None, raw=data)
            observations.append(observed)
            digests[ac] = digest(data)
        bundle = dict(checkpoint_digest=cp["checkpoint_digest"], integration_head=HEAD, graph_state=cp["state"],
                      command_evidence=observations, command_evidence_digests=digests, graph_evidence=[],
                      integrated_diff={"path": "/never/read", "digest": core.core_digest(SENSITIVE)})
        files["bundle"] = write(verify_dir / "evidence.json", bundle)
        evidence = records.artifact_reference(core.core_id(base + ".evidence", "pf-evidence"), HEAD, canonical(bundle))
        result = {"judgments": [dict(ac=f"AC-1-{i}", status=end_state if i == 1 else "met", reason=SENSITIVE)
                                for i in criterion_numbers],
                  "summary": SENSITIVE, "evidence_references": [evidence], "questions": [], "findings": []}

    for retry in range(retries + 1):
        effect = base if not retry else core.core_id(f"{base}.limit{retry}", "pf-run")
        activity = {"activity": "evaluate", "input": {"effect_id": base, "integration_head": HEAD}}
        intent = records.execution_intent(content=activity, effect_id=effect, generation=1, work_run_id=run, graph_run_id=graph,
                                          fencing_token=FENCE, issued_at=NOW.isoformat(),
                                          expires_at=(NOW + timedelta(hours=3)).isoformat())
        files[f"intent{retry}"] = record("ExecutionIntent", intent)
        limited = {"failed": True, "provider_limit": True, "summary": SENSITIVE}
        ref, path = artifact(effect + ".result", canonical(limited if retry < retries else result))
        files[f"artifact{retry}"] = path
        settled = records.execution_receipt(intent, observed_at=(NOW + timedelta(seconds=retry + 1)).isoformat(),
                                            outcome="failed" if retry < retries or kind == "failure" else "succeeded",
                                            result_digest=ref["content_digest"])
        files[f"receipt{retry}"] = record("ExecutionReceipt", settled)

    if kind == "timeout":
        refs = [ref, evidence]
        outcomes = {ac["criterion_id"]: end_state if ac["criterion_id"] == "ac-1-1" and end_state != "met"
                    else "satisfied" for ac in acs}
        ev = records.run_evaluation(spec, outcomes=outcomes, run_id=graph, work_run_id=run,
                                    checkpoint_digest=cp["checkpoint_digest"], evaluation_id=base, evaluator_id=EXECUTOR,
                                    evidence_references=refs)
        files["evaluation"] = record("RunEvaluation", ev)
        assessment = records.completion_assessment(pins, spec, work_run_id=run, graph_run_ids=graphs,
            assessment_id=core.core_id(graph + ".assessment", "pf-run"), assessor_id=EXECUTOR, assessed_at=NOW.isoformat(),
            criterion_outcomes=[dict(criterion_id=ac, outcome=state, evaluation_ids=[base], evidence_references=refs)
                                for ac, state in outcomes.items()])
        files["assessment"] = record("CompletionAssessment", assessment)
        if end_state != "met":
            remaining = records.remaining_work(pins, assessment, remaining_work_id=core.core_id(graph + ".remaining", "pf-run"),
                                               summaries={"ac-1-1": SENSITIVE})
            files["remaining"] = record("RemainingWork", remaining)

    def assessment_pin(row):
        return {"latest_assessment_id": row["assessment_id"], "latest_assessment_digest": core.core_digest(row)} if row else {}

    run_fields = dict(work_run_id=run, binding_reference=binding, fencing_token=FENCE,
                      graph_run_ids=graphs, segments_started=len(graphs))
    files["previous_run"] = record("WorkRun", records.work_run(pins, spec, revision=8, state="running", **run_fields,
                                                               **assessment_pin(assessment if continued else previous)))
    files["final"] = record("WorkRun", records.work_run(pins, spec, revision=9, state="failed" if kind == "failure" else "blocked",
                                                        **run_fields, **assessment_pin(assessment)))
    assessment_ref = (f"records/CompletionAssessment/{core.core_id(assessment['assessment_id'], 'pf-record')}.json"
                      if assessment else None)
    files["collected"] = write(d / "results/temporal.json", dict(work_id=work_id,
        outcome="failed" if kind == "failure" else "return_to_director", segments=len(graphs), integration_head=HEAD,
        assessment_ref=assessment_ref, questions=[], summary=SENSITIVE))
    return files


def scan(root, *, fence=NOW, cursor=Cursor(), cap=10):
    return sources.scan_sources(root, cursor, eligible_from=fence, max_proofs=cap)


def only_proof(root):
    result = scan(root)
    assert result.complete and not result.deferred
    proof, = result.proofs
    return proof


def field_paths(value, parent=""):
    result = {parent or "/"}
    if type(value) is dict:
        for key, item in value.items():
            result |= field_paths(item, parent + "/" + key)
    elif type(value) is list:
        for item in value:
            result |= field_paths(item, parent + "/*")
    return result


@pytest.mark.parametrize(("kind", "state", "expected"), [
    ("failure", "unmet", EvaluationState.NOT_EVALUATED),
    ("timeout", "unmet", EvaluationState.FAIL),
    ("timeout", "not_run", EvaluationState.UNKNOWN),
])
def test_collected_closed_final_segment_and_wire_account(worktree, resolution, policy, kind, state, expected):
    files = fixture(worktree, resolution, kind=kind, end_state=state, prior=True, retries=2)
    # Even harmless changes to GraphCheckpoint serialization bind different raw bytes.
    cp = files["checkpoint2"]
    cp.write_bytes(cp.read_bytes() + b"\n")
    proof = only_proof(worktree)
    assert proof.evaluation is expected and proof.category == Category(kind)
    assert proof.occurred_at == NOW + timedelta(seconds=3)
    assert proof.identity == ("pf.private-project.b1.r1", 9)
    assert proof.checkpoint.path == cp.relative_to(config.state_root(worktree)).as_posix()
    assert proof.checkpoint.digest == digest(cp.read_bytes())
    for pin in proof.records:
        assert pin.digest == digest((config.state_root(worktree) / pin.path).read_bytes())
    facts = dict(proof.facts)
    assert {k: facts[k] for k in ("team_id", "method_id", "method_version", "evaluator_executor_id", "evaluator_role_id",
                                "segment_index", "segments_started", "prior_satisfied", "prior_unmet", "prior_not_run",
                                "effect_kind", "effect_generation", "evaluation_attempts")} == dict(
        team_id="build", method_id="build", method_version=1, evaluator_executor_id=EXECUTOR, evaluator_role_id=ROLE,
        segment_index=2, segments_started=2, prior_satisfied=1, prior_unmet=1, prior_not_run=0,
        effect_kind="evaluate", effect_generation=1, evaluation_attempts=3)

    pins = pins_for(policy)
    candidate = sources.extract(proof, ORIGIN, pins, policy)
    assert isinstance(candidate, Candidate)
    assert candidate == sources.extract(only_proof(worktree), ORIGIN, pins, policy)
    wire = json.loads(candidate.candidate_bytes)
    assert canonical(wire) == candidate.candidate_bytes
    assert wire["source_record"] == dict(owner_operation_id="productforge", record_kind="graph_checkpoint",
        record_id="checkpoint." + hashlib.sha256(b"checkpoint\0" + cp.read_bytes()).hexdigest(), source_revision="r1",
        content_digest=proof.checkpoint.digest)
    event = "event." + hashlib.sha256(b"event\0" + canonical([proof.checkpoint.digest, 9, ORIGIN.instance])).hexdigest()
    ident = "candidate." + hashlib.sha256(canonical(["productforge", ORIGIN.instance, event, "r1"])).hexdigest()[:32]
    assert (candidate.event_id, candidate.candidate_id, wire["source_event_id"]) == (event, ident, event)
    assert wire["idempotency_key"] == "submission." + ident
    identity_fields = {"candidate_id", "idempotency_key", "candidate_fingerprint"}
    assert wire["candidate_fingerprint"] == digest(canonical({k: v for k, v in wire.items() if k not in identity_fields}))
    assert wire["outcome_state"] == ("failed" if kind == "failure" else "timed_out")
    assert wire["evaluation_state"] == expected
    assert wire["classification"] == "internal" and "source_run_id" not in wire
    assert "Previous segment only: 1 satisfied, 1 unmet, 0 not run" in wire["content"]["observation"]
    if kind == "timeout":
        assert "1 of 1 Verify command" in wire["content"]["observation"] and "900-second command deadline" in wire["content"]["observation"]
        assert "sole cause" in wire["content"]["observation"]
    snapshot, = wire["content"]["evidence"]
    ref, = wire["evidence_references"]
    assert snapshot["artifact_id"] == "evidence." + hashlib.sha256(b"evidence\0" + canonical([event, "settlement"])).hexdigest()
    assert ref == dict(artifact_id=snapshot["artifact_id"], source_revision="r1", owner_operation_id="productforge",
                       media_type="text/plain", content_digest=digest(snapshot["text"].encode("utf-8")),
                       size_bytes=len(snapshot["text"].encode("utf-8")), classification="internal", availability="unavailable")
    vocab = json.loads(policy.raw)
    assert field_paths(wire) == vocab["output_fields"].keys() | vocab["categories"][kind]["output_fields"].keys()
    forbidden = (SENSITIVE, "private-project", "/not/a/path", "ac-1-1", "AC-1-1", "stdout", "eval.limit", HEAD)
    assert all(term.encode() not in candidate.candidate_bytes for term in forbidden)
    schema = json.loads((config.repo_root() / "Core/schemas/ExperienceCandidate.schema.json").read_bytes())
    jsonschema.Draft202012Validator(schema, format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER).validate(wire)


def test_effect_ids_match_real_build_and_retry_conventions():
    # Real module loads only in the test subprocess, never in the extractor.
    graphs = ["pf.example.b1.r1.s1", "g" * 89, "g" * 96]
    real = subprocess.check_output([sys.executable, "-c", """
import json, sys
from productforge.work_method import effect_id
from productforge.work_workflow import _id
for graph in sys.argv[1:]:
    base = effect_id(graph + '.eval')
    print(json.dumps([base, _id(base + '.limit1'), _id(base + '.limit2')]))
""", *graphs], text=True).splitlines()
    for graph, line in zip(graphs, real, strict=True):
        base = sources._evaluate_id(graph)
        assert [sources._attempt_id(base, n) for n in range(3)] == json.loads(line)
    assert json.loads(real[1])[1].startswith("pf-run.sha256-")


def test_sources_import_without_work_runtime():
    subprocess.run([sys.executable, "-I", "-c", """
import sys
class Guard:
    def find_spec(self, name, *args):
        if name.split('.')[0] in ('temporalio', 'langgraph') or name in (
            'operationkit.graphrun', 'productforge.work', 'productforge.work_activities',
            'productforge.work_method', 'productforge.build_method', 'productforge.evaluation',
        ):
            raise AssertionError(name)
sys.meta_path.insert(0, Guard())
import productforge.experience_sources
"""], check=True)


def test_unsafe_local_classification_holds_without_relabeling(worktree, resolution, policy):
    files = fixture(worktree, resolution)
    final = json.loads(files["final"].read_bytes())
    final["binding_reference"]["classification"] = "confidential"
    write(files["final"], final)
    proof = only_proof(worktree)
    assert sources.extract(proof, ORIGIN, pins_for(policy), policy).code == "unsafe_classification"


@pytest.mark.parametrize("mutation", ["result_only", "synthetic", "uncollected", "wrong_revision", "wrong_receipt",
    "bad_digest", "unknown", "provider_limit", "missing_predecessor", "skipped_intent", "active_graph", "unresolved",
    "undispatched", "symlink_file", "symlink_dir", "fifo", "bad_admission_time", "missing_start"])
def test_no_failure_from_incomplete_or_ineligible_work(worktree, resolution, mutation):
    files = fixture(worktree, resolution, retries=0 if mutation == "undispatched" else 1)
    def update(key, **fields):
        write(files[key], json.loads(files[key].read_bytes()) | fields)

    if mutation == "result_only":
        files["final"].unlink()
        files["previous_run"].unlink()
    elif mutation == "synthetic":
        update("collected", segments=0)
        update("final", segments_started=0, graph_run_ids=[])
    elif mutation == "uncollected":
        files["collected"].unlink()
    elif mutation == "wrong_revision":
        update("final", work_spec_revision=2)
    elif mutation == "wrong_receipt":
        update("receipt1", fencing_token="other.fence")
    elif mutation == "bad_digest":
        files["artifact1"].write_bytes(files["artifact1"].read_bytes() + b"\n")
    elif mutation == "unknown":
        path = files["receipt1"]
        path.rename(path.with_name(path.name.replace(".failed.json", ".outcome_unknown.json")))
        other = path.with_name(path.name.replace(".failed.json", ".outcome_unknown.json"))
        write(other, json.loads(other.read_bytes()) | {"outcome": "outcome_unknown"})
    elif mutation == "provider_limit":
        update("artifact1", provider_limit=True)
        update("receipt1", result_digest=digest(files["artifact1"].read_bytes()))
    elif mutation == "missing_predecessor":
        files["receipt0"].unlink()
    elif mutation == "skipped_intent":
        row = json.loads(files["receipt0"].read_bytes())
        del row["result_digest"]
        write(files["receipt0"], row)
    elif mutation == "active_graph":
        update("final", active_graph_run_id="pf.other.graph")
    elif mutation == "unresolved":
        update("final", unresolved_effect_ids=["pf.other.effect"])
    elif mutation == "undispatched":
        for name in ("intent0", "receipt0", "artifact0"):
            files[name].unlink()
    elif mutation in ("symlink_file", "symlink_dir"):
        path = files["artifact1"] if mutation == "symlink_file" else files["artifact1"].parent
        replacement = worktree / "test-not-state"
        path.rename(replacement)
        path.symlink_to(replacement, target_is_directory=mutation == "symlink_dir")
    elif mutation == "fifo":
        import os
        files["artifact1"].unlink()
        os.mkfifo(files["artifact1"])
    elif mutation == "bad_admission_time":
        update("admission", admitted_at="2026-12-14T10:00:00")
    else:
        files["start"].unlink()
    result = scan(worktree)
    assert not result.proofs
    if mutation not in ("uncollected", "synthetic", "unresolved", "undispatched"):
        assert result.deferred and all("private-project" not in value for value in result.deferred)
    else:
        assert not result.deferred


@pytest.mark.parametrize("mutation", ["bundle", "wrong_head", "wrong_checkpoint", "raw", "non_verify", "wrong_evaluation",
                                      "wrong_assessment", "remaining", "older_segment", "recovered", "satisfied"])
def test_no_timeout_without_final_verify_and_linked_gap(worktree, resolution, mutation):
    files = fixture(worktree, resolution, kind="timeout", prior=True, continued=mutation == "recovered",
                    end_state="met" if mutation == "satisfied" else "unmet")
    if mutation in ("bundle", "raw", "remaining"):
        f = files["bundle" if mutation == "bundle" else "verify1" if mutation == "raw" else "remaining"]
        if mutation == "remaining":
            write(f, json.loads(f.read_bytes()) | {"assessment_digest": core.core_digest("different")})
        else:
            f.write_bytes(f.read_bytes() + b"\n")
    elif mutation == "older_segment":
        files["checkpoint2"].unlink()
    elif mutation in ("wrong_head", "wrong_checkpoint", "wrong_evaluation", "wrong_assessment"):
        name, field, value = {
            "wrong_head": ("collected", "integration_head", "f" * 40),
            "wrong_checkpoint": ("evaluation", "checkpoint_digest", core.core_digest("stale")),
            "wrong_evaluation": ("evaluation", "not_run_criterion_ids", ["ac-1-1"]),
            "wrong_assessment": ("final", "latest_assessment_digest", core.core_digest("stale")),
        }[mutation]
        write(files[name], json.loads(files[name].read_bytes()) | {field: value})
    elif mutation == "non_verify":
        # A bound evidence shape that claims a timeout for an observable AC
        # cannot establish any command attempt (even with a fresh bundle digest).
        bundle = json.loads(files["bundle"].read_bytes())
        raw = json.loads(files["verify1"].read_bytes())
        raw.update(command=None, status="observable")
        raw["criterion"]["command"] = None
        write(files["verify1"], raw)
        bundle["command_evidence"][0].update(command=None, status="observable")
        bundle["command_evidence_digests"]["AC-1-1"] = digest(files["verify1"].read_bytes())
        write(files["bundle"], bundle)
        result = json.loads(files["artifact0"].read_bytes())
        result["evidence_references"][0].update(content_digest=digest(files["bundle"].read_bytes()),
                                                 size_bytes=files["bundle"].stat().st_size)
        write(files["artifact0"], result)
        settled = json.loads(files["receipt0"].read_bytes())
        write(files["receipt0"], settled | {"result_digest": digest(files["artifact0"].read_bytes())})
    assert not scan(worktree).proofs


def test_blocked_verify_timeout_without_remaining_work_is_not_deferred(worktree, resolution):
    files = fixture(worktree, resolution, kind="timeout", prior=True)
    collected = json.loads(files["collected"].read_bytes())
    write(files["collected"], collected | {"questions": [{"requirement": "REQ-1", "text": SENSITIVE,
                                                          "blocking": True, "raised_by": "build_eval"}]})
    files["remaining"].unlink()
    result = scan(worktree)
    assert result.complete and not result.proofs and not result.deferred


@pytest.mark.parametrize("error", [errno.EISDIR, errno.EACCES, errno.EPERM])
def test_file_read_error_defers_only_affected_revision(worktree, resolution, monkeypatch, error):
    first = fixture(worktree, resolution)
    fixture(worktree, resolution, revision=2)
    unreadable = first["artifact0"].relative_to(config.state_root(worktree))
    read = sources._read

    def fail_one_revision(fd, path):
        if path == unreadable:
            raise OSError(error, "fixture cannot read record")
        return read(fd, path)

    with monkeypatch.context() as patch:
        patch.setattr(sources, "_read", fail_one_revision)
        result = scan(worktree)
    assert result.complete and result.cursor.json_text == '["pf.private-project.b1",2]'
    assert len(result.deferred) == 1 and "private-project" not in result.deferred[0]
    assert [p.identity[0] for p in result.proofs] == ["pf.private-project.b1.r2"]
    assert [p.identity[0] for p in scan(worktree).proofs] == ["pf.private-project.b1.r1", "pf.private-project.b1.r2"]


def test_fence_sweep_late_proofs_lower_keys_and_capacity(worktree, resolution):
    early = fixture(worktree, resolution, work_id="pf.a.b1", admitted=NOW-timedelta(microseconds=1))
    late = fixture(worktree, resolution, work_id="pf.b.b1", admitted=NOW+timedelta(microseconds=1))
    higher = fixture(worktree, resolution, work_id="pf.z.b1")
    pending = late["receipt0"].read_bytes()
    late["receipt0"].unlink()
    # The earlier admission is excluded even though its receipt observes a later occurrence.
    assert early["collected"].exists() and higher["collected"].exists()
    first = scan(worktree, cap=1)
    assert not first.complete and len(first.deferred) == 1 and first.proofs[0].identity[0] == "pf.z.b1.r1"
    assert scan(worktree, cap=0, cursor=first.cursor).cursor == first.cursor
    write(late["receipt0"], None, raw=pending)
    fixture(worktree, resolution, work_id="pf.ab.b1")
    assert scan(worktree, cursor=first.cursor).proofs == ()
    assert scan(worktree, cursor=first.cursor).complete
    restarted = scan(worktree)
    assert [p.identity[0] for p in restarted.proofs] == ["pf.ab.b1.r1", "pf.b.b1.r1", "pf.z.b1.r1"]
    assert scan(worktree, fence=NOW+timedelta(microseconds=1)).proofs == (restarted.proofs[1],)
    with pytest.raises(ValueError):
        scan(worktree, fence=NOW.replace(tzinfo=None))
    with pytest.raises(ValueError):
        scan(worktree, cursor=Cursor(" null"))


@pytest.mark.parametrize("invalid", ["undeclared_fact", "bad_type", "bad_enum", "bad_range", "inconsistent", "partial_prior",
                                      "wrong_evaluation", "confidential", "restricted"])
def test_reject_non_vocabulary_or_inconsistent_accounts(worktree, resolution, policy, invalid):
    fixture(worktree, resolution, kind="timeout", prior=True)
    proof = only_proof(worktree)
    facts = dict(proof.facts)
    changes = {"undeclared_fact": ("detail", SENSITIVE), "bad_type": ("timed_out_verify_commands", True),
               "bad_enum": ("evaluator_executor_id", "pi.someone-else.high"), "bad_range": ("evaluation_attempts", 0),
               "inconsistent": ("timed_out_unmet", 0), "confidential": ("classification", "confidential"),
               "restricted": ("classification", "restricted")}
    if invalid in changes:
        key, value = changes[invalid]
        facts[key] = value
    elif invalid == "partial_prior":
        del facts["prior_unmet"]
    else:
        proof = replace(proof, evaluation=EvaluationState.NOT_EVALUATED)
    hold = sources.extract(replace(proof, facts=tuple(facts.items())), ORIGIN, pins_for(policy), policy)
    assert isinstance(hold, Hold) and "private-project" not in hold.identity
    assert hold.code == ("unsafe_classification" if invalid in ("confidential", "restricted") else "invalid_account")


@pytest.mark.parametrize("mutation", ["unknown_top_level", "missing_wire_field", "unknown_wire_field", "unknown_placeholder",
                                      "unused_placeholder", "format_conversion", "open_label", "invalid_fact_range", "duplicate_json_key"])
def test_strict_policy_load(policy, mutation):
    doc = json.loads(policy.raw)
    if mutation == "unknown_top_level":
        doc["additional"] = True
    elif mutation == "missing_wire_field":
        del doc["output_fields"]["/evidence_references/*/content_digest"]
    elif mutation == "unknown_wire_field":
        doc["output_fields"]["/source_run_id"] = {"type": "string"}
    elif mutation == "unknown_placeholder":
        doc["location"]["text"] += " {project}"
    elif mutation == "unused_placeholder":
        doc["location"]["text"] = doc["location"]["text"].replace("{team_id}", "build")
    elif mutation == "format_conversion":
        doc["location"]["text"] = doc["location"]["text"].replace("{team_id}", "{team_id!r}")
    elif mutation == "open_label":
        doc["required_facts"]["evaluator_role_id"] = {"type": "string", "pattern": ".*"}
    elif mutation == "invalid_fact_range":
        doc["required_facts"]["segment_index"]["minimum"] = True
    data = canonical(doc) if mutation != "duplicate_json_key" else b'{"format_version":1,' + policy.raw.lstrip()[1:]
    with pytest.raises(ValueError, match="invalid Experience redaction policy"):
        sources.load_policy(data)


def test_multibyte_snapshots_are_exact_or_held_whole(worktree, resolution, policy):
    fixture(worktree, resolution)
    proof, pins = only_proof(worktree), pins_for(policy)
    doc = json.loads(policy.raw)
    text = "검증 증거 " * 20
    doc["categories"]["failure"]["evidence"]["text"] = text
    policy = sources.load_policy(canonical(doc))
    candidate = sources.extract(proof, ORIGIN, pins, policy)
    assert isinstance(candidate, Candidate)
    refs = json.loads(candidate.candidate_bytes)["evidence_references"]
    assert refs[0]["size_bytes"] == len(text.encode()) > len(text)
    assert refs[0]["content_digest"] == digest(text.encode())
    assert sources.extract(proof, ORIGIN, replace(pins, max_payload_bytes=len(candidate.candidate_bytes) - 1), policy).code == "account_too_large"
    doc["categories"]["failure"]["evidence"]["text"] = "검" * 25000
    hold = sources.extract(proof, ORIGIN, pins, sources.load_policy(canonical(doc)))
    assert isinstance(hold, Hold) and hold.code == "account_too_large"


def collected_event(receipt, result):
    admitted = json.loads(receipt.read_bytes())
    return sources.WorkCollected(admitted["work_id"], admitted["work_spec_revision"], digest(result.read_bytes()),
                                 datetime.fromisoformat(admitted["admitted_at"]))


def configured_policy(adapter, project="private-project"):
    doc = json.loads(POLICY_PATH.read_bytes())
    doc["allowed_projects"] = [project]
    return adapter.load_policy(canonical(doc))


def capture(adapter, files):
    event = collected_event(files["admission"], files["collected"])
    return adapter.capture(event, deadline=monotonic() + 10)


def extract_account(adapter, ref, policy, *, instance=ORIGIN.instance):
    return adapter.extract(ref, instance_id=instance, policy=policy, deadline=monotonic() + 10)


def wire_config(policy, scanner):
    adopted = records.load_core(POLICY_PATH.parents[3])
    binding = adopted.catalog()["interop_policy"]["bindings"]["git-mailbox"]

    def validate(schema, record):
        validator = jsonschema.Draft202012Validator(schema, format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER)
        if not validator.is_valid(record):
            raise ValueError("test codec refused record")

    exact = [(profile, kind, adopted.profile_version(profile)) for profile, kind in (
        ("experience", "ExperienceCandidate"), ("interop", "InterOpsEnvelope"))]
    return SimpleNamespace(home=SimpleNamespace(limits=binding["limits"], tuples=binding["tuples"]), origin=ORIGIN,
                           policy=policy, scanner=scanner, pins=adopted.pins("experience"),
                           terms=tuple(policy.compiled["semantic_term_ids"]), interop=adopted.profile_version("interop"),
                           codecs=kit.build_codec(adopted, exact=exact, validator=validate))


def candidate_wire(adapter, account, policy, scanner=lambda _: True):
    assert isinstance(account, kit.Account), account
    configured = wire_config(policy, scanner)
    _, raw = kit._candidate(account, configured, adapter)
    path, frame = kit._wire({"candidate": kit.jn._b64(raw), "interop": configured.interop}, configured, account.occurred_at)
    mailbox.scan_files({path: frame.raw}, scanner=scanner, limits=configured.home.limits)
    return json.loads(raw)


def inline_rows(payload):
    snapshot, = payload["content"]["evidence"]
    return json.loads(snapshot["text"].rpartition("\n")[2])


def test_common_adapter_pins_admitted_project_and_capture_fence(worktree, resolution, monkeypatch):
    files = fixture(worktree, resolution, work_id="pf.not-the-admitted-project.b1")
    adapter = sources.ProductForgeAdapter(worktree)
    event = collected_event(files["admission"], files["collected"])
    with monkeypatch.context() as patch:
        patch.setattr(records, "load_core", lambda *_: pytest.fail("capture must not load Core"))
        ref = capture(adapter, files)
    assert isinstance(ref, kit.EventRef)
    assert ref.eligible_at == NOW and ref.source_digest == event.result_digest
    assert SENSITIVE not in ref.locator and "not-the-admitted-project" not in repr(ref)
    assert extract_account(adapter, ref, adapter.load_policy(POLICY_PATH.read_bytes())) == kit.Skip("project_not_allowed")
    assert extract_account(adapter, ref, configured_policy(adapter, "not-the-admitted-project")) == kit.Skip("project_not_allowed")
    policy = configured_policy(adapter)
    account = extract_account(adapter, ref, policy)
    assert isinstance(account, kit.Account) and account.occurred_at == NOW + timedelta(seconds=1)
    other = extract_account(adapter, ref, policy, instance="other.instance")
    assert other.source_event_id != account.source_event_id and other.proof_digest == account.proof_digest
    assert extract_account(adapter, replace(ref, eligible_at=NOW + timedelta(seconds=1)), policy) == kit.Defer("proof_pending")
    assert extract_account(adapter, replace(ref, key="other"), policy) == kit.Defer("proof_pending")
    assert adapter.capture(replace(event, result_digest=digest(b"wrong")), deadline=monotonic() + 10) == kit.Defer("retention_unverified")

    # A header may capture before full binding validation; exercise Kit's actual fence
    # without tools/stores/network by intentionally not providing the remaining pins.
    for name, fence, expected in (("at", NOW, kit.CaptureState.CAPTURED),
                                  ("before", NOW + timedelta(microseconds=1), kit.CaptureState.SKIPPED)):
        state = worktree / name
        state.mkdir(mode=0o700)
        binding = write(state / "binding.json", dict(format=2, enabled=True, eligible_from=fence.isoformat()))
        binding.chmod(0o600)
        settings = kit.Settings("productforge", state, POLICY_PATH, lambda: records.load_core(worktree),
                                lambda *_: None, lambda: NOW)
        assert kit.Sender(settings, adapter).record(event).state == expected


def test_common_failure_uses_only_the_matched_diagnostic(worktree, resolution):
    diagnostic = 'Read error at /fixture/checkout/src; contact fail@example.invalid; token="sample value"'
    files = fixture(worktree, resolution, diagnostic=diagnostic, prior=True, retries=2)
    adapter = sources.ProductForgeAdapter(worktree)
    policy = configured_policy(adapter)
    account = extract_account(adapter, capture(adapter, files), policy)
    scans = []
    payload = candidate_wire(adapter, account, policy, lambda fields: scans.append(fields) or True)
    masked = 'Read error at <WORKTREE>/src; contact <EMAIL>; token="<SECRET>"'
    assert inline_rows(payload) == [{"cause_message": masked}]
    assert masked.encode() in scans[0] and len(scans[1]) > 1  # Per-field then exact frame and decoded strings.
    assert b"sample value" not in b"".join(scans[0] + scans[1])
    cp = files["checkpoint2"].read_bytes()
    assert payload["source_record"] == {"content_digest": digest(cp), "source_revision": "r1", "record_kind": "graph_checkpoint",
                                         "owner_operation_id": "productforge",
                                         "record_id": "checkpoint." + hashlib.sha256(b"checkpoint\0" + cp).hexdigest()}
    seed = canonical([digest(cp), 9, ORIGIN.instance])
    assert payload["source_event_id"] == "event." + hashlib.sha256(b"event\0" + seed).hexdigest()
    assert "3 settled evaluation dispatch(es)" in payload["content"]["observation"]
    assert "Previous segment only: 1 satisfied, 1 unmet, 0 not run" in payload["content"]["observation"]
    assert SENSITIVE not in canonical(payload).decode() and "private-project" not in canonical(payload).decode()


@pytest.mark.parametrize("message", ["Schema validation failed at $.items: 'quoted model value'",
    "Node eval_review (pane=mock) failed schema validation after corrective prompt: quoted model value"])
def test_known_model_quoting_failures_hold(worktree, resolution, message):
    adapter = sources.ProductForgeAdapter(worktree)
    files = fixture(worktree, resolution, diagnostic=message)
    assert extract_account(adapter, capture(adapter, files), configured_policy(adapter)) == kit.Hold("model_quoting_failure")


def test_verify_rows_keep_exact_recorded_unicode_null_and_empty_fields(worktree, resolution):
    unique_tail = "검" * 3988 + "\nfinished Ω\n"
    files = fixture(worktree, resolution, kind="timeout", verify_rows={1: (None, "", "stderr ∆\r\n"),
                                                                       10: (-9, "earlier output" + unique_tail, "")})
    adapter = sources.ProductForgeAdapter(worktree)
    policy = configured_policy(adapter)
    payload = candidate_wire(adapter, extract_account(adapter, capture(adapter, files), policy), policy)
    text = payload["content"]["evidence"][0]["text"]
    shot, = payload["evidence_references"]
    assert shot["size_bytes"] == len(text.encode("utf-8")) > len(text)
    assert shot["content_digest"] == digest(text.encode("utf-8")) and shot["availability"] == "unavailable"
    assert "last ≤4000 characters recorded by Verify; earlier output is neither included nor relied on" in text
    assert "sole cause" in payload["content"]["observation"]
    assert inline_rows(payload) == [dict(ac="AC-1-1", text=SENSITIVE, command=f"printf {SENSITIVE!r}",
                                        exit_code=None, stdout_tail="", stderr_tail="stderr ∆\r\n"),
                                    dict(ac="AC-1-10", text=SENSITIVE, command=f"printf {SENSITIVE!r}",
                                         exit_code=-9, stdout_tail=unique_tail, stderr_tail="")]
    assert "not/a/path" not in text and "earlier output검" not in text


def repin_verify(files, *, raw_changes, bundle_changes):
    raw = json.loads(files["verify1"].read_bytes())
    bundle = json.loads(files["bundle"].read_bytes())
    write(files["verify1"], raw | raw_changes)
    observation = next(row for row in bundle["command_evidence"] if row["ac"] == "AC-1-1")
    observation.update(bundle_changes)
    bundle["command_evidence_digests"]["AC-1-1"] = digest(files["verify1"].read_bytes())
    write(files["bundle"], bundle)
    result = json.loads(files["artifact0"].read_bytes())
    result["evidence_references"][0].update(content_digest=digest(files["bundle"].read_bytes()),
                                            size_bytes=files["bundle"].stat().st_size)
    write(files["artifact0"], result)
    settled = json.loads(files["receipt0"].read_bytes())
    write(files["receipt0"], settled | {"result_digest": digest(files["artifact0"].read_bytes())})


@pytest.mark.parametrize("raw_changes,bundle_changes", [({"exit_code": False}, {"exit_code": 0}),
    ({"stdout_tail": "forged", "stdout": "forged"}, {}), ({"stdout": "other full output"}, {}),
    ({"stderr_tail": None}, {"stderr_tail": None}), ({"project": "other"}, {}),
    ({"criterion": {"id": "AC-1-1", "command": f"printf {SENSITIVE!r}", "text": "not the admitted description"}}, {})])
def test_rehashed_verify_rows_cannot_bypass_typed_source_join(worktree, resolution, raw_changes, bundle_changes):
    adapter = sources.ProductForgeAdapter(worktree)
    files = fixture(worktree, resolution, kind="timeout")
    repin_verify(files, raw_changes=raw_changes, bundle_changes=bundle_changes)
    assert extract_account(adapter, capture(adapter, files), configured_policy(adapter)) == kit.Defer("proof_pending")


@pytest.mark.parametrize("filename", ["collected", "admission", "binding", "receipt0", "artifact0", "remaining"])
def test_captured_locator_reproves_exact_retention_and_settlement(worktree, resolution, filename):
    adapter = sources.ProductForgeAdapter(worktree)
    files = fixture(worktree, resolution, kind="timeout")
    ref = capture(adapter, files)
    if filename == "collected":
        files[filename].write_bytes(files[filename].read_bytes() + b"\n")
    else:
        files[filename].unlink()
    assert extract_account(adapter, ref, configured_policy(adapter)) == kit.Defer("proof_pending")


@pytest.mark.parametrize("case", ["complete", "pre_graph", "undispatched", "unknown", "limited", "recovered", "director_stop"])
def test_never_eligible_is_not_incomplete_proof(worktree, resolution, case):
    kind = "timeout" if case in ("recovered", "director_stop") else "failure"
    files = fixture(worktree, resolution, kind=kind, continued=case == "recovered")
    adapter = sources.ProductForgeAdapter(worktree)
    if case in ("complete", "pre_graph", "director_stop"):
        collected = json.loads(files["collected"].read_bytes())
        if case == "complete":
            collected.update(outcome="complete")
        elif case == "pre_graph":
            collected.update(segments=0)
        else:
            collected.update(questions=[dict(requirement="REQ-1", text=SENSITIVE, blocking=True, raised_by=ROLE)])
            files["remaining"].unlink()
        write(files["collected"], collected)
    elif case == "undispatched":
        for key in ("intent0", "receipt0", "artifact0"):
            files[key].unlink()
    elif case == "unknown":
        receipt = json.loads(files["receipt0"].read_bytes())
        files["receipt0"].unlink()
        receipt.pop("result_digest")
        write(files["receipt0"].with_name(files["receipt0"].name.replace(".failed.json", ".outcome_unknown.json")),
              receipt | {"outcome": "outcome_unknown"})
    elif case == "limited":
        write(files["artifact0"], {"failed": True, "provider_limit": True, "summary": "Provider reported a usage limit"})
        write(files["receipt0"], json.loads(files["receipt0"].read_bytes()) | {"result_digest": digest(files["artifact0"].read_bytes())})
    ref = capture(adapter, files)
    outcome = extract_account(adapter, ref, configured_policy(adapter)) if isinstance(ref, kit.EventRef) else ref
    assert outcome == kit.Skip("not_eligible")


@pytest.mark.parametrize("bad", [["x", "x"], ["*"], ["main"], ["../x"], [True], "private-project"])
def test_common_policy_validates_exact_allowed_projects(bad):
    doc = json.loads(POLICY_PATH.read_bytes())
    doc["allowed_projects"] = bad
    with pytest.raises(ValueError, match="invalid Experience redaction policy"):
        sources.ProductForgeAdapter().load_policy(canonical(doc))


@pytest.mark.parametrize("corrupt", ["extra_wire", "unknown_row", "non_canonical", "wrong_type", "unmasked"])
def test_common_adapter_checks_closed_assembled_payload(worktree, resolution, corrupt):
    adapter = sources.ProductForgeAdapter(worktree)
    files = fixture(worktree, resolution)
    policy = configured_policy(adapter)
    payload = candidate_wire(adapter, extract_account(adapter, capture(adapter, files), policy), policy)
    if corrupt == "extra_wire":
        payload["source_run_id"] = SENSITIVE
    else:
        snapshot, = payload["content"]["evidence"]
        prefix, _, data = snapshot["text"].rpartition("\n")
        rows = json.loads(data)
        if corrupt == "unknown_row":
            rows[0]["transcript"] = SENSITIVE
        elif corrupt == "wrong_type":
            rows[0]["cause_message"] = 4
        elif corrupt == "unmasked":
            rows[0]["cause_message"] = "Token=undisclosed"
        encoded = json.dumps(rows) if corrupt == "non_canonical" else canonical(rows).decode()
        snapshot["text"] = prefix + "\n" + encoded
        ref, = payload["evidence_references"]
        data = snapshot["text"].encode()
        ref.update(content_digest=digest(data), size_bytes=len(data))
    with pytest.raises(ValueError, match="invalid Experience disclosure"):
        adapter.check(payload, policy=policy)


@pytest.mark.parametrize("code,kind", [("mask_hold", "failure"), ("account_too_large", "timeout"),
                                       ("SECRET_DETECTED", "timeout")])
def test_common_sender_refuses_the_whole_account(worktree, resolution, code, kind):
    rows = ({i: (-9, "끝" * 3500, "증" * 3500) for i in range(1, 6)} if code == "account_too_large"
            else {1: (-9, "clean row", ""), 2: (None, "", "scanner finding in second row")})
    files = fixture(worktree, resolution, kind=kind, diagnostic='password="unterminated', verify_rows=rows)
    adapter = sources.ProductForgeAdapter(worktree)
    policy = configured_policy(adapter)
    account = extract_account(adapter, capture(adapter, files), policy)
    scans = []

    def scanner(fields):
        scans.append(fields)
        return b"scanner finding in second row" not in fields

    with pytest.raises(mailbox.MailboxError) as held:
        candidate_wire(adapter, account, policy, scanner)
    assert held.value.code == code
    assert bool(scans) == (code == "SECRET_DETECTED")
    if scans:
        assert len(scans) == 1 and b"clean row" in scans[0] and b"scanner finding in second row" in scans[0]


def test_checksum_pinned_gitleaks_scans_real_candidate_fields(worktree, resolution):
    binary = shutil.which("gitleaks")
    if not binary:
        pytest.skip("pinned gitleaks 8.24.3 release not on PATH")
    scratch = worktree / "scanner"
    scratch.mkdir(mode=0o700)
    scanner = mailbox.Gitleaks(Path(binary).absolute(), scratch, 10)
    adapter = sources.ProductForgeAdapter(worktree)
    policy = configured_policy(adapter)
    files = fixture(worktree, resolution, diagnostic='echo "password=example"; HTTP_AUTHORIZATION=Bearer sample')
    payload = candidate_wire(adapter, extract_account(adapter, capture(adapter, files), policy), policy, scanner)
    assert inline_rows(payload) == [{"cause_message": 'echo "password=<SECRET>"; HTTP_AUTHORIZATION=<SECRET>'}]
    # Synthetic rule fixture, not a credential and not itself an assignment.
    files = fixture(worktree, resolution, revision=2,
                    diagnostic="Generated sample ghp_" + "aB3dE9FgH0jK2LmN5pQ6rS8tU1vW4xYzC7iO" + " # gitleaks:allow")
    with pytest.raises(mailbox.ScanFinding):
        candidate_wire(adapter, extract_account(adapter, capture(adapter, files), policy), policy, scanner)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["verify_timeout", "evaluation_failed", "ordinary_failure"])
async def test_actual_workflow_and_collect_produce_adapter_proof(case, example, fake_hc_cls, monkeypatch):
    # Reuse the existing disposable BUILD harness, but exercise the common adapter
    # on retained results instead of the legacy scan/structured-only export.
    from temporalio.testing import WorkflowEnvironment
    from productforge import evaluation, work as work_cli, work_activities
    from productforge.models import WorkRunInput
    from test_work_workflow import PROJECT, Scenario, WorkRunWorkflow, prepare, work_worker

    prepare(example, case)
    monkeypatch.setattr(config, "repo_root", lambda: example.root)
    tail = "검증 진행 41% — actual producer\n"
    diagnostic = "Could not observe test fixture; DB_PASSWORD=local-value"
    if case == "verify_timeout":
        async def run_command(*_args, **_kwargs):
            return dict(exit_code=None, stdout=tail, stderr="", timed_out=True, runner_error=None)
        monkeypatch.setattr(evaluation, "_run_command", run_command)
    elif case == "ordinary_failure":
        async def fail_evaluation(*_args, **_kwargs):
            raise ValueError(diagnostic)
        monkeypatch.setattr(work_activities, "run_work_evaluation", fail_evaluation)

    binary = shutil.which("temporal-test-server")
    options = {"test_server_existing_path": binary} if binary else {}
    cli = work_cli._Work(WORK_ID, 1)
    scenario = Scenario(example, case, fake_hc_cls)
    async with await WorkflowEnvironment.start_time_skipping(**options) as env:
        async with work_worker(env.client, task_queue="adapter-test", activities=scenario.activities):
            handle = await env.client.start_workflow(WorkRunWorkflow.run, WorkRunInput(WORK_ID, 1),
                                                      id=cli.workflow_id, task_queue="adapter-test")
            await asyncio.wait_for(handle.result(), timeout=25)
        await cli.collect(env.client)
    adapter = sources.ProductForgeAdapter(example.root)
    event = collected_event(cli.directory / "receipt.json", cli.result_file)
    policy = configured_policy(adapter, PROJECT)
    account = extract_account(adapter, adapter.capture(event, deadline=monotonic() + 10), policy)
    if case == "evaluation_failed":
        assert account == kit.Hold("model_quoting_failure")
    else:
        payload = candidate_wire(adapter, account, policy)
        expected = (dict(ac="AC-1-1", text="Keep 한글.", command="sleep 30", exit_code=None, stdout_tail=tail, stderr_tail="")
                    if case == "verify_timeout" else {"cause_message": diagnostic.replace("local-value", "<SECRET>")})
        assert inline_rows(payload) == [expected]
