---
name: pf-spec-issues
description: Find and fix issues in one feature specification, then fix only open Sonnet findings. Use for find_fix and fix nodes.
---
# Fixing a feature specification

Edit only your feature's files under `work/` (`index.md`, `requirements.md`, and
`details/<name>.md` in layered; `work/<fid>.md` in legacy/split). Read `ctx/`
for the shared-contract section (`ctx/contracts.md`, plus `ctx/contracts/*.md`
when present in layered), ontology, REQ band, mapped ADRs and question answers,
and listed findings. Do not inspect the full index, other features,
`background/`, or repository history. Keep exact REQ/AC/Verify markers, the
assigned band and plain Korean. Use `needs_human` for blocking questions.

When `ctx/task.json` is present, change only its assigned work and use the
read-only `ctx/references/` files. Follow the direction's owner answer where it
settles an open choice, then the rule, verified predecessor text, base text, and
goal. Match references exactly (empty, omitted and null
are distinct). Link to the owning spec instead of restating its rule.

## `find_fix` (one call; unscoped runs only)

- Does not run in scoped (`focused` / `micro`) or review-only runs. In a managed
  task it runs only without a prior passing baseline and addresses only assigned work.
- Check contradictions, behavior or error-flow gaps, ambiguity, shared-contract
  drift, and unverifiable or malformed AC/Verify. Check carried findings
  against current text first; do not reopen resolved items or settled ADRs.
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
