"""End-to-end tests of ProductForge provider node activities with a fake HcClient."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from productforge.activities import (
    run_draft,
    run_find_issues,
    run_macro_review,
    run_review,
    run_revise,
)
from productforge.config import results_dir
from productforge.executors import command_for
from productforge.models import MacroReviewActivityInput, SpecRoundState


def _base_state(wt: Path, brief: Path) -> SpecRoundState:
    return {
        "workflow_id": "wf-act-1",
        "project": "demo",
        "task": "core",
        "worktree": str(wt),
        "brief": str(brief),
        "requirements": ["REQ-1"],
        "budget": 2,
        "round": 1,
        "status": "running",
        "commit": "",
        "files": [],
        "issues": [],
        "addressed": [],
        "findings": [],
        "open_high_issues": 0,
        "verdict": "",
        "needs_human": False,
        "questions": [],
        "summary": "",
        "results_dir": "",
        "node_log": [],
    }


@pytest.mark.asyncio
async def test_all_spec_round_and_macro_activities_wire_roles_and_state(
    tmp_path: Path, fake_hc_cls: type[Any]
) -> None:
    root = tmp_path / "repo"
    wt = tmp_path / "wt"
    (wt / "demo" / "spec").mkdir(parents=True)
    brief = tmp_path / "brief.md"
    brief.write_text("# Brief\nBuild demo CLI with exit codes.\n", encoding="utf-8")

    state = _base_state(wt, brief)
    res_dir = results_dir("wf-act-1", root=root)

    # 1. draft -> spec_draft_detail (requirement subset)
    def on_draft_send(hc: Any, pane: str, text: str) -> None:
        (wt / "demo" / "spec" / "core.md").write_text(
            "## REQ-1: CLI\n- AC-1-1: Runs\n  - Verify: `demo --help` exits 0\n",
            encoding="utf-8",
        )
        (res_dir / "draft_r1.json").write_text(
            json.dumps(
                {
                    "summary": "요구사항 초안을 작성했습니다.",
                    "files": ["demo/spec/core.md"],
                    "needs_human": False,
                    "questions": [],
                }
            ),
            encoding="utf-8",
        )

    hc_draft = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"}, on_send=on_draft_send)
    upd = await run_draft(state, hc=hc_draft, root=root)
    assert hc_draft.launched[0][1] == wt
    assert hc_draft.launched[0][2] == command_for("spec_draft_detail")
    assert upd["files"] == ["demo/spec/core.md"]
    assert upd["results_dir"] == str(res_dir)
    state.update(upd)

    # 2. find_issues -> spec_issue_finder
    def on_find_send(hc: Any, pane: str, text: str) -> None:
        (res_dir / "find_issues_r1.json").write_text(
            json.dumps(
                {
                    "summary": "사용자 선택이 필요한 중요한 문제를 찾았습니다.",
                    "issues": [
                        {
                            "id": "ISS-1",
                            "severity": "high",
                            "requirement": "REQ-1",
                            "text": "Should config be YAML or TOML?",
                            "needs_human": True,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

    hc_find = fake_hc_cls(boot_status={"app": "codex", "state": "idle"}, on_send=on_find_send)
    upd = await run_find_issues(state, hc=hc_find, root=root)
    assert hc_find.launched[0][2] == command_for("spec_issue_finder")
    assert upd["open_high_issues"] == 1
    assert upd["needs_human"] is True
    assert upd["questions"] == [
        {
            "requirement": "REQ-1",
            "text": "Should config be YAML or TOML?",
            "blocking": True,
            "raised_by": "spec_issue_finder",
        }
    ]
    state.update(upd)

    # 3. revise -> spec_draft_detail
    def on_revise_send(hc: Any, pane: str, text: str) -> None:
        (res_dir / "revise_r1.json").write_text(
            json.dumps(
                {
                    "summary": "지적된 문제를 해결했습니다.",
                    "files": ["demo/spec/core.md"],
                    "addressed": ["ISS-1"],
                    "needs_human": False,
                    "questions": [],
                }
            ),
            encoding="utf-8",
        )

    hc_revise = fake_hc_cls(boot_status={"app": "antigravity", "state": "idle"}, on_send=on_revise_send)
    upd = await run_revise(state, hc=hc_revise, root=root)
    assert hc_revise.launched[0][2] == command_for("spec_draft_detail")
    assert upd["open_high_issues"] == 0
    assert upd["addressed"] == ["ISS-1"]
    state.update(upd)

    # 4. review -> spec_issue_review
    def on_review_send(hc: Any, pane: str, text: str) -> None:
        (res_dir / "review_r1.json").write_text(
            json.dumps(
                {
                    "summary": "명세가 검토를 통과했습니다.",
                    "verdict": "pass",
                    "findings": [],
                    "needs_human": False,
                }
            ),
            encoding="utf-8",
        )

    hc_review = fake_hc_cls(boot_status={"app": "claude-code", "state": "idle"}, on_send=on_review_send)
    upd = await run_review(state, hc=hc_review, root=root)
    assert hc_review.launched[0][2] == command_for("spec_issue_review")
    assert upd["verdict"] == "pass"
    assert upd["open_high_issues"] == 0

    # 5. macro_review -> spec_macro_review with digest echo enforcement
    expected_digest = "sha256:" + hashlib.sha256(b"integrated").hexdigest()
    macro_res_dir = results_dir("wf-macro-1", root=root)

    def on_macro_send(hc: Any, pane: str, text: str) -> None:
        macro_res_dir.mkdir(parents=True, exist_ok=True)
        # First turn echoes wrong digest -> triggers 1 corrective prompt -> second turn echoes exact digest.
        digest_to_write = (
            "sha256:" + "0" * 64 if len(hc.sent) == 1 else expected_digest
        )
        (macro_res_dir / "macro_review_r1.json").write_text(
            json.dumps(
                {
                    "summary": "통합 명세가 완성되었습니다.",
                    "verdict": "pass",
                    "digest": digest_to_write,
                    "findings": [],
                }
            ),
            encoding="utf-8",
        )

    hc_macro = fake_hc_cls(boot_status={"app": "claude-code", "state": "idle"}, on_send=on_macro_send)
    macro_out = await run_macro_review(
        MacroReviewActivityInput(
            workflow_id="wf-macro-1",
            project="demo",
            worktree=str(wt),
            digest=expected_digest,
            commit="a" * 40,
            open_high_issues=0,
        ),
        hc=hc_macro,
        root=root,
    )
    assert hc_macro.launched[0][2] == command_for("spec_macro_review")
    assert len(hc_macro.sent) == 2  # digest mismatch triggered one corrective prompt
    assert macro_out["digest"] == expected_digest
    assert macro_out["verdict"] == "pass"

    prompts = list((root / "States" / "Operations" / "productforge" / "runs").glob("*/prompts/*.md"))
    assert len(prompts) == 5
    for prompt_file in prompts:
        prompt = prompt_file.read_text(encoding="utf-8")
        assert 'Set `"summary"` to Korean (한국어): 1–2 short sentences, at most 200 characters' in prompt
        assert "phone notice" in prompt and "no hashes, paths, or IDs" in prompt
        assert "Only summary changes language" in prompt
