from copy import deepcopy
from dataclasses import replace
import json
import shutil
from types import SimpleNamespace

import pytest
from operationkit import core
from operationkit.canonical import canonical, sha256

from productforge import admission, build_method, config, evaluation, registry, work_activities, work_records
from productforge.hc_client import append_launch_log, make_pane_name
from test_admission import FakeGh, PROJECT, admit, example, git, reviewed  # pytest fixture
from test_build_method import graph_output
from test_specs import make_project, write
from test_work_records import NOW, RUN_ID, WORK_ID, copy_core
from spec_tree import DEMO_TERMS


@pytest.fixture
def compose_fixture(example):
    copy_core(example.root)
    project = example.specs / PROJECT
    shutil.rmtree(project / "spec")
    make_project(example.specs, PROJECT)
    write(project, "spec/기능/1-검색/REQ-100-제목으로-찾기.md",
          "---\ntags: [구조/요구사항]\n---\n# REQ-100: 제목으로 찾기\n\n근거: 개요 1장\n\n"
          "- AC-100-1: [한도](기준/기준-1-01-한도.md)를 지킨다.\n  - Verify: 한도를 확인한다.\n")
    write(project, "spec/기능/1-검색/기준/기준-1-01-한도.md",
          "---\ntags: [구조/기준]\n---\n# 기준-1-01: 한도\n\n25개로 제한한다. [정렬](기준-1-02-순서.md)\n")
    write(project, "spec/기능/1-검색/기준/기준-1-02-순서.md",
          "---\ntags: [구조/기준]\n---\n# 기준-1-02: 순서\n\n최신부터 정렬한다.\n")
    write(project, "spec/기능/2-메모-저장/REQ-200-저장.md",
          "---\ntags: [구조/요구사항]\n---\n# REQ-200: 저장\n\n근거: 개요 2장\n\n"
          "- AC-200-1: 메모를 저장한다.\n  - Verify: 새 메모를 확인한다.\n")
    reviewed(project)
    git(example.specs, "add", "--", PROJECT)
    tree = git(example.specs, "write-tree")
    pin = git(example.specs, "commit-tree", tree, "-p", example.main, "-m", "Approved demo project")
    merge = git(example.specs, "commit-tree", tree, "-p", example.main, "-p", pin, "-m", "Merge demo project")
    git(example.specs, "update-ref", "refs/heads/main", merge)
    write(project, "spec/기능/1-검색/기준/기준-1-02-순서.md", "mutable Specs text")
    example.gh = FakeGh(pin, merge)
    example.draft["input_references"][0]["ref"] = f"Specs@{pin}"
    example.draft["acceptance_criteria"] = [{"criterion_id": "ac-100-1"}, {"criterion_id": "ac-200-1"}]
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
    refs = directory / "compose/references"
    assert str(refs / "index.tsv") in prompt and "최신부터 정렬한다" not in prompt
    assert any("최신부터 정렬한다" in path.read_text() for path in refs.glob("*.md"))
    for text in ("REQ-100", "AC-100-1", "Pinned target guidance", "src", "build_review", '"explain"',
                 '"kind": "allow"', "Use 1–1 implement nodes"):
        assert text in prompt
    assert "mutable target text" not in prompt and "mutable Specs text" not in prompt
    # A successful result or final rejection is reused without launching again.
    assert await work_activities.compose_graph(params) == result
    assert len(hc.launched) == 1


