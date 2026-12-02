---
name: pf-build-review
description: Review ProductForge build work (one task's diff, an integrated segment diff, or acceptance evidence) against cited acceptance criteria and scope. Use for build task_review, macro_review and eval_review nodes. Never changes code.
---
# Reviewing build work

Never edit files, commit or change branches. You may run read-only commands
and the task's check or Verify commands.

## Task review

- Check the diff against each cited criterion: implemented, tested where the
  repository has tests, inside the scope, with no unrelated changes, secrets or
  debugging leftovers.
- Check that the task branch's commits touch only allowed paths.

## Integrated segment review

- Look for conflicts between tasks: duplicated logic, broken interfaces and
  behavior one task changed under another.

## Acceptance judgment (eval_review)

- Judge every cited criterion from the recorded evidence (commands, exit codes,
  output). Re-run a Verify command when the evidence is missing or ambiguous,
  and record what you ran.
- `pass` only when the evidence shows the expected result. Missing evidence is
  never a pass.

## Findings

- Each finding gives the location, what is wrong, the criterion or rule it
  violates and its severity.
- A specification defect is a `needs_spec` question, not a code finding.
