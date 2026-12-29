"""Q2 boundary fixtures: Q1 supplies the resolved receipt and scoped gate."""

from dataclasses import asdict
import os
from types import SimpleNamespace

import pytest
import record_tree as fixtures

from productforge import integrated_review, source_pin, spec_v2_activities as activities
from productforge.gate import spec_digest
from productforge.spec_cycle_method import _feature_inputs, _read_only_failures, _slice_review_gaps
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
    return {"slice_id": "결정-001", "source": {"repo": "owner/agentfabric", "commit": src["commit"],
            "component_root": "Operations/Demo", "read_roots": []}, "edited_features": ["search"],
            "verify_only_features": [], "transfers": {}, "change": [{"feature": "search", "description": "Change search"}], "preserve": [], "exclude": [],
            "spec_scope": {"mode": "focused", "edits": [], "verify": {}}, "spec_adds": [],
            "target_paths": ["Operations/Demo/case.py"], **updates}


@pytest.mark.parametrize("investigate", [False, True])
async def test_fresh_outline_optionally_brokers_once_then_commits_only_approved_adds(tmp_path, source, monkeypatch, investigate):
    wt = _init_v2_specs_repo(tmp_path / "specs", approved=False)
    _git(wt, "rm", "-r", "demo/spec")  # nothing written or approved yet
    _git(wt, "commit", "-m", "empty project seed")
    base = _git(wt, "rev-parse", "HEAD")
    files = snapshot(make_project(tmp_path / "draft-fixture"))
    adds = [f"spec/{path}" for path in files]
    plan = _plan(source, spec_adds=adds, edited_features=["search", "save-note"],
                 change=[{"feature": fid, "description": "Write approved spec"} for fid in ("search", "save-note")])
    fixtures.story(wt / "demo", 1, status="반영-기다림", tasks=[fixtures.records.REOPEN], plan=plan)
    base = _commit(wt, "demo/결정")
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
    params = OutlineActivityInput("slice-outline", "demo", str(wt), directions=["결정-001"], scope=scope,
                                  slice_plan=plan, source=source, executor_ref="pinned", admitted_commit=base)
    written = await activities.run_outline(params, root=tmp_path)
    assert (wt / "demo/spec/개요.md").is_file() and bool(written["investigations"]) == investigate
    assert calls == (["slice_outline-1", "slice_investigation-1", "slice_outline-1-resume"] if investigate
                     else ["slice_outline-1"])
    assert _git(wt, "rev-parse", "HEAD") == base
    extra = wt / "demo/spec/extra.md"
    extra.write_text("outside the scope")
    with pytest.raises(ValueError, match="outside scope"):
        await activities.commit_v2_spec_changes(wt, "demo", node="outline", round_num=1,
                                                scope=scope, spec_adds=adds, slice_plan=plan)
    extra.unlink()
    committed = await activities.commit_v2_spec_changes(wt, "demo", node="outline", round_num=1,
                                                       scope=scope, spec_adds=adds, slice_plan=plan)
    assert committed["committed"] and set(committed["files"]) == {f"demo/{path}" for path in adds}

    # A later Work may continue that draft: records can follow the plan's commit, other spec changes cannot.
    (wt / "demo/현재-상태.md").write_text("check failed\n")
    pin = _commit(wt, "demo/현재-상태.md")
    (wt / "demo/spec/용어.md").write_text(files["용어.md"].decode() + "\n- 검색: 다시 찾는 일.\n")
    again = dict(node="outline", round_num=2, scope=scope, spec_adds=adds, admitted_commit=pin, slice_plan=plan)
    assert (await activities.commit_v2_spec_changes(wt, "demo", **again))["files"] == ["demo/spec/용어.md"]
    extra.write_text("outside the scope")
    pin = _commit(wt, "demo/spec/extra.md")
    with pytest.raises(ValueError, match="outside scope"):
        await activities.commit_v2_spec_changes(wt, "demo", **{**again, "admitted_commit": pin})


