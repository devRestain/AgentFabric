"""Exercise Cycle allocation with the real result validation and a fake provider pane."""

import json
from pathlib import Path
import re
import shutil

import pytest
from temporalio import activity

from productforge import config, schemas, spec_graph, spec_manager
from productforge.spec_feature_graph import SPEC_CYCLE_COMPOSE_ACTIVITY, ComposeSpecCycleInput, ComposeSpecCycleOutput
from spec_tree import TERMS_DIGEST
from test_spec_v2_workflows import git, project

REF = "pi:gpt-6.2-sol:high"
ITEM = "D-5/D2"


@pytest.fixture
def params(tmp_path):
    repo = project(tmp_path, ["reader"])
    return ComposeSpecCycleInput(
        "pf-cycle-probe", str(repo), "demo", git(repo, "rev-parse", "HEAD"), 7,
        {"directions": {}, "directives": {ITEM: "확인 절차를 명확히 한다."}, "own_items": {}},
        [{"feature": "reader", "summary": "읽기"}], [["reader"]], {"spec/features/1-reader/REQ-100-기본-요구.md": 256}, 2,
        REF, {"spec_manager": [REF]},
    )


def test_registered_compose_activity_has_i0_contract():
    definition = activity._Definition.must_from_callable(spec_manager.compose_spec_cycle_activity)
    assert definition.name == SPEC_CYCLE_COMPOSE_ACTIVITY
    assert definition.arg_types == [ComposeSpecCycleInput] and definition.ret_type is ComposeSpecCycleOutput


@pytest.mark.asyncio
@pytest.mark.parametrize("correction_succeeds", [True, False])
async def test_manager_gets_exact_refusal_once_and_only_returns_checked_data(tmp_path, params, fake_hc_cls,
                                                                     correction_succeeds):
    op = tmp_path / "Operations/ProductForge"
    for directory in ("config", "souls", "worker-skills"):
        shutil.copytree(config.operation_root() / directory, op / directory)
    spec = tmp_path / "Vaults/Specs/demo/spec/features/1-reader/REQ-100-기본-요구.md"
    spec.parent.mkdir(parents=True)
    spec.write_text("PRIVATE WHOLE SPEC")
    invalid = {"assignments": [], "deferred": [], "summary": "아직 배분하지 않았습니다."}
    valid = dict(invalid, assignments=[{"feature": "reader", "goal": "확인 절차가 명확합니다.",
                                       "directions": [], "adjustments": [ITEM]}])
    refusals = [f"{ITEM}: must assign the directive or defer it"]

    def respond(hc, _pane, text):
        if len(hc.sent) == 1:
            prompt = Path(re.search(r"Read and follow all instructions in (.+?)\. Write", text)[1]).read_text()
            data = json.loads(prompt.split("Input data JSON:\n", 1)[1])
            assert data["features"] == params.feature_summaries and data["rework"] == params.rework
            assert data["file_sizes_bytes"] == params.file_sizes and data["remaining_segments"] == 2
            assert "PRIVATE WHOLE SPEC" not in prompt and str(spec) not in prompt
        else:
            assert refusals[0] in text
        cwd = hc.launched[0][1]
        assert cwd.is_relative_to(config.run_dir(params.workflow_id, tmp_path))
        value = valid if correction_succeeds and len(hc.sent) == 2 else invalid
        (cwd / "manager.json").write_text(json.dumps(value))

    hc = fake_hc_cls(boot_status={"app": "pi", "state": "idle"}, on_send=respond)
    result = await spec_manager.run_compose_spec_cycle(params, root=tmp_path, hc=hc)
    assert len(hc.sent) == 2 and len(hc.launched) == 1
    assert hc.prepared[0].role == "spec_manager" and hc.prepared[0].executor == REF
    assert hc.killed == hc.removed == [hc.launched[0][0]]
    assert schemas.result_validator.get() is None
    assert result == (ComposeSpecCycleOutput(plan=valid, terms=TERMS_DIGEST) if correction_succeeds
                      else ComposeSpecCycleOutput(errors=refusals, terms=TERMS_DIGEST))
    if correction_succeeds:
        assert await spec_manager.run_compose_spec_cycle(params, root=tmp_path, hc=hc) == result
        assert len(hc.launched) == 1


def test_manager_reads_each_undefined_name_once_with_its_uses(params):
    use = {fid: {"at": f"spec/features/1-{fid}/REQ-100-기본-요구.md:3", "text": f"- AC: `state`를 {fid}에서 읽는다."}
           for fid in ("reader", "writer")}
    named = [{"feature": fid, "kind": "gate", "text": f"{row['at']}: {spec_graph.undefined_name('state')}"}
             for fid, row in use.items()]
    other = {"feature": "reader", "text": "빈 값의 처리를 정하지 않았습니다."}
    params.rework["own_items"] = {"reader": [named[0], other], "writer": [named[1]]}
    params.shared_names, params.feature_links = {"state": use}, {"reader": ["writer"]}
    data = json.loads(spec_manager._prompt(params).split("Input data JSON:\n", 1)[1])
    assert data["shared_names"] == {"state": use} and data["feature_links"] == {"reader": ["writer"]}
    note = "Define or link 1 names from shared_names."
    assert data["rework"]["own_items"] == {"reader": [other, {"feature": "reader", "text": note}],
                                           "writer": [{"feature": "writer", "text": note}]}
    assert params.rework["own_items"]["writer"] == [named[1]]  # the full items stay in the plan
