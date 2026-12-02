---
name: pf-spec-author
description: Write and revise ProductForge specifications at level 0 (skeleton), 1 (behavior) or 2 (acceptance), and apply confirmed lane 1 change deltas. Use for draft, revise and apply_change nodes.
---
# Specification authoring

## The specification

One whole-project Markdown document set under `<project>/spec/` in the Specs
worktree, grown in levels:

- Level 0, skeleton: goal, scope and non-goals, glossary, main flows,
  requirement titles with one-line intent, open points.
- Level 1, behavior: expected behavior per requirement, including error and
  edge flows.
- Level 2, acceptance: acceptance criteria and verification methods in the
  exact `REQ-<n>` / `AC-<n>-<m>` / `Verify:` format the prompt gives.

Write what the assigned level asks. Do not anticipate a later level and never
drop content an earlier level settled.

## Sources of intent

- Product intent comes only from the sources the prompt lists: the brief,
  steering records (`steering/S-<n>.md`), accepted answers and ADRs. Apply
  every steering directive.
- Never invent requirements. Missing intent stays an explicit open point at
  levels 0–1, or becomes a blocking question when it blocks the assigned level.
- Never write `questions/`, `decisions/`, `steering/` or `levels/` records;
  return questions in the result instead.

## Writing rules

- Edit only the requirement sections assigned. Keep all other text unchanged
  and keep requirement IDs stable; never renumber.
- One requirement per heading. Plain declarative sentences, one behavior each,
  no marketing language or padding.
- Use glossary terms; define a term before relying on it.
- At level 2 every criterion is checkable by a command or an observable
  behavior with an expected result. A Verify step with several commands makes
  each command's exit status observable.
- Keep the document's existing language.

## Revising

- Fix each listed issue at its location with the smallest change. List as
  addressed only the issues you actually resolved.
- Leave sections that no issue touches unchanged.

## Change deltas (lane 1)

- Apply the confirmed delta once, exactly within the change record's scope.
  There is no issue loop: if the delta is ambiguous, raise a blocking question.

## Before writing the result

- Every assigned section meets its level, nothing outside it changed, the
  format rules hold and every listed file exists.
