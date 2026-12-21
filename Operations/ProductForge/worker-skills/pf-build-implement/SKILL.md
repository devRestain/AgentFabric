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
- For a slice, only edit the exact assigned files, including both sides of a rename. Land target
  spec/trace with the implementation as assigned (see `SPEC.md` §7): update the local norm,
  replace it with the exact reference and aliases, or restore the norm for a demotion. Keep
  shared and unaffected behavior intact. Run the target-owned offline checks without Specs
  access; the fixed BUILD check verifies the Git/Specs joins separately. A pure fix does not repin.
- For an integration conflict, inspect `git diff --name-only --diff-filter=U`
  to identify unresolved files and `git diff --check` to detect leftover conflict
  markers before reporting the result.
