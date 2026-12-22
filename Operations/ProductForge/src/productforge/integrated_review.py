"""Integrated review activity implementation at a pinned Specs digest."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import json
from pathlib import Path
import re
from typing import Any

from operationkit.canonical import canonical
from productforge import source_pin
from productforge.config import repo_root, validate_project_id
from productforge.config import results_dir as state_results_dir
from productforge.config import run_dir as state_run_dir
from productforge.git_ops import head_commit, is_ancestor, resolve_commit
from productforge.hc_client import HcClient, run_interactive_node
from productforge.schemas import (
    legacy_integrated_review, legacy_integrated_review_schema_json, schema_json, validate_node_result,
)
from productforge.spec_feature_graph import IntegratedReviewActivityInput, IntegratedReviewOutput
from productforge.work_records import publish_json

# Every layer check is advisory here, and the rule says where a note can go, because every
# integrated finding stops or reopens the cycle.
_LAYERED_REVIEW_RULE = (
    "In layered features, also look at four layer checks: each AC states one behavior; concrete "
    "facts sit in details/; each overview (index.md) matches its requirements; L1/L2 read well. "
    "All four are advisory (readability of L1/L2 is advisory, and so are the other three): report "
    "them only as a non-blocking note, never as a failing finding. Put that note in "
    '`"summary"` only: do not add it to `"findings"` and do not let it change the `"verdict"`.'
)


def _selected_requirements_for_scope(
    project_dir: Path, scope: Mapping[str, Any]
) -> dict[str, dict[str, Any]]:
    """Extract selected requirement IDs and verify reasons for scoped integrated review."""
    req_re = re.compile(r"^##\s+(REQ-[1-9][0-9]*)\b")
    from productforge import specs
    layout = specs.spec_layout(project_dir)
    edits_by_fid: dict[str, list[dict[str, Any]]] = {}
    # A layered overview or details edit cannot be placed in one REQ, so all of them stay selected.
    unplaced: set[str] = set()
    for edit in scope["edits"]:
        rel = str(edit["path"]).removeprefix("spec/")
        fid = specs.feature_of_spec_path(rel)
        if fid is None:
            continue
        if rel == specs.feature_requirements_path(layout, fid):
            edits_by_fid.setdefault(fid, []).append(dict(edit))
        else:
            unplaced.add(fid)

    selected: dict[str, dict[str, Any]] = {}
    for fid, reason in scope["verify"].items():
        feat_path = project_dir / "spec" / specs.feature_requirements_path(layout, fid)
        all_reqs: list[str] = []
        sections: list[tuple[str, int, int]] = []
        if feat_path.is_file():
            lines = feat_path.read_text(encoding="utf-8").splitlines()
            starts: list[tuple[str, int]] = []
            for lineno, line in enumerate(lines, start=1):
                match = req_re.match(line)
                if match:
                    req_id = match.group(1)
                    all_reqs.append(req_id)
                    starts.append((req_id, lineno))
            for idx, (req_id, start_ln) in enumerate(starts):
                end_ln = starts[idx + 1][1] - 1 if idx + 1 < len(starts) else len(lines)
                sections.append((req_id, start_ln, end_ln))

        edited_reqs: list[str] = []
        for edit in edits_by_fid.get(fid, []):
            e_start, e_end = int(edit["start"]), int(edit["end"])
            for req_id, r_start, r_end in sections:
                if r_start <= e_end and e_start <= r_end and req_id not in edited_reqs:
                    edited_reqs.append(req_id)

        selected[fid] = {
            "reason": reason,
            "selected_requirements": all_reqs if fid in unplaced else edited_reqs or all_reqs,
            "all_requirements": all_reqs,
        }
    return selected


async def run_integrated_review(
    params: IntegratedReviewActivityInput,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> IntegratedReviewOutput:
    """Run the Opus integrated review (`spec_macro_review`) at the exact integrated `spec/` digest."""
    from productforge import specs
    from productforge.spec_v2_activities import (
        _KOREAN_SPEC_RULE, _KOREAN_SUMMARY_RULE, _contracts_label, _fail_fast,
        _pinned_source, _preservation_path, _slice_reach, _source_context, _validate_raw_scope,
    )

    project = validate_project_id(params.project)
    worktree = Path(params.worktree)
    r_dir = state_run_dir(params.workflow_id, root=root)
    res_dir = state_results_dir(params.workflow_id, root=root)
    result_path = res_dir / f"integrated_review_r{params.cycle}.json"

    resolved_root = repo_root() if root is None else root
    try:
        scope = _validate_raw_scope(getattr(params, "scope", None))
        if scope:
            scope_base = scope["base_commit"]
            if await resolve_commit(worktree, scope_base) != scope_base:
                raise ValueError(f"Scope base_commit does not exist in {worktree}: {scope_base}")
            if not await is_ancestor(worktree, scope_base, params.commit):
                raise ValueError(
                    f"Review commit {params.commit} does not descend from scope.base_commit {scope_base}"
                )
    except ValueError as exc:
        _fail_fast(exc)
        raise  # pragma: no cover

    slice_context = params.slice_context
    node = "integrated_review"
    if slice_context:
        if not scope:
            raise ValueError("Slice integration review requires a pinned scope")
        plan, manifest = slice_context["plan"], slice_context["manifest"]
        source = await asyncio.to_thread(source_pin.slice_source, plan, params.source)
        pins = slice_context["pins"]
        if (pins["specs_commit"] != scope["base_commit"] or
                pins["plan_blob"] != params.pins["directions"].get(pins["direction_id"])):
            raise ValueError("Slice integration review is not bound to the approved plan")
        node = "slice_integrated_review"
        source_snapshot = r_dir / f"slice-review-{params.cycle}" / "evidence"
        publish_json(result_path.with_suffix(".input.json"), canonical({"commit": params.commit, "digest": params.digest,
                     "approval": params.pins, "slice": slice_context}))
        await asyncio.to_thread(source_pin.stage_slice_evidence, source, manifest, source_snapshot)
        source_view = {"commit": source["commit"], "paths": list(manifest)}
    else:
        source, source_snapshot = await _pinned_source(params.source, project=project, root=resolved_root)
        source_view = source
    shared_path = specs.shared_contracts(worktree / project)["path"]
    contracts_label = _contracts_label(shared_path)
    layered = shared_path == "spec/contracts/index.md"
    if layered:
        shared_docs = "`spec/index.md`, `spec/map.md`, `spec/choices.md`"
        intent_docs = "`spec/index.md`, `spec/map.md`, `spec/choices.md` (including `## 설계 선택`)"
        feature_target = "`spec/features/<fid>/`"
        ontology_target = "`spec/ontology.md`, `spec/index.md`, `spec/map.md`, `spec/choices.md`, or `spec/background/`"
        layout_line = (
            "- Layout `layered`: each feature is `spec/features/<fid>/` (`index.md` overview, "
            "`requirements.md` contract, `details/<name>.md` facts); shared documents also include "
            "`spec/contracts/` and `spec/background/`.\n"
        )
        prose_rule = f"- {_KOREAN_SPEC_RULE}\n- {_LAYERED_REVIEW_RULE}"
        scoped_prose_rule = prose_rule
    else:
        shared_docs = "`spec/index.md`"
        intent_docs = "`spec/index.md` (including `## 설계 선택`)"
        feature_target = "`spec/features/<fid>.md`"
        ontology_target = "`spec/ontology.md`"
        layout_line = ""
        prose_rule = f'- {_KOREAN_SPEC_RULE} Report hard-to-read prose as `"low"` severity findings.'
        scoped_prose_rule = (
            f'- {_KOREAN_SPEC_RULE} Report hard-to-read prose in the scoped edits as `"low"` severity findings.'
        )
    await _assert_review_snapshot(worktree, project, params)
    pins_json = json.dumps(params.pins, indent=2, ensure_ascii=False)
    merged_text = ", ".join(params.merged) if params.merged else "(none)"
    assessment = ("\n## Admitted Work and Closed Graph Checkpoint\n```json\n"
                  + json.dumps(params.assessment_context, indent=2, ensure_ascii=False) + "\n```\n"
                  if params.assessment_context else "")

    if scope:
        scoped_summary = {
            fid: summary
            for fid, summary in params.feature_summary.items()
            if fid in scope["verify"]
        }
        feature_summary_json = json.dumps(scoped_summary, indent=2, ensure_ascii=False)
        selected_reqs = _selected_requirements_for_scope(worktree / project, scope)
        scoped_target_json = json.dumps(
            {
                "mode": scope["mode"],
                "base_commit": scope["base_commit"],
                "edits": scope["edits"],
                "verify": scope["verify"],
                "selected_requirements": selected_reqs,
            },
            indent=2,
            ensure_ascii=False,
        )
        scoped_feature_paths = ", ".join(
            f"`{project}/spec/features/{fid}/`" if layered else f"`{project}/spec/features/{fid}.md`"
            for fid in scope["verify"]
        )
        prompt = f"""# Task: Scoped Integrated Specification Review ({project}, Cycle {params.cycle}, {scope['mode']})

