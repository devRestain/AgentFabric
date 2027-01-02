from copy import deepcopy
import json
from pathlib import Path

import pytest
from operationkit import work
from temporalio.converter import default

from productforge import config, registry, schemas, specs, work_records as records
from productforge.integration_plan import (
    adjustment_completed, carry_deferred_own_items, derive_waves, direction_id, directive_progress,
    earlier_review_findings, feature_own_items, final_baseline, open_notes, is_bootstrap, obsolete_directions, applied_replacements, open_adjust_directives, replaced_choices, open_directions, same_cause_errors,
    open_rework_items, record_plan, set_aside_notes, validate_plan, WaveStep, wave_graph, wave_groups,
)
from productforge.models import SpecFeatureInput, cycle_payload
from productforge.spec_cycle_method import CAPABILITIES as CYCLE_CAPABILITIES
from productforge.spec_outline_method import CAPABILITIES as OUTLINE_CAPABILITIES
from productforge.spec_feature_graph import ComposeSpecCycleInput, IntegratedReviewActivityInput, PrepareCycleInput
from productforge.spec_references import CONFIG_PATH, load_contract_references
from productforge.spec_scope import cycle_budget_history

# C records: SpecHub, lemnosisland at eab3f5952933fa2d577148889a398d7f8cbe2580.
FIXTURES = Path(__file__).parent / "fixtures/lemnosisland-integration"
FEATURES = ["mailbox-intake", "intake-resilience", "experience-synthesis", "release-review",
            "adoption-approval", "batch-operations", "operation-alignment"]
DATE = "2026-12-22T08:00:00Z"


def cycle(n):
    return specs.parse_cycle_text((FIXTURES / f"C-{n}.md").read_text())


def assignment(fid, *, directions=(), adjustments=(), after=None):
    return {"feature": fid, "goal": "정확한 참조와 맞춥니다.", "directions": list(directions),
            "adjustments": list(adjustments), **({"after": after} if after is not None else {})}


def plan(assignments=(), deferred=()):
    return {"assignments": list(assignments), "deferred": [{"item": item, "reason": "다음 사이클에서 처리합니다.", "cause": "limit"}
                                                               for item in deferred],
            "summary": "참조를 정리하고 남은 작업을 나눴습니다."}


def direction(*fids, authority=None, n=1):
    auth = authority or fids[0]
    return {"id": direction_id(7, n), "resolves": [1], "rule": "규칙", "check": "확인", "references": [],
            "authority": {"kind": "feature", "path": f"spec/기능/1-{auth}/1-{auth}.md", "heading": "규칙"},
            "changes": [{"feature": fid, "path": f"spec/기능/1-{fid}/1-{fid}.md", "requirement": "REQ-1", "action": "정리"}
                        for fid in fids], "needs_owner": False, "question": "", "status": "unresolved", "note": "",
            "outline": False}


def compose_graph(steps):
    """Build the Cycle start/waves/all-join/decision topology, then compile Core records."""
    contract = records.load_core()
    pins = records.live_pins(contract)
    definition = registry.resolve_team("spec", CYCLE_CAPABILITIES | OUTLINE_CAPABILITIES, method_id="spec_cycle")
    spec = work.admit_draft({"objective": "Verify the allocation.", "target_kind": "team", "target_name": "spec",
                             "acceptance_criteria": [{"criterion_id": "done", "description": "Verify the result."}]},
                            work_id="pf.example.b1", work_spec_revision=1, admission_receipt_id="pf.example.b1.admitted",
                            owner_operation_id="productforge", pins=pins)
    ids = {"graph_id": "pf.example.b1.r1.s1", "graph_revision": 1}
    tasks = [f"feature.{step.feature}" for step in steps]
    extra, links = wave_graph([[f"feature.{fid}" for fid in wave] for wave in wave_groups(steps)], "prepare", "merge")
    nodes = [records.graph_node(**ids, node_id=nid, node_kind=kind, **fields) for nid, kind, fields in [
        ("prepare", "start", {}), *((nid, "task", {"handler_id": "productforge.spec_feature_loop",
                                                   "handler_version": "1.0.0"}) for nid in tasks),
        *((nid, kind, {"join_policy": "all"} if kind == "join" else {}) for nid, kind in extra),
        ("merge", "join", {"join_policy": "all"}), ("snapshot", "decision", {}),
    ]]
    links.append(("merge", "snapshot"))
    edges = [records.graph_edge(**ids, edge_id=f"e{n:03}", source_node_id=src, target_node_id=dst, condition="success")
             for n, (src, dst) in enumerate(links, 1)]
    candidate, = [c for c in definition["candidate_executors"] if c["role_id"] == "spec_feature_loop"]
    assignments = [records.graph_assignment(pins, spec, candidate, **ids, node_id=nid, work_run_id="pf.example.b1.r1",
                                            selection_authority="operation_fixed")
                   for nid in [*tasks, *(nid for nid, kind in extra if kind == "task")]]
    graph = records.graph_spec(pins, **ids, start_node_id="prepare", max_steps=len(nodes), nodes=nodes, edges=edges)
    errors, compiled = work.validate_graph_v3(spec, definition, graph, nodes, edges, assignments, contract.limits)
    assert not errors, errors
    return compiled


