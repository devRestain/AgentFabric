---
name: pf-build-review
description: Inspect exact BUILD task commits and report evidence-backed review findings.
---
# BUILD task review procedure

- Inspect the pinned base-to-head diff and each commit's changed paths; a
  change reverted later can disappear from the net diff. Inspect test assertions
  against the cited criteria rather than relying on test names or exit codes alone.
- Verify the change is tested where the repository has tests. Check the diff for
  unrelated changes, secrets, and debugging leftovers; do not pass with any of these.
- For a slice, independently check target spec/trace coverage, surviving or deliberately
  replaced local handles, duplicate normative prose, preservation and the exact path envelope.
  Treat the reviewed output as a candidate, not activation. A pure fix must not change the
  active pin. A Manager verdict does not replace the admitted AC/Verify or the aggregate check.
- `high` and `medium` findings fail the task; `low` ones are notes beside a pass.
- When the prompt lists what later Works own, do not fail this Work for it. Fail only what this Work itself does wrong.
- For each finding, record the location, the observed defect, the criterion or
  rule it violates and its severity.
