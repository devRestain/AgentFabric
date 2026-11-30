"""Temporal Activity implementations for ProductForge SPEC_LOOP."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from temporalio import activity

from productforge.config import results_dir as state_results_dir
from productforge.config import run_dir as state_run_dir
from productforge.config import validate_project_id
from productforge.git_ops import commit_spec_changes, head_commit
from productforge.hc_client import HcClient, make_pane_name, run_interactive_node
from productforge.models import (
    CommitSpecInput,
    MacroReviewActivityInput,
    ReadinessGateInput,
    SpecRoundState,
    SpecSnapshotInput,
)
from productforge.schemas import schema_json


def _attempt() -> int:
    return activity.info().attempt if activity.in_activity() else 1


def _read_brief(brief_path: str) -> str:
    path = Path(brief_path)
    if not path.is_file():
        raise FileNotFoundError(f"Brief file does not exist: {path}")
    return path.read_text(encoding="utf-8")


def _normalize_questions(
    raw_questions: list[dict[str, Any]],
    default_role: str,
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in raw_questions:
        normalized.append(
            {
                "requirement": str(item["requirement"]),
                "text": str(item["text"]),
                "blocking": bool(item["blocking"]),
                "raised_by": str(item.get("raised_by") or default_role),
            }
        )
    return normalized


def _spec_format_rules(project: str) -> str:
    return f"""## Required Spec Markdown Format (parsed by the readiness gate)
- Edit ONLY files under `{project}/spec/*.md` inside the worktree.
- NEVER write files under `{project}/questions/`, `{project}/decisions/`, or anywhere outside `{project}/spec/`.
- NEVER create question files yourself; return any open questions in the JSON `questions` array.
- Every requirement heading line MUST be formatted exactly as:
  `## REQ-<n>: <title>`
- Every acceptance criterion bullet MUST be formatted as:
  `- AC-<n>-<m>: <criterion>`
- Immediately follow every AC bullet with an indented verification bullet:
  `  - Verify: <command in backticks with expected result | observable behavior>`"""


async def run_draft(
    state: SpecRoundState,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Draft spec files under <project>/spec/ using the spec_writer role."""
    wf_id = state["workflow_id"]
    project = validate_project_id(state["project"])
    round_num = state["round"]
    worktree = Path(state["worktree"])
    brief_text = _read_brief(state["brief"])
    r_dir = state_run_dir(wf_id, root=root)
    res_dir = state_results_dir(wf_id, root=root)
    result_path = res_dir / f"draft_r{round_num}.json"
    reqs_text = ", ".join(state["requirements"]) if state["requirements"] else "(all in brief)"

    prompt = f"""# Task: Draft Specification ({project} / {state["task"]}, Round {round_num})

You are acting as the `spec_writer` in ProductForge's automated `spec_round` workflow.

## Scope and Constraints
- Worktree: `{worktree}`
- Project: `{project}`
- Task: `{state["task"]}`
- Assigned requirements: {reqs_text}
- Brief file: `{state["brief"]}`
- Do NOT run git commands, do NOT launch subagents or extra terminals.
- In `{worktree}`, edit ONLY files under `{worktree}/{project}/spec/`. The ONLY file you may write outside `{worktree}/{project}/spec/` is the JSON result file at `{result_path}`.

{_spec_format_rules(project)}

## Brief Content
{brief_text}

## Deliverables
1. Draft concise, testable Markdown specification file(s) under `{worktree}/{project}/spec/`.
2. Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{schema_json("draft")}
```

- List every written file in `"files"` as a path relative to the worktree (for example `"{project}/spec/{state["task"]}.md"`).
- Set `"summary"` to Korean (한국어): 1–2 short sentences, at most 200 characters, for the owner reading a phone notice. Use plain words, no hashes, paths, or IDs. Only summary changes language; keep existing language rules for spec text, issue texts, and file contents.
- Set `"needs_human": false` and `"questions": []` unless a genuine product ambiguity blocks drafting; if `"needs_human": true`, include at least one question object with `"blocking": true` and `"raised_by": "spec_writer"`.
After writing the spec file(s) and `{result_path}`, stop immediately and reply "Done.".
"""
    res = await run_interactive_node(
        role="spec_writer",
        node="draft",
        prompt=prompt,
        result_path=result_path,
        workflow_id=wf_id,
        round_num=round_num,
        cwd=worktree,
        run_dir=r_dir,
        project=project,
        hc=hc,
    )
    new_questions = _normalize_questions(res.get("questions", []), "spec_writer")
    entry = {
        "node": "draft",
        "role": "spec_writer",
        "round": round_num,
        "pane": make_pane_name(wf_id, "draft", round_num),
        "attempt": _attempt(),
        "result_path": str(result_path),
        "files": list(res["files"]),
        "needs_human": bool(res["needs_human"]),
    }
    return {
        "files": list(res["files"]),
        "summary": res["summary"],
        "needs_human": bool(res["needs_human"]),
        "questions": [*state.get("questions", []), *new_questions],
        "results_dir": str(res_dir),
        "node_log": [*state.get("node_log", []), entry],
    }


