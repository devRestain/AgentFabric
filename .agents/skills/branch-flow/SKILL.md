---
name: branch-flow
description: Orchestrate AgentFabric Git work end to end — integration streams (dev/structure for Core, OperationKit, Host, Sites/_shared and root files; dev/<operation_id> per Operation), persistent per-unit work branches (Operations/<OperationName>, Sites/<operation_id>, …), parallel subagent task worktrees under Tmp/worktrees/, merges into the unit's local stream branch with the work branch fast-forwarded, the automatic push of that stream to its per-machine upstream and stream→main PR before the final answer, cleanup, and the stream/work-branch sync after the owner merges a PR. Use when planning, delegating, merging, pushing, cleaning or syncing branches and worktrees in this monorepo.
---

# Branch Flow

The root `AGENTS.md` owns Git policy; this is its procedure for the
orchestrating agent (any harness). Every cycle that changes a stream ends with
step 6 for that stream before the final answer: under the owner's standing
authorization in the root `AGENTS.md`, push the stream to its configured
upstream and open or update the PR from that upstream to `main`, then answer
with the PR URL. Those are the only remote effects; configuring a stream's
upstream, creating remote branches, merging the PR, updating local `main` and
remote settings stay with the owner.

## Model

```text
main                                   ← owner merges each stream's PR (merge commit)
├─ dev/structure                       stream: local on every machine; upstream =
│  ├─ Core                               this machine's remote branch, set by the owner
│  │  └─ wt/Core/feature-1             task branch: one subagent, ephemeral
│  ├─ OperationKit · Host · Sites/_shared · _root
├─ dev/knowledgeos                     stream of Operation knowledgeos
│  ├─ Operations/KnowledgeOS           work branch: persistent, local
│  │  └─ wt/Operations/KnowledgeOS/feature-1
│  └─ Sites/knowledgeos                opened after Operations/KnowledgeOS is in the stream
├─ dev/hermestrace                     Operations/HermesTrace · Sites/hermestrace
└─ dev/productforge                    Operations/ProductForge · Sites/productforge (after seeding)
```

| Stream | Unit | Work branch | May change |
|---|---|---|---|
| `dev/structure` | Core, OperationKit, Host | `Core`, `OperationKit`, `Host` | that directory |
| `dev/structure` | Shared Sites | `Sites/_shared` | `Sites/` outside Operation dirs, plus full-build output |
| `dev/structure` | Root files | `_root` | root files, `.github/`, `.agents/`, `.pi/` |
| `dev/<operation_id>` | Operation | `Operations/<OperationName>` | `Operations/<OperationName>/` |
| `dev/<operation_id>` | Operation site | `Sites/<operation_id>` (lowercase id, as on disk) | `Sites/<operation_id>/` |

- Streams start from `main` and sync only with `main`; never merge one stream
  into another. A unit merges only into its own stream. A change that needs
  another stream's change waits until that stream's PR is merged into `main`
  and step 0 has synced its own stream.
- Lockstep exception: a `dev/structure` change whose consumers must change in
  the same `main` merge (a Core release with every Operation's pin
  re-adoption, `core-release`; a breaking OperationKit interface,
  `operationkit-change`) carries those `Operations/<OperationName>` and
  `Sites/<operation_id>` units in `dev/structure`. Start it only when every
  affected Operation stream equals `main` and its work branches are ancestors of
  `main`; otherwise stop and report. Those Operation streams resume after the
  owner merges the structure PR (step 0).
- Seeding a new Operation (`seed.py new`, `operation-seed` skill) runs on its
  own stream `dev/<operation_id>`, created from `main` with
  `git branch dev/<operation_id> main` unless it exists. It is the one
  cross-unit change: the `Operations/<OperationName>` work branch also writes
  `Sites/<id>/`, `Sites/sites.json` and the output of the first full
  `make -C Sites build` (hub included), committed together.
- Task branch: `wt/<work branch>/<task>` (kebab-case task). Git stores refs as
  paths, so `Operations/KnowledgeOS` and `Operations/KnowledgeOS/feature-1`
  cannot coexist ("cannot lock ref … exists"). Hence the `wt/` prefix and the
  `dev/<stream>` names, and no branch may be a path prefix of another (no
  `dev` beside `dev/structure`; no `Sites` beside `Sites/knowledgeos`).
