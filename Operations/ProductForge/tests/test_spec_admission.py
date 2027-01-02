"""SPEC admission and project locking with pinned local Git and a disposable Worker."""

import asyncio
from datetime import timedelta
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest
from operationkit import core, work
from operationkit.canonical import canonical
from temporalio import activity
from temporalio.client import WorkflowExecutionStatus
from temporalio.exceptions import ApplicationError
from temporalio.langgraph import LangGraphPlugin
from temporalio.worker import Worker

from productforge import admission, branch_locks, config, gate, spec_references, spec_v2_activities, specs, work_records
from productforge import work_activities as actions
from productforge.hc_client import make_pane_name
from productforge.models import NotifyInput, WorkRunInput
from productforge.spec_feature_graph import SPEC_CYCLE_COMPOSE_ACTIVITY, ComposeSpecCycleInput, IntegratedReviewActivityInput
from productforge.spec_v2_activities import (commit_v2_records_activity, commit_v2_spec_activity,
                                             mark_directions_applied_activity, render_status_activity)
from productforge.work import _Work
from productforge.work_workflow import WorkRunWorkflow, _composite_decision
from spec_tree import spec_tree, write_spec
import record_tree as fixtures
from test_admission import PROJECT, assert_no_work, example, git
from test_specs import cycle_record
from stub_feature_workflow import StubFeatureWorkflow
from test_spec_v2_workflows import PARENT_ACTIVITIES, StubFeatures
from test_work_records import copy_core
from test_work_workflow import temporal_env

_OUTLINE_IDS = ["outline-check", "directions-applied"]
_CYCLE_GATES = ["gate-no-blocking-question", "gate-verify-acs", "gate-integrated-review", "gate-final-review", "gate-structure"]
_CYCLE_IDS = [*_CYCLE_GATES, "feature-f1-pass"]


def _put(checkout, name, text):
    path = checkout / PROJECT / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _direction(checkout, n, kind, status):
    from test_specs import direction

    return direction(checkout / PROJECT, n, kind, status, date="2026-12-12T12:00:00Z", words="Confirmed by owner.",
                     directives=["Clarify the specification."])


def _feature_map(checkout, n):
    shutil.rmtree(checkout / PROJECT / "spec", ignore_errors=True)
    write_spec(checkout / PROJECT, spec_tree({
        f"f{i}": (i, i, f"# REQ-{i}: Demo\nEvidence.\n") for i in range(1, n + 1)
    }))
    _direction(checkout, len(fixtures.records.Records.from_dir(checkout / PROJECT).approvals) + 1, "outline_approve", "confirmed")


def _commit(checkout):
    git(checkout, "add", "--", PROJECT)
    git(checkout, "commit", "-qm", "Project records")
    return git(checkout, "rev-parse", "HEAD")


@pytest.fixture
def spec_project(example, monkeypatch):
    # Admission consumes the I2 pinning seam; these fixtures need no AgentFabric main.
    monkeypatch.setattr(spec_references, "pin_contract_references", lambda *_: None, raising=False)
    copy_core(example.root)
    checkout = example.root / "Tmp/worktrees/Vaults/Specs" / PROJECT
    checkout.parent.mkdir(parents=True)
    # Use the empty parent: a fresh SPEC project may not reuse the BUILD fixture's 결정-001.
    git(example.specs, "worktree", "add", "-b", PROJECT, str(checkout), example.main)
    write_spec(checkout / PROJECT, spec_tree({"f1": (1, 1, "# REQ-1: Demo\nEvidence.\n")}))
    _direction(checkout, 1, "outline_approve", "confirmed")
    _direction(checkout, 2, "adjust", "queued")
    example.spec_checkout = checkout
    example.head = _commit(checkout)
    return example


def _draft(e, method="spec_outline", **overrides):
    outline = method == "spec_outline"
    checkout = getattr(e, "spec_checkout", None)  # the slice test keeps its own directions
    if outline and checkout and (checkout / PROJECT).is_dir() and not (checkout / PROJECT / "결정/결정-003-시험-이야기-3.md").exists():
        _direction(checkout, 3, "outline_revise", "confirmed")  # only a reopened Outline takes a Work
        e.head = _commit(e.spec_checkout)
    data = {"round": 1} if outline else {"cycle": 1}
    data.update({"mode": "full", **overrides})
    result = {"objective": "Refine the specification.", "target_kind": "team", "target_name": "spec",
              "input_references": [{"kind": "specs", "ref": f"Specs@{e.head}"}],
              "method_contract_ref": {"owner_operation_id": "productforge", "method_id": method, "method_version": 1},
              "acceptance_criteria": [{"criterion_id": cid} for cid in reversed(_OUTLINE_IDS if outline else _CYCLE_IDS)],
              "constraints": json.dumps(data)}
    if outline or data["mode"] == "full":
        result["continuation_policy"] = {"max_segments": 2 if outline else 5}
    return result


def _admit(e, draft, *, work_id=None):
    row = admission.admit(draft, PROJECT, root=e.root, gh=e.gh, work_id=work_id)
    assert e.gh.calls == []
    admitted = admission.show(row["work_id"], root=e.root)
    assert not admitted["verification_errors"]
    return row["work_id"], admitted


@pytest.mark.parametrize("method,ids,segments", [("spec_outline", _OUTLINE_IDS, 2), ("spec_cycle", _CYCLE_IDS, 4)])
def test_specs_admission_resolves_local_project_and_canonical_workspec(spec_project, method, ids, segments):
    e = spec_project
    draft = _draft(e, method)
    draft["acceptance_criteria"][0]["description"] = "not trusted as the description"
    _, admitted = _admit(e, draft)
    spec = admitted["workspec"]
    res = admitted["receipt"]["resolution"]
    jsonschema.Draft202012Validator(work_records.load_core(e.root).schema("WorkSpec")).validate(spec)
    assert admitted["draft"] == draft
    assert spec["method_contract_ref"] == dict(draft["method_contract_ref"], method_version="1.0.0")
    assert [row["criterion_id"] for row in spec["acceptance_criteria"]] == ids
    assert all(row["description"] != "not trusted as the description" for row in spec["acceptance_criteria"])
    assert spec["continuation_policy"]["max_segments"] == segments
    assert spec["continuation_policy"]["max_repeated_gap_assessments"] == (3 if method == "spec_cycle" else 1)
    assert spec["input_references"][0]["source_revision"] == e.head
    assert res["project"] == PROJECT and res["specs_repo"] == str(e.specs)
    assert res["target"]["integration_worktree"] == str(e.spec_checkout)
    assert res["target"]["worktree_root"] == str(e.spec_checkout.parent)
    assert res["definition"]["manager_executor_id"] == "productforge.spec-method.v1"
    assert res["definition"]["method"] == {"method_id": method, "method_version": 1}
    assert str(e.spec_checkout) not in json.dumps(spec)
    assert "contract_references" not in res["method_inputs"]
    if method == "spec_cycle":
        assert res["method_inputs"]["outline_approval"] == "승인-1"
        assert res["definition"]["method_manager_role"] == "spec_manager"


