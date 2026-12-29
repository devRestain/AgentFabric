from dataclasses import replace

import pytest

from productforge import gate, integrated_review, spec_scope
from productforge.integration_plan import cycle_inbox, pending_inbox, rejected_inbox
from productforge.spec_feature_graph import IntegratedReviewActivityInput
from productforge.spec_references import pin_contract_references
from stub_spec_review import final_pass, review_data
from test_spec_references import config, repository  # noqa: F401 -- pytest fixture
from test_spec_v2_workflows import commit, git, project, put


def test_met_unlinked_slice_feature_requires_a_pinned_target_passage():
    target = {"page:저장": {"table": "기능", "feature": ""}}
    documents = {"contracts/capabilities.md"}
    files = {"contracts/capabilities.md": "# 제품\n\n## 빈 제목\n\n## 저장\n\n메모를 저장합니다.\n".encode(),
             "spec/choices.md": "# 다른 문서\n\n## 저장\n\n저장 위치를 정합니다.\n".encode()}
    graph = integrated_review.spec_graph.build({})
    row = {"id": "page:저장", "status": "met", "evidence": []}
    for cite in ("spec/choices.md:5", "contracts/capabilities.md#저장", "contracts/capabilities.md:3",
                 "contracts/capabilities.md:4", "contracts/capabilities.md:8"):
        with pytest.raises(ValueError, match="pinned target document"):
            integrated_review._validate_items({"items": [{**row, "evidence": [cite]}], "findings": []},
                                              target, graph, files, target_documents=documents)
    row["evidence"] = ["contracts/capabilities.md:7"]
    integrated_review._validate_items({"items": [row], "findings": []}, target, graph, files, target_documents=documents)