@pytest.mark.asyncio
async def test_rebinding_affects_new_admissions_not_old_launches(compose_fixture, fake_hc_cls, monkeypatch):
    example, params, valid = compose_fixture
    old_worker = "antigravity:helium:high"
    old_evaluator = "claude:opus-5.6:high"
    valid["nodes"][0]["executor_id"] = registry.executor_id(old_worker)
    path = example.op / "config/model-guide.md"
    path.write_text("".join(line for line in path.read_text().splitlines(keepends=True) if old_worker not in line))
    old_selections = admission.show(WORK_ID, root=example.root)["receipt"]["resolution"]["role_bindings"]["roles"]
    registry.rebind_roles(example.op, {
        "build_manager": ["pi:gpt-6.2-sol:xhigh"], "build_eval": ["claude:opus-5.6:xhigh"],
        "build_implement": [ref for ref in old_selections["build_implement"] if ref != old_worker],
    })
    new_id = admit(example, f"pf.{PROJECT}.b2")["work_id"]
    newer = await work_activities.run_load_admission(work_activities.WorkRunInput(new_id, 1), root=example.root)
    assert newer["definition"]["manager_executor_id"] == "pi.gpt-6-2-sol.xhigh"
    assert old_worker not in newer["definition"]["role_bindings"]["build_implement"]
    assert newer["definition"]["role_bindings"]["build_eval"] == ["claude:opus-5.6:xhigh"]

    loaded = await work_activities.run_load_admission(work_activities.WorkRunInput(WORK_ID, 1), root=example.root)
    # Helium is for light tasks only, so a blocked task moves to every other candidate first.
    workers = {row["executor_id"] for row in loaded["definition"]["candidate_executors"] if row["role_id"] == "build_implement"}
    assert [key for key in loaded["reroute_order"] if key in workers][-1] == registry.executor_id(old_worker)
    directory = build_method.segment_dir(WORK_ID, 1, 1, example.root)
    hc = fake_pane(fake_hc_cls, directory, [valid])
    result = await work_activities.run_compose_graph(params, root=example.root, hc=hc)
    assert result["outcome"] == "composed"
    assert hc.prepared[0].executor == "pi:gpt-6.2-sol:high"

    node = next(row for row in result["nodes"] if row["node_id"] == "task1")
    assignment = next(row for row in result["assignments"] if row["node_id"] == "task1")
    node_params = dict(work_id=WORK_ID, work_spec_revision=1, node=node, assignment=assignment,
                       executor_ref=old_worker, effect_id="pf.example.impl", project=PROJECT, segment=1,
                       target=loaded["target"], base_commit=loaded["target_base"],
                       dependencies={}, rework_findings=[])
    # The ref matches the assignment's ID and is a valid harness key, but isn't bound to this role.
    unbound = "pi:gpt-6.2-sol:max"
    with pytest.raises(ValueError, match="Executor or profile no longer matches its assignment"):
        await work_activities.run_work_node(dict(node_params, executor_ref=unbound,
            assignment=dict(assignment, executor_id=registry.executor_id(unbound))), root=example.root)
    assert not config.run_dir(node_params["effect_id"], example.root).exists()

    def worker_answer(*_):
        path = config.results_dir(node_params["effect_id"], example.root) / "worker-task1_r1.json"
        path.write_bytes(canonical(dict(summary="명세 확인이 필요합니다.", commits=[], checks=[], needs_spec=True,
                                        questions=[{"text": "Which limit?", "requirement": "REQ-100", "blocking": True}])))

    worker = fake_hc_cls(boot_status={"state": "idle"}, on_send=worker_answer)
    node_result = await work_activities.run_work_node(node_params, root=example.root, hc=worker)
    assert node_result["needs_spec"] and worker.prepared[0].executor == old_worker
    assert worker.launched[0][0].startswith("task1.build.")

    # Exercise the real evaluate Activity, including its admitted evaluator guard and launch.
    write(example.checkout, "AGENTS.md", "Pinned target guidance")
    eval_id = "pf.example.eval"
    assert loaded["context"] == {"command_criteria": []}
    answer = {"summary": "검증 증거를 평가했습니다.", "findings": [],
              "judgments": [{"ac": ac, "status": "not_run", "reason": "No implementation"} for ac in ("AC-100-1", "AC-200-1")]}
    judge = fake_hc_cls(boot_status={"state": "idle"}, on_send=lambda *_: (
        config.run_dir(eval_id, example.root) / "eval-officer.json").write_bytes(canonical(answer)))
    monkeypatch.setattr(config, "repo_root", lambda: example.root)
    monkeypatch.setattr(evaluation, "run_interactive_node", _bind_fake(evaluation.run_interactive_node, judge))
    assessed = await work_activities.evaluate(dict(
        work_id=WORK_ID, work_spec_revision=1, target=loaded["target"], project=PROJECT, segment=1, effect_id=eval_id,
        executor_ref=old_evaluator, evaluator_role="build_eval", evaluator_role_digest=loaded["definition"]["evaluator_role_digest"],
        integration_head=loaded["target_base"], initial_head=loaded["target_base"], checkpoint_digest="sha256:" + "a" * 64,
        graph_state="failed", graph_evidence=[],
    ))
    assert assessed["judgments"] == answer["judgments"]
    assert judge.prepared[0].executor == old_evaluator
    refs = config.run_dir(eval_id, example.root) / "references"
    assert any("최신부터 정렬한다" in path.read_text() for path in refs.glob("*.md"))


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["pre_snapshot", "digest", "definition"])
async def test_binding_receipt_refusals(compose_fixture, fake_hc_cls, problem):
    example, params, _ = compose_fixture
    receipt_path = config.work_revision_dir(WORK_ID, 1, example.root) / "receipt.json"
    receipt = json.loads(receipt_path.read_bytes())
    resolution = receipt["resolution"]
    if problem == "pre_snapshot":
        del resolution["role_bindings"], resolution["role_bindings_digest"], resolution["definition"]["role_bindings"]
        error = "Admission predates role binding snapshots"
    elif problem == "digest":
        resolution["role_bindings_digest"] = "sha256:" + "0" * 64
        error = "Admitted role bindings do not match their digest"
    else:
        resolution["definition"]["role_bindings"]["build_manager"] = ["pi:gpt-6.2-sol:xhigh"]
        error = "BUILD executor selections differ from the current Team definition"
    receipt["resolution_digest"] = core.core_digest(resolution)
    receipt_path.write_bytes(canonical(receipt))
    assert admission.show(WORK_ID, root=example.root)["verification_errors"] == []
    with pytest.raises(ValueError, match=error):
        await work_activities.run_load_admission(work_activities.WorkRunInput(WORK_ID, 1), root=example.root)
    hc = fake_hc_cls()
    result = await work_activities.run_compose_graph(params, root=example.root, hc=hc)
    assert result["outcome"] == "return_to_director" and error in result["errors"][0]
    assert not hc.launched


