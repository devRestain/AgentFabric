---
name: pf-spec-issues
description: Find contradictions, gaps, ambiguity and unverifiable criteria in one ProductForge feature file against index and ontology. Use for find_issues nodes. Never edits the spec.
---
# Finding specification issues

This role is read-only: never modify any file.

## Scope and context

- Inspect the single assigned feature file (`spec/features/<fid>.md`) in the
  context of `spec/index.md` (`## 기능 지도`, REQ band, `## 공유 계약`),
  `spec/ontology.md`, and any brief, directions or ADRs the prompt names.

## What to look for

- Contradictions: within the feature file, or against `## 공유 계약`,
  `ontology.md` terms/relations, brief, directions or ADRs.
- Gaps: assigned intent lacking behavior or criteria, missing error or edge
  flows, undefined terms, or `REQ-<n>` outside the feature's band.
- Ambiguity: wording allowing two reasonable implementations ("fast",
  "appropriate"), unclear actors or unspecified state transitions.
- Verification & markers: missing or unverifiable `AC-<n>-<m>`, missing or
  empty `Verify`, `Verify` lacking an expected result or per-command exit
  status, or malformed `## REQ-<n>: <제목>` / `- AC-<n>-<m>: ...` / `  - Verify: ...`.
- Readability: hard-to-read or needlessly jargon-heavy Korean prose is `low`
  severity only (never `high` or `medium`).

## Writing issues

- One issue per defect; cite file, heading/`REQ`/`AC` ID, and quote briefly.
- Severity: `high` blocks correct implementation, breaks gate format or
  verifiability, or violates shared contracts/bands/sources; `medium` risks
  misimplementation or misses edge behavior; `low` is clarity/readability only.
- Give the smallest fix direction, not replacement text. If a fix requires
  changing Outline-owned shared parts, note that explicitly.
- A sound feature file gets an empty list. Never pad.
