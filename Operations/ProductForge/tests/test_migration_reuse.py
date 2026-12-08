"""Carry flat feature passes across the exact layered migration, without model calls."""

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from productforge import gate, source_pin, specs
from productforge import spec_v2_activities as activities
from productforge import spec_v2_workflows as workflows
from productforge.models import MigrateLayoutInput, SpecCycleInput
from productforge.spec_feature_graph import PrepareCycleInput
from test_scoped_cycle import _compute_feature_basis, _make_merged_feature_pass
from test_spec_v2_workflows import PARENT_ACTIVITIES, commit, direction, git, project, put

FEATURES = ["auth", "search"]
DATE = "2026-12-08T00:00:00Z"
LOW = {"severity": "low", "requirement": "REQ-100", "text": "설명을 더 명확하게 씁니다."}


def _flat_project(tmp_path: Path, *, legacy=True, integrated_findings=(), failure=False, source=None) -> Path:
    repo = project(tmp_path, FEATURES, legacy=legacy)
    rel = "demo/spec/features/auth.md"
    # The real migration must rewrite this link, so a plain content comparison cannot reuse the pass.
    put(repo, rel, (repo / rel).read_text() + "\n[용어](../ontology.md)\n")
    base = commit(repo, rel)
    features = {}
    for fid in FEATURES:
        path = f"demo/spec/features/{fid}.md"
        verified = _make_merged_feature_pass(repo, fid=fid, content=(repo / path).read_text() + "\n기능 설명입니다.\n",
                                             message=f"verify {fid}")
        basis = _compute_feature_basis(repo, "demo", fid, source_commit=source["commit"] if source else "",
                                       evidence=["src/auth.py"] if source and fid == "auth" else [])
        features[fid] = {"result": "pass", "reviews": 1, "findings": [LOW] if fid == "auth" else [],
                         "branch": f"wt/demo/{fid}-pass", "commit": verified, "verified_commit": verified,
                         "workflow_id": f"pf-demo-cycle-8-f-{fid}", "basis": basis}
    record = {
        "cycle": 8, "workflow_id": "pf-demo-cycle-8", "base_commit": base, "outline_approval": "D-2",
        "final_commit": git(repo, "rev-parse", "HEAD"),
        "inputs": {"carried_from": "", "findings": [], "adjustments": [], **({"source": source} if source else {})},
        "detail": {"commit": base, "changed_features": FEATURES, "outline_proposals": [], "skipped": False},
        "features": features, "merged": FEATURES,
        "integrated": {"verdict": "pass", "digest": gate.spec_digest(repo / "demo"), "findings": list(integrated_findings)},
        "gate": {"ready": True, "failures": []}, "questions": [], "decision": "converged", "stop_reason": "",
        "summary": "검토를 마쳤습니다.",
    }
    put(repo, "demo/cycles/C-8.md", specs.render_cycle_record(record, date=DATE))
    commit(repo, "demo/cycles/C-8.md")
    if failure:
        # A later failed child eliminates its earlier valid pass even if the tree did not change.
        record.update(cycle=9, workflow_id="pf-demo-cycle-9", merged=[], decision="stop", stop_reason="error",
                      features={"auth": {**features["auth"], "result": "budget_exhausted"}},
                      detail={**record["detail"], "changed_features": [], "skipped": True},
                      integrated={**record["integrated"], "verdict": "skipped", "findings": []},
                      gate={"ready": False, "failures": ["auth failed"]})
        put(repo, "demo/cycles/C-9.md", specs.render_cycle_record(record, date=DATE))
        commit(repo, "demo/cycles/C-9.md")
    direction(repo, "D-3", "outline_revise", "confirmed")
    return repo


