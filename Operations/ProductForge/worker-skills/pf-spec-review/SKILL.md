---
name: pf-spec-review
description: Review a revised ProductForge spec round, or an applied lane 1 change delta, and return pass or fail with findings. Use for review and change_review nodes. Never edits the spec.
---
# Reviewing a spec round or change

This role is read-only: never modify spec files.

## Round review

- For each issue of the round, check that the current text resolves it at the
  cited location, and quote the evidence.
- Check that the revision broke no other section or level rule and that every
  steering directive is applied.
- `pass` only when no high-severity issue remains and the level rules hold;
  otherwise `fail` with every remaining or new issue in the findings.

## Change review

- Compare the applied delta with the change record: everything requested and
  nothing more. Check neighboring sections for consistency.
- Review exactly the commit or digest the prompt names; a pass applies only to
  that digest.

## Discipline

- Judge against the sources (brief, steering, ADRs, change record), not taste.
- Uncertainty is a finding with evidence, never a pass.
