from copy import deepcopy
from dataclasses import replace
import json

import pytest
from operationkit.canonical import canonical, sha256

from productforge import admission, build_method, config, registry, work_activities, work_records
from productforge.hc_client import make_pane_name
from test_admission import FakeGh, PROJECT, admit, example, git  # pytest fixture
from test_build_method import graph_output
from test_specs import write
from test_specs_layered import make_layered
from test_work_records import NOW, RUN_ID, WORK_ID, copy_core


@pytest.fixture
def compose_fixture(example):
    copy_core(example.root)
    project = example.specs / PROJECT
    (project / "spec/index.md").unlink()
    make_layered(example.specs, PROJECT)
    write(project, "spec/features/search/requirements.md",
          "# 검색\n\n## REQ-100: 검색\n\n- AC-100-1: [한도](details/limits.md)를 지킨다.\n  - Verify: 한도를 확인한다.\n")
    write(project, "spec/features/search/details/limits.md", "# 한도\n\n25개로 제한한다. [정렬](order.md)\n")
    write(project, "spec/features/search/details/order.md", "# 정렬\n\n최신부터 정렬한다.\n")
    write(project, "spec/features/save-note/requirements.md",
          "# 저장\n\n## REQ-200: 저장\n\n- AC-200-1: 메모를 저장한다.\n  - Verify: 새 메모를 확인한다.\n")
    git(example.specs, "add", "--", PROJECT)
    tree = git(example.specs, "write-tree")
    pin = git(example.specs, "commit-tree", tree, "-p", example.main, "-m", "Approved layered project")
    merge = git(example.specs, "commit-tree", tree, "-p", example.main, "-p", pin, "-m", "Merge layered project")
    git(example.specs, "update-ref", "refs/heads/main", merge)
    write(project, "spec/features/search/details/order.md", "mutable Specs text")
    example.gh = FakeGh(pin, merge)
    example.draft["input_references"][0]["ref"] = f"Specs@{pin}"
    example.draft["acceptance_criteria"] = [
        {"criterion_id": "ac-100-1", "description": "AC-100-1: [한도](details/limits.md)를 지킨다."},
        {"criterion_id": "ac-200-1", "description": "AC-200-1: 메모를 저장한다."},
    ]
    write(example.checkout, "AGENTS.md", "Pinned target guidance")
    write(example.checkout, "src/file.py", "# target source")
    git(example.checkout, "add", "--", "AGENTS.md", "src/file.py")
    git(example.checkout, "commit", "-qm", "Target pin")
    example.draft["input_references"][1]["commit"] = git(example.checkout, "rev-parse", "HEAD")
    write(example.checkout, "AGENTS.md", "mutable target text")
    admit(example)
    reg = registry.load_registry(op_root=example.op)
    definition = registry.resolve_team("build", build_method.CAPABILITIES, registry=reg)
    graph = graph_output(definition)
    graph["nodes"][0]["task"]["criterion_ids"] = ["ac-100-1", "ac-200-1"]
    usage = {"policy": {"test": True}, "decisions": {eid: {"kind": "allow"} for eid in definition["executor_refs"]}}
    params = work_activities.ComposeGraphInput(WORK_ID, 1, RUN_ID, 1, usage)
    return example, params, graph


def fake_pane(fake_hc_cls, directory, answers, **kwargs):
    def write_result(hc, _pane, _text):
        answer = answers[len(hc.sent) - 1]
        (directory / "compose/manager.json").write_bytes(canonical(answer))

    return fake_hc_cls(boot_status={"app": "pi", "state": "idle"}, on_send=write_result, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["valid", "corrected", "invalid_twice", "schema_corrected", "blocked"])