async def _migrate(repo: Path, *, forged=False) -> str:
    params = MigrateLayoutInput("pf-demo-outline-2", "demo", str(repo), directions=["D-3"])
    if forged:
        files = specs.migrate_to_layered(repo / "demo")
        # Tamper with an advisory file and give the commit the exact real subject and trailer.
        rel = "demo/spec/choices.md"
        put(repo, rel, (repo / rel).read_text() + "\n기계가 옮긴 결과가 아닙니다.\n")
        git(repo, "add", "-A", "--", *(f"demo/spec/{name}" for name in files))
        git(repo, "commit", "-m", "spec(demo): migrate layout to layered", "-m", "Outline-Workflow: pf-demo-outline-2")
        return git(repo, "rev-parse", "HEAD")
    return (await activities.migrate_outline_layout(params, root=repo.parent))["commit"]


def _approve_layered(repo: Path) -> None:
    # L1 and L2 rewrites plus new background, a choice and the map's description column.
    p = repo / "demo/spec"
    put(p, "index.md", "# 데모\n\n살펴볼 내용입니다.\n\n[지도](map.md) [선택](choices.md) [용어](ontology.md) "
        "[계약](contracts/index.md) [배경](background/purpose.md)\n")
    put(p, "background/purpose.md", "# 배경\n\n프로젝트가 생긴 이유입니다.\n")
    for fid in FEATURES:
        put(p, f"features/{fid}/index.md", f"# {fid}\n\n새 설명입니다.\n\n[요구사항](requirements.md)\n")
    put(p, "map.md", (p / "map.md").read_text().replace("| 기능 |\n", "| 새 설명 |\n"))
    put(p, "choices.md", "# 설계 선택\n\n## 설계 선택\n\n읽기 쉽게 설명합니다.\n")
    commit(repo, "demo/spec")
    direction(repo, "D-4", "outline_approve", "confirmed")
    assert specs.outline_check(repo / "demo") == []


async def _prepare(repo: Path, *, cycle=9, scope=None, source=None):
    return await activities.prepare_spec_cycle(PrepareCycleInput(
        str(repo), "demo", cycle, "D-4", adjustments=[], features=[], scope=scope or {}, source=source or {},
    ), root=repo.parent)


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [True, False], ids=["legacy", "split"])
async def test_advisory_changes_do_not_reopen_converged_features(tmp_path, legacy):
    repo = _flat_project(tmp_path, legacy=legacy)
    migration = await _migrate(repo)
    assert "../../ontology.md" in git(repo, "show", f"{migration}:demo/spec/features/auth/requirements.md")
    _approve_layered(repo)
    prepared = await _prepare(repo)
    assert prepared["valid_passed_features"] == FEATURES
    assert list(prepared["migration_reused"]) == FEATURES
    assert prepared["changed_features"] == prepared["detail_scope"] == prepared["verify_scope"] == []
    assert prepared["carried_findings"] == []  # A low from a passing feature review does not carry.

    scope = {"mode": "focused", "base_commit": prepared["base_commit"], "edits": [], "verify": {"auth": "explicit"}}
    scoped = await _prepare(repo, scope=scope)
    assert scoped["verify_scope"] == ["auth"] and scoped["changed_features"] == []
    assert scoped["review_baselines"]["auth"] == prepared["base_commit"]
    assert scoped["valid_passed_features"] == list(scoped["migration_reused"]) == ["search"]
    assert not any(scoped["scope_gaps"].values())


