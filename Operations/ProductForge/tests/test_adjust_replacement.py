"""Replacing a queued adjustment schedules only the new work and closes the pair together."""
import pytest

from productforge import modes, spec_admission, specs, status
from productforge.gate import spec_digest
from productforge.spec_feature_graph import MarkDirectionsInput
from productforge.spec_v2_activities import mark_directions_applied_activity
from stub_spec_review import final_pass
from test_specs import STAMP, cycle_record, direction, make_project, write
from test_spec_v2_workflows import commit, project


@pytest.mark.parametrize(("previous", "new_kind", "target", "duplicate"), [
    ("queued", "adjust", "D-1, D-2", False),
    ("queued", "adjust", "D-3", False),
    ("queued", "adjust", "D-2", False),  # Missing
    ("applied", "adjust", "D-1", False),
    ("queued", "outline_revise", "D-1", False),
    ("queued", "adjust", "D-1", True),
])
def test_replaces_requires_one_available_queued_adjust(tmp_path, previous, new_kind, target, duplicate):
    path = make_project(tmp_path)
    direction(path, 1, "adjust", previous)
    direction(path, 3, new_kind, replaces=target)
    if duplicate:
        direction(path, 4, "adjust", replaces=target)
    with pytest.raises(ValueError, match="replaces|replacement|queued adjust"):
        specs.parse_directions(path)
    assert not any("replaces" in msg for msg in specs.outline_check(path))
    assert any(msg.startswith("directions/D-") for msg in specs.check_project(path))


@pytest.mark.asyncio
async def test_replacement_applies_both_in_one_step_after_cycle_success(tmp_path):
    repo = project(tmp_path, ["search"])
    path = repo / "demo"
    old = direction(path, 3, "adjust")
    new = direction(path, 4, "adjust", replaces="D-3", directives=["검색을 좁힙니다."])
    before = {file: file.read_bytes() for file in (old, new)}
    head = commit(repo, "demo/directions")
    assert modes.derive_mode(repo, "demo")["queued_adjustments"] == ["D-4"]

    def admit(*ids):
        return spec_admission.validate_project_inputs({"cycle": 1, "mode": "full", "adjustments": list(ids)},
                                                      "spec_cycle", repo, "demo", head,
                                                      graph_node_limit=64, criteria_limit=64, parallel_limit=4)

    with pytest.raises(ValueError, match="queued adjust"):
        admit("D-3", "D-4")
    assert admit("D-4")[0]["adjustments"] == ["D-4"]
    params = MarkDirectionsInput(str(repo), "demo", ["D-4"])
    for _ in range(2):  # Repeating the post-step leaves both records applied.
        assert await mark_directions_applied_activity(params) == {"updated": ["D-3", "D-4"]}
    assert all(file.read_bytes() == content.replace(b"status: queued", b"status: applied")
               for file, content in before.items())
    digest = spec_digest(path)
    record = cycle_record(approval="D-2", decision="converged", digest=digest, results={"search": "pass"})
    record["final"] = final_pass(digest)
    record["integrated"]["pins"] = {"outline_approval": "D-2", "outline_commit": head, "outline_digest": digest,
                                   "brief": specs.git_blob_id((path / "brief.md").read_bytes()), "directions": {}, "decisions": {}}
    write(path, "cycles/C-1.md", specs.render_cycle_record(record, date=STAMP))
    mode = modes.derive_mode(repo, "demo")
    assert mode["mode"] == "READY" and mode["queued_adjustments"] == []


CHOICE = {"I-1-1": "정확히 일치하는 결과를 먼저 보여 줍니다."}
KEEP = "D1: 정렬은 그대로 두고 빈 검색 안내만 고칩니다."


@pytest.mark.asyncio
@pytest.mark.parametrize(("new", "earlier", "kept"), [
    (KEEP, {}, True),  # D-3 never ran.
    (KEEP, {"adjustments_status": {"D-3": {"status": "queued", "features": {}, "directives": {"D1": "applied"}}}}, False),
    (KEEP, {"adjustments_status": {"D-3": {"status": "queued", "features": {}, "directives": {
        "D1": "not_applied", "D2": "applied"}}}}, True),  # Only its other directive ran.
    # Bootstrap, failed, unmerged and merged Cycles that record only features.
    (KEEP, {"adjustments_status": {"D-3": {"status": "queued", "features": {}}}, "merged": []}, True),
    (KEEP, {"adjustments_status": {"D-3": {"status": "queued", "features": {"search": "not_applied"}}}, "merged": ["search"]}, True),
    (KEEP, {"adjustments_status": {"D-3": {"status": "queued", "features": {"search": "applied"}}}, "merged": []}, True),
    (KEEP, {"adjustments_status": {"D-3": {"status": "queued", "features": {"search": "applied"}}}, "merged": ["search"]}, False),
    (KEEP, {"inputs": {"adjustments": ["D-3"]}}, False),  # Older evidence cannot tell.
    ("D1: I-1-1 대신 오래된 순으로 보여 줍니다.", {}, False),
])
async def test_a_replacement_cancelled_before_it_ran_keeps_the_choice_on_show(tmp_path, new, earlier, kept):
    repo = project(tmp_path, ["search"])
    path = repo / "demo"
    direction(path, 3, "adjust", directives=["D1: I-1-1 대신 최신순으로 보여 줍니다.", "D2: 안내 문구를 고칩니다."])
    direction(path, 4, "adjust", replaces="D-3", directives=[new])

    def cycle(n, *, directions=(), previous=(), **record):
        return {"cycle": n, "integrated": {"directions": list(directions), "previous": list(previous)}, **record}

    cycles = [cycle(1, directions=[{"id": did, "decided": text} for did, text in CHOICE.items()]),
              cycle(2, previous=[{"id": "I-1-1", "status": "resolved"}]), cycle(3, **earlier)]
    assert status.decided_directions(cycles, specs.parse_directions(path)) == CHOICE  # Neither is applied yet.
    commit(repo, "demo/directions")
    await mark_directions_applied_activity(MarkDirectionsInput(str(repo), "demo", ["D-4"]))
    cycles.append(cycle(4, adjustments_status={"D-4": {"status": "applied", "features": {}, "directives": {"D1": "applied"}}}))
    directions = specs.parse_directions(path)
    assert {row["id"]: row["status"] for row in directions if row["kind"] == "adjust"} == {"D-3": "applied", "D-4": "applied"}
    assert status.decided_directions(cycles, directions) == (CHOICE if kept else {})
    assert status._decided_lines(cycles, directions) == ([f"- I-1-1: {CHOICE['I-1-1']}"] if kept else [])
