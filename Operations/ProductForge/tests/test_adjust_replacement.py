"""Replacing a queued adjustment schedules only the new work and closes the pair together."""
import pytest

from productforge import modes, spec_admission, specs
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
