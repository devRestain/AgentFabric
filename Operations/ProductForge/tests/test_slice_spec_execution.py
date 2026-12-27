"""Q2 boundary fixtures: Q1 supplies the resolved receipt and scoped gate."""

from dataclasses import asdict
import os
from types import SimpleNamespace

import pytest

from productforge import integrated_review, source_pin, spec_cycle_method, spec_v2_activities as activities
from productforge.gate import spec_digest
from productforge.spec_cycle_method import _feature_inputs
from productforge.spec_feature_graph import IntegratedReviewActivityInput, OutlineActivityInput, PrepareCycleInput, ReadinessGateV2Input
from test_spec_v2_activities import _git, _init_v2_specs_repo
from test_specs import direction, make_project, snapshot

pytestmark = pytest.mark.asyncio


def _commit(repo, *paths):
    _git(repo, "add", "--", *paths)
    _git(repo, "commit", "-m", "fixture inputs")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def source(tmp_path):
    repo = tmp_path / "target"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.name", "Fixture")
    _git(repo, "config", "user.email", "fixture@example.invalid")
    component = repo / "Operations/Demo"
    component.mkdir(parents=True)
    (component / "case.py").write_text("value = 1\n")
    (component / "other.py").write_text("value = 2\n")
    (component / "link.py").symlink_to("case.py")
    commit = _commit(repo, "Operations/Demo")
    (component / "case.py").write_text("value = 9\n")
    return {"repo": str(repo), "commit": commit, "paths": ["Operations/Demo"]}


def _plan(src, **updates):
    return {"slice_id": "D-1", "source": {"repo": "owner/agentfabric", "commit": src["commit"],
            "component_root": "Operations/Demo", "read_roots": []}, "edited_features": ["search"],
            "verify_only_features": [], "transfers": {}, "change": [], "preserve": [], "exclude": [],
            "spec_scope": {"mode": "focused", "edits": [], "verify": {}}, "spec_adds": [],
            "target_paths": [], **updates}


@pytest.mark.parametrize("investigate", [False, True])
async def test_fresh_outline_optionally_brokers_once_then_commits_only_approved_adds(tmp_path, source, monkeypatch, investigate):
    wt = _init_v2_specs_repo(tmp_path / "specs")
    _git(wt, "rm", "-r", "demo/spec")
    _git(wt, "commit", "-m", "empty project seed")
    base = _git(wt, "rev-parse", "HEAD")
    files = snapshot(make_project(tmp_path / "draft-fixture"))
    adds = [f"spec/{path}" for path in files]
    plan = _plan(source, spec_adds=adds)
    scope = {**plan["spec_scope"], "base_commit": base}
    calls = []

    async def pane(role, node, prompt, result_path, *, cwd, **kwargs):
        assert role == "spec_draft_full" and kwargs["executor_ref"] == "pinned"
        assert _git(wt, "rev-parse", "HEAD") == base
        calls.append(node)
        if node == "slice_outline-1":
            for path, content in files.items():
                target = cwd / "demo/spec" / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            if investigate:
                return {"summary": "조사합니다.", "investigate": {"feature": "search", "question": "무슨 값인가?",
                        "paths": ["Operations/Demo/case.py"]}}
        if node == "slice_investigation-1":
            path = cwd / "Operations/Demo/case.py"
            assert path.read_text() == "value = 1\n" and not os.stat(path).st_mode & 0o222
            assert sorted(p.name for p in cwd.rglob("*.py")) == ["case.py"]
            return {"summary": "값을 찾았습니다.", "findings": [{"behavior": "value is one", "kind": "code",
                    "path": "Operations/Demo/case.py", "line": 1}], "missing": [], "disagreements": []}
        assert "value = 1" not in prompt and ("value is one" in prompt) == investigate
        return {"summary": "개요를 썼습니다.", "files": [f"demo/{path}" for path in adds], "needs_human": False,
                "questions": [], "directives_applied": [], "proposals": []}

    monkeypatch.setattr(activities, "run_interactive_node", pane)
    params = OutlineActivityInput("slice-outline", "demo", str(wt), directions=["D-1"], scope=scope,
                                  slice_plan=plan, source=source, executor_ref="pinned")
    written = await activities.run_outline(params, root=tmp_path)
    assert (wt / "demo/spec/map.md").is_file() and bool(written["investigations"]) == investigate
    assert calls == (["slice_outline-1", "slice_investigation-1", "slice_outline-1-resume"] if investigate
                     else ["slice_outline-1"])
    assert _git(wt, "rev-parse", "HEAD") == base
    extra = wt / "demo/spec/extra.md"
    extra.write_text("outside the scope")
    with pytest.raises(ValueError, match="outside scope"):
        await activities.commit_v2_spec_changes(wt, "demo", mode="outline", node="outline", round_num=1,
                                                scope=scope, spec_adds=adds)
    extra.unlink()
    committed = await activities.commit_v2_spec_changes(wt, "demo", mode="outline", node="outline", round_num=1,
                                                       scope=scope, spec_adds=adds)
    assert committed["committed"] and set(committed["files"]) == {f"demo/{path}" for path in adds}


