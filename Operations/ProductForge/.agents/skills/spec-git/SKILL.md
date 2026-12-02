---
name: spec-git
description: Manage ProductForge's separate Vaults/Specs repository through persistent project branches, isolated task worktrees, spec readiness and exact-digest macro review, direct project-to-main PRs, and synchronization after an owner merge. Use for specifications Git work in Vaults/Specs instead of AgentFabric branch-flow; never for target implementation repositories.
---

# Spec Git

`Vaults/Specs/AGENTS.md` owns repository policy; ProductForge `SPEC.md` sections
4, 6 and 7 own layout, readiness and target boundaries. This skill supplies the
procedure. It does not implement the planned ProductForge graphs or install
GitHub protections. The Manager coordinates; assigned writers author specs.

## Model

```text
AgentFabric/Vaults/Specs/                separate Git repository
main                                   owner merges after human approval, merge commit
├─ atlas                               persistent project work branch; PR → main
│  ├─ wt/atlas/requirements            ephemeral task branch, one writer per file
│  └─ wt/atlas/acceptance
└─ beacon                              independent project, also PR → main

AgentFabric/Tmp/worktrees/Vaults/Specs/
├─ atlas/                              project integration checkout
└─ wt/atlas/requirements/               isolated task checkout
```

Repository policy (`AGENTS.md` and other repository-level files) changes only on
the persistent branch `_contract` (never a valid project ID), integrated and
published like a project branch with its own PR to `main`.

There is no integration stream between a project and `main`. Project IDs match
`^[a-z][a-z0-9]*(-[a-z0-9]+)*$`; reserve `main` and `wt` for Git. Task slugs
are kebab-case. Never use a branch that is another branch's path prefix.
Project branches persist; task branches are removed after integration. A
branch already held by another worktree means another orchestrator owns it:
stop and report, rather than reusing that checkout.

Run from the primary AgentFabric root, not a linked monorepo worktree:

```sh
R=$PWD
SPECS="$R/Vaults/Specs"
WORKTREES="$R/Tmp/worktrees/Vaults/Specs"
PROJECT=atlas
PW="$WORKTREES/$PROJECT"
```

Resolve these paths from that root; do not introduce a configurable root
override. Every Git invocation starts with `git -C "$SPECS"`. An additional
`-C "$PW"` or `-C "$TW"` selects the absolute linked checkout for commands
that change or inspect its index, HEAD or files. All revision-bearing `log`,
`diff` and `show` commands end revisions with `--`. Run `gh` from `$SPECS`,
always with the explicitly verified `--repo "$REPO"` (`OWNER/REPOSITORY`).

## 0. Preflight and sync

Read the Specs `AGENTS.md` and ProductForge behavior contract. Confirm the
project and task scope, owner identity and existing project PR state. Record
which worktrees this run creates; only those are eligible for cleanup.

```sh
test "$(git -C "$SPECS" rev-parse --show-toplevel)" = "$SPECS"
test "$(git -C "$SPECS" symbolic-ref --short HEAD)" = main
test -z "$(git -C "$SPECS" status --porcelain)"
git -C "$SPECS" worktree list --porcelain
git -C "$SPECS" branch --list "wt/$PROJECT/*"
REMOTE=$(git -C "$SPECS" config --get branch.main.remote || :)
```

An empty remote, `.` remote, missing remote URL, or missing remote `main`
means publication is unavailable. Report the missing configuration. Local
drafting may continue from existing `main` without claiming synchronization;
stop before push/PR until the owner configures it. Never guess `origin`, set
an upstream, create a remote branch or install rulesets. Do not silently adopt
leftover task branches/worktrees. A dirty root checkout stops the cycle.

When the remote exists, verify its URL identifies the intended Specs repo,
set `REPO` from that identity, and run:

```sh
git -C "$SPECS" remote get-url "$REMOTE"
git -C "$SPECS" fetch --prune "$REMOTE"
git -C "$SPECS" show-ref --verify "refs/remotes/$REMOTE/main"
git -C "$SPECS" merge-base --is-ancestor main "$REMOTE/main"
git -C "$SPECS" merge --ff-only "$REMOTE/main"
```

Every check must succeed before continuing online. Local `main` must have no
unpublished or divergent commits; never merge into it locally. A bootstrap
commit awaits the owner's initial publication. Fetching only observes remote
state; the only remote writes in this procedure are the project push and PR
creation/update in step 5.

