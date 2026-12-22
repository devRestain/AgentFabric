"""Unit tests for revision 2 provider activities, prompts, git helpers, and W1 bridges."""

from __future__ import annotations

import json
import subprocess
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from temporalio.common import RetryPolicy

from productforge import spec_v2_activities as v2act
from productforge import specs
from productforge.config import results_dir, run_dir
from productforge.executors import command_for
from productforge.gate import spec_digest
from productforge.git_ops import head_commit
from productforge.models import MigrateLayoutInput, SpecFeatureState
from productforge.spec_feature_graph import (
    CommitV2RecordsInput,
    EnsureFeatureWorktreeInput,
    IntegratedReviewActivityInput,
    OutlineActivityInput,
    WriteQuestionsInput,
)
from productforge.spec_v2_activities import (
    commit_v2_record_changes,
    commit_v2_spec_changes,
    ensure_feature_worktree_activity,
    feature_worktree_path,
    migrate_outline_layout,
    run_integrated_review,
    run_outline,
    write_spec_questions_activity,
)


@pytest.mark.asyncio
async def test_managed_record_commit_retry_cannot_adopt_a_later_head(tmp_path):
    repo = _init_v2_specs_repo(tmp_path / "specs")
    parent = await head_commit(repo)
    record = repo / "demo/cycles/C-1.md"
    record.parent.mkdir()
    record.write_text("cycle test fixture\n", encoding="utf-8")
    params = CommitV2RecordsInput(str(repo), "demo", "cycle-records", 1, expected_parent=parent)
    committed = await v2act.commit_v2_records_activity(params)
    assert committed["commit"] != parent
    assert await v2act.commit_v2_records_activity(params) == committed
    _git(repo, "commit", "--allow-empty", "-m", "Intervening commit")
    with pytest.raises(ValueError, match="Integration HEAD moved"):
        await v2act.commit_v2_records_activity(params)


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def _init_v2_specs_repo(
    repo: Path, project: str = "demo", features: list[str] | None = None, *, approved: bool = True
) -> Path:
    features = features or ["auth", "search"]
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", project)
    _git(repo, "config", "user.name", "Test Author")
    _git(repo, "config", "user.email", "test@example.invalid")

    proj = repo / project
    (proj / "spec" / "features").mkdir(parents=True)
    (proj / "directions").mkdir(parents=True)
    (proj / "brief.md").write_text("# 개요\n사용자 친화적인 데모 앱입니다.\n", encoding="utf-8")

    rows = []
    for idx, fid in enumerate(features, start=1):
        lo = idx * 100
        hi = lo + 99
        rows.append(f"| `{fid}` | [features/{fid}.md](features/{fid}.md) | REQ-{lo}..REQ-{hi} | {fid} 기능 |")
        (proj / "spec" / "features" / f"{fid}.md").write_text(
            f"# {fid}\n\n## REQ-{lo}: {fid} 기본 동작\n- AC-{lo}-1: 정상 동작한다.\n  - Verify: `true`\n",
            encoding="utf-8",
        )

    index_md = (
        f"# {project}\n\n"
        "참고: [용어](ontology.md)\n\n"
        "## 기능 지도\n\n"
        "| 기능 | 파일 | REQ 대역 | 설명 |\n"
        "|---|---|---|---|\n"
        + "\n".join(rows)
        + "\n\n## 공유 계약\n\n공통 오류 형식을 따릅니다.\n"
    )
    (proj / "spec" / "index.md").write_text(index_md, encoding="utf-8")
    (proj / "spec" / "ontology.md").write_text(
        "# 용어집\n\n## 용어\n- 항목: 기본 단위\n\n## 관계\n- 기능은 항목을 다룹니다.\n",
        encoding="utf-8",
    )
    (proj / "directions" / "D-1.md").write_text(
        "---\nkind: outline_revise\nstatus: confirmed\nrecorded_by: blacksmith\ndate: 2026-12-04T00:00:00Z\n---\n"
        "## User words\n검색 기능을 추가해 주세요.\n\n## Directives\n- D1: 검색 기능을 기능 지도에 추가한다.\n",
        encoding="utf-8",
    )
    if approved:
        (proj / "directions" / "D-2.md").write_text(
            "---\nkind: outline_approve\nstatus: confirmed\nrecorded_by: blacksmith\ndate: 2026-12-04T00:01:00Z\n---\n"
            "## User words\n개요 좋습니다.\n\n## Directives\n",
            encoding="utf-8",
        )
    (proj / "directions" / "D-3.md").write_text(
        "---\nkind: adjust\nstatus: queued\nrecorded_by: blacksmith\ndate: 2026-12-04T00:02:00Z\n---\n"
        "## User words\n빈 검색어는 빈 목록을 반환해 주세요.\n\n## Directives\n- D1: 빈 검색어 입력 시 빈 목록을 반환한다.\n",
        encoding="utf-8",
    )

    to_add = [
        f"{project}/brief.md",
        f"{project}/spec/index.md",
        f"{project}/spec/ontology.md",
        f"{project}/directions/D-1.md",
        *([f"{project}/directions/D-2.md"] if approved else []),
        f"{project}/directions/D-3.md",
        *[f"{project}/spec/features/{fid}.md" for fid in features],
    ]
    _git(repo, "add", "--", *to_add)
    _git(repo, "commit", "-m", "init v2 specs")
    return repo


