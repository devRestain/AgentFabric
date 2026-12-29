"""Targeted tests for scoped Outline, PrepareCycle, Commit, and IntegratedReview activities."""

from __future__ import annotations

from hashlib import sha256
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from productforge import source_pin, spec_layout, spec_scope, specs
from productforge.config import results_dir
from productforge.gate import spec_digest
from productforge.git_ops import head_commit
from productforge.spec_feature_graph import (
    CommitV2SpecInput,
    IntegratedReviewActivityInput,
    OutlineActivityInput,
    PrepareCycleInput,
)
from productforge.spec_v2_activities import (
    commit_v2_spec_activity,
    commit_v2_spec_changes,
    outline_activity,
    prepare_spec_cycle,
    prepare_spec_cycle_activity,
    run_integrated_review,
    run_outline,
)
from spec_tree import req_doc
from test_spec_v2_activities import _init_v2_specs_repo


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def _with_scope(obj: Any, scope: dict[str, Any]) -> Any:
    """Attach optional scope dict compatible before and after graph dataclass merge."""
    obj.scope = scope
    if isinstance(obj, OutlineActivityInput):
        obj.admitted_commit = scope["base_commit"].lower()
    return obj


def _make_merged_feature_pass(
    repo: Path,
    *,
    project: str = "demo",
    fid: str,
    content: str,
    message: str,
) -> str:
    """Create a real feature branch commit merged into the integration branch and return its verified SHA."""
    base = _git(repo, "rev-parse", "HEAD")
    branch = f"wt/{project}/{fid}-pass"
    _git(repo, "checkout", "-b", branch, base)
    layout = spec_layout.from_project_dir(repo / project)
    rel = f"{project}/spec/{layout.by_id[fid].req_files[0]}"
    (repo / rel).write_text(content, encoding="utf-8")
    _git(repo, "add", rel)
    _git(repo, "commit", "-m", message)
    verified_sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", project)
    _git(repo, "merge", "--no-ff", "-m", f"merge {fid}", verified_sha)
    return verified_sha


def _write_cycle_record(
    repo: Path,
    *,
    project: str = "demo",
    cycle: int,
    approval: str,
    base_commit: str,
    final_commit: str,
    features: dict[str, dict[str, Any]],
    merged: list[str],
    integrated_findings: list[dict[str, Any]] | None = None,
    source: dict[str, Any] | None = None,
    decision: str = "continue",
    stop_reason: str = "",
) -> None:
    from productforge import specs

    record = {
        "cycle": cycle,
        "workflow_id": f"pf-{project}-c{cycle}",
        "base_commit": base_commit,
        "final_commit": final_commit,
        "outline_approval": approval,
        "inputs": {
            "carried_from": "",
            "findings": [],
            "adjustments": [],
            **({"source": source} if source else {}),
        },
        "detail": {
            "commit": base_commit,
            "changed_features": list(merged),
            "outline_proposals": [],
            "scope": list(merged),
            "skipped": not merged,
        },
        "features": features,
        "merged": merged,
        "integrated": {
            "verdict": "fail" if integrated_findings else "pass",
            "digest": spec_digest(repo / project),
            "findings": integrated_findings or [],
        },
        "gate": {"ready": False, "failures": ["pending"]},
        "questions": [],
        "decision": decision,
        "stop_reason": stop_reason,
        "summary": "테스트 사이클 기록입니다.",
    }
    rel = f"{project}/cycles/C-{cycle}.md"
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        specs.render_cycle_record(record, date="2026-12-07T00:00:00Z"),
        encoding="utf-8",
    )
    _git(repo, "add", rel)
    _git(repo, "commit", "-m", f"record cycle {cycle}")


def _compute_feature_basis(repo: Path, project: str, fid: str, *, source_commit: str = "",
                           evidence: list[str] | None = None, old_basis: bool = False) -> str:
    from productforge import spec_graph, specs

    project_dir = repo / project
    files = dict(specs._snapshot(project_dir))
    if old_basis:
        return "sha256:" + sha256(f"evidence-set-v1:{fid}:{source_commit}".encode()).hexdigest()
    return spec_scope.basis_digest(feature_basis=spec_graph.feature_basis(spec_graph.build(files), fid),
                                   decisions={}, source_commit=source_commit, evidence=evidence or [])


