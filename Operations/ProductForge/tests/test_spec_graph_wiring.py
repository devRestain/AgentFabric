"""Pinned graph inputs and deterministic checks at the workflow boundaries."""
import json

import pytest

from productforge import config, gate, spec_feature_nodes, spec_references, specs
from productforge.spec_feature_graph import (
    MergePassedFeaturesInput,
    OutlineCheckInput,
    PrepareCycleInput,
    ReadinessGateV2Input,
)
from productforge.spec_v2_activities import (
    merge_passed_features_activity,
    outline_check_activity,
    prepare_spec_cycle,
    readiness_gate_v2_activity,
)
from spec_tree import rule_doc
from test_spec_v2_workflows import commit, direction, git, legacy_cycle, project, put


def pin_repository(tmp_path):
    root = tmp_path / "agentfabric"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Fixture")
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "config", "commit.gpgsign", "false")
    put(root, spec_references.CONFIG_PATH, json.dumps({"demo": [
        {"id": "gateway", "path": "contract.json", "pointer": "/rules"},
        {"id": "handbook", "path": "handbook.md"},
    ]}))
    put(root, "contract.json", '{"rules":{"retry":3,"rate":4},"not_admitted":true}')
    put(root, "handbook.md", "# Handbook\n\n## Window\nThree days.\n\n## Next\nIndependent.\n")
    commit(root, spec_references.CONFIG_PATH, "contract.json", "handbook.md")
    return root, spec_references.pin_contract_references(root, "demo")


def add_external(repo):
    path = "demo/spec/Outline.md"
    put(repo, path, (repo / path).read_text(encoding="utf-8") + "- [외부 규칙](외부-규칙.md): 외부 계약 규칙을 확인합니다.\n")
    put(
        repo,
        "demo/spec/외부-규칙.md",
        "---\ntags: [층/외부-규칙]\n---\n# 외부 규칙\n\n| ID | 계약 | 규칙 | 처리 |\n|---|---|---|---|\n"
        "| X-1 | `gateway/retry` | 다시 보냅니다. | [인증](features/1-auth/REQ-100-기본-요구.md) |\n"
        "| X-2 | `handbook/window` | 유효 기간을 제한합니다. | [인증](features/1-auth/REQ-100-기본-요구.md) |\n"
        "위임: gateway — 나머지 규칙을 따릅니다.\n위임: handbook — 나머지 규칙을 따릅니다.\n",
    )
    return commit(repo, "demo/spec")


@pytest.mark.asyncio
async def test_outline_and_readiness_check_the_pinned_graph(tmp_path, monkeypatch):
    root, pin = pin_repository(tmp_path)
    monkeypatch.setattr(config, "repo_root", lambda: root)
    repo = project(tmp_path, ["auth", "search"])
    monkeypatch.setattr(specs, "owner_page_failures", lambda *_, **__: [])  # The page form has its own tests.
    good = add_external(repo)
    path = "demo/spec/features/1-auth/REQ-100-기본-요구.md"
    text = (repo / path).read_text(encoding="utf-8")
    put(repo, path, text + "\nADR-1에 따릅니다.\n")
    adr = "demo/decisions/ADR-1.md"
    put(repo, adr, "---\nstatus: accepted\ncontext: ADR-9을 대체합니다.\n---\n# ADR-1: 결정\n"
        "[질문](../questions/Q-1.md)\n```md\n")
    accepted = commit(repo, path, adr)

    async def outline(head, pin=pin):
        return await outline_check_activity(OutlineCheckInput(str(repo), "demo", head, pin))

    async def readiness():
        return await readiness_gate_v2_activity(ReadinessGateV2Input(
            str(repo), "demo", {"verdict": "pass", "digest": gate.spec_digest(repo / "demo")},
            {"auth": "pass", "search": "pass"}, 0, include_criteria=True,
            expected_commit=git(repo, "rev-parse", "HEAD"), contract_references=pin,
        ))

    direction(repo, "D-3", "outline_approve", "confirmed")  # the Outline gained its external link
    assert (await outline(good))["passed"] and (await outline(accepted))["passed"]
    assert (await readiness())["ready"]
    put(repo, adr, "# ADR-1: not a decision record\n")
    bare = commit(repo, adr)
    unknown = await outline(bare)
    assert not unknown["passed"] and len(unknown["failures"]) == 1
    assert "Unknown ADR: ADR-1" in unknown["failures"][0]
    put(repo, adr, "---\nstatus: superseded\n---\n# ADR-1: 결정\n")
    superseded = commit(repo, adr)
    assert (await outline(accepted))["passed"]  # reads the ADR at the checked commit, not the current checkout
    assert (await outline(superseded))["passed"]
    assert (await readiness())["ready"]
    put(repo, path, text)
    external = "demo/spec/외부-규칙.md"
    original = (repo / external).read_text(encoding="utf-8")
    put(repo, external, original.replace("gateway/retry", "gateway/not_admitted"))
    broken = commit(repo, path, external)
    check = await outline(broken)
    assert not check["passed"] and check["failures"][0].startswith("spec/외부-규칙.md:")
    assert "resolvable pinned contract-id/pointer" in check["failures"][0]
    result = await readiness()
    assert not result["ready"] and result["criterion_failures"]["gate-structure"] == check["failures"]

    put(repo, external, original)
    page = "demo/spec/Outline.md"
    before_page = (repo / page).read_text(encoding="utf-8")
    put(repo, page, before_page.replace("- [외부 규칙](외부-규칙.md): 외부 계약 규칙을 확인합니다.\n", ""))
    unreachable = commit(repo, page, external)
    assert (await outline(unreachable))["failures"] == [
        "spec/Outline.md: must link to 외부-규칙.md",
        "spec/외부-규칙.md: not reachable from spec/Outline.md",
    ]

    # Uncited Outline chapter (2장) fails rule b; rule d in feature files is checked at readiness,
    # while rule d in shared files (용어.md) is checked at outline too.
    put(repo, page, before_page.replace("## 이번 버전의 범위", "## 2. 승인\n\n기능 1이 아침에 승인합니다.\n\n## 이번 버전의 범위"))
    rule_path = "demo/spec/features/1-auth/기준/기준-1-01-승인-시간.md"
    put(repo, rule_path, rule_doc("기준-1-01", "승인 시간", "아침에 승인합니다.", code_names=("start_at",)))
    put(repo, path, text + "\n[승인](기준/기준-1-01-승인-시간.md)합니다.\n\n`start_at`을 기록합니다.\n")
    uncovered = commit(repo, "demo/spec")
    checked = await outline(uncovered)
    assert not checked["passed"] and len(checked["failures"]) == 1
    assert "Outline 2장" in checked["failures"][0] and "spec/Outline.md:" in checked["failures"][0]
    result = await readiness()
    assert not result["ready"]
    assert any("Link to 기준-1-01" in p for p in result["criterion_failures"]["gate-structure"])
    assert any("Outline 2장" in p for p in result["criterion_failures"]["gate-structure"])
    ontology = "demo/spec/용어.md"
    put(repo, ontology, (repo / ontology).read_text(encoding="utf-8") + "\n`start_at`은 승인 시각입니다.\n")
    shared = (await outline(commit(repo, ontology)))["failures"]
    assert len(shared) == 2 and any("spec/용어.md:" in p and "Link to 기준-1-01" in p for p in shared)