@pytest.mark.asyncio
async def test_build_recomposes_with_current_profiles(compose_fixture, fake_hc_cls):
    example, params, valid = compose_fixture
    before = admission.show(WORK_ID, root=example.root)["receipt"]["resolution"]["definition"]
    soul = example.op / "souls/worker.md"
    soul.write_bytes(soul.read_bytes() + b"\nUpdated worker guidance.\n")
    # Composition doesn't need the live bindings or guide, even when profiles change.
    (example.op / "config/role-bindings.json").unlink()
    (example.op / "config/model-guide.md").unlink()
    loaded = await work_activities.run_load_admission(work_activities.WorkRunInput(WORK_ID, 1), root=example.root)
    assert loaded["definition"]["manager_role_digest"] != before["manager_role_digest"]
    hc = fake_pane(fake_hc_cls, build_method.segment_dir(WORK_ID, 1, 1, example.root), [valid])
    composed = await work_activities.run_compose_graph(params, root=example.root, hc=hc)
    assert composed["outcome"] == "composed"
    assert composed["resolved_definition"] == loaded["definition"]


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

    terms = work_activities._terms(shown["receipt"]["resolution"])
    (directory / "compose").mkdir(parents=True, exist_ok=True)
    append_launch_log(directory / "compose/launches.jsonl", pane=pane, attempt=1, workflow_id=f"pf-{RUN_ID}", node="build_graph_v1",
                      round_num=2, role="build_manager", command=["pi"], cwd=directory / "compose", terms=terms.digest)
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