@pytest.mark.asyncio
async def test_final_packets_use_only_fresh_staged_evidence_and_join_by_feature(repository, monkeypatch):
    root = repository
    checkout = project(root.parent, ["alpha", "bravo", "charlie"])
    put(checkout, "demo/spec/external.md", "# 외부 규칙\n\n| ID | 위치 | 규칙 | 적용 |\n|---|---|---|---|\n"
        "| X-1 | core-rules/rule | 외부 기준 | [첫 기능](features/alpha/requirements.md#req-100) |\n")
    put(checkout, "demo/spec/features/bravo/facts.md", "# 사실\n\n### F-1\n**예전 동작.** 예전 동작을 쓴다.\n")
    put(checkout, "demo/decisions/ADR-1.md", "---\nstatus: accepted\n---\n# 선택\n\n이전 값\n")
    put(checkout, "demo/cycles/C-1.md", "EARLIER-VERDICT-SENTINEL\n")
    base = commit(checkout, "demo")
    put(root, "rules.json", '{"rule":"before"}')
    put(root, "policy.md", "# 정책\n\n## 적용 기준\n\n승인된 대상으로 제한합니다.\n")
    config(root, [{"id": "core-rules", "path": "rules.json"}, {"id": "policy", "path": "policy.md"}])
    base_pin = pin_contract_references(root, "demo")
    put(root, "rules.json", '{"rule":"after"}')
    commit(root, "rules.json")
    pin = pin_contract_references(root, "demo")
    for fid in ("alpha", "bravo"):
        path = checkout / f"demo/spec/features/{fid}/requirements.md"
        path.write_text(path.read_text().replace("정상입니다.", "빠짐없이 처리합니다."))
    (checkout / "demo/spec/features/bravo/facts.md").unlink()
    path = checkout / "demo/spec/Outline.md"
    path.write_text(path.read_text().replace("[alpha](features/alpha/index.md)", "[**alpha**](features/alpha/index.md)"))
    put(checkout, "demo/decisions/ADR-1.md", "---\nstatus: accepted\n---\n# 선택\n\n현재 값\n")
    head = commit(checkout, "demo")
    put(root, "config/spec-review.json", '{"packet_max_chars": 1}')
    monkeypatch.setattr(integrated_review, "operation_root", lambda: root)
    views = []

    async def pane(*, node, prompt, cwd, expected_digest, **kwargs):
        data = review_data(prompt)
        staged = {str(path.relative_to(cwd)): path.read_text() for path in cwd.rglob("*") if path.is_file()}
        views.append((data, staged))
        assert node.startswith("final_review")
        assert "pf-spec-macro-review" in prompt and "pf-spec-graph" in prompt
        assert data["decided"] == {"I-1-1": "기록된 선택"}
        assert "directions/D-2.md" in staged and "decisions/ADR-1.md" in staged and "brief.md" in staged
        assert "outline.md" in staged and "nodes.tsv" in staged
        listed = {line.split("\t")[0] for line in staged["nodes.tsv"].splitlines()}
        assert data["nodes"].keys() <= listed < {line.split("\t")[0] for line in staged["all-nodes.tsv"].splitlines()}
        assert kwargs["run_dir"].name == "final-isolated.final" and cwd.is_relative_to(kwargs["run_dir"])
        assert "contracts/core-rules.json" in staged
        assert not {"feature_results", "earlier_findings", "open_directions", "assessment_context"} & data.keys()
        for sentinel in ("EARLIER-VERDICT-SENTINEL", "hidden earlier finding", "hidden direction"):
            assert sentinel not in prompt and not any(sentinel in text for text in staged.values())
        assert not any(path.startswith(("cycles/", "questions/")) for path in staged)
        result = final_pass(expected_digest, data=data, cwd=cwd)
        for item in result["items"]:
            if item["id"] == "page:alpha":
                item["evidence"] = ["contracts/policy.md#적용 기준"]
        return result

    monkeypatch.setattr(integrated_review, "run_interactive_node", pane)
    params = IntegratedReviewActivityInput("final-isolated", "demo", str(checkout), 2,
        gate.spec_digest(checkout / "demo"), head, final_review=True, base_commit=base,
        base_contract_commit=base_pin["commit"], contract_references=pin, decided={"I-1-1": "기록된 선택"},
        earlier_findings=[{"text": "hidden earlier finding"}], directions={"I-99-1": {"rule": "hidden direction"}},
        pins={"outline_approval": "D-2", "directions": {"D-2": git(checkout, "rev-parse", "HEAD:demo/directions/D-2.md")},
              "brief": git(checkout, "rev-parse", "HEAD:demo/brief.md"),
              "decisions": {"ADR-1": git(checkout, "rev-parse", "HEAD:demo/decisions/ADR-1.md")}})
    output = await integrated_review.run_integrated_review(params, root=root)
    assert output["base_commit"] == base and output["verdict"] == "pass"
    assert {"REQ-100", "REQ-200", "bravo/F-1", "X-1", "ADR-1", "page:alpha"} <= set(output["changed_nodes"])
    assert {row["id"] for row in output["items"]} == {"page:alpha", "page:bravo"}
    assert len(views) == 3 and len({staged["outline.md"] for _, staged in views}) == 1
    assert all("nodes/REQ-300.md" in staged and "REQ-300" not in data["nodes"] for data, staged in views)
    assert any("before/bravo-F-1.md" in staged for _, staged in views)
    assert any("before" in staged["before/X-1.md"] for _, staged in views if "before/X-1.md" in staged)
    full = await integrated_review.run_integrated_review(replace(params, cycle=3, full_read=True), root=root)
    assert full["base_commit"] == "" and "bravo/F-1" not in full["changed_nodes"]
    assert len(full["changed_nodes"]) > len(output["changed_nodes"])
    assert "page:charlie" in {row["id"] for row in full["items"]}


def test_final_items_require_current_evidence_and_a_finding_for_each_gap():
    from productforge import spec_graph

    files = {"Outline.md": b"# Overview\n"}
    graph = spec_graph.build(files)
    targets = {"page:x": {"table": "기능"}}
    item = {"id": "page:x", "status": "met", "evidence": ["REQ-900"], "note": "확인했습니다."}
    packet = {"items": [item], "findings": []}
    with pytest.raises(ValueError, match="must cite a current REQ ID"):
        integrated_review._validate_items(packet, targets, graph, {"spec/Outline.md": files["Outline.md"]})
    item.update(status="missing", evidence=[])
    with pytest.raises(ValueError, match="needs a high or medium finding"):
        integrated_review._validate_items(packet, targets, graph, {})
    packet["findings"] = [{"requirement": "page:x", "severity": "medium"}]
    integrated_review._validate_items(packet, targets, graph, {})