async def test_bounded_pin_rejects_widened_path_links_and_stale_source(source):
    with pytest.raises(ValueError, match="envelope"):
        source_pin.evidence_manifest(source, ["OTHER.md"])
    with pytest.raises(ValueError, match="regular evidence blob"):
        source_pin.evidence_manifest(source, ["Operations/Demo/link.py"])
    with pytest.raises(ValueError, match="envelope"):
        source_pin.slice_source(_plan(source, source={**_plan(source)["source"], "commit": "0" * 40}), source)


async def test_first_cycle_limits_reviews_and_readiness_to_admitted_features(tmp_path, source, monkeypatch):
    wt = _init_v2_specs_repo(tmp_path / "specs")
    _git(wt, "rm", "-r", "demo/spec")
    make_project(wt)
    base = _commit(wt, "demo/spec")
    fname = "Operations/Demo/case.py"
    plan = _plan(source, verify_only_features=["save-note"], preserve=[{
        "feature": "save-note", "invariant": "keeps saving", "evidence": {"path": fname, "line": 1},
    }])
    scope = {"mode": "focused", "base_commit": base, "edits": [{"path": "spec/features/search/requirements.md",
             "start": 3, "end": 3, "issue": "change search"}], "verify": {"search": "change"}}
    direction(wt / "demo", 4, "outline_approve")
    base = _commit(wt, "demo/directions/D-4.md")
    scope["base_commit"] = base
    params = PrepareCycleInput(str(wt), "demo", 1, "D-4", scope=scope, scope_ref="D-1", slice_plan=plan, source=source)
    prepared = await activities.prepare_spec_cycle(params, root=tmp_path)
    assert prepared["all_features"] == ["search", "save-note"]
    assert prepared["verify_scope"] == prepared["required_feature_passes"] == ["search"]
    assert prepared["detail_scope"] == ["search"] and not prepared["review_baselines"]
    assert prepared["slice"]["direction_id"] == "D-1" and prepared["evidence"]["save-note"] == [fname]
    assert all(not ids for ids in prepared["scope_gaps"].values())
    params.scope = {**scope, "verify": {**scope["verify"], "save-note": "preserve behavior"}}
    explicit = await activities.prepare_spec_cycle(params, root=tmp_path)
    assert explicit["required_feature_passes"] == ["search", "save-note"] and explicit["detail_scope"] == ["search"]
    segment = SimpleNamespace(run=SimpleNamespace(admitted={"project": "demo", "context": {"method_inputs": asdict(params)}},
                                                definition={"role_bindings": {}}), data={"plan": explicit, "cycle": 1},
                              results={"prepare": {"worktrees": {"save-note": {"worktree": str(wt), "branch": "demo"}}}})
    neighbor = _feature_inputs(segment, "feature.save-note", None, None)
    assert neighbor["first_scoped_review"] and not neighbor["run_detail"] and not neighbor["scope"]["edits"]

    integrated = {"verdict": "pass", "digest": spec_digest(wt / "demo")}
    requirement = ReadinessGateV2Input(str(wt), "demo", integrated, {"search": "pass", "save-note": "not_run"},
                                       0, True, expected_commit=base, required_feature_passes=["search"])
    assert (await activities.readiness_gate_v2_activity(requirement))["ready"]
    requirement.required_feature_passes = None
    assert not (await activities.readiness_gate_v2_activity(requirement))["ready"]


