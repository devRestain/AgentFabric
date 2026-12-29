"""Cycle scope rules without Git, Temporal or providers."""

import pytest

from productforge import spec_scope, specs
from test_specs import BASE, cycle_record, decision, make_project, question, replace

FEATURES = ["search", "save-note", "export"]
DIGEST = "sha256:" + "d" * 64
BASIS = "sha256:" + "a" * 64


def integrated_finding(feature, *, level="detail"):
    return {"level": level, "feature": feature, "severity": "medium", "requirement": "REQ-200",
            "text": "공통 규칙과 맞지 않습니다."}


def test_carry_and_passes_cross_approval_because_reuse_follows_basis():
    first = cycle_record(1, approval="D-4", digest=DIGEST)
    second = cycle_record(2, approval="D-6", digest=DIGEST,
                          results={"search": "pass", "save-note": "needs_human", "deleted": "needs_human"})
    feature_finding = second["features"]["save-note"]["findings"][0]
    feature_finding["evidence"] = ["src/save.py:10"]
    detail = integrated_finding("export")
    global_detail = integrated_finding("")
    second["integrated"]["findings"] = [detail, integrated_finding("search", level="outline"),
                                        integrated_finding("old-export"), global_detail]
    second["questions"] = ["Q-5", "Q-6"]
    assert spec_scope.summarize_prior_cycles(FEATURES, [second, first], outline_approval="D-9", current_cycle=3) == {
        "prior_pass_records": {"search": {"cycle": 2, "basis": "", "final_commit": "", "verified_commit": ""}},
        "carried_from": "C-2",
        "carried_findings": [{**feature_finding, "feature": "save-note", "level": "detail"}, detail, global_detail],
        "excluded_findings": 3, "detail_done_before": True, "carry_source_questions": ["Q-5", "Q-6"],
    }


def test_halted_detail_not_carried_but_still_invalidates_pass_and_costs_budget():
    first = cycle_record(1, digest=DIGEST, results={"search": "pass", "export": "pass", "save-note": "pass"})
    first["integrated"]["findings"] = [integrated_finding("export")]
    first["features"]["search"].update(basis=BASIS, verified_commit="b" * 40)
    first["final_commit"] = "c" * 40
    halted = cycle_record(2, decision="stop", stop_reason="question", results={})
    halted["detail"]["changed_features"] = ["save-note"]
    halted["questions"] = ["Q-3"]
    not_prior = cycle_record(3, digest=DIGEST)
    summary = spec_scope.summarize_prior_cycles(FEATURES, [halted, first, not_prior],
                                                outline_approval="D-1", current_cycle=3)
    assert summary == {
        "prior_pass_records": {"search": {"cycle": 1, "basis": BASIS, "verified_commit": "b" * 40,
                                          "final_commit": "c" * 40}},
        "carried_from": "C-1", "carried_findings": [integrated_finding("export")], "excluded_findings": 0,
        "detail_done_before": True, "carry_source_questions": [],
    }
    only_halted = spec_scope.summarize_prior_cycles(FEATURES, [halted], outline_approval="D-1", current_cycle=3)
    assert only_halted["detail_done_before"] is False
    assert only_halted["carried_from"] == ""
    assert spec_scope.cycle_budget_history([halted, first], outline_approval="D-1", adjustments=[]) == (2, [])


def test_skipped_detail_can_be_a_carry_source_but_does_not_count_as_completed_detail():
    cycle = cycle_record(1, digest=DIGEST, results={"search": "pass"})
    cycle["detail"].update(skipped=True, scope=[], changed_features=[])
    summary = spec_scope.summarize_prior_cycles(FEATURES, [cycle], outline_approval="D-1", current_cycle=2)
    assert not summary["detail_done_before"]
    assert summary["carried_from"] == "C-1"
    assert summary["prior_pass_records"] == {
        "search": {"cycle": 1, "basis": "", "final_commit": "", "verified_commit": ""},
    }


def test_budget_resets_at_convergence_or_first_attempt_of_new_adjustment():
    first = cycle_record(1, decision="converged")
    second = cycle_record(2)
    third = cycle_record(3)
    second["inputs"]["adjustments"] = ["D-2"]
    third["inputs"]["adjustments"] = ["D-3"]
    history = [third, first, second]
    budget = spec_scope.cycle_budget_history
    assert budget([first], outline_approval="D-1", adjustments=[]) == (0, [])
    assert budget(history, outline_approval="D-1", adjustments=["D-2"]) == (1, [])
    assert budget(history, outline_approval="D-1", adjustments=["D-2", "D-4"]) == (0, ["D-4"])
    assert budget(history, outline_approval="D-5", adjustments=["D-2"]) == (0, ["D-2"])


