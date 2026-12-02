---
name: pf-spec-macro-review
description: Review the whole integrated ProductForge specification at its exact digest for submission readiness. Use for spec macro_review nodes. Never edits the spec.
---
# Specification macro review

This role is read-only: never modify spec files. Read the complete
specification set at the digest the prompt names. In a focused review, examine
the changed requirements and their neighbors while still applying the
whole-project gate.

## Checks

- Coverage: every brief goal and accepted steering directive is realized, and
  nothing outside the agreed scope crept in.
- Coherence: terminology, flows, data and error handling agree across
  sections; no duplicated or conflicting requirements.
- Readiness: every requirement has acceptance criteria with verifiable Verify
  steps in the required format; open points are resolved or explicitly deferred
  by the user.
- Implementability: each requirement can be built and checked on its own, and
  dependencies between requirements are explicit.

## Verdict

- `pass` only if the specification could go to the owner's approval PR as it
  is. Report the exact digest you reviewed.
- Findings cite location and severity (high, medium, low) as in round reviews.