@pytest.mark.parametrize("case,match", [
    ("missing_method", "method_contract_ref"), ("build_method", "method_contract_ref"),
    ("wrong_version", "method_contract_ref"), ("wrong_criteria", "exactly"), ("duplicate_criteria", "exactly"),
    ("stale_pin", "current project branch head"), ("target_pin", "no target base pin"),
    ("outline_policy", "max_segments = 2"), ("missing_policy", "max_segments = 2"),
])
def test_spec_draft_contract_refusals(spec_project, case, match):
    e = spec_project
    draft = _draft(e)
    if case == "missing_method":
        draft.pop("method_contract_ref")
    elif case == "build_method":
        draft["method_contract_ref"]["method_id"] = "build"
    elif case == "wrong_version":
        draft["method_contract_ref"]["method_version"] = True
    elif case == "wrong_criteria":
        draft["acceptance_criteria"][0]["criterion_id"] = "arbitrary"
    elif case == "duplicate_criteria":
        draft["acceptance_criteria"][1] = draft["acceptance_criteria"][0]
    elif case == "stale_pin":
        draft["input_references"][0]["ref"] = f"Specs@{e.pin}"
    elif case == "target_pin":
        draft["input_references"].append(e.draft["input_references"][1])
    elif case == "outline_policy":
        draft["continuation_policy"]["max_segments"] = 3
    else:
        draft.pop("continuation_policy")
    with pytest.raises(ValueError, match=match):
        _admit(e, draft)
    assert_no_work(e)


@pytest.mark.parametrize("method,data,match", [
    ("spec_outline", {"round": True}, "positive integer"),
    ("spec_outline", {"unknown": True}, "fields not allowed"),
    ("spec_outline", {"mode": "scoped"}, "requires scope"),
    ("spec_outline", {"mode": "scoped", "scope": {"mode": "unknown"}}, "scope missing keys"),
    ("spec_cycle", {"cycle": 0}, "positive integer"),
    ("spec_cycle", {"cycle_budget": 3}, "fields not allowed"),
    ("spec_cycle", {"cycle": 2}, "next record number"),
    ("spec_cycle", {"outline_approval": "승인-2"}, "current approval 승인-1"),
    ("spec_cycle", {"adjustments": ["결정-001"]}, "queued work-item stories"),
    ("spec_cycle", {"features": ["f1"]}, "fields not allowed"),
    ("spec_cycle", {"mode": "micro"}, "micro scope"),
])
def test_invalid_spec_method_inputs(spec_project, method, data, match):
    with pytest.raises(ValueError, match=match):
        _admit(spec_project, _draft(spec_project, method, **data))
    assert_no_work(spec_project)


def _scope(e, *, end=8, mode="micro"):
    return {"mode": mode, "base_commit": e.head,
            "edits": [{"path": "spec/기능/1-f1/REQ-1-Demo.md", "start": 4, "end": end, "issue": "Clarify"}],
            "verify": {"f1": "Confirm evidence"}}


def test_scoped_cycle_reads_committed_range_and_adjustments(spec_project):
    e = spec_project
    _put(e.spec_checkout, "spec/기능/1-f1/REQ-1-Demo.md", "changed checkout text\n")
    with pytest.raises(ValueError, match="out of range"):
        _admit(e, _draft(e, "spec_cycle", mode="micro", adjustments=["결정-002"], scope=_scope(e, end=12)))
    draft = _draft(e, "spec_cycle", mode="micro", adjustments=["결정-002"], scope=_scope(e))
    with pytest.raises(ValueError, match="does not allow continuation"):
        _admit(e, dict(draft, continuation_policy={"max_segments": 1}))
    _, admitted = _admit(e, draft)
    assert "continuation_policy" not in admitted["workspec"]
    assert admitted["receipt"]["resolution"]["method_inputs"]["adjustments"] == ["결정-002"]
    assert admitted["receipt"]["resolution"]["method_inputs"]["scope"] == _scope(e)


def test_scope_must_be_pinned_and_cycle_cannot_edit_shared_spec(spec_project):
    e = spec_project
    scope = _scope(e, mode="focused")
    with pytest.raises(ValueError, match="equal to the Specs pin"):
        _admit(e, _draft(e, "spec_cycle", mode="scoped", scope=dict(scope, base_commit=e.pin)))
    scope["edits"][0]["path"] = "spec/개요.md"
    with pytest.raises(ValueError, match="must target feature files"):
        _admit(e, _draft(e, "spec_cycle", mode="scoped", scope=scope))


def test_newer_revise_invalidates_approval_and_reaches_the_outline(spec_project):
    e = spec_project
    _direction(e.spec_checkout, 3, "outline_revise", "confirmed")
    e.head = _commit(e.spec_checkout)
    with pytest.raises(ValueError, match="승인된 Outline이 없습니다"):
        _admit(e, _draft(e, "spec_cycle"))
    _, admitted = _admit(e, _draft(e))
    assert admitted["receipt"]["resolution"]["method_inputs"]["directions"] == ["결정-003"]


def test_spec_project_must_exist_at_pin(spec_project):
    e = spec_project
    git(e.spec_checkout, "rm", "-r", "--", PROJECT)
    git(e.spec_checkout, "commit", "-qm", "Remove project")
    e.head = git(e.spec_checkout, "rev-parse", "HEAD")
    with pytest.raises(ValueError, match="does not exist.*Specs pin"):
        _admit(e, _draft(e))
    assert_no_work(e)