async def test_compose_activity_offline(compose_fixture, fake_hc_cls, monkeypatch, case):
    example, params, valid = compose_fixture
    directory = build_method.segment_dir(WORK_ID, 1, 1, example.root)
    invalid = deepcopy(valid)
    invalid["nodes"][3]["executor_id"] = invalid["nodes"][0]["executor_id"]
    answers = {
        "valid": [valid],
        "corrected": [invalid, valid],
        "schema_corrected": [dict(valid, extra=True), valid],
        "invalid_twice": [invalid, invalid],
        "blocked": [{"summary": "명세가 충돌합니다.", "questions": [{"requirement": "REQ-100", "text": "Which limit?", "blocking": True}]}],
    }[case]
    hc = fake_pane(fake_hc_cls, directory, answers)
    monkeypatch.setattr(config, "repo_root", lambda: example.root)
    monkeypatch.setattr(work_activities, "run_interactive_node", _bind_fake(work_activities.run_interactive_node, hc))
    result = await work_activities.compose_graph(params)
    assert len(hc.launched) == 1
    assert hc.launched[0][1] == directory / "compose"
    assert hc.prepared[0].role == "build_manager"
    assert hc.prepared[0].executor == "pi:gpt-6.2-sol:high"
    assert len(hc.sent) == len(answers)
    if case in ("corrected", "invalid_twice"):
        assert "check: check must use executor_id null" in hc.sent[-1]
    if case == "schema_corrected":
        assert "Additional properties are not allowed" in hc.sent[-1]
    if case in ("invalid_twice", "blocked"):
        assert result["outcome"] == "return_to_director"
        assert not (directory / "tasks").exists()
        if case == "invalid_twice":
            assert result["errors"] == ["check: check must use executor_id null"]
        else:
            assert result["questions"][0]["raised_by"] == "build_manager"
    else:
        assert result["outcome"] == "composed"
        assert result["target_criterion_ids"] == ["ac-100-1", "ac-200-1"]
        usage = config.work_dir(WORK_ID, example.root) / "usage/1.json"
        for assignment in result["assignments"]:
            if assignment["selection_authority"] == "bounded_manager":
                assert assignment["selection_evidence_reference"]["content_digest"] == "sha256:" + sha256(usage.read_bytes())
        assert list((directory / "tasks").glob("*.json"))
    prompt = (directory / "compose/prompts/build_graph_v1_r1.md").read_text()
    for text in ("REQ-100", "AC-100-1", "최신부터 정렬한다", "Pinned target guidance", "src", "build_review", '"explain"',
                 '"kind": "allow"', "Use 1–1 implement nodes"):
        assert text in prompt
    assert "mutable target text" not in prompt and "mutable Specs text" not in prompt
    # A successful result or final rejection is reused without launching again.
    assert await work_activities.compose_graph(params) == result
    assert len(hc.launched) == 1


@pytest.mark.asyncio
async def test_rebinding_affects_new_admissions_not_old_launches(compose_fixture, fake_hc_cls):
    example, params, valid = compose_fixture
    before, after = registry.rebind_roles(example.op, {"build_manager": ["pi:gpt-6.2-sol:xhigh"]})
    assert after.digest != before.digest
    new_id = admit(example, f"pf.{PROJECT}.b2")["work_id"]
    newer = await work_activities.run_load_admission(work_activities.WorkRunInput(new_id, 1), root=example.root)
    assert newer["definition"]["manager_executor_id"] == "pi.gpt-6-2-sol.xhigh"
    assert admission.show(new_id, root=example.root)["receipt"]["resolution"]["role_bindings_digest"] == after.digest

    # Running the first Work does not depend on a readable live bindings file.
    (example.op / "config/role-bindings.json").unlink()
    (example.op / "config/model-guide.md").unlink()
    loaded = await work_activities.run_load_admission(work_activities.WorkRunInput(WORK_ID, 1), root=example.root)
    assert loaded["definition"]["manager_executor_id"] == "pi.gpt-6-2-sol.high"
    directory = build_method.segment_dir(WORK_ID, 1, 1, example.root)
    hc = fake_pane(fake_hc_cls, directory, [valid])
    result = await work_activities.run_compose_graph(params, root=example.root, hc=hc)
    assert result["outcome"] == "composed"
    assert hc.prepared[0].executor == "pi:gpt-6.2-sol:high"


@pytest.mark.parametrize("state,action", [(None, "wait"), ("running", "wait"), ("completed", "ready"),
                                          ("failed", "return_to_director"), ("blocked", "return_to_director"),
                                          ("cancelled", "return_to_director"), ("unknown", "return_to_director")])
