---
name: spec-git
description: Manage ProductForge's separate Vaults/Specs repository through persistent project branches, blacksmith-committed records, workflow-owned feature worktrees, a draft project-to-main PR from the first outline that is marked ready only on convergence, the _contract policy branch, and synchronization after an owner merge. Use for specifications Git work in Vaults/Specs instead of AgentFabric branch-flow; never for target implementation repositories.
---

# Spec Git

`Vaults/Specs/AGENTS.md` owns repository policy; ProductForge `SPEC.md` sections
4, 6 and 7 own layout, readiness and target boundaries. This skill supplies the
procedure. It does not implement workflows or install GitHub protections.
blacksmith coordinates; registered workflows and assigned writers author specs.

## Model

```text
AgentFabric/Vaults/Specs/                separate Git repository
main                                   owner merges after human approval, merge commit
├─ atlas                               persistent project branch; draft PR → main
│  ├─ wt/atlas/search-c1               workflow-owned feature branch (feature, cycle)
│  └─ wt/atlas/search-c2
├─ beacon                              independent project, also PR → main
└─ _contract                           repository policy; its own PR → main

AgentFabric/Tmp/worktrees/Vaults/Specs/
├─ atlas/                              project integration checkout
└─ wt/atlas/search-c1/                 workflow-owned feature worktree
```

There is no integration stream between a project and `main`. Project IDs match
`^[a-z][a-z0-9]*(-[a-z0-9]+)*$`; `main`, `wt` and `_contract` are reserved.
Never use a branch that is another branch's path prefix. Project branches
persist. A branch already held by another worktree means another orchestrator
owns it: stop and report.

| Writer | Writes and commits |
|---|---|
| blacksmith | owner records: `brief.md`, `directions/D-<n>.md`, answers in `questions/Q-<n>.md`, `decisions/ADR-<n>.md`; the regenerated `STATUS.md` |
| `SpecOutlineWorkflow`, `SpecCycleWorkflow` and children | `spec/**`, feature branches and worktrees, merges of exact verified commits, `cycles/C-<n>.md`, workflow questions, direction status, STATUS |

`levels/`, `steering/` and `changes/` are history; add nothing to them.

Run from the primary AgentFabric root, not a linked monorepo worktree:

```sh
R=$PWD
SPECS="$R/Vaults/Specs"
WORKTREES="$R/Tmp/worktrees/Vaults/Specs"
PY="$R/Runtimes/productforge/.venv/bin/python"
PROJECT=atlas
PW="$WORKTREES/$PROJECT"
```

Resolve these paths from that root; do not introduce a configurable root
override. Every Git invocation starts with `git -C "$SPECS"`. An additional
`-C "$PW"` or `-C "$TW"` selects the absolute linked checkout for commands
that change or inspect its index, HEAD or files. All revision-bearing `log`,
`diff` and `show` commands end revisions with `--`. Run `gh` from `$SPECS`,
always with the explicitly verified `--repo "$REPO"` (`OWNER/REPOSITORY`).

Stop immediately on any failed command or check unless an explicit alternative
is shown; do not continue through a failed guard in a pasted command block.

## 0. Preflight and sync

Read the Specs `AGENTS.md` and the ProductForge behavior contract. Confirm the
project, owner identity, PR state and that no workflow is running on the
project.

```sh
test "$(git -C "$SPECS" rev-parse --show-toplevel)" = "$SPECS"
test "$(git -C "$SPECS" symbolic-ref --short HEAD)" = main
test -z "$(git -C "$SPECS" status --porcelain)"
git -C "$SPECS" worktree list --porcelain
git -C "$SPECS" branch --list "wt/$PROJECT/*"
REMOTE=$(git -C "$SPECS" config --get branch.main.remote || :)
```

Feature branches named by cycle records are expected. Report any other
leftover branch or worktree; do not silently adopt it. A dirty root checkout
stops the cycle.

An empty remote, `.` remote, missing remote URL, or missing remote `main`
means publication is unavailable. Report the missing configuration. Local work
may continue from existing `main` without claiming synchronization; stop
before push/PR until the owner configures it. Never guess `origin`, set an
upstream, create a remote branch or install rulesets.

When the remote exists, verify its URL identifies the intended Specs repo,
set `REPO` from that identity, and run:

```sh
git -C "$SPECS" remote get-url "$REMOTE"
git -C "$SPECS" fetch --prune "$REMOTE"
git -C "$SPECS" show-ref --verify "refs/remotes/$REMOTE/main"
git -C "$SPECS" merge-base --is-ancestor main "$REMOTE/main"
git -C "$SPECS" merge --ff-only "$REMOTE/main"
```

