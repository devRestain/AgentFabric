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


def test_carry_crosses_approval_but_passes_progress_and_budget_do_not():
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
        "prior_passed_features": [], "prior_pass_records": {}, "has_prev_cycle": False,
        "carry_source": "C-2", "carried_from": "C-2",
        "carried_findings": [{**feature_finding, "feature": "save-note", "level": "detail"}, detail, global_detail],
        "excluded_findings": 3, "detail_done_before": True, "prev_open_findings": 0,
        "cycles_in_budget": 1, "carry_source_questions": ["Q-5", "Q-6"],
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
        "prior_passed_features": ["search"],
        "prior_pass_records": {"search": {"cycle": 1, "basis": BASIS, "verified_commit": "b" * 40,
                                          "final_commit": "c" * 40}},
        "has_prev_cycle": True, "carry_source": "C-1", "carried_from": "C-1",
        "carried_findings": [integrated_finding("export")], "excluded_findings": 0,
        "detail_done_before": True, "prev_open_findings": 1, "cycles_in_budget": 3,
        "carry_source_questions": [],
    }
    only_halted = spec_scope.summarize_prior_cycles(FEATURES, [halted], outline_approval="D-1", current_cycle=3)
    assert only_halted["detail_done_before"] is False
    assert only_halted["carry_source"] == ""


def test_skipped_detail_can_be_a_carry_source_but_does_not_count_as_completed_detail():
    cycle = cycle_record(1, digest=DIGEST, results={"search": "pass"})
    cycle["detail"].update(skipped=True, scope=[], changed_features=[])
    summary = spec_scope.summarize_prior_cycles(FEATURES, [cycle], outline_approval="D-1", current_cycle=2)
    assert not summary["detail_done_before"]
    assert summary["carry_source"] == "C-1"
    assert summary["prior_pass_records"] == {
        "search": {"cycle": 1, "basis": "", "final_commit": "", "verified_commit": ""},
    }


def test_budget_reset_preserves_progress_baseline_and_prior_pass_replay():
    first = cycle_record(1, digest=DIGEST, decision="converged", results={"save-note": "pass"})
    second = cycle_record(2, digest=DIGEST, results={"search": "pass"})
    second["inputs"]["adjustments"] = ["D-2"]
    second["integrated"]["findings"] = [integrated_finding("search", level="outline")]
    history = [first, second]
    summary = spec_scope.summarize_prior_cycles(FEATURES, history, outline_approval="D-1", current_cycle=3)
    assert summary["cycles_in_budget"] == 2
    assert summary["prev_open_findings"] == 1
    assert summary["prior_passed_features"] == ["search", "save-note"]
    assert summary["excluded_findings"] == 1
    adjusted = spec_scope.summarize_prior_cycles(FEATURES, history, outline_approval="D-1", current_cycle=3,
                                                 current_adjustments=("D-3",))
    assert adjusted == {**summary, "cycles_in_budget": 1}
    after_convergence = spec_scope.summarize_prior_cycles(FEATURES, [first], outline_approval="D-1", current_cycle=2)
    assert after_convergence["cycles_in_budget"] == 1 and not after_convergence["has_prev_cycle"]
    assert after_convergence["carry_source"] == "C-1"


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

    bands = {f["id"]: f["band"] for f in specs.parse_index(project)["features"]}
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
        "all_features": FEATURES, "requested": [], "detail_done_before": True,
        "carried_findings": [], "answered_map": {}, "ac_gap_features": [], "has_adjustments": False, **changes,
    })


