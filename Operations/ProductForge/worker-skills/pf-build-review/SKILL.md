---
name: pf-build-review
description: Review one ProductForge build task's diff against its cited acceptance criteria and scope. Use for task review only; never change code.
---
# Reviewing a build task

Never edit files, commit or change branches. You may run read-only commands
and the task's check or Verify commands.

## Task review

- Check the diff against each cited criterion: implemented, tested where the
  repository has tests, inside the scope, with no unrelated changes, secrets or
  debugging leftovers.
- Check that the task branch's commits touch only allowed paths.

## Findings

- Each finding gives the location, what is wrong, the criterion or rule it
  violates and its severity.
- A specification defect is a `needs_spec` question, not a code finding.