def test_cycle_criteria_and_graph_bounds_use_same_reserved_features(spec_project):
    e = spec_project
    _feature_map(e.spec_checkout, 12)
    e.head = _commit(e.spec_checkout)
    draft = _draft(e, "spec_cycle")
    preview = admission.spec_criteria(draft, PROJECT, root=e.root)
    expected = [*_CYCLE_GATES, *(f"feature-{fid}-pass" for fid in sorted(f"f{i}" for i in range(1, 13)))]
    assert [row["criterion_id"] for row in preview["acceptance_criteria"]] == expected
    with pytest.raises(ValueError, match="exactly"):
        _admit(e, draft)
    _admit(e, {**draft, **preview})
    _feature_map(e.spec_checkout, 59)
    e.head = _commit(e.spec_checkout)
    with pytest.raises(ValueError, match="CompletionAssessment.*Core.*byte limit"):
        admission.spec_criteria(_draft(e, "spec_cycle"), PROJECT, root=e.root)
    _feature_map(e.spec_checkout, 61)
    e.head = _commit(e.spec_checkout)
    # Every full feature and all five gates must fit in the criteria cap.
    with pytest.raises(ValueError, match="64-criteria limit"):
        _admit(e, _draft(e, "spec_cycle"))
    _admit(e, _draft(e, "spec_cycle", mode="micro", scope=_scope(e)))


def test_full_cycle_admission_reserves_exactly_one_extra_node(spec_project):
    from productforge.spec_admission import validate_project_inputs

    e = spec_project
    _feature_map(e.spec_checkout, 2)
    head = _commit(e.spec_checkout)
    args = ({"mode": "full", "cycle": 1}, "spec_cycle", e.spec_checkout, PROJECT, head)
    with pytest.raises(ValueError, match="5-node limit"):
        validate_project_inputs(*args, graph_node_limit=5, criteria_limit=64, parallel_limit=4)
    _, features, _ = validate_project_inputs(*args, graph_node_limit=6, criteria_limit=64, parallel_limit=4)
    assert features == ["f1", "f2"]


def test_cycle_budget_uses_pinned_history_across_works_and_resets_only_on_first_adjust(spec_project):
    e = spec_project

    def append_cycle(n, adjustments=(), stop_reason="question"):
        record = cycle_record(n, decision="stop", stop_reason=stop_reason, results={})
        record["inputs"]["adjustments"] = list(adjustments)
        _put(e.spec_checkout, f"cycles/C-{n}.md", specs.render_cycle_record(record, date="2026-12-12T12:00:00Z"))
        e.head = _commit(e.spec_checkout)

    append_cycle(1)
    assert admission.spec_criteria(_draft(e, "spec_cycle", cycle=2), PROJECT, root=e.root)["continuation_policy"] == {"max_segments": 3}
    append_cycle(2)
    draft = _draft(e, "spec_cycle", cycle=3)
    _, admitted = _admit(e, draft)
    assert admitted["draft"]["continuation_policy"]["max_segments"] == 5
    assert admitted["workspec"]["continuation_policy"]["max_segments"] == 2
    append_cycle(3, stop_reason="cycle_budget")
    for mode in ("full", "micro"):
        data = {} if mode == "full" else {"scope": _scope(e)}
        with pytest.raises(ValueError, match="budget exhausted.*HALTED.*owner direction"):
            _admit(e, _draft(e, "spec_cycle", cycle=4, mode=mode, **data))
    _, reset = _admit(e, _draft(e, "spec_cycle", cycle=4, adjustments=["결정-002"]))
    assert reset["workspec"]["continuation_policy"]["max_segments"] == 4
    append_cycle(4, ["결정-002"])
    _, partial = _admit(e, _draft(e, "spec_cycle", cycle=5, adjustments=["결정-002"]))
    assert partial["workspec"]["continuation_policy"]["max_segments"] == 3


def _integration_record(e, n, **review):
    record = cycle_record(n, decision="stop", stop_reason="no_progress", results={}, digest=gate.spec_digest(e.spec_checkout / PROJECT))
    record["integrated"].update(verdict="fail", **review)
    return record


def _cycle_commit(e, record):
    _put(e.spec_checkout, f"cycles/C-{record['cycle']}.md", specs.render_cycle_record(record, date="2026-12-12T12:00:00Z"))
    e.head = _commit(e.spec_checkout)


@pytest.mark.parametrize("prior_count,cap", [(1, 4), (2, 3), (3, 2)])
def test_bootstrap_adds_one_unspent_segment_even_from_halted(spec_project, prior_count, cap):
    e = spec_project
    for n in range(1, prior_count + 1):
        _cycle_commit(e, _integration_record(e, n))
    draft = _draft(e, "spec_cycle", cycle=prior_count + 1)
    assert admission.spec_criteria(draft, PROJECT, root=e.root)["continuation_policy"]["max_segments"] == cap
    _, admitted = _admit(e, draft)
    assert admitted["workspec"]["continuation_policy"]["max_segments"] == cap
    assert "bootstrap" not in admitted["receipt"]["resolution"]["method_inputs"]
    boot = _integration_record(e, prior_count + 1, directions=[], previous=[])
    boot["inputs"]["bootstrap"] = True
    boot["detail"].update(scope=[], skipped=True)
    _cycle_commit(e, boot)
    draft = _draft(e, "spec_cycle", cycle=prior_count + 2)
    if prior_count == 3:
        with pytest.raises(ValueError, match="budget exhausted"):
            admission.spec_criteria(draft, PROJECT, root=e.root)
    else:
        assert admission.spec_criteria(draft, PROJECT, root=e.root)["continuation_policy"]["max_segments"] == cap - 1


def test_scoped_failed_review_cannot_restore_free_bootstrap_after_protocol_use(spec_project):
    e = spec_project
    _cycle_commit(e, _integration_record(e, 1, directions=[]))
    _cycle_commit(e, _integration_record(e, 2))  # scoped failure does not use the direction protocol
    draft = _draft(e, "spec_cycle", cycle=3)
    assert admission.spec_criteria(draft, PROJECT, root=e.root)["continuation_policy"]["max_segments"] == 2


