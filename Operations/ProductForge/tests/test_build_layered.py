"""BUILD reads layered specs: linked details/ reach every requirement consumer."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from productforge import specs
from productforge.build_activities import run_eval_review, run_prepare, run_worker_task
from productforge.config import results_dir, run_dir
from productforge.models import EvalReviewInput, RunWorkerTaskInput
from test_build_git_ops import _git, _init_target_repo
from test_specs import write
from test_specs_layered import make_layered

SEARCH = """# 검색

## REQ-100: 검색

- AC-100-1: 결과 수는 [한도](details/limits.md)를 따른다.
  - Verify: 한도보다 많은 글을 넣고 결과 수를 센다.
"""
SAVE = """# 메모 저장

## REQ-200: 저장

- AC-200-1: 메모를 저장한다.
  - Verify: 저장한 메모가 보인다.
"""


@pytest.mark.asyncio
async def test_values_held_only_in_details_reach_build_prompts(
    tmp_path: Path, fake_hc_cls: type[Any]
) -> None:
    repo, int_wt, base_sha = _init_target_repo(tmp_path)
    specs_repo = tmp_path / "specs-repo"
    project = make_layered(specs_repo, "demo")
    write(project, "spec/features/search/requirements.md", SEARCH)
    write(project, "spec/features/search/details/limits.md",
          "# 한도\n\n최대 결과 수는 25개다. [순서](order.md)\n")
    write(project, "spec/features/save-note/requirements.md", SAVE)
    assert specs.outline_check(project) == []
    _git(specs_repo, "init", "-q")
    _git(specs_repo, "add", "--", "demo")
    _git(specs_repo, "-c", "user.name=T", "-c", "user.email=t@e.invalid", "commit", "-q", "-m", "spec")
    sha = _git(specs_repo, "rev-parse", "HEAD")
    target = {
        "kind": "external",
        "repo": str(repo),
        "integration_worktree": str(int_wt),
        "integration_branch": "pf/demo",
        "task_branch_prefix": "wt/pf/demo/",
        "worktree_root": str(tmp_path / "worktrees"),
    }
    task = {
        "id": "T1", "goal": "Implement search", "req": ["REQ-100"], "ac": ["AC-100-1"],
        "scope": ["src/"], "executor": "build_complex", "depends_on": [], "check": "true",
    }
    prepared = await run_prepare({
        "project": "demo",
        "plan": {
            "spec": f"Specs@{sha}", "project": "demo", "change_level": "none", "segment": 1,
            "max_parallel": 1, "path": [], "tasks": [task],
        },
        "specs_repo": str(specs_repo),
        "target": target,
    })
    sections = prepared["requirement_sections"]
    assert sections["REQ-100"].startswith("## REQ-100: 검색\n")
    assert "### spec/features/search/details/limits.md\n\n# 한도\n\n최대 결과 수는 25개다." in sections["REQ-100"]
    assert "### spec/features/search/details/order.md\n\n# 순서\n" in sections["REQ-100"]

    root = tmp_path / "state-root"
    wf_id = "pf-demo-build-s1"

    def answer(name: str, result: dict[str, Any]):
        def on_send(*_: Any) -> None:
            path = results_dir(wf_id, root=root) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(result), encoding="utf-8")
        return fake_hc_cls(boot_status={"app": "pi", "state": "idle"}, on_send=on_send)

    criteria = prepared["criteria"]
    await run_worker_task(
        RunWorkerTaskInput(
            workflow_id=wf_id, project="demo", segment=1, task=task,
            criteria=[criteria["AC-100-1"]], spec_sha=sha, requirement_sections=sections,
            target=target, base_commit=base_sha,
        ),
        hc=answer("worker-T1_r1.json", {
            "summary": "구현을 마쳤습니다.", "commits": [], "checks": [],
            "needs_spec": True,
            "questions": [{"requirement": "REQ-100", "text": "Stop here", "blocking": True,
                           "raised_by": "build_complex"}],
        }),
        root=root,
    )
    await run_eval_review(
        EvalReviewInput(
            workflow_id=wf_id, project="demo", segment=1, worktree=str(int_wt),
            pending=[{"ac": "AC-100-1"}], path=[], spec_sha=sha,
            requirement_sections=sections, criteria=criteria,
        ),
        hc=answer("eval_review_r1.json", {
            "summary": "기준을 확인했습니다.",
            "judgments": [{"ac": "AC-100-1", "status": "met", "reason": "ok"}],
        }),
        root=root,
    )
    for node in ("worker-T1", "eval_review"):
        prompt = (run_dir(wf_id, root=root) / f"prompts/{node}_r1.md").read_text(encoding="utf-8")
        assert sections["REQ-100"] in prompt
        assert "25개" in prompt


@pytest.mark.asyncio
async def test_prepare_handles_inline_code_reference_labels_and_inline_link_collisions(
    tmp_path: Path,
) -> None:
    repo, int_wt, _base_sha = _init_target_repo(tmp_path)
    specs_repo = tmp_path / "specs-repo"
    project = make_layered(specs_repo, "demo")
    write(
        project,
        "spec/features/search/requirements.md",
        """# 검색

