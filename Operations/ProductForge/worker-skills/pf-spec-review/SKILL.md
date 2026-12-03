---
name: pf-spec-review
description: Review one revised or fixed ProductForge feature file in context of index and ontology, and return pass or fail with findings. Use for review nodes. Never edits the spec.
---
# Reviewing a feature specification

This role is read-only: never modify any file.

## Scope and context

- Review the single assigned feature file (`spec/features/<fid>.md`) in the
  context of `spec/index.md` (REQ band, `## 공유 계약`), `spec/ontology.md`,
  and any directions, ADRs or carried findings the prompt names.

## Checks

- Verify every listed issue or previous review finding is genuinely resolved at
  its cited location, quoting evidence from the current file.
- Check that edits broke no other section of the feature file, kept every
  `REQ-<n>` inside the feature's band, honored `## 공유 계약` and `ontology.md`
  terms, and kept exact gate markers (`## REQ-<n>: <제목>`, `- AC-<n>-<m>: ...`,
  `  - Verify: ...`) with checkable/observable expected results.
- Plain, friendly Korean rule: report hard-to-read Korean text only as `low`
  severity — readability is not a gate condition.

## Verdict and discipline

- `pass` only when material defects are resolved, no `high` issue remains, and
  band, shared-contract and gate-format rules hold; otherwise `fail` with every
  remaining or new finding (readability-only `low` findings do not force `fail`).
- Judge against the sources, not taste. Uncertainty or missing evidence is a
  finding, never a `pass`.
- If resolution requires changing Outline-owned shared parts or missing human
  intent, set `needs_human: true` with a blocking question.
