---
name: pf-build-implement
description: Implement one ProductForge build task in its task worktree against cited acceptance criteria, run its check and commit on the task branch; also resolve integration merge conflicts. Use for worker and integrate nodes.
---
# Implementing a build task

- Make the smallest change that satisfies every cited criterion. When the
  repository has tests, add or update tests that exercise the criteria.
- Use `needs_spec` for blocking specification questions.

## Checking and committing

- Run the task check in the worktree and fix failures your change caused.
- Stage the intended files explicitly (`git add -- <paths>`) and commit on the
  given task branch with a clear message. Do not amend others' commits.
- List every commit SHA you created.

## Integration conflicts (integrate node)

- Resolve only the conflicted hunks, keeping the intent of both tasks. Run the
  check and conclude the merge exactly as the prompt says.