@pytest.mark.asyncio
async def test_scoped_outline_rejects_bad_base_ranges_and_symlinks_before_provider(
    tmp_path: Path, fake_hc_cls: type[Any]
) -> None:
    wt = _init_v2_specs_repo(tmp_path / "specs-wt")
    base_sha = await head_commit(wt)
    root = tmp_path / "repo"

    # 1. micro mode rejected before opening provider.
    hc = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"})
    with pytest.raises(ValueError, match="focused"):
        await run_outline(
            _with_scope(
                OutlineActivityInput("wf-o-micro", "demo", str(wt), round=1, attempt=1, directions=["D-1"]),
                {
                    "mode": "micro",
                    "base_commit": base_sha,
                    "edits": [{"path": "spec/features/1-auth/REQ-100-auth-기본-동작.md", "start": 1, "end": 2, "issue": "수정"}],
                    "verify": {"auth": "확인"},
                },
            ),
            hc=hc,
            root=root,
        )
    assert hc.launched == []

    # 2. Out-of-range span rejected before opening provider.
    with pytest.raises(ValueError, match="out of range"):
        await run_outline(
            _with_scope(
                OutlineActivityInput("wf-o-range", "demo", str(wt), round=1, attempt=1, directions=["D-1"]),
                {
                    "mode": "focused",
                    "base_commit": base_sha,
                    "edits": [{"path": "spec/Outline.md", "start": 1, "end": 999, "issue": "범위 초과"}],
                    "verify": {"auth": "확인"},
                },
            ),
            hc=hc,
            root=root,
        )
    assert hc.launched == []

    # 3. Dirty worktree rejected before opening provider.
    (wt / "demo" / "spec" / "Outline.md").write_text("# dirty\n", encoding="utf-8")
    with pytest.raises(ValueError, match="uncommitted changes"):
        await run_outline(
            _with_scope(
                OutlineActivityInput("wf-o-dirty", "demo", str(wt), round=1, attempt=1, directions=["D-1"]),
                {
                    "mode": "focused",
                    "base_commit": base_sha,
                    "edits": [{"path": "spec/Outline.md", "start": 1, "end": 2, "issue": "dirty check"}],
                    "verify": {"auth": "확인"},
                },
            ),
            hc=hc,
            root=root,
        )
    assert hc.launched == []
    _git(wt, "checkout", "--", "demo/spec/Outline.md")

    # 4. Symlink committed at base_commit rejected before opening provider.
    link_target = tmp_path / "outside.md"
    link_target.write_text("# outside\n", encoding="utf-8")
    (wt / "demo" / "spec" / "용어.md").unlink()
    os.symlink(link_target, wt / "demo" / "spec" / "용어.md")
    _git(wt, "add", "demo/spec/용어.md")
    _git(wt, "commit", "-m", "symlink ontology")
    sym_sha = await head_commit(wt)
    with pytest.raises(ValueError, match="committed regular file"):
        await run_outline(
            _with_scope(
                OutlineActivityInput("wf-o-sym", "demo", str(wt), round=1, attempt=1, directions=["D-1"]),
                {
                    "mode": "focused",
                    "base_commit": sym_sha,
                    "edits": [{"path": "spec/용어.md", "start": 1, "end": 1, "issue": "심볼릭 링크"}],
                    "verify": {"auth": "확인"},
                },
            ),
            hc=hc,
            root=root,
        )
    assert hc.launched == []


