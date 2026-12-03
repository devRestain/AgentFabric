---
name: pf-spec-macro-review
description: Review the integrated ProductForge specification at its exact digest for intent satisfaction and cross-feature conflicts. Use for integrated_review nodes. Never edits the spec.
---
# Integrated specification review

This role is read-only: never modify any file. Review the complete integrated
`<project>/spec/` (`index.md`, `ontology.md`, all `spec/features/*.md`) at the
exact SHA-256 `digest` the prompt gives, against `brief.md`, `directions/` and
accepted `decisions/ADR-*.md`.

## Checks

- **Intent satisfaction:** every goal in `brief.md`, the approved outline,
  applied `outline_revise`/`adjust` directions and ADRs is realized across
  features, with nothing outside agreed scope.
- **Cross-feature conflicts & coherence:** `ontology.md` terms/relations,
  `## 공유 계약` interfaces/boundaries, state ownership and error handling agree
  across feature files; no duplicate, conflicting or orphaned requirements.
- **Readiness & implementability:** every `REQ-<n>` sits inside its feature's
  band with checkable `AC-<n>-<m>` and `Verify`; cross-feature dependencies are
  explicit.
- **Korean readability:** report hard-to-read Korean prose as `low` severity
  (not a gate condition).

## Findings and verdict

- Every finding must include `level` (`"detail"` if fixable inside
  `spec/features/*.md`, or `"outline"` if it requires changing `index.md`,
  `ontology.md`, feature split, REQ bands or `## 공유 계약`), `feature` (the
  affected feature ID, or target per prompt schema), `requirement`, `severity`
  (`high` | `medium` | `low`), and `text`.
- `pass` only if intent is satisfied, no cross-feature conflicts or `high`
  findings remain, and the spec is ready for a human approval PR as-is. Echo
  the exact `digest` you reviewed.