@pytest.mark.asyncio
@pytest.mark.parametrize("change, reverify", [
    ("features/auth/requirements.md", ["auth"]), ("features/auth/details/format.md", ["auth"]),
    ("map.md", ["auth"]), ("contracts/index.md", FEATURES), ("contracts/new.md", FEATURES),
    ("ontology.md", FEATURES), ("forged", FEATURES),
])
async def test_only_verified_migrations_with_unchanged_contracts_reuse(tmp_path, change, reverify):
    repo = _flat_project(tmp_path)
    migration = await _migrate(repo, forged=change == "forged")
    _approve_layered(repo)
    if change == "forged":
        assert await activities._latest_migration_commit(repo, "demo", git(repo, "rev-parse", "HEAD")) == migration
    else:
        path = repo / "demo/spec" / change
        text = path.read_text() if path.is_file() else "# 새 문서\n"
        put(path.parent, path.name, text.replace("REQ-100..REQ-199", "REQ-100..REQ-198")
            if change == "map.md" else text + "\n새 계약 내용입니다.\n")
        commit(repo, str(path.relative_to(repo)))
    prepared = await _prepare(repo)
    assert prepared["detail_scope"] == []
    assert prepared["verify_scope"] == reverify
    assert prepared["valid_passed_features"] == list(prepared["migration_reused"]) == [
        fid for fid in FEATURES if fid not in reverify
    ]


@pytest.mark.asyncio
async def test_pass_must_match_migration_parent(tmp_path):
    repo = _flat_project(tmp_path)
    rel = "demo/spec/features/auth.md"
    put(repo, rel, (repo / rel).read_text().replace("정상입니다.", "변경된 동작입니다."))
    commit(repo, rel)
    await _migrate(repo)
    _approve_layered(repo)
    prepared = await _prepare(repo)
    assert prepared["verify_scope"] == ["auth"]
    assert list(prepared["migration_reused"]) == ["search"]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_sha", ["missing", "wrong-bytes", "after-cycle-tip"])
async def test_original_verified_sha_must_pin_the_flat_pass(tmp_path, bad_sha):
    repo = _flat_project(tmp_path)
    p = repo / "demo"
    record = specs.parse_cycles(p)[0]
    record["features"]["auth"]["verified_commit"] = {
        "missing": "", "wrong-bytes": record["base_commit"], "after-cycle-tip": git(repo, "rev-parse", "HEAD"),
    }[bad_sha]
    put(p, "cycles/C-8.md", specs.render_cycle_record(record, date=DATE))
    commit(repo, "demo/cycles/C-8.md")
    await _migrate(repo)
    _approve_layered(repo)
    full = await _prepare(repo)
    assert full["verify_scope"] == ["auth"] and list(full["migration_reused"]) == ["search"]
    scope = {"mode": "focused", "base_commit": full["base_commit"], "edits": [], "verify": {"search": "explicit"}}
    scoped = await _prepare(repo, scope=scope)
    assert scoped["verify_scope"] == ["search"] and scoped["migration_reused"] == {}
    assert scoped["scope_gaps"]["unpassed_features"] == ["auth"]


@pytest.mark.asyncio
async def test_ignored_contract_detail_cannot_enter_the_refreshed_basis(tmp_path):
    repo = _flat_project(tmp_path)
    await _migrate(repo)
    _approve_layered(repo)
    overview = "demo/spec/features/auth/index.md"
    ignored = "demo/spec/features/auth/details/new.md"
    put(repo, overview, (repo / overview).read_text() + "\n[구체 규칙](details/new.md)\n")
    put(repo, ".gitignore", f"/{ignored}\n")
    commit(repo, ".gitignore", overview)
    put(repo, ignored, "# 규칙\n\n새로 들어간 계약입니다.\n")
    assert git(repo, "status", "--porcelain") == ""
    assert specs.outline_check(repo / "demo") == []
    with pytest.raises(ValueError, match="checkout spec/ differs from the committed snapshot"):
        await _prepare(repo)


