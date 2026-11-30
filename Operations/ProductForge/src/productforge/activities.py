"""Temporal Activity implementations for ProductForge SPEC_LOOP."""

from __future__ import annotations

import json
import re
from datetime import datetime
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
    ChangeActivityInput,
    MacroReviewActivityInput,
    ReadinessGateInput,
    SpecRoundState,
    SpecSnapshotInput,
)
from productforge.schemas import _validate_writer_files, schema_json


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


def _spec_format_rules(project: str, level: int = 2) -> str:
    if level < 2:
        return f"""## Spec Markdown Format
- Edit ONLY files under `{project}/spec/*.md` inside the worktree.
- NEVER write question files; return questions in JSON.
- Requirement headings use exactly `## REQ-<n>: <title>`.
- AC/Verify coverage is NOT required at this level; preserve existing criteria."""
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


def _level_rules(state: SpecRoundState) -> str:
    level = state.get("level", 2)
    rules = {
        0: "Skeleton: goal, scope, glossary, main flows, requirement titles and one-line intent, open points. Check coherence only. Missing acceptance criteria or Verify methods are NOT issues and must not fail review.",
        1: "Behavior: expected behavior per requirement. Check missing flows and contradictions. AC/Verify coverage is NOT required and must not fail review.",
        2: "Acceptance: acceptance criteria, verification methods and edge cases. Check exact REQ/AC/Verify formatting and verifiable criteria. Readiness is a level-2/submission concern.",
    }
    if type(level) is not int or level not in rules:
        raise ValueError("level must be 0, 1 or 2")
    requirements = ", ".join(state.get("requirements", [])) or "all requirements"
    return f"## Level {level}\n{rules[level]}\nAssigned requirements: {requirements}. Edit/review only these requirement sections; preserve all other sections.\n"


def _flow_front_matter(path: Path) -> tuple[dict[str, str], str]:
    """Local flat parser; deduplicate with productforge.modes when T16 lands."""
    from productforge.gate import _text_scalar

    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError(f"{path.name}: missing flat front matter")
    end = lines.index("---", 1)
    fields: dict[str, str] = {}
    for line in lines[1:end]:
        if not line.strip():
            continue
        match = re.fullmatch(r"([a-z_]+):\s*(.*?)\s*", line)
        if not match or match[1] in fields:
            raise ValueError(f"{path.name}: invalid or duplicate front matter")
        fields[match[1]] = _text_scalar(match[2])
    return fields, "\n".join(lines[end + 1:])


def _steering_context(worktree: Path, project: str) -> tuple[str, list[str]]:
    """Read every steering record and retain verbatim words with qualified directives.

    Local parser marked for deduplication with productforge.modes (T16).
    """
    directory = worktree / project / "steering"
    records: list[str] = []
    directives: list[str] = []
    for path in sorted(directory.glob("S-*.md")):
        if not re.fullmatch(r"S-[1-9][0-9]*\.md", path.name):
            raise ValueError(f"invalid steering filename: {path.name}")
        fields, body = _flow_front_matter(path)
        if (set(fields) != {"level", "next", "recorded_by", "date"}
                or fields["level"] not in {"0", "1", "2"}
                or fields["next"] not in {"advance", "repeat", "finish"}
                or fields["recorded_by"] != "dialogue"):
            raise ValueError(f"{path.name}: invalid steering fields")
        stamp = datetime.fromisoformat(fields["date"].replace("Z", "+00:00"))
        if stamp.utcoffset() is None or stamp.utcoffset().total_seconds() != 0:
            raise ValueError(f"{path.name}: date must be UTC")
        if "## User words\n" not in body or "## Directives\n" not in body:
            raise ValueError(f"{path.name}: missing steering sections")
        matches = re.findall(r"^- (D[1-9][0-9]*): (\S.*)$", body.split("## Directives\n", 1)[1], re.M)
        ids = [f"{path.stem}/{key}" for key, _ in matches]
        if not ids or len(set(ids)) != len(ids):
            raise ValueError(f"{path.name}: missing or duplicate directives")
        directives.extend(ids)
        records.append(f"### {path.stem}\n{path.read_text(encoding='utf-8')}\nQualified directives: {', '.join(ids)}")
    return ("## Steering (apply every directive)\n" + "\n".join(records)
            + "\nReviewer: return steering_applied evidence for EVERY qualified directive; missing or false evidence fails review.\n", directives)


def _steering_findings(result: dict[str, Any], directives: list[str]) -> list[dict[str, str]]:
    evidence = result.get("steering_applied", [])
    return [
        {"severity": "high", "requirement": "steering", "text": f"Steering directive {directive} is missing, duplicated or unapplied"}
        for directive in directives
        if len([item for item in evidence if item["directive"] == directive]) != 1
        or not next(item for item in evidence if item["directive"] == directive)["applied"]
    ]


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