@pytest.mark.parametrize(("variant", "findings", "count"), [("B", 27, 21), ("C", 24, 19), ("D", 27, 23)])
def test_real_direction_sets_compile(variant, findings, count):
    directions = json.loads((FIXTURES / f"{variant}-directions.json").read_text())
    assert len(directions) == count
    review = {"verdict": "fail", "directions": directions,
              "findings": [{"level": "detail"}] * findings, "previous": []}
    schemas.validate_recorded_review(review, 1)
    opened = open_directions([{"cycle": 1, "integrated": review}])
    taken = {key: row for key, row in opened.items() if not row["needs_owner"] and not row["outline"]}
    assignments = [assignment(fid, directions=[key for key, row in taken.items()
                                                if any(item["feature"] == fid for item in row["changes"])])
                   for fid in FEATURES]
    checked = plan([row for row in assignments if row["directions"]], [key for key in opened if key not in taken])
    assert validate_plan(checked, {"directions": opened, "directives": {}, "own_items": {}}, FEATURES) == []
    steps = derive_waves(checked, opened, FEATURES)
    assert len(steps) >= 5
    wave = {step.feature: step.wave for step in steps}
    assert all(wave[peer] < step.wave for step in steps for peer in step.predecessors)
    assert len(wave_groups(steps)) < len(steps)  # these sets took one feature after another before
    compose_graph(steps)
    # Direction provenance: every named exact reference remains a selector for each assigned feature.
    for step in steps:
        expected = {ref["path"] for row in taken.values()
                    if any(c["feature"] == step.feature for c in row["changes"])
                    for ref in [row["authority"], *row["references"]] if ref["path"]}
        assert expected == {r["path"] for r in step.references if "path" in r}


def test_c6_undefined_name_orders_and_a_shared_adjust_runs_in_parallel():
    finding = cycle(6)["integrated"]["findings"][1]
    assert finding["feature"] == "intake-resilience" and "contract_violation" in finding["text"]
    assert "mailbox-intake" in finding["text"] and "D10" in finding["text"]
    alpha, beta, independent = FEATURES[:3]
    checked = plan([assignment(fid, adjustments=["D-11/D10"]) for fid in (beta, alpha, independent)])
    steps = derive_waves(checked, {}, FEATURES)
    assert wave_groups(steps) == [[alpha, beta, independent]]
    compose_graph(steps)

    use = {"at": "spec/x.md:1", "text": "contract_violation"}
    names = {"contract_violation": {alpha: use, beta: use}}
    steps = derive_waves(checked, {}, FEATURES, names)
    assert wave_groups(steps) == [[alpha, independent], [beta]]
    assert steps[2].predecessors == []  # an undefined name orders, it does not block
    assert steps[2].references == [{"kind": "feature", "feature": alpha}]
    compose_graph(steps)

    checked["assignments"][0]["defines"] = ["contract_violation"]  # the definer writes first, whatever the map order
    assert wave_groups(derive_waves(checked, {}, FEATURES, names)) == [[beta, independent], [alpha]]
    checked["assignments"][2].update(after=[beta], after_reason="앞 기능이 바꾸는 규칙을 읽어야 합니다.")
    steps = derive_waves(checked, {}, FEATURES)  # the Manager can order features that share nothing else
    assert wave_groups(steps) == [[alpha, beta], [independent]]
    compose_graph(steps)


def test_manager_order_names_and_deferrals_are_checked():
    a, b = "alpha", "bravo"
    use = {"at": "spec/x.md:1", "text": "`state`"}
    names = {"state": {a: use, b: use}, "only_b": {b: use}}
    rework = {"directions": {}, "directives": {"D-1/D1": "정리"}, "own_items": {}}
    rows = [assignment(a, adjustments=["D-1/D1"]), assignment(b, adjustments=["D-1/D1"])]
    rows[0].update(defines=["state"], after=[b], after_reason="b의 값을 읽습니다.")
    assert validate_plan(plan(rows), rework, [a, b], shared_names=names) == []
    rows[0]["defines"] = ["state", "only_b", "unknown"]  # a definer need not use the name itself
    rows[1].update(defines=["state"], after=[a])
    assert validate_plan(plan(rows), rework, [a, b], shared_names=names) == [
        "alpha: 'unknown' is not a listed shared name",
        "bravo: give after_reason exactly when after names a feature",
        "'state': only one feature may define it, not alpha and bravo", "after must not form a cycle"]
    late = plan(deferred=["D-1/D1"])
    late["deferred"][0].pop("cause")
    assert validate_plan(late, rework, [a, b]) == [
        "D-1/D1: give the deferral cause, one of dependency, owner_decision, limit"]


def test_only_an_explicit_replacement_supersedes_a_choice():
    rows = [{"kind": "adjust", "directives": ["D1: I-1-1은 그대로 두고 문구만 다듬습니다.", "D2: I-1-2 대신 백 번으로 바꿉니다."]}]
    assert replaced_choices(rows) == {"I-1-2"}
    # A D that another D replaced before it ran is also stored as applied.
    adjust = [{**rows[0], "id": "D-3", "status": "applied"}]
    assert applied_replacements([{"adjustments_status": {"D-3": {"status": "queued"}}}, {}], adjust) == set()
    assert applied_replacements([{"adjustments_status": {"D-3": {"status": "applied"}}}], adjust) == {"I-1-2"}