Local `main` must have no unpublished or divergent commits; never merge into it
locally. A bootstrap commit awaits the owner's initial publication.

## 1. Open the project branch and integration checkout

```sh
git -C "$SPECS" show-ref --verify --quiet "refs/heads/$PROJECT" \
  || git -C "$SPECS" branch "$PROJECT" main
test -d "$PW" || git -C "$SPECS" worktree add "$PW" "$PROJECT"
test "$(git -C "$SPECS" -C "$PW" symbolic-ref --short HEAD)" = "$PROJECT"
test -z "$(git -C "$SPECS" -C "$PW" status --porcelain)"
PROJECT_REMOTE=$(git -C "$SPECS" config --get "branch.$PROJECT.remote" || :)
PROJECT_UPSTREAM=$(git -C "$SPECS" config --get "branch.$PROJECT.merge" || :)
```

`$PW` stays open across the project's workflows. Online sync and publication
require `PROJECT_REMOTE=$REMOTE`, `PROJECT_UPSTREAM=refs/heads/$PROJECT` and
the existing remote-tracking ref below. Missing settings permit local work
only; mismatches stop for the owner. The PR head is exactly `<project>`.

```sh
git -C "$SPECS" show-ref --verify "refs/remotes/$REMOTE/$PROJECT"
git -C "$SPECS" -C "$PW" merge --ff-only "$REMOTE/$PROJECT"
```

A divergent upstream stops; never mask it with a merge or rebase. Then
incorporate `main`:

```sh
git -C "$SPECS" -C "$PW" merge --ff-only main \
  || git -C "$SPECS" -C "$PW" merge --no-edit main
```

blacksmith never resolves spec text: on conflict, keep the checkout as is,
list `diff --name-only --diff-filter=U --` and assign the resolution to a
writer pane in that checkout, or ask the owner. Never merge another project
branch. Repeated old conflicts suggest a squash/rebase merge; report them.

## 2. Commit blacksmith records

Only while no workflow is running on the project. Write the owner record, then
validate it, regenerate STATUS and commit explicit paths:

```sh
"$PY" -m productforge.specs check "$PW/$PROJECT"
"$PY" -m productforge.status render --specs "$PW" --project "$PROJECT" \
  --source-commit "$(git -C "$SPECS" -C "$PW" rev-parse HEAD)" \
  --observed-at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --write
git -C "$SPECS" -C "$PW" status --short
git -C "$SPECS" -C "$PW" add -- "$PROJECT/directions/D-4.md" "$PROJECT/STATUS.md"
git -C "$SPECS" -C "$PW" diff --cached --stat
git -C "$SPECS" -C "$PW" commit -m "docs($PROJECT): <subject>" \
  -m "- what changed and why"
test -z "$(git -C "$SPECS" -C "$PW" status --porcelain)"
```

Add the observed PR flags (`--pr-url`, `--pr-state`, `--pr-draft`,
`--pr-approved`) to `render` when a PR exists. Name each record file actually
written. Any other changed path stops the commit: it is not blacksmith's.
Records and STATUS lie outside `spec/`, so they do not change the reviewed
`spec/` digest. Read-only turns write and commit nothing.

## Workflow-owned Git

Workflow Activities create, commit and merge feature branches
`wt/<project>/<fid>-c<n>` and their worktrees at
`Tmp/worktrees/Vaults/Specs/wt/<project>/<fid>-c<n>`. Only the exact passing
`verified_commit` is merged, never a moved tip. blacksmith only reads these
branches and worktrees. Never delete, reset, rebase, commit in or merge a branch or worktree that
a cycle record references, whether or not it was merged, or one belonging to a
running, failed or unknown execution. A dirty checkout or unfinished merge
after a workflow is evidence: report it, do not abort or clean it by hand.

## 3. Push and open or update the draft PR

The draft PR opens at the first Outline. After **every** outline round and
cycle, whatever its outcome, publish the committed project branch; a draft
needs no readiness pass. Require `$PW` clean, the configured upstream and
existing remote branch of step 1, and no running workflow.

```sh
git -C "$SPECS" fetch --prune "$REMOTE"
git -C "$SPECS" merge-base --is-ancestor "$REMOTE/$PROJECT" "$PROJECT"
HEAD_SHA=$(git -C "$SPECS" rev-parse "$PROJECT^{commit}")
git -C "$SPECS" log --oneline "$REMOTE/main..$PROJECT" --
# Empty range: nothing to publish; do not push or open a PR.
git -C "$SPECS" push "$REMOTE" "$PROJECT:refs/heads/$PROJECT"
gh pr list --repo "$REPO" --base main --head "$PROJECT" --state open \
  --json number,url,isDraft,headRefOid
```