{_spec_format_rules(project, state.get("level", 2))}

{_level_rules(state)}
{_steering_context(worktree, project)[0]}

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
{_level_rules(state)}
{_steering_context(worktree, project)[0]}
- Contradictions, ambiguities and gaps against the brief at this level.
- Use the level rules above; do not demand later-level content.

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

{_spec_format_rules(project, state.get("level", 2))}

{_level_rules(state)}
{_steering_context(worktree, project)[0]}

## Issues to Address
```json
{issues_json}
```

## Deliverables
1. Update the Markdown spec file(s) under `{worktree}/{project}/spec/` to resolve the issues cleanly at the assigned level, preserving unrelated sections.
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

## Review Scope
{_level_rules(state)}
{_steering_context(worktree, project)[0]}

## Deliverables
Evaluate whether the spec under `{worktree}/{project}/spec/` resolves all high-severity issues and satisfies the brief at the assigned level.
Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{schema_json("review")}
```

- Use `"verdict": "pass"` ONLY when no high-severity issues remain, the assigned level rules are satisfied, and every steering directive is applied; otherwise use `"verdict": "fail"` and list every remaining issue in `"findings"`.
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
    steering_findings = _steering_findings(res, _steering_context(worktree, project)[1])
    findings = [*res["findings"], *steering_findings]
    if steering_findings or any(not item["applied"] for item in res.get("steering_applied", [])):
        res = {**res, "verdict": "fail"}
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
    level = None
    if params.level_record is not None:
        from productforge.gate import spec_digest

        record = params.level_record
        level = record["level"]
        if type(level) is not int or level not in (0, 1, 2):
            raise ValueError("level must be 0, 1 or 2")
        if record["result"] not in {"ready", "budget_exhausted", "needs_human"}:
            raise ValueError("invalid level result")
        project = validate_project_id(params.project)
        path = Path(params.worktree) / project / "levels" / f"L{level}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        (Path(params.worktree) / project / "spec").mkdir(parents=True, exist_ok=True)
        fields = {
            "level": level, "result": record["result"],
            "digest": spec_digest(Path(params.worktree) / project),
            "workflow_id": record["workflow_id"], "date": record["date"],
        }
        # JSON strings are valid flat quoted scalars; workflow time is retained on retry.
        content = "---\n" + "\n".join(f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in fields.items()) + "\n---\n"
        path.write_text(content, encoding="utf-8")
    return await commit_spec_changes(
        worktree=params.worktree,
        project=params.project,
        node=params.node,
        round_num=params.round,
        level=level,
        change=params.change,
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
- Focus requirements: {", ".join(params.focus) if params.focus else "all requirements"}. When focused, review these changed sections and their neighbors for consistency; preserve the whole-project submission gate.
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


def _change_record(worktree: Path, project: str, change: str) -> tuple[Path, dict[str, str], str]:
    """Local CR parser; deduplicate with productforge.modes when T16 lands."""
    if not re.fullmatch(r"CR-[1-9][0-9]*", change):
        raise ValueError("change must be CR-<n>")
    path = worktree / project / "changes" / f"{change}.md"
    fields, body = _flow_front_matter(path)
    if (set(fields) != {"lane", "status", "requirements", "confirmed_by"}
            or fields["lane"] != "1" or fields["confirmed_by"] != "user"
            or fields["status"] not in {"open", "applied"}
            or not re.fullmatch(r"REQ-[1-9][0-9]*(?:,\s*REQ-[1-9][0-9]*)*", fields["requirements"])):
        raise ValueError(f"{change}: expected a user-confirmed lane-1 change")
    for section in ("Request", "Lane", "Delta"):
        if f"## {section}" not in body.splitlines():
            raise ValueError(f"{change}: missing {section} section")
    return path, fields, body


async def run_apply_change(
    params: ChangeActivityInput, *, hc: HcClient | None = None, root: Path | None = None,
) -> dict[str, Any]:
    project = validate_project_id(params.project)
    worktree = Path(params.worktree)
    path, before, body = _change_record(worktree, project, params.change)
    res_dir = state_results_dir(params.workflow_id, root=root)
    result_path = res_dir / "apply_change_r1.json"
    prompt = f"""# Task: Apply lane-1 change {params.change} ({project})
You are the spec_writer. Apply only this confirmed delta once; no issue loop.
Worktree: `{worktree}`. Related requirements: {before['requirements']}.
Edit ONLY related requirement sections in `{project}/spec/*.md` and `{project}/changes/{params.change}.md`.
In the CR preserve Request, Lane and all front matter except status; fill `## Delta` and set `status: applied`.
Do not write questions, decisions, steering or level records. Return blocking questions in JSON.
Do NOT run git commands, launch subagents or extra terminals.
Use exact `## REQ-<n>: <title>`, `- AC-<n>-<m>: <criterion>` and indented `  - Verify: ...` formatting.

## Confirmed CR
{path.read_text(encoding='utf-8')}

{_steering_context(worktree, project)[0]}

Write ONE JSON object to `{result_path}` matching:
```json
{schema_json('apply_change')}
```
List every edited spec/CR path relative to the worktree in files. Set needs_human and return blocking questions if scope is ambiguous.
Set summary to Korean (한국어), 1–2 short sentences, at most 200 characters, plain words without hashes, paths or IDs.
The JSON result is the only permitted write outside the paths above. Stop after writing it.
"""
    result = await run_interactive_node(
        role="spec_writer", node="apply_change", prompt=prompt, result_path=result_path,
        workflow_id=params.workflow_id, round_num=1, cwd=worktree,
        run_dir=state_run_dir(params.workflow_id, root=root), project=project, hc=hc,
    )
    _validate_writer_files("apply_change", result, worktree, project)
    _, after, after_body = _change_record(worktree, project, params.change)
    if ({key: value for key, value in before.items() if key != "status"}
            != {key: value for key, value in after.items() if key != "status"}
            or body.split("## Delta", 1)[0] != after_body.split("## Delta", 1)[0]):
        raise ValueError("apply_change altered the confirmed request or lane")
    if not result["needs_human"] and (
        after["status"] != "applied" or not after_body.split("## Delta", 1)[1].strip()
    ):
        raise ValueError("apply_change must set status: applied and fill Delta")
    allowed_cr = f"{project}/changes/{params.change}.md"
    if any(not (name.startswith(f"{project}/spec/") or name == allowed_cr) for name in result["files"]):
        raise ValueError("apply_change declared an unrelated file")
    return {**result, "questions": _normalize_questions(result["questions"], "spec_writer")}


@activity.defn(name="apply_change")
async def apply_change_activity(params: ChangeActivityInput) -> dict[str, Any]:
    return await run_apply_change(params)


async def run_change_review(
    params: ChangeActivityInput, *, hc: HcClient | None = None, root: Path | None = None,
) -> dict[str, Any]:
    from productforge.gate import spec_digest

    project = validate_project_id(params.project)
    worktree = Path(params.worktree)
    path, fields, body = _change_record(worktree, project, params.change)
    if fields["status"] != "applied" or not body.split("## Delta", 1)[1].strip():
        raise ValueError("change_review requires an applied CR with Delta")
    if spec_digest(worktree / project) != params.digest:
        raise ValueError("change_review input digest does not match current spec")
    steering, directives = _steering_context(worktree, project)
    result_path = state_results_dir(params.workflow_id, root=root) / "change_review_r1.json"
    prompt = f"""# Task: Review lane-1 change {params.change} ({project})
You are the round_reviewer, independently reviewing this applied delta once.
Worktree (READ-ONLY): `{worktree}`. Commit: `{params.commit}`.
Exact spec digest: `{params.digest}`. Related requirements: {fields['requirements']}.
Review the CR's Request/Delta against related spec sections and their neighbors, all affected AC/Verify methods, and preserved behavior.
Fail if the change exceeds lane 1, leaves high issues, or misses any steering directive.
Do NOT edit worktree files, run git commands, launch subagents or extra terminals.

## CR
{path.read_text(encoding='utf-8')}

{steering}

Write ONE JSON object to `{result_path}` matching:
```json
{schema_json('change_review')}
```
Echo digest exactly as `{params.digest}`. Return steering_applied for every directive.
For needs_human return blocking questions with requirement, text and blocking fields.
Set summary to Korean (한국어), 1–2 short sentences, at most 200 characters, plain words without hashes, paths or IDs.
The result is your only write. Stop after writing it.
"""
    result = await run_interactive_node(
        role="round_reviewer", node="change_review", prompt=prompt, result_path=result_path,
        workflow_id=params.workflow_id, round_num=1, cwd=worktree,
        run_dir=state_run_dir(params.workflow_id, root=root), project=project,
        expected_digest=params.digest, hc=hc,
    )
    failures = _steering_findings(result, directives)
    if failures or any(not item["applied"] for item in result.get("steering_applied", [])):
        result = {**result, "verdict": "fail", "findings": [*result["findings"], *failures]}
    if spec_digest(worktree / project) != params.digest:
        result = {**result, "verdict": "fail", "findings": [*result["findings"], {
            "severity": "high", "requirement": fields["requirements"],
            "text": "Spec digest changed during review",
        }]}
    return {**result, "questions": _normalize_questions(result.get("questions", []), "round_reviewer")}


@activity.defn(name="change_review")
async def change_review_activity(params: ChangeActivityInput) -> dict[str, Any]:
    return await run_change_review(params)
