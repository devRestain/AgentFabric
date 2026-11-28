---
name: branch-flow
description: Orchestrate AgentFabric Git work end to end — persistent per-unit work branches (Operations/<OperationName>, Sites/<operation_id>, …), parallel subagent task worktrees under Tmp/worktrees/, merges into the local dev branch with the work branch fast-forwarded, the automatic push of dev to its per-machine upstream and dev→main PR before the final answer, cleanup, and the dev/work-branch sync after the owner merges a PR. Use when planning, delegating, merging, pushing, cleaning or syncing branches and worktrees in this monorepo.
---

# Branch Flow

The root `AGENTS.md` owns Git policy; this is its procedure for the
orchestrating agent (any harness). Every cycle that changes `dev` ends with
step 6 before the final answer: under the owner's standing authorization in the
root `AGENTS.md`, push `dev` to its configured upstream and open or update the
PR from that upstream to `main`, then answer with the PR URL. Those are the
only remote effects; configuring `dev`'s upstream, merging the PR, updating
local `main` and remote settings stay with the owner.

## Model

```text
main                                      ← owner merges the PR (merge commit)
└─ dev                                    local on every machine; upstream = this
   │                                        machine's remote branch, set by the owner
   ├─ Operations/KnowledgeOS              work branch: persistent, local
   │  ├─ wt/Operations/KnowledgeOS/feature-1   task branch: one subagent, ephemeral
   │  └─ wt/Operations/KnowledgeOS/feature-2
   └─ Sites/knowledgeos                   opened after Operations/KnowledgeOS is in dev
      └─ wt/Sites/knowledgeos/feature-1-wiki
```

| Unit | Work branch | May change |
|---|---|---|
| Operation | `Operations/<OperationName>` | `Operations/<OperationName>/` |
| Operation site | `Sites/<operation_id>` (lowercase id, as on disk) | `Sites/<operation_id>/` |
| Shared Sites | `Sites/_shared` | `Sites/` outside Operation dirs, plus full-build output |
| Core, OperationKit, Host | `Core`, `OperationKit`, `Host` | that directory |
| Root files | `_root` | root files, `.github/`, `.agents/`, `.pi/` |

- Task branch: `wt/<work branch>/<task>` (kebab-case task). Git stores refs as
  paths, so `Operations/KnowledgeOS` and `Operations/KnowledgeOS/feature-1`
  cannot coexist ("cannot lock ref … exists"). Hence the `wt/` prefix, and no
  work branch may be a path prefix of another (no `Sites` beside
  `Sites/knowledgeos`; use `Sites/_shared`).
- Worktree path is `Tmp/worktrees/<branch>` exactly; `wt/` keeps task
  worktrees from nesting inside an integration checkout.
- A branch can be checked out in one worktree only. "already used by worktree"
  on a work branch means another orchestrator holds that unit: stop.
- Units merge into `dev` in dependency order: `Core` → `OperationKit` → `Host`
  → `Operations/*` → `Sites/_shared` → `Sites/<id>`; `_root` anywhere. A unit
  opens only after the units it depends on are in `dev`; independent units may
  run in parallel. A Core release change is followed by `seed.py pin` in each
  Operation's own work branch (`core-release` skill).
- Every Operation change that alters its exported sources or wiki inputs is
  followed by its `Sites/<id>` unit, even with no wiki task, so the published
  output regenerates; run Sites units with the `operation-wiki` skill.
- Seeding a new Operation (`seed.py new`, `operation-seed` skill) is the one
  cross-unit change: it runs on `Operations/<OperationName>` and also writes
  `Sites/<id>/`, `Sites/sites.json` and the output of the first full
  `make -C Sites build` (hub included), committed together.