async def test_slice_skeletons_use_plan_authority_and_preservation(tmp_path, source):
    from productforge import spec_layout
    from spec_tree import owner_page, TERMS

    wt = _init_v2_specs_repo(tmp_path / "specs", approved=False)
    _git(wt, "rm", "-r", "demo/spec")
    pin = _commit(wt, "demo")
    draft = wt / "demo/spec"
    draft.mkdir()
    (draft / "개요.md").write_text(owner_page({"search": "search", "preserve": "preserve"}))
    (draft / "용어.md").write_text(TERMS)
    adds = ["spec/개요.md", "spec/용어.md", "spec/기능/1-search/1-search.md", "spec/기능/2-preserve/2-preserve.md"]
    plan = _plan(source, spec_adds=adds, verify_only_features=["preserve"], transfers={"search": "specs"})
    result = await activities.commit_v2_spec_changes(wt, "demo", node="outline", round_num=1,
        scope={**plan["spec_scope"], "base_commit": pin}, spec_adds=adds, slice_plan=plan)
    assert set(result["files"]) == {f"demo/{path}" for path in adds}
    layout = spec_layout.from_project_dir(wt / "demo")
    assert layout.sliced and layout.feature("search").authority == "specs"
    assert "기존 동작을 그대로" in (draft / layout.feature_doc("preserve")).read_text()


async def test_bounded_pin_rejects_widened_path_links_and_stale_source(source):
    with pytest.raises(ValueError, match="envelope"):
        source_pin.evidence_manifest(source, ["OTHER.md"])
    with pytest.raises(ValueError, match="regular evidence blob"):
        source_pin.evidence_manifest(source, ["Operations/Demo/link.py"])
    with pytest.raises(ValueError, match="envelope"):
        source_pin.slice_source(_plan(source, source={**_plan(source)["source"], "commit": "0" * 40}), source)


async def test_first_cycle_limits_writes_and_readiness_to_admitted_features(tmp_path, source):
    wt = _init_v2_specs_repo(tmp_path / "specs")
    _git(wt, "rm", "-r", "demo/spec")
    make_project(wt)
    base = _commit(wt, "demo/spec")
    fname = "Operations/Demo/case.py"
    plan = _plan(source, verify_only_features=["save-note"], preserve=[{
        "feature": "save-note", "invariant": "keeps saving", "evidence": {"path": fname, "line": 1},
    }])
    fixtures.story(wt / "demo", 1, status="반영됨", tasks=[fixtures.records.REOPEN], plan=plan)
    direction(wt / "demo", 4, "outline_approve")
    base = _commit(wt, "demo/결정")
    params = PrepareCycleInput(str(wt), "demo", 1, "승인-4", scope_ref="결정-001", slice_plan=plan, source=source,
                               slice_admission_commit=base, mode="full")
    prepared = await activities.prepare_spec_cycle(params, root=tmp_path)
    assert prepared["all_features"] == ["search", "save-note"]
    assert prepared["verify_scope"] == prepared["required_feature_passes"] == ["search"]
    assert prepared["detail_scope"] == ["search"] and not prepared["review_baselines"]
    assert prepared["slice"]["direction_id"] == "결정-001" and prepared["evidence"]["save-note"] == [fname]
    plan["spec_scope"]["verify"] = {"save-note": "preserve behavior"}
    with pytest.raises(ValueError, match="admitted story and plan"):
        await activities.prepare_spec_cycle(params, root=tmp_path)
    fixtures.story(wt / "demo", 5, status="반영-기다림", tasks=[fixtures.records.REOPEN], plan=plan)
    base = _commit(wt, "demo/결정")
    params.scope_ref, params.slice_admission_commit = "결정-005", base
    explicit = await activities.prepare_spec_cycle(params, root=tmp_path)
    assert explicit["required_feature_passes"] == ["search", "save-note"] and explicit["detail_scope"] == ["search"]
    segment = SimpleNamespace(run=SimpleNamespace(admitted={"project": "demo", "context": {"method_inputs": {
                                  **asdict(params), "slice": {"plan": plan}}}},
                                                definition={"role_bindings": {}}), data={"plan": explicit, "cycle": 1},
                              results={"prepare": {"worktrees": {"save-note": {"worktree": str(wt), "branch": "demo"}}}})
    neighbor = _feature_inputs(segment, "feature.save-note", None, None)
    assert neighbor["review_only"] and not neighbor["run_detail"] and not neighbor["scope"]
    assert neighbor["slice_rows"] == {"change": [], "preserve": plan["preserve"], "exclude": [], "verify": "preserve behavior"}

    integrated = {"verdict": "pass", "digest": spec_digest(wt / "demo")}
    requirement = ReadinessGateV2Input(str(wt), "demo", integrated, {"search": "pass", "save-note": "not_run"},
                                       0, expected_commit=base, required_feature_passes=["search"])
    assert (await activities.readiness_gate_v2_activity(requirement))["ready"]
    requirement.required_feature_passes = None
    assert not (await activities.readiness_gate_v2_activity(requirement))["ready"]


