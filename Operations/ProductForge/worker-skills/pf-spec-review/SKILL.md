---
name: pf-spec-review
description: Independently review one feature specification in full or diff mode without editing it. Use for feature review nodes.
---
# Reviewing a feature specification

Follow `pf-spec-graph`. Read only the staged feature files under `work/` (`<n>-<이름>.md`, `REQ-*.md`, `기준/기준-*.md`) and the staged context in `ctx/`, including linked `기준`, external rules and pinned references. This is a read-only review; do not run Git. Follow the mode named by the prompt:

- For each Verify under review, only a leading `` `$ command` `` runs and success is exit 0. Check that expected failures use `` `$ ! cmd` `` or an explicit assertion in the command; treat unmarked code spans as prose. Do not run the commands.
- **Full:** judge the staged feature files against the staged inputs and intended
  behavior. Confirm every listed issue at its cited location.
- **Diff:** confirm the enumerated items at their cited locations, look for
  regressions in `ctx/review.diff`, and check whole-file gate format (markers,
  REQ band, `근거:`, and non-empty AC/Verify). Do not add new medium/low findings on
  unchanged text. Report a pre-existing gate failure or violation of a shared `기준` or external rule as
  `high` with `kind: preexisting_high`.
- **Scoped diff (`focused` / `micro`):** no new issue hunt on unchanged text.
  Verify every approved plan item in `ctx/scope.json` even when `ctx/review.diff`
  is empty, check changed hunks for regressions, verify any stated shared
  dependency or verification reason against the staged `기준`, external rules and the project terms in your instructions, and check whole-feature
  gate format (markers, REQ band, non-empty AC/Verify). Report outside-scope
  blockers only (never expect edits outside admitted ranges); in review-only or
  `micro` runs, no follow-up `fix` runs and failures never broaden scope.

When `ctx/task.json` is present, verify the feature's assigned own items and
judge each direction's `check` even when the diff is empty. Compare against
read-only `ctx/references/`: apply the direction's owner answer where it settles
an open choice, then the rule, verified predecessor text, base text, and goal.
Check exact values (including empty, omitted and
null). Report unassigned behavior changes
in `ctx/run.diff` at least `medium`. A review-only task ends after one review;
report failures without expecting a follow-up fix.

For a slice, a target change contract is not a cumulative norm. Check the change
and each preservation in `ctx/slice.json` against pinned evidence; do not widen the slice. A promotion requires the
full post-change norm, still-applicable acceptance and explicit behavior replacements. No pass
on missing or conflicting evidence; report an evidence request or owner question, not wider work.

Readability notes on newly added or edited owner-facing text and `ctx/graph-notes.md` entries (such as a REQ over 30 KB or a single-use `기준`) are advisory: report them only as non-blocking notes, never as failing findings, and never for untouched text.

`pass` requires no remaining high or medium findings; low (including
readability) never causes failure by itself. Never fail a feature, raise a high
or medium finding, or set `needs_human` solely because a link points to another
feature's `<n>-<이름>.md` document instead of its `기준` file when that `기준`
file is not visible under `ctx/references/` in this turn; record the pending
`기준` path only as a non-blocking note or `evidence_requests` so the integrated
review can request the exact link after both features are merged. For actionable findings give the
REQ/AC, evidence locations (a list of `path:line` strings), expected behavior
and, when possible, replacement wording. Optional `kind`: `unresolved`, `regression`,
`preexisting_high` or `gate`. Use `needs_human` for blocking questions.

Ground any current-behavior claim in supplied pinned evidence only. Report
used repo-relative paths in `sources` and missing paths in `evidence_requests`;
requests do not add files to the working folder.