@pytest.mark.asyncio
async def test_scoped_outline_prompt_cumulative_commit_and_corrective_retry(
    tmp_path: Path, fake_hc_cls: type[Any]
) -> None:
    wt = _init_v2_specs_repo(tmp_path / "specs-wt")
    base_sha = await head_commit(wt)
    root = tmp_path / "repo"

    term_lines = (wt / "demo" / "spec" / "용어.md").read_text(encoding="utf-8").splitlines(keepends=True)
    term_line_idx = next(
        idx for idx, line in enumerate(term_lines, start=1) if "한 가지 일" in line
    )
    scope = {
        "mode": "focused",
        "base_commit": base_sha.upper(),
        "edits": [
            {
                "path": "spec/용어.md",
                "start": term_line_idx,
                "end": term_line_idx,
                "issue": "기능 용어 설명 명확화",
            }
        ],
        "verify": {"auth": "공통 용어 변경 확인"},
    }

    outline_res_dir = results_dir("wf-scoped-outline", root=root)

    def on_outline_send(hc: Any, pane: str, text: str) -> None:
        lines = (wt / "demo" / "spec" / "용어.md").read_text(encoding="utf-8").splitlines(keepends=True)
        lines[term_line_idx - 1] = "| 기능 | 한 가지 독립적인 일 | 피처 | 여러 기능을 조합함 | `feature` |\n"
        (wt / "demo" / "spec" / "용어.md").write_text("".join(lines), encoding="utf-8")
        (outline_res_dir / "outline_r1.json").write_text(
            json.dumps(
                {
                    "summary": "용어 설명을 계획 범위 내에만 반영했습니다.",
                    "files": ["demo/spec/용어.md"],
                    "needs_human": False,
                    "questions": [],
                    "directives_applied": [{"directive": "D-1/D1", "applied": True, "note": "반영"}],
                    "proposals": [],
                }
            ),
            encoding="utf-8",
        )

    hc1 = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"}, on_send=on_outline_send)
    await run_outline(
        _with_scope(
            OutlineActivityInput("wf-scoped-outline", "demo", str(wt), round=1, attempt=1, directions=["D-1"]),
            scope,
        ),
        hc=hc1,
        root=root,
    )
    prompt = (
        root / "States" / "Operations" / "productforge" / "runs" / "wf-scoped-outline" / "prompts" / "outline_r1.md"
    ).read_text(encoding="utf-8")
    assert "Scoped Edit Plan" in prompt
    assert "edit ONLY files under" not in prompt
    assert "Write or revise the index, the shared contracts" not in prompt

    # Attempt 1 commit succeeds under scope.
    c1 = await commit_v2_spec_changes(
        wt, "demo", mode="outline", node="outline", round_num=1, scope=scope
    )
    assert c1["committed"] is True

    # Attempt 2 (corrective retry) accepts own prior attempt commit ancestry!
    def on_fix_send(hc: Any, pane: str, text: str) -> None:
        lines = (wt / "demo" / "spec" / "용어.md").read_text(encoding="utf-8").splitlines(keepends=True)
        lines[term_line_idx - 1] = "| 기능 | 한 가지 명확한 일 | 피처 | 여러 기능을 조합함 | `feature` |\n"
        (wt / "demo" / "spec" / "용어.md").write_text("".join(lines), encoding="utf-8")
        (outline_res_dir / "outline-fix_r1.json").write_text(
            json.dumps(
                {
                    "summary": "보완 용어 설명을 범위 내에 반영했습니다.",
                    "files": ["demo/spec/용어.md"],
                    "needs_human": False,
                    "questions": [],
                    "directives_applied": [{"directive": "D-1/D1", "applied": True, "note": "수정"}],
                    "proposals": [],
                }
            ),
            encoding="utf-8",
        )

    hc2 = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"}, on_send=on_fix_send)
    await run_outline(
        _with_scope(
            OutlineActivityInput(
                "wf-scoped-outline", "demo", str(wt), round=1, attempt=2,
                directions=["D-1"], prior_failures=["link check"],
            ),
            scope,
        ),
        hc=hc2,
        root=root,
    )
    c2 = await commit_v2_spec_changes(
        wt, "demo", mode="outline", node="outline-fix", round_num=1, scope=scope
    )
    assert c2["committed"] is True

    # Reject mode change on scoped file.
    os.chmod(wt / "demo" / "spec" / "용어.md", 0o755)
    with pytest.raises(ValueError, match="mode"):
        await commit_v2_spec_changes(
            wt, "demo", mode="outline", node="outline-fix", round_num=1, scope=scope
        )
    os.chmod(wt / "demo" / "spec" / "용어.md", 0o644)

    # Reject out-of-span edit on cumulative check against scope.base_commit.
    lines = (wt / "demo" / "spec" / "용어.md").read_text(encoding="utf-8").splitlines(keepends=True)
    lines[0] = "# tampered title\n"
    (wt / "demo" / "spec" / "용어.md").write_text("".join(lines), encoding="utf-8")
    with pytest.raises(ValueError, match="before allowed span"):
        await commit_v2_spec_changes(
            wt, "demo", mode="outline", node="outline-fix", round_num=1, scope=scope
        )
    _git(wt, "checkout", "--", "demo/spec/용어.md")

    # Reject symlink replacement on disk before commit.
    target_outside = tmp_path / "evil.md"
    target_outside.write_text("# evil\n", encoding="utf-8")
    (wt / "demo" / "spec" / "용어.md").unlink()
    os.symlink(target_outside, wt / "demo" / "spec" / "용어.md")
    with pytest.raises(ValueError, match="symlink"):
        await commit_v2_spec_changes(
            wt, "demo", mode="outline", node="outline-fix", round_num=1, scope=scope
        )
    _git(wt, "checkout", "--", "demo/spec/용어.md")

    # Reject unexpected HEAD change during run_outline provider execution.
    move_res_dir = results_dir("wf-scoped-outline-move", root=root)

    def on_head_move(hc: Any, pane: str, text: str) -> None:
        (wt / "demo" / "brief.md").write_text("# moved head\n", encoding="utf-8")
        _git(wt, "add", "demo/brief.md")
        _git(wt, "commit", "-m", "provider moved head")
        (move_res_dir / "outline-fix_r1.json").write_text(
            json.dumps(
                {
                    "summary": "수정",
                    "files": ["demo/spec/용어.md"],
                    "needs_human": False,
                    "questions": [],
                    "directives_applied": [{"directive": "D-1/D1", "applied": True, "note": "ok"}],
                    "proposals": [],
                }
            ),
            encoding="utf-8",
        )

    hc_move = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"}, on_send=on_head_move)
    with pytest.raises(ValueError, match="Git HEAD changed unexpectedly"):
        await run_outline(
            _with_scope(
                OutlineActivityInput(
                    "wf-scoped-outline-move", "demo", str(wt), round=1, attempt=2,
                    directions=["D-1"], prior_failures=["link check"],
                ),
                scope,
            ),
            hc=hc_move,
            root=root,
        )
    _git(wt, "reset", "--hard", "HEAD~1")

    # Reject unexpected non-own Git commit on HEAD.
    (wt / "demo" / "brief.md").write_text("# unexpected\n", encoding="utf-8")
    _git(wt, "add", "demo/brief.md")
    _git(wt, "commit", "-m", "sneaky outside commit")
    with pytest.raises(ValueError, match="Unexpected Git HEAD commit"):
        await commit_v2_spec_changes(
            wt, "demo", mode="outline", node="outline-fix", round_num=1, scope=scope
        )