## REQ-100: 검색

- AC-100-1: 결과 수는 [`limits`]를 따르고 정렬은 [비율](details/order.md)을 따른다.
  - Verify: 한도보다 많은 글을 넣고 결과 수와 순서를 확인한다.

## REQ-101: 속도

- AC-101-1: 요청 한도는 [비율]을 따르고 [result  limit]도 따른다. \\[`limits`]는 글자다.
  - Verify: 연속 요청의 비율 제한을 확인한다.

[`limits`]: details/limits.md
[비율]: details/rate.md
[result limit]: details/result.md
""",
    )
    write(project, "spec/features/search/details/limits.md", "# 한도\n\n최대 결과 수는 25개다.\n")
    write(project, "spec/features/search/details/rate.md", "# 비율\n\n분당 10회다.\n")
    write(project, "spec/features/search/details/result.md", "# 결과\n\n결과 상한이다.\n")
    write(project, "spec/features/save-note/requirements.md", SAVE)
    assert specs.outline_check(project) == []
    _git(specs_repo, "init", "-q")
    _git(specs_repo, "add", "--", "demo")
    _git(specs_repo, "-c", "user.name=T", "-c", "user.email=t@e.invalid", "commit", "-q", "-m", "spec")
    sha = _git(specs_repo, "rev-parse", "HEAD")
    target = {
        "kind": "external",
        "repo": str(repo),
        "integration_worktree": str(int_wt),
        "integration_branch": "pf/demo",
        "task_branch_prefix": "wt/pf/demo/",
        "worktree_root": str(tmp_path / "worktrees"),
    }
    prepared = await run_prepare({
        "project": "demo",
        "plan": {
            "spec": f"Specs@{sha}", "project": "demo", "change_level": "none", "segment": 1,
            "max_parallel": 1, "path": [],
            "tasks": [
                {"id": "T1", "goal": "Search", "req": ["REQ-100"], "ac": ["AC-100-1"],
                 "scope": ["src/"], "executor": "build_complex", "depends_on": [], "check": "true"},
                {"id": "T2", "goal": "Rate", "req": ["REQ-101"], "ac": ["AC-101-1"],
                 "scope": ["src/"], "executor": "build_complex", "depends_on": [], "check": "true"},
            ],
        },
        "specs_repo": str(specs_repo),
        "target": target,
    })
    sections = prepared["requirement_sections"]
    assert "### spec/features/search/details/limits.md" in sections["REQ-100"]
    assert "25개" in sections["REQ-100"]
    assert "### spec/features/search/details/order.md" in sections["REQ-100"]
    assert "### spec/features/search/details/rate.md" not in sections["REQ-100"]
    assert "분당 10회" not in sections["REQ-100"]
    assert "### spec/features/search/details/rate.md" in sections["REQ-101"]
    assert "분당 10회" in sections["REQ-101"]
    assert "### spec/features/search/details/limits.md" not in sections["REQ-101"]
    assert "25개" not in sections["REQ-101"]
    assert "### spec/features/search/details/result.md" in sections["REQ-101"]
    assert "### spec/features/search/details/result.md" not in sections["REQ-100"]