async def test_slice_convergence_uses_selected_passes_and_blocks_reached_gaps(tmp_path, monkeypatch):
    monkeypatch.setattr(spec_cycle_method.workflow, "info", lambda: SimpleNamespace(workflow_id="wf"))
    wt = _init_v2_specs_repo(tmp_path / "specs")
    _git(wt, "rm", "-r", "demo/spec")
    make_project(wt)
    head = _commit(wt, "demo/spec")
    digest = spec_digest(wt / "demo")
    pins = {"direction_id": "D-1"}
    plan = {"scope": {"verify": {"search": "change"}}, "source": {}, "slice": pins, "slice_manifest": {},
            "all_features": ["search", "save-note"], "required_feature_passes": ["search"], "verify_scope": ["search"],
            "detail_scope": ["search"], "valid_passed_features": [], "adjustments": [], "scope_gaps": {},
            "existing_open_blocking_questions": [], "pins": {}, "outline_approved": True, "consumed_budget": 0}
    criteria = ["gate-structure", "gate-no-blocking-question", "gate-integrated-review", "gate-final-review"]
    integrated = {"verdict": "pass", "digest": digest, "findings": [], "pins": {}, "slice": pins, "summary": "검토했습니다."}
    calls = []

    async def start_effect(name, params, _eid, **kwargs):
        assert name == "v2_integrated_review"
        calls.append("final" if params.get("final_review") else "integrated")
        return (),

    async def resume_limited(*args, **kwargs):
        from stub_spec_review import final_pass

        if calls[-1] == "final":
            return final_pass(digest), None, {"test": "final"}
        return integrated, None, {"test": "review"}

    async def mechanical(run, name, params, eid, **kwargs):
        assert name == "v2_readiness_gate"
        assert params.required_feature_passes == ["search"] and params.feature_results == {"search": "pass", "save-note": "not_run"}
        return await activities.readiness_gate_v2_activity(params), {}

    async def noop(*args, **kwargs):
        return {}

    monkeypatch.setattr(spec_cycle_method, "_effect", mechanical)
    run = SimpleNamespace(admitted={"project": "demo", "target": {"integration_worktree": str(wt)},
                                    "context": {"method_inputs": {"slice": {"plan": {}}}}},
                          spec={"work_id": "w", "spec_digest": "d", "acceptance_criteria": [{"criterion_id": c} for c in criteria]},
                          definition={"evaluator_executor_id": "eval", "fallback_evaluator_executor_id": "gate",
                                      "executor_refs": {"eval": "pinned"}, "role_bindings": {}, "ordinary_cycle_allowance": 3}, usage_refs=[],
                          require_profile_budget=lambda: None, usage_gate=lambda: None, gate_fixed=noop, notice=noop,
                          start_effect=start_effect, resume_limited=resume_limited, retain_evidence=noop)
    segment = SimpleNamespace(run=run, data={"plan": plan, "cycle": 1, "features": {"search": {"result": "pass"}},
                    "outputs": {"search": {"questions": [], "outline_proposals": [], "evidence_requests": []}}},
                    results={"snapshot": {"commit": head, "digest": digest}, "merge": {"merged": ["search"]}},
                    evidence=[{"node_id": "snapshot", "result_reference": {}}], graph_id="cycle")
    checkpoint = {"state": "completed", "checkpoint_digest": "checkpoint"}
    done = await spec_cycle_method.METHOD.evaluate(run, segment, checkpoint)
    assert set(done.outcomes.values()) == {"satisfied"} and calls == ["integrated", "final"]
    plan["scope_gaps"] = {"ac_gaps": ["search"]}
    blocked = await spec_cycle_method.METHOD.evaluate(run, segment, checkpoint)
    assert blocked.outcomes["gate-structure"] == "unmet" and blocked.director_stop
    assert blocked.outcomes["gate-final-review"] == "not_run" and calls == ["integrated", "final"]


@pytest.mark.parametrize("verdict", ["supported", "missing"])
async def test_integration_review_requires_preservation_on_exact_evidence(tmp_path, source, monkeypatch, verdict):
    wt = _init_v2_specs_repo(tmp_path / "specs")
    _git(wt, "rm", "-r", "demo/spec")
    make_project(wt)
    base = _commit(wt, "demo/spec")
    fname = "Operations/Demo/case.py"
    plan = _plan(source, verify_only_features=["save-note"], preserve=[{
        "feature": "save-note", "invariant": "keeps saving", "evidence": {"path": fname, "line": 1},
    }])
    scope = {"mode": "focused", "base_commit": base, "edits": [], "verify": {"search": "review change"}}
    direction(wt / "demo", 4, "outline_approve")
    base = _commit(wt, "demo/directions/D-4.md")
    scope["base_commit"] = base
    prepared = await activities.prepare_spec_cycle(PrepareCycleInput(str(wt), "demo", 1, "D-4", scope=scope,
                         scope_ref="D-1", slice_plan=plan, source=source), root=tmp_path)
    digest = spec_digest(wt / "demo")

    async def pane(*, node, prompt, **kwargs):
        assert node == "slice_integrated_review" and fname in prompt and "other.py" not in prompt
        return {"summary": "확인했습니다.", "digest": digest, "verdict": "pass", "findings": [], "preservation": [
            {"obligation": 1, "status": verdict, "path": fname, "line": 1, "note": "proof"}]}

    monkeypatch.setattr(integrated_review, "run_interactive_node", pane)
    inputs = IntegratedReviewActivityInput("slice-review", "demo", str(wt), 1, digest, base,
              scope=scope, pins=prepared["pins"], source=source,
              slice_context={"plan": plan, "pins": prepared["slice"], "manifest": prepared["slice_manifest"]})
    if verdict == "supported":
        assert (await activities.run_integrated_review(inputs, root=tmp_path))["slice"] == prepared["slice"]
    else:
        with pytest.raises(ValueError, match="cannot pass"):
            await activities.run_integrated_review(inputs, root=tmp_path)