def test_packet_join_remaps_findings_and_rulings():
    core = {"verdict": "fail", "digest": "same", "summary": "확인했습니다."}
    first = {**core, "findings": [{"text": "a"}], "directions": [{"rule": "first", "resolves": [1]}]}
    second = {**core, "findings": [{"text": "a"}, {"text": "b"}], "directions": [{"rule": "second", "resolves": [2]}],
              "inbox_rulings": [{"id": "C2-inbox-1", "direction": 1, "reason": ""}]}
    joined = integrated_review._join_packets([first, second])
    assert joined["findings"] == [{"text": "a"}, {"text": "b"}]
    assert joined["directions"][1]["resolves"] == [2] and joined["inbox_rulings"][0]["direction"] == 2


def test_invalid_inbox_stays_pending_and_rejection_goes_to_feature():
    outputs = {"alpha": {"questions": [{"text": "어느 방식인가요?"}], "outline_proposals": []}}
    inbox = cycle_inbox(1, [], outputs)
    pending = pending_inbox([{"cycle": 1, "inbox": inbox}])
    assert cycle_inbox(2, pending, outputs) == inbox
    ruled = {"cycle": 2, "inbox": pending, "inbox_rulings": [
        {"id": inbox[0]["id"], "direction": "", "reason": "승인한 방식을 사용합니다."}]}
    assert not pending_inbox([{"cycle": 1, "inbox": inbox}, ruled])
    [item] = rejected_inbox(ruled)
    assert item["feature"] == "alpha" and "승인한 방식을 사용합니다." in item["text"]


def test_first_failed_final_waives_only_charge_not_adjust_attempt_and_slice_key():
    def failed(cycle, approval):
        return {"cycle": cycle, "outline_approval": approval, "decision": "stop", "final": {"verdict": "fail"},
                "inputs": {"adjustments": ["D-10"], "slice": {"slice_id": "D-1"}}}

    first, second = failed(1, "D-2"), failed(2, "D-4")
    assert spec_scope.first_failed_finals([first, second]) == {"D-1": 1}
    assert spec_scope.cycle_budget_history([first], outline_approval="D-2", adjustments=["D-10"], slice_id="D-1") == (0, [])
    assert spec_scope.cycle_budget_history([first, second], outline_approval="D-4", adjustments=[], slice_id="D-1") == (1, [])


def test_final_judges_page_items_whose_details_use_a_changed_fact():
    from productforge import spec_graph

    page = "# P\n\n## 기능\n\n자세한 내용: [a](features/alpha/index.md)\n".encode()
    base = {"Outline.md": page, "contracts/index.md": "# c\n\n### F-1\n**한도.** 열 번까지다.\n".encode(),
            "features/alpha/index.md": b"# a\n",
            "features/alpha/requirements.md": "# r\n\n## REQ-1: 하나\n\n근거: a\n\n- AC-1-1: [규칙](details/x.md#규칙)대로 한다.\n".encode(),
            "features/alpha/details/x.md": "# d\n\n## 규칙\n\n[한도](../../../contracts/index.md#f-1)까지 받는다.\n".encode()}
    head = {**base, "contracts/index.md": base["contracts/index.md"].replace("열 번".encode(), "백 번".encode())}
    old, new = spec_graph.build(base), spec_graph.build(head)
    changed = spec_graph.changed(old, new)
    assert changed.keys() == {"shared/F-1"}
    assert integrated_review._page_targets(old, new, changed.keys(), head).keys() == {"page:alpha"}


def test_technical_stop_charges_neither_the_allowance_nor_the_free_failure():
    stopped = {"cycle": 1, "outline_approval": "D-2", "decision": "stop", "stop_reason": "error", "inputs": {"adjustments": []}}
    assert spec_scope.first_failed_finals([stopped]) == {}
    assert spec_scope.cycle_budget_history([stopped], outline_approval="D-2", adjustments=[]) == (0, [])