def test_hints_and_authority_break_cycles_without_widening_blockers():
    a, b, c = "alpha", "bravo", "charlie"
    ab, bc = direction(a, b, authority=b), direction(b, c, authority=b, n=2)
    dirs = {row["id"]: row for row in (ab, bc)}
    checked = plan([assignment(a, directions=[ab["id"]]), assignment(b, directions=list(dirs)),
                    assignment(c, directions=[bc["id"]])])
    feature_dirs = {fid: f"기능/1-{fid}" for fid in (a, b, c)}
    assert [s.feature for s in derive_waves(checked, dirs, [a, b, c], feature_dirs=feature_dirs)] == [b, a, c]
    checked["assignments"][2]["after"] = [a]
    checked["assignments"][1]["after"] = [a]
    steps = derive_waves(checked, dirs, [a, b, c], feature_dirs=feature_dirs)
    assert [s.feature for s in steps] == [a, b, c] and steps[-1].predecessors == [b]
    assert steps[-1].references[:2] == [{"kind": "feature", "feature": a}, {"kind": "feature", "feature": b}]
    checked["assignments"][0]["after"] = [b]  # cyclic hints still yield acyclic edges
    compose_graph(derive_waves(checked, dirs, [a, b, c], feature_dirs=feature_dirs))


def test_only_text_that_changes_this_cycle_makes_a_feature_wait():
    a, b, c, d = "alpha", "bravo", "charlie", "delta"
    dirs_of = {fid: f"기능/1-{fid}" for fid in (a, b, c, d)}
    edits = direction(a, b, c, authority=a)  # two consumers of one rule do not wait for each other
    settled = direction(d, authority=b, n=2)  # cites a file of bravo that nobody edits now
    settled["authority"]["path"] = "spec/기능/1-bravo/REQ-9-그대로.md"
    settled["references"] = [{"path": edits["changes"][0]["path"], "heading": ""}]
    checked = plan([assignment(d, directions=["I-7-2"]), *(assignment(fid, directions=["I-7-1"]) for fid in (a, b, c))])
    steps = derive_waves(checked, {"I-7-1": edits, "I-7-2": settled}, [a, b, c, d], feature_dirs=dirs_of)
    assert wave_groups(steps) == [[a, d], [b, c]]
    assert {s.feature: s.predecessors for s in steps} == {a: [], d: [], b: [a], c: [a]}
    compose_graph(steps)


@pytest.mark.parametrize("features", [["alpha", "bravo", "charlie"], ["alpha", "charlie", "bravo"], ["charlie", "bravo", "alpha"]])
def test_only_a_feature_inside_a_circle_of_waits_goes_early(features):
    row = direction("alpha", "bravo", "charlie", authority="alpha")
    checked = plan([assignment(fid, directions=[row["id"]], after=["bravo"] if fid == "alpha" else None) for fid in features])
    steps = derive_waves(checked, {row["id"]: row}, features, feature_dirs={fid: f"기능/1-{fid}" for fid in features})
    assert wave_groups(steps) == [["bravo"], ["alpha"], ["charlie"]]
    assert steps[-1].predecessors == ["alpha"]


@pytest.mark.parametrize("groups", [[2], [1, 1], [1, 3], [3, 1], [2, 2, 2], [1, 2, 1, 3], [3, 1, 2]])
def test_every_shape_of_waves_compiles(groups):
    fids = iter(FEATURES)
    steps = [WaveStep(next(fids), wave, [], []) for wave, size in enumerate(groups, 1) for _ in range(size)]
    compose_graph(steps)


def test_mutual_authority_orders_distinct_directions():
    a, b = "alpha", "bravo"
    first, second = direction(a, authority=b), direction(b, authority=a, n=2)
    checked = plan([assignment(a, directions=[first["id"]]), assignment(b, directions=[second["id"]])])
    steps = derive_waves(checked, {d["id"]: d for d in (first, second)}, [a, b],
                          feature_dirs={fid: f"기능/1-{fid}" for fid in (a, b)})
    assert [step.feature for step in steps] == [a, b]
    assert steps[0].references == [{"kind": "spec", "path": second["changes"][0]["path"]}]
    assert steps[1].predecessors == [a] and steps[1].references[-1]["feature"] == a
    compose_graph(steps)


@pytest.fixture
def valid_plan():
    d = direction("alpha", "bravo")
    req = {"directions": {d["id"]: d}, "directives": {"D-1/D1": "수정"},
           "own_items": {"charlie": [{"feature": "charlie", "severity": "high", "requirement": "REQ-4", "text": "수정"}]}}
    checked = plan([assignment("alpha", directions=[d["id"]], adjustments=["D-1/D1"]),
                    assignment("bravo", directions=[d["id"]])], ["charlie"])
    return checked, req, ["alpha", "bravo", "charlie", "delta"]