Run git commands from the checkout that has `dev` checked out (the "dev
checkout"; see `git worktree list`) unless a `-C` path is given. Work branch
names are also paths (`Sites/knowledgeos`), so end revisions with `--` in
`log`, `diff` and `show` (`git log "$W" --`).

## 0. Preflight and sync (dev checkout)

Run at the start of every cycle, and alone when the owner reports a merged PR.

```sh
test -z "$(git status --porcelain)"           # else see below
test "$(git symbolic-ref --short HEAD)" = dev
REMOTE=$(git config branch.dev.remote)        # per machine, set by the owner
UPSTREAM=$(git config branch.dev.merge); UPSTREAM=${UPSTREAM#refs/heads/}
# Either empty: stop and ask the owner to run
#   git branch --set-upstream-to=<remote>/<branch> dev
git fetch --prune "$REMOTE"
git merge --ff-only "$REMOTE/$UPSTREAM"       # fails only if diverged: stop
git merge --ff-only "$REMOTE/main" || git merge --no-edit "$REMOTE/main"
# Fast-forward every work branch already merged into dev; report the rest.
for b in $(git for-each-ref --format='%(refname:short)' refs/heads/ \
           | grep -vx -e dev -e main -e 'wt/.*'); do
  if git merge-base --is-ancestor "refs/heads/$b" dev; then
    git fetch -q . "dev:refs/heads/$b" || echo "held by a worktree: $b"
  else
    echo "unmerged: $b"
  fi
done
git branch --list 'wt/*'                      # leftover task branches: report
```

Resolve any conflict from the `main` merge here (step 4 rules). Repeated
conflicts on already-merged work mean a PR was squash- or rebase-merged; report
it to the owner. A work branch with unmerged commits, one checked out in
another worktree, and a leftover `wt/` branch are reported, never moved or
deleted. A standalone sync ends with step 6: it pushes the merge commit when
the upstream is behind, and opens no PR because `dev` equals `main`.

A dirty dev checkout belongs to the owner: stop. Only if the changes are this
session's own uncommitted edits, hand them off: open their units (step 2),
copy the files into each integration worktree and commit there, then
`git stash push --include-untracked -m "branch-flow handoff" -- <paths>` in
the dev checkout. After step 5, `git diff --quiet 'stash@{0}' dev -- <tracked
paths>` and `git diff --quiet 'stash@{0}^3' dev -- <new paths>` must pass
before `git stash drop`.

## 1. Plan

Map the request to units and tasks. Give each task disjoint files. Keep files
every task would touch (`PROJECT_STATE.md`, `Sites/<id>/site.json`, navigation,
registries) for the orchestrator after integration. Wiki tasks own distinct
`_source/*.md` pages.

## 2. Open the work branch

```sh
W=Operations/KnowledgeOS
git show-ref --verify --quiet "refs/heads/$W" || git branch "$W" dev
git worktree add "Tmp/worktrees/$W" "$W"
git -C "Tmp/worktrees/$W" merge --ff-only dev \
  || git -C "Tmp/worktrees/$W" merge --no-edit dev
```

After a completed cycle `$W` is an ancestor of `dev`, so the sync is a
fast-forward.

## 3. Fan out task worktrees

```sh
T="wt/$W/feature-1"
git worktree add -b "$T" "Tmp/worktrees/$T" "$W"
```

Start one worker per task worktree in a single batch, each with its cwd pinned
to its absolute task worktree. Under herdr-core:

```sh
hc run --bg --name <task> --cwd "<abs task worktree>" <template-or-agent-cli> "<task prompt>"
# … repeat for each task worktree, then:
hc wait --children all                        # never sleep/poll
```

A harness's own subagent tool is acceptable only when the child works and
commits inside that worktree on `$T` (never a mode that applies patches back
to the parent checkout). Each task prompt states:

- the absolute worktree path; every read, edit, and bash `cwd` stays inside it;
- the allowed paths (unit scope minus orchestrator-owned files);
- no branch, merge, rebase, push, or worktree commands; no build or test
  suites; no further agents unless assigned; ports, temporary output, and State
  private to the worktree;
- finish by committing its own edits with the commit convention of step 4
  (explicit paths; never `git add -A`, `git add .`, `git add -u`, or
  `git commit -a`), leaving a clean tree.

## 4. Integrate tasks into the work branch

For each finished task:

```sh
WT="Tmp/worktrees/$W"
test -z "$(git -C "Tmp/worktrees/$T" status --porcelain)"
git diff --name-only "$W...$T"        # every path inside the unit's scope
git -C "$WT" merge --no-ff --no-edit "$T"
```

On conflict, resolve in `$WT`: list `git -C "$WT" diff --name-only
--diff-filter=U`; merge authored files so both intents survive; never
hand-merge generated files (Sites output, manifests): take either side and
regenerate. Then `git -C "$WT" add -- <resolved paths>` and
`git -C "$WT" commit --no-edit`. A wrong task result goes back to its task or
gets a follow-up commit in `$WT`; never merge it broken.

After all tasks: apply orchestrator-owned edits, run the unit checks once in
`$WT` (`make -C Operations/<Name> test`; for `Sites/<id>` the
`operation-wiki` skill), and commit using the commit convention (also used by
workers in step 3, with `$WT` set to the absolute path of the worktree holding
the change):

```sh
git -C "$WT" status --short                    # review every changed path
git -C "$WT" add -- <path> [<path> …]          # each authored/generated path explicitly
git -C "$WT" diff --cached --stat              # staged set = intended set
git -C "$WT" commit -m "<type>(<scope>): <subject>" -m "- what changed and why"
```

- Scripts (generators, `release.py`, `seed.py`, `build_sites.py`) write files,
  so stage their output explicitly by path, the same as authored files.
- Never `git add -A`, `git add .`, `git add -u`, `git commit -a`, or any
  pathspec that covers the whole tree or the whole unit indiscriminately.

## 5. Merge the work branch into dev (dev checkout)

```sh
git merge --no-ff --no-edit "$W"
git -C "Tmp/worktrees/$W" merge --ff-only dev  # the work branch now equals dev
```

Work branches never carry commits that `dev` lacks; units merged earlier in
the cycle lag behind later merges until the next step 0 fast-forwards them.
Then open the next unit from the updated `dev` (step 2). `dev` may fail
`make check` between units (for example Operation sources ahead of their
Sites output); it stays local until step 6.

## 6. Verify, push, PR — always, before the final answer (dev checkout)

Run this step unasked at the end of every cycle. A failing check is fixed and
rerun; if it cannot be fixed, do not push and say so in the final answer.

```sh
make -s check      # rerun an Operation suite here only if a Core/OperationKit
                   # unit merged in this cycle affects it
git push "$REMOTE" "dev:$UPSTREAM"            # never -u, never --force
gh pr list --base main --head "$UPSTREAM" --state open --json number,url
```

A rejected push means the upstream moved: stop and report. When `dev` has no
commits beyond `$REMOTE/main` (a standalone sync), stop after the push. An
open PR from `$UPSTREAM` already carries the push; refresh its body with
`gh pr edit` if needed. Otherwise:

```sh
gh pr create --base main --head "$UPSTREAM" --title "<cycle summary>" --body-file - <<'EOF'
…
EOF
```

The body lists the merged work branches
(`git log --first-parent --format='- %s' "$REMOTE/main..dev" --`), the checks
run with results, and: "Merge with *Create a merge commit*; squash or rebase
merges detach `dev` from `main`." Clean up (step 7), then give the final
answer, leading with the PR URL or the reason none was made.

## 7. Clean up (dev checkout)

Remove only what this run created:

```sh
git worktree remove "Tmp/worktrees/$T"        # per task; refuses if dirty
git branch -d "$T"                            # refuses if not merged into dev
git worktree remove "Tmp/worktrees/$W"        # the work branch itself stays
git worktree prune
find Tmp/worktrees -mindepth 1 -type d -empty -delete
```

Work branches stay local and unpushed. The `--no-ff` merge subjects
(`Merge branch 'Operations/KnowledgeOS' into dev`) record the structure in
history, also on `main`.

## Never

`--force`, `reset --hard`, rebasing published history, `push -u` or any other
upstream change, `branch -D`, `worktree remove --force`, merging the PR,
updating local `main`, or touching worktrees and branches this run did not
create (fast-forwarding merged work branches in step 0 excepted). Stop and
report on a dirty dev checkout, missing or diverged upstream, rejected push,
or a unit held by another worktree.