Stop immediately on any failed command/check unless an explicit alternative
is shown; do not continue through a failed guard in a pasted command block.

## 1. Plan and open the project branch

Partition specification work by requirement group, with disjoint files and
one writer per file. Reserve shared question/ADR number allocation and the
derived `STATUS.md` for a designated writer after task integration; the
Manager does not write these. Root governance files are outside project task
scope and require their own explicitly authorized maintenance change.

```sh
git -C "$SPECS" show-ref --verify --quiet "refs/heads/$PROJECT" \
  || git -C "$SPECS" branch "$PROJECT" main
git -C "$SPECS" worktree add "$PW" "$PROJECT"
test -z "$(git -C "$SPECS" -C "$PW" status --porcelain)"
PROJECT_REMOTE=$(git -C "$SPECS" config --get "branch.$PROJECT.remote" || :)
PROJECT_UPSTREAM=$(git -C "$SPECS" config --get "branch.$PROJECT.merge" || :)
```

Before online project sync/publication, require `PROJECT_REMOTE=$REMOTE`,
`PROJECT_UPSTREAM=refs/heads/$PROJECT`, and the existing remote-tracking ref
below. Missing settings permit local work only; mismatches stop for the
owner. The project PR head must be exactly `<project>`, not a machine alias.

```sh
git -C "$SPECS" show-ref --verify "refs/remotes/$REMOTE/$PROJECT"
git -C "$SPECS" -C "$PW" merge --ff-only "$REMOTE/$PROJECT"
```

A divergent upstream stops; never mask that failure with a merge or rebase.
After the configured-upstream sync (or in an explicitly reported local-only
cycle), incorporate `main`:

```sh
git -C "$SPECS" -C "$PW" merge --ff-only main \
  || git -C "$SPECS" -C "$PW" merge --no-edit main
```

Resolve conflicts under step 3. Never merge another project branch. If main
already contains this project's previous work, this should fast-forward;
repeated old conflicts suggest a squash/rebase merge and must be reported.

## 2. Fan out task worktrees and workers

```sh
T="wt/$PROJECT/requirements"
TW="$WORKTREES/$T"
git -C "$SPECS" worktree add -b "$T" "$TW" "$PROJECT"
```

Start one fresh interactive worker per task in a batch using the registered
ProductForge role/provider binding in `config/executors.json` (drafters write,
the issue finder finds issues, the issue-resolution reviewer reviews each
round, the macro reviewer reviews the integrated result). A reviewer never
reviews its own output. System 1 cannot decide a gate. Read `hc --skill` before
driving panes. Use deterministic pane names of at most 32 `[a-z0-9_-]`
characters and reconcile an existing pane/result before any relaunch.

```sh
hc run --bg --no-notify --outlive-parent --name <deterministic-name> \
  --cwd "$TW" -- <registered-interactive-provider-command>
hc wait <deterministic-name> --timeout 20
```

Supply the full prompt as a file and a one-line trigger through the runtime's
documented provider binding; do not invent a one-shot provider command. These
launch lines are the manual shape, not a Manager-owned loop: registered
Temporal graphs own loops, retries, budgets and heartbeat-aware waits. A
`reason: message` return is processed before waiting again. Collect validated
result files with prose `summary` and separately named hashes, not screen
scrapes. A harness-native child is acceptable only when it commits inside its
assigned task worktree, with the same role, isolation and review constraints.

Each worker prompt states:

- The absolute task worktree and allowed project files; every read, edit and
  shell cwd stays there, except explicitly named read-only contracts.
- Stable allocated REQ/AC/Q/ADR IDs, required record fields, input revision,
  requirement scope, acceptance checks, expected result-file path/schema and
  a bounded role. Give workers the Git convention below and the Specs path.
- No branch, merge, rebase, push, worktree or remote commands; no PRs or
  approvals; no further agents; no unassigned checks or implementation work.
  Ports, temporary output and State are private to the assigned worktree.
- Write a blocking question instead of guessing a human decision. Stop the
  affected work at the safe graph boundary and report `needs_human: true`.
- Finish by explicitly staging and committing only assigned authored files,
  with a conventional subject and explanatory body, leaving a clean tree.
  Read-only reviewers commit nothing and never edit the reviewed output.

Writers use this convention (`TW` is their own absolute worktree):

