---
name: pf-spec-review
description: Independently review one feature specification in full or diff mode without editing it. Use for feature review nodes.
---
# Reviewing a feature specification

Read only your feature's files under `work/` (`index.md`, `requirements.md`, and
`details/<name>.md` in layered; `work/<fid>.md` in legacy/split) and supplied
context (`ctx/contracts.md`, plus `ctx/contracts/*.md` when present in layered,
ontology, REQ band, mapped ADRs/questions and listed findings). This is a
read-only review; do not run Git. Follow the mode named by the prompt:

- **Full:** judge the whole file against the shared inputs and intended
  behavior. Confirm every listed issue at its cited location.
- **Diff:** confirm the enumerated items at their cited locations, look for
  regressions in `ctx/review.diff`, and check whole-file gate format (markers,
  REQ band, and non-empty AC/Verify). Do not add new medium/low findings on
  unchanged text. Report a pre-existing gate or shared-contract break as
  `high` with `kind: preexisting_high`.
- **Scoped diff (`focused` / `micro`):** no new issue hunt on unchanged text.
  Verify every approved plan item in `ctx/scope.json` even when `ctx/review.diff`
  is empty, check changed hunks for regressions, verify any stated shared
  dependency / verification reason against `ctx/contracts.md` (and
  `ctx/contracts/*.md` when present) and `ctx/ontology.md`, and check whole-file
  gate format (markers, REQ band, non-empty AC/Verify). Report outside-scope
  blockers only (never expect edits outside admitted ranges); in review-only or
  `micro` runs, no follow-up `fix` runs and failures never broaden scope.

When `ctx/task.json` is present, verify the feature's assigned own items and
judge each direction's `check` even when the diff is empty. Compare against
read-only `ctx/references/`: apply the direction's owner answer where it settles
an open choice, then the rule, verified predecessor text, base text, and goal.
Check exact values (including empty, omitted and
null) and links to the rule's owning spec. Report unassigned behavior changes
in `ctx/run.diff` at least `medium`. A review-only task ends after one review;
report failures without expecting a follow-up fix.

For a first scoped slice review, a full read of the selected feature is allowed, but keep
write, dependency and findings scope fixed. A target change contract is not a cumulative norm;
check the change and each reached preservation against pinned evidence. A promotion requires the
full post-change norm, still-applicable acceptance and explicit behavior replacements. No pass
on missing or conflicting evidence; report an evidence request or owner question, not wider work.

In layered features, note when text added or changed in this run packs more
than one behavior into an AC or keeps concrete facts outside `details/`, and
when `index.md` no longer matches the requirements. These layer and L1/L2
readability notes are advisory: report them only as non-blocking notes, never
as failing findings, and never for untouched existing text. The existing
failing rules (unverifiable AC/Verify, contract or ontology violations, band
errors) are unchanged.

`pass` requires no remaining high or medium findings; low (including
readability) never causes failure by itself. For actionable findings give the
REQ/AC, evidence locations (a list of `path:line` strings), expected behavior
and, when possible, replacement wording. Optional `kind`: `unresolved`, `regression`,
`preexisting_high` or `gate`. Use `needs_human` for blocking questions.

Ground any current-behavior claim in supplied pinned evidence only. Report
used repo-relative paths in `sources` and missing paths in `evidence_requests`;
requests do not add files to the working folder.
