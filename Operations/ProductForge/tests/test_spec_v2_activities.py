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
from productforge.graph import NODE_ACTIVITY_METADATA
from productforge.models import MigrateLayoutInput, SpecFeatureState
from productforge.spec_feature_graph import (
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


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def _init_v2_specs_repo(repo: Path, project: str = "demo", features: list[str] | None = None) -> Path:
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
        f"{project}/directions/D-2.md",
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
    start = await head_commit(repo)
    params = MigrateLayoutInput("wf-migrate", "demo", str(repo), directions=["D-1"])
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