def test_open_integration_direction_allows_only_unfiltered_full_cycle(spec_project):
    e = spec_project
    path = "spec/기능/1-f1/REQ-1-Demo.md"
    finding = {"feature": "f1", "level": "detail", "severity": "medium", "requirement": "REQ-1", "text": "명확히 합니다."}
    record = _integration_record(e, 1, findings=[finding], directions=[{
        "id": "I-1-1", "resolves": [1], "rule": "기존 규칙을 명확히 합니다.", "check": "확인합니다.", "references": [],
        "authority": {"kind": "feature", "path": path, "heading": "REQ-1: Demo"},
        "changes": [{"feature": "f1", "path": path, "requirement": "REQ-1", "action": "표현을 고칩니다."}],
        "needs_owner": False, "question": "",
    }], previous=[])
    _cycle_commit(e, record)
    for data in ({"mode": "scoped", "scope": _scope(e, mode="focused")}, {"mode": "micro", "scope": _scope(e)}):
        with pytest.raises(ValueError, match="Open integration directions or inbox entries require mode: full"):
            _admit(e, _draft(e, "spec_cycle", cycle=2, **data))
    _, accepted = _admit(e, _draft(e, "spec_cycle", cycle=2))
    assert accepted["workspec"]["continuation_policy"]["max_segments"] == 3


def test_contract_references_are_pinned_for_outline_and_all_cycle_modes(spec_project, monkeypatch):
    e = spec_project
    calls = []
    pin = {"commit": "a" * 40, "items": [{"id": "example", "path": "Core/docs/OPERATION_RULES.md"}]}

    def references(repository, project):
        calls.append((repository, project))
        return pin if pin["items"] else None

    monkeypatch.setattr(spec_references, "pin_contract_references", references)
    for draft in (_draft(e, "spec_cycle", mode="micro", scope=_scope(e)),
                  _draft(e, "spec_cycle", mode="scoped", scope=_scope(e, mode="focused")), _draft(e, "spec_cycle")):
        _, admitted = _admit(e, draft)
        assert admitted["receipt"]["resolution"]["method_inputs"]["contract_references"] == pin
    pin["items"] = []
    _, admitted = _admit(e, _draft(e, "spec_cycle"))
    assert "contract_references" not in admitted["receipt"]["resolution"]["method_inputs"]
    pin["items"] = [{"id": "example", "path": "Core/docs/OPERATION_RULES.md"}]
    _, admitted = _admit(e, _draft(e))
    assert admitted["receipt"]["resolution"]["method_inputs"]["contract_references"] == pin
    assert calls == [(e.root, PROJECT)] * 5


def test_contract_reference_pin_refusal_does_not_publish_a_work(spec_project, monkeypatch):
    def refuse(*_):
        raise ValueError("contract reference has no pinned blob")

    e = spec_project
    monkeypatch.setattr(spec_references, "pin_contract_references", refuse)
    with pytest.raises(ValueError, match="contract reference has no pinned blob"):
        _admit(e, _draft(e, "spec_cycle"))
    assert_no_work(e)


@pytest.mark.asyncio
async def test_spec_admission_still_rechecks_full_definition(spec_project):
    e = spec_project
    work_id, _ = _admit(e, _draft(e))
    soul = e.op / "souls/worker.md"
    soul.write_bytes(soul.read_bytes() + b"\nUpdated worker guidance.\n")
    with pytest.raises(ValueError, match="SPEC profiles differ from the current Team definition"):
        await actions.run_load_admission(WorkRunInput(work_id, 1), root=e.root)


def test_fixed_composite_graph_validates_against_live_core(spec_project):
    e = spec_project
    work_id, admitted = _admit(e, _draft(e, "spec_cycle"))
    resolution = admitted["receipt"]["resolution"]
    spec, definition = admitted["workspec"], resolution["definition"]
    assert resolution["role_bindings"]["roles"].keys() == {
        "spec_draft_full", "spec_feature_fixer", "spec_issue_review", "spec_macro_review", "spec_manager",
    }
    contract = work_records.load_core(e.root)
    pins = work_records.live_pins(contract)
    graph_key = {"graph_id": "cycle-probe", "graph_revision": 1}
    nodes = [work_records.graph_node(**graph_key, node_id=node, node_kind=kind,
                                     **({"join_policy": "all"} if kind == "join" else {}))
             for node, kind in (("prepare", "start"), ("feature.f1", "task"), ("feature.f2", "task"),
                                ("merge", "join"), ("snapshot", "decision"))]
    edges = [work_records.graph_edge(**graph_key, edge_id=f"e{i}", source_node_id=src, target_node_id=dst, condition="success")
             for i, (src, dst) in enumerate((("prepare", "feature.f1"), ("prepare", "feature.f2"),
                                            ("feature.f1", "merge"), ("feature.f2", "merge"), ("merge", "snapshot")), 1)]
    graph = work_records.graph_spec(pins, **graph_key, start_node_id="prepare", max_steps=5, nodes=nodes, edges=edges)
    profile = next(row for row in definition["candidate_executors"] if row["role_id"] == "spec_feature_loop")
    assignments = [work_records.graph_assignment(pins, spec, profile, **graph_key, node_id=f"feature.f{i}",
                                                  work_run_id=work_id, selection_authority="operation_fixed") for i in (1, 2)]
    for kind, rows in (("GraphSpec", [graph]), ("GraphNode", nodes), ("GraphEdge", edges), ("GraphAssignment", assignments)):
        for row in rows:
            work_records.validate_record(kind, row, contract)
    errors, plan = work.validate_graph_v3(spec, definition, graph, nodes, edges, assignments, contract.limits)
    assert not errors, errors
    assert plan is not None
    book = work.RunBook(plan)
    start = plan["start"]
    assert book.reserve(start, new_visit=True) is not None
    assert book.settle(start, "success") == ["feature.f1", "feature.f2"]


def test_spec_cli_needs_no_build_target_arguments(spec_project, monkeypatch, capsys):
    e = spec_project
    monkeypatch.setattr(config, "repo_root", lambda: e.root)
    draft = e.root / "outline.json"
    draft.write_bytes(canonical(_draft(e)))
    assert admission.main(["admit", "--project", PROJECT, "--draft", str(draft)]) == 0
    assert json.loads(capsys.readouterr().out)["revision"] == 1


