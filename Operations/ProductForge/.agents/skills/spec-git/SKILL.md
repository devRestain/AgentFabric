---
name: spec-git
description: Operate Git and PRs in Vaults/Specs — project and contract checkouts, record commits, publication, exact-commit approval observation and post-merge sync.
---

# Spec Git

`Vaults/Specs/AGENTS.md` owns repository policy; ProductForge `SPEC.md` sections
4, 6 and 7 own layout, readiness and target boundaries. This skill supplies the
Git procedure for Specs, not target repositories. Use the primary AgentFabric
root and venv per ProductForge `AGENTS.md`. Respect branch path prefixes and
stop if the requested branch is held by another checkout.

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
that change or inspect its index, HEAD or files. Names are Korean: add
`-c core.quotepath=false` right after `git` to every command that prints file
names, or read them back with `-z`. All revision-bearing `log`,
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

When the remote exists, verify its URL identifies the intended Specs repo
(`devRestain/SpecHub`). Set `REPO` from that verified identity and run:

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

On conflict, keep the checkout as is, list
`git -c core.quotepath=false -C "$SPECS" -C "$PW" diff --name-only --diff-filter=U --`
and report it to the owner for resolution through an authorized path; do not
edit spec text or open an ad hoc writer pane. Repeated old conflicts suggest a
squash/rebase merge; report them.

## 2. Commit blacksmith records

At the workflow boundary, validate records written by `productforge.records`.
Use the record-only check so a malformed Outline draft does not stop recording
owner words. `records approval` and `outline_change apply` commit their own
approval changes. For a story, stage only the exact created or changed paths
(including the old name if answered); inspect all staged paths before commit.
If the Outline parses, regenerate feature lists with `records features` and
review and commit only those generated sections (a Cycle refreshes them in its
own record commit; they are outside the spec digest and every pass basis). Then regenerate the owner
view from the resulting commit, with the observed PR facts:

```sh
"$PY" -m productforge.specs check "$PW/$PROJECT" --records-only
git -c core.quotepath=false -C "$SPECS" -C "$PW" status --short
git -C "$SPECS" -C "$PW" add -- "$PROJECT/$STORY_PATH"
git -c core.quotepath=false -C "$SPECS" -C "$PW" diff --cached --stat
git -C "$SPECS" -C "$PW" commit -m "docs($PROJECT): <subject>" \
  -m "- what changed and why"
"$PY" -m productforge.status render --specs "$PW" --project "$PROJECT" \
  --source-commit "$(git -C "$SPECS" -C "$PW" rev-parse HEAD)" \
  --observed-at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --pr-state "$PR_STATE" --pr-draft "$PR_DRAFT" --pr-approved "$PR_APPROVED" \
  [--pr-url "$PR_URL"] --write
git -C "$SPECS" -C "$PW" add -- "$PROJECT/현재-상태.md"
git -C "$SPECS" -C "$PW" commit -m "docs($PROJECT): regenerate 현재-상태" \
  -m "- update after owner records"
test -z "$(git -C "$SPECS" -C "$PW" status --porcelain)"
```

Supply `--pr-url` only if a PR exists. Read-only turns commit nothing.

## Workflow-owned Git

See `SPEC.md` §§5 and 7 for feature branch/worktree ownership. Do not delete,
reset, rebase, commit in or merge a branch or worktree that
a cycle record references, whether or not it was merged, or one belonging to a
running, failed or unknown execution. A dirty checkout or unfinished merge
after a workflow is evidence: report it, do not abort or clean it by hand.

## 3. Push and open or update the draft PR

Publish when called by the workflow-specific skill under `SPEC.md` §7.
Require `$PW` clean, the configured upstream and existing remote branch of
step 1, and no running workflow.

```sh
git -C "$SPECS" fetch --prune "$REMOTE"
git -C "$SPECS" merge-base --is-ancestor "$REMOTE/$PROJECT" "$PROJECT"
HEAD_SHA=$(git -C "$SPECS" rev-parse "$PROJECT^{commit}")
git -C "$SPECS" log --oneline "$REMOTE/main..$PROJECT" --
```

For a slice Cycle, run the cumulative scope check at this exact head. Stop if it fails;
use the original Work pin, never the last Cycle's `base_commit`:

```sh
"$PY" -m productforge.specs check-slice-cycle "$PW/$PROJECT" "$HEAD_SHA" --admission-pin "$BASE_COMMIT"
```

An empty range means there is nothing to publish. Otherwise push the checked head:

