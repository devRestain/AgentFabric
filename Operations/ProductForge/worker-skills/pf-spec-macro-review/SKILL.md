---
name: pf-spec-macro-review
description: Review the integrated ProductForge specification at its exact digest for intent satisfaction and cross-feature conflicts. Use for integrated_review nodes. Never edits the spec.
---
# Integrated specification review

Review the merged `spec/` at the exact SHA-256 `digest` without editing it:
`index.md`, `map.md` and `choices.md` (in layered; or `index.md` including
`## 기능 지도` and `## 설계 선택` in split/legacy), `contracts/index.md` and
`contracts/<name>.md` (or split `contracts.md` / the legacy index section),
`background/<name>.md` (when present), `ontology.md` and all feature files
(`features/<fid>/index.md`, `requirements.md` and `details/<name>.md` in
layered; `features/<fid>.md` in legacy/split). Use the pinned `outline_approve`
D ID, outline commit/digest and blob IDs of the brief, directions and accepted
ADRs. Read those records, not Outline pane summaries or transcripts. If a
source pin is given, use only its allowed snapshot paths for current behavior.

## Checks

- **Intent satisfaction:** every goal in `brief.md`, the approved outline,
  applied `outline_revise`/`adjust` directions and ADRs is realized across
  features, with nothing outside agreed scope.
- **Cross-feature conflicts & coherence:** `ontology.md` terms/relations,
  shared interfaces/boundaries, state ownership and error handling agree
  across feature files; no duplicate, conflicting or orphaned requirements.
- **Readiness & implementability:** every `REQ-<n>` sits inside its feature's
  band with checkable `AC-<n>-<m>` and `Verify`; cross-feature dependencies are
  explicit.
- **Korean readability and layers (advisory):** in layered projects, note
  L1/L2 readability problems, ACs that pack several behaviors, concrete facts
  outside `details/` and feature overviews that no longer match their
  requirements. Report these only as non-blocking notes, never as failing
  findings.

For a slice, use the bound scope, source and per-feature evidence manifests at the exact
snapshot digest. Judge change, preserved behavior and authority moves only in the approved
reach; check unrelated text only for structural, shared-contract or scope regressions. Return
one preservation result per numbered obligation (`obligation`, `status`, `path`, `line`, `note`)
with the cited staged evidence. Missing or conflicting evidence cannot support `pass`.

## Full, unsliced, unscoped review only

Before judging, trace each producer-to-consumer handoff and its single authority.
Keep the inventory in your working notes, not the result. Use the prompt's `directions`
and `previous` schema; a high or medium finding needs a direction or a concrete owner
question. Recheck every supplied open direction, including deferrals; the narrower
follow-up applies only when earlier directions exist. Read the pinned Outline approval
and named owner answers; an answer takes precedence where it settles a direction's rule.
List known edit locations even when asking the owner; leave `changes` empty only when
locations are unknown. After a newer Outline approval or owner answer, mark shared-file
directions and directions with no `affected_features` obsolete. Issue a new direction
for every edit still needed, shared files included.
Recheck every supplied earlier finding and report it again if it still holds, without
adding a `previous` status for it. No open direction can pass.

Resolve only contradictions within approved intent. Quote exact names, values, and
empty, omitted, or null forms. Prefer one definition others link to. Do not settle a
conflict by majority, or state what an external contract says without reading the
supplied pinned file. Code checks shape, coverage, and citations, not whether a rule
invents product behavior or faithfully interprets a source. When the approved evidence
cannot settle a necessary choice, ask the owner instead of deciding it in a direction.

## Findings and verdict

- Every finding must include `level` (`"detail"` if fixable inside
  `spec/features/<fid>/` in layered or `spec/features/<fid>.md` in legacy/split,
  or `"outline"` if it requires changing `index.md`, `map.md`, `choices.md`,
  `background/*.md`, the feature split, REQ bands, `ontology.md` or shared
  contracts in `contracts/**`, split `contracts.md` or the legacy
  `## 공유 계약` section), `feature` (the
  affected feature ID, or target per prompt schema), `requirement`, `severity`
  (`high` | `medium` | `low`), and `text`.
- `pass` only if intent is satisfied, no cross-feature conflicts or `high`
  findings remain, and the spec is ready for a human approval PR as-is. Echo
  the exact `digest` you reviewed.