def test_spec_criteria_cli_prints_draft_fields_without_allocating_a_work(spec_project, monkeypatch, capsys):
    e = spec_project
    monkeypatch.setattr(config, "repo_root", lambda: e.root)
    draft = _draft(e, "spec_cycle", mode="micro", scope=_scope(e))
    draft.pop("acceptance_criteria")
    path = e.root / "cycle.json"
    path.write_bytes(canonical(draft))
    assert admission.main(["criteria", "--project", PROJECT, "--draft", str(path)]) == 0
    fields = json.loads(capsys.readouterr().out)
    assert fields == {"acceptance_criteria": [{"criterion_id": cid} for cid in _CYCLE_IDS]}
    assert_no_work(e)
    _admit(e, {**draft, **fields})


def test_composite_usage_requires_every_internal_executor_to_allow():
    keys = ["detail", "fix", "review"]
    usage = {"decisions": {key: {"kind": "allow"} for key in keys}}
    assert _composite_decision(usage, keys) == ("allow", None)
    first, last = "2026-12-12T12:00:00+00:00", "2026-12-12T13:00:00+00:00"
    usage["decisions"].update(fix={"kind": "wait", "wait_until": first}, review={"kind": "wait", "wait_until": last})
    decision, reset = _composite_decision(usage, keys)
    assert (decision, reset.isoformat()) == ("wait", last)
    usage["decisions"]["detail"] = {"kind": "unknown"}
    assert _composite_decision(usage, keys) == ("unknown", None)


@pytest.mark.asyncio(loop_scope="module")
async def test_spec_methods_wait_on_same_project_lock(spec_project, temporal_env, monkeypatch, capsys):
    e = spec_project
    cycle, _ = _admit(e, _draft(e, "spec_cycle"))
    outline, _ = _admit(e, _draft(e))
    monkeypatch.setattr(config, "repo_root", lambda: e.root)
    outline_work = _Work(outline, 1)
    first_has_lock, release_first, second_waits = asyncio.Event(), asyncio.Event(), asyncio.Event()
    notices = []

    @activity.defn(name="notify")
    async def notify(params: NotifyInput) -> dict:
        notices.append(params)
        return {}

    @activity.defn(name="work_integration_head")
    async def starting(params: dict) -> str:
        if activity.info().workflow_id == outline_work.workflow_id:
            first_has_lock.set()
            await release_first.wait()
        return await actions.work_integration_head(params)

    @activity.defn(name="work_branch_lock")
    async def lock(params: dict) -> bool:
        acquired = await actions.work_branch_lock(params)
        if params["owner"]["work_id"] == cycle and not acquired:
            second_waits.set()
        return acquired

    @activity.defn(name="observe_usage")
    async def usage(refs: dict) -> dict:
        assert refs == {"antigravity.helium.high": "antigravity:helium:high"}
        return {"decisions": {key: {"kind": "allow"} for key in refs}}

    @activity.defn(name="v2_outline")
    async def writer(_params: dict) -> dict:
        return {"directives_applied": [], "summary": "완료", "questions": [], "needs_human": False, "proposals": []}

    @activity.defn(name="v2_outline_check")
    async def check(params: dict) -> dict:
        return {"failures": [], "commit": params["commit"]}

    queue = "spec-project-lock"
    registered = [notify, starting, lock, actions.load_work_admission, actions.write_work_state, actions.write_work_usage,
                  usage, writer, check, mark_directions_applied_activity, commit_v2_spec_activity, render_status_activity,
                  commit_v2_records_activity]
    async with Worker(temporal_env.client, task_queue=queue, workflows=[WorkRunWorkflow], activities=registered,
                      plugins=[LangGraphPlugin(graphs={})]):
        first = await temporal_env.client.start_workflow(WorkRunWorkflow.run, outline_work.input,
                                                        id=outline_work.workflow_id, task_queue=queue)
        await asyncio.wait_for(first_has_lock.wait(), timeout=8)
        second = await temporal_env.client.start_workflow(WorkRunWorkflow.run, WorkRunInput(cycle, 1), id=cycle, task_queue=queue)
        try:
            await asyncio.wait_for(second_waits.wait(), timeout=8)
            assert actions._latest_run(cycle, e.root)["state"] == "admitted"
        finally:
            release_first.set()
        result = await asyncio.wait_for(first.result(), timeout=8)
        await outline_work.collect(temporal_env.client)
        collected = json.loads(capsys.readouterr().out)
        assert collected["status"] == "outlined"
        assert collected["commit"] == result["integration_head"]
        assert collected["failures"] == collected["question_ids"] == collected["proposals"] == []
        assert json.loads(outline_work.result_file.read_bytes()) == result
        await temporal_env.sleep(timedelta(minutes=2))
        # The completed Outline moved the project head while Cycle was queued.
        assert (await asyncio.wait_for(second.result(), timeout=8))["outcome"] == "failed"
        assert actions._latest_run(cycle, e.root)["state"] == "failed"
    assert not list((config.work_root(e.root) / "branch-locks").rglob("*.json"))
    assert [(row.phase, row.status) for row in notices if row.node == "work_wait"] == [("start", "branch_busy")]