async def test_slice_review_requires_reconfirmation_for_neighbor_writes_or_missing_evidence():
    writable = {"search", "promoted"}
    def direction(fid):
        return {"id": f"I-2-{fid}", "needs_owner": False, "changes": [
            {"path": f"spec/기능/1-{fid}/기준/기준-1-01-rules.md", "feature": fid}]}

    preservation = {"preservation": [{"obligation": 1, "status": "supported"}]}
    assert _slice_review_gaps(writable, preservation, [direction("search"), direction("promoted")]) == []
    gaps = _slice_review_gaps(writable, {"preservation": [{"obligation": 1, "status": "failed"}, {"obligation": 2, "status": "missing"}]},
                              [direction("save-note")])
    assert len(gaps) == 2 and "I-2-save-note" in gaps[0] and "보존 조건 2" in gaps[1]
    # A read-only feature that fails cannot pass by trying again, unless permitted work is still open.
    failed = {"save-note": {"result": "budget_exhausted"}, "search": {"result": "budget_exhausted"}}
    assert ["save-note" in row for row in _read_only_failures(writable, failed, [])] == [True]
    assert _read_only_failures(writable, failed, [direction("search")]) == []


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
    fixtures.story(wt / "demo", 1, status="반영됨", tasks=[fixtures.records.REOPEN], plan=plan)
    direction(wt / "demo", 4, "outline_approve")
    base = _commit(wt, "demo/결정")
    prepared = await activities.prepare_spec_cycle(PrepareCycleInput(str(wt), "demo", 1, "승인-4", mode="full",
                         scope_ref="결정-001", slice_plan=plan, source=source, slice_admission_commit=base), root=tmp_path)
    digest = spec_digest(wt / "demo")

    async def pane(*, node, prompt, **kwargs):
        assert node == "integrated_review" and fname in prompt and "other.py" not in prompt
        return {"summary": "확인했습니다.", "digest": digest, "verdict": "pass", "findings": [],
                "directions": [], "previous": [], "preservation": [
            {"obligation": 1, "status": verdict, "path": fname, "line": 1, "note": "proof"}]}

    monkeypatch.setattr(integrated_review, "run_interactive_node", pane)
    inputs = IntegratedReviewActivityInput("slice-review", "demo", str(wt), 1, digest, base,
              pins=prepared["pins"], source=source,
              slice_context={"plan": plan, "pins": prepared["slice"], "manifest": prepared["slice_manifest"]})
    if verdict == "supported":
        assert (await activities.run_integrated_review(inputs, root=tmp_path))["slice"] == prepared["slice"]
    else:
        with pytest.raises(ValueError, match="cannot pass"):
            await activities.run_integrated_review(inputs, root=tmp_path)