@pytest.mark.asyncio
async def test_all_v2_provider_activities_wire_roles_prompts_and_schemas(
    tmp_path: Path, fake_hc_cls: type[Any]
) -> None:
    root = tmp_path / "repo"
    wt = _init_v2_specs_repo(tmp_path / "specs-wt")

    # 1. outline -> spec_draft_full
    outline_res_dir = results_dir("wf-outline-1", root=root)

    def on_outline_send(hc: Any, pane: str, text: str) -> None:
        (outline_res_dir / "outline_r1.json").write_text(
            json.dumps(
                {
                    "summary": "개요와 기능 지도를 작성했습니다.",
                    "files": ["demo/spec/index.md", "demo/spec/ontology.md", "demo/spec/features/search.md"],
                    "needs_human": False,
                    "questions": [],
                    "directives_applied": [{"directive": "D-1/D1", "applied": True, "note": "반영 완료"}],
                    "proposals": [],
                }
            ),
            encoding="utf-8",
        )

    hc_outline = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"}, on_send=on_outline_send)
    out = await run_outline(
        OutlineActivityInput(
            workflow_id="wf-outline-1",
            project="demo",
            worktree=str(wt),
            round=1,
            attempt=1,
            directions=["D-1"],
        ),
        hc=hc_outline,
        root=root,
    )
    assert hc_outline.launched[0][2] == command_for("spec_draft_full")
    assert out["files"] == ["demo/spec/index.md", "demo/spec/ontology.md", "demo/spec/features/search.md"]
    outline_prompt = (
        root / "States" / "Operations" / "productforge" / "runs" / "wf-outline-1" / "prompts" / "outline_r1.md"
    ).read_text(encoding="utf-8")
    assert "- D-1/D1: 검색 기능을 기능 지도에 추가한다." in outline_prompt
    assert "D-1/D1: D1:" not in outline_prompt
    # Established legacy project keeps legacy rules (not split) and no old split migration offer.
    assert "This is a legacy outline." in outline_prompt
    assert "Keep this layout. This run has no `layout_migration`" in outline_prompt
    assert "Use the split layout" not in outline_prompt
    assert "Migrate only when" not in outline_prompt

    base_sha = await head_commit(wt)
    detail_res_dir = results_dir("wf-cycle-1", root=root)

    # 4. integrated_review -> spec_macro_review with exact digest echo enforcement
    expected_digest = spec_digest(wt / "demo")

    def on_int(hc: Any, pane: str, text: str) -> None:
        digest_to_write = "sha256:" + "0" * 64 if len(hc.sent) == 1 else expected_digest
        (detail_res_dir / "integrated_review_r1.json").write_text(
            json.dumps(
                {
                    "summary": "통합 명세가 모든 의도를 충족합니다.",
                    "verdict": "pass",
                    "digest": digest_to_write,
                    "findings": [],
                    "directions": [],
                    "previous": [],
                }
            ),
            encoding="utf-8",
        )

    hc_int = fake_hc_cls(boot_status={"app": "claude", "state": "idle"}, on_send=on_int)
    int_out = await run_integrated_review(
        IntegratedReviewActivityInput(
            workflow_id="wf-cycle-1",
            project="demo",
            worktree=str(wt),
            cycle=1,
            digest=expected_digest,
            commit=base_sha,
            feature_summary={},
            merged=["auth", "search"],
        ),
        hc=hc_int,
        root=root,
    )
    assert hc_int.launched[0][2] == command_for("spec_macro_review")
    assert len(hc_int.sent) == 2  # wrong digest triggered one corrective prompt
    assert int_out["digest"] == expected_digest

    # Verify all generated prompts include Korean spec rule and Korean summary rule.
    prompts = list((root / "States" / "Operations" / "productforge" / "runs").glob("*/prompts/*.md"))
    assert len(prompts) == 2
    for pfile in prompts:
        text = pfile.read_text(encoding="utf-8")
        assert 'Set `"summary"` to Korean (한국어): 1–2 short sentences, at most 200 characters' in text
        assert "easy-to-read Korean (한국어)" in text