def test_validate_plan_exact_refusals(valid_plan):
    checked, req, features = valid_plan
    assert validate_plan(checked, req, features) == []  # even high own items can be deferred
    assert validate_plan(plan(deferred=["I-7-1", "D-1/D1", "charlie"]), req, features) == []
    assert validate_plan(plan(), req, features) == [
        "I-7-1: must assign the whole direction or defer it", "D-1/D1: must assign the directive or defer it",
        "charlie: must assign the feature or defer its own items",
    ]
    malformed = {**checked, "questions": []}
    assert validate_plan(malformed, req, features) == [
        "Schema validation failed at <root>: Additional properties are not allowed ('questions' was unexpected)"]

    checks = [
        (lambda p: p["assignments"].append(assignment("unknown", adjustments=["D-1/D1"])),
         ["unknown: unknown assigned feature"]),
        (lambda p: p["assignments"].append(p["assignments"][0]), ["alpha: duplicate assignment"]),
        (lambda p: p["assignments"].append(assignment("delta")), ["delta: assignment has no open rework items"]),
        (lambda p: p["assignments"][0]["adjustments"].append("D-2/D1"), ["alpha: unknown or closed item D-2/D1"]),
        (lambda p: p["assignments"][0].update(after=["alpha", "delta"], after_reason="순서"),
         ["alpha: after must name another assigned feature, not alpha",
          "alpha: after must name another assigned feature, not delta"]),
        (lambda p: p["deferred"].extend(p["deferred"]), ["charlie: duplicate deferral"]),
        (lambda p: p["deferred"].append({"item": "D-2/D1", "reason": "나중에", "cause": "limit"}), ["D-2/D1: no open item to defer"]),
        (lambda p: p["deferred"].append({"item": "I-7-1", "reason": "나중에", "cause": "limit"}),
         ["I-7-1: cannot be assigned and deferred"]),
        (lambda p: p["assignments"].pop(), ["I-7-1: assign to exactly these affected features: alpha, bravo"]),
        (lambda p: p["assignments"].append(assignment("delta", directions=["I-7-1"])),
         ["I-7-1: assign to exactly these affected features: alpha, bravo"]),
    ]
    for mutate, errors in checks:
        bad = deepcopy(checked)
        mutate(bad)
        assert validate_plan(bad, req, features) == errors
    d = req["directions"]["I-7-1"]
    d.update(needs_owner=True, question="확인해 주세요", question_id="Q-3")
    assert validate_plan(checked, req, features) == ["I-7-1: owner question must be answered before assignment"]
    assert validate_plan(checked, req, features, answered_questions=["Q-3"]) == []
    d["outline"] = True
    assert validate_plan(checked, req, features, answered_questions=["Q-3"]) == ["I-7-1: outline direction cannot be assigned"]


def test_empty_changes_uses_all_named_finding_features_for_assignment_and_order():
    alpha, bravo = "alpha", "bravo"
    packet = {**direction(alpha), "changes": [], "resolves": [1, 2], "needs_owner": True,
              "question": "어떤 규칙을 사용할까요?", "question_id": "Q-1",
              "authority": {"kind": "shared", "path": "", "heading": ""}}
    issues = [{"feature": fid, "level": "detail", "severity": "medium", "requirement": "none", "text": "인계 규칙을 확인합니다."}
              for fid in (alpha, bravo, "")]
    cycles = [{"cycle": 7, "integrated": {"verdict": "fail", "directions": [packet], "findings": issues}, "inputs": {}}]
    rework = open_rework_items(cycles, [], [alpha, bravo], issues)
    assert rework["directions"]["I-7-1"]["affected_features"] == [alpha, bravo]
    assert not rework["own_items"] and earlier_review_findings(cycles) == issues[2:]
    checked = plan([assignment(alpha, directions=["I-7-1"]), assignment(bravo, directions=["I-7-1"])])
    assert validate_plan(checked, rework, [alpha, bravo]) == ["I-7-1: owner question must be answered before assignment"]
    assert validate_plan(checked, rework, [alpha, bravo], answered_questions=["Q-1"]) == []
    assert validate_plan(plan(checked["assignments"][:1]), rework, [alpha, bravo], answered_questions=["Q-1"]) == [
        "I-7-1: assign to exactly these affected features: alpha, bravo"]
    assert [(s.feature, s.predecessors) for s in derive_waves(checked, rework["directions"], [alpha, bravo])] == [
        (alpha, []), (bravo, [])]  # both follow the owner's answer; neither edits what the other must read
    packet["resolves"] = [3]
    featureless = open_rework_items(cycles, [], [alpha, bravo], issues)
    assert featureless["directions"]["I-7-1"]["affected_features"] == []
    errors = validate_plan(checked, featureless, [alpha, bravo], answered_questions=["Q-1"])
    assert "I-7-1: direction without affected features cannot be assigned" in errors


@pytest.mark.parametrize("bad", [" ", "가" * 401])
def test_assignment_goal_validation(bad):
    p = plan([assignment("alpha")])
    p["assignments"][0]["goal"] = bad
    with pytest.raises(ValueError, match=r"assignments\.0\.goal"):
        schemas.validate_node_result(schemas.SPEC_CYCLE_PLAN_SCHEMA, p)


def test_open_directions_survive_approval_and_close_on_feedback_or_removed_path():
    first, second = direction("alpha"), direction("bravo", n=2)
    history = [{"cycle": 7, "outline_approval": "D-9", "integrated": {
        "verdict": "fail", "findings": [{"level": "detail"}], "directions": [first, second]}}]
    history.append({"cycle": 8, "outline_approval": "D-10", "integrated": {"verdict": "fail", "previous": [
        {"id": first["id"], "status": "resolved", "note": "완료"},
        {"id": second["id"], "status": "partial", "note": "일부"},
    ]}})
    opened = open_directions(history)
    assert list(opened) == [second["id"]] and opened[second["id"]]["status"] == "partial"
    closure = obsolete_directions(opened, [first["authority"]["path"]])
    assert closure == [{"id": second["id"], "status": "obsolete", "note": "경로 삭제: spec/기능/1-bravo/1-bravo.md"}]
    assert open_directions([*history, {"cycle": 9, "integrated": {"verdict": "fail", "previous": closure}}]) == {}


