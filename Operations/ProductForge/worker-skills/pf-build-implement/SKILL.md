---
name: pf-build-implement
description: Implement one ProductForge build task in its task worktree against cited acceptance criteria, run its check and commit on the task branch; also resolve integration merge conflicts. Use for worker and integrate nodes.
---
# Implementing a build task

## Before coding

- Read the task goal, cited requirements and acceptance criteria, edit scope
  and check command in the prompt, and the requirement sections it includes.
- Read the repository's instruction files and the code you will change. Follow
  its existing structure, style and test patterns.

## Implementing

- Change only files in scope. Make the smallest change that satisfies every
  cited criterion; no speculative features, refactors or dependency changes
  the task does not require.
- When the repository has tests, add or update tests that exercise the cited
  criteria.
- When the specification is wrong or ambiguous for this task, stop and set
  `needs_spec` with a blocking question instead of guessing.

## Checking and committing

- Run the prompt's check command in the worktree and fix failures your change
  caused. Record the exact command and exit code.
- Commit on the given task branch with explicit paths
  (`git add -- <paths>`) and a clear message. Never use `git add -A`, `.` or
  `-u`, `git commit -a`, amend commits you did not create, push, merge, rebase
  or switch branches.
- List every commit SHA you created.

## Integration conflicts (integrate node)

- Resolve only the conflicted hunks, keeping the intent of both tasks. Run the
  check and conclude the merge exactly as the prompt says.
