from dataclasses import replace

import pytest
import record_tree as fixtures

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
             "spec/용어.md": "# 다른 문서\n\n## 저장\n\n저장 위치를 정합니다.\n".encode()}
    graph = integrated_review.spec_graph.build({})
    row = {"id": "page:저장", "status": "met", "evidence": []}
    for cite in ("spec/용어.md:5", "contracts/capabilities.md#저장", "contracts/capabilities.md:3",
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
    put(checkout, "demo/spec/외부-규칙.md",
        "---\ntags: [구조/계약]\n---\n# 외부 규칙\n\n| ID | 위치 | 규칙 | 적용 |\n|---|---|---|---|\n"
        "| X-1 | core-rules/rule | 외부 기준 | [첫 기능](기능/1-alpha/REQ-100-기본-요구.md) |\n")
    put(checkout, "demo/spec/기능/2-bravo/기준/기준-2-01-예전-동작.md",
        "---\ntags: [구조/기준]\n---\n# 기준-2-01: 예전 동작\n\n예전 동작을 쓴다.\n")
    fixtures.story(checkout / "demo", 1, title="선택", decision="이전 값", features=[1])
    put(checkout, "demo/cycles/C-1.md", "EARLIER-VERDICT-SENTINEL\n")
    base = commit(checkout, "demo")
    put(root, "rules.json", '{"rule":"before"}')
    put(root, "policy.md", "# 정책\n\n## 적용 기준\n\n승인된 대상으로 제한합니다.\n")
    config(root, [{"id": "core-rules", "path": "rules.json"}, {"id": "policy", "path": "policy.md"}])
    base_pin = pin_contract_references(root, "demo")
    put(root, "rules.json", '{"rule":"after"}')
    commit(root, "rules.json")
    pin = pin_contract_references(root, "demo")
    for idx, fid in ((1, "alpha"), (2, "bravo")):
        path = checkout / f"demo/spec/기능/{idx}-{fid}/REQ-{idx * 100}-기본-요구.md"
        path.write_text(path.read_text(encoding="utf-8").replace("정상입니다.", "빠짐없이 처리합니다."), encoding="utf-8")
    (checkout / "demo/spec/기능/2-bravo/기준/기준-2-01-예전-동작.md").unlink()
    path = checkout / "demo/spec/개요.md"
    path.write_text(
        path.read_text(encoding="utf-8").replace("alpha 일을 맡습니다.", "alpha 일을 빠르게 맡습니다."),
        encoding="utf-8",
    )
    fixtures.story(checkout / "demo", 1, title="선택", decision="현재 값", features=[1])
    # An applied story without a `결정` section is not pinned, but the specification names it as a source.
    fixtures.story(checkout / "demo", 2, title="맞춘 일", status="반영됨", tasks=["기능 2를 맞춥니다."], words=["맞춰 주세요."])
    fixtures.story(checkout / "demo", 3, title="인용하지 않은 일", status="반영됨", tasks=["맞춥니다."], words=["맞춰 주세요."])
    path = checkout / "demo/spec/기능/2-bravo/REQ-200-기본-요구.md"
    path.write_text(path.read_text(encoding="utf-8") + "\n맞춘 이유는 결정-002에 있습니다.\n", encoding="utf-8")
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
        assert {"결정/결정-001-선택.md", "결정/결정-002-맞춘-일.md"} <= staged.keys()
        assert not any("결정-003" in path for path in staged) and not any("결정-000" in path for path in staged)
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
    met = [{"id": f"page:{key}", "status": "met", "evidence": ["REQ-300"], "note": "전에 확인했습니다.", "cycle": n}
           for key, n in (("charlie", 1), ("전체 과정", 1), ("alpha", 1))]
    params = IntegratedReviewActivityInput("final-isolated", "demo", str(checkout), 2,
        gate.spec_digest(checkout / "demo"), head, final_review=True, base_commit=base,
        base_contract_commit=base_pin["commit"], contract_references=pin, decided={"I-1-1": "기록된 선택"},
        earlier_findings=[{"text": "hidden earlier finding"}], directions={"I-99-1": {"rule": "hidden direction"}},
        pins=fixtures.review_pins(checkout / "demo", commit=head), prior_items=met)
    output = await integrated_review.run_integrated_review(params, root=root)
    assert output["base_commit"] == base and output["verdict"] == "pass"
    assert {"REQ-100", "REQ-200", "기준-2-01", "X-1", "결정-001", "개요.md"} <= set(output["changed_nodes"])
    # An edited Outline leaves no earlier judgement standing.
    assert "carried" not in output and {"page:charlie", "page:alpha", "page:그 밖의 일"} <= {row["id"] for row in output["items"]}
    assert all(data["cited_stories"] == ["결정/결정-002-맞춘-일.md"] for data, _ in views)
    assert len(views) == 3 and len({staged["outline.md"] for _, staged in views}) == 1
    assert all("nodes/REQ-300.md" in staged and "REQ-300" not in data["nodes"] for data, staged in views)
    assert any("before/기준-2-01.md" in staged for _, staged in views)
    # An edited node comes once in full, with its edited lines instead of a second full copy.
    assert not any("before/REQ-200.md" in staged for _, staged in views)
    assert any("-" in staged["changes.diff"] and "빠짐없이 처리합니다." in staged["changes.diff"] and "+++ REQ-200" in staged["changes.diff"]
               for _, staged in views if "changed/REQ-200.md" in staged)
    full = await integrated_review.run_integrated_review(replace(params, cycle=3, full_read=True), root=root)
    assert full["base_commit"] == "" and "기준-2-01" not in full["changed_nodes"]
    assert len(full["changed_nodes"]) > len(output["changed_nodes"])
    assert "page:charlie" in {row["id"] for row in full["items"]} and "carried" not in full


@pytest.mark.asyncio
async def test_a_repeat_final_carries_only_judgements_whose_ground_is_unchanged(tmp_path, monkeypatch):
    checkout = project(tmp_path, ["alpha", "bravo", "charlie"])
    demo = checkout / "demo"
    req = {n: f"spec/기능/{n}-{fid}/REQ-{n}00-기본-요구.md" for n, fid in ((1, "alpha"), (2, "bravo"), (3, "charlie"))}
    fixtures.story(demo, 1, title="맞춘 일", status="반영됨", tasks=["허용합니다."], words=["맞춰 주세요."])
    path = demo / req[3]
    path.write_text(path.read_text() + "\n이유는 결정-001에 있습니다.\n")
    base = commit(checkout, "demo")
    path = demo / req[2]
    path.write_text(path.read_text().replace("정상입니다.", "빠짐없이 처리합니다."))
    head = commit(checkout, "demo")
    monkeypatch.setattr(integrated_review, "operation_root", lambda: tmp_path)
    put(tmp_path, "config/spec-review.json", '{"packet_max_chars": 100000}')
    seen = {}

    async def pane(*, prompt, cwd, expected_digest, **_):
        seen.update(review_data(prompt))
        return final_pass(expected_digest, data=seen, cwd=cwd)

    monkeypatch.setattr(integrated_review, "run_interactive_node", pane)
    evidence = {"alpha": "REQ-100", "bravo": "REQ-200", "charlie": "REQ-300", "전체 과정": "REQ-300", "그 밖의 일": "REQ-300"}

    async def run(cycle, commit_id=head, start=base, prior=evidence, **changes):
        params = IntegratedReviewActivityInput(
            f"repeat-{cycle}", "demo", str(checkout), cycle, gate.spec_digest(demo), commit_id, final_review=True, base_commit=start,
            pins=fixtures.review_pins(demo, commit=commit_id), prior_items=[
                {"id": f"page:{key}", "status": "met", "evidence": [cite], "note": "전에 확인했습니다.", "cycle": 1}
                for key, cite in prior.items()], **changes)
        return await integrated_review.run_integrated_review(params, root=tmp_path)

    output = await run(2)
    assert seen["nodes"] == {"REQ-200": "changed"} and {row["id"] for row in seen["items"]} == {"page:bravo"}
    assert output["carried"] == {f"page:{key}": 1 for key in evidence if key != "bravo"}
    assert {row["id"]: row["note"] for row in output["items"]}["page:charlie"] == "전에 확인했습니다."
    assert all(row.keys() == {"id", "status", "evidence", "note"} for row in output["items"])

    # Evidence in an edited or missing requirement, or no earlier judgement at all, is judged again.
    output = await run(3, prior={**{key: evidence[key] for key in ("charlie", "전체 과정")}, "alpha": "REQ-200", "그 밖의 일": "REQ-999"})
    assert {row["id"] for row in seen["items"]} == {"page:alpha", "page:bravo", "page:그 밖의 일"}
    assert output["carried"].keys() == {"page:charlie", "page:전체 과정"}

    # Whatever the last failure points at is read again; a target that cannot be found means a full read.
    output = await run(4, recheck=[req[3]])
    assert seen["nodes"] == {"REQ-200": "changed", "REQ-300": "recheck"} and "page:charlie" in {row["id"] for row in seen["items"]}
    output = await run(7, recheck=["spec/개요.md", "결정/결정-001-맞춘-일.md"])  # an unedited Outline is one more node to read
    assert seen["nodes"]["개요.md"] == "recheck" and "page:alpha" in output["carried"] and output["base_commit"] == base
    output = await run(5, recheck=["spec/없는-문서.md"])
    assert output["base_commit"] == "" and seen["scope"] == "full" and "carried" not in output

    # An edited decision without a `결정` section reaches the requirement that cites it.
    fixtures.story(demo, 1, title="맞춘 일", status="반영됨", tasks=["금지합니다."], words=["맞춰 주세요."])
    later = commit(checkout, "demo")
    await run(6, later, head)
    assert seen["nodes"] == {"REQ-300": "recheck"} and "page:charlie" in {row["id"] for row in seen["items"]}
    fixtures.story(demo, 2, title="새 일", status="반영됨", tasks=["더는 허용하지 않습니다."], words=["막아 주세요."])
    fixtures.story(demo, 1, title="맞춘 일", status="바뀜", tasks=["금지합니다."], words=["맞춰 주세요."], replaced_by="결정-002")
    replaced = commit(checkout, "demo")
    await run(8, replaced, later)
    assert seen["nodes"]["REQ-300"] == "recheck" and "page:charlie" in {row["id"] for row in seen["items"]}
    assert seen["cited_stories"] == ["결정/결정-002-새-일.md"]  # the decision that now holds is there to compare


def test_contract_evidence_stands_only_while_the_staged_text_is_the_same():
    graph = integrated_review.spec_graph.build({"개요.md": b"# Overview\n"})
    stands = integrated_review._evidence_stands
    same = {"contracts/behavior.md", "contracts/policy.md"}
    assert stands({"evidence": ["contracts/policy.md#기준", "contracts/behavior.md:3"]}, graph, {}, same, {"contracts/behavior.md"})
    assert not stands({"evidence": ["contracts/policy.md:3"]}, graph, {}, same, {"contracts/behavior.md"})
    assert not stands({"evidence": ["contracts/edited.md#기준"]}, graph, {}, same)
    nodes = integrated_review._recheck_nodes
    assert nodes(graph, graph, ["policy"], {}, {}, {"policy"}) == set() and nodes(graph, graph, ["gone"], {}, {}, {"policy"}) is None
    # A decision that the failure pointed at but that is no longer staged cannot be compared, so everything is read.
    story = "결정/결정-001-일.md"
    assert nodes(graph, graph, [story], {}, {}, {story}) == set() and nodes(graph, graph, [story], {}, {}) is None


def test_final_items_require_current_evidence_and_a_finding_for_each_gap():
    from productforge import spec_graph

    files = {"개요.md": b"# Overview\n"}
    graph = spec_graph.build(files)
    targets = {"page:x": {"table": "기능"}}
    item = {"id": "page:x", "status": "met", "evidence": ["REQ-900"], "note": "확인했습니다."}
    packet = {"items": [item], "findings": []}
    with pytest.raises(ValueError, match="must cite a current REQ ID"):
        integrated_review._validate_items(packet, targets, graph, {"spec/개요.md": files["개요.md"]})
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
    assert item["severity"] == "low" and item["feature"] == "alpha" and "승인한 방식을 사용합니다." in item["text"]


def test_first_failed_final_waives_only_charge_not_adjust_attempt_and_slice_key():
    def failed(cycle, approval):
        return {"cycle": cycle, "outline_approval": approval, "decision": "stop", "final": {"verdict": "fail"},
                "inputs": {"adjustments": ["결정-010"], "slice": {"slice_id": "결정-001"}}}

    first, second = failed(1, "승인-2"), failed(2, "승인-4")
    assert spec_scope.first_failed_finals([first, second]) == {"결정-001": 1}
    assert spec_scope.cycle_budget_history([first], outline_approval="승인-2", adjustments=["결정-010"], slice_id="결정-001") == (0, [])
    assert spec_scope.cycle_budget_history([first, second], outline_approval="승인-4", adjustments=[], slice_id="결정-001") == (1, [])


def test_final_judges_page_items_whose_reqs_use_a_changed_rule():
    from productforge import spec_graph
    from spec_tree import TERMS, feature_doc, owner_page, req_doc, rule_doc

    base = {
        "개요.md": owner_page({"alpha": "alpha", "beta": "beta"}).encode(),
        "용어.md": TERMS.encode(),
        "기능/1-alpha/1-alpha.md": feature_doc(
            1, "alpha", fid="alpha", band=(1, 10), summary="a",
            req_links=[("REQ-1: 하나", "REQ-1-하나.md")],
            rule_links=[("기준-1-01: 규칙", "기준/기준-1-01-규칙.md")],
        ).encode(),
        "기능/1-alpha/REQ-1-하나.md": req_doc(
            "REQ-1", "하나",
            "- AC-1-1: [규칙](기준/기준-1-01-규칙.md)대로 한다.\n  - Verify: 확인.\n",
        ).encode(),
        "기능/1-alpha/기준/기준-1-01-규칙.md": rule_doc(
            "기준-1-01", "규칙", "[한도](../../2-beta/기준/기준-2-01-한도.md)까지 받는다."
        ).encode(),
        "기능/2-beta/2-beta.md": feature_doc(
            2, "beta", fid="beta", band=(11, 20), summary="b",
            rule_links=[("기준-2-01: 한도", "기준/기준-2-01-한도.md")],
        ).encode(),
        "기능/2-beta/기준/기준-2-01-한도.md": rule_doc(
            "기준-2-01", "한도", "열 번까지다."
        ).encode(),
    }
    head = {
        **base,
        "기능/2-beta/기준/기준-2-01-한도.md": base["기능/2-beta/기준/기준-2-01-한도.md"].replace(
            "열 번".encode(), "백 번".encode()
        ),
    }
    old, new = spec_graph.build(base), spec_graph.build(head)
    changed = spec_graph.changed(old, new)
    assert changed.keys() == {"기준-2-01"}
    assert "page:alpha" in integrated_review._page_targets(old, new, changed.keys(), head)


def test_technical_stop_charges_neither_the_allowance_nor_the_free_failure():
    stopped = {"cycle": 1, "outline_approval": "승인-2", "decision": "stop", "stop_reason": "error", "inputs": {"adjustments": []}}
    assert spec_scope.first_failed_finals([stopped]) == {}
    assert spec_scope.cycle_budget_history([stopped], outline_approval="승인-2", adjustments=[]) == (0, [])
