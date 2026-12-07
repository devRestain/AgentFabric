"""Provider nodes and trusted Activities of the per-feature spec loop (`spec_feature`).

Every provider node (`detail`, `find_fix`, `review`, `fix`) runs through
`run_interactive_node(..., check_files=False, slot=True)` with its own working folder
`<run_dir>/workspace/<node>_r<n>/` as the pane's cwd, which a trusted step builds from Git
objects. The folder is a context scope (the node's context window holds only this feature),
not a security boundary: the prompt tells the node to stay inside it.

```text
work/<fid>.md     the feature file (writable for detail/find_fix/fix, read-only for review)
ctx/              contracts.md, ontology.md, feature.json, directions.md, decisions.md,
                  findings.json, review.diff (only what the node needs)
source/<path>     the allowed evidence files at the pinned commit (only when `source` is given)
result/           the node's result JSON (the only other writable directory)
```

The folder holds no `index.md`, no other feature, no brief, no Git directory. After a writer node the trusted
`v2_commit_feature_spec` Activity checks that the writable directory holds exactly
`work/<fid>.md`, copies it into the child's own feature worktree and commits it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import hashlib
import json
import os
import re
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from temporalio import activity

from productforge import executors as pf_executors
from productforge import provider_slots as pf_slots
from productforge import source_pin
from productforge import specs
from productforge.config import run_dir as state_run_dir
from productforge.config import validate_project_id
from productforge.git_ops import head_commit
from productforge.hc_client import HcClient, cleanup_pane, make_pane_name, run_interactive_node
from productforge.models import SpecFeatureState
from productforge.schemas import load_and_validate_result, schema_json
from productforge.spec_feature_graph import (
    CommitFeatureSpecInput,
    FeatureSourceMapInput,
    _effective_review_budget,
    can_enter_fix,
    feature_scope_edits,
    feature_verify_reason,
    is_scoped,
    scope_mode,
)
from productforge.spec_v2_activities import (
    _KOREAN_SPEC_RULE,
    _KOREAN_SUMMARY_RULE,
    _attempt,
    _decode,
    _fail_fast,
    _normalize_questions,
    _parse_porcelain_z,
    _run_git,
    _validate_feature_id,
)

# Provider role of each node (names live in `config/executors.json`).
NODE_ROLES = {
    "detail": "spec_draft_full",
    "find_fix": "spec_feature_fixer",
    "feature_review": "spec_issue_review",
    "fix": "spec_feature_fixer",
}
MAX_FEATURE_BYTES = 2_000_000
DEFAULT_ISSUE_CAP = 10
IMPROVEMENT_OPENING = "이 cycle의 Detail은 과거 지적을 개선하기 위한 작업이다."
AC_GAP_REASON = "AC/Verify 보완"
_REQ_HEADING = re.compile(r"^##\s+(REQ-[1-9][0-9]*)\b", re.MULTILINE)
_DIRECTIVE_ID = re.compile(r"^D-[1-9][0-9]*/D[1-9][0-9]*$")
_FULL_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")


# --- Pure helpers -------------------------------------------------------------------------


def apply_issue_cap(
    issues: list[dict[str, Any]], cap: int
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Keep every high, then mediums up to `cap` in reported order; drop lows.

    A cap never hides or converts an unresolved high: highs are kept even beyond the cap.
    Returns the kept issues (highs first, stable) and the dropped counts.
    """
    limit = cap if isinstance(cap, int) and cap > 0 else DEFAULT_ISSUE_CAP
    highs = [item for item in issues if item.get("severity") == "high"]
    mediums = [item for item in issues if item.get("severity") == "medium"]
    lows = [item for item in issues if item.get("severity") == "low"]
    room = max(0, limit - len(highs))
    kept_mediums = mediums[:room]
    dropped = {"low": len(lows), "medium": len(mediums) - len(kept_mediums)}
    return [*highs, *kept_mediums], dropped


def aggregate_adjustments(
    directives: dict[str, list[str]],
    reported: list[dict[str, Any]],
) -> tuple[dict[str, str], list[dict[str, str]]]:
    """Per-direction status from per-directive reports; an unreported directive is not applied.

    `directives` maps each given `D-<n>` to its directive ids (`D-<n>/D<k>`). A direction is
    `not_applied` when any directive is, else `applied` when any was applied, else `not_needed`.
    """
    by_id = {str(item["directive"]): item for item in reported}
    entries: list[dict[str, str]] = []
    statuses: dict[str, str] = {}
    for d_id, ids in directives.items():
        own: list[str] = []
        for directive in ids or [f"{d_id}/D1"]:
            item = by_id.get(directive)
            if item is None:
                entries.append(
                    {"directive": directive, "status": "not_applied", "reason": "보고하지 않았습니다."}
                )
                own.append("not_applied")
            else:
                entries.append(
                    {
                        "directive": directive,
                        "status": str(item["status"]),
                        "reason": str(item["reason"]),
                    }
                )
                own.append(str(item["status"]))
        if "not_applied" in own:
            statuses[d_id] = "not_applied"
        elif "applied" in own:
            statuses[d_id] = "applied"
        else:
            statuses[d_id] = "not_needed"
    return statuses, entries


def feature_carried(findings: list[dict[str, Any]], fid: str) -> list[dict[str, Any]]:
    """Carried findings that concern this feature (or are not tied to any feature)."""
    return [
        dict(item)
        for item in findings
        if not item.get("feature") or str(item.get("feature")) == fid
    ]


def merge_unique(*groups: list[str]) -> list[str]:
    """Concatenate string lists, dropping duplicates and empty values, keeping first order."""
    seen: dict[str, None] = {}
    for group in groups:
        for item in group:
            if isinstance(item, str) and item.strip():
                seen.setdefault(item.strip(), None)
    return list(seen)