def test_answered_questions_and_accepted_adrs_are_mapped_or_recorded_only(tmp_path):
    project = make_project(tmp_path)
    question(project, 1, status="answered", answer="로컬")
    question(project, 2)
    decision(project, 3, "../questions/Q-2.md")
    replace(project, "questions/Q-2.md", "REQ-100", "REQ-299")
    for number, requirement in ((3, "none"), (4, "REQ-300")):
        question(project, number, status="answered", answer="로컬")
        replace(project, f"questions/Q-{number}.md", "REQ-100", requirement)
    question(project, 5)
    decision(project, 4, "../questions/Q-5.md")
    replace(project, "decisions/ADR-4.md", "accepted", "proposed")
    question(project, 6, status="answered", answer="다른 사이클 답변")

    bands = {f.id: list(f.band) for f in specs.parse_index(project).features}
    reasons, records = spec_scope.map_answered_questions(["Q-1", "Q-2", "Q-3", "Q-4", "Q-5"],
                                                          specs.parse_questions(project),
                                                          specs.parse_decisions(project), bands)
    assert reasons == {"search": ["Q-1 답변 반영"], "save-note": ["ADR-3 반영"]}
    assert records == [
        {"question": "Q-1", "requirement": "REQ-100", "feature": "search", "adr": ""},
        {"question": "Q-2", "requirement": "REQ-299", "feature": "save-note", "adr": "ADR-3"},
        {"question": "Q-3", "requirement": "none", "feature": "", "adr": ""},
        {"question": "Q-4", "requirement": "REQ-300", "feature": "", "adr": ""},
    ]
    assert detail_scope(answered_map=reasons) == (["search", "save-note"], reasons)


def detail_scope(**changes):
    return spec_scope.compute_detail_scope(**{
        "all_features": FEATURES, "detail_done_before": True,
        "carried_findings": [], "answered_map": {}, "ac_gap_features": [], "has_adjustments": False, **changes,
    })


def test_detail_scope():
    assert detail_scope(detail_done_before=False)[0] == FEATURES
    assert detail_scope() == ([], {})
    assert detail_scope(carried_findings=[integrated_finding("search")]) == (["search"], {"search": ["이전 지적 반영"]})
    assert detail_scope(ac_gap_features=["save-note"]) == (["save-note"], {"save-note": ["AC/Verify 보완"]})
    assert detail_scope(has_adjustments=True)[0] == FEATURES
    assert detail_scope(carried_findings=[integrated_finding("search")], answered_map={"search": ["ADR-3 반영"]},
                        ac_gap_features=["search"]) == (["search"], {"search": ["이전 지적 반영", "ADR-3 반영", "AC/Verify 보완"]})


BASIS_INPUT = {"feature_basis": "기능\r\n".encode(),
               "decisions": {"ADR-2": "blob-2", "ADR-1": "blob-1"},
               "source_commit": BASE, "evidence": ["src/a.py", "src/b.py"]}


def test_basis_is_stable_across_adr_mapping_order():
    digest = spec_scope.basis_digest(**BASIS_INPUT)
    assert digest.startswith("sha256:") and len(digest) == 71
    assert digest == spec_scope.basis_digest(**{**BASIS_INPUT, "decisions": {"ADR-1": "blob-1", "ADR-2": "blob-2"}})


@pytest.mark.parametrize(("key", "value"), [
    ("feature_basis", "기능\n".encode()),
    ("decisions", {"ADR-2": "blob-2", "ADR-1": "new-blob"}),
    ("decisions", {"ADR-3": "blob-2", "ADR-1": "blob-1"}),
    ("source_commit", "b" * 40), ("evidence", ["src/a.py"]),
    ("evidence", ["src/a.py", "src/b.py", "src/c.py"]), ("evidence", ["src/a.py", "src/c.py"]),
])
def test_basis_changes_with_each_input(key, value):
    assert spec_scope.basis_digest(**BASIS_INPUT) != spec_scope.basis_digest(**{**BASIS_INPUT, key: value})


def test_evidence_set_digest_ignores_order_and_duplicates():
    reordered = {**BASIS_INPUT, "evidence": ["src/b.py", "src/a.py", "src/a.py"]}
    assert spec_scope.basis_digest(**BASIS_INPUT) == spec_scope.basis_digest(**reordered)


def test_verify_scope_includes_changes_findings_and_every_missing_pass():
    all_features = [*FEATURES, "sync", "import"]
    args = dict(all_features=all_features, detail_scope=["export"],
                changed_features=["save-note", "removed"], carried_findings=[integrated_finding("search")],
                valid_passed=["search", "save-note", "export"])
    assert spec_scope.compute_verify_scope(**args) == all_features
    assert spec_scope.compute_verify_scope(**{
        **args, "detail_scope": [], "changed_features": [], "carried_findings": [],
    }) == ["sync", "import"]


def test_pass_digest_tracks_own_files_but_not_unlinked_other_feature_prose(tmp_path):
    from productforge import spec_graph

    project = make_project(tmp_path)
    def digest():
        graph = spec_graph.build(dict(specs._snapshot(project)))
        return spec_scope.basis_digest(**{**BASIS_INPUT, "feature_basis": spec_graph.feature_basis(graph, "search")})

    before = digest()
    # Unlinked change in another feature's REQ does not invalidate search's basis.
    save_req = project / "spec/features/2-메모-저장/REQ-200-저장.md"
    save_req.write_text(save_req.read_text(encoding="utf-8") + "\n추가 메모\n", encoding="utf-8")
    assert digest() == before
    rule = project / "spec/features/1-검색/기준/기준-1-01-한도.md"
    original = rule.read_bytes()
    rule.write_text(rule.read_text(encoding="utf-8") + "\n변경됨\n", encoding="utf-8")
    assert digest() != before
    rule.unlink()
    assert digest() != before
    rule.with_name("기준-1-03-다른-한도.md").write_bytes(original)
    assert digest() != before
    rule.with_name("기준-1-03-다른-한도.md").rename(rule)
    assert digest() == before