@pytest.mark.asyncio
async def test_prepare_scoped_cycle_reuses_merged_pass_across_approvals_and_contract_change(
    tmp_path: Path,
) -> None:
    repo = _init_v2_specs_repo(tmp_path / "specs", features=["auth", "search", "billing"])
    root = tmp_path / "root"

    c1_base = await head_commit(repo)
    auth_v = _make_merged_feature_pass(
        repo,
        fid="auth",
        content=req_doc("REQ-100", "auth 기본 동작", "- AC-100-1: 토큰 인증을 수행한다.\n  - Verify: `true`\n"),
        message="pass auth c1",
    )
    search_v = _make_merged_feature_pass(
        repo,
        fid="search",
        content=req_doc("REQ-200", "search 기본 동작", "- AC-200-1: 검색 결과를 반환한다.\n  - Verify: `true`\n"),
        message="pass search c1",
    )
    billing_v = _make_merged_feature_pass(
        repo,
        fid="billing",
        content=req_doc("REQ-300", "billing 기본 동작", "- AC-300-1: 결제를 승인한다.\n  - Verify: `true`\n"),
        message="pass billing c1",
    )
    c1_final = await head_commit(repo)
    _write_cycle_record(
        repo,
        cycle=1,
        approval="D-2",
        base_commit=c1_base,
        final_commit=c1_final,
        features={
            "auth": {
                "result": "pass", "reviews": 1, "findings": [], "branch": "wt/demo/auth-c1",
                "commit": auth_v, "workflow_id": "pf-demo-c1-f-auth",
                "verified_commit": auth_v, "basis": _compute_feature_basis(repo, "demo", "auth"),
            },
            "search": {
                "result": "pass", "reviews": 1, "findings": [], "branch": "wt/demo/search-c1",
                "commit": search_v, "workflow_id": "pf-demo-c1-f-search",
                "verified_commit": search_v, "basis": _compute_feature_basis(repo, "demo", "search"),
            },
            "billing": {
                "result": "pass", "reviews": 1, "findings": [], "branch": "wt/demo/billing-c1",
                "commit": billing_v, "workflow_id": "pf-demo-c1-f-billing",
                "verified_commit": billing_v, "basis": _compute_feature_basis(repo, "demo", "billing"),
            },
        },
        merged=["auth", "search", "billing"],
    )

    # Add a term none of the reviewed features uses and record a new approval.
    terms_path = repo / "demo" / "spec" / "용어.md"
    terms_path.write_text(
        terms_path.read_text(encoding="utf-8").replace(
            "\n\n## 헷갈리기 쉬운 말", "\n| 감사 로그 | 별도 기록을 남깁니다. | | | |\n\n## 헷갈리기 쉬운 말", 1),
        encoding="utf-8",
    )
    (repo / "demo" / "directions" / "D-5.md").write_text(
        "---\nkind: outline_approve\nstatus: confirmed\nrecorded_by: blacksmith\ndate: 2026-12-07T00:01:00Z\n---\n"
        "## User words\n새 개요 승인\n\n## Directives\n",
        encoding="utf-8",
    )
    _git(repo, "add", "demo/spec/용어.md", "demo/directions/D-5.md")
    _git(repo, "commit", "-m", "shared update and D-5 approval")
    pinned_base = await head_commit(repo)

    # Scoped impact plan: edit auth line 8..9, verify auth + search (review-only); billing is out-of-scope unaffected!
    scope = {
        "mode": "focused",
        "base_commit": pinned_base.upper(),
        "edits": [
            {
                "path": "spec/features/1-auth/REQ-100-auth-기본-동작.md",
                "start": 8,
                "end": 9,
                "issue": "공통 감사 로그 규격을 auth에 반영",
            }
        ],
        "verify": {
            "auth": "편집 대상",
            "search": "공통 용어 변경에 따른 읽기 전용 영향 검증",
        },
    }
    prep = await prepare_spec_cycle(
        _with_scope(
            PrepareCycleInput(worktree=str(repo), project="demo", cycle=2, outline_approval="D-5"),
            scope,
        ),
        root=root,
    )
    assert prep["scope"]["base_commit"] == pinned_base
    # Do not dispatch beyond verify list; review-only 'search' has NO Detail!
    assert prep["detail_scope"] == ["auth"]
    assert prep["detail_reasons"] == {"auth": ["공통 감사 로그 규격을 auth에 반영"]}
    assert prep["verify_scope"] == ["auth", "search"]
    # Unlinked shared prose and a new approval do not invalidate billing's basis.
    assert prep["valid_passed_features"] == ["billing"]
    # Historical review_baselines are kept separate from valid_passed_features for in-scope targets too.
    assert prep["review_baselines"] == {
        "auth": auth_v,
        "search": search_v,
        "billing": billing_v,
    }

    # Adding an accepted ADR mapped to billing invalidates billing's reused pass without reopening auth/search.
    from productforge import specs

    specs.write_question(
        repo / "demo",
        {"requirement": "REQ-300", "text": "결제 재시도 횟수는?", "blocking": True, "raised_by": "spec_macro_review"},
        1,
    )
    q_path = repo / "demo" / "questions" / "Q-1.md"
    q_path.write_text(
        q_path.read_text(encoding="utf-8")
        .replace("status: open", "status: answered")
        .replace("answer: null", "answer: 최대 3회"),
        encoding="utf-8",
    )
    (repo / "demo" / "decisions").mkdir(parents=True, exist_ok=True)
    (repo / "demo" / "decisions" / "ADR-1.md").write_text(
        "---\nstatus: accepted\ncontext: 결제 질문\ndecision: 최대 3회\n"
        "consequences: billing 반영\nsource_question: questions/Q-1.md\n---\n# ADR-1: 결제 재시도\n",
        encoding="utf-8",
    )
    _git(repo, "add", "demo/questions/Q-1.md", "demo/decisions/ADR-1.md")
    _git(repo, "commit", "-m", "add billing ADR-1")
    adr_base = await head_commit(repo)
    prep_adr = await prepare_spec_cycle(
        _with_scope(
            PrepareCycleInput(worktree=str(repo), project="demo", cycle=2, outline_approval="D-5"),
            {**scope, "base_commit": adr_base},
        ),
        root=root,
    )
    assert prep_adr["valid_passed_features"] == []
    assert prep_adr["feature_decisions"]["billing"] == ["ADR-1"]
    assert prep_adr["scope_gaps"]["unpassed_features"] == ["billing"]
    _git(repo, "reset", "--hard", pinned_base)

    # Now change billing's REQ band in its feature doc -> billing can no longer be reused across approvals!
    billing_doc = repo / "demo" / "spec" / "features" / "3-billing" / "3-billing.md"
    billing_doc.write_text(billing_doc.read_text(encoding="utf-8").replace("REQ-300..REQ-399", "REQ-500..REQ-599"), encoding="utf-8")
    _git(repo, "add", "demo/spec/features/3-billing/3-billing.md")
    _git(repo, "commit", "-m", "change billing REQ band")
    band_changed_base = await head_commit(repo)
    prep_band = await prepare_spec_cycle(
        _with_scope(
            PrepareCycleInput(worktree=str(repo), project="demo", cycle=2, outline_approval="D-5"),
            {**scope, "base_commit": band_changed_base},
        ),
        root=root,
    )
    assert prep_band["valid_passed_features"] == []
    assert prep_band["scope_gaps"]["unpassed_features"] == ["billing"]