You are acting as `spec_macro_review` performing a targeted integrated review for `{project}` at its exact SHA-256 digest.

## Scope and Constraints
- Integration worktree (READ-ONLY): `{worktree}`
- Inspect ONLY: {shared_docs}, {contracts_label}, `spec/ontology.md`, the scoped feature file(s) ({scoped_feature_paths}), and the pinned `brief.md`, confirmed directions, and accepted ADRs identified below.
{layout_line}- Scoped mode (`{scope['mode']}`): do NOT conduct new unrelated exploration or raise unscheduled findings on unchanged out-of-scope features.
- Commit SHA: `{params.commit}`
- Exact spec digest: `{params.digest}`
- Features merged this cycle: {merged_text}
- Do NOT edit any files in `{worktree}`.
- The ONLY file you may write is the JSON result file at `{result_path}`.
- Do NOT run git commands, do NOT launch subagents or extra terminals.

## Pinned Intent Records
`outline_approval` identifies the owner's approval. `outline_commit` and `outline_digest` pin the approved outline; `brief`, `directions` and `decisions` pin the exact brief, confirmed directions and accepted ADR blobs for this review. Read the corresponding files, not prior pane transcripts, summaries, or session history.
```json
{pins_json}
```
{_source_context(source_view, source_snapshot)}{assessment}
## Scoped Review Target (pinned edits, selected requirements, affected interfaces)
```json
{scoped_target_json}
```

