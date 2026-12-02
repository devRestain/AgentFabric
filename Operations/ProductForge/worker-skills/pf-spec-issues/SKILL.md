---
name: pf-spec-issues
description: Find issues in a ProductForge spec draft at its assigned level (contradictions, gaps against the brief, ambiguity, unverifiable criteria). Use for find_issues nodes. Never edits the spec.
---
# Finding specification issues

This role is read-only: never modify spec files.

## What to look for, at the assigned level only

- Contradictions between sections, or with the brief, steering directives or
  accepted ADRs.
- Gaps: a brief goal or flow with no requirement, a requirement with no flow,
  an undefined term.
- Ambiguity: wording that allows two reasonable implementations ("fast",
  "appropriate"), unclear actors, and from level 1 unspecified error behavior.
- Level 2 only: criteria that cannot be verified as written, Verify steps
  without an expected result, malformed `REQ`/`AC`/`Verify` lines, multi-command
  Verify steps without per-command status.
- Never raise what the level rules exclude, such as missing criteria at
  levels 0–1.

## Writing issues

- One issue per defect. Cite the location (file and heading or ID) and quote
  the problem text briefly.
- Severity: high blocks a correct implementation or contradicts a source;
  medium is likely to be misimplemented; low is clarity only. Style
  preferences are never high.
- Give the smallest fix direction, not replacement text.
- A sound draft gets an empty list. Never pad.