```sh
git -C "$SPECS" push "$REMOTE" "$HEAD_SHA:refs/heads/$PROJECT"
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

Generate the draft body from the exact checked project head with
`productforge.status pr-body "$PROJECT" --local "$PW"`. A generated draft does
not imply convergence or owner approval.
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

### Slice-writing preflight (S-D20)

At the owner-authorized quiescent window in `SPEC.md` §11, from the ProductForge venv run
`"$PY" -m productforge.admission slice-contract` after syncing local Specs `main` by step 5.
Until it succeeds and the ProductForge release is merged, do not write slice records, stage
source, dispatch or publish slice work. Presence on `_contract`, an unmerged PR or a local edit
is not sufficient. Ordinary workflows retain their prior rules.

## 4. Draft and ready state

Require READY from `productforge-mode` and verify the recorded evidence for the
exact candidate under `SPEC.md` §§6–7. Do not reinterpret a failed or absent gate as convergence. Require
`$PW` clean and match the PR head to the local and remote head before `gh pr ready`.
For a slice Cycle, repeat step 3's cumulative scope check on this exact head, using
`inputs.slice.specs_commit` as the original Work pin.
Generate and publish the ready PR body with `productforge.status pr-body` before
marking ready. It uses the same clean, pushed commit and expands the owner
view to show exact Outline edits, full team choices and the final review.
Do not replace missing review evidence with prose.

For a withdrawal-only restoration, require a successful scoped abandonment Outline and
verify the exact pushed restoration diff and the withdrawal evidence in `SPEC.md` §7. Ask
for independent human review of that limited PR, using the same head/ready checks below.
Do not call it Cycle convergence or use the reviewed restoration as a BUILD input.

```sh
"$PY" -m productforge.specs check "$PW/$PROJECT"
"$PY" -m productforge.specs digest "$PW/$PROJECT"
git -C "$SPECS" fetch --prune "$REMOTE"
HEAD_SHA=$(git -C "$SPECS" rev-parse "$PROJECT")
test "$(git -C "$SPECS" rev-parse "$REMOTE/$PROJECT")" = "$HEAD_SHA"
test "$(gh pr view --repo "$REPO" "$PR_NUMBER" --json headRefOid --jq .headRefOid)" = "$HEAD_SHA"
```

For convergence, update the body with:

```sh
BODY=$(mktemp)
"$PY" -m productforge.status pr-body "$PROJECT" > "$BODY"
grep -Fx "명세 커밋: \`Specs@$HEAD_SHA\`" "$BODY"
grep -Fx -- '- 승인 요청 조건: 충족' "$BODY"
gh pr edit --repo "$REPO" "$PR_NUMBER" --body-file "$BODY"
```

For withdrawal use the scoped restoration body from step 3 instead. After
updating the body, check the live head again before marking ready:

```sh
test "$(gh pr view --repo "$REPO" "$PR_NUMBER" --json headRefOid --jq .headRefOid)" = "$HEAD_SHA"
gh pr ready --repo "$REPO" "$PR_NUMBER"
gh pr view --repo "$REPO" "$PR_NUMBER" --json url,isDraft,headRefOid
```

Once the PR is observed ready (`isDraft` false), send the link notice (step 3
rules):

```sh
"$PY" -m productforge.notify event --project "$PROJECT" --node pr \
  --status ready --notice-id "pf-$PROJECT:pr:$PR_NUMBER:ready:$HEAD_SHA" \
  --link "$PR_URL"
```

`HEAD_SHA` is the observed PR head. To return to draft under `SPEC.md` §7:

```sh
gh pr ready --repo "$REPO" <number> --undo
```

Confirm the observed `isDraft` after either command; an uncertain result is
re-read before retrying.

## 5. Observe the owner merge and sync

Use the verified `REPO` from step 0 (remote identity lookup alone suffices for
read-only observation). Find the current submission and observe its merge:

```sh
gh pr list --repo "$REPO" --base main --head "$PROJECT" --state all \
  --json number,url,state,isDraft,headRefOid,reviewDecision,mergeCommit
gh pr view --repo "$REPO" "$PR_NUMBER" \
  --json state,isDraft,url,headRefOid,reviews,mergedBy,mergedAt,mergeCommit
```

The owner's merge is the approval (`SPEC.md` §7). Verify that `mergedBy` is the
owner's human account (`is_bot` false, not the machine account) and that
`headRefOid` is the exact published head. A review is not required, also when the
owner bypassed the ruleset. A closed PR, a merge by another account or a review
without a merge is not an approval; report it.

Only after observing the intended PR merged that way with a merge commit, fetch and prove no unpublished commits will be moved:

```sh
git -C "$SPECS" fetch --prune "$REMOTE"
# Set from the verified PR response, never from an untrusted worker's claim:
APPROVED_HEAD=<exact-merged-head-sha>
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
an empty PR; the next change publishes it. Return the observed pin to the
calling skill; BUILD admission is governed by `SPEC.md` §3. For sliced `현재-상태.md` on the clean,
exact project head, use `productforge.status render --observe-authority` with the usual
arguments. It observes the target default branch and exact approved directions; a missing
or stale fact stops any authority claim. If not observing, leave authority unknown. Find the
prior target PR by the exact body marker in `SPEC.md` §7, not by title or newest PR number.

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

Apply the assigned writer's boundaries and keep each task scoped to its
checkout. Check each task is clean and in scope, then integrate:

```sh
test -z "$(git -C "$SPECS" -C "$TW" status --porcelain)"
git -c core.quotepath=false -C "$SPECS" diff --name-only "_contract...$T" --
git -C "$SPECS" -C "$PW" merge --no-ff --no-edit "$T"
git -C "$SPECS" -C "$PW" diff --check main --
```

For the slice contract, update the opted-in map/locator/stub rules, D/C formats, scoped
readiness, activation and withdrawal handoff in repository policy without migrating other
projects or changing exact-head approval protection. Include the S-D20 marker specified in
`SPEC.md` §11 only in that contract change. For an abandonment PR use the §7 restoration
Outline and independent owner review; it is not a converged deliverable for BUILD.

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
Never claim approval or readiness from `현재-상태.md` alone.

## Never

- Force push, `reset --hard`, rebase published history, `push -u`, change
  remotes/upstreams, create/delete remote branches, or push main, task or
  feature branches.
- Merge projects into one another, apply monorepo streams to Specs, use this
  procedure in target source repositories, or commit Specs into AgentFabric.
- Use `git add -A`, `git add .`, `git add -u`, `git commit -a` or whole-tree or
  project pathspecs; stage explicit files.
- Use `branch -D`, `worktree remove --force`, discard owner changes, touch
  another run's worktree, or delete a branch referenced by a cycle record.