@pytest.mark.asyncio
async def test_migration_checks_current_source_and_evidence_membership(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    git(target, "init")
    git(target, "config", "user.name", "Test Author")
    git(target, "config", "user.email", "test@example.invalid")
    put(target, "src/auth.py", "# auth\n")
    put(target, "src/more.py", "# more\n")
    pin = {"repo": str(target), "commit": commit(target, "src"), "paths": ["src"]}
    repo = _flat_project(tmp_path, source=pin)
    source_pin.update_source_map("demo", "auth", pin, ["src/auth.py"], updated_by="test", root=tmp_path)
    await _migrate(repo)
    _approve_layered(repo)
    assert list((await _prepare(repo, source=pin))["migration_reused"]) == FEATURES
    source_pin.update_source_map("demo", "auth", pin, ["src/more.py"], updated_by="test", root=tmp_path)
    assert (await _prepare(repo, source=pin))["verify_scope"] == ["auth"]
    assert (await _prepare(repo))["verify_scope"] == FEATURES


@pytest.mark.asyncio
@pytest.mark.parametrize("integrated_low", [False, True])
async def test_history_invalidates_without_reopening_unaffected_features(tmp_path, integrated_low):
    findings = [{**LOW, "level": "detail", "feature": "auth"}] if integrated_low else []
    repo = _flat_project(tmp_path, integrated_findings=findings, failure=not integrated_low)
    await _migrate(repo)
    _approve_layered(repo)
    prepared = await _prepare(repo, cycle=9 if integrated_low else 10)
    assert prepared["verify_scope"] == ["auth"]
    assert prepared["valid_passed_features"] == ["search"]
    assert prepared["detail_scope"] == (["auth"] if integrated_low else [])


@pytest.mark.asyncio
async def test_cycle_records_a_layered_basis_without_children_or_merges(tmp_path, monkeypatch):
    repo = _flat_project(tmp_path)
    await _migrate(repo)
    _approve_layered(repo)
    original = specs.parse_cycles(repo / "demo")[0]
    calls = []
    real = {act.__temporal_activity_definition.name: act for act in PARENT_ACTIVITIES}

    async def run_activity(name, args, **kwargs):
        calls.append(name)
        if name == "v2_integrated_review":
            return {"verdict": "pass", "findings": [], "digest": args.digest, "pins": args.pins, "summary": "통과"}
        if name == "v2_prepare_cycle":
            return await activities.prepare_spec_cycle(args, root=tmp_path)
        return await real[name](args)

    async def no_notice(**kwargs):
        pass

    monkeypatch.setattr(workflows, "workflow", SimpleNamespace(
        info=lambda: SimpleNamespace(workflow_id="pf-demo-cycle-9"), patched=lambda _: True,
        execute_activity=run_activity, now=lambda: datetime(2026, 12, 8, tzinfo=timezone.utc),
    ))
    monkeypatch.setattr(workflows, "emit_v2_notify", no_notice)
    out = await workflows.SpecCycleWorkflow().run(SpecCycleInput("demo", str(repo), str(repo), 9, "D-4"))
    assert calls == ["v2_prepare_cycle", "compute_spec_snapshot", "v2_integrated_review", "v2_readiness_gate",
                     "v2_write_cycle_record", "v2_render_status", "v2_commit_records"]
    assert out["decision"] == "converged" and out["merged"] == [] and out["detail"]["skipped"]
    recorded = specs.parse_cycles(repo / "demo")[-1]
    assert recorded["features"] == out["features"]
    for fid, state in recorded["features"].items():
        assert state["result"] == "pass" and state["reviews"] == 0 and state["branch"] == ""
        assert state["basis"] != original["features"][fid]["basis"]
        assert state["verified_commit"] == original["features"][fid]["verified_commit"]

    async def unexpected_migration(*args, **kwargs):
        pytest.fail("the next cycle should reuse the layered basis normally")

    monkeypatch.setattr(activities, "_verified_migration", unexpected_migration)
    following = await _prepare(repo, cycle=10)
    assert following["valid_passed_features"] == FEATURES
    assert following["verify_scope"] == [] and following["migration_reused"] == {}
    scope = {"mode": "focused", "base_commit": following["base_commit"], "edits": [], "verify": {"auth": "explicit"}}
    scoped = await _prepare(repo, cycle=10, scope=scope)
    assert scoped["valid_passed_features"] == ["search"] and scoped["migration_reused"] == {}
    assert scoped["review_baselines"]["auth"] == recorded["base_commit"]