@pytest.mark.parametrize("scoped", [True, False])
@pytest.mark.parametrize("old_basis", [False, True])
@pytest.mark.asyncio
async def test_prepare_cycle_distinguishes_order_from_membership_and_preserves_invalidations(
    tmp_path: Path, scoped: bool, old_basis: bool,
) -> None:
    repo = _init_v2_specs_repo(tmp_path / "specs", features=["auth", "search", "billing"])
    root = tmp_path / "root"
    upstream = tmp_path / "source"
    upstream.mkdir()
    _git(upstream, "init", "-b", "main")
    _git(upstream, "config", "user.name", "test")
    _git(upstream, "config", "user.email", "test@example.invalid")
    (upstream / "src").mkdir()
    a, b, c = "src/a.py", "src/b.py", "src/c.py"
    for path in (a, b, c):
        (upstream / path).write_text(f"# {path}\n", encoding="utf-8")
    _git(upstream, "add", "--", a, b, c)
    _git(upstream, "commit", "-m", "pin source")
    source = {"repo": str(upstream), "commit": _git(upstream, "rev-parse", "HEAD"), "paths": ["src"]}
    base = await head_commit(repo)
    features = {}
    for fid, number in (("auth", 100), ("search", 200), ("billing", 300)):
        sha = _make_merged_feature_pass(
            repo, fid=fid, message=f"pass {fid}",
            content=req_doc(f"REQ-{number}", "상세 동작", f"- AC-{number}-1: 확인한다.\n  - Verify: `true`\n"),
        )
        features[fid] = {"result": "pass", "reviews": 1, "findings": [], "branch": f"wt/demo/{fid}-pass",
                         "commit": sha, "workflow_id": f"pf-demo-c1-f-{fid}", "verified_commit": sha,
                         "basis": _compute_feature_basis(repo, "demo", fid, source_commit=source["commit"],
                                                         evidence=[a, b], old_basis=old_basis)}
        source_pin.update_source_map("demo", fid, source, [a, b], updated_by="first", root=root)
        source_pin.update_source_map("demo", fid, source, [b], updated_by="review", root=root)
    _write_cycle_record(
        repo, cycle=1, approval="D-2", base_commit=base, final_commit=await head_commit(repo),
        features=features, merged=list(features), source=source,
        integrated_findings=[{"level": "detail", "feature": "billing", "severity": "medium",
                              "requirement": "REQ-300", "text": "결제 검증 기준을 보완한다."}],
    )
    scope = {"mode": "focused", "base_commit": await head_commit(repo), "edits": [], "verify": {"billing": "지적 확인"}}
    params = PrepareCycleInput(worktree=str(repo), project="demo", cycle=2, outline_approval="D-2",
                               source=source, scope=scope if scoped else {})
    prep = await prepare_spec_cycle(params, root=root)
    assert prep["evidence"]["auth"] == [b, a]
    assert prep["valid_passed_features"] == ([] if old_basis else ["auth", "search"])
    if old_basis:
        assert prep["verify_scope"] == (["billing"] if scoped else list(features))
        return
    assert prep["verify_scope"] == ["billing"]  # The integrated finding still defeats the historical pass.

    source_pin.update_source_map("demo", "auth", source, [c], updated_by="new", root=root)
    prep = await prepare_spec_cycle(params, root=root)
    assert prep["valid_passed_features"] == ["search"]
    if scoped:
        assert prep["verify_scope"] == ["billing"]  # No unapproved child may be added.
        assert prep["scope_gaps"]["unpassed_features"] == ["auth"]
    else:
        assert prep["verify_scope"] == ["auth", "billing"]


