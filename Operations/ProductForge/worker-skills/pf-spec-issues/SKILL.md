---
name: pf-spec-issues
description: Find and fix issues in one feature specification, then fix only open Sonnet findings. Use for find_fix and fix nodes.
---
# Fixing a feature specification

For `shared_repair`, use the shared repair procedure in `pf-spec-graph` instead of this feature procedure.

Follow `pf-spec-graph`. Edit only your feature under `work/`. Use the staged context in `ctx/`, including linked shared rules, external rules, pinned references and findings. Do not inspect unstaged files or Git history. Write plain Korean. Use `needs_human` for blocking questions.

When `ctx/task.json` is present, change only its assigned work and use the
read-only `ctx/references/` files. Follow the direction's owner answer where it
settles an open choice, then the rule, verified predecessor text, base text, and
goal. Match references exactly (empty, omitted and null are distinct). If a
direction or finding needs another feature's `기준` that is not visible under
`ctx/references/`, link that feature's `<n>-<이름>.md` document instead of
guessing a path, duplicating the rule or setting `needs_human`, and list the
missing `기준` in `evidence_requests`.

## `find_fix` (one call; unscoped runs only)

- Does not run in scoped (`focused` / `micro`) or review-only runs. In a managed
  task it runs only without a prior passing baseline and addresses only assigned work.
- Check behavior or error-flow gaps, ambiguity, and unverifiable or malformed AC/Verify. Check carried findings
  against current text first; do not reopen resolved items or valid stories.
- Report all highs, then mediums by impact to fill the `issue_cap` (10;
  default; owner may change). Never drop a high even above the cap. Do not
  report low or style-only issues. Return an empty list if none qualify.
- Use `id`, `severity`, `requirement`, `text`, `status`, and `evidence`
  (list of `path:line` locations for current behavior). Fix what you can support
  in the same call with the smallest edit (`fixed`); leave unsupported or
  out-of-scope fixes `open`. If there are no high/medium issues, do not edit.

## `fix` (review follow-up)

Fix only the open reviewer findings, not new issues. Use a suggested
`replacement` when correct. In `addressed`, list only what you addressed.
In scoped (`focused`) runs with admitted edits (`ctx/scope.json`), stay
strictly within the admitted 1-based inclusive line ranges on the target file(s)
under `work/` measured cumulatively from `scope.base_commit`, preserving `CR`/`LF`
bytes on untouched lines. Review-only and `micro` runs never enter `fix`.

For pinned target facts, read only the supplied `source/` files and leave them
unchanged. List used repo-relative paths in `sources`; list needed but unavailable
paths in `evidence_requests`. Requests do not add files to the working folder.
