"""Only unrun waiting work can be wholly replaced; Cycle progress and choices survive."""

import pytest

from productforge import integration_plan, modes, records, spec_admission, specs, status
from productforge.gate import spec_digest
from productforge.spec_feature_graph import MarkDirectionsInput
from productforge.spec_v2_activities import mark_directions_applied_activity
import record_tree as fixtures
from stub_spec_review import final_pass
from test_specs import STAMP, cycle_record, write
from test_spec_v2_workflows import commit, project


@pytest.mark.asyncio
async def test_replacement_schedules_only_successor_and_is_retry_safe(tmp_path):
    repo = project(tmp_path, ["search"])
    path = repo / "demo"
    old = fixtures.story(path, 3, status="반영-기다림", words=["먼저 찾습니다."], tasks=["검색을 고칩니다."])
    new = fixtures.story(path, 4, status="반영-기다림", words=["좁혀 주세요."], tasks=["검색을 좁힙니다."])
    records.annotate_replacement(path, "결정-003", "결정-004")
    previous_bytes, next_bytes = old.read_bytes(), new.read_bytes()
    head = commit(repo, "demo/결정")
    assert modes.derive_mode(repo, "demo")["queued_adjustments"] == ["결정-004"]

    def admit(*ids):
        return spec_admission.validate_project_inputs({"cycle": 1, "mode": "full", "adjustments": list(ids)},
                                                      "spec_cycle", repo, "demo", head,
                                                      graph_node_limit=64, criteria_limit=64, parallel_limit=4)

    with pytest.raises(ValueError, match="queued work-item stories"):
        admit("결정-003", "결정-004")
    assert admit("결정-004")[0]["adjustments"] == ["결정-004"]
    params = MarkDirectionsInput(str(repo), "demo", ["결정-004"])
    for _ in range(2):
        assert await mark_directions_applied_activity(params) == {"updated": ["결정-004"]}
    assert old.read_bytes() == previous_bytes
    assert new.read_bytes() == next_bytes.replace("status: 반영-기다림".encode(), "status: 반영됨".encode(), 1)
    assert fixtures.read_story(path, 3).replaced_by == "결정-004"
    digest = spec_digest(path)
    record = cycle_record(approval="승인-2", decision="converged", digest=digest, results={"search": "pass"})
    record["final"] = final_pass(digest)
    record["integrated"]["pins"] = fixtures.review_pins(path, commit=head)
    write(path, "cycles/C-1.md", specs.render_cycle_record(record, date=STAMP))
    assert modes.derive_mode(repo, "demo")["mode"] == "READY"


@pytest.mark.parametrize("successor", ["결정-001", "결정-999", "결정-002, 결정-003"])
def test_replacement_requires_a_real_distinct_successor(tmp_path, successor):
    path = tmp_path / "demo"
    prior = fixtures.story(path, 1, status="반영-기다림", tasks=["검색을 고칩니다."])
    before = prior.read_bytes()
    with pytest.raises(ValueError):
        records.annotate_replacement(path, "결정-001", successor)
    assert prior.read_bytes() == before


@pytest.mark.parametrize("effect", [
    {"status": "queued", "features": {}, "directives": {"D1": "applied", "D2": "deferred"}},
    {"status": "queued", "features": {"search": "applied"}},
    {"status": "applied", "features": {}},
])
def test_already_carried_out_tasks_refuse_wholesale_replacement(tmp_path, effect):
    path = tmp_path / "demo"
    old = fixtures.story(path, 1, status="반영-기다림", tasks=["검색을 고칩니다.", "안내를 확인합니다."])
    fixtures.story(path, 2, status="반영-기다림", tasks=["범위를 바꿉니다."])
    record = cycle_record(results={"search": "pass"})
    record["adjustments_status"] = {"결정-001": effect}
    write(path, "cycles/C-1.md", specs.render_cycle_record(record, date=STAMP))
    before = old.read_bytes()
    with pytest.raises(ValueError, match="이미 반영한 할 일"):
        records.annotate_replacement(path, "결정-001", "결정-002")
    assert old.read_bytes() == before
    records.annotate_replacement(path, "결정-001", "결정-002", part="검색 범위")
    changed = fixtures.read_story(path, 1)
    assert changed.status == "반영-기다림" and "결정-002" in changed.sections["바뀐 것"]


CHOICE = {"I-1-1": "정확히 일치하는 결과를 먼저 보여 줍니다."}


@pytest.mark.parametrize(("state", "merged", "retained"), [
    ({"status": "queued", "features": {}, "directives": {"D1": "deferred", "D2": "applied"}}, [], True),
    ({"status": "queued", "features": {}, "directives": {"D1": "applied", "D2": "deferred"}}, [], False),
    ({"status": "queued", "features": {"search": "applied"}}, [], True),
    ({"status": "queued", "features": {"search": "applied"}}, ["search"], False),
    ({"status": "queued", "features": {"search": "not_applied"}}, ["search"], True),
])
def test_choice_removed_only_when_its_replacement_item_was_carried_out(tmp_path, state, merged, retained):
    path = tmp_path / "demo"
    fixtures.story(path, 3, status="반영-기다림", tasks=["I-1-1 대신 최신순으로 보여 줍니다.", "안내 문구를 고칩니다."])
    cycles = [
        {"cycle": 1, "integrated": {"directions": [{"id": did, "decided": text} for did, text in CHOICE.items()]}},
        {"cycle": 2, "integrated": {"previous": [{"id": "I-1-1", "status": "resolved"}]}},
        {"cycle": 3, "integrated": {}, "merged": merged, "adjustments_status": {"결정-003": state}},
    ]
    rows = records.Records.from_dir(path).work_items()
    assert status.decided_directions(cycles, rows) == (CHOICE if retained else {})
    assert integration_plan.applied_replacements(cycles, rows) == (set() if retained else {"I-1-1"})