def test_real_legacy_record_round_trips_without_new_keys():
    for n in (1, 5, 6):
        row = cycle(n)
        assert "directions" not in row["integrated"] and "plan" not in row["inputs"]
        expected = (FIXTURES / f"C-{n}.md").read_text().replace("---\n", "---\ntags: [운영/회차]\n", 1)
        assert specs.render_cycle_record(row, date=row["date"]) == expected


def next_record(record, n):
    row = deepcopy(record)
    row.update(cycle=n, workflow_id="pf-pf.lemnosisland.b13-r1")
    row.update(decision="continue", stop_reason="")
    row["inputs"].update(adjustments=[])
    row["integrated"].update(directions=[], previous=[])
    return row


def round_trip(row):
    return specs.parse_cycle_text(specs.render_cycle_record(row, date=DATE))


def test_bootstrap_budget_one_work_from_real_c6():
    c5, c6 = cycle(5), cycle(6)
    assert is_bootstrap([c5, c6]) and not is_bootstrap([])
    assert not is_bootstrap([{**c6, "integrated": {**c6["integrated"], "verdict": "pass"}}])
    c7, c8, c9 = [next_record(c6, n) for n in (7, 8, 9)]
    c7["inputs"]["bootstrap"] = True
    assert not is_bootstrap([c6, round_trip(c7)])
    later_scoped = {**c6, "cycle": 8}
    assert is_bootstrap([c6, later_scoped])
    assert not is_bootstrap([c6, round_trip(c7), later_scoped])
    assert not is_bootstrap([next_record(c6, 7), later_scoped])  # protocol ran without the free review
    c9.update(decision="stop", stop_reason="invalid_directions")
    assert not is_bootstrap([round_trip(c9)])
    for n, expected in enumerate((1, 1, 2, 3), 2):
        rows = [c5, c6, c7, c8, c9][:n]
        assert cycle_budget_history(rows, outline_approval="D-9", adjustments=[]) == (expected, [])
    c7["inputs"]["adjustments"] = ["D-11"]
    with pytest.raises(ValueError, match="inputs.bootstrap must be true and excludes"):
        round_trip(c7)


def test_deferred_own_items_survive_two_cycles_and_are_not_duplicated():
    basis = cycle(6)
    item = basis["integrated"]["findings"][1]
    fid = item["feature"]
    c7, c8 = [next_record(basis, n) for n in (7, 8)]
    own = feature_own_items(FEATURES, [item])
    c7["inputs"]["plan"] = record_plan(plan(deferred=[fid]), [], own)
    rework = open_rework_items([basis, round_trip(c7)], [], FEATURES, [item])
    assert rework["own_items"] == own
    c8["inputs"]["plan"] = record_plan(plan(deferred=[fid]), [], rework["own_items"])
    c7, c8 = round_trip(c7), round_trip(c8)
    assert carry_deferred_own_items([basis, c7, c8], []) == [item]
    assert carry_deferred_own_items([basis, c7, next_record(basis, 8)], []) == [item]
    c9 = next_record(basis, 9)
    allocated = plan([assignment(fid)])
    assert validate_plan(allocated, rework, FEATURES) == []
    c9["inputs"]["plan"] = record_plan(allocated, derive_waves(allocated, {}, FEATURES), own)
    assert carry_deferred_own_items([basis, c7, c8, round_trip(c9)], []) == []


def test_direction_carries_covered_finding_instead_of_leaking_through_an_older_deferral():
    basis = cycle(6)
    item = basis["integrated"]["findings"][0]
    fid = item["feature"]
    c7 = next_record(basis, 7)
    c7["inputs"]["plan"] = record_plan(plan(deferred=[fid]), [], {fid: [item]})
    path = f"spec/기능/1-{fid}/REQ-1-규칙.md"
    c7["integrated"]["directions"] = [{"id": "I-7-1", "resolves": [1], "rule": "인계 계약을 따릅니다.",
                                       "authority": {"kind": "feature", "path": path, "heading": ""}, "references": [],
                                       "changes": [{"feature": fid, "path": path, "requirement": "none", "action": "맞춥니다."}],
                                       "check": "확인합니다.", "needs_owner": False, "question": ""}]
    uncovered = {**item, "text": "별도의 미해결 항목입니다."}
    assert carry_deferred_own_items([c7], [item, uncovered]) == [uncovered]
    assert open_rework_items([c7], [], FEATURES, [item, uncovered])["own_items"] == {fid: [uncovered]}


def test_record_plan_round_trips_derived_order_blockers_and_selectors(valid_plan):
    checked, req, features = valid_plan
    steps = derive_waves(checked, req["directions"], features,
                          feature_dirs={fid: f"기능/1-{fid}" for fid in features})
    row = next_record(cycle(6), 7)
    row["inputs"]["plan"] = record_plan(checked, steps, req["own_items"])
    stored = round_trip(row)["inputs"]["plan"]
    assert stored["order"] == ["alpha", "bravo"]
    assert stored["predecessors"] == {"alpha": [], "bravo": ["alpha"]}
    assert stored["references"]["bravo"] == [
        {"kind": "feature", "feature": "alpha"},
        {"kind": "spec", "feature": "alpha", "path": "spec/기능/1-alpha/1-alpha.md"},
    ]
    assert stored["waves"] == [["alpha"], ["bravo"]]
    row["inputs"]["plan"]["waves"] = [["bravo", "alpha"]]
    with pytest.raises(ValueError, match="waves must group the order"):
        round_trip(row)
    row["inputs"]["plan"]["waves"] = [["bravo"], ["alpha"]]
    row["inputs"]["plan"]["order"].reverse()
    with pytest.raises(ValueError, match="invalid predecessors"):
        round_trip(row)