@pytest.mark.asyncio
async def test_prepare_scoped_rejects_unavailable_baseline_legacy_upgrade_and_suppresses_carry(
    tmp_path: Path,
) -> None:
    repo = _init_v2_specs_repo(tmp_path / "specs", features=["auth", "search", "billing"])
    root = tmp_path / "root"
    c1_base = await head_commit(repo)

    # Record C-1 where:
    # - auth has a legacy pass (basis="", verified_commit="") -> NO baseline, NO legacy upgrade!
    # - search has a real merged verified SHA + basis, PLUS an unscheduled carried finding & AC gap on billing.
    search_v = _make_merged_feature_pass(
        repo,
        fid="search",
        content=req_doc("REQ-200", "search 기본 동작", "- AC-200-1: 검색 결과를 반환한다.\n  - Verify: `true`\n"),
        message="pass search c1",
    )
    # Give billing an AC/Verify gap (REQ without AC) and an unscheduled carried finding.
    (repo / "demo" / "spec" / "features" / "3-billing" / "REQ-300-billing-기본-동작.md").write_text(
        req_doc("REQ-300", "billing 미완성", "아직 기준 없음.\n"),
        encoding="utf-8",
    )
    _git(repo, "add", "demo/spec/features/3-billing/REQ-300-billing-기본-동작.md")
    _git(repo, "commit", "-m", "billing ac gap")
    c1_final = await head_commit(repo)
    _write_cycle_record(
        repo,
        cycle=1,
        approval="D-2",
        base_commit=c1_base,
        final_commit=c1_final,
        features={
            "auth": {
                "result": "pass", "reviews": 1, "findings": [], "branch": "wt/demo/auth-c1",
                "commit": "", "workflow_id": "pf-demo-c1-f-auth",
            },
            "search": {
                "result": "pass", "reviews": 1, "findings": [], "branch": "wt/demo/search-c1",
                "commit": search_v, "workflow_id": "pf-demo-c1-f-search",
                "verified_commit": search_v, "basis": _compute_feature_basis(repo, "demo", "search"),
            },
            "billing": {
                "result": "needs_human", "reviews": 1,
                "findings": [{"severity": "high", "requirement": "REQ-300", "text": "비승인 과거 지적"}],
                "branch": "wt/demo/billing-c1", "commit": "", "workflow_id": "pf-demo-c1-f-billing",
            },
        },
        merged=["auth", "search"],
        integrated_findings=[
            {"level": "detail", "feature": "search", "severity": "medium", "requirement": "REQ-200", "text": "검색 응답 포맷 확인"}
        ],
    )
    # Change shared contract text.
    (repo / "demo" / "spec" / "용어.md").write_text(
        (repo / "demo" / "spec" / "용어.md").read_text(encoding="utf-8") + "\n- 응답: JSON\n",
        encoding="utf-8",
    )
    _git(repo, "add", "demo/spec/용어.md")
    _git(repo, "commit", "-m", "update ontology")
    base_sha = await head_commit(repo)

    # 1. Diff-only scoped target 'auth' without a historical passing merged verified SHA MUST reject rather than widen.
    with pytest.raises(ValueError, match="verified SHA baseline"):
        await prepare_spec_cycle(
            _with_scope(
                PrepareCycleInput(worktree=str(repo), project="demo", cycle=2, outline_approval="D-2"),
                {
                    "mode": "focused",
                    "base_commit": base_sha,
                    "edits": [],
                    "verify": {"auth": "baseline missing check"},
                },
            ),
            root=root,
        )

    # 2. Scoped edit on shared file (spec/Outline.md) in cycle is rejected.
    with pytest.raises(ValueError, match="spec/features/"):
        await prepare_spec_cycle(
            _with_scope(
                PrepareCycleInput(worktree=str(repo), project="demo", cycle=2, outline_approval="D-2"),
                {
                    "mode": "focused",
                    "base_commit": base_sha,
                    "edits": [{"path": "spec/Outline.md", "start": 1, "end": 1, "issue": "금지된 공유 편집"}],
                    "verify": {"search": "검증"},
                },
            ),
            root=root,
        )

    # 3. Micro target on 'search' (which HAS historical passing merged verified SHA even after integrated detail finding):
    #    - Suppresses unrelated carry from child input (plan issues as truth)
    #    - Records billing AC gap & carried finding in scope_gaps without launching billing
    #    - Refuses legacy-basis upgrade for 'auth' when shared ontology changed!
    micro_scope = {
        "mode": "micro",
        "base_commit": base_sha,
        "edits": [
            {
                "path": "spec/features/2-search/REQ-200-search-기본-동작.md",
                "start": 8,
                "end": 9,
                "issue": "계획된 검색 응답 형식 보완",
            }
        ],
        "verify": {"search": "단일 기능 마이크로 수정"},
    }
    prep = await prepare_spec_cycle(
        _with_scope(
            PrepareCycleInput(worktree=str(repo), project="demo", cycle=2, outline_approval="D-2"),
            micro_scope,
        ),
        root=root,
    )
    assert prep["detail_scope"] == ["search"]
    assert prep["verify_scope"] == ["search"]
    assert prep["carried_findings"] == []
    assert prep["excluded_findings"] == 2
    assert prep["review_baselines"] == {"search": search_v}
    # Legacy pass 'auth' without basis MUST NOT be upgraded when shared ontology changed!
    assert prep["valid_passed_features"] == []
    assert "billing" in prep["scope_gaps"]["ac_gaps"]
    assert "billing" in prep["scope_gaps"]["carried_findings"]