- Worktree path is `Tmp/worktrees/<branch>` exactly, stream checkouts
  included (`Tmp/worktrees/dev/structure`); `wt/` keeps task worktrees from
  nesting inside an integration checkout.
- A branch can be checked out in one worktree only. "already used by worktree"
  on a work branch means another orchestrator holds that unit: stop.
- Within a stream, units merge in dependency order: `Core` → `OperationKit` →
  `Host` → `Sites/_shared` (`_root` anywhere) in `dev/structure`;
  `Operations/<OperationName>` → `Sites/<operation_id>` in an Operation stream.
- Every Operation change that alters its exported sources or wiki inputs is
  followed by its `Sites/<id>` unit in the same stream, even with no wiki task,
  so the published output regenerates; run Sites units with the
  `operation-wiki` skill.

Run every command from the repository root checkout (`R`, the first entry of
`git worktree list`) and address the stream checkout `SC` with `-C`. Branch
names are also paths (`Sites/knowledgeos`), so end revisions with `--` in
`log`, `diff` and `show` (`git log "$W" --`).

## 0. Preflight and sync (stream checkout)

Run at the start of every cycle for each stream the cycle changes, and alone
for a stream when the owner reports its merged PR.

```sh
R=$(git rev-parse --show-toplevel)
D=dev/knowledgeos                              # the stream
SC=$(git worktree list --porcelain | awk -v b="branch refs/heads/$D" \
     '/^worktree /{p=substr($0, 10)} $0 == b {print p}')
if [ -z "$SC" ]; then SC="$R/Tmp/worktrees/$D"; git worktree add "$SC" "$D"; fi
test -z "$(git -C "$SC" status --porcelain)"   # else see below
REMOTE=$(git config "branch.$D.remote")        # per machine, set by the owner
UPSTREAM=$(git config "branch.$D.merge"); UPSTREAM=${UPSTREAM#refs/heads/}
# Either empty: stop and ask the owner to create the remote branch and run
#   git branch --set-upstream-to=<remote>/<branch> "$D"
git fetch --prune "$REMOTE"
git -C "$SC" merge --ff-only "$REMOTE/$UPSTREAM"     # fails only if diverged: stop
git -C "$SC" merge --ff-only "$REMOTE/main" || git -C "$SC" merge --no-edit "$REMOTE/main"
# Fast-forward this stream's work branches already merged into it; report the rest.
UNITS="Operations/KnowledgeOS Sites/knowledgeos"   # dev/structure: Core OperationKit Host Sites/_shared _root
for b in $UNITS; do
  git show-ref --verify --quiet "refs/heads/$b" || continue
  if git merge-base --is-ancestor "refs/heads/$b" "$D"; then
    git fetch -q . "$D:refs/heads/$b" || echo "held by a worktree: $b"
  else
    echo "unmerged: $b"
  fi
done
git branch --list "wt/*"                       # leftover task branches: report
```

Resolve any conflict from the `main` merge here (step 4 rules). Repeated
conflicts on already-merged work mean a PR was squash- or rebase-merged; report
it to the owner. A work branch with unmerged commits, one checked out in
another worktree, and a leftover `wt/` branch are reported, never moved or
deleted. A standalone sync ends with step 6: it pushes the merge commit when
the upstream is behind, and opens no PR because the stream equals `main`.

A dirty stream checkout belongs to the owner: stop. Only if the changes are
this session's own uncommitted edits, hand them off: open their units (step 2),
copy the files into each integration worktree and commit there, then
`git -C "$SC" stash push --include-untracked -m "branch-flow handoff" -- <paths>`.
After step 5, `git -C "$SC" diff --quiet 'stash@{0}' "$D" -- <tracked paths>`
and `git -C "$SC" diff --quiet 'stash@{0}^3' "$D" -- <new paths>` must pass
before `git -C "$SC" stash drop`.

## 1. Plan