def test_target_context_covers_an_operation_and_its_pages(tmp_path):
    target = {"kind": "agentfabric", "repo": str(tmp_path), "integration_branch": "Operations/LemnosIsland"}
    older = {"target": target}
    assert work_activities._target_prefixes(older) == ("Operations/LemnosIsland",)
    prefixes = work_activities._target_prefixes(older | {"page_roots": ["Sites/lemnosisland"]})
    assert prefixes == ("Operations/LemnosIsland", "Sites/lemnosisland")
    assert work_activities._target_prefixes({"target": target | {"kind": "external"}}) == ()

    def context():
        git(tmp_path, "add", "-A")
        git(tmp_path, "commit", "-qm", "Target")
        pins = {"target": {"commit": git(tmp_path, "rev-parse", "HEAD")}}
        return work_activities._target_context({"target": target, "input_pins": pins}, prefixes)

    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "test@example.invalid")
    git(tmp_path, "config", "user.name", "Test")
    write(tmp_path, "Operations/LemnosIsland/AGENTS.md", "Backend rules")
    write(tmp_path, "Sites/AGENTS.md", "Page rules")
    write(tmp_path, "Sites/knowledgeos/index.html", "neighbor")
    first = context()
    assert first["top_level_paths"] == ["Operations/LemnosIsland/AGENTS.md"]
    assert first["scope_roots"] == list(prefixes)
    assert first["agents_excerpts"] == {"Operations/LemnosIsland/AGENTS.md": "Backend rules", "Sites/AGENTS.md": "Page rules"}
    write(tmp_path, "Sites/lemnosisland/app.js", "page")
    assert context()["top_level_paths"] == ["Operations/LemnosIsland/AGENTS.md", "Sites/lemnosisland/app.js"]


@pytest.mark.asyncio
async def test_a_pure_fix_implementation_keeps_the_audited_scope(monkeypatch):
    async def worker(_params, **_kwargs):
        return {"changed_paths": ["src/a.py", "other.py"], "scope_violations": ["other.py"]}

    monkeypatch.setattr(work_activities, "_read_task", lambda *_: {"goal": "Fix", "scope": ["src/"], "check": "true",
                                                                   "criterion_ids": []})
    monkeypatch.setattr(work_activities, "_worker_slice", lambda handoff: handoff)
    async def admitted(*_):
        return {}, {}

    monkeypatch.setattr(work_activities, "_read_admission", admitted)
    monkeypatch.setattr(work_activities, "_admitted_registry", lambda *_: SimpleNamespace(bindings=SimpleNamespace(roles={})))
    monkeypatch.setattr(work_activities, "_spec_context", lambda *_: {"slice": {"pure_fix": True}, "criteria": {}, "pin": "Specs@x"})
    monkeypatch.setattr(work_activities, "_requirement_packet", lambda *_: ({}, {}))
    monkeypatch.setattr(work_activities, "_terms", lambda _resolution: DEMO_TERMS)
    monkeypatch.setattr(work_activities.registry, "profile_pins", lambda *_: {})
    monkeypatch.setattr(work_activities.registry, "executor_id", lambda ref: ref)
    monkeypatch.setattr(work_activities.models, "resolve", lambda *_: ["worker"])
    monkeypatch.setattr(work_activities.build_activities, "run_worker_task", worker)
    result = await work_activities.run_work_node(dict(
        work_id="w", work_spec_revision=1, executor_ref="worker",
        node={"node_id": "task1", "handler_id": "productforge.implement"}, target={}, assignment={"role_id": "build_implement", "executor_id": "worker"}, effect_id="e", project="p", segment=1, base_commit="b",
        dependencies={}, rework_findings=[]))
    assert result["scope_violations"] == ["other.py"]


@pytest.mark.asyncio
@pytest.mark.parametrize("scope, pages", [(["Operations/A/"], False), (["Operations/A/", "Sites/a/"], True)])
async def test_page_changes_always_run_the_sites_check(monkeypatch, scope, pages):
    async def run_checks(_target, _head, commands):
        return commands

    monkeypatch.setattr(work_activities, "_read_task", lambda _params, row, _root: (
        {"check": "make unit", "scope": scope} if row["node_id"] == "task1" else {"check": "make all", "scope": []}))
    monkeypatch.setattr(work_activities.build_activities, "run_checks", run_checks)
    commands = await work_activities.run_work_node(dict(
        node={"node_id": "check", "handler_id": "productforge.check"}, target={}, assignment=None,
        effect_id="e", project="p", segment=1, integration_head="h", implement_nodes=[{"node_id": "task1"}]))
    assert commands[:2] == [("task1", "make unit"), ("check", "make all")]
    assert commands[2:] == ([("check", "make -C Sites check")] if pages else [])