```sh
git -C "$SPECS" -C "$TW" status --short
git -C "$SPECS" -C "$TW" add -- <file> [<file> ...]
git -C "$SPECS" -C "$TW" diff --cached --stat
git -C "$SPECS" -C "$TW" commit -m "docs(<project>): <subject>" \
  -m "- what changed and why"
```

## 3. Integrate locally

For each finished writing task, inspect its result and exact changed paths:

```sh
test -z "$(git -C "$SPECS" -C "$TW" status --porcelain)"
git -C "$SPECS" diff --name-only "$PROJECT...$T" --
git -C "$SPECS" -C "$PW" merge --no-ff --no-edit "$T"
```

All changed paths must be within the assigned files under `$PROJECT/`.
Return an incorrect or out-of-scope task to its writer before merging. On
conflict, list `git -C "$SPECS" -C "$PW" diff --name-only --diff-filter=U --`;
assign authored conflict resolution to a writer in this integration checkout,
preserving both intents. Never hand-merge derived STATUS: regenerate it from
its sources. Explicitly stage resolved paths and `commit --no-edit` with the
same Git prefix. The Manager does not resolve content by writing specs.

After all task merges, have the designated writer promote answered questions
into ADRs, reconcile IDs/citations and rebuild STATUS with source revisions
and observation time. Commit those explicit paths using step 2's convention,
with the additional checkout `-C "$PW"` instead of `-C "$TW"`. Require clean
task and integration checkouts before review.

## 4. Readiness and macro review before publication

Review the integrated project, not separate task snapshots. Run only the
project's agreed specification checks, plus `git -C "$SPECS" -C "$PW" diff
--check main -- "$PROJECT/"`; record commands, results and unrun checks.
There is no generic Specs test runner or implemented readiness script here.

Gate all four conditions in ProductForge `SPEC.md` section 6:

1. No question with `blocking: true` and `status: open`.
2. Every stable REQ has ACs, each with a command-checkable or observable
   verification method and expected result; IDs and references resolve.
3. No open high-severity issue from the issue finder. Missing issue
   review evidence is unknown, not a pass; the round review also precedes
   submission under the `spec_round` contract.
4. Independent Opus macro review passes the exact integrated digest after
   integration and all writer follow-ups.

```sh
HEAD_SHA=$(git -C "$SPECS" rev-parse "$PROJECT^{commit}")
TREE_SHA=$(git -C "$SPECS" rev-parse "$PROJECT^{tree}")
test -z "$(git -C "$SPECS" -C "$PW" status --porcelain)"
```

For online cycles only, also retain these observed remote tips for step 5:

```sh
BASE_SHA=$(git -C "$SPECS" rev-parse "$REMOTE/main")
UPSTREAM_SHA=$(git -C "$SPECS" rev-parse "$REMOTE/$PROJECT")
```

Pin both the exact commit and Git tree digest in the macro-review request and
pass evidence, stored in ProductForge-owned run records. The review covers
the integrated spec set at those pins; derived STATUS is not gate evidence.
The Manager reads the verdict, never substitutes a self-review or creates a
pass. Commit all project content, including STATUS, before this review. Any
subsequent commit or content change requires fresh checks and macro review.
Do not write a review marker commit after approval of the digest.

An open blocking question returns the project to INTERVIEW; an issue or failed
review returns it to SPEC; budget exhaustion is reported without submitting.
Do not push a new spec revision into an existing PR until this gate passes.

## 5. Push the project and open/update its PR to main

Recheck the clean tree, exact review pins, remote identity, configured upstream
and existing remote branch from steps 0–1. Missing remote/upstream: stop before
push and report local commits, the missing setting, and that no PR was made.
The owner creates/configures it; never use `-u` or silently create the branch.
Fetch again; if remote main or project changed since review, stop, resync and
repeat checks/review before publishing. Require the fetched remote project
tip to be an ancestor of the reviewed HEAD, otherwise stop on divergence.

```sh
git -C "$SPECS" fetch --prune "$REMOTE"
test "$(git -C "$SPECS" rev-parse "$REMOTE/main")" = "$BASE_SHA"
test "$(git -C "$SPECS" rev-parse "$REMOTE/$PROJECT")" = "$UPSTREAM_SHA"
git -C "$SPECS" merge-base --is-ancestor "$REMOTE/$PROJECT" "$HEAD_SHA"
test "$(git -C "$SPECS" rev-parse "$PROJECT^{commit}")" = "$HEAD_SHA"
test "$(git -C "$SPECS" rev-parse "$PROJECT^{tree}")" = "$TREE_SHA"
test -z "$(git -C "$SPECS" -C "$PW" status --porcelain)"
git -C "$SPECS" log --oneline "$REMOTE/main..$PROJECT" --
# Empty range: stop here, already integrated; do not push or open a PR.
git -C "$SPECS" push "$REMOTE" "$PROJECT:refs/heads/$PROJECT"
gh pr list --repo "$REPO" --base main --head "$PROJECT" --state open \
  --json number,url,headRefOid
