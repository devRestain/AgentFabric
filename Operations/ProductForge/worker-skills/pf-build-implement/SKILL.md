---
name: pf-build-implement
description: Use for ProductForge implementation checks, commit audit and integration conflict inspection.
---
# BUILD implementation procedure

- For an implementation, run the check from the task worktree. If it fails,
  inspect the failing assertion and compare with the start commit to distinguish
  a regression from an existing failure. Before committing, inspect `git diff
  --cached --name-status` and stage intended files by explicit path. Use `git
  log --format=%H <start>..HEAD` to obtain the commit list for the result.
- For an integration conflict, inspect `git diff --name-only --diff-filter=U`
  to identify unresolved files and `git diff --check` to detect leftover conflict
  markers before reporting the result.