def test_split_d_finishes_and_reference_evidence_round_trips():
    d = {"kind": "adjust", "status": "queued", "id": "D-12", "directives": ["D1: 수정 하나", "D2: 수정 둘"]}
    first, second = [next_record(cycle(6), n) for n in (7, 8)]
    first["adjustments_status"] = {"D-12": {"status": "queued", "features": {},
                                           "directives": {"D1": "applied", "D2": "deferred"}}}
    second["adjustments_status"] = {"D-12": {"status": "applied", "features": {}, "directives": {"D2": "not_needed"}}}
    fid = "mailbox-intake"
    ref = {"path": "spec/기능/2-intake-resilience/2-intake-resilience.md", "commit": "a" * 40, "blob": "b" * 40}
    second["features"][fid].update(result="prerequisite_failed", references=[ref])
    first, second = round_trip(first), round_trip(second)
    assert second["features"][fid]["references"] == [ref]
    assert open_adjust_directives([d], [first]) == {"D-12/D2": "수정 둘"}
    assert not adjustment_completed(d, directive_progress([first]))
    assert open_adjust_directives([d], [second, first]) == {}
    assert adjustment_completed(d, directive_progress([second, first]))


def test_review_schema_owns_ids_with_optional_slice_preservation():
    digest = "sha256:" + "a" * 64
    base = {"summary": "검토를 완료했습니다.", "digest": digest, "verdict": "fail", "findings": [
        {"level": "detail", "feature": "alpha", "severity": "medium", "requirement": "REQ-1", "text": "수정"}]}
    stored = direction("alpha")
    review = {key: value for key, value in stored.items() if key not in {"id", "status", "note", "outline"}}
    current = {**base, "directions": [review], "previous": [{"id": "I-6-1", "status": "obsolete", "note": "삭제"}]}
    assert schemas.validate_node_result("integrated_review", current) == current
    assert schemas.validate_node_result("integrated_review", {**current, "preservation": []})
    for field, bad in [("authority", "external"), ("id", "I-7-1"), ("resolves", [2]), ("needs_owner", True)]:
        with pytest.raises(ValueError):
            schemas.validate_node_result("integrated_review", {**current, "directions": [{**review, field: bad}]})


def test_config_read_at_contract_pin_and_pointer_shapes():
    root = config.repo_root()
    entries = load_contract_references((root / CONFIG_PATH).read_text(), project="lemnosisland")
    assert len(entries) == 5
    for entry in entries:
        path = root / entry["path"]
        assert path.is_file()
        if pointer := entry.get("pointer"):
            subtree = json.loads(path.read_bytes())
            for part in pointer.split("/")[1:]:
                subtree = subtree[part.replace("~1", "/").replace("~0", "~")]
            assert subtree
    for item in ({"path": "../escape.md"}, {"pointer": "#/wrong"}, {"pointer": "/wrong~2"}, {"repo": "somewhere"}):
        entry = {**entries[0], **item}
        with pytest.raises(ValueError, match="spec-references.json"):
            load_contract_references(json.dumps({"lemnosisland": [entry]}), project="lemnosisland")
    with pytest.raises(ValueError, match="duplicate reference id"):
        load_contract_references(json.dumps({"lemnosisland": entries + entries}), project="lemnosisland")


@pytest.mark.asyncio
async def test_empty_new_cycle_fields_omitted_and_manager_packet_temporal_round_trip():
    prepare = PrepareCycleInput("/test", "demo", 2, "D-1")
    review = IntegratedReviewActivityInput("wf", "demo", "/test", 2, "sha256:" + "a" * 64, "a" * 40)
    feature = SpecFeatureInput("demo", "reader", 2, "/test", "branch", "a" * 40)
    assert "mode" not in cycle_payload(prepare)
    assert cycle_payload(review).keys().isdisjoint({"directions", "goals", "contract_references"})
    assert cycle_payload(feature).keys().isdisjoint({"review_only", "directives", "directions", "goal", "references",
                                                    "contract_references", "blocked_by", "defines", "defined_elsewhere"})
    feature.review_only = True
    assert cycle_payload(feature)["review_only"] is True
    decoded, = await default().decode(await default().encode([cycle_payload(feature)]), [SpecFeatureInput])
    assert decoded == feature
    inputs = ComposeSpecCycleInput("wf", "/specs", "demo", "a" * 40, 8, {"directions": {"I-7-1": direction("reader")},
                                                       "directives": {}, "own_items": {}},
                                   [{"feature": "reader", "summary": "요약"}], {}, 2, "pi:test",
                                   {"spec_manager": ["pi:test"]})
    decoded, = await default().decode(await default().encode([inputs]), [ComposeSpecCycleInput])
    assert decoded == inputs


def test_result_validator_sees_the_parsed_result_before_the_schema(tmp_path):
    from productforge import schemas

    seen = []

    def check(data):
        seen.append(data)
        raise ValueError("exact refusal")

    path = tmp_path / "result.json"
    path.write_text('{"directions": "malformed"}')
    token = schemas.result_validator.set(check)
    try:
        assert schemas.load_and_validate_result("integrated_review", path) == (None, "exact refusal")
    finally:
        schemas.result_validator.reset(token)
    assert seen == [{"directions": "malformed"}]
    assert "Schema validation failed" in schemas.load_and_validate_result("integrated_review", path)[1]


