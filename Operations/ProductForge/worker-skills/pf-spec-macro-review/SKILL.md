---
name: pf-spec-macro-review
description: Review the integrated ProductForge specification at its exact digest for intent satisfaction and cross-feature conflicts. Use for integrated_review nodes. Never edits the spec.
---
# Integrated specification review

Write only the result. Review the merged `spec/` at the exact SHA-256 `digest`:
`index.md` (including `## 설계 선택`), `contracts.md` (or the legacy index
section), `ontology.md` and all feature files. Use the pinned `outline_approve`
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
- **Korean readability:** report hard-to-read Korean prose as `low` severity
  (not a gate condition).

## Findings and verdict

- Every finding must include `level` (`"detail"` if fixable inside
  `spec/features/*.md`, or `"outline"` if it requires changing the feature
  split, REQ bands, `ontology.md` or shared contracts in `contracts.md` or the
  legacy `## 공유 계약` section), `feature` (the
  affected feature ID, or target per prompt schema), `requirement`, `severity`
  (`high` | `medium` | `low`), and `text`.
- `pass` only if intent is satisfied, no cross-feature conflicts or `high`
  findings remain, and the spec is ready for a human approval PR as-is. Echo
  the exact `digest` you reviewed.