## Cycle Feature Verification Summary (in-scope features)
```json
{feature_summary_json}
```

## What to Check
- Pinned edits (`edits` above) against the pinned `brief.md`, confirmed directions, accepted ADRs, {intent_docs}, {contracts_label}, and `spec/ontology.md`.
- Selected requirements (`selected_requirements` above) and affected interfaces (`verify` reasons, {contracts_label}, `spec/ontology.md`) for cross-feature contradictions and shared-contract drift.
- Blocking regressions and structural readiness-gate integrity (`REQ-<n>` / `AC-<n>-<m>` / `Verify:` completeness) introduced by the scoped edits.
- Do NOT explore unrelated out-of-scope features or invent unscheduled issues on unaffected text.
- Tag EVERY finding with `"level"`:
  - `"detail"`: fixable inside {feature_target} in the next cycle without altering shared contracts, ontology, or feature list.
  - `"outline"`: requires changing the feature list, REQ bands, shared contracts ({contracts_label}), or {ontology_target} (stops cycles for owner outline review).
- Tag `"feature"` with the affected feature ID (or `""` for shared/cross-cutting outline findings).
{scoped_prose_rule}

## Deliverables
Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{legacy_integrated_review_schema_json()}
```

- `"digest"` MUST echo this exact string: `"{params.digest}"`.
- {_KOREAN_SUMMARY_RULE}
- Use `"verdict": "pass"` ONLY when the pinned edits, selected requirements, and affected interfaces satisfy intent with no blocking regressions, cross-feature conflicts, or open high-severity issues; otherwise `"verdict": "fail"` with concrete `"findings"`.
After writing `{result_path}`, stop immediately and reply "Done.".
"""
    else:
        feature_summary_json = json.dumps(params.feature_summary, indent=2, ensure_ascii=False)
        prompt = f"""# Task: Integrated Specification Review ({project}, Cycle {params.cycle})

You are acting as `spec_macro_review` reviewing the integrated specification for `{project}` at its exact SHA-256 digest.

## Scope and Constraints
- Integration worktree (READ-ONLY): `{worktree}`
- Project directory to inspect: `{worktree}/{project}/` (`spec/` and only the brief, confirmed directions and accepted ADRs identified below)
{layout_line}- Commit SHA: `{params.commit}`
- Exact spec digest: `{params.digest}`
- Features merged this cycle: {merged_text}
- Do NOT edit any files in `{worktree}`.
- The ONLY file you may write is the JSON result file at `{result_path}`.
- Do NOT run git commands, do NOT launch subagents or extra terminals.

## Pinned Intent Records
`outline_approval` identifies the owner's approval. `outline_commit` and `outline_digest` pin the approved outline; `brief`, `directions` and `decisions` pin the exact brief, confirmed directions and accepted ADR blobs for this review. Read the corresponding files, not prior pane transcripts, summaries, or session history.
```json
{pins_json}
```
{_source_context(source, source_snapshot)}{assessment}
## Cycle Feature Verification Summary
```json
{feature_summary_json}
```

## What to Check
- Intent satisfaction against the pinned `brief.md`, confirmed directions and accepted ADRs, {intent_docs}, {contracts_label}, and `spec/ontology.md`.
- Cross-feature contradictions, shared-contract drift, missing cross-feature flows, and REQ/AC/Verify completeness.
- Tag EVERY finding with `"level"`:
  - `"detail"`: fixable inside {feature_target} in the next cycle without altering shared contracts, ontology, or feature list.
  - `"outline"`: requires changing the feature list, REQ bands, shared contracts ({contracts_label}), or {ontology_target} (stops cycles for owner outline review).
- Tag `"feature"` with the affected feature ID (or `""` for shared/cross-cutting outline findings).
{prose_rule}

## Deliverables
Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{legacy_integrated_review_schema_json()}
```