def test_detail_scope():
    assert detail_scope(detail_done_before=False)[0] == FEATURES
    assert detail_scope(detail_done_before=False, requested=["export", "search"])[0] == ["search", "export"]
    assert detail_scope() == ([], {})
    assert detail_scope(carried_findings=[integrated_finding("search")]) == (["search"], {"search": ["이전 지적 반영"]})
    assert detail_scope(ac_gap_features=["save-note"]) == (["save-note"], {"save-note": ["AC/Verify 보완"]})
    assert detail_scope(has_adjustments=True, requested=["export", "save-note"])[0] == ["save-note", "export"]
    assert detail_scope(carried_findings=[integrated_finding("search")], answered_map={"search": ["ADR-3 반영"]},
                        ac_gap_features=["search"]) == (["search"], {"search": ["이전 지적 반영", "ADR-3 반영", "AC/Verify 보완"]})


BASIS_INPUT = {"feature_text": "기능\r\n", "contracts_text": "공유 계약\n", "ontology_text": "개념\n",
               "decisions": {"ADR-2": "blob-2", "ADR-1": "blob-1"},
               "source_commit": BASE, "evidence": ["src/a.py", "src/b.py"]}


def test_basis_is_stable_across_adr_mapping_order():
    digest = spec_scope.basis_digest(**BASIS_INPUT)
    assert digest.startswith("sha256:") and len(digest) == 71
    assert digest == spec_scope.basis_digest(**{**BASIS_INPUT, "decisions": {"ADR-1": "blob-1", "ADR-2": "blob-2"}})


@pytest.mark.parametrize(("key", "value"), [
    ("feature_text", "기능\n"), ("contracts_text", "고친 계약\n"), ("ontology_text", "새 개념\n"),
    ("decisions", {"ADR-2": "blob-2", "ADR-1": "new-blob"}),
    ("decisions", {"ADR-3": "blob-2", "ADR-1": "blob-1"}),
    ("source_commit", "b" * 40), ("evidence", ["src/a.py"]),
    ("evidence", ["src/a.py", "src/b.py", "src/c.py"]), ("evidence", ["src/a.py", "src/c.py"]),
])
def test_basis_changes_with_each_input(key, value):
    assert spec_scope.basis_digest(**BASIS_INPUT) != spec_scope.basis_digest(**{**BASIS_INPUT, key: value})


def test_evidence_set_digest_ignores_order_and_duplicates_but_not_legacy_hash():
    reordered = {**BASIS_INPUT, "evidence": ["src/b.py", "src/a.py", "src/a.py"]}
    assert spec_scope.basis_digest(**BASIS_INPUT) == spec_scope.basis_digest(**reordered)
    assert spec_scope.basis_digest(**BASIS_INPUT) != spec_scope.basis_digest(**BASIS_INPUT, legacy_ordered=True)
    assert spec_scope.basis_digest(**BASIS_INPUT, legacy_ordered=True) != spec_scope.basis_digest(**reordered, legacy_ordered=True)


def match(record, **overrides):
    return spec_scope.pass_is_valid(record, **{
        "feature_text": BASIS_INPUT["feature_text"],
        "current_shared": (BASIS_INPUT["contracts_text"], BASIS_INPUT["ontology_text"]),
        "decisions": BASIS_INPUT["decisions"], "source_commit": BASIS_INPUT["source_commit"],
        "evidence": BASIS_INPUT["evidence"], **overrides,
    })


def test_existing_ordered_hash_needs_proof_to_ignore_order():
    record = {"basis": spec_scope.basis_digest(**BASIS_INPUT, legacy_ordered=True)}
    old_order = BASIS_INPUT["evidence"]
    reverse = list(reversed(old_order))
    assert match(record)  # Exact ordered hashes are still valid without an archive.
    assert not match(record, evidence=reverse)
    assert not match(record, evidence=reverse, prior_evidence=[*old_order, "src/extra.py"])
    assert match(record, evidence=reverse, prior_evidence=old_order)
    assert not match(record, evidence=["src/a.py"], prior_evidence=old_order)
    assert not match(record, evidence=reverse, prior_evidence=old_order, source_commit="b" * 40)
    assert not match(record, evidence=reverse, prior_evidence=old_order, feature_text="edited")
    assert not match(record, evidence=reverse, prior_evidence=old_order, decisions={})
    changed_shared = {"current_shared": ("new", "new"), "prior_shared": (BASIS_INPUT["contracts_text"], BASIS_INPUT["ontology_text"])}
    assert not match(record, evidence=reverse, prior_evidence=old_order, **changed_shared)
    assert match(record, evidence=reverse, prior_evidence=old_order, allow_shared_change=True, **changed_shared)