Map the request to streams, units and tasks. Give each task disjoint files.
Keep files every task would touch (`PROJECT_STATE.md`, `Sites/<id>/site.json`,
navigation, registries) for the orchestrator after integration. Wiki tasks own
distinct `_source/*.md` pages.

## 2. Open the work branch

```sh
W=Operations/KnowledgeOS
git show-ref --verify --quiet "refs/heads/$W" || git branch "$W" "$D"
git worktree add "$R/Tmp/worktrees/$W" "$W"
git -C "$R/Tmp/worktrees/$W" merge --ff-only "$D" \
  || git -C "$R/Tmp/worktrees/$W" merge --no-edit "$D"
```

After a completed cycle `$W` is an ancestor of its stream, so the sync is a
fast-forward.

## 3. Fan out task worktrees

```sh
T="wt/$W/feature-1"
git worktree add -b "$T" "$R/Tmp/worktrees/$T" "$W"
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
WT="$R/Tmp/worktrees/$W"
test -z "$(git -C "$R/Tmp/worktrees/$T" status --porcelain)"
git diff --name-only "$W...$T" --     # every path inside the unit's scope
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

## 5. Merge the work branch into its stream (stream checkout)

```sh
git -C "$SC" merge --no-ff --no-edit "$W"
git -C "$R/Tmp/worktrees/$W" merge --ff-only "$D"  # the work branch now equals the stream
```

Work branches never carry commits that their stream lacks; units merged
earlier in the cycle lag behind later merges until the next step 0
fast-forwards them. Then open the next unit from the updated stream (step 2).
A stream may fail `make check` between units (for example Operation sources
ahead of their Sites output); it stays local until step 6.

## 6. Verify, push, PR — always, before the final answer (stream checkout)

Run this step unasked at the end of every cycle, once per changed stream. A
failing check is fixed and rerun; if it cannot be fixed, do not push and say
so in the final answer.

```sh
make -s -C "$SC" check   # rerun an Operation suite here only if a Core/OperationKit
                         # unit merged in this cycle affects it
git push "$REMOTE" "$D:$UPSTREAM"            # never -u, never --force
gh pr list --base main --head "$UPSTREAM" --state open --json number,url
```

A missing upstream stops before the push: report the stream as merged locally
and ask the owner to create its remote branch and set the upstream. A rejected
push means the upstream moved: stop and report. When the stream has no commits
beyond `$REMOTE/main` (a standalone sync), stop after the push. An open PR
from `$UPSTREAM` already carries the push; refresh its body with `gh pr edit`
if needed. Otherwise:

```sh
gh pr create --base main --head "$UPSTREAM" --title "<cycle summary>" --body-file - <<'EOF'
…
EOF
```

The body names the stream, lists the merged work branches
(`git log --first-parent --format='- %s' "$REMOTE/main..$D" --`), the checks
run with results, and: "Merge with *Create a merge commit*; squash or rebase
merges detach the stream from `main`." Clean up (step 7), then give the final
answer, leading with each PR URL or the reason none was made.

## 7. Clean up

Remove only what this run created:

```sh
git worktree remove "$R/Tmp/worktrees/$T"     # per task; refuses if dirty
git branch -d "$T"                            # refuses if not merged
git worktree remove "$R/Tmp/worktrees/$W"     # the work branch itself stays
git worktree remove "$SC"                     # only a stream checkout this run added
git worktree prune
find "$R/Tmp/worktrees" -mindepth 1 -type d -empty -delete
```

Work branches and streams stay local; only step 6 pushes a stream. The
`--no-ff` merge subjects (`Merge branch 'Operations/KnowledgeOS' into
dev/knowledgeos`) record the structure in history, also on `main`.

## Never

`--force`, `reset --hard`, rebasing published history, `push -u` or any other
upstream change, creating or deleting remote branches, `branch -D`,
`worktree remove --force`, merging one stream into another, merging the PR,
updating local `main`, or touching worktrees and branches this run did not
create (fast-forwarding merged work branches in step 0 excepted). Stop and
report on a dirty stream checkout, missing or diverged upstream, rejected
push, or a unit held by another worktree.