@pytest.mark.asyncio
async def test_scoped_integrated_review_narrows_prompt_and_retains_digest_checks(
    tmp_path: Path, fake_hc_cls: type[Any]
) -> None:
    repo = _init_v2_specs_repo(tmp_path / "specs", features=["auth", "search", "billing"])
    base_sha = await head_commit(repo)
    root = tmp_path / "repo"

    auth_dir = repo / "demo" / "spec" / "features" / "1-auth"
    (auth_dir / "REQ-100-auth-기본-동작.md").write_text(
        req_doc("REQ-100", "토큰 발급", "- AC-100-1: 유효한 토큰을 발급한다.\n  - Verify: `true`\n"),
        encoding="utf-8",
    )
    (auth_dir / "REQ-101-토큰-만료.md").write_text(
        req_doc("REQ-101", "토큰 만료", "- AC-101-1: 1시간 후 만료된다.\n  - Verify: `true`\n"),
        encoding="utf-8",
    )
    (auth_dir / "1-auth.md").write_text(
        (auth_dir / "1-auth.md").read_text(encoding="utf-8") + "- [REQ-101: 토큰 만료](REQ-101-토큰-만료.md)\n",
        encoding="utf-8",
    )
    _git(repo, "add", "demo/spec/features/1-auth")
    _git(repo, "commit", "-m", "update auth")
    review_sha = await head_commit(repo)
    expected_digest = spec_digest(repo / "demo")

    res_dir = results_dir("wf-scoped-int", root=root)

    def on_int(hc: Any, pane: str, text: str) -> None:
        digest_to_write = "sha256:" + "0" * 64 if len(hc.sent) == 1 else expected_digest
        (res_dir / "scoped_integrated_review_r2.json").write_text(
            json.dumps(
                {
                    "summary": "범위 내 통합 검토를 통과했습니다.",
                    "verdict": "pass",
                    "digest": digest_to_write,
                    "findings": [],
                }
            ),
            encoding="utf-8",
        )

    scope = {
        "mode": "focused",
        "base_commit": base_sha,
        "edits": [
            {
                "path": "spec/features/1-auth/REQ-101-토큰-만료.md",
                "start": 8,
                "end": 9,
                "issue": "토큰 만료 시간을 1시간으로 명시",
            }
        ],
        "verify": {
            "auth": "토큰 만료 수정 확인",
            "search": "만료 토큰 거부 인터페이스 확인",
        },
    }
    hc = fake_hc_cls(boot_status={"app": "claude", "state": "idle"}, on_send=on_int)
    out = await run_integrated_review(
        _with_scope(
            IntegratedReviewActivityInput(
                workflow_id="wf-scoped-int",
                project="demo",
                worktree=str(repo),
                cycle=2,
                digest=expected_digest,
                commit=review_sha,
                feature_summary={
                    "auth": {"result": "pass"},
                    "search": {"result": "pass"},
                    "billing": {"result": "pass"},
                },
                merged=["auth"],
            ),
            scope,
        ),
        hc=hc,
        root=root,
    )
    assert len(hc.sent) == 2  # wrong digest still triggers corrective prompt
    assert out["digest"] == expected_digest

    prompt = (
        root / "States" / "Operations" / "productforge" / "runs" / "wf-scoped-int" / "prompts" / "scoped_integrated_review_r2.md"
    ).read_text(encoding="utf-8")
    assert "Scoped Integrated Specification Review" in prompt
    assert "REQ-101" in prompt
    assert "토큰 만료 시간을 1시간으로 명시" in prompt
    assert "만료 토큰 거부 인터페이스 확인" in prompt
    from stub_spec_review import review_data

    data = review_data(prompt)
    assert "billing" not in data["feature_results"] and "billing" not in data["features"]


def _pass_state(fid: str, verified: str, basis: str) -> dict[str, Any]:
    return {
        "result": "pass", "reviews": 1, "findings": [], "branch": f"wt/demo/{fid}-c1",
        "commit": verified, "workflow_id": f"pf-demo-c1-f-{fid}", "verified_commit": verified, "basis": basis,
    }


@pytest.mark.asyncio
async def test_scoped_cycle_targets_documents_of_a_feature_directory(
    tmp_path: Path, fake_hc_cls: type[Any]
) -> None:
    repo = _init_v2_specs_repo(tmp_path / "specs")
    root = tmp_path / "repo"
    # Add a second REQ to auth and search so an overview edit keeps both REQs in review.
    for idx, (fid, num) in enumerate((("auth", 101), ("search", 201)), 1):
        fdir = repo / "demo" / "spec" / "features" / f"{idx}-{fid}"
        (fdir / f"REQ-{num}-둘째-요구.md").write_text(
            req_doc(f"REQ-{num}", "둘째 요구", f"- AC-{num}-1: 정상입니다.\n  - Verify: `true`\n"),
            encoding="utf-8",
        )
        doc = fdir / f"{idx}-{fid}.md"
        doc.write_text(doc.read_text(encoding="utf-8") + f"- [REQ-{num}: 둘째 요구](REQ-{num}-둘째-요구.md)\n", encoding="utf-8")
    _git(repo, "add", "demo/spec")
    _git(repo, "commit", "-m", "add second reqs")
    overview = repo / "demo" / "spec" / "features" / "1-auth" / "1-auth.md"
    base = await head_commit(repo)
    verified = {
        fid: _make_merged_feature_pass(
            repo, fid=fid, message=f"pass {fid}",
            content=req_doc(f"REQ-{number}", "첫 요구", f"- AC-{number}-1: 정상입니다.\n  - Verify: `true`\n"),
        )
        for fid, number in (("auth", 100), ("search", 200))
    }
    _write_cycle_record(
        repo, cycle=1, approval="D-2", base_commit=base, final_commit=await head_commit(repo),
        features={fid: _pass_state(fid, sha, _compute_feature_basis(repo, "demo", fid)) for fid, sha in verified.items()},
        merged=["auth", "search"],
    )
    pinned = await head_commit(repo)
    overview_lines = overview.read_text(encoding="utf-8").splitlines(keepends=True)
    summary_line = next(i for i, line in enumerate(overview_lines, 1) if "맡습니다." in line)
    scope = {
        "mode": "focused", "base_commit": pinned,
        "edits": [{"path": "spec/features/1-auth/1-auth.md", "start": summary_line, "end": summary_line, "issue": "개요를 쉽게"}],
        "verify": {"auth": "개요 수정 확인"},
    }
    prep = await prepare_spec_cycle(
        _with_scope(PrepareCycleInput(str(repo), "demo", 2, "D-2"), scope), root=root
    )
    assert prep["detail_scope"] == prep["verify_scope"] == ["auth"]
    assert prep["valid_passed_features"] == ["search"]
    assert prep["review_baselines"] == verified

    # The commit check allows the planned span of the planned document only.
    lines = overview.read_text(encoding="utf-8").splitlines(keepends=True)
    lines[summary_line - 1] = "로그인을 쉽게 설명합니다.\n"
    overview.write_text("".join(lines), encoding="utf-8")
    done = await commit_v2_spec_changes(
        repo, "demo", mode="detail", node="detail", round_num=2, base_commit=pinned, scope=scope
    )
    assert done["committed"] is True and done["changed_features"] == ["auth"]

    # An overview edit cannot be placed in one REQ, so the review keeps all of the feature's REQs.
    digest = spec_digest(repo / "demo")
    result_dir = results_dir("wf-feature-dir-int", root=root)

    def on_review(hc: Any, pane: str, text: str) -> None:
        (result_dir / "scoped_integrated_review_r2.json").write_text(
            json.dumps({"summary": "통과했습니다.", "verdict": "pass", "digest": digest, "findings": []}),
            encoding="utf-8",
        )

    await run_integrated_review(
        _with_scope(
            IntegratedReviewActivityInput(
                "wf-feature-dir-int", "demo", str(repo), 2, digest, done["commit"], merged=["auth"]
            ),
            scope,
        ),
        hc=fake_hc_cls(boot_status={"app": "claude", "state": "idle"}, on_send=on_review),
        root=root,
    )
    prompt = (
        root / "States" / "Operations" / "productforge" / "runs" / "wf-feature-dir-int" / "prompts"
        / "scoped_integrated_review_r2.md"
    ).read_text(encoding="utf-8")
    from stub_spec_review import review_data

    assert review_data(prompt)["scoped_target"]["selected_requirements"]["auth"]["selected_requirements"] == ["REQ-100", "REQ-101"]

    # Shared documents are still no cycle target.
    with pytest.raises(ValueError, match="spec/features/"):
        await prepare_spec_cycle(
            _with_scope(
                PrepareCycleInput(str(repo), "demo", 3, "D-2"),
                {"mode": "focused", "base_commit": await head_commit(repo), "verify": {"auth": "확인"},
                 "edits": [{"path": "spec/Outline.md", "start": 1, "end": 1, "issue": "공유 편집"}]},
            ),
            root=root,
        )


