"""Unit tests for revision 2 provider activities, prompts, git helpers, and W1 bridges."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from productforge import spec_v2_activities as v2act
from productforge.config import results_dir
from productforge import executors, terms
from productforge.gate import spec_digest
from productforge.git_ops import head_commit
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
    run_integrated_review,
    run_outline,
    write_spec_questions_activity,
)
from spec_tree import spec_tree, write_spec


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
    repo: Path, project: str = "demo", features: list[str] | None = None
) -> Path:
    features = features or ["auth", "search"]
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", project)
    _git(repo, "config", "user.name", "Test Author")
    _git(repo, "config", "user.email", "test@example.invalid")

    proj = repo / project
    (proj / "directions").mkdir(parents=True)
    (proj / "brief.md").write_text("# 개요\n사용자 친화적인 데모 앱입니다.\n", encoding="utf-8")

    write_spec(proj, spec_tree({
        fid: (lo, lo + 99, f"# REQ-{lo}: {fid} 기본 동작\n- AC-{lo}-1: 정상 동작한다.\n  - Verify: `true`\n")
        for lo, fid in zip(range(100, 100 * len(features) + 1, 100), features)
    }, title=project))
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

    _git(repo, "add", "--", project)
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
                    "files": ["demo/spec/Outline.md", "demo/spec/용어.md", "demo/spec/features/2-search/REQ-200-search-기본-동작.md"],
                    "needs_human": False,
                    "questions": [],
                    "directives_applied": [{"directive": "D-1/D1", "applied": True, "note": "반영 완료"}],
                    "proposals": [],
                }
            ),
            encoding="utf-8",
        )

    base = await head_commit(wt)
    hc_outline = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"}, on_send=on_outline_send)
    out = await run_outline(
        OutlineActivityInput(
            workflow_id="wf-outline-1",
            project="demo",
            worktree=str(wt),
            round=1,
            attempt=1,
            directions=["D-1"],
            admitted_commit=base,
        ),
        hc=hc_outline,
        root=root,
    )
    assert hc_outline.launched[0][2] == list(executors.resolve("spec_draft_full", terms=terms.read(wt, "demo", base)).argv)
    assert out["files"] == ["demo/spec/Outline.md", "demo/spec/용어.md", "demo/spec/features/2-search/REQ-200-search-기본-동작.md"]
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
    assert hc_int.launched[0][2] == list(executors.resolve("spec_macro_review", terms=terms.read(wt, "demo", base_sha)).argv)
    assert len(hc_int.sent) == 2  # wrong digest triggered one corrective prompt
    assert int_out["digest"] == expected_digest

    # Review procedure belongs to the bound skills, not the review prompt.
    prompts = list((root / "States" / "Operations" / "productforge" / "runs").glob("*/prompts/*.md"))
    assert len(prompts) == 2
    for pfile in prompts:
        text = pfile.read_text(encoding="utf-8")
        skill = "pf-spec-author" if pfile.parent.parent.name == "wf-outline-1" else "pf-spec-macro-review"
        assert f"`{skill}`" in text and "`pf-spec-graph`" in text


@pytest.mark.asyncio
async def test_git_scope_enforcement_and_idempotent_retries(
    tmp_path: Path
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

    # commit_v2_record_changes refuses any dirty file inside spec/ and commits outside spec/.
    (specs_repo / "demo" / "STATUS.md").write_text("# 상태\n", encoding="utf-8")
    (specs_repo / "demo" / "spec" / "용어.md").write_text("# dirty\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="outside demo/spec/"):
        await commit_v2_record_changes(specs_repo, "demo", label="cycle-records", round_num=1)
    _git(specs_repo, "checkout", "--", "demo/spec/용어.md")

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


@pytest.mark.asyncio
async def test_outline_commit_creates_missing_day1_feature_skeletons(tmp_path: Path) -> None:
    repo = _init_v2_specs_repo(tmp_path / "specs")
    # Reopen Outline (D-4) and add a 3rd feature to Outline.md without creating its file.
    (repo / "demo/directions/D-4.md").write_text(
        "---\nkind: outline_revise\nstatus: confirmed\nrecorded_by: blacksmith\ndate: 2026-12-04T00:05:00Z\n---\n"
        "## User words\n알림 기능 추가.\n\n## Directives\n- D1: 알림 기능을 추가한다.\n",
        encoding="utf-8",
    )
    _git(repo, "add", "--", "demo/directions/D-4.md")
    _git(repo, "commit", "-m", "reopen outline")
    outline_path = repo / "demo/spec/Outline.md"
    outline_text = outline_path.read_text(encoding="utf-8").replace(
        "| [2. search](features/2-search/2-search.md) | search 일을 맡습니다. | 1장 |",
        "| [2. search](features/2-search/2-search.md) | search 일을 맡습니다. | 1장 |\n"
        "| [3. 알림](features/3-알림/3-알림.md) | 알림을 보냅니다. | 1장 |",
    )
    outline_path.write_text(outline_text, encoding="utf-8")
    committed = await commit_v2_spec_changes(repo, "demo", node="outline", round_num=1)
    assert committed["committed"] is True
    skeleton = repo / "demo/spec/features/3-알림/3-알림.md"
    assert skeleton.is_file()
    assert "요구사항: 아직 없음" in skeleton.read_text(encoding="utf-8")
    assert "demo/spec/features/3-알림/3-알림.md" in committed["files"]