def test_pass_without_basis_is_only_valid_for_unpinned_full_cycles_with_shared_text_proof():
    shared = (BASIS_INPUT["contracts_text"], BASIS_INPUT["ontology_text"])
    assert match({}, source_commit="", prior_shared=shared)
    assert not match({}, prior_shared=shared)
    assert not match({}, source_commit="", prior_shared=shared, allow_shared_change=True)
    assert not match({}, source_commit="", prior_shared=("changed", "changed"))
    assert not match({}, source_commit="")


def test_verify_scope_is_not_limited_by_detail_or_the_requested_subset():
    all_features = [*FEATURES, "sync", "import"]
    args = dict(all_features=all_features, requested=["sync"], detail_scope=["export"],
                changed_features=["save-note", "removed"], carried_findings=[integrated_finding("search")],
                valid_passed=["search", "save-note", "export"])
    assert spec_scope.compute_verify_scope(**args) == [*FEATURES, "sync"]
    assert spec_scope.compute_verify_scope(**{
        **args, "requested": [], "detail_scope": [], "changed_features": [], "carried_findings": [],
    }) == ["sync", "import"]


def test_feature_basis_text_preserves_legacy_split_and_frames_layered() -> None:
    assert spec_scope.feature_basis_text("legacy", [("features/search.md", b"a\r\nb\n")]) == "a\r\nb\n"
    assert spec_scope.feature_basis_text("split", [("features/search.md", b"a\r\nb\n")]) == "a\r\nb\n"
    with pytest.raises(ValueError):
        spec_scope.feature_basis_text("legacy", [])
    with pytest.raises(ValueError):
        spec_scope.feature_basis_text("split", [("a.md", b"1"), ("b.md", b"2")])
    with pytest.raises(ValueError):
        spec_scope.feature_basis_text("unknown", [("a.md", b"1")])

    f_a = ("features/search/index.md", b"# \xea\xb2\x80\xec\x83\x89\n")
    f_b = ("features/search/requirements.md", b"## REQ-100: \xec\xa1\xb0\xed\x9a\x8c\n")
    f_c = ("features/search/details/limits.md", b"# \xed\x95\x9c\xeb\x8f\x84\n10\n")

    basis1 = spec_scope.feature_basis_text("layered", [f_c, f_a, f_b])
    basis2 = spec_scope.feature_basis_text("layered", [f_a, f_b, f_c])
    assert basis1 == basis2
    assert basis1 == (
        'layered-feature-v1\n'
        '[["features/search/details/limits.md","# 한도\\n10\\n"],'
        '["features/search/index.md","# 검색\\n"],'
        '["features/search/requirements.md","## REQ-100: 조회\\n"]]'
    )
    # Adding, removing, renaming, or editing a detail file changes the basis text.
    assert basis1 != spec_scope.feature_basis_text("layered", [f_a, f_b])
    assert basis1 != spec_scope.feature_basis_text(
        "layered", [f_a, f_b, ("features/search/details/limits.md", b"# \xed\x95\x9c\xeb\x8f\x84\n20\n")]
    )
    assert basis1 != spec_scope.feature_basis_text(
        "layered", [f_a, f_b, ("features/search/details/other.md", f_c[1])]
    )