def test_neighbouring_features_join_the_references_only_while_they_fit():
    """2027-01-01, C-25: six whole features over 1 MiB stopped the seventh before it wrote a word."""
    from types import SimpleNamespace

    from productforge.spec_cycle_method import _assignment_references

    def sized(*sizes):
        return {f"spec/기능/{n}-x/{n}-{part}.md": {"blob": str(n) * 40, "size": size}
                for n in (1, 2, 3) for part, size in enumerate(sizes if n < 3 else sizes[:1])}

    files = sized(*[100 * 1024] * 5)
    selectors = [{"kind": "feature", "feature": f"f{n}"} for n in (1, 2)] + [{"kind": "spec", "path": "spec/기능/3-x/3-0.md"}, {"kind": "contract", "path": "rules"}]
    inventory = {"rules.json": {"blob": "c" * 40, "size": 1024}}
    plan = {"allocation": {"references": {"f4": selectors}}, "reference_inventory": files, "base_commit": "a" * 40,
            "contract_inventory": inventory, "feature_dirs": {f"f{n}": f"기능/{n}-x" for n in (1, 2, 3)}}
    pins = {"commit": "b" * 40, "items": [{"id": "rules", "path": "rules.json"}]}
    segment = SimpleNamespace(data={"plan": plan}, results={"prepare": {}},
                              run=SimpleNamespace(admitted={"context": {"method_inputs": {"contract_references": pins}}}))

    def supplied():
        found, _ = _assignment_references(segment, "f4")
        assert {"spec/기능/3-x/3-0.md", "rules.json"} <= {row["path"] for row in found}  # what the work cites always comes
        return {row["path"].split("/")[2] for row in found if row["path"].startswith("spec/")} - {"3-x"}

    assert supplied() == {"1-x"}  # the second neighbour no longer fits
    inventory["rules.json"]["size"] = 500 * 1024
    assert supplied() == set()
    inventory["rules.json"]["size"] = 1024
    plan["reference_inventory"] = sized(1024)
    assert supplied() == {"1-x", "2-x"}
    plan["reference_inventory"] = sized(1024, 129 * 1024)  # one file above the writer's limit
    assert supplied() == set()
    plan["allocation"]["same_cause"] = [{"directions": ["I-1-1"], "feature": "f1"}]
    plan["rework"] = {"directions": {"I-1-1": {"changes": [{"path": "spec/기능/1-x/1-9.md"}]}}}
    assert supplied() == {"1-x"}  # the feature that writes the rule still gives every file that fits
    found, _ = _assignment_references(segment, "f4")
    assert "spec/기능/1-x/1-1.md" not in {row["path"] for row in found}
    plan["reference_inventory"] = sized(*[100 * 1024] * 9, 110 * 1024)  # the edited rule comes before smaller files
    found, _ = _assignment_references(segment, "f4")
    assert "spec/기능/1-x/1-9.md" in {row["path"] for row in found}


def test_directions_with_one_cause_wait_for_the_feature_that_writes_the_rule():
    a, b, c = "alpha", "bravo", "charlie"
    opened = {"I-7-1": direction(a), "I-7-2": direction(a, b, authority=b, n=2), "I-7-3": direction(c, n=3)}
    rework = {"directions": opened, "directives": {}, "own_items": {}}
    for did, fids in (("I-7-1", [a]), ("I-7-2", [a, b]), ("I-7-3", [c])):
        opened[did]["affected_features"] = fids
    checked = {**plan([assignment(a, directions=["I-7-1", "I-7-2"]), assignment(b, directions=["I-7-2"]),
                       assignment(c, directions=["I-7-3"])]), "same_cause": [{"directions": ["I-7-1", "I-7-2"], "feature": a}]}
    dirs_of = {fid: f"기능/1-{fid}" for fid in (a, b, c)}
    opened["I-7-2"]["authority"]["path"] = "spec/기능/1-bravo/REQ-9-그대로.md"
    assert validate_plan(checked, rework, [a, b, c]) == []
    steps = derive_waves(checked, opened, [a, b, c], feature_dirs=dirs_of)
    assert wave_groups(steps) == [[a, c], [b]]
    compose_graph(steps)
    checked["same_cause"] = [{"directions": ["I-7-1", "I-7-2"], "feature": c}, {"directions": ["I-7-2", "I-9-9"], "feature": a}]
    assert validate_plan(checked, rework, [a, b, c]) == [
        "same_cause I-7-1, I-7-2: charlie must be a feature assigned one of these directions",
        "same_cause I-7-2, I-9-9: group only directions assigned in this round, not I-9-9",
        "same_cause I-7-2, I-9-9: a direction may be in only one group"]
    assert steps[-1].predecessors == [a]  # no pass of the writer, no run of the others
    early = {**record_plan(checked, steps, {}), "same_cause": [{"directions": ["I-7-1", "I-7-2"], "feature": a}]}
    specs._validate_recorded_plan(early)
    early["predecessors"] = {**early["predecessors"], b: []}
    with pytest.raises(ValueError, match="must come first"):
        specs._validate_recorded_plan(early)

    opened["I-7-3"] = {**direction(a, b, n=3), "affected_features": [a, b]}
    opened["I-7-4"] = {**direction(a, b, n=4), "affected_features": [a, b]}
    both = plan([assignment(fid, directions=[f"I-7-{n}" for n in (1, 2, 3, 4)]) for fid in (a, b)])
    both["same_cause"] = [{"directions": ["I-7-1", "I-7-2"], "feature": a}, {"directions": ["I-7-3", "I-7-4"], "feature": b}]
    assert same_cause_errors(both) == ["same_cause: features must not wait for each other's rule; name one writer for these groups"]
    recorded = {**checked, "same_cause": [{"directions": ["I-7-1", "I-99-1"], "feature": c}], "order": [a, c, b],
                "predecessors": {}, "references": {}}
    with pytest.raises(ValueError, match="group only directions assigned in this round"):
        specs._validate_recorded_plan(recorded)