@pytest.mark.asyncio
async def test_scoped_outline_prompt_names_the_spec_paths(
    tmp_path: Path, fake_hc_cls: type[Any]
) -> None:
    repo = _init_v2_specs_repo(tmp_path / "specs")
    root = tmp_path / "repo"
    result_dir = results_dir("wf-scoped-outline-paths", root=root)

    def on_send(hc: Any, pane: str, text: str) -> None:
        (result_dir / "outline_r1.json").write_text(
            json.dumps({"summary": "확인했습니다.", "files": ["demo/spec/Outline.md"], "needs_human": False,
                        "questions": [], "directives_applied": [], "proposals": []}),
            encoding="utf-8",
        )

    await run_outline(
        _with_scope(
            OutlineActivityInput("wf-scoped-outline-paths", "demo", str(repo), round=1, attempt=1),
            {"mode": "focused", "base_commit": await head_commit(repo), "verify": {"auth": "확인"},
             "edits": [{"path": "spec/Outline.md", "start": 4, "end": 4, "issue": "제목 정리"}]},
        ),
        hc=fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"}, on_send=on_send),
        root=root,
    )
    prompt = (
        root / "States" / "Operations" / "productforge" / "runs" / "wf-scoped-outline-paths" / "prompts"
        / "outline_r1.md"
    ).read_text(encoding="utf-8")
    for token in ("`Outline.md`", "`용어.md`", "`외부-규칙.md`", "`features/<n>-<이름>/<n>-<이름>.md`",
                  "`features/<n>-<이름>/REQ-<m>-<이름>.md`", "`features/<n>-<이름>/기준/기준-<n>-<nn>-<이름>.md`",
                  "`pf-spec-author`", "`pf-spec-graph`", "Scoped Edit Plan"):
        assert token in prompt, token
    assert "### A. Write for two readers" not in prompt


@pytest.mark.asyncio
async def test_a_pass_from_a_commit_without_an_outline_is_no_reusable_baseline(tmp_path: Path) -> None:
    """History may hold commits from before the four-level Outline existed; they are read, never reused, never an error."""
    repo = _init_v2_specs_repo(tmp_path / "specs", features=["auth", "search"])
    current = {path.relative_to(repo / "demo/spec"): path.read_bytes()
               for path in (repo / "demo/spec").rglob("*") if path.is_file()}
    _git(repo, "rm", "-rq", "demo/spec")
    for name in ("draft.md", "용어.md", "features/auth.md", "features/search.md"):
        path = repo / "demo/spec" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# 옛 문서\n\n옛 규칙\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "old tree")
    old = await head_commit(repo)
    passed = {"result": "pass", "reviews": 1, "findings": [], "workflow_id": "pf-demo-c1-f", "commit": old,
              "verified_commit": old, "basis": "sha256:" + "0" * 64}
    _write_cycle_record(repo, cycle=1, approval="D-2", base_commit=old, final_commit=old,
                        features={fid: {**passed, "branch": f"wt/demo/{fid}-c1"} for fid in ("auth", "search")},
                        merged=["auth", "search"])
    _git(repo, "rm", "-rq", "demo/spec")
    for name, data in current.items():
        path = repo / "demo/spec" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "four-level tree")
    base = await head_commit(repo)

    params = PrepareCycleInput(worktree=str(repo), project="demo", cycle=2, outline_approval="D-2")
    prep = await prepare_spec_cycle(params, root=tmp_path / "root")
    assert prep["valid_passed_features"] == [] and prep["review_baselines"] == {}
    assert prep["verify_scope"] == ["auth", "search"]
    scope = {"mode": "focused", "base_commit": base, "edits": [], "verify": {"auth": "다시 확인"}}
    with pytest.raises(ValueError, match="verified SHA baseline"):
        await prepare_spec_cycle(_with_scope(params, scope), root=tmp_path / "root")