@pytest.mark.asyncio
async def test_changed_contract_pin_reopens_only_users_of_changed_x(tmp_path, monkeypatch):
    root, pin = pin_repository(tmp_path)
    monkeypatch.setattr(config, "repo_root", lambda: root)
    repo = project(tmp_path, ["auth", "search"], approval="")
    add_external(repo)
    direction(repo, "D-2", "outline_approve", "confirmed")
    base = git(repo, "rev-parse", "HEAD")
    candidates = [{"feature": fid, "branch": f"fixture/{fid}", "verified_commit": base} for fid in ("auth", "search")]
    for row in candidates:
        git(repo, "branch", row["branch"], base)
    merged = await merge_passed_features_activity(MergePassedFeaturesInput(
        str(repo), "demo", 1, candidates, base_commit=base, contract_references=pin,
    ))
    assert merged["merged"] == ["auth", "search"]
    legacy_cycle(repo, 1, "D-2", merged=merged["merged"], features={row["feature"]: {
        "result": "pass", "reviews": 1, "findings": [], "branch": row["branch"], "commit": base,
        "verified_commit": base, "workflow_id": f"pf-demo-1-f-{row['feature']}", "basis": merged["bases"][row["feature"]],
    } for row in candidates})

    async def reuse(references):
        return await prepare_spec_cycle(PrepareCycleInput(str(repo), "demo", 2, "D-2", contract_references=references),
                                        root=root)

    assert (await reuse(pin))["valid_passed_features"] == ["auth", "search"]
    ctx = await spec_feature_nodes.load_context({"project": "demo", "feature": "auth", "worktree": str(repo),
                                                 "base_commit": base, "graph_contract_references": pin}, root=root)
    assert "\n3" in ctx.graph_files["nodes/X-1.md"]
    assert "다시 보냅니다." in ctx.graph_files["nodes/X-1.md"]
    assert "- X-1: gateway/retry" in ctx.graph_files["outline.md"]
    put(root, "contract.json", '{"rules":{"retry":3,"rate":99},"not_admitted":true}')
    commit(root, "contract.json")
    assert (await reuse(spec_references.pin_contract_references(root, "demo")))["valid_passed_features"] == ["auth", "search"]
    put(root, "contract.json", '{"rules":{"retry":5,"rate":99},"not_admitted":true}')
    commit(root, "contract.json")
    changed = await reuse(spec_references.pin_contract_references(root, "demo"))
    assert changed["valid_passed_features"] == ["search"] and changed["verify_scope"] == ["auth"]
    assert not changed["detail_scope"]
    assert (await reuse(pin))["valid_passed_features"] == ["auth", "search"]  # does not consult moving main
    external = "demo/spec/외부-규칙.md"
    put(repo, external, (repo / external).read_text(encoding="utf-8").replace("다시 보냅니다.", "재시도합니다."))
    commit(repo, external)
    assert (await reuse(pin))["valid_passed_features"] == ["search"]


@pytest.mark.asyncio
@pytest.mark.parametrize("page_problem", [False, True])
async def test_prepare_routes_shared_graph_problems_but_does_not_repair_the_owner_page(tmp_path, page_problem):
    root, pin = pin_repository(tmp_path)
    repo = project(tmp_path, ["auth"], approval="")
    if page_problem:
        names = ["Outline.md"]
    else:
        add_external(repo)
        names = ["용어.md", "외부-규칙.md"]
    for name in names:
        path = f"demo/spec/{name}"
        put(repo, path, (repo / path).read_text(encoding="utf-8") + "\n[깨진 연결](missing.md)\n")
    commit(repo, "demo/spec")
    direction(repo, "D-2", "outline_approve", "confirmed")
    plan = await prepare_spec_cycle(PrepareCycleInput(str(repo), "demo", 1, "D-2", mode="full", contract_references=pin),
                                    root=root)
    if page_problem:
        assert plan["owner_graph_failures"][0].startswith("spec/Outline.md:") and "graph_repairs" not in plan
    else:
        assert set(plan["graph_repairs"]) == {f"spec/{name}" for name in names}
        assert not plan["shared_directions"]