def test_contracts_basis_text_preserves_legacy_split_and_frames_layered() -> None:
    shared = "- **규칙**: 항상 소문자.\n"
    extra = [("contracts/identifiers.md", b"# \xec\x8b\x9d\xeb\xb3\x84\xec\x9e\x90\n")]
    assert spec_scope.contracts_basis_text("legacy", shared, extra) == shared
    assert spec_scope.contracts_basis_text("split", shared, extra) == shared
    with pytest.raises(ValueError):
        spec_scope.contracts_basis_text("unknown", shared, extra)

    c1 = ("contracts/b.md", b"B\n")
    c2 = ("contracts/a.md", b"A\n")
    idx = ("contracts/index.md", b"# \xea\xb3\xb5\xec\x9c\xa0 \xea\xb3\x84\xec\x95\xbd\n")

    cb1 = spec_scope.contracts_basis_text("layered", shared, [c1, c2, idx])
    cb2 = spec_scope.contracts_basis_text("layered", shared, [c2, c1])
    assert cb1 == cb2
    assert cb1 == (
        'layered-contracts-v1\n'
        '["- **규칙**: 항상 소문자.\\n",[["contracts/a.md","A\\n"],["contracts/b.md","B\\n"]]]'
    )
    assert cb1 != spec_scope.contracts_basis_text("layered", shared, [c2])
    assert cb1 != spec_scope.contracts_basis_text("layered", shared + "추가\n", [c1, c2])
    empty_details = spec_scope.contracts_basis_text("layered", shared, [])
    assert empty_details != shared
    assert empty_details == 'layered-contracts-v1\n["- **규칙**: 항상 소문자.\\n",[]]'


def test_layered_basis_texts_drive_basis_digest_and_pass_is_valid(tmp_path) -> None:
    from test_specs_layered import make_layered

    project = make_layered(tmp_path)
    feat_files = specs.feature_files(project, "search")
    shared = specs.shared_contracts(project)["text"]
    contract_files = [
        (p.relative_to(project / "spec").as_posix(), p.read_bytes())
        for p in sorted((project / "spec" / "contracts").glob("*.md"))
        if p.name != "index.md"
    ]
    ontology_text = (project / "spec" / "ontology.md").read_text(encoding="utf-8")
    ft = spec_scope.feature_basis_text("layered", feat_files)
    ct = spec_scope.contracts_basis_text("layered", shared, contract_files)
    digest = spec_scope.basis_digest(
        feature_text=ft,
        contracts_text=ct,
        ontology_text=ontology_text,
        decisions={"ADR-1": "blob"},
        source_commit="a" * 40,
        evidence=["src/a.py"],
    )
    assert spec_scope.pass_is_valid(
        {"basis": digest},
        feature_text=ft,
        current_shared=(ct, ontology_text),
        decisions={"ADR-1": "blob"},
        source_commit="a" * 40,
        evidence=["src/a.py"],
    )

    # Editing a feature details file invalidates pass_is_valid.
    (project / "spec" / "features" / "search" / "details" / "limits.md").write_text(
        "# 한도\n\n변경됨\n", encoding="utf-8"
    )
    ft_changed = spec_scope.feature_basis_text("layered", specs.feature_files(project, "search"))
    assert not spec_scope.pass_is_valid(
        {"basis": digest},
        feature_text=ft_changed,
        current_shared=(ct, ontology_text),
        decisions={"ADR-1": "blob"},
        source_commit="a" * 40,
        evidence=["src/a.py"],
    )

    # Editing a contracts detail file invalidates pass_is_valid.
    (project / "spec" / "contracts" / "identifiers.md").write_text("# 식별자\n\n변경됨\n", encoding="utf-8")
    ct_changed = spec_scope.contracts_basis_text(
        "layered",
        shared,
        [
            (p.relative_to(project / "spec").as_posix(), p.read_bytes())
            for p in sorted((project / "spec" / "contracts").glob("*.md"))
            if p.name != "index.md"
        ],
    )
    assert not spec_scope.pass_is_valid(
        {"basis": digest},
        feature_text=ft,
        current_shared=(ct_changed, ontology_text),
        decisions={"ADR-1": "blob"},
        source_commit="a" * 40,
        evidence=["src/a.py"],
    )