def test_predecessor_state_and_result_reference(example, state, action):
    copy_core(example.root)
    admit(example)
    target = admission.show(WORK_ID, root=example.root)["workspec"]
    pins = work_records.live_pins(work_records.load_core(example.root))
    ref = work_records.artifact_reference("pf.example.result", "r1", b"{}")
    path = config.work_dir(WORK_ID, example.root) / "records/WorkRun"
    if state == "unknown":
        path.mkdir(parents=True)
        (path / "broken.json").write_bytes(b"{")
    elif state:
        row = work_records.work_run(pins, target, work_run_id=RUN_ID, binding_reference=ref, fencing_token="pf.fence",
                                     state=state)
        if state == "completed":
            row.update(latest_assessment_id="pf.assessment", latest_assessment_digest=ref["content_digest"],
                       result_reference=ref)
        work_records.write_record(WORK_ID, "WorkRun", row, root=example.root)
    assert work_activities._predecessors({"after_work_ids": [WORK_ID]}, example.root) == {
        "action": action, "results": [ref] if state == "completed" else [],
    }


def _bind_fake(runner, hc):
    async def call(**kwargs):
        return await runner(**dict(kwargs, hc=hc))
    return call


@pytest.mark.asyncio
async def test_reconcile_live_pane_and_target_only_remaining_work(compose_fixture, fake_hc_cls):
    example, params, valid = compose_fixture
    shown = admission.show(WORK_ID, root=example.root)
    spec = shown["workspec"]
    pins = work_records.live_pins(work_records.load_core(example.root))
    assessment = work_records.completion_assessment(
        pins, spec, work_run_id=RUN_ID, graph_run_ids=[RUN_ID + ".s1"], assessment_id="pf.assessment",
        assessor_id="pf.eval", assessed_at=NOW,
        criterion_outcomes=[
            {"criterion_id": "ac-100-1", "outcome": "unmet", "evaluation_ids": [], "evidence_references": []},
            {"criterion_id": "ac-200-1", "outcome": "satisfied", "evaluation_ids": ["pf.eval1"],
             "evidence_references": [work_records.artifact_reference("pf.evidence", "r1", b"{}")]},
        ],
    )
    remaining = work_records.remaining_work(pins, assessment, remaining_work_id="pf.remaining",
                                            summaries={"ac-100-1": "Fix the observed cap."})
    segment = replace(params, segment_index=2, remaining_work=remaining, findings=[{"text": "Prior cap finding"}])
    valid["nodes"][0]["task"]["criterion_ids"] = ["ac-100-1"]
    directory = build_method.segment_dir(WORK_ID, 1, 2, example.root)
    pane = make_pane_name(f"pf-{RUN_ID}", "build_graph_v1", 2)

    def complete(hc, name):
        (directory / "compose/manager.json").write_bytes(canonical(valid))
        hc.panes[name].update(status={"state": "done"}, turn=1)

    hc = fake_hc_cls(initial_pane={"name": pane, "state": "live", "status": {"state": "working"}, "turn": 1}, on_wait=complete)
    out = await work_activities.run_compose_graph(segment, root=example.root, hc=hc)
    assert out["target_criterion_ids"] == ["ac-100-1"]
    assert not hc.launched and not hc.sent and hc.killed == [pane]
    prompt = (directory / "compose/prompts/build_graph_v1_r2.md").read_text()
    assert "Fix the observed cap." in prompt and "Prior cap finding" in prompt
    assert "## REQ-200" not in prompt


@pytest.mark.asyncio
async def test_team_digest_drift_returns_before_launch(compose_fixture, fake_hc_cls):
    example, params, _ = compose_fixture
    path = example.op / "config/registry.json"
    changed = json.loads(path.read_bytes())
    changed["teams"]["build"]["max_parallel_branches"] = 1
    path.write_bytes(canonical(changed))
    hc = fake_hc_cls()
    out = await work_activities.run_compose_graph(params, root=example.root, hc=hc)
    assert out["outcome"] == "return_to_director"
    assert out["errors"] == ["admitted Team digest differs from the current registry"]
    assert not hc.launched and not (config.work_dir(WORK_ID, example.root) / "usage").exists()