Missing remote or upstream: stop before push and report local commits, the
missing setting and that no PR was updated. The owner creates and configures
it; never use `-u`. A rejected push or a diverged remote stops: inspect, never
force or retry blindly. Reconcile an uncertain push from the exact remote tip.

Without an open PR (first outline, or a new change after a merge), create it as
a draft; otherwise the push carries the revision, so only update the body:

```sh
gh pr create --draft --repo "$REPO" --base main --head "$PROJECT" \
  --title "spec(<project>): <behavior change>" --body-file <absolute-body-file>
gh pr edit --repo "$REPO" <number> --body-file <absolute-body-file>
```

The body file (real newlines) states the problem and resulting behavior, REQ
scope, `Specs@<sha>`, the latest outline round or cycle outcome, gate state,
checks run and omitted, and: "Draft until converged. Human account approval is
required. Merge with Create a merge commit; never squash or rebase."
Reconcile uncertain creation with `gh pr list` before retrying.

Once the draft PR is observed at the pushed head (created or updated), send its
link notice:

```sh
"$PY" -m productforge.notify event --project "$PROJECT" --node pr \
  --status draft --notice-id "pf-$PROJECT:pr:$PR_NUMBER:draft:$HEAD_SHA" \
  --link "$PR_URL"
```

### PR-link notices

`productforge.notify event` records and delivers one main-channel notice
through the outbox; run it from `$R`. Set `PR_NUMBER` and `PR_URL` from the
observed PR, never from a guess. Exit 0 is delivered or muted, 1 not delivered
or unconfigured, 3 unknown. A nonzero exit is the one exception to the stop
rule: report it and continue. A retry reuses the same `--notice-id`; never
blindly repeat an unknown delivery or resend under a new ID. A notice failure
does not change PR state, and its receipt is no decision.

## 4. Draft and ready state

**Mark ready only on convergence.** Require all of:

- derived mode READY (`productforge-mode`), with no newer queued `adjust`;
- the latest `cycles/C-<n>.md` has `decision: converged`, `gate.ready` true
  with no failures and integrated verdict `pass`;
- that integrated digest equals the current `spec/` digest below;
- `$PW` clean, and local, remote and PR head all the same commit.

Update the PR body with the converged evidence first (step 3).

```sh
"$PY" -m productforge.specs digest "$PW/$PROJECT"
git -C "$SPECS" fetch --prune "$REMOTE"
test "$(git -C "$SPECS" rev-parse "$REMOTE/$PROJECT")" = "$(git -C "$SPECS" rev-parse "$PROJECT")"
gh pr view --repo "$REPO" <number> --json url,isDraft,headRefOid
gh pr ready --repo "$REPO" <number>
gh pr view --repo "$REPO" <number> --json url,isDraft,headRefOid
```

Once the PR is observed ready (`isDraft` false), send the link notice (step 3
rules):

```sh
"$PY" -m productforge.notify event --project "$PROJECT" --node pr \
  --status ready --notice-id "pf-$PROJECT:pr:$PR_NUMBER:ready:$HEAD_SHA" \
  --link "$PR_URL"
```

`HEAD_SHA` is the observed PR head. The gate conditions are ProductForge
`SPEC.md` section 6; the workflow evaluates them, and blacksmith never
substitutes its own review or overrides a failure.

**Return to draft** before starting any new Outline round or cycle on a
project whose PR is ready, so unconverged revisions are never up for approval:

```sh
gh pr ready --repo "$REPO" <number> --undo
```

Confirm the observed `isDraft` after either command; an uncertain result is
re-read before retrying. A ready PR waits (PENDING) with no model calls.
Outline approval is a direction record, never a GitHub approval. Only the
owner's human account approves and merges; ruleset, CODEOWNERS and stale
approval dismissal are owner-controlled, not claimed installed by this skill.

## 5. After the owner merges: sync main and fast-forward the project

Run only after observing the intended PR is merged with a merge commit and
current human approval. Verify the merged PR and exact approved head using
`gh pr view --repo "$REPO" <number> --json state,headRefOid,mergeCommit,reviews`;
never treat a bot verdict or mere closure as human approval. Report unknown
or unverifiable approval instead of assuming it. Fetch, require clean main
and project checkouts, and prove no unmerged local work will be moved:

```sh
git -C "$SPECS" fetch --prune "$REMOTE"
# Set from the verified PR response, never from an untrusted worker's claim:
APPROVED_HEAD=<exact-approved-head-sha>
MERGE_SHA=<observed-pr-merge-commit-sha>
test "$(git -C "$SPECS" rev-list --parents -n 1 "$MERGE_SHA" -- \
  | awk '{print NF}')" -eq 3
git -C "$SPECS" merge-base --is-ancestor "$APPROVED_HEAD" "$MERGE_SHA"
git -C "$SPECS" merge-base --is-ancestor "$MERGE_SHA" "$REMOTE/main"
test "$(git -C "$SPECS" symbolic-ref --short HEAD)" = main
test -z "$(git -C "$SPECS" status --porcelain)"
test -z "$(git -C "$SPECS" -C "$PW" status --porcelain)"
git -C "$SPECS" merge-base --is-ancestor main "$REMOTE/main"
git -C "$SPECS" merge-base --is-ancestor "$PROJECT" "$REMOTE/main"
git -C "$SPECS" merge --ff-only "$REMOTE/main"
git -C "$SPECS" -C "$PW" merge --ff-only main
```

After those checks pass for a project PR, send the merge notice (step 3 rules):

```sh
"$PY" -m productforge.notify event --project "$PROJECT" --node pr \
  --status merged --notice-id "pf-$PROJECT:pr:$PR_NUMBER:merged" --link "$PR_URL"
```

If the project checkout was removed, reopen it at the same canonical path only
after confirming it is not held elsewhere. A project with unmerged commits is
reported, never reset or merged into main. A merge commit has two parents
(report squash/rebase merges). Do not push a sync-only project branch or open
an empty PR; the next change publishes it. Merge alone never authorizes BUILD,
which needs the owner's explicit request at an exact approved `Specs@<sha>`.
Implemented status goes through a separate Specs PR. A defect found during
BUILD opens a blocking question and needs a new human approval.

## `_contract`: repository policy

Repository policy (`AGENTS.md` and other repository-level files) changes only
on the persistent branch `_contract`, integrated and published like a project
branch with its own PR to `main`, under an explicitly authorized maintenance
change. Run steps 0–1 with `PROJECT=_contract`. It has no spec workflows,
draft stage, spec readiness gate or PR-link notices.

A writer edits in `$PW`, or in task worktrees with disjoint files:

```sh
T="wt/_contract/<slug>"
TW="$WORKTREES/$T"
git -C "$SPECS" worktree add -b "$T" "$TW" _contract
```

Workers run as fresh interactive `hc` panes with registered roles, deterministic
names and reconciliation before relaunch; they stay in their worktree, make no
branch, merge, push, remote or PR changes, spawn no agents, and commit only
assigned files with `git add -- <explicit paths>` and a conventional subject
plus body. Check each task is clean and in scope, then integrate:

```sh
test -z "$(git -C "$SPECS" -C "$TW" status --porcelain)"
git -C "$SPECS" diff --name-only "_contract...$T" --
git -C "$SPECS" -C "$PW" merge --no-ff --no-edit "$T"
git -C "$SPECS" -C "$PW" diff --check main --
```

Run the agreed checks, then apply step 3's guards and push, and open (without
`--draft`) or update the `_contract` PR to `main`. Only the owner merges; then
run step 5.

## 6. Cleanup and handoff

Remove only clean worktrees and integrated task branches that you created by
hand (`_contract` tasks), never workflow-owned ones:

```sh
git -C "$SPECS" merge-base --is-ancestor "$T" _contract
test -z "$(git -C "$SPECS" -C "$TW" status --porcelain)"
git -C "$SPECS" worktree remove "$TW"
git -C "$SPECS" -C "$PW" branch -d "$T"
```

A project integration checkout may be removed only when clean, with no running
or unknown workflow; keep its branch. Unmerged work, live workers and unknown
effects stay available. Do not prune other runs' worktrees or recursively
delete the shared worktree directory. Report project, commit, digest, PR state
or missing configuration, checks, kept branches/worktrees and actual effects.
Never claim approval or readiness from STATUS alone.

## Never

- Force push, `reset --hard`, rebase published history, `push -u`, change
  remotes/upstreams, create/delete remote branches, or push main, task or
  feature branches.
- Approve as the machine account, impersonate a human, merge a PR, mark a PR
  ready without convergence, or bypass the gate, stale approval rules or
  reviewer independence.
- Merge projects into one another, apply monorepo streams to Specs, use this
  procedure in target source repositories, or commit Specs into AgentFabric.
- Use `git add -A`, `git add .`, `git add -u`, `git commit -a` or whole-tree or
  project pathspecs; stage explicit files.
- Use `branch -D`, `worktree remove --force`, discard owner changes, touch
  another run's worktree, or delete a branch referenced by a cycle record.