async def draft_node(state: SpecRoundState) -> dict[str, Any]:
    """LangGraph activity node for drafting spec files."""
    return await run_draft(state)


async def run_find_issues(
    state: SpecRoundState,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Inspect <project>/spec/ for flaws using the issue_finder role."""
    wf_id = state["workflow_id"]
    project = validate_project_id(state["project"])
    round_num = state["round"]
    worktree = Path(state["worktree"])
    brief_text = _read_brief(state["brief"])
    r_dir = state_run_dir(wf_id, root=root)
    res_dir = state_results_dir(wf_id, root=root)
    result_path = res_dir / f"find_issues_r{round_num}.json"
    reqs_text = ", ".join(state["requirements"]) if state["requirements"] else "(all in brief)"

    prior_section = ""
    if round_num > 1 and state.get("findings"):
        prior_section = (
            "\n## Prior Round Review Findings\n```json\n"
            + json.dumps(state["findings"], indent=2)
            + "\n```\n"
        )

    prompt = f"""# Task: Find Specification Issues ({project} / {state["task"]}, Round {round_num})

You are acting as the `issue_finder` in ProductForge's automated `spec_round` workflow.

## Scope and Constraints
- Worktree (READ-ONLY): `{worktree}`
- Spec directory to inspect: `{worktree}/{project}/spec/`
- Assigned requirements: {reqs_text}
- Do NOT edit any files in `{worktree}`. Do NOT write question files.
- The ONLY file you may write is the JSON result file at `{result_path}`.
- Do NOT run git commands, do NOT launch subagents or extra terminals.

## Brief Content
{brief_text}
{prior_section}
## What to Check
- Contradictions, ambiguities, missing edge cases, and gaps against the brief.
- Missing `## REQ-<n>: <title>` headings, missing `- AC-<n>-<m>: <criterion>` bullets, or missing/unverifiable `  - Verify: ...` lines.

## Deliverables
Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{schema_json("find_issues")}
```

- Assign each issue an `"id"` (e.g. `"ISS-1"`), `"severity"` (`"high"`, `"medium"`, or `"low"`), `"requirement"` (e.g. `"REQ-1"`), `"text"`, and `"needs_human"`.
- Set `"needs_human": true` on an issue ONLY if a product decision genuinely requires human input.
- Set `"summary"` to Korean (한국어): 1–2 short sentences, at most 200 characters, for the owner reading a phone notice. Use plain words, no hashes, paths, or IDs. Only summary changes language; keep existing language rules for spec text, issue texts, and file contents.
After writing `{result_path}`, stop immediately and reply "Done.".
"""
    res = await run_interactive_node(
        role="issue_finder",
        node="find_issues",
        prompt=prompt,
        result_path=result_path,
        workflow_id=wf_id,
        round_num=round_num,
        cwd=worktree,
        run_dir=r_dir,
        project=project,
        hc=hc,
    )
    issues = list(res["issues"])
    human_questions = [
        {
            "requirement": str(item["requirement"]),
            "text": str(item["text"]),
            "blocking": True,
            "raised_by": "issue_finder",
        }
        for item in issues
        if item.get("needs_human")
    ]
    needs_human = bool(human_questions)
    open_high = sum(1 for item in issues if item.get("severity") == "high")
    entry = {
        "node": "find_issues",
        "role": "issue_finder",
        "round": round_num,
        "pane": make_pane_name(wf_id, "find_issues", round_num),
        "attempt": _attempt(),
        "result_path": str(result_path),
        "issue_count": len(issues),
        "open_high_issues": open_high,
        "needs_human": needs_human,
    }
    return {
        "issues": issues,
        "open_high_issues": open_high,
        "summary": res["summary"],
        "needs_human": needs_human,
        "questions": [*state.get("questions", []), *human_questions],
        "results_dir": str(res_dir),
        "node_log": [*state.get("node_log", []), entry],
    }


async def find_issues_node(state: SpecRoundState) -> dict[str, Any]:
    """LangGraph activity node for finding specification issues."""
    return await run_find_issues(state)


async def run_revise(
    state: SpecRoundState,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Revise spec files under <project>/spec/ using the spec_writer role."""
    wf_id = state["workflow_id"]
    project = validate_project_id(state["project"])
    round_num = state["round"]
    worktree = Path(state["worktree"])
    r_dir = state_run_dir(wf_id, root=root)
    res_dir = state_results_dir(wf_id, root=root)
    result_path = res_dir / f"revise_r{round_num}.json"
    issues_json = json.dumps(state.get("issues", []), indent=2)

    prompt = f"""# Task: Revise Specification ({project} / {state["task"]}, Round {round_num})

You are acting as the `spec_writer` revising `{worktree}/{project}/spec/` to address the issues below.

## Scope and Constraints
- Worktree: `{worktree}`
- Project: `{project}`
- Do NOT run git commands, do NOT launch subagents or extra terminals.
- In `{worktree}`, edit ONLY files under `{worktree}/{project}/spec/`. The ONLY file you may write outside `{worktree}/{project}/spec/` is the JSON result file at `{result_path}`.

{_spec_format_rules(project)}

## Issues to Address
```json
{issues_json}
```

## Deliverables
1. Update the Markdown spec file(s) under `{worktree}/{project}/spec/` to resolve the issues cleanly while keeping every requirement verifiable.
2. Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{schema_json("revise")}
```

- List modified files in `"files"` relative to the worktree, and list addressed issue IDs in `"addressed"`.
- Set `"summary"` to Korean (한국어): 1–2 short sentences, at most 200 characters, for the owner reading a phone notice. Use plain words, no hashes, paths, or IDs. Only summary changes language; keep existing language rules for spec text, issue texts, and file contents.
- Set `"needs_human": false` and `"questions": []` unless human input is strictly required; if `"needs_human": true`, include at least one question with `"blocking": true` and `"raised_by": "spec_writer"`.
After writing the updated spec file(s) and `{result_path}`, stop immediately and reply "Done.".
"""
    res = await run_interactive_node(
        role="spec_writer",
        node="revise",
        prompt=prompt,
        result_path=result_path,
        workflow_id=wf_id,
        round_num=round_num,
        cwd=worktree,
        run_dir=r_dir,
        project=project,
        hc=hc,
    )
    new_questions = _normalize_questions(res.get("questions", []), "spec_writer")
    addressed = list(res["addressed"])
    addressed_set = set(addressed)
    remaining_high = sum(
        1
        for item in state.get("issues", [])
        if item.get("severity") == "high" and item.get("id") not in addressed_set
    )
    merged_files = sorted(set([*state.get("files", []), *res["files"]]))
    entry = {
        "node": "revise",
        "role": "spec_writer",
        "round": round_num,
        "pane": make_pane_name(wf_id, "revise", round_num),
        "attempt": _attempt(),
        "result_path": str(result_path),
        "files": list(res["files"]),
        "addressed": addressed,
        "needs_human": bool(res["needs_human"]),
    }
    return {
        "files": merged_files,
        "addressed": addressed,
        "open_high_issues": remaining_high,
        "summary": res["summary"],
        "needs_human": bool(res["needs_human"]),
        "questions": [*state.get("questions", []), *new_questions],
        "results_dir": str(res_dir),
        "node_log": [*state.get("node_log", []), entry],
    }


async def revise_node(state: SpecRoundState) -> dict[str, Any]:
    """LangGraph activity node for revising spec files."""
    return await run_revise(state)


async def run_review(
    state: SpecRoundState,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Review revised spec files and return pass/fail verdict via round_reviewer."""
    wf_id = state["workflow_id"]
    project = validate_project_id(state["project"])
    round_num = state["round"]
    worktree = Path(state["worktree"])
    brief_text = _read_brief(state["brief"])
    r_dir = state_run_dir(wf_id, root=root)
    res_dir = state_results_dir(wf_id, root=root)
    result_path = res_dir / f"review_r{round_num}.json"
    issues_json = json.dumps(state.get("issues", []), indent=2)
    addressed_json = json.dumps(state.get("addressed", []), indent=2)

    prompt = f"""# Task: Round Specification Review ({project} / {state["task"]}, Round {round_num} of {state["budget"]})

You are acting as the `round_reviewer` reviewing `{worktree}/{project}/spec/` after revision.

## Scope and Constraints
- Worktree (READ-ONLY): `{worktree}`
- Spec directory to inspect: `{worktree}/{project}/spec/`
- Do NOT edit any files in `{worktree}`. Do NOT write question files.
- The ONLY file you may write is the JSON result file at `{result_path}`.
- Do NOT run git commands, do NOT launch subagents or extra terminals.

## Brief Content
{brief_text}

## Issues Raised Earlier This Round
```json
{issues_json}
```

## Issue IDs Claimed Addressed
```json
{addressed_json}
```

## Deliverables
Evaluate whether the spec under `{worktree}/{project}/spec/` resolves all high-severity issues, satisfies the brief, and has exact `## REQ-<n>: <title>`, `- AC-<n>-<m>: <criterion>`, and `  - Verify: ...` formatting.
Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{schema_json("review")}
```

- Use `"verdict": "pass"` ONLY when no high-severity issues remain and criteria are verifiable; otherwise use `"verdict": "fail"` and list every remaining issue in `"findings"`.
- Set `"summary"` to Korean (한국어): 1–2 short sentences, at most 200 characters, for the owner reading a phone notice. Use plain words, no hashes, paths, or IDs. Only summary changes language; keep existing language rules for spec text, issue texts, and file contents.
- Set `"needs_human": false` unless a genuine ambiguity requires human input (in which case include `"questions"`).
After writing `{result_path}`, stop immediately and reply "Done.".
"""
    res = await run_interactive_node(
        role="round_reviewer",
        node="review",
        prompt=prompt,
        result_path=result_path,
        workflow_id=wf_id,
        round_num=round_num,
        cwd=worktree,
        run_dir=r_dir,
        project=project,
        hc=hc,
    )
    findings = list(res["findings"])
    open_high = sum(1 for f in findings if f.get("severity") == "high")
    needs_human = bool(res["needs_human"])
    new_questions = _normalize_questions(res.get("questions", []), "round_reviewer")
    if needs_human and not new_questions:
        if findings:
            new_questions = [
                {
                    "requirement": str(f["requirement"]),
                    "text": str(f["text"]),
                    "blocking": True,
                    "raised_by": "round_reviewer",
                }
                for f in findings
            ]
        else:
            new_questions = [
                {
                    "requirement": (state["requirements"][0] if state["requirements"] else "REQ-1"),
                    "text": str(res["summary"]),
                    "blocking": True,
                    "raised_by": "round_reviewer",
                }
            ]
    entry = {
        "node": "review",
        "role": "round_reviewer",
        "round": round_num,
        "pane": make_pane_name(wf_id, "review", round_num),
        "attempt": _attempt(),
        "result_path": str(result_path),
        "verdict": res["verdict"],
        "finding_count": len(findings),
        "open_high_issues": open_high,
        "needs_human": needs_human,
    }
    return {
        "verdict": res["verdict"],
        "findings": findings,
        "open_high_issues": open_high,
        "summary": res["summary"],
        "needs_human": needs_human,
        "questions": [*state.get("questions", []), *new_questions],
        "results_dir": str(res_dir),
        "node_log": [*state.get("node_log", []), entry],
    }


async def review_node(state: SpecRoundState) -> dict[str, Any]:
    """LangGraph activity node for reviewing revised spec files."""
    return await run_review(state)


@activity.defn(name="commit_spec")
async def commit_spec_activity(params: CommitSpecInput) -> dict[str, Any]:
    """Commit <project>/spec changes in the task worktree, skipping if unchanged."""
    return await commit_spec_changes(
        worktree=params.worktree,
        project=params.project,
        node=params.node,
        round_num=params.round,
    )


@activity.defn(name="compute_spec_snapshot")
async def compute_spec_snapshot_activity(params: SpecSnapshotInput) -> dict[str, Any]:
    """Compute productforge.gate.spec_digest and current HEAD commit SHA."""
    import productforge.gate as gate

    project = validate_project_id(params.project)
    wt = Path(params.worktree)
    digest = gate.spec_digest(wt / project)
    commit = await head_commit(wt)
    return {"digest": digest, "commit": commit}


async def run_macro_review(
    params: MacroReviewActivityInput,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Run the interactive macro_reviewer (Opus) pane against the exact integrated digest."""
    project = validate_project_id(params.project)
    worktree = Path(params.worktree)
    r_dir = state_run_dir(params.workflow_id, root=root)
    res_dir = state_results_dir(params.workflow_id, root=root)
    result_path = res_dir / "macro_review_r1.json"

    prompt = f"""# Task: Macro Specification Review ({project})

You are acting as the `macro_reviewer` reviewing the integrated specification set for `{project}`.

## Scope and Constraints
- Integration worktree (READ-ONLY): `{worktree}`
- Project directory to inspect: `{worktree}/{project}/` (`spec/`, `decisions/`, `questions/`)
- Commit SHA: `{params.commit}`
- Exact spec digest: `{params.digest}`
- Reported open high-severity issues: {params.open_high_issues}
- Do NOT edit any files in `{worktree}`.
- The ONLY file you may write is the JSON result file at `{result_path}`.
- Do NOT run git commands, do NOT launch subagents or extra terminals.

## Deliverables
Review cross-file consistency, requirement completeness, absence of contradictions, and verifiable `AC-<n>-<m>` / `Verify:` criteria across `{worktree}/{project}/spec/`.
Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{schema_json("macro_review")}
```

- `"digest"` MUST echo this exact string: `"{params.digest}"`.
- Set `"summary"` to Korean (한국어): 1–2 short sentences, at most 200 characters, for the owner reading a phone notice. Use plain words, no hashes, paths, or IDs. Only summary changes language; keep existing language rules for spec text, issue texts, and file contents.
- Use `"verdict": "pass"` ONLY if the integrated specification is consistent, complete, and ready for human PR approval; otherwise `"verdict": "fail"` with concrete `"findings"`.
After writing `{result_path}`, stop immediately and reply "Done.".
"""
    return await run_interactive_node(
        role="macro_reviewer",
        node="macro_review",
        prompt=prompt,
        result_path=result_path,
        workflow_id=params.workflow_id,
        round_num=1,
        cwd=worktree,
        run_dir=r_dir,
        project=project,
        expected_digest=params.digest,
        hc=hc,
    )


@activity.defn(name="macro_review")
async def macro_review_activity(params: MacroReviewActivityInput) -> dict[str, Any]:
    """Temporal Activity entrypoint for running the interactive macro_reviewer pane."""
    return await run_macro_review(params)


@activity.defn(name="run_readiness_gate")
async def run_readiness_gate_activity(params: ReadinessGateInput) -> dict[str, Any]:
    """Run productforge.gate.check for SPEC.md §6 readiness verification."""
    import productforge.gate as gate

    project = validate_project_id(params.project)
    result = gate.check(
        Path(params.worktree),
        project,
        open_high_issues=params.open_high_issues,
        macro=params.macro,
    )
    return {
        "ready": bool(result["ready"]),
        "failures": list(result["failures"]),
    }
