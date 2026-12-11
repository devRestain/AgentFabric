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
- For each finding, record the location, the observed defect, the criterion or
  rule it violates and its severity.