def _json(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validate_scope_plan(
    scope: Mapping[str, Any], *, feature: str = "", project: str = ""
) -> tuple[str, str]:
    """Validate an active scoped plan dict and return `(mode, base_commit)`."""
    mode = scope_mode({"scope": scope})
    if not mode:
        raise ValueError("scope plan must specify mode 'focused' or 'micro'")
    base_commit = scope.get("base_commit")
    if not isinstance(base_commit, str) or not _FULL_SHA_RE.fullmatch(base_commit):
        raise ValueError(f"scope.base_commit must be a 40-hex commit SHA, got {base_commit!r}")
    raw_edits = scope.get("edits", [])
    if raw_edits is not None and not isinstance(raw_edits, list):
        raise ValueError(f"scope.edits must be a list, got {type(raw_edits).__name__}")
    if feature:
        for item in feature_scope_edits(scope, feature, project):
            start = item.get("start")
            end = item.get("end")
            issue = item.get("issue")
            if type(start) is not int or type(end) is not int or start < 1 or end < start:
                raise ValueError(
                    f"Invalid scope edit line range for {feature!r}: start={start!r}, end={end!r}"
                )
            if not isinstance(issue, str) or not issue.strip():
                raise ValueError(f"Scope edit for {feature!r} requires a non-empty issue description")
    return mode, base_commit


def _check_text_scope(before: str, after: str, edits: list[dict[str, Any]]) -> None:
    """Invoke `spec_boundary.check_text_scope` on raw CR/LF-preserving text."""
    from productforge import spec_boundary

    spec_boundary.check_text_scope(before, after, edits)


def _scope_violation_commit_result(
    head_before: str, feature: str, detail: str
) -> dict[str, Any]:
    return {
        "committed": False,
        "scope_violation": True,
        "violating_files": [f"{feature}.md"],
        "violation_detail": detail,
        "commit": head_before,
        "changed": False,
        "discarded": False,
    }


# --- Git object access (the workspace is built from objects, never from a working tree) --------


async def _git_show(wt: Path, rev: str, path: str) -> bytes | None:
    code, out, _ = await _run_git(wt, "show", f"{rev}:{path}")
    return out if code == 0 else None


async def _commit_exists(wt: Path, rev: str) -> bool:
    if not rev:
        return False
    code, _, _ = await _run_git(wt, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    return code == 0


def _text(data: bytes | None) -> str:
    return "" if data is None else data.decode("utf-8", errors="replace")


@dataclass
class FeatureContext:
    """Everything a node may see of the spec, read from Git objects."""

    project: str
    fid: str
    worktree: Path
    head: str
    band: tuple[int, int]
    summary: str
    feature_bytes: bytes
    feature_text: str
    contracts_text: str
    ontology_text: str
    requirements: list[str]

    @property
    def rel(self) -> str:
        return f"{self.project}/spec/features/{self.fid}.md"

    @property
    def band_label(self) -> str:
        return f"REQ-{self.band[0]}..REQ-{self.band[1]}"


async def load_context(state: SpecFeatureState) -> FeatureContext:
    """Read the feature file at HEAD and the approved shared inputs at the base commit."""
    project = validate_project_id(state["project"])
    fid = _validate_feature_id(state["feature"])
    wt = Path(state["worktree"])
    if not wt.is_dir():
        raise RuntimeError(f"Feature worktree does not exist: {wt}")
    base = str(state["base_commit"])
    head = await head_commit(wt)
    index_bytes = await _git_show(wt, base, f"{project}/spec/index.md")
    if index_bytes is None:
        raise ValueError(f"{project}/spec/index.md does not exist at base commit {base[:12]}")
    contracts_bytes = await _git_show(wt, base, f"{project}/spec/contracts.md")
    ontology_bytes = await _git_show(wt, base, f"{project}/spec/ontology.md")
    feature_bytes = await _git_show(wt, head, f"{project}/spec/features/{fid}.md")
    if feature_bytes is None:
        raise ValueError(f"{project}/spec/features/{fid}.md does not exist at {head[:12]}")
    index_text = index_bytes.decode("utf-8")
    parsed = specs._parse_index_text(index_text)
    entry = next((item for item in parsed["features"] if item["id"] == fid), None)
    if entry is None:
        raise ValueError(f"Feature {fid!r} is not in the feature map of {project}/spec/index.md")
    shared = specs.shared_contracts_from_texts(
        index_text, None if contracts_bytes is None else contracts_bytes.decode("utf-8")
    )
    feature_text = feature_bytes.decode("utf-8")
    return FeatureContext(
        project=project,
        fid=fid,
        worktree=wt,
        head=head,
        band=(int(entry["band"][0]), int(entry["band"][1])),
        summary=str(entry["summary"]),
        feature_bytes=feature_bytes,
        feature_text=feature_text,
        contracts_text=str(shared["text"]),
        ontology_text=_text(ontology_bytes),
        requirements=list(dict.fromkeys(_REQ_HEADING.findall(feature_text))),
    )


def format_adjust_context(
    project_dir: Path, direction_ids: list[str]
) -> tuple[str, dict[str, list[str]]]:
    """Adjust directions (full text) and the directive ids each must report on."""
    if not direction_ids:
        return "(none)", {}
    all_dirs = {str(item["id"]): item for item in specs.parse_directions(project_dir)}
    sections: list[str] = []
    directive_ids: dict[str, list[str]] = {}
    for d_id in direction_ids:
        item = all_dirs.get(d_id)
        if item is None:
            raise ValueError(f"Direction {d_id!r} not found in {project_dir / 'directions'}")
        if item.get("kind") != "adjust":
            raise ValueError(f"Direction {d_id!r} has kind {item.get('kind')!r}, expected 'adjust'")
        lines = [f"### {d_id}", "User words:", str(item.get("user_words", "")).strip(), "Directives:"]
        ids: list[str] = []
        for idx, raw in enumerate(item.get("directives", []), start=1):
            match = re.match(r"^(D[1-9][0-9]*):\s*(.*)$", str(raw).strip())
            label, body = (match.group(1), match.group(2).strip()) if match else (f"D{idx}", str(raw))
            ids.append(f"{d_id}/{label}")
            lines.append(f"- {d_id}/{label}: {body}")
        directive_ids[d_id] = ids
        sections.append("\n".join(lines))
    return "\n\n".join(sections), directive_ids


def format_decisions_context(
    project_dir: Path, ids: list[str], band: tuple[int, int]
) -> str:
    """Mapped ADR/Q records plus accepted ADRs whose question lies in this feature's band."""
    questions = {str(item["id"]): item for item in specs.parse_questions(project_dir)}
    decisions = {str(item["id"]): item for item in specs.parse_decisions(project_dir)}

    def in_band(requirement: str) -> bool:
        match = re.fullmatch(r"REQ-([1-9][0-9]*)", requirement)
        return bool(match) and band[0] <= int(match.group(1)) <= band[1]

    wanted: list[str] = []
    for item in ids:
        if item not in wanted:
            wanted.append(item)
    for d_id, decision in decisions.items():
        question = questions.get(str(decision["source_question"]))
        if (
            decision["status"] == "accepted"
            and question is not None
            and in_band(str(question["requirement"]))
            and d_id not in wanted
        ):
            wanted.append(d_id)
    sections: list[str] = []
    for ref in wanted:
        if ref.startswith("ADR-"):
            decision = decisions.get(ref)
            if decision is None or decision["status"] != "accepted":
                continue
            question = questions[str(decision["source_question"])]
            # The working folder holds no decisions/ directory: carry the record's own text, never a pointer.
            lines = [
                f"### {ref} (answers {question['id']}, {question['requirement']})",
                f"Question: {question['text']}",
            ]
            if question["answer"]:
                lines.append(f"Owner answer: {question['answer']}")
            lines += [
                f"Decision context: {decision['context']}",
                f"Decision: {decision['decision']}",
                f"Consequences: {decision['consequences']}",
            ]
            sections.append("\n".join(lines))
        elif ref.startswith("Q-"):
            question = questions.get(ref)
            if question is None or question["status"] != "answered":
                continue
            sections.append(
                f"### {ref} ({question['requirement']})\n"
                f"Question: {question['text']}\nOwner answer: {question['answer']}"
            )
    return "\n\n".join(sections) or "(none)"


# --- Node workspace -----------------------------------------------------------------------


@dataclass(frozen=True)
class NodeWorkspace:
    """Paths of one provider node's working folder."""

    root: Path
    node: str
    round_num: int
    pane: str

    @property
    def work_dir(self) -> Path:
        return self.root / "work"

    @property
    def result_path(self) -> Path:
        return self.root / "result" / f"{self.node}_r{self.round_num}.json"


def node_workspace(
    workflow_id: str, node: str, round_num: int, *, root: Path | None = None
) -> NodeWorkspace:
    base = state_run_dir(workflow_id, root=root) / "workspace"
    return NodeWorkspace(
        root=base / f"{node}_r{round_num}",
        node=node,
        round_num=round_num,
        pane=make_pane_name(workflow_id, node, round_num),
    )


async def _needs_rebuild(ws: NodeWorkspace, hc: HcClient) -> bool:
    """Rebuild unless a valid result is already adoptable or a live pane still uses the workspace."""
    data, _ = load_and_validate_result(ws.node, ws.result_path)
    if data is not None:
        return False
    info = await hc.get(ws.pane)
    return not (info is not None and info.get("state") == "live" and ws.root.is_dir())


def _build_workspace(
    ws: NodeWorkspace,
    *,
    feature_text: str,
    fid: str,
    files: dict[str, str],
    with_source: bool,
    feature_bytes: bytes | None = None,
) -> None:
    if ws.root.exists():
        shutil.rmtree(ws.root)
    for name in ("work", "ctx", "result"):
        (ws.root / name).mkdir(parents=True)
    raw = feature_bytes if feature_bytes is not None else feature_text.encode("utf-8")
    (ws.work_dir / f"{fid}.md").write_bytes(raw)
    for rel, text in files.items():
        (ws.root / "ctx" / rel).write_text(text, encoding="utf-8")
    if with_source:
        (ws.root / "source").mkdir()


def _source_files(ws: NodeWorkspace) -> list[str]:
    base = ws.root / "source"
    if not base.is_dir():
        return []
    return sorted(
        path.relative_to(base).as_posix() for path in base.rglob("*") if path.is_file() and not path.is_symlink()
    )


async def prepare_workspace(
    ws: NodeWorkspace,
    ctx: FeatureContext,
    state: SpecFeatureState,
    *,
    files: dict[str, str],
    hc: HcClient,
) -> list[str]:
    """Build (or keep) the node workspace and return the evidence files it holds."""
    source = dict(state.get("source") or {})
    expected = frozenset(state.get("evidence") or [])
    if await _needs_rebuild(ws, hc):
        await asyncio.to_thread(
            _build_workspace,
            ws,
            feature_text=ctx.feature_text,
            fid=ctx.fid,
            files=files,
            with_source=bool(source),
            feature_bytes=ctx.feature_bytes,
        )
        if source:
            try:
                await asyncio.to_thread(
                    source_pin.materialize_evidence,
                    source,
                    sorted(expected),
                    ws.root / "source",
                )
            except (ValueError, source_pin.SourceSnapshotError) as exc:
                _fail_fast(exc)
    if not source:
        return []
    actual = await asyncio.to_thread(_source_files, ws)
    if frozenset(actual) != expected:
        # Never attest to the selected set when staging/reconciliation gave the node a different one.
        _fail_fast(ValueError("Workspace source evidence does not match the admitted file set"))
    return actual


# --- Prompt building ----------------------------------------------------------------------


def source_section(state: SpecFeatureState, ws: NodeWorkspace, evidence: list[str]) -> str:
    """The "Target source (pinned)" prompt section; empty when no `source` is pinned."""
    source = state.get("source") or {}
    if not source:
        return ""
    listing = "\n".join(f"- `{item}`" for item in evidence) or "(no evidence file was allowed)"
    roots = ", ".join(f"`{item}`" for item in source.get("paths", []))
    return f"""## Target source (pinned)
- Pinned commit: `{str(source.get('commit', ''))[:12]}`; source roots: {roots}.
- The allowed evidence is copied read-only under `{ws.root}/source/<repo-relative path>`.
- Known evidence files (read these first; no other target-source file exists for you):
{listing}
- Judge claims about the target's current behavior only from these files, never from memory
  and never from a path outside `{ws.root}/source/`. Cite `path:line` as `evidence`.
- List every file you actually used in `"sources"` (repo-relative paths from the list above).
- If the evidence is not enough, put the extra repo-relative paths you would need in
  `"evidence_requests"`. A request never gives you access; keep going with what you have.
"""


def _overview(ws: NodeWorkspace, ctx: FeatureContext, *, writable: bool, ctx_files: list[str], has_source: bool) -> str:
    ctx_lines = "\n".join(f"- `{ws.root}/ctx/{name}`" for name in ctx_files)
    source_line = (
        f"\n- `{ws.root}/source/` target-source evidence (read-only)" if has_source else ""
    )
    return f"""## Working folder
Your working folder is `{ws.root}`. Read and edit only files inside this working folder. Do not
open other features, the Specs repository, Git history or other paths; everything you need is
here. Do not run git; do not launch subagents or extra terminals.
- `{ws.root}/work/{ctx.fid}.md` the feature specification ({"WRITABLE: the only file you may edit" if writable else "READ-ONLY"})
{ctx_lines}{source_line}
- `{ws.root}/result/` the ONLY other place you may write: the result JSON file named below
Feature `{ctx.fid}` owns `{ctx.band_label}` ({ctx.summary}). Every `## REQ-<n>` heading of the
file stays inside that band."""


def _language_rules() -> str:
    return f"""## Language and Acceptance Format Rules (parsed by the readiness gate)
- {_KOREAN_SPEC_RULE}
- Every requirement MUST have `- AC-<n>-<m>: <기준>` bullets, each immediately followed by an
  indented `  - Verify: <검증 방법>` bullet (command in backticks with expected outcome, or
  observable behavior).
- Cite ADRs (`ADR-<n>`) and questions (`Q-<n>`) by ID as plain text only."""


def _result_rules(ws: NodeWorkspace, node: str, summary_role: str) -> str:
    return f"""## Result
Write ONLY ONE valid JSON object (no markdown fences, no commentary) to
`{ws.result_path}` matching this exact JSON Schema:

```json
{schema_json(node)}
```

- {_KOREAN_SUMMARY_RULE}
- Set `"needs_human": false` and `"questions": []` unless a genuine product ambiguity blocks
  you; if `"needs_human": true`, include at least one blocking question with
  `"raised_by": "{summary_role}"`.
After writing the file(s), stop immediately and reply "Done.".
"""


def build_detail_prompt(
    *,
    ctx: FeatureContext,
    ws: NodeWorkspace,
    state: SpecFeatureState,
    carried: list[dict[str, Any]],
    adjust_text: str,
    decisions_text: str,
    ac_gap: bool,
    evidence: list[str],
    ctx_files: list[str],
    scoped_mode: str = "",
    scoped_edits: list[dict[str, Any]] | None = None,
    verify_reason: str = "",
) -> str:
    adjust_block = (
        f"""## Queued owner adjustments (`adjust` directions, apply to this feature if relevant)
{adjust_text}

Report EVERY directive above in `"adjustments"` with `status`: `applied` (you changed the file
for it), `not_needed` (nothing to change here; say why) or `not_applied` (could not; say why).
"""
        if adjust_text != "(none)"
        else ""
    )
    if scoped_mode:
        admitted = list(scoped_edits or [])
        micro_note = (
            "\n- This is a single-shot `micro` edit followed by ONE independent review with no fix loop; "
            "make the admitted edit exact and complete."
            if scoped_mode == "micro"
            else ""
        )
        verify_block = (
            f"\n### Shared dependency context (read-only)\n{verify_reason}\n"
            if verify_reason
            else ""
        )
        task = f"""## Task: scoped `{scoped_mode}` edit (admitted plan items ONLY)
Apply ONLY the approved edits listed below to `work/{ctx.fid}.md`.
- Edit ONLY inside the admitted 1-based inclusive line ranges (`start`..`end`, measured against the
  original base file at `scope.base_commit`). Code mechanically rejects any edit outside these
  ranges as a `scope_violation` before commit.
- Preserve existing `CR`/`LF` line endings byte-for-byte on untouched lines; make NO silent or
  unrelated edits.
- Do NOT hunt for new issues, do NOT rewrite untouched text, and do NOT fill unrelated AC/Verify
  gaps outside the admitted ranges.{micro_note}
- If fixing an admitted issue genuinely requires changes outside the admitted ranges or in shared
  contracts/ontology/index/other features, do NOT edit outside scope: report shared changes in
  `"outline_proposals"` (or set `"needs_human": true` with a blocking question if a product
  decision is required).

### Approved admitted edits (JSON)
```json
{_json(admitted)}
```
{verify_block}
Accepted decisions of this feature (binding; do not ask these again):
{decisions_text}"""
        return f"""# Task: Scoped Feature Detail ({ctx.project} / {ctx.fid}, Cycle {state['cycle']}, {scoped_mode})

You are acting as `spec_draft_full` (Detail writer) for ONE feature in a scoped `{scoped_mode}` run.

{_overview(ws, ctx, writable=True, ctx_files=ctx_files, has_source=bool(state.get('source')))}
- If a change would need the feature list, REQ bands, shared contracts or terminology, do NOT
  write it: return it in `"outline_proposals"` (one sentence each).

{task}

{adjust_block}{source_section(state, ws, evidence)}
{_language_rules()}

{_result_rules(ws, "detail", "spec_draft_full")}"""

    reasons = [item for item in state.get("detail_reasons", []) if item]
    reason_text = "\n".join(f"- {item}" for item in reasons) or "- (none given)"
    if state.get("first_detail"):
        task = f"""## Task: first Detail of this feature
The file is an outline skeleton (REQ headings with one intent line each). Write the behavior,
edge cases, boundary/error flows, `AC-<n>-<m>` and `Verify:` for every requirement of the
feature, from `ctx/contracts.md`, `ctx/ontology.md`, the accepted decisions and the directions
below. Facts about current implementation details (paths, versions, model names, default
values, value lists, test names) belong HERE, in this feature file, with the source they come
from — never in shared contracts, which you cannot edit anyway."""
    else:
        primary = _json(carried) if carried else "[]"
        secondary = (
            "Some `REQ-<n>` here lack an `AC-<n>-<m>` or a non-empty `  - Verify:`: complete them "
            "(secondary work; do it without touching anything else)."
            if ac_gap
            else "(none)"
        )
        task = f"""## Task: improve the file against past findings
{IMPROVEMENT_OPENING}

Why this feature is in scope:
{reason_text}

### Primary work: past findings (JSON) and decisions
First check each finding against the CURRENT file: the outline or a merge may have changed the
text since the finding was made. Fix only findings that are still valid, with the minimal
change. Record every finding in `"findings_status"` (`applied`, `already_resolved`, `obsolete`
or `deferred`, with a short note).
```json
{primary}
```
Accepted decisions of this feature (apply the ones the file does not yet reflect):
{decisions_text}

### Secondary work: AC/Verify gaps
{secondary}

Do NOT re-inspect, re-structure or rewrite anything that is not listed above."""
    decisions_block = (
        ""
        if not state.get("first_detail")
        else f"""## Accepted owner decisions (binding; do not ask these again)
{decisions_text}
"""
    )
    return f"""# Task: Feature Detail ({ctx.project} / {ctx.fid}, Cycle {state['cycle']})

You are acting as `spec_draft_full` (Detail writer) for ONE feature in ProductForge's
isolated feature loop.

{_overview(ws, ctx, writable=True, ctx_files=ctx_files, has_source=bool(state.get('source')))}
- If a change would need the feature list, REQ bands, shared contracts or terminology, do NOT
  write it: return it in `"outline_proposals"` (one sentence each).

{task}

{adjust_block}{decisions_block}{source_section(state, ws, evidence)}
{_language_rules()}

{_result_rules(ws, "detail", "spec_draft_full")}"""


def build_find_fix_prompt(
    *,
    ctx: FeatureContext,
    ws: NodeWorkspace,
    state: SpecFeatureState,
    carried: list[dict[str, Any]],
    decisions_text: str,
    evidence: list[str],
    ctx_files: list[str],
) -> str:
    cap = int(state.get("issue_cap") or DEFAULT_ISSUE_CAP)
    return f"""# Task: Find and Fix Feature Issues ({ctx.project} / {ctx.fid}, Cycle {state['cycle']})

You are acting as `spec_feature_fixer`. In this ONE call you inspect the feature file, report
what you find, and FIX it. You are the only node that searches for new issues; later a separate
reviewer judges your result.

{_overview(ws, ctx, writable=True, ctx_files=ctx_files, has_source=bool(state.get('source')))}

## What to check
- Contradictions, missing flows, ambiguous behavior, boundary/error gaps, and untestable
  `AC-<n>-<m>` / `Verify:` criteria in the feature file.
- Compliance with `ctx/contracts.md`, the terms of `ctx/ontology.md` and this feature's band.
- Findings carried over from earlier cycles (JSON; check they are still valid first):
```json
{_json(carried)}
```

## Issue rules (the code enforces them again)
- Report only `high` and `medium` issues. All highs are always reported; mediums fill the
  remaining places by impact up to {cap} issues in total; lows and pure style or readability
  remarks are dropped.
- Do not raise again what an accepted decision already settles or what is already resolved.
- Give each issue `id`, `severity`, `requirement` (`REQ-<n>` or `none`), `text`, `status` and,
  for claims about current behavior, `evidence` (`path:line`).
- Fix what you can with evidence IN THE SAME CALL, editing only `work/{ctx.fid}.md` with the
  smallest change; report such an issue with `"status": "fixed"`. Report an issue you cannot
  or must not fix on your own as `"status": "open"` and leave the text unchanged for it.
- If you find NO high or medium issue, change nothing: an edit without a reported issue is
  discarded.
- A genuine product decision belongs to the owner: set `"needs_human": true` with a blocking
  question instead of guessing.

## Accepted owner decisions (binding; do not ask these again)
{decisions_text}

{source_section(state, ws, evidence)}
{_language_rules()}

{_result_rules(ws, "find_fix", "spec_feature_fixer")}"""


_REVIEW_FULL = """## Review mode: FULL FILE
Judge the whole file: every `REQ-<n>` stays in the band and has complete behavior, exact
`- AC-<n>-<m>:` and concrete `  - Verify:` criteria, consistent with `ctx/contracts.md` and
`ctx/ontology.md`. The listed items below are what the previous steps claim to have handled;
verify them too."""

_REVIEW_DIFF = """## Review mode: DIFF
The file was already judged before. Judge ONLY:
1. whether each enumerated item is really resolved at the place it cites;
2. whether the changed hunks (`ctx/review.diff`, an exact `git diff` of the file; you cannot
   run git) created new defects: a contradiction, damaged markers, a REQ outside the band, a
   violation of `ctx/contracts.md`, or an AC that cannot be verified;
3. the gate format of the WHOLE file, mechanically: markers, REQ band, every requirement has
   AC and Verify;
4. on UNCHANGED text report no new medium/low finding. The one exception is an existing defect
   that breaks the readiness gate or a shared contract: report it as a `high` finding with
   `"kind": "preexisting_high"`."""

_REVIEW_SCOPED_DIFF = """## Review mode: SCOPED DIFF
This is a targeted independent review for a scoped run. Do NOT hunt for new issues on unchanged
text. Judge ONLY:
1. whether EVERY approved plan item below (and in `ctx/scope.json`) is satisfied in the current
   file — check every item EVEN IF `ctx/review.diff` is empty (`no change (empty diff)`);
2. whether the changed hunks (`ctx/review.diff`, an exact `git diff` from the prior verified
   baseline; you cannot run git) introduced regressions: contradictions, damaged markers, a REQ outside the
   band, violations of `ctx/contracts.md` or `ctx/ontology.md`, or unverifiable AC/Verify;
3. whether the file remains consistent with any stated shared dependency / verification reason
   below (and with `ctx/contracts.md` / `ctx/ontology.md`), even if the diff is empty;
4. the readiness-gate format of the WHOLE file, mechanically: exact `REQ`/`AC`/`Verify` markers,
   REQ band, and non-empty AC/Verify for every requirement;
5. outside-scope blockers: on unchanged text outside the admitted edit ranges, do NOT add new
   medium/low findings. If an outside-scope blocker breaks the readiness gate, a shared contract,
   or blocks a plan item/shared dependency, REPORT IT ONLY (as `high` with `"kind": "preexisting_high"`
   or `"gate"`, or `"needs_human": true` with a blocking question) — never expect edits outside the
   admitted scope."""


def build_review_prompt(
    *,
    ctx: FeatureContext,
    ws: NodeWorkspace,
    state: SpecFeatureState,
    mode: str,
    review_num: int,
    items: list[dict[str, Any]],
    items_label: str,
    decisions_text: str,
    diff_stat: str,
    evidence: list[str],
    ctx_files: list[str],
    scoped_mode: str = "",
    scoped_edits: list[dict[str, Any]] | None = None,
    verify_reason: str = "",
    review_only: bool = False,
) -> str:
    budget = _effective_review_budget(state)
    diff_line = f"\n`ctx/review.diff`: {diff_stat}\n" if mode == "diff" else ""
    if scoped_mode:
        mode_block = _REVIEW_SCOPED_DIFF
        notes: list[str] = []
        if review_only:
            notes.append(
                "- REVIEW-ONLY child: this feature has NO edit allowance and cannot enter `fix`. "
                "Report any failing check or outside-scope blocker as a finding without expecting edits."
            )
        if scoped_mode == "micro":
            notes.append(
                "- MICRO mode: single independent review with no fix loop; failures are reported "
                "directly and never broaden scope."
            )
        scope_notes = ("\n".join(notes) + "\n") if notes else ""
        verify_section = (
            f"\n## Shared dependency / verification reason\n{verify_reason}\n"
            if verify_reason
            else ""
        )
        boundary_section = (
            f"\n## Approved plan items (admitted scope boundary)\n```json\n{_json(list(scoped_edits or []))}\n```\n"
            if review_num > 1 and scoped_edits
            else ""
        )
        heading = f"# Task: Scoped Feature Specification Review ({ctx.project} / {ctx.fid}, Review {review_num}/{budget}, {scoped_mode})"
        return f"""{heading}

You are acting as `spec_issue_review`, the INDEPENDENT judge of one feature file. You never edit
it and never pass your own fix: the whole file is read-only for you; you write only the result.

{_overview(ws, ctx, writable=False, ctx_files=ctx_files, has_source=bool(state.get('source')))}

{mode_block}
{scope_notes}{diff_line}{verify_section}
## {items_label}
```json
{_json(items)}
```
{boundary_section}
## Verdict rules
- `"verdict": "pass"` ONLY when no `high` and no `medium` finding remains. `low` findings
  (readability, wording) never fail a review. Otherwise `"verdict": "fail"` with findings.
- Each finding: `severity`, `requirement` (`REQ-<n>`), `text`, and where possible `kind`
  (`unresolved` | `regression` | `preexisting_high` | `gate`), `evidence` (`path:line` in
  `work/{ctx.fid}.md` or the pinned source), `expected` (the behavior the spec should state) and
  `replacement` (a replacement text a fixer may apply within admitted ranges only).
- Accepted decisions are binding; do not contradict or re-ask them:
{decisions_text}

{source_section(state, ws, evidence)}
{_language_rules()}

{_result_rules(ws, "feature_review", "spec_issue_review")}"""
    return f"""# Task: Feature Specification Review ({ctx.project} / {ctx.fid}, Review {review_num}/{budget})

You are acting as `spec_issue_review`, the INDEPENDENT judge of one feature file. You never edit
it and never pass your own fix: the whole file is read-only for you; you write only the result.

{_overview(ws, ctx, writable=False, ctx_files=ctx_files, has_source=bool(state.get('source')))}

{_REVIEW_DIFF if mode == "diff" else _REVIEW_FULL}
{diff_line}
## {items_label}
```json
{_json(items)}
```

## Verdict rules
- `"verdict": "pass"` ONLY when no `high` and no `medium` finding remains. `low` findings
  (readability, wording) never fail a review. Otherwise `"verdict": "fail"` with findings.
- Each finding: `severity`, `requirement` (`REQ-<n>`), `text`, and where possible `kind`
  (`unresolved` | `regression` | `preexisting_high` | `gate`), `evidence` (`path:line` in
  `work/{ctx.fid}.md` or the pinned source), `expected` (the behavior the spec should state) and
  `replacement` (a replacement text a fixer may apply). Findings are the only thing the next
  fix step sees.
- Accepted decisions are binding; do not contradict or re-ask them:
{decisions_text}

{source_section(state, ws, evidence)}
{_language_rules()}

{_result_rules(ws, "feature_review", "spec_issue_review")}"""


def build_fix_prompt(
    *,
    ctx: FeatureContext,
    ws: NodeWorkspace,
    state: SpecFeatureState,
    findings: list[dict[str, Any]],
    decisions_text: str,
    evidence: list[str],
    ctx_files: list[str],
    fix_round: int,
    scoped_mode: str = "",
    scoped_edits: list[dict[str, Any]] | None = None,
) -> str:
    scope_block = ""
    if scoped_mode:
        scope_block = f"""
## Admitted edit scope (strict `{scoped_mode}` boundary)
- Edit ONLY inside the admitted 1-based inclusive line ranges below (measured cumulatively against
  the original base file at `scope.base_commit`, also in `ctx/scope.json`).
- Preserve existing `CR`/`LF` line endings byte-for-byte on untouched lines; make NO silent or
  unrelated edits. Code mechanically rejects any cumulative edit outside these ranges as a
  `scope_violation` before commit.
- Do NOT attempt to fix outside-scope blockers by editing outside the admitted ranges; leave
  untouched lines unchanged (or set `"needs_human": true` with a blocking question if an owner
  decision is required).
```json
{_json(list(scoped_edits or []))}
```
"""
    return f"""# Task: Fix Review Findings ({ctx.project} / {ctx.fid}, Fix {fix_round}/{state['review_budget']})

You are acting as `spec_feature_fixer`. Resolve ONLY the open reviewer findings below. Do not
look for new issues, do not improve anything else, and keep every change minimal: each finding
that carries a `replacement` may be applied as given when it is right.

{_overview(ws, ctx, writable=True, ctx_files=ctx_files, has_source=bool(state.get('source')))}
{scope_block}
## Open reviewer findings (the only work)
```json
{_json(findings)}
```

## Accepted owner decisions (binding; do not ask these again)
{decisions_text}

{source_section(state, ws, evidence)}
{_language_rules()}

{_result_rules(ws, "fix", "spec_feature_fixer")}
- List what you addressed in `"addressed"` (requirement or finding summaries)."""


# --- Provider node runner -----------------------------------------------------------------


def _node_harness(role: str) -> str:
    reg = pf_executors.load_registry()
    return pf_executors.select(reg.roles[role]).harness



# --- Review pin: a result is only adoptable for the exact inputs it was launched with ------


def review_pin(
    ctx: FeatureContext,
    *,
    mode: str,
    diff_base: str,
    files: dict[str, str],
    extra: dict[str, Any] | None = None,
) -> dict[str, str]:
    """The reviewed HEAD and a digest of everything the reviewer is shown."""
    payload: dict[str, Any] = {
        "feature": ctx.feature_text,
        "mode": mode,
        "diff_base": diff_base,
        "ctx": files,
    }
    if extra:
        payload["extra"] = extra
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return {"head": ctx.head, "digest": "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()}


def review_pin_path(ws: NodeWorkspace) -> Path:
    """Trusted record beside (never inside) the working folder."""
    return ws.root.parent / f"{ws.node}_r{ws.round_num}.pin.json"


def _read_pin(path: Path) -> dict[str, str] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


async def bind_review_pin(ws: NodeWorkspace, pin: dict[str, str], *, harness: str, hc: HcClient, root: Path | None) -> bool:
    """Record `pin` before launch; drop any result, pane or workspace left by a different pin.

    Returns True when stale leftovers were discarded so the node relaunches from scratch.
    A leftover without a pin record cannot be proven to belong to these inputs and is dropped too.
    """
    path = review_pin_path(ws)
    if _read_pin(path) == pin:
        return False
    stale = ws.root.exists() or ws.result_path.exists() or await hc.get(ws.pane) is not None
    if stale:
        await cleanup_pane(hc, ws.pane)
        pf_slots.release_slot(harness, ws.pane, root=root)
        await asyncio.to_thread(shutil.rmtree, ws.root, True)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(pin, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)
    return stale


async def _run_node(
    state: SpecFeatureState,
    ctx: FeatureContext,
    ws: NodeWorkspace,
    *,
    node: str,
    prompt: str,
    hc: HcClient,
    root: Path | None,
) -> dict[str, Any]:
    role = NODE_ROLES[node]
    return await run_interactive_node(
        role=role,
        node=node,
        prompt=prompt,
        result_path=ws.result_path,
        workflow_id=state["workflow_id"],
        round_num=ws.round_num,
        cwd=ws.root,
        run_dir=state_run_dir(state["workflow_id"], root=root),
        project=ctx.project,
        hc=hc,
        check_files=False,
        slot=True,
        slot_root=root,
    )


def _log_entry(
    state: SpecFeatureState, ws: NodeWorkspace, node: str, role: str, **extra: Any
) -> dict[str, Any]:
    return {
        "node": node,
        "role": role,
        "round": ws.round_num,
        "pane": ws.pane,
        "attempt": _attempt(),
        "result_path": str(ws.result_path),
        **extra,
    }


def _ctx_file_names(files: dict[str, str]) -> list[str]:
    return sorted(files)


def _base_files(ctx: FeatureContext, state: SpecFeatureState) -> dict[str, str]:
    files = {
        "contracts.md": ctx.contracts_text,
        "feature.json": _json(
            {
                "id": ctx.fid,
                "band": ctx.band_label,
                "summary": ctx.summary,
                "requirements": ctx.requirements,
                "reasons": list(state.get("detail_reasons", [])),
            }
        ),
    }
    if ctx.ontology_text.strip():
        files["ontology.md"] = ctx.ontology_text
    return files


def _questions_after(
    state: SpecFeatureState, res: dict[str, Any], role: str
) -> list[dict[str, Any]]:
    return [*state.get("questions", []), *_normalize_questions(res.get("questions", []), role)]


def _used_sources(res: dict[str, Any], given: list[str]) -> list[str]:
    allowed = set(given)
    return [item for item in merge_unique(list(res.get("sources", []))) if item in allowed]


# --- The four nodes -----------------------------------------------------------------------


async def run_feature_detail(
    state: SpecFeatureState,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Detail one feature (`spec_draft_full`): first write-up, improvement mode, or scoped edit."""
    try:
        ctx = await load_context(state)
        project_dir = ctx.worktree / ctx.project
        adjust_text, directive_ids = format_adjust_context(project_dir, list(state.get("adjustments", [])))
        decisions_text = format_decisions_context(project_dir, list(state.get("decisions", [])), ctx.band)
        scoped_mode = scope_mode(state)
        scoped_edits: list[dict[str, Any]] = []
        scope_base = ""
        verify_reason = ""
        if scoped_mode:
            scoped_mode, scope_base = _validate_scope_plan(
                state["scope"], feature=ctx.fid, project=ctx.project
            )
            scoped_edits = feature_scope_edits(state["scope"], ctx.fid, ctx.project)
            if not scoped_edits:
                raise ValueError(f"Scoped detail for {ctx.fid!r} has no admitted edits")
            verify_reason = feature_verify_reason(state["scope"], ctx.fid)
    except ValueError as exc:
        _fail_fast(exc)
        raise
    hc_client = hc or HcClient()
    ws = node_workspace(state["workflow_id"], "detail", 1, root=root)
    if scoped_mode:
        carried: list[dict[str, Any]] = []
        ac_gap = False
        files = {
            **_base_files(ctx, state),
            "directions.md": adjust_text,
            "decisions.md": decisions_text,
            "scope.json": _json(
                {
                    "mode": scoped_mode,
                    "base_commit": scope_base,
                    "edits": scoped_edits,
                    "verify_reason": verify_reason,
                }
            ),
        }
    else:
        carried = feature_carried(list(state.get("carried_findings", [])), ctx.fid)
        ac_gap = specs.feature_text_has_ac_gap(ctx.feature_text) or any(
            AC_GAP_REASON in reason for reason in state.get("detail_reasons", [])
        )
        files = {
            **_base_files(ctx, state),
            "directions.md": adjust_text,
            "decisions.md": decisions_text,
            "findings.json": _json(carried),
        }
    evidence = await prepare_workspace(ws, ctx, state, files=files, hc=hc_client)
    prompt = build_detail_prompt(
        ctx=ctx,
        ws=ws,
        state=state,
        carried=carried,
        adjust_text=adjust_text,
        decisions_text=decisions_text,
        ac_gap=ac_gap,
        evidence=evidence,
        ctx_files=_ctx_file_names(files),
        scoped_mode=scoped_mode,
        scoped_edits=scoped_edits,
        verify_reason=verify_reason,
    )
    res = await _run_node(state, ctx, ws, node="detail", prompt=prompt, hc=hc_client, root=root)
    adjustment_status, adjustment_entries = aggregate_adjustments(
        directive_ids, list(res.get("adjustments", []))
    )
    findings_status = [
        {
            "feature": ctx.fid,
            "requirement": str(item["requirement"]),
            "status": str(item["status"]),
            "note": str(item["note"]),
        }
        for item in res.get("findings_status", [])
    ]
    proposals = merge_unique(list(res.get("outline_proposals", [])))
    return {
        "workspace": str(ws.root),
        "discard_edit": False,
        "detail_ran": True,
        "detail_summary": str(res["summary"]),
        "summary": str(res["summary"]),
        "needs_human": bool(res["needs_human"]),
        "questions": _questions_after(state, res, "spec_draft_full"),
        "outline_proposals": proposals,
        "findings_status": findings_status,
        "adjustment_status": adjustment_status,
        "adjustment_reasons": {item["directive"]: item["reason"] for item in adjustment_entries},
        "sources": merge_unique(list(state.get("sources", [])), _used_sources(res, evidence)),
        "evidence_requests": merge_unique(
            list(state.get("evidence_requests", [])), list(res.get("evidence_requests", []))
        ),
        "results_dir": str(ws.result_path.parent),
        "node_log": [
            *state.get("node_log", []),
            _log_entry(
                state,
                ws,
                "detail",
                "spec_draft_full",
                needs_human=bool(res["needs_human"]),
                outline_proposals=len(proposals),
                adjustments=adjustment_entries,
            ),
        ],
    }


async def feature_detail_node(state: SpecFeatureState) -> dict[str, Any]:
    """LangGraph activity node for `spec_feature` `detail`."""
    return await run_feature_detail(state)


async def run_feature_find_fix(
    state: SpecFeatureState,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Find issues once and fix them in the same call (`spec_feature_fixer`)."""
    try:
        if is_scoped(state):
            raise ValueError("find_fix is not permitted in scoped runs")
        ctx = await load_context(state)
        decisions_text = format_decisions_context(
            ctx.worktree / ctx.project, list(state.get("decisions", [])), ctx.band
        )
    except ValueError as exc:
        _fail_fast(exc)
        raise
    hc_client = hc or HcClient()
    ws = node_workspace(state["workflow_id"], "find_fix", 1, root=root)
    carried = feature_carried(list(state.get("carried_findings", [])), ctx.fid)
    files = {
        **_base_files(ctx, state),
        "decisions.md": decisions_text,
        "findings.json": _json(carried),
    }
    evidence = await prepare_workspace(ws, ctx, state, files=files, hc=hc_client)
    prompt = build_find_fix_prompt(
        ctx=ctx,
        ws=ws,
        state=state,
        carried=carried,
        decisions_text=decisions_text,
        evidence=evidence,
        ctx_files=_ctx_file_names(files),
    )
    res = await _run_node(state, ctx, ws, node="find_fix", prompt=prompt, hc=hc_client, root=root)
    reported = list(res["issues"])
    issues, dropped = apply_issue_cap(reported, int(state.get("issue_cap") or DEFAULT_ISSUE_CAP))
    return {
        "workspace": str(ws.root),
        "issues": issues,
        # With no high/medium issue the node must not edit: the commit step discards an edit.
        "discard_edit": not issues,
        "summary": str(res["summary"]),
        "needs_human": bool(res["needs_human"]),
        "questions": _questions_after(state, res, "spec_feature_fixer"),
        "sources": merge_unique(list(state.get("sources", [])), _used_sources(res, evidence)),
        "evidence_requests": merge_unique(
            list(state.get("evidence_requests", [])), list(res.get("evidence_requests", []))
        ),
        "results_dir": str(ws.result_path.parent),
        "node_log": [
            *state.get("node_log", []),
            _log_entry(
                state,
                ws,
                "find_fix",
                "spec_feature_fixer",
                issue_count=len(issues),
                reported=len(reported),
                dropped=dropped,
                needs_human=bool(res["needs_human"]),
            ),
        ],
    }


async def feature_find_fix_node(state: SpecFeatureState) -> dict[str, Any]:
    """LangGraph activity node for `spec_feature` `find_fix`."""
    return await run_feature_find_fix(state)


async def _build_review_diff(
    ctx: FeatureContext, diff_base: str
) -> tuple[str, str] | None:
    """Return (diff text with workspace paths, short stat) or None when it cannot be computed."""
    if not await _commit_exists(ctx.worktree, diff_base):
        return None
    code, out, _ = await _run_git(
        ctx.worktree, "diff", "--no-color", "--no-ext-diff", diff_base, ctx.head, "--", ctx.rel
    )
    if code != 0:
        return None
    text = _decode_diff(out).replace(ctx.rel, f"work/{ctx.fid}.md")
    added = sum(1 for line in text.splitlines() if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in text.splitlines() if line.startswith("-") and not line.startswith("---"))
    stat_line = f"+{added} -{removed} lines" if text.strip() else "no change (empty diff)"
    return text, stat_line


def _decode_diff(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


async def run_feature_review(
    state: SpecFeatureState,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Judge the committed HEAD in full-file, diff, or scoped diff mode (`spec_issue_review`, read-only)."""
    review_num = int(state["reviews"]) + 1
    try:
        ctx = await load_context(state)
        decisions_text = format_decisions_context(
            ctx.worktree / ctx.project, list(state.get("decisions", [])), ctx.band
        )
        scoped_mode = scope_mode(state)
        scoped_edits: list[dict[str, Any]] = []
        scope_base = ""
        verify_reason = ""
        if scoped_mode:
            scoped_mode, scope_base = _validate_scope_plan(
                state["scope"], feature=ctx.fid, project=ctx.project
            )
            scoped_edits = feature_scope_edits(state["scope"], ctx.fid, ctx.project)
            verify_reason = feature_verify_reason(state["scope"], ctx.fid)
    except ValueError as exc:
        _fail_fast(exc)
        raise
    hc_client = hc or HcClient()
    ws = node_workspace(state["workflow_id"], "feature_review", review_num, root=root)

    mode = "full"
    diff_text = ""
    diff_stat = ""
    review_only = False
    if scoped_mode:
        diff_base = str(state.get("review_baseline") or scope_base)
        computed = await _build_review_diff(ctx, diff_base)
        if computed is None:
            _fail_fast(ValueError(f"Scoped review baseline {diff_base!r} is unavailable"))
        mode = "diff"
        diff_text, diff_stat = computed
        review_only = not scoped_edits
        items = scoped_edits if review_num == 1 else list(state.get("findings", []))
        items_label = (
            "Approved plan items for this feature (verify each even if the diff is empty)"
            if review_num == 1
            else "Open findings of your previous review (verify each at its place)"
        )
        files = {
            **_base_files(ctx, state),
            "decisions.md": decisions_text,
            "findings.json": _json(items),
            "scope.json": _json(
                {
                    "mode": scoped_mode,
                    "base_commit": scope_base,
                    "review_only": review_only,
                    "review_baseline": diff_base,
                    "can_fix": can_enter_fix(state),
                    "edits": scoped_edits,
                    "verify_reason": verify_reason,
                }
            ),
            "review.diff": diff_text,
        }
    else:
        diff_base = str(state.get("diff_base", ""))
        if diff_base:
            computed = await _build_review_diff(ctx, diff_base)
            if computed is not None:
                mode = "diff"
                diff_text, diff_stat = computed
        items = list(state.get("issues", [])) if review_num == 1 else list(state.get("findings", []))
        items_label = (
            "Issues reported and handled by the find+fix step (verify each at its place)"
            if review_num == 1
            else "Open findings of your previous review (verify each at its place)"
        )
        files = {
            **_base_files(ctx, state),
            "decisions.md": decisions_text,
            "findings.json": _json(items),
        }
        if mode == "diff":
            files["review.diff"] = diff_text
    pin_extra = (
        {"source": dict(state.get("source") or {}), "evidence": list(state.get("evidence") or [])}
        if scoped_mode and state.get("source")
        else None
    )
    pin = review_pin(ctx, mode=mode, diff_base=diff_base, files=files, extra=pin_extra)
    await bind_review_pin(ws, pin, harness=_node_harness(NODE_ROLES["feature_review"]), hc=hc_client, root=root)
    evidence = await prepare_workspace(ws, ctx, state, files=files, hc=hc_client)
    prompt = build_review_prompt(
        ctx=ctx,
        ws=ws,
        state=state,
        mode=mode,
        review_num=review_num,
        items=items,
        items_label=items_label,
        decisions_text=decisions_text,
        diff_stat=diff_stat,
        evidence=evidence,
        ctx_files=_ctx_file_names(files),
        scoped_mode=scoped_mode,
        scoped_edits=scoped_edits,
        verify_reason=verify_reason,
        review_only=review_only,
    )
    res = await _run_node(state, ctx, ws, node="feature_review", prompt=prompt, hc=hc_client, root=root)

    questions = _questions_after(state, res, "spec_issue_review")
    update: dict[str, Any] = {
        "workspace": str(ws.root),
        "reviews": review_num,
        "verdict": str(res["verdict"]),
        "findings": list(res["findings"]),
        "summary": str(res["summary"]),
        "needs_human": bool(res["needs_human"]),
        "questions": questions,
        "reviewed_commit": pin["head"],
        "review_modes": [*state.get("review_modes", []), mode],
        # The commit the loop's full review examined is the base of every later diff.
        "diff_base": pin["head"] if mode == "full" else diff_base,
        "verified_commit": pin["head"] if res["verdict"] == "pass" else "",
        "sources": merge_unique(list(state.get("sources", [])), _used_sources(res, evidence)),
        "evidence_requests": merge_unique(
            list(state.get("evidence_requests", [])), list(res.get("evidence_requests", []))
        ),
        "results_dir": str(ws.result_path.parent),
        "node_log": [
            *state.get("node_log", []),
            _log_entry(
                state,
                ws,
                "review",
                "spec_issue_review",
                mode=mode,
                verdict=str(res["verdict"]),
                finding_count=len(res["findings"]),
                reviewed_commit=pin["head"],
                needs_human=bool(res["needs_human"]),
            ),
        ],
    }
    # The review's `work/` stays unchanged except `result/`; tampering is still a violation.
    touched = _review_tampered(ws, ctx)
    if touched:
        update["status"] = "scope_violation"
        update["verdict"] = "fail"
        update["verified_commit"] = ""
        update["findings"] = [
            *update["findings"],
            {
                "severity": "high",
                "requirement": "none",
                "text": f"Scope violation in review: the read-only workspace changed: {', '.join(touched)}",
            },
        ]
        update["summary"] = "검토 중 읽기 전용 작업 공간이 바뀌어 범위 위반으로 중단했습니다."
    return update


def _review_tampered(ws: NodeWorkspace, ctx: FeatureContext) -> list[str]:
    """Names in the review `work/` directory that differ from the committed file."""
    names = sorted(entry.name for entry in os.scandir(ws.work_dir)) if ws.work_dir.is_dir() else []
    bad = [name for name in names if name != f"{ctx.fid}.md"]
    target = ws.work_dir / f"{ctx.fid}.md"
    try:
        same = target.read_bytes() == ctx.feature_bytes and not target.is_symlink()
    except OSError:
        same = False
    if not same:
        bad.append(f"{ctx.fid}.md")
    return bad


async def feature_review_node(state: SpecFeatureState) -> dict[str, Any]:
    """LangGraph activity node for `spec_feature` `review`."""
    return await run_feature_review(state)


async def run_feature_fix(
    state: SpecFeatureState,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Fix only the open reviewer findings (`spec_feature_fixer`)."""
    fix_round = max(1, int(state["reviews"]))
    try:
        ctx = await load_context(state)
        decisions_text = format_decisions_context(
            ctx.worktree / ctx.project, list(state.get("decisions", [])), ctx.band
        )
        scoped_mode = scope_mode(state)
        scoped_edits: list[dict[str, Any]] = []
        scope_base = ""
        if scoped_mode:
            if not can_enter_fix(state):
                raise ValueError(
                    f"fix is not permitted for {ctx.fid!r} in {scoped_mode} scope without edit allowance"
                )
            scoped_mode, scope_base = _validate_scope_plan(
                state["scope"], feature=ctx.fid, project=ctx.project
            )
            scoped_edits = feature_scope_edits(state["scope"], ctx.fid, ctx.project)
    except ValueError as exc:
        _fail_fast(exc)
        raise
    hc_client = hc or HcClient()
    ws = node_workspace(state["workflow_id"], "fix", fix_round, root=root)
    findings = list(state.get("findings", []))
    files = {
        **_base_files(ctx, state),
        "decisions.md": decisions_text,
        "findings.json": _json(findings),
    }
    if scoped_mode:
        files["scope.json"] = _json(
            {
                "mode": scoped_mode,
                "base_commit": scope_base,
                "edits": scoped_edits,
            }
        )
    evidence = await prepare_workspace(ws, ctx, state, files=files, hc=hc_client)
    prompt = build_fix_prompt(
        ctx=ctx,
        ws=ws,
        state=state,
        findings=findings,
        decisions_text=decisions_text,
        evidence=evidence,
        ctx_files=_ctx_file_names(files),
        fix_round=fix_round,
        scoped_mode=scoped_mode,
        scoped_edits=scoped_edits,
    )
    res = await _run_node(state, ctx, ws, node="fix", prompt=prompt, hc=hc_client, root=root)
    return {
        "workspace": str(ws.root),
        "discard_edit": False,
        "addressed": list(res.get("addressed", [])),
        "summary": str(res["summary"]),
        "needs_human": bool(res["needs_human"]),
        "questions": _questions_after(state, res, "spec_feature_fixer"),
        "sources": merge_unique(list(state.get("sources", [])), _used_sources(res, evidence)),
        "evidence_requests": merge_unique(
            list(state.get("evidence_requests", [])), list(res.get("evidence_requests", []))
        ),
        "results_dir": str(ws.result_path.parent),
        "node_log": [
            *state.get("node_log", []),
            _log_entry(
                state,
                ws,
                "fix",
                "spec_feature_fixer",
                files=[f"{ctx.rel}"],
                addressed=list(res.get("addressed", [])),
                needs_human=bool(res["needs_human"]),
            ),
        ],
    }


async def feature_fix_node(state: SpecFeatureState) -> dict[str, Any]:
    """LangGraph activity node for `spec_feature` `fix`."""
    return await run_feature_fix(state)


# --- Trusted copy-back and commit ---------------------------------------------------------


def _inspect_work_dir(work: Path, fid: str) -> tuple[bytes | None, list[str]]:
    """Return (content of work/<fid>.md or None, violations) without following symlinks."""
    violations: list[str] = []
    expected = f"{fid}.md"
    if work.is_symlink() or not work.is_dir():
        return None, [str(work.name) + "/"]
    names = sorted(entry.name for entry in os.scandir(work))
    violations.extend(name for name in names if name != expected)
    content: bytes | None = None
    if expected not in names:
        violations.append(f"{expected} (missing)")
        return None, violations
    path = work / expected
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        violations.append(f"{expected} (not a regular file)")
    elif info.st_size > MAX_FEATURE_BYTES:
        violations.append(f"{expected} (larger than {MAX_FEATURE_BYTES} bytes)")
    else:
        content = path.read_bytes()
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            violations.append(f"{expected} (not UTF-8)")
            content = None
        else:
            if not text.strip():
                violations.append(f"{expected} (empty)")
                content = None
    return content, violations


def _write_atomic(path: Path, content: bytes) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(content)
    os.replace(tmp, path)


async def commit_feature_spec_changes(
    worktree: str | Path,
    project: str,
    feature: str,
    *,
    node: str,
    cycle: int,
    round_num: int = 0,
    workspace: str | Path,
    discard: bool = False,
    scope: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify the writable directory, copy `work/<fid>.md` into the feature worktree and commit.

    In scoped runs (`focused` / `micro`), also mechanically validates the cumulative staged text
    against the Git blob at `scope['base_commit']` via `spec_boundary.check_text_scope` BEFORE
    copying to the feature worktree or committing, preserving exact CR/LF bytes with no silent edits.

    `discard` checks scope but copies nothing (a find+fix edit without a reported issue). A
    retry after a crash is idempotent: an identical file produces no second commit.
    """
    validate_project_id(project)
    _validate_feature_id(feature)
    wt = Path(worktree)
    if not wt.is_dir():
        raise RuntimeError(f"Feature worktree does not exist: {wt}")
    rel = f"{project}/spec/features/{feature}.md"
    head_before = await head_commit(wt)

    content, violations = await asyncio.to_thread(_inspect_work_dir, Path(workspace) / "work", feature)
    if violations:
        return {
            "committed": False,
            "scope_violation": True,
            "violating_files": violations,
            "commit": head_before,
            "changed": False,
            "discarded": False,
        }

    code, status_raw, err = await _run_git(wt, "status", "--porcelain=v1", "-z", "-uall")
    if code != 0:
        raise RuntimeError(f"git status failed in {wt}: {_decode(err)}")
    stray = sorted(path for path in _parse_porcelain_z(status_raw) if path != rel)
    if stray:
        raise RuntimeError(f"Feature worktree {wt} has unexpected changes: {', '.join(stray)}")

    assert content is not None
    if scope:
        _, scope_base = _validate_scope_plan(scope, feature=feature, project=project)
        if not await _commit_exists(wt, scope_base):
            raise ValueError(f"Scope base_commit does not exist in {wt}: {scope_base}")
        base_bytes = await _git_show(wt, scope_base, rel)
        if base_bytes is None:
            raise ValueError(f"{rel} does not exist at scope base_commit {scope_base[:12]}")
        try:
            before_text = base_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(
                f"{rel} at scope base_commit {scope_base[:12]} is not valid UTF-8"
            ) from exc
        after_text = content.decode("utf-8")
        edits_for_path = feature_scope_edits(scope, feature, project)
        if not edits_for_path and content != base_bytes:
            return _scope_violation_commit_result(
                head_before, feature, f"no admitted edits for {feature}.md"
            )
        try:
            _check_text_scope(before_text, after_text, edits_for_path)
        except ValueError as exc:
            return _scope_violation_commit_result(head_before, feature, str(exc))

    current = await _git_show(wt, "HEAD", rel)
    changed = current != content
    if discard:
        return {
            "committed": False,
            "scope_violation": False,
            "violating_files": [],
            "commit": head_before,
            "changed": changed,
            "discarded": changed,
        }
    if not changed:
        # Nothing new; clean up an interrupted earlier copy of identical content.
        return {
            "committed": False,
            "scope_violation": False,
            "violating_files": [],
            "commit": head_before,
            "changed": False,
            "discarded": False,
        }

    await asyncio.to_thread(_write_atomic, wt / rel, content)
    code, out, err = await _run_git(wt, "add", "--", rel)
    if code != 0:
        raise RuntimeError(f"git add failed in {wt}: {_decode(err) or _decode(out)}")
    message = f"spec({project}): {node} {feature} c{cycle}" + (f" r{round_num}" if round_num else "")
    code, out, err = await _run_git(wt, "commit", "-m", message)
    if code != 0:
        raise RuntimeError(f"git commit failed in {wt}: {_decode(err) or _decode(out)}")
    return {
        "committed": True,
        "scope_violation": False,
        "violating_files": [],
        "commit": await head_commit(wt),
        "changed": True,
        "discarded": False,
        "sha256": _sha(content),
    }


@activity.defn(name="v2_commit_feature_spec")
async def commit_feature_spec_activity(params: CommitFeatureSpecInput) -> dict[str, Any]:
    """Temporal Activity: copy back one node's feature file and commit it."""
    try:
        return await commit_feature_spec_changes(
            params.worktree,
            params.project,
            params.feature,
            node=params.node,
            cycle=params.cycle,
            round_num=params.round,
            workspace=params.workspace,
            discard=params.discard,
            scope=params.scope,
        )
    except ValueError as exc:
        _fail_fast(exc)
        raise


@activity.defn(name="v2_update_feature_source_map")
async def update_feature_source_map_activity(params: FeatureSourceMapInput) -> dict[str, Any]:
    """Temporal Activity: refresh the feature's source map with the files the nodes used."""
    try:
        record = await asyncio.to_thread(
            source_pin.update_source_map,
            params.project,
            params.feature,
            params.source,
            params.used_paths,
            updated_by=params.updated_by,
        )
    except (ValueError, source_pin.SourceSnapshotError) as exc:
        _fail_fast(exc)
        raise
    return {"paths": len(record.get("paths", []))}