def test_final_reviews_build_on_each_other_and_keep_one_list_of_notes():
    def low(text, requirement="none", severity="low"):
        return {"feature": "alpha", "level": "detail", "severity": severity, "requirement": requirement, "text": text}

    def final(cycle, *, base="c", nodes=(), findings=(), items=(), directions=(), carried=None):
        return {"cycle": cycle, "final": {"base_commit": base, "changed_nodes": list(nodes), "findings": list(findings),
                "items": [{"id": id, "status": state, "evidence": [], "note": ""} for id, state in items],
                "directions": list(directions), **({"carried": carried} if carried else {})}}

    first = final(1, base="", findings=[low("REQ-1의 말"), low("AC-2-3 링크"), low("이름 없는 메모"), low("막는 지적", severity="medium")],
                  items=[("page:a", "met"), ("page:b", "missing")], directions=[{**direction("alpha"), "resolves": [4]}])
    skipped = {"cycle": 2}
    second = final(3, nodes=["REQ-2", "REQ-30"], findings=[low("새 메모", "REQ-2"), low("REQ-1의 말")],
                   items=[("page:b", "met"), ("page:a", "met")], carried={"page:a": 1})
    assert final_baseline([skipped]) == (None, {})
    record, taken = final_baseline([first, skipped])
    assert record is first and [(row["id"], row["cycle"]) for row in taken["prior_items"]] == [("page:a", 1)]
    assert taken["recheck"] == ["feature:alpha", "spec/기능/1-alpha/1-alpha.md"]  # the direction covers the blocking finding
    undirected = final(5, findings=[low("REQ-10의 빈틈", severity="medium")])
    assert final_baseline([undirected])[1]["recheck"] == ["REQ-10", "feature:alpha"]
    elsewhere = final(5, findings=[low("REQ-20의 빈틈", severity="medium")], directions=[direction("alpha")])
    assert final_baseline([elsewhere])[1]["recheck"] == ["REQ-20", "feature:alpha", "spec/기능/1-alpha/1-alpha.md"]
    assert final_baseline([final(5, findings=[low("어디인지 모르는 빈틈", severity="medium")])]) == (None, {})
    assert {row["id"]: row["cycle"] for row in final_baseline([first, second])[1]["prior_items"]} == {"page:a": 1, "page:b": 3}
    assert [(row["cycle"], row["text"]) for row in open_notes([second, first, skipped])] == [
        (1, "REQ-1의 말"), (1, "이름 없는 메모"), (3, "새 메모")]
    same_words = [final(1, base="", findings=[low("이름을 맞춥니다", "REQ-1")]), final(2, findings=[low("이름을 맞춥니다", "REQ-10")])]
    assert [row["requirement"] for row in open_notes([*same_words, final(3, nodes=["REQ-1"])])] == ["REQ-10"]
    assert open_notes([final(1, base="", findings=[low("용어.md의 말")]), final(2, nodes=["용어.md"])]) == []
    assert [row["text"] for row in open_notes([first, final(4, base="", findings=[low("전체를 다시 읽은 메모")])])] == ["전체를 다시 읽은 메모"]


def test_low_notes_open_no_work_but_travel_with_it():
    def note(fid, severity):
        return {"feature": fid, "level": "detail", "severity": severity, "requirement": "none", "text": f"{fid} {severity}"}

    d = direction("bravo", authority="bravo")
    found = [note("alpha", "low"), note("bravo", "low"), note("charlie", "low"), note("charlie", "medium")]
    opened = {d["id"]: {**d, "affected_features": ["bravo"]}}
    rework = set_aside_notes(open_rework_items([], [], ["alpha", "bravo", "charlie"], found, opened=opened))
    assert rework["own_items"] == {"bravo": [found[1]], "charlie": found[2:]} and rework["notes"] == {"alpha": [found[0]]}
    # A direction that is not dispatched leaves only the note, which the Manager need not assign or defer.
    rework = set_aside_notes({**open_rework_items([], [], ["bravo"], found, opened=opened), "directions": {}})
    assert rework["own_items"] == {} and validate_plan(plan(), rework, ["bravo"]) == []
    # A note that an earlier final review left open joins the work of its feature once.
    standing = [{**found[1], "cycle": 3}, {**note("bravo", "low"), "text": "남은 메모", "cycle": 3},
                {**note("bravo", "low"), "text": "남은 메모", "requirement": "REQ-9", "cycle": 3}]
    rework = set_aside_notes(open_rework_items([], [], ["bravo"], found, opened=opened), standing)
    assert [item["text"] for item in rework["own_items"]["bravo"]] == ["bravo low", "남은 메모", "남은 메모"]