@pytest.mark.asyncio
@pytest.mark.parametrize("blocker", ["dirty", "merge", "outline_pane", "child_pane", "shared_pane", "shared_dirty", "final_pane", "manager_pane"])
async def test_stale_spec_project_lock_keeps_old_holder_until_checkout_and_panes_are_safe(
    spec_project, monkeypatch, fake_hc_cls, blocker,
):
    e = spec_project
    work_id, admitted = _admit(e, _draft(e))
    target = admitted["receipt"]["resolution"]["target"]
    old = {"work_id": work_id, "work_spec_revision": 1, "fence": "old-fence"}
    new = {**old, "work_id": f"pf.{PROJECT}.b2", "fence": "new-fence"}
    workflow_id = "old-spec-workflow"
    monkeypatch.setattr(config, "repo_root", lambda: e.root)
    monkeypatch.setattr(actions, "_lock_binding", lambda holder: {"workflow_id": workflow_id, "temporal_run_id": "old-run"})

    async def describe(*, rpc_timeout):
        return SimpleNamespace(status=WorkflowExecutionStatus.TERMINATED)

    monkeypatch.setattr(activity, "client", lambda: SimpleNamespace(get_workflow_handle=lambda *_args, **_kw:
                                                                   SimpleNamespace(describe=describe)))
    hc = fake_hc_cls()
    monkeypatch.setattr(actions, "HcClient", lambda: hc)
    assert branch_locks.change(target, old) is None
    locks = config.work_root(e.root) / "branch-locks"
    lock, = locks.glob("*.json")
    marker = pane = None
    if blocker == "dirty":
        marker = e.spec_checkout / "untracked.md"
        marker.write_text("Owner work")
        expected = "uncommitted changes"
    elif blocker == "merge":
        marker = Path(git(e.spec_checkout, "rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD"))
        marker.write_text(e.head + "\n")
        expected = "merge in progress"
    else:
        wf, node = workflow_id, "outline"
        if blocker in ("child_pane", "shared_pane", "shared_dirty"):
            wf = "pf.old.child"
            node = "feature_review" if blocker == "child_pane" else "shared_repair"
            intent = config.work_dir(work_id) / "records/ExecutionIntent/child.json"
            intent.parent.mkdir(parents=True)
            intent.write_bytes(canonical({"effect_id": wf, "fencing_token": old["fence"]}))
        prompts = config.prompts_dir(wf)
        if blocker == "final_pane":
            node, prompts = "final_review-part-2-retry", config.prompts_dir(config.final_run_id(wf))
        elif blocker == "manager_pane":
            node, prompts = "spec_cycle_plan", config.run_dir(wf) / "compose/C-1/prompts"
        prompts.mkdir(parents=True)
        (prompts / f"{node}_r1.md").write_text("Prompt already saved; launch log not yet written")
        if blocker == "shared_dirty":
            from productforge.spec_shared import shared_worktree_path

            branch, path = shared_worktree_path(target["repo"], PROJECT, 1, wf)
            path.parent.mkdir(parents=True, exist_ok=True)
            git(e.spec_checkout, "worktree", "add", "-b", branch, str(path), e.head)
            marker = path / "draft.md"
            marker.write_text("Shared draft")
            expected = "uncommitted changes"
        else:
            pane = make_pane_name(wf, node, 1)
            hc.panes[pane] = {"state": "live", "status": {"state": "idle"}}
            expected = pane

    request = {"target": target, "owner": new}
    assert not await actions.work_branch_lock(request)
    assert json.loads(lock.read_bytes()) == old
    blocked, = (locks / "reclaim-blocked" / lock.stem).glob("*.json")
    assert expected in json.loads(blocked.read_bytes())["reason"]
    if marker is not None:
        marker.unlink()
    else:
        hc.panes[pane]["state"] = "finished"
    assert await actions.work_branch_lock(request)
    assert json.loads(lock.read_bytes()) == new


@pytest.mark.parametrize("needs_continuation", [False, True], ids=["one-cycle", "core-record-fixtures"])
@pytest.mark.asyncio(loop_scope="module")
async def test_admitted_cycle_persists_collectable_work_and_keeps_feature_branches(
    spec_project, temporal_env, monkeypatch, capsys, tmp_path, needs_continuation,
):
    e = spec_project
    shutil.rmtree(e.spec_checkout / PROJECT / "spec", ignore_errors=True)
    write_spec(e.spec_checkout / PROJECT, spec_tree({
        "f1": (1, 99, "# REQ-1: 기능\n- AC-1-1: 확인\n  - Verify: 테스트\n")}))
    e.head = _commit(e.spec_checkout)
    # The shared test namespace needs distinct child IDs across both cases.
    work_id, admitted = _admit(e, _draft(e, "spec_cycle"), work_id=f"pf.{PROJECT}.b{2 + needs_continuation}")
    definition = admitted["receipt"]["resolution"]["definition"]
    cycle_bindings = {role: refs for role, refs in definition["role_bindings"].items()
                      if role != definition["method_manager_role"]}
    (e.root / "Operations/ProductForge/config/role-bindings.json").unlink()
    monkeypatch.setattr(config, "repo_root", lambda: e.root)
    monkeypatch.setattr(spec_v2_activities, "repo_root", lambda: e.root)
    child = StubFeatures()
    evaluator_calls = []

    @activity.defn(name="notify")
    async def notice(params: NotifyInput) -> dict:
        return {"outcome": "delivered"}

    @activity.defn(name="observe_usage")
    async def usage(refs: dict) -> dict:
        return {"decisions": dict.fromkeys(refs, {"kind": "allow"})}

    @activity.defn(name="v2_integrated_review")
    async def review(params: IntegratedReviewActivityInput) -> dict:
        evaluator_calls.append(params)
        assert params.executor_ref == definition["executor_refs"][definition["evaluator_executor_id"]]
        assert params.role_bindings == cycle_bindings
        assert params.digest == gate.spec_digest(e.spec_checkout / PROJECT)
        assert params.commit == git(e.spec_checkout, "rev-parse", "HEAD")
        if params.final_review:
            from stub_spec_review import final_pass

            return final_pass(params.digest, base_commit=params.base_commit)
        findings = ([{"feature": "f1", "requirement": "REQ-1", "level": "detail", "severity": "medium",
                      "text": "검증 기준을 보완합니다."}] if needs_continuation and params.cycle == 1 else [])
        return {"digest": params.digest, "verdict": "fail" if findings else "pass", "pins": params.pins,
                "findings": findings, "summary": "검토 완료", "directions": [], "previous": []}

    @activity.defn(name=SPEC_CYCLE_COMPOSE_ACTIVITY)
    async def compose(params: ComposeSpecCycleInput) -> dict:
        assert params.cycle == 2 and list(params.rework["own_items"]) == ["f1"]
        return {"plan": {"assignments": [{"feature": "f1", "goal": "검증 기준 보완", "directions": [], "adjustments": []}],
                         "deferred": [], "summary": "기능 기준을 보완합니다."}, "errors": []}

    registered = [*PARENT_ACTIVITIES, spec_v2_activities.prepare_spec_cycle_activity, notice, usage, review, compose, child.run,
                  actions.load_work_admission, actions.work_integration_head, actions.work_branch_lock,
                  actions.write_work_state, actions.write_work_usage]
    request = _Work(work_id, 1)
    queue = f"spec-cycle-admit-collect-{needs_continuation}"
    async with Worker(temporal_env.client, task_queue=queue, workflows=[WorkRunWorkflow, StubFeatureWorkflow],
                      activities=registered, plugins=[LangGraphPlugin(graphs={})]):
        result = await temporal_env.client.execute_workflow(WorkRunWorkflow.run, request.input,
                                                             id=request.workflow_id, task_queue=queue)
        assert result["outcome"] == "complete" and result["segments"] == (2 if needs_continuation else 1)
        await request.collect(temporal_env.client)
    assert len(evaluator_calls) == result["segments"] + 1 and evaluator_calls[-1].final_review
    assert child.inputs and all(params.role_bindings == cycle_bindings for params in child.inputs)
    assessment = json.loads((request.directory.parent / result["assessment_ref"]).read_text())
    assert {row["outcome"] for row in assessment["criterion_outcomes"]} == {"satisfied"}
    assert {row["criterion_id"] for row in assessment["criterion_outcomes"]} == set(_CYCLE_IDS)
    [proof_ref] = assessment["criterion_outcomes"][0]["evidence_references"]
    assert all(row["evidence_references"] == [proof_ref] for row in assessment["criterion_outcomes"])
    proof = admission._read(work_records.artifact_path(work_id, proof_ref, e.root))
    assert core.core_digest(proof) == proof_ref["content_digest"]
    assert proof["outcomes"] == dict.fromkeys(_CYCLE_IDS, "satisfied")
    assert proof["commit"] == evaluator_calls[-1].commit
    assert json.loads(request.result_file.read_bytes()) == result
    assert "task_cleanup" not in json.loads(capsys.readouterr().out)
    cycles = specs.parse_cycles(e.spec_checkout / PROJECT)
    assert len(cycles) == result["segments"]
    assert cycles[-1]["decision"] == "converged" and cycles[-1]["final_commit"] == evaluator_calls[-1].commit
    for cycle in cycles:
        feature = cycle["features"]["f1"]
        assert git(e.spec_checkout, "rev-parse", feature["branch"]) == feature["verified_commit"]
    if needs_continuation:
        # Export one actual record per type from this admitted Work, including RemainingWork.
        fixtures = tmp_path / "core-record-fixtures"
        fixtures.mkdir()
        assert admitted["workspec"]["schema_version"].startswith("3.")
        shutil.copyfile(request.directory / "workspec.json", fixtures / "WorkSpec.json")
        (fixtures / "ArtifactReference.json").write_bytes(canonical(admitted["workspec"]["input_references"][0]))
        directories = {path.name: path for path in request.records.iterdir() if path.is_dir()}
        assert directories.keys() == work_records._ID_FIELDS.keys()
        for kind, directory in directories.items():
            shutil.copyfile(sorted(directory.glob("*.json"))[0], fixtures / f"{kind}.json")
        graph = json.loads((fixtures / "GraphSpec.json").read_bytes())
        assert graph["engine_id"] == config.WORK_ENGINE_ID
        assert graph["engine_version"] == config.COMPILE_RULES_VERSION
        assert graph["schema_version"].startswith("3.")
        seed = config.operation_root().parents[1] / "Core/tools/seed.py"
        checked = subprocess.run([sys.executable, str(seed), "check", "ProductForge", "--records", str(fixtures)],
                                 capture_output=True, text=True)
        assert checked.returncode == 0, checked.stdout + checked.stderr
        assert f"validated {len(directories) + 2} records" in checked.stdout