- `"digest"` MUST echo this exact string: `"{params.digest}"`.
- {_KOREAN_SUMMARY_RULE}
- Use `"verdict": "pass"` ONLY when intent is satisfied with no cross-feature conflicts or open high-severity issues; otherwise `"verdict": "fail"` with concrete `"findings"`.
After writing `{result_path}`, stop immediately and reply "Done.".
"""

    if slice_context:
        prompt = prompt.replace(legacy_integrated_review_schema_json(), schema_json(node))
        prompt += ("\n## Owner-confirmed slice and evidence membership\n"
                   "Judge only the approved change and preservation obligations, including reached cross-feature risks. "
                   "For each preserve entry give exactly one preservation verdict (1-based obligation number) "
                   "citing its approved staged evidence, with a line and a concrete note. "
                   "Use fail with a concrete finding for unsupported obligations. Do not execute target commands.\n"
                   f"{json.dumps(slice_context, ensure_ascii=False)}\n")
    token = legacy_integrated_review.set(not slice_context)
    try:
        result = await run_interactive_node(
            role="spec_macro_review",
            node=node,
            prompt=prompt,
            result_path=result_path,
            workflow_id=params.workflow_id,
            round_num=params.cycle,
            cwd=worktree,
            run_dir=r_dir,
            project=project,
            expected_digest=params.digest,
            hc=hc,
            slot=True,
            slot_root=resolved_root,
            executor_ref=params.executor_ref,
            role_bindings=params.role_bindings,
        )
    finally:
        legacy_integrated_review.reset(token)
    await _assert_review_snapshot(worktree, project, params)
    if slice_context:
        result = validate_node_result(node, result, expected_digest=params.digest)
        await asyncio.to_thread(source_pin.stage_slice_evidence, source, manifest, source_snapshot)
        preservation = plan["preserve"]
        by_obligation = {row["obligation"]: row for row in result["preservation"]}
        if (len(by_obligation) != len(result["preservation"]) or
                set(by_obligation) != set(range(1, len(preservation) + 1))):
            raise ValueError("Integrated review must judge exactly the admitted preservation obligations")
        for number, row in by_obligation.items():
            path = _preservation_path(preservation[number - 1]["evidence"], source, manifest)
            if row["path"] != path or not 1 <= row["line"] <= manifest[path]["lines"]:
                raise ValueError("Integrated review preservation citation is outside the approved evidence")
        if (any(item["status"] != "supported" for item in by_obligation.values()) and
                (result["verdict"] != "fail" or not result["findings"])):
            raise ValueError("Missing or failed preservation evidence cannot pass integration review")
        if any(row["feature"] and row["feature"] not in _slice_reach(plan) for row in result["findings"]):
            raise ValueError("Integrated review widened the slice findings")
    return {**result, "pins": params.pins, **({"slice": slice_context["pins"]} if slice_context else {})}


async def _assert_review_snapshot(worktree: Path, project: str, params: IntegratedReviewActivityInput) -> None:
    """Check the review file view and recorded intent pins before launch and adoption."""
    from productforge.gate import spec_digest
    from productforge.spec_v2_activities import _blob_id, _fail_fast, _require_clean

    try:
        if await head_commit(worktree) != params.commit:
            raise ValueError("Integration HEAD no longer matches the review commit")
        actual_digest = spec_digest(worktree / project)
        if actual_digest != params.digest:
            raise ValueError("Integration spec digest no longer matches the review digest")
        pins = params.pins
        paths = {
            f"{project}/brief.md": pins["brief"],
            **{f"{project}/directions/{did}.md": blob for did, blob in pins["directions"].items()},
            **{f"{project}/decisions/{aid}.md": blob for aid, blob in pins["decisions"].items()},
        } if pins else {}
        await _require_clean(worktree, f"{project}/spec", *paths)
        for path, expected in paths.items():
            if await _blob_id(worktree, params.commit, path) != expected:
                raise ValueError(f"{path}: intent blob no longer matches the review pin")
    except ValueError as exc:
        _fail_fast(exc)