@pytest.mark.asyncio
async def test_git_scope_enforcement_and_idempotent_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    specs_repo = _init_v2_specs_repo(tmp_path / "Vaults" / "Specs")
    base_sha = await head_commit(specs_repo)

    # 1. feature_worktree_path resolves under Tmp/worktrees/Vaults/Specs/wt/<project>/<fid>-c<n>.
    branch, wt_path = feature_worktree_path(specs_repo, "demo", "search", 2)
    assert branch == "wt/demo/search-c2"
    assert wt_path == tmp_path / "Tmp" / "worktrees" / "Vaults" / "Specs" / "wt" / "demo" / "search-c2"

    wt_info = await ensure_feature_worktree_activity(
        EnsureFeatureWorktreeInput(
            specs_repo=str(specs_repo),
            project="demo",
            feature="search",
            cycle=2,
            base_commit=base_sha,
        )
    )
    assert wt_info["created"] is True
    assert Path(wt_info["worktree"]) == wt_path.resolve()

    # Reconcile-before-retry adopts existing worktree without error.
    wt_retry = await ensure_feature_worktree_activity(
        EnsureFeatureWorktreeInput(
            specs_repo=str(specs_repo),
            project="demo",
            feature="search",
            cycle=2,
            base_commit=base_sha,
        )
    )
    assert wt_retry["created"] is False and wt_retry["reconciled"] is True

    # 3. detail commit rejects edits to spec/index.md and tracks changed_features via base_commit..HEAD.
    (specs_repo / "demo" / "spec" / "index.md").write_text("# changed\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="spec/features/\\*\\.md"):
        await commit_v2_spec_changes(
            specs_repo, "demo", mode="detail", node="detail", round_num=1, base_commit=base_sha
        )
    _git(specs_repo, "checkout", "--", "demo/spec/index.md")

    (specs_repo / "demo" / "spec" / "features" / "auth.md").write_text(
        "# 인증\n\n## REQ-100: 인증 상세\n- AC-100-1: 토큰 확인\n  - Verify: `true`\n",
        encoding="utf-8",
    )
    det_commit = await commit_v2_spec_changes(
        specs_repo, "demo", mode="detail", node="detail", round_num=1, base_commit=base_sha
    )
    assert det_commit["committed"] is True
    assert det_commit["changed_features"] == ["auth"]
    # Retry after commit still reports changed_features from base_commit..HEAD!
    det_retry = await commit_v2_spec_changes(
        specs_repo, "demo", mode="detail", node="detail", round_num=1, base_commit=base_sha
    )
    assert det_retry["committed"] is False
    assert det_retry["changed_features"] == ["auth"]

    # 4. commit_v2_record_changes refuses any dirty file inside spec/ and commits outside spec/.
    (specs_repo / "demo" / "STATUS.md").write_text("# 상태\n", encoding="utf-8")
    (specs_repo / "demo" / "spec" / "ontology.md").write_text("# dirty\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="outside demo/spec/"):
        await commit_v2_record_changes(specs_repo, "demo", label="cycle-records", round_num=1)
    _git(specs_repo, "checkout", "--", "demo/spec/ontology.md")

    rec_ok = await commit_v2_record_changes(specs_repo, "demo", label="cycle-records", round_num=1)
    assert rec_ok["committed"] is True and rec_ok["files"] == ["demo/STATUS.md"]

    # 5. write_spec_questions_activity deduplicates on retry.
    q = {"requirement": "REQ-100", "text": "세션 만료 시간은?", "blocking": True, "raised_by": "spec_issue_finder"}
    first_q = await write_spec_questions_activity(
        WriteQuestionsInput(worktree=str(specs_repo), project="demo", questions=[q])
    )
    second_q = await write_spec_questions_activity(
        WriteQuestionsInput(worktree=str(specs_repo), project="demo", questions=[q])
    )
    assert first_q == {"question_ids": ["Q-1"], "has_blocking": True}
    assert second_q == {"question_ids": ["Q-1"], "has_blocking": True}
    assert list((specs_repo / "demo" / "questions").glob("Q-*.md")) == [specs_repo / "demo" / "questions" / "Q-1.md"]


def _migrate_and_commit(repo: Path) -> None:
    specs.migrate_to_layered(repo / "demo")
    _git(repo, "add", "-A", "--", "demo/spec")
    _git(repo, "commit", "-m", "layered fixture")


@pytest.mark.asyncio
async def test_layered_detail_commit_scope_is_the_feature_directory(tmp_path: Path) -> None:
    repo = _init_v2_specs_repo(tmp_path / "specs")
    _migrate_and_commit(repo)
    base = await head_commit(repo)
    auth = repo / "demo" / "spec" / "features" / "auth"

    async def commit_detail(number: int) -> dict[str, Any]:
        return await commit_v2_spec_changes(
            repo, "demo", mode="detail", node="detail", round_num=number, base_commit=base
        )

    (auth / "details").mkdir()
    (auth / "details" / "token-rules.md").write_text("# 토큰\n", encoding="utf-8")
    for name in ("index.md", "requirements.md"):
        path = auth / name
        path.write_text(path.read_text(encoding="utf-8") + "\n[토큰](details/token-rules.md)\n", encoding="utf-8")
    created = await commit_detail(1)
    assert created["committed"] is True and created["changed_features"] == ["auth"]
    assert created["files"] == [
        f"demo/spec/features/auth/{name}" for name in ("details/token-rules.md", "index.md", "requirements.md")
    ]
    (auth / "details" / "token-rules.md").rename(auth / "details" / "token.md")
    renamed = await commit_detail(2)
    assert renamed["committed"] is True
    assert _git(repo, "status", "--porcelain") == ""

    for rel in (
        "spec/index.md", "spec/map.md", "spec/choices.md", "spec/contracts/index.md",
        "spec/features/auth.md", "spec/features/auth/notes.md", "spec/features/auth/details/deep/x.md",
        "spec/features/auth/details/Bad_Name.md",
    ):
        path = repo / "demo" / rel
        original = path.read_bytes() if path.exists() else None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# 범위 밖\n", encoding="utf-8")
        with pytest.raises(RuntimeError, match="features/<fid>/"):
            await commit_detail(3)
        if original is None:
            path.unlink()
        else:
            path.write_bytes(original)
    assert _git(repo, "status", "--porcelain") == ""


@pytest.mark.asyncio
async def test_layout_migration_activity_retries_adopt_or_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_v2_specs_repo(tmp_path / "specs")
    root = tmp_path / "repo"
    params = MigrateLayoutInput("wf-migrate", "demo", str(repo), directions=["D-1"])
    # Even the same workflow ID cannot make a malformed HEAD a completed migration.
    _git(repo, "commit", "--allow-empty", "-m", "spec(demo): migrate layout to layered",
         "-m", "Outline-Workflow: wf-migrate")
    start = await head_commit(repo)
    real = specs.migrate_to_layered
    marker = run_dir("wf-migrate", root=root) / "layout-migration.head"

    def partial(project_dir: Path) -> list[str]:
        (project_dir / "spec" / "map.md").write_text("# 절반\n", encoding="utf-8")
        (project_dir / "spec" / "features" / "auth.md").unlink()
        (project_dir / "spec" / "features" / "auth").mkdir()
        (project_dir / "spec" / "features" / "auth" / "requirements.md").write_text("# 절반\n", encoding="utf-8")
        raise OSError("disk full")

    # 1. A write that fails inside one try leaves HEAD's spec/ behind.
    monkeypatch.setattr(specs, "migrate_to_layered", partial)
    with pytest.raises(OSError, match="disk full"):
        await migrate_outline_layout(params, root=root)
    assert await head_commit(repo) == start and _git(repo, "status", "--porcelain") == ""
    monkeypatch.setattr(specs, "migrate_to_layered", real)

    # 2. A worker that died mid-write: only a later try of the same run may discard the leftovers.
    (repo / "demo" / "spec" / "map.md").write_text("# 절반\n", encoding="utf-8")
    (repo / "demo" / "spec" / "index.md").write_text("# 절반\n", encoding="utf-8")
    with pytest.raises(ValueError, match="uncommitted changes"):
        await migrate_outline_layout(params, root=root)
    monkeypatch.setattr(v2act, "_attempt", lambda: 2)
    with pytest.raises(ValueError, match="uncommitted changes"):
        await migrate_outline_layout(params, root=root)  # no marker: not this run's leftovers
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(start, encoding="utf-8")
    first = await migrate_outline_layout(params, root=root)
    assert first["commit"] == await head_commit(repo) != start and not marker.exists()
    assert specs.spec_layout(repo / "demo") == "layered" and specs.outline_check(repo / "demo") == []
    assert _git(repo, "log", "-1", "--format=%s") == "spec(demo): migrate layout to layered"
    assert _git(repo, "status", "--porcelain") == ""

    # 3. A retry after the commit adopts it instead of refusing the now-layered project.
    assert await migrate_outline_layout(params, root=root) == first
    with pytest.raises(ValueError, match="already layered"):
        await migrate_outline_layout(
            MigrateLayoutInput("wf-other", "demo", str(repo), directions=["D-1"]), root=root
        )


def _write_minimal_cycle(repo: Path, project: str = "demo", cycle: int = 1) -> None:
    base = _git(repo, "rev-parse", "HEAD")
    record = {
        "cycle": cycle,
        "workflow_id": f"pf-{project}-c{cycle}",
        "base_commit": base,
        "outline_approval": "D-2",
        "inputs": {"carried_from": "", "findings": [], "adjustments": []},
        "detail": {"commit": base, "changed_features": [], "outline_proposals": []},
        "features": {},
        "merged": [],
        "integrated": {"verdict": "pass", "digest": spec_digest(repo / project), "findings": []},
        "gate": {"ready": False, "failures": ["pending"]},
        "questions": [],
        "decision": "continue",
        "stop_reason": "",
        "summary": "테스트 사이클 기록입니다.",
    }
    rel = f"{project}/cycles/C-{cycle}.md"
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(specs.render_cycle_record(record, date="2026-12-07T00:00:00Z"), encoding="utf-8")
    _git(repo, "add", "--", rel)
    _git(repo, "commit", "-m", f"record C-{cycle}")


@pytest.mark.asyncio
async def test_outline_target_requires_established_flat_outline_and_check_reports_layout(
    tmp_path: Path,
) -> None:
    # 1. Unapproved flat draft (no outline_approve, no cycles/) targets layered.
    repo = _init_v2_specs_repo(tmp_path / "unapproved", approved=False)
    assert await v2act._outline_target(repo, "demo", await head_commit(repo)) == ("layered", "")

    # Split unapproved draft also targets layered.
    idx = repo / "demo" / "spec" / "index.md"
    idx.write_text(
        idx.read_text(encoding="utf-8").replace(
            "\n## 공유 계약\n\n공통 오류 형식을 따릅니다.\n", "\n[공유 계약](contracts.md)\n"
        ),
        encoding="utf-8",
    )
    (repo / "demo" / "spec" / "contracts.md").write_text(
        "# 공통 계약\n\n## 공유 계약\n\n공통 오류 형식을 따릅니다.\n", encoding="utf-8"
    )
    _git(repo, "add", "--", "demo/spec/index.md", "demo/spec/contracts.md")
    _git(repo, "commit", "-m", "split draft")
    assert await v2act._outline_target(repo, "demo", await head_commit(repo)) == ("layered", "")

    # 2. Adding a cycle record establishes the flat split outline even without outline_approve.
    _write_minimal_cycle(repo)
    assert await v2act._outline_target(repo, "demo", await head_commit(repo)) == ("split", "")

    # 3. Confirmed outline_approve establishes a flat legacy outline with no cycles.
    legacy_repo = _init_v2_specs_repo(tmp_path / "approved-legacy")
    assert await v2act._outline_target(legacy_repo, "demo", await head_commit(legacy_repo)) == ("legacy", "")

    # 4. outline_check_activity still reports layout even when mechanical checks fail.
    (legacy_repo / "demo" / "spec" / "ontology.md").unlink()
    broken_legacy = await v2act.outline_check_activity(
        v2act.OutlineCheckInput(worktree=str(legacy_repo), project="demo")
    )
    assert broken_legacy["passed"] is False and broken_legacy["layout"] == "legacy"

    (legacy_repo / "demo" / "spec" / "map.md").write_text("# 지도\n", encoding="utf-8")
    broken_layered = await v2act.outline_check_activity(
        v2act.OutlineCheckInput(worktree=str(legacy_repo), project="demo")
    )
    assert broken_layered["passed"] is False and broken_layered["layout"] == "layered"


@pytest.mark.asyncio
@pytest.mark.parametrize("defect", ["empty", "wrong-subject", "no-workflow-line", "outside-spec", "merge"])
async def test_migration_commit_shape_is_required_to_authorize_layered(
    tmp_path: Path, defect: str,
) -> None:
    repo = _init_v2_specs_repo(tmp_path / "specs", features=["auth"])
    subject = "spec(demo): migrate layout to layered"
    body = "Outline-Workflow: wf-migrate"
    parents = ["-p", "HEAD"]
    if defect != "empty":
        changed = specs.migrate_to_layered(repo / "demo")
        _git(repo, "add", "--", *(f"demo/spec/{name}" for name in changed))
    if defect == "wrong-subject":
        subject += " (follow-up)"
    if defect == "no-workflow-line":
        body = "Expected Outline-Workflow: wf-migrate"
    if defect == "outside-spec":
        (repo / "demo/brief.md").write_text("# 다른 목표\n", encoding="utf-8")
        _git(repo, "add", "--", "demo/brief.md")
    if defect == "merge":
        parents += ["-p", _git(repo, "commit-tree", "HEAD^{tree}", "-m", "other parent")]
    candidate = _git(repo, "commit-tree", _git(repo, "write-tree"), *parents, "-m", subject, "-m", body)
    assert await v2act._outline_target(repo, "demo", candidate) == ("legacy", "")


@pytest.mark.asyncio
async def test_empty_migration_lookalike_does_not_replace_pending_baseline(tmp_path: Path) -> None:
    repo = _init_v2_specs_repo(tmp_path / "specs", features=["auth"])
    mig = await migrate_outline_layout(
        MigrateLayoutInput("wf-real", "demo", str(repo), directions=["D-1"]), root=tmp_path / "repo",
    )
    req = "demo/spec/features/auth/requirements.md"
    path = repo / req
    path.write_text(path.read_text(encoding="utf-8").replace("정상 동작한다.", "다르게 동작한다."), encoding="utf-8")
    _git(repo, "add", "--", req)
    subject = "spec(demo): migrate layout to layered"
    body = "Outline-Workflow: wf-lookalike"
    # Both a nonempty edit on a layered parent and an empty commit are lookalikes.
    _git(repo, "commit", "-m", subject, "-m", body)
    _git(repo, "commit", "--allow-empty", "-m", subject, "-m", body)

    layout, baseline = await v2act._outline_target(repo, "demo", await head_commit(repo))
    assert (layout, baseline) == ("layered", mig["commit"])
    assert specs.outline_check(repo / "demo") == []
    failures = await v2act._migration_preservation_failures(
        repo, "demo", baseline, backup_dir=tmp_path / "backup",
    )
    assert any("spec/features/auth/requirements.md" in f and "changed during layout migration" in f for f in failures)


def test_extract_spec_graph_blocks_tracks_headings_and_catches_malformed_fences() -> None:
    md = (
        "# 계약\n\n"
        "## 공유 계약\n\n"
        "### 1. 오류 형식\n"
        "인라인 ````toml spec-graph```` 예시는 무시합니다.\n"
        "~~~~markdown\n"
        "### 무시할 제목\n"
        "```toml spec-graph\n"
        'id = "RULE-ignored"\n'
        "```\n"
        "~~~~\n"
        "```toml spec-graph\n"
        'id = "RULE-error"\n'
        'depends_on = ["TERM-error"]\n'
        "```\n"
    )
    blocks, errors = v2act._extract_spec_graph_blocks(md, "spec/contracts/index.md")
    assert errors == []
    assert blocks == [
        ("공유 계약", "1. 오류 형식", 'id = "RULE-error"\ndepends_on = ["TERM-error"]\n')
    ]

    bad_md = (
        "# 계약\n\n## 공유 계약\n\n### 1. 오류 형식\n"
        "```spec-graph\n"
        'id = "RULE-error"\n'
        "```\n"
        "    ```toml spec-graph\n"
        'id = "RULE-indent"\n'
        "    ```\n"
    )
    bad_blocks, bad_errors = v2act._extract_spec_graph_blocks(bad_md, "spec/contracts/index.md")
    assert bad_blocks == []
    assert any("malformed spec-graph fence" in e for e in bad_errors)
    assert any("at most 3 spaces" in e for e in bad_errors)


@pytest.mark.asyncio
async def test_migration_preservation_checks_requirements_contracts_and_ontology(
    tmp_path: Path, fake_hc_cls: type[Any]
) -> None:
    repo = _init_v2_specs_repo(tmp_path / "specs", features=["auth"])
    root = tmp_path / "repo"
    # Add spec-graph blocks in both legacy index.md (## 공유 계약) and ontology.md.
    index_path = repo / "demo" / "spec" / "index.md"
    index_path.write_text(
        index_path.read_text(encoding="utf-8")
        + "\n### 1. 오류 형식\n모든 오류는 공통 형식을 따른다.\n"
        + "```toml spec-graph\n"
        + 'id = "RULE-error"\n'
        + 'depends_on = ["TERM-item"]\n'
        + "```\n",
        encoding="utf-8",
    )
    ontology_path = repo / "demo" / "spec" / "ontology.md"
    ontology_path.write_text(
        "# 용어집\n\n## 용어\n\n### 항목\n기본 단위입니다.\n"
        "```toml spec-graph\n"
        'id = "TERM-item"\n'
        "```\n\n"
        "## 관계\n- 기능은 항목을 다룹니다.\n",
        encoding="utf-8",
    )
    _git(repo, "add", "--", "demo/spec/index.md", "demo/spec/ontology.md")
    _git(repo, "commit", "-m", "add spec-graph blocks")

    wf_id = "wf-migrate-check"
    mig = await migrate_outline_layout(
        MigrateLayoutInput(wf_id, "demo", str(repo), directions=["D-1"]),
        root=root,
    )
    mig_sha = mig["commit"]
    spec_dir = repo / "demo" / "spec"
    backup_dir = run_dir(wf_id, root=root) / "migration-baseline"

    # 1. Valid migration edit: move prose body only to contracts/errors.md, keep RULE/TERM blocks verbatim.
    (spec_dir / "contracts" / "errors.md").write_text(
        "# 오류 형식 상세\n\n상태 코드와 메시지를 담습니다.\n", encoding="utf-8"
    )
    c_index = spec_dir / "contracts" / "index.md"
    c_orig = c_index.read_bytes()
    c_index.write_text(
        c_orig.decode("utf-8").replace(
            "모든 오류는 공통 형식을 따른다.",
            "모든 오류는 [오류 형식 상세](errors.md)를 따른다.",
        ),
        encoding="utf-8",
    )
    o_path = spec_dir / "ontology.md"
    o_orig = o_path.read_bytes()
    o_path.write_text(
        o_orig.decode("utf-8").replace("기본 단위입니다.", "핵심 기본 단위입니다."),
        encoding="utf-8",
    )
    assert await v2act._migration_preservation_failures(
        repo, "demo", mig_sha, backup_dir=backup_dir
    ) == []

    # 2. Mutating requirements.md fails and writes a byte-identical backup copy.
    req_path = spec_dir / "features" / "auth" / "requirements.md"
    req_orig = req_path.read_bytes()
    req_path.write_text(req_orig.decode("utf-8") + "\n추가 줄\n", encoding="utf-8")
    req_failures = await v2act._migration_preservation_failures(
        repo, "demo", mig_sha, backup_dir=backup_dir
    )
    assert len(req_failures) == 1
    assert "spec/features/auth/requirements.md" in req_failures[0]
    assert "byte-identical" in req_failures[0]
    assert (backup_dir / "features" / "auth" / "requirements.md").read_bytes() == req_orig
    req_path.write_bytes(req_orig)

    # 3. Moving the RULE spec-graph block into contracts/errors.md fails both files.
    c_index.write_text("# 공유 계약\n\n## 공유 계약\n\n- [오류](errors.md)\n", encoding="utf-8")
    (spec_dir / "contracts" / "errors.md").write_text(
        "# 오류 형식\n\n### 1. 오류 형식\n```toml spec-graph\n"
        'id = "RULE-error"\ndepends_on = ["TERM-item"]\n```\n',
        encoding="utf-8",
    )
    c_failures = await v2act._migration_preservation_failures(
        repo, "demo", mig_sha, backup_dir=backup_dir
    )
    assert any("spec/contracts/index.md" in f and "toml spec-graph" in f for f in c_failures)
    assert any("spec/contracts/errors.md" in f and "must not contain toml spec-graph" in f for f in c_failures)
    c_index.write_bytes(c_orig)
    (spec_dir / "contracts" / "errors.md").unlink()

    # 4. Mutating a TERM spec-graph block in ontology.md fails.
    o_path.write_text(o_orig.decode("utf-8").replace("TERM-item", "TERM-changed"), encoding="utf-8")
    o_failures = await v2act._migration_preservation_failures(
        repo, "demo", mig_sha, backup_dir=backup_dir
    )
    assert len(o_failures) == 2
    assert "spec/ontology.md: toml spec-graph blocks changed" in o_failures[0]
    assert "RULE-error depends_on 'TERM-item', not a distinct declared TERM or RULE" in o_failures[1] and "toml spec-graph" in o_failures[0]
    assert (backup_dir / "ontology.md").read_bytes() == o_orig
    o_path.write_bytes(o_orig)

    # 5. Later round (different workflow_id, no layout_migration) STILL enforces preservation while pending.
    pending_res_dir = results_dir("wf-pending-round", root=root)

    def on_pending(hc: Any, pane: str, text: str) -> None:
        req_path.write_text(req_orig.decode("utf-8") + "\n미승인 중 수정\n", encoding="utf-8")
        (pending_res_dir / "outline_r2.json").write_text(
            json.dumps(
                {
                    "summary": "미승인 후속 개요 수정",
                    "files": ["demo/spec/features/auth/requirements.md"],
                    "needs_human": False,
                    "questions": [],
                    "directives_applied": [],
                    "proposals": [],
                }
            ),
            encoding="utf-8",
        )

    pending_out = await run_outline(
        OutlineActivityInput("wf-pending-round", "demo", str(repo), round=2, attempt=1),
        hc=fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"}, on_send=on_pending),
        root=root,
    )
    assert any(
        "spec/features/auth/requirements.md" in f and "changed during layout migration" in f
        for f in pending_out["migration_failures"]
    )
    req_path.write_bytes(req_orig)

    # Adding an outline_revise direction does not clear the pending migration.
    (repo / "demo" / "directions" / "D-4.md").write_text(
        "---\nkind: outline_revise\nstatus: confirmed\nrecorded_by: blacksmith\ndate: 2026-12-05T00:00:00Z\n---\n"
        "## User words\n개요를 다듬어 주세요.\n\n## Directives\n- D1: 개요를 다듬는다.\n",
        encoding="utf-8",
    )
    _git(repo, "add", "--", "demo/directions/D-4.md")
    _git(repo, "commit", "-m", "add outline_revise after migration")
    assert await v2act._outline_target(repo, "demo", await head_commit(repo)) == ("layered", mig_sha)

    # Changing the kind of a file already added as outline_revise is not adding an approval.
    edited_direction = repo / "demo/directions/D-4.md"
    edited_direction.write_text(
        edited_direction.read_text(encoding="utf-8").replace("kind: outline_revise", "kind: outline_approve"),
        encoding="utf-8",
    )
    _git(repo, "add", "--", "demo/directions/D-4.md")
    _git(repo, "commit", "-m", "edit a previously added direction")
    assert await v2act._outline_target(repo, "demo", await head_commit(repo)) == ("layered", mig_sha)

    # 6. After a confirmed outline_approve direction is added, migration is no longer pending.
    (repo / "demo" / "directions" / "D-5.md").write_text(
        "---\nkind: outline_approve\nstatus: confirmed\nrecorded_by: blacksmith\ndate: 2026-12-05T00:01:00Z\n---\n"
        "## User words\n이관 결과를 승인합니다.\n\n## Directives\n",
        encoding="utf-8",
    )
    _git(repo, "add", "--", "demo/directions/D-5.md")
    _git(repo, "commit", "-m", "approve migrated outline")
    assert await v2act._outline_target(repo, "demo", await head_commit(repo)) == ("layered", "")
    _git(repo, "rm", "--", "demo/directions/D-5.md")
    _git(repo, "commit", "-m", "remove approval from worktree, not history")
    assert await v2act._outline_target(repo, "demo", await head_commit(repo)) == ("layered", "")

    later_res_dir = results_dir("wf-later-round", root=root)

    def on_later(hc: Any, pane: str, text: str) -> None:
        req_path.write_text(req_orig.decode("utf-8") + "\n승인 후 수정\n", encoding="utf-8")
        (later_res_dir / "outline_r3.json").write_text(
            json.dumps(
                {
                    "summary": "승인 후 개요 수정",
                    "files": ["demo/spec/features/auth/requirements.md"],
                    "needs_human": False,
                    "questions": [],
                    "directives_applied": [],
                    "proposals": [],
                }
            ),
            encoding="utf-8",
        )

    later_out = await run_outline(
        OutlineActivityInput("wf-later-round", "demo", str(repo), round=3, attempt=1),
        hc=fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"}, on_send=on_later),
        root=root,
    )
    assert later_out["migration_failures"] == []


@pytest.mark.asyncio
async def test_pending_migration_covers_scoped_outline_and_ends_on_cycle_record(
    tmp_path: Path, fake_hc_cls: type[Any]
) -> None:
    repo = _init_v2_specs_repo(tmp_path / "specs", features=["auth"])
    root = tmp_path / "repo"
    mig = await migrate_outline_layout(
        MigrateLayoutInput("wf-mig-cycle", "demo", str(repo), directions=["D-1"]),
        root=root,
    )
    mig_sha = mig["commit"]
    req_path = repo / "demo" / "spec" / "features" / "auth" / "requirements.md"
    req_orig = req_path.read_bytes()

    # While migration is pending, even a scoped Outline round runs the preservation check.
    scoped_res_dir = results_dir("wf-scoped-pending", root=root)

    def on_scoped(hc: Any, pane: str, text: str) -> None:
        req_path.write_text(req_orig.decode("utf-8").replace("auth 기본 동작", "변경된 동작"), encoding="utf-8")
        (scoped_res_dir / "outline_r2.json").write_text(
            json.dumps(
                {
                    "summary": "범위 지정 수정",
                    "files": ["demo/spec/features/auth/requirements.md"],
                    "needs_human": False,
                    "questions": [],
                    "directives_applied": [],
                    "proposals": [],
                }
            ),
            encoding="utf-8",
        )

    scoped_out = await run_outline(
        OutlineActivityInput(
            "wf-scoped-pending",
            "demo",
            str(repo),
            round=2,
            attempt=1,
            scope={
                "mode": "focused",
                "base_commit": mig_sha,
                "edits": [
                    {"path": "spec/features/auth/requirements.md", "start": 1, "end": 4, "issue": "문구 수정"}
                ],
                "verify": {"auth": "확인"},
            },
        ),
        hc=fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"}, on_send=on_scoped),
        root=root,
    )
    assert any("spec/features/auth/requirements.md" in f for f in scoped_out["migration_failures"])
    req_path.write_bytes(req_orig)

    # Recording a cycle after the migration commit ends the pending state even without a new outline_approve.
    _write_minimal_cycle(repo)
    assert await v2act._outline_target(repo, "demo", await head_commit(repo)) == ("layered", "")


@pytest.mark.asyncio
async def test_migration_preservation_scans_all_spec_md_and_runs_compile_graph(
    tmp_path: Path,
) -> None:
    repo = _init_v2_specs_repo(tmp_path / "specs-sg", features=["auth"])
    root = tmp_path / "repo-sg"
    idx = repo / "demo" / "spec" / "index.md"
    idx.write_text(
        idx.read_text(encoding="utf-8")
        + "\n### 1. 오류 규칙\n모든 오류는 공통 JSON 형식을 따른다.\n"
        + "```toml spec-graph\n"
        + 'id = "RULE-err"\n'
        + 'depends_on = ["TERM-item"]\n'
        + "```\n",
        encoding="utf-8",
    )
    ont = repo / "demo" / "spec" / "ontology.md"
    ont.write_text(
        "# 용어집\n\n## 용어\n\n### 항목\n기본 단위입니다.\n"
        "```toml spec-graph\n"
        'id = "TERM-item"\n'
        "```\n\n## 관계\n- 기능은 항목을 다룹니다.\n",
        encoding="utf-8",
    )
    _git(repo, "add", "--", "demo/spec/index.md", "demo/spec/ontology.md")
    _git(repo, "commit", "-m", "add spec-graph declarations")

    mig = await migrate_outline_layout(
        MigrateLayoutInput("wf-sg-n3", "demo", str(repo), directions=["D-1"]),
        root=root,
    )
    mig_sha = mig["commit"]
    spec_dir = repo / "demo" / "spec"
    backup = tmp_path / "backup-sg"

    # 1. Keeping ### 1. 오류 규칙 and its toml spec-graph block while emptying subsection prose fails compile_graph.
    c_index = spec_dir / "contracts" / "index.md"
    c_orig = c_index.read_bytes()
    (spec_dir / "contracts" / "errors.md").write_text("# 오류 규칙\n\n공통 JSON 형식.\n", encoding="utf-8")
    c_index.write_text(
        "# 공유 계약\n\n## 공유 계약\n\n"
        "- **오류 규칙**: [상세](errors.md)를 따른다. 소유: auth. 관련: auth.\n\n"
        "### 1. 오류 규칙\n"
        "```toml spec-graph\n"
        'id = "RULE-err"\n'
        'depends_on = ["TERM-item"]\n'
        "```\n",
        encoding="utf-8",
    )
    assert specs.outline_check(repo / "demo") == []
    empty_rule = await v2act._migration_preservation_failures(repo, "demo", mig_sha, backup_dir=backup)
    assert any("declared term or rule has no definition text" in f for f in empty_rule)
    c_index.write_bytes(c_orig)
    (spec_dir / "contracts" / "errors.md").unlink()

    # 2. Same check catches empty TERM definition text in ontology.md.
    o_path = spec_dir / "ontology.md"
    o_orig = o_path.read_bytes()
    o_path.write_text(
        "# 용어집\n\n## 용어\n\n기본 단위 요약.\n\n### 항목\n"
        "```toml spec-graph\n"
        'id = "TERM-item"\n'
        "```\n\n## 관계\n- 기능은 항목을 다룹니다.\n",
        encoding="utf-8",
    )
    empty_term = await v2act._migration_preservation_failures(repo, "demo", mig_sha, backup_dir=backup)
    assert any("declared term or rule has no definition text" in f for f in empty_term)
    o_path.write_bytes(o_orig)

    # 3. Stray toml spec-graph blocks in ANY non-allowed spec/ Markdown file fail preservation.
    stray_block = "\n### 1. 잘못된 규칙\n설명.\n```toml spec-graph\nid = \"RULE-stray\"\n```\n"
    for rel in (
        "background/rules.md",
        "index.md",
        "choices.md",
        "features/auth/index.md",
        "features/auth/details/rules.md",
    ):
        target = spec_dir / rel
        existed = target.exists()
        prev = target.read_bytes() if existed else None
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((prev.decode("utf-8") if prev is not None else "# 문서\n") + stray_block, encoding="utf-8")
        stray_failures = await v2act._migration_preservation_failures(repo, "demo", mig_sha, backup_dir=backup)
        assert any(f"spec/{rel}: must not contain toml spec-graph" in f for f in stray_failures), (rel, stray_failures)
        if existed and prev is not None:
            target.write_bytes(prev)
        else:
            target.unlink()

    # 4. Baseline with spec-graph ONLY in requirements.md still triggers compile_graph on the written snapshot.
    req_only_repo = _init_v2_specs_repo(tmp_path / "specs-req-sg", features=["auth"])
    feat = req_only_repo / "demo" / "spec" / "features" / "auth.md"
    feat.write_text(
        feat.read_text(encoding="utf-8") + "```toml spec-graph\ninputs_complete = true\n```\n",
        encoding="utf-8",
    )
    _git(req_only_repo, "add", "--", "demo/spec/features/auth.md")
    _git(req_only_repo, "commit", "-m", "add ac spec-graph")
    req_mig = await migrate_outline_layout(
        MigrateLayoutInput("wf-req-sg", "demo", str(req_only_repo), directions=["D-1"]),
        root=tmp_path / "repo-req-sg",
    )
    assert await v2act._migration_preservation_failures(
        req_only_repo, "demo", req_mig["commit"], backup_dir=tmp_path / "backup-req-sg"
    ) == []
    bg = req_only_repo / "demo" / "spec" / "background" / "broken.md"
    bg.parent.mkdir(parents=True, exist_ok=True)
    bg.write_text("# 배경\n\n```text\n닫히지 않은 펜스\n", encoding="utf-8")
    req_sg_failures = await v2act._migration_preservation_failures(
        req_only_repo, "demo", req_mig["commit"], backup_dir=tmp_path / "backup-req-sg"
    )
    assert any("unclosed Markdown fence" in f for f in req_sg_failures)

    # 5. Baseline with NO spec-graph blocks still rejects stray toml spec-graph fences in background/.
    plain_repo = _init_v2_specs_repo(tmp_path / "specs-plain", features=["auth"])
    plain_mig = await migrate_outline_layout(
        MigrateLayoutInput("wf-plain-sg", "demo", str(plain_repo), directions=["D-1"]),
        root=tmp_path / "repo-plain-sg",
    )
    plain_bg = plain_repo / "demo" / "spec" / "background" / "extra.md"
    plain_bg.parent.mkdir(parents=True, exist_ok=True)
    plain_bg.write_text("# 배경\n" + stray_block, encoding="utf-8")
    plain_failures = await v2act._migration_preservation_failures(
        plain_repo, "demo", plain_mig["commit"], backup_dir=tmp_path / "backup-plain-sg"
    )
    assert any("spec/background/extra.md: must not contain toml spec-graph" in f for f in plain_failures)


@pytest.mark.asyncio
async def test_outline_target_uses_establishing_commit_layout_never_unapproved_head(
    tmp_path: Path,
) -> None:
    # 1. Established legacy project: unapproved commit adding spec/map.md cannot flip target to layered.
    legacy_repo = _init_v2_specs_repo(tmp_path / "legacy-head-map", features=["auth"])
    specs.migrate_to_layered(legacy_repo / "demo")
    _git(legacy_repo, "add", "-A", "--", "demo/spec")
    _git(legacy_repo, "commit", "-m", "spec(demo): outline r1")
    assert specs.spec_layout(legacy_repo / "demo") == "layered"
    assert await v2act._outline_target(legacy_repo, "demo", await head_commit(legacy_repo)) == ("legacy", "")
    _git(legacy_repo, "rm", "--", "demo/directions/D-2.md")
    _git(legacy_repo, "commit", "-m", "remove approval from worktree, not history")
    assert await v2act._outline_target(legacy_repo, "demo", await head_commit(legacy_repo)) == ("legacy", "")

    # 2. Established legacy project: unapproved commit switching to split still targets legacy.
    legacy_split_repo = _init_v2_specs_repo(tmp_path / "legacy-head-split", features=["auth"])
    idx = legacy_split_repo / "demo" / "spec" / "index.md"
    idx.write_text(
        idx.read_text(encoding="utf-8").replace(
            "\n## 공유 계약\n\n공통 오류 형식을 따릅니다.\n", "\n[공유 계약](contracts.md)\n"
        ),
        encoding="utf-8",
    )
    (legacy_split_repo / "demo" / "spec" / "contracts.md").write_text(
        "# 공유 계약\n\n## 공유 계약\n\n공통 오류 형식을 따릅니다.\n", encoding="utf-8"
    )
    _git(legacy_split_repo, "add", "--", "demo/spec/index.md", "demo/spec/contracts.md")
    _git(legacy_split_repo, "commit", "-m", "spec(demo): outline r1")
    assert specs.spec_layout(legacy_split_repo / "demo") == "split"
    assert await v2act._outline_target(legacy_split_repo, "demo", await head_commit(legacy_split_repo)) == ("legacy", "")

    # 3. Established split project (cycle record only): unapproved map.md still targets split.
    split_repo = _init_v2_specs_repo(tmp_path / "split-cycle-map", features=["auth"], approved=False)
    s_idx = split_repo / "demo" / "spec" / "index.md"
    s_idx.write_text(
        s_idx.read_text(encoding="utf-8").replace(
            "\n## 공유 계약\n\n공통 오류 형식을 따릅니다.\n", "\n[공유 계약](contracts.md)\n"
        ),
        encoding="utf-8",
    )
    (split_repo / "demo" / "spec" / "contracts.md").write_text(
        "# 공유 계약\n\n## 공유 계약\n\n공통 오류 형식을 따릅니다.\n", encoding="utf-8"
    )
    _git(split_repo, "add", "--", "demo/spec/index.md", "demo/spec/contracts.md")
    _git(split_repo, "commit", "-m", "split before cycle")
    _write_minimal_cycle(split_repo)
    specs.migrate_to_layered(split_repo / "demo")
    _git(split_repo, "add", "-A", "--", "demo/spec")
    _git(split_repo, "commit", "-m", "spec(demo): outline r1")
    assert specs.spec_layout(split_repo / "demo") == "layered"
    assert await v2act._outline_target(split_repo, "demo", await head_commit(split_repo)) == ("split", "")

    # 4. Established layered project: unapproved commit stripping map.md still targets layered.
    layered_repo = _init_v2_specs_repo(tmp_path / "layered-head-flat", features=["auth"])
    specs.migrate_to_layered(layered_repo / "demo")
    _git(layered_repo, "add", "-A", "--", "demo/spec")
    _git(layered_repo, "commit", "-m", "layered spec")
    (layered_repo / "demo" / "directions" / "D-4.md").write_text(
        "---\nkind: outline_approve\nstatus: confirmed\nrecorded_by: blacksmith\ndate: 2026-12-05T00:00:00Z\n---\n"
        "## User words\n계층형 승인\n\n## Directives\n",
        encoding="utf-8",
    )
    _git(layered_repo, "add", "--", "demo/directions/D-4.md")
    _git(layered_repo, "commit", "-m", "approve layered")
    _git(layered_repo, "rm", "-q", "demo/spec/map.md")
    (layered_repo / "demo" / "spec" / "features" / "auth.md").write_text(
        "# auth\n\n## REQ-100: auth\n", encoding="utf-8"
    )
    _git(layered_repo, "add", "--", "demo/spec/features/auth.md")
    _git(layered_repo, "commit", "-m", "spec(demo): outline r2")
    assert await v2act._outline_target(layered_repo, "demo", await head_commit(layered_repo)) == ("layered", "")


@pytest.mark.asyncio
async def test_scoped_outline_reports_pinned_prompt_layout_separately_from_historical_target(
    tmp_path: Path, fake_hc_cls: type[Any]
) -> None:
    repo = _init_v2_specs_repo(tmp_path / "specs", features=["auth"])
    changed = specs.migrate_to_layered(repo / "demo")
    _git(repo, "add", "--", *(f"demo/spec/{name}" for name in changed))
    _git(repo, "commit", "-m", "unapproved layered draft")
    root = tmp_path / "repo"
    workflow_id = "wf-scoped-layout"

    def on_send(hc: Any, pane: str, text: str) -> None:
        (results_dir(workflow_id, root=root) / "outline_r2.json").write_text(
            json.dumps({"summary": "확인했습니다.", "files": ["demo/spec/index.md"], "needs_human": False,
                        "questions": [], "directives_applied": [], "proposals": []}),
            encoding="utf-8",
        )

    out = await run_outline(
        OutlineActivityInput(workflow_id, "demo", str(repo), round=2, attempt=1, scope={
            "mode": "focused", "base_commit": await head_commit(repo), "verify": {"auth": "확인"},
            "edits": [{"path": "spec/index.md", "start": 1, "end": 1, "issue": "제목 정리"}],
        }),
        hc=fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"}, on_send=on_send),
        root=root,
    )
    assert out["layout"] == "layered" and out["migrating"] is False
    assert out["target_layout"] == "legacy" and out["written_layout"] == "layered"
    prompt = (run_dir(workflow_id, root=root) / "prompts/outline_r2.md").read_text(encoding="utf-8")
    assert "This is a `layered` spec" in prompt and "spec/contracts/index.md" in prompt