@pytest.mark.asyncio
async def test_work_start_refuses_pin_moved_since_admission(spec_project):
    e = spec_project
    work_id, _ = _admit(e, _draft(e))
    loaded = await actions.run_load_admission(WorkRunInput(work_id, 1), root=e.root)
    assert loaded["target_base"] == e.head
    fixtures.story(e.spec_checkout / PROJECT, 4, decision="The owner changed the project.")
    _commit(e.spec_checkout)
    with pytest.raises(ApplicationError, match="current project branch head"):
        await actions.work_integration_head({"target": loaded["target"], "target_base": loaded["target_base"]})


@pytest.mark.asyncio(loop_scope="module")
async def test_two_new_features_needing_each_others_criteria_converge(
    spec_project, temporal_env, monkeypatch,
):
    e = spec_project
    shutil.rmtree(e.spec_checkout / PROJECT / "spec", ignore_errors=True)
    write_spec(e.spec_checkout / PROJECT, spec_tree({
        "f1": (1, 10, ""),
        "f2": (11, 20, ""),
    }))
    _direction(e.spec_checkout, 2, "outline_approve", "confirmed")
    e.head = _commit(e.spec_checkout)
    draft = _draft(e, "spec_cycle")
    draft.update(admission.spec_criteria(draft, PROJECT, root=e.root))
    work_id, _ = _admit(e, draft, work_id=f"pf.{PROJECT}.b9")
    monkeypatch.setattr(config, "repo_root", lambda: e.root)
    monkeypatch.setattr(spec_v2_activities, "repo_root", lambda: e.root)
    dirs = {"f1": ("1-f1", 1, 1), "f2": ("2-f2", 2, 11)}
    peers = {"f1": ("f2", "2-f2", "기준-2-01-규칙.md"), "f2": ("f1", "1-f1", "기준-1-01-규칙.md")}

    from productforge.models import SpecFeatureInput

    @activity.defn(name="stub_feature_step")
    async def mutual_step(params: SpecFeatureInput) -> dict:
        wt = Path(params.worktree)
        fid = params.feature
        fdir, fnum, req_n = dirs[fid]
        peer_id, peer_dir, peer_rule = peers[fid]
        base = wt / PROJECT / "spec/기능" / fdir
        rule_dir = base / "기준"
        rule_dir.mkdir(parents=True, exist_ok=True)
        own_rule = rule_dir / f"기준-{fnum}-01-규칙.md"
        own_rule.write_text(f"---\ntags: [구조/기준]\n---\n# 기준-{fnum}-01: 규칙\n\n공통 규칙.\n", encoding="utf-8")
        peer_target = (f"../{peer_dir}/{peer_dir}.md" if params.cycle == 1
                       else f"../{peer_dir}/기준/{peer_rule}")
        if params.cycle == 2:
            assert (wt / PROJECT / "spec/기능" / peer_dir / "기준" / peer_rule).is_file()
        req = base / f"REQ-{req_n}-기능.md"
        req.write_text(
            f"---\ntags: [구조/요구사항]\n---\n# REQ-{req_n}: 기능\n\n"
            f"근거: 개요 1장\n\n"
            f"[상대 규칙]({peer_target})과 [내 규칙](기준/기준-{fnum}-01-규칙.md)을 따른다.\n\n"
            f"- AC-{req_n}-1: 규칙을 지킨다.\n  - Verify: 동작 확인\n",
            encoding="utf-8",
        )
        feat_doc = base / f"{fdir}.md"
        text = feat_doc.read_text(encoding="utf-8")
        link_line = f"- [REQ-{req_n}](REQ-{req_n}-기능.md)\n"
        if link_line not in text:
            feat_doc.write_text(text.rstrip() + f"\n\n## 요구사항\n\n{link_line}", encoding="utf-8")
        git(wt, "add", "--", f"{PROJECT}/spec/기능/{fdir}/")
        git(wt, "commit", "-m", f"spec({PROJECT}): {fid} c{params.cycle}")
        commit = git(wt, "rev-parse", "HEAD")
        proposals = ([f"{peer_id}의 기준 파일이 병합되면 정확한 기준 링크로 바꿉니다."] if params.cycle == 1 else [])
        return {
            "feature": fid, "branch": params.branch, "workflow_id": activity.info().workflow_id,
            "result": "pass", "reviews": 1, "findings": [], "commit": commit, "verified_commit": commit,
            "detail_ran": True, "review_modes": ["full"], "adjustments": {}, "evidence_requests": [],
            "outline_proposals": proposals, "questions": [], "findings_status": [],
        }

    @activity.defn(name="notify")
    async def notice(params: NotifyInput) -> dict:
        return {"outcome": "delivered"}

    @activity.defn(name="observe_usage")
    async def usage(refs: dict) -> dict:
        return {"decisions": dict.fromkeys(refs, {"kind": "allow"})}

    @activity.defn(name="v2_integrated_review")
    async def review(params: IntegratedReviewActivityInput) -> dict:
        if params.final_review:
            from stub_spec_review import final_pass

            return final_pass(params.digest, base_commit=params.base_commit)
        if params.cycle == 1:
            spec_root = e.spec_checkout / PROJECT / "spec/기능"
            assert (spec_root / "1-f1/기준/기준-1-01-규칙.md").is_file()
            assert (spec_root / "2-f2/기준/기준-2-01-규칙.md").is_file()
            rulings = [{"id": row["id"], "direction": 1, "reason": ""} for row in params.inbox]
            return {
                "digest": params.digest, "verdict": "fail", "pins": params.pins, "summary": "정확한 기준 링크로 교체 필요",
                "findings": [{"feature": "", "requirement": "none", "level": "detail", "severity": "medium",
                              "text": "기능 문서 링크를 병합된 기준 링크로 교체한다."}],
                "directions": [{
                    "rule": "두 기능의 임시 기능 문서 링크를 병합된 상대 기준 파일 링크로 교체한다.",
                    "check": "두 REQ가 상대 기준 파일을 직접 링크한다.",
                    "authority": {"kind": "shared", "path": "spec/개요.md", "heading": "1. f1"},
                    "changes": [
                        {"feature": "f1", "path": "spec/기능/1-f1/REQ-1-기능.md", "requirement": "REQ-1", "action": "기준-2-01 링크로 교체"},
                        {"feature": "f2", "path": "spec/기능/2-f2/REQ-11-기능.md", "requirement": "REQ-11", "action": "기준-1-01 링크로 교체"},
                    ],
                    "references": [], "resolves": [1], "needs_owner": False, "question": "", "decided": "",
                }],
                "previous": [], "inbox_rulings": rulings,
            }
        return {
            "digest": params.digest, "verdict": "pass", "pins": params.pins, "summary": "교차 기준 링크 확인 완료",
            "findings": [], "directions": [],
            "previous": [{"id": "I-1-1", "status": "resolved", "note": "두 기준 링크 모두 교체됨"}],
        }

    @activity.defn(name=SPEC_CYCLE_COMPOSE_ACTIVITY)
    async def compose(params: ComposeSpecCycleInput) -> dict:
        assert params.cycle == 2
        return {"plan": {"assignments": [
            {"feature": "f1", "goal": "기준-2-01 링크로 교체", "directions": ["I-1-1"], "adjustments": []},
            {"feature": "f2", "goal": "기준-1-01 링크로 교체", "directions": ["I-1-1"], "adjustments": []},
        ], "deferred": [], "summary": "병합된 상대 기준 링크를 반영합니다."}, "errors": []}

    registered = [*PARENT_ACTIVITIES, spec_v2_activities.prepare_spec_cycle_activity, notice, usage, review, compose,
                  mutual_step, actions.load_work_admission, actions.work_integration_head, actions.work_branch_lock,
                  actions.write_work_state, actions.write_work_usage]
    request = _Work(work_id, 1)
    queue = "spec-cycle-mutual-criteria"
    async with Worker(temporal_env.client, task_queue=queue, workflows=[WorkRunWorkflow, StubFeatureWorkflow],
                      activities=registered, plugins=[LangGraphPlugin(graphs={})]):
        result = await temporal_env.client.execute_workflow(WorkRunWorkflow.run, request.input,
                                                             id=request.workflow_id, task_queue=queue)
    assert result["outcome"] == "complete" and result["segments"] == 2
    cycles = specs.parse_cycles(e.spec_checkout / PROJECT)
    assert [c["cycle"] for c in cycles] == [1, 2]
    assert cycles[0]["merged"] == ["f1", "f2"] and cycles[-1]["decision"] == "converged"
    req1 = (e.spec_checkout / PROJECT / "spec/기능/1-f1/REQ-1-기능.md").read_text(encoding="utf-8")
    req2 = (e.spec_checkout / PROJECT / "spec/기능/2-f2/REQ-11-기능.md").read_text(encoding="utf-8")
    assert "../2-f2/기준/기준-2-01-규칙.md" in req1
    assert "../1-f1/기준/기준-1-01-규칙.md" in req2
