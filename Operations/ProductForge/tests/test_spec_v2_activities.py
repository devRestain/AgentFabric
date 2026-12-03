"""Unit tests for revision 2 provider activities, prompts, git helpers, and W1 bridges."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import types
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from temporalio.common import RetryPolicy

import productforge
from productforge.config import results_dir
from productforge.executors import command_for
from productforge.git_ops import head_commit
from productforge.graph import NODE_ACTIVITY_METADATA
from productforge.models import SpecFeatureState
from productforge.spec_feature_graph import (
    DetailActivityInput,
    EnsureFeatureWorktreeInput,
    IntegratedReviewActivityInput,
    OutlineActivityInput,
    WriteQuestionsInput,
    build_spec_feature_graph,
)
from productforge.spec_v2_activities import (
    commit_feature_spec_changes,
    commit_v2_record_changes,
    commit_v2_spec_changes,
    ensure_feature_worktree_activity,
    feature_worktree_path,
    run_detail,
    run_feature_fix,
    run_feature_issues,
    run_feature_review,
    run_feature_revise,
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


def _install_w1_specs_double(monkeypatch: pytest.MonkeyPatch, features: list[str] | None = None) -> types.ModuleType:
    """Install a contract-faithful fake `productforge.specs` matching impl.md section 2."""
    features = features or ["auth", "search"]
    specs_mod = types.ModuleType("productforge.specs")

    def parse_index(project_dir: Path) -> dict[str, Any]:
        items = []
        for idx, fid in enumerate(features, start=1):
            lo = idx * 100
            items.append(
                {
                    "id": fid,
                    "file": f"features/{fid}.md",
                    "band": [lo, lo + 99],
                    "summary": f"{fid} 기능 설명",
                }
            )
        return {"title": project_dir.name, "features": items}

    def parse_directions(project_dir: Path) -> list[dict[str, Any]]:
        d_dir = project_dir / "directions"
        if not d_dir.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for path in sorted(d_dir.glob("D-*.md"), key=lambda p: int(p.stem.split("-")[1])):
            text = path.read_text(encoding="utf-8")
            parts = text.split("---", 2)
            fields: dict[str, str] = {}
            for line in parts[1].strip().splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    fields[k.strip()] = v.strip()
            body = parts[2]
            user_words = ""
            directives: list[str] = []
            section = None
            for line in body.splitlines():
                if line.strip() == "## User words":
                    section = "user"
                elif line.strip() == "## Directives":
                    section = "dir"
                elif section == "user":
                    user_words += line + "\n"
                elif section == "dir" and line.strip().startswith("- "):
                    directives.append(line.strip()[2:].strip())
            out.append(
                {
                    "id": path.stem,
                    "n": int(path.stem.split("-")[1]),
                    "kind": fields["kind"],
                    "status": fields["status"],
                    "recorded_by": fields.get("recorded_by", "blacksmith"),
                    "date": fields.get("date", ""),
                    "user_words": user_words.strip(),
                    "directives": directives,
                }
            )
        return out

    def next_number(project_dir: Path, kind: str) -> int:
        folder = {"D": "directions", "Q": "questions", "ADR": "decisions", "C": "cycles"}[kind]
        target = project_dir / folder
        if not target.is_dir():
            return 1
        nums = [
            int(p.stem.split("-")[1])
            for p in target.glob(f"{kind}-*.md")
            if p.stem.split("-")[1].isdigit()
        ]
        return (max(nums) + 1) if nums else 1

    def write_question(project_dir: Path, question: dict[str, Any], n: int) -> Path:
        q_dir = project_dir / "questions"
        q_dir.mkdir(parents=True, exist_ok=True)
        path = q_dir / f"Q-{n}.md"
        blocking = "true" if question.get("blocking", True) else "false"
        content = (
            "---\n"
            f"blocking: {blocking}\n"
            f"requirement: {question['requirement']}\n"
            f"raised_by: {question.get('raised_by', 'productforge')}\n"
            "status: open\n"
            "answer: null\n"
            "---\n"
            f"{question['text']}\n"
        )
        path.write_text(content, encoding="utf-8")
        return path

    specs_mod.parse_index = parse_index  # type: ignore[attr-defined]
    specs_mod.parse_directions = parse_directions  # type: ignore[attr-defined]
    specs_mod.next_number = next_number  # type: ignore[attr-defined]
    specs_mod.write_question = write_question  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "productforge.specs", specs_mod)
    monkeypatch.setattr(productforge, "specs", specs_mod, raising=False)
    return specs_mod


def test_spec_feature_graph_uses_temporal_metadata_and_no_langgraph_retry_policy() -> None:
    g = build_spec_feature_graph()
    assert NODE_ACTIVITY_METADATA["heartbeat_timeout"] == timedelta(seconds=35)
    for node_name in ("find_issues", "revise", "review", "fix"):
        spec = g.nodes[node_name]
        assert spec.retry_policy is None
        assert spec.metadata is not None
        assert spec.metadata["execute_in"] == "activity"
        assert spec.metadata["heartbeat_timeout"] == timedelta(seconds=35)
        assert isinstance(spec.metadata["retry_policy"], RetryPolicy)
    for wf_node in ("commit_revise", "commit_fix", "finalize"):
        assert g.nodes[wf_node].metadata == {"execute_in": "workflow"}


@pytest.mark.asyncio
async def test_all_v2_provider_activities_wire_roles_prompts_and_schemas(
    tmp_path: Path, fake_hc_cls: type[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    wt = _init_v2_specs_repo(tmp_path / "specs-wt")
    _install_w1_specs_double(monkeypatch)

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

    # 2. detail (batched) -> spec_draft_full
    detail_res_dir = results_dir("wf-cycle-1", root=root)

    def on_detail_send(hc: Any, pane: str, text: str) -> None:
        (detail_res_dir / "detail-b1_r1.json").write_text(
            json.dumps(
                {
                    "summary": "검색 기능의 상세 인수 기준을 작성했습니다.",
                    "files": ["demo/spec/features/search.md"],
                    "needs_human": False,
                    "questions": [],
                    "outline_proposals": [],
                }
            ),
            encoding="utf-8",
        )

    hc_detail = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"}, on_send=on_detail_send)
    det = await run_detail(
        DetailActivityInput(
            workflow_id="wf-cycle-1",
            project="demo",
            worktree=str(wt),
            cycle=1,
            outline_approval="D-2",
            batch_features=["search"],
            batch_index=1,
            total_batches=2,
            carried_findings=[],
            adjustments=["D-3"],
        ),
        hc=hc_detail,
        root=root,
    )
    assert hc_detail.launched[0][2] == command_for("spec_draft_full")
    assert det["files"] == ["demo/spec/features/search.md"]

    # 3. spec_feature nodes (find_issues -> revise -> review -> fix)
    feat_wf = "wf-cycle-1-f-search"
    feat_res_dir = results_dir(feat_wf, root=root)
    base_sha = await head_commit(wt)
    feat_state: SpecFeatureState = {
        "workflow_id": feat_wf,
        "project": "demo",
        "feature": "search",
        "cycle": 1,
        "worktree": str(wt),
        "branch": "wt/demo/search-c1",
        "base_commit": base_sha,
        "review_budget": 5,
        "reviews": 0,
        "status": "running",
        "commit": base_sha,
        "files": [],
        "issues": [],
        "addressed": [],
        "findings": [],
        "carried_findings": [],
        "verdict": "",
        "needs_human": False,
        "questions": [],
        "summary": "",
        "results_dir": "",
        "node_log": [],
    }

    # 3a. find_issues -> spec_issue_finder
    def on_fi(hc: Any, pane: str, text: str) -> None:
        (feat_res_dir / "feature_issues_r1.json").write_text(
            json.dumps(
                {
                    "summary": "빈 검색어 처리가 빠져 있습니다.",
                    "issues": [
                        {
                            "id": "ISS-1",
                            "severity": "high",
                            "requirement": "REQ-200",
                            "text": "GPT_ISSUE_MARKER: empty query behavior missing",
                            "needs_human": False,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

    hc_fi = fake_hc_cls(boot_status={"app": "pi", "state": "idle"}, on_send=on_fi)
    feat_state.update(await run_feature_issues(feat_state, hc=hc_fi, root=root))
    assert hc_fi.launched[0][2] == command_for("spec_issue_finder")

    # 3b. revise -> spec_draft_detail
    def on_rev(hc: Any, pane: str, text: str) -> None:
        (feat_res_dir / "feature_revise_r1.json").write_text(
            json.dumps(
                {
                    "summary": "빈 검색어 동작을 추가했습니다.",
                    "files": ["demo/spec/features/search.md"],
                    "addressed": ["ISS-1"],
                    "needs_human": False,
                    "questions": [],
                }
            ),
            encoding="utf-8",
        )

    hc_rev = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"}, on_send=on_rev)
    feat_state.update(await run_feature_revise(feat_state, hc=hc_rev, root=root))
    assert hc_rev.launched[0][2] == command_for("spec_draft_detail")

    # 3c. review -> spec_issue_review
    def on_review(hc: Any, pane: str, text: str) -> None:
        (feat_res_dir / "feature_review_r1.json").write_text(
            json.dumps(
                {
                    "summary": "검증 명령의 종료 코드 기준이 모호합니다.",
                    "verdict": "fail",
                    "findings": [
                        {
                            "severity": "high",
                            "requirement": "REQ-200",
                            "text": "SONNET_FINDING_MARKER: verify exit code",
                        }
                    ],
                    "needs_human": False,
                    "questions": [],
                }
            ),
            encoding="utf-8",
        )

    hc_review = fake_hc_cls(boot_status={"app": "claude", "state": "idle"}, on_send=on_review)
    feat_state.update(await run_feature_review(feat_state, hc=hc_review, root=root))
    assert hc_review.launched[0][2] == command_for("spec_issue_review")
    assert feat_state["reviews"] == 1

    # 3d. fix -> spec_draft_detail (receives Sonnet findings ONLY, NOT GPT find_issues!)
    def on_fix(hc: Any, pane: str, text: str) -> None:
        (feat_res_dir / "fix_r1.json").write_text(
            json.dumps(
                {
                    "summary": "종료 코드 검증 기준을 명확히 고쳤습니다.",
                    "files": ["demo/spec/features/search.md"],
                    "addressed": ["REQ-200"],
                    "needs_human": False,
                    "questions": [],
                }
            ),
            encoding="utf-8",
        )

    hc_fix = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"}, on_send=on_fix)
    feat_state.update(await run_feature_fix(feat_state, hc=hc_fix, root=root))
    assert hc_fix.launched[0][2] == command_for("spec_draft_detail")
    fix_prompt = (
        root / "States" / "Operations" / "productforge" / "runs" / feat_wf / "prompts" / "fix_r1.md"
    ).read_text(encoding="utf-8")
    assert "SONNET_FINDING_MARKER" in fix_prompt
    assert "GPT_ISSUE_MARKER" not in fix_prompt

    # 4. integrated_review -> spec_macro_review with exact digest echo enforcement
    expected_digest = "sha256:" + hashlib.sha256(b"integrated-v2").hexdigest()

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
    assert len(prompts) == 7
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

    # 2. commit_feature_spec_changes rejects edits outside <project>/spec/features/<fid>.md cleanly.
    (wt_path / "demo" / "spec" / "index.md").write_text("# tampered\n", encoding="utf-8")
    viol = await commit_feature_spec_changes(
        wt_path, "demo", "search", node="revise", cycle=2, round_num=1
    )
    assert viol["scope_violation"] is True
    assert viol["committed"] is False
    assert viol["violating_files"] == ["demo/spec/index.md"]
    assert await head_commit(wt_path) == base_sha

    # Revert tamper, edit only allowed feature file -> commits cleanly and skips on retry.
    _git(wt_path, "checkout", "--", "demo/spec/index.md")
    (wt_path / "demo" / "spec" / "features" / "search.md").write_text(
        "# 검색\n\n## REQ-200: 검색 개선\n- AC-200-1: 동작함\n  - Verify: `true`\n",
        encoding="utf-8",
    )
    ok = await commit_feature_spec_changes(
        wt_path,
        "demo",
        "search",
        node="revise",
        cycle=2,
        round_num=1,
        declared_files=["demo/spec/features/search.md"],
    )
    assert ok["scope_violation"] is False and ok["committed"] is True
    retry_ok = await commit_feature_spec_changes(
        wt_path, "demo", "search", node="revise", cycle=2, round_num=1
    )
    assert retry_ok["committed"] is False and retry_ok["commit"] == ok["commit"]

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
    _install_w1_specs_double(monkeypatch)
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