```

If the project has no commits beyond remote `main`, report already integrated
and open no PR. A rejected push stops: inspect/reconcile, never force or retry
blindly. Reconcile an uncertain push from its exact remote tip before retry.
For an existing PR, the push carries the revision; update its description
using `gh pr edit --repo "$REPO" <number> --body-file <absolute-body-file>`.
Otherwise create one (the file must contain actual newlines):

```sh
gh pr create --repo "$REPO" --base main --head "$PROJECT" \
  --title "spec(<project>): <behavior change>" --body-file <absolute-body-file>
```

The body includes the problem/resulting behavior, REQ/AC scope, `Specs@<sha>`,
tree digest, all four gate results and inspectable review evidence, checks
with results and omissions, and this instruction: "Human account approval is
required. Merge with Create a merge commit; never squash or rebase."
Reconcile uncertain PR creation with `gh pr list` before retrying. Report the
PR URL and enter PENDING; no model calls are needed merely to wait. The
machine account never approves. Owner-controlled ruleset/CODEOWNERS and stale
approval dismissal are required protection, not claimed installed by this
skill. The owner alone merges after current human approval.

## 6. After the owner merges: sync main and fast-forward the project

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

If the project checkout was removed, reopen it at the same canonical path
only after confirming it is not held elsewhere. A project with unmerged
commits is reported, never reset or merged into main. Confirm the approved
head is an ancestor of the observed merge commit and that commit is in main;
it must have two parents (report squash/rebase merges). Do not push a sync-only
project branch or open an empty PR; the next reviewed spec cycle publishes it.
BUILD still requires the user's implementation request at an exact approved
`Specs@<sha>`; merge alone does not authorize target implementation. A defect
found during BUILD opens a blocking question and needs another spec approval.

## 7. Cleanup and handoff

Remove only clean worktrees and integrated task branches created by this run.
Task commits must be ancestors of the project; check before removing anything:

```sh
git -C "$SPECS" merge-base --is-ancestor "$T" "$PROJECT"
test -z "$(git -C "$SPECS" -C "$TW" status --porcelain)"
git -C "$SPECS" worktree remove "$TW"
git -C "$SPECS" -C "$PW" branch -d "$T"
test -z "$(git -C "$SPECS" -C "$PW" status --porcelain)"
git -C "$SPECS" worktree remove "$PW"
```

Repeat task cleanup per recorded task. Keep the project branch. Unmerged
work, live workers and unknown effects stay available for reconciliation;
report them rather than deleting them. Do not prune other runs' worktrees
or recursively delete the shared worktree directory. Cleanup can run after
PR submission or a local-only cycle; reopen the project checkout for step 6.
Report project/commit/digest, PR or missing-config reason, checks, review/gate
results, remaining tasks and actual effects. Never claim approval or readiness
based only on STATUS. Record implemented status through a separate Specs PR.

## Never

- Force push, `reset --hard`, rebase published history, `push -u`, change
  remotes/upstreams, create/delete remote branches, or push main/task branches.
- Approve as the machine account, impersonate a human, merge a PR, or bypass
  the exact-digest readiness gate, stale approval rules or reviewer independence.
- Merge projects into one another, apply monorepo streams to Specs, use this
  procedure in target source repositories, or commit Specs into AgentFabric.
- Use `git add -A`, `git add .`, `git add -u`, `git commit -a`, or indiscriminate
  whole-tree/project pathspecs; stage explicit authored files instead.
- Use `branch -D`, `worktree remove --force`, discard owner changes, touch
  another run's worktree, or delete an unmerged task. Stop on dirty checkouts,
  held branches, divergent upstreams, rejected pushes or unknown effects.
- Add an implementation, remote protection automation or Manager-owned loop
  under the guise of this documentation procedure.
