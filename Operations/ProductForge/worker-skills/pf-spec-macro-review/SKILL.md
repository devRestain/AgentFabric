---
name: pf-spec-macro-review
description: Review the integrated ProductForge specification at its exact digest for intent satisfaction and cross-feature conflicts. Use for integrated_review nodes. Never edits the spec.
---
# Integrated specification review

Follow `pf-spec-graph`. Review the merged `spec/` at the exact SHA-256 `digest` without editing it. Use `external.md` and the supplied pins for external rules. Use the pinned `outline_approve`
D ID, outline commit/digest and blob IDs of the brief, directions and accepted
ADRs. Read those records, not Outline pane summaries or transcripts. If a
source pin is given, use only its allowed snapshot paths for current behavior.

## Checks

- **Intent satisfaction:** every goal in `brief.md`, the approved outline,
  applied `outline_revise`/`adjust` directions and ADRs is realized across
  features, with nothing outside agreed scope.
- **Readiness & implementability:** judge whether the integrated behavior is complete enough to implement and verify, including state ownership and error paths.
- **Korean readability (advisory):** report problems in owner-facing text only as non-blocking notes, never as failing findings.

For a slice, use the bound scope, source and per-feature evidence manifests at the exact
snapshot digest. Judge change, preserved behavior and authority moves only in the approved
reach; check unrelated text only for structural, shared-rule or scope regressions. Return
one preservation result per numbered obligation (`obligation`, `status`, `path`, `line`, `note`)
with the cited staged evidence. Missing or conflicting evidence cannot support `pass`.

## Full, unsliced, unscoped review only

Use the prompt's `directions`
and `previous` schema; a high or medium finding needs a direction or a concrete owner
question. Recheck every supplied open direction, including deferrals; the narrower
follow-up applies only when earlier directions exist. Read the pinned Outline approval
and named owner answers; an answer takes precedence where it settles a direction's rule.
List known edit locations even when asking the owner; leave `changes` empty only when
locations are unknown. For shared files set the change's `feature` to empty. For a REQ band change,
include both the map edit and a feature change identifying each feature whose band changes.
After a newer Outline approval or owner answer, close earlier directions if the approved inputs
supersede them; issue a new direction for every edit still needed.
Recheck every supplied earlier finding and report it again if it still holds, without
adding a `previous` status for it. No open direction can pass.

Keep directions within approved intent and quote exact names and values, including empty, omitted or null forms. Ask the owner when the approved evidence cannot settle a necessary choice.

## Findings and verdict

- Every finding includes `level` (`outline` only for owner-page or mapped feature-list changes;
  `detail` for shared rules, terms, REQ bands and feature edits), `feature` (the affected feature ID
  or empty for a shared finding), `requirement`, `severity` (`high|medium|low`) and `text`.
  Name the actual edit paths. For a feature-list change, cite the corresponding change to the owner
  page instead of requesting a map-only repair.
- `pass` only if intent is satisfied, no cross-feature conflicts or `high`
  findings remain, and the spec is ready for a human approval PR as-is. Echo
  the exact `digest` you reviewed.
