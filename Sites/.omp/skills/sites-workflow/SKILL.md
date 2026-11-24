---
name: sites-workflow
description: Maintain the AgentFabric Sites publication (hub, Operation landing pages, mandatory wiki pages). Use when editing Operation site sources or metadata, regenerating and verifying with make build/check/test, creating or reusing the persistent <operation_id>/<site_name> branch worktree under the PRIMARY Sites worktrees directory, integrating parallel local task branches, previewing through make serve, or preparing an authorized push/PR, post-merge refresh, and worktree cleanup.
---

# Sites Maintenance Workflow

`AGENTS.md` is the normative policy and `README.md` is the human-facing Korean
guide. This is the operational sequence implementing that policy; it grants no
additional authority.

## 1. Establish the four distinct locations

| Location | Meaning | How it is chosen |
|---|---|---|
| Primary Sites checkout | Main worktree holding `main`, shared `sites.json`, hub files, and the ignored `worktrees/` directory | Resolved from Git, never guessed |
| Working worktree | `PRIMARY/worktrees/<operation_id>-<site_name>/` on branch `<operation_id>/<site_name>` | One per maintained surface |
| `AGENTFABRIC_ROOT` | Owner fabric checkout containing `Operations/<Owner>/` sources and `OperationKit/` | Required for `make build` and `REQUIRE_SOURCES=1`; optional for standalone `make check`/`test`/`serve` |
| `OPERATIONKIT_ROOT` | OperationKit checkout providing shared rendering/search/assets | Defaults to `$(AGENTFABRIC_ROOT)/OperationKit` (or sibling `../OperationKit`); override only when developing shared rendering in its own worktree |

Resolve the primary checkout from Git metadata:

```sh
# run in the Sites checkout or linked worktree you are using
PRIMARY="$(git -C "$PWD" worktree list --porcelain | sed -n '1s/^worktree //p')"
OPERATION_ID=knowledgeos
SITE_NAME=wiki
BRANCH="$OPERATION_ID/$SITE_NAME"
SITE="$PRIMARY/worktrees/$OPERATION_ID-$SITE_NAME"
export AGENTFABRIC_ROOT=/path/to/AgentFabric
```

The first `worktree` entry is the main worktree, so this resolves correctly from
the primary checkout and from any linked worktree. Cross-check with
`git -C "$PWD" rev-parse --path-format=absolute --git-common-dir`, whose parent
directory is the primary checkout. Never infer the primary from the current
worktree's parent directory, and never infer `AGENTFABRIC_ROOT` from the
worktree location.

All Sites linked worktrees live directly under `$PRIMARY/worktrees/` (ignored by
`.gitignore`). Never place one under fabric `Tmp/` or inside another linked
worktree.

## 2. Inspect the existing state before creating anything

```sh
git -C "$PRIMARY" fetch origin
git -C "$PRIMARY" worktree list
git -C "$PRIMARY" branch --list "$BRANCH"
git -C "$PRIMARY" branch -r --list "origin/$BRANCH"
git -C "$PRIMARY" branch --list "task/$OPERATION_ID-$SITE_NAME-*"
```

Naming (`AGENTS.md` owns the naming policy): persistent branches are
`<operation_id>/<site_name>` (for example `knowledgeos/wiki`,
`hermestrace/wiki`). `<operation_id>` is only a Git naming prefix, never a
parent branch, because Git cannot hold both `knowledgeos` and
`knowledgeos/wiki`. Do not use a `sites/` prefix. Historical topic branches are
not reused.

Reuse the surface's existing branch and worktree rather than adding another. A
new surface (for example `knowledgeos/console`) gets its own persistent branch
and worktree for an explicitly requested, real implementation task; register and
advertise it only once metadata, generator, and exact export manifest support
it. Branch naming alone enables nothing: the landing page and wiki are the
surfaces implemented today, and the generator currently rejects any other
advertised surface.

## 3. Create or attach the persistent worktree

Choose exactly one case:

| Local branch | Remote branch | Command |
|---|---|---|
| absent | absent | `git -C "$PRIMARY" worktree add -b "$BRANCH" "$SITE" origin/main` |
| absent | exists | `git -C "$PRIMARY" worktree add --track -b "$BRANCH" "$SITE" "origin/$BRANCH"` |
| exists | any | `git -C "$PRIMARY" worktree add "$SITE" "$BRANCH"` |

Set `OPERATION_ID`/`SITE_NAME` for the surface first. Verify after creation:

```sh
git -C "$SITE" status --short --branch
git -C "$SITE" rev-parse --show-toplevel
```

Use an existing worktree when it is present instead of re-adding it; if Git
reports the branch is already checked out, switch to that registered path.

## 4. Edit the owning input files

- Operation surface change: `<operation_id>/_source/*.md` and `site.json` are
  inputs; generated landing/wiki/search output, `source/` copies, and
  `<operation_id>/export-manifest.json` are build outputs, never hand edits.
- Shared change: `sites.json`, root `export-manifest.json`, hub `index.html`,
  `content/`, `assets/`, `build_sites.py`, `site_checks.py`, `test_sites.py`, or
  `Makefile`. Needs the full build/check and coordination with other surface
  owners.
- Documentation-only change to `AGENTS.md`, `README.md`, or this skill: no
  repository build or freshness check. Verify each claim against the current
  files, links, and procedure directly, and let native skill discovery validate
  the skill.
- `public_sources` and navigation rules are owned by `AGENTS.md`; apply them
  rather than restating them here.

## 5. Generate and verify inside the working worktree

`Sites` runs and verifies directly with Python 3.12+ standard library and
`OperationKit` without any Docker image or downstream Operation runtime.
`make test`, standalone `make check`, and `make serve` succeed even when
downstream `Operations/*` checkouts are absent; `make build` and source-backed
`make check ... REQUIRE_SOURCES=1` require `AGENTFABRIC_ROOT` containing the
owning Operation checkout. Regenerate for input, metadata, or shared publication
changes; an edit limited to root `AGENTS.md`, root `README.md`, or this workflow
skill skips generation and preview only, then continues at commit (§6) and the
evidence report (§11). Authored Operation wiki `_source/*.md` is a publication
input, not part of that exemption. Choose exactly one of the command blocks
below, never both: Operation-scoped for an Operation change, shared only for
actual shared generation, registration, navigation, or asset changes.

```sh
cd "$SITE"

# Standalone published verification and unit tests (no Docker or Operations/* required)
make test
make check

# Operation-scoped build and source-backed check: writes only this Operation's namespace
make build OPERATION="$OPERATION_ID" AGENTFABRIC_ROOT="$AGENTFABRIC_ROOT"
make check OPERATION="$OPERATION_ID" AGENTFABRIC_ROOT="$AGENTFABRIC_ROOT" REQUIRE_SOURCES=1
make test AGENTFABRIC_ROOT="$AGENTFABRIC_ROOT"

# Actual shared generation, registration, navigation, or asset change (and first generation)
make build AGENTFABRIC_ROOT="$AGENTFABRIC_ROOT"
make check AGENTFABRIC_ROOT="$AGENTFABRIC_ROOT" REQUIRE_SOURCES=1
make test AGENTFABRIC_ROOT="$AGENTFABRIC_ROOT"

# Optional renderer override, for the shared-rendering case only: uncomment,
# customize, and place above the make commands it should affect. Left commented
# out (the normal case), $(AGENTFABRIC_ROOT)/OperationKit (or ../OperationKit) remains the default.
# export OPERATIONKIT_ROOT=/path/to/OperationKit
```

Set `OPERATIONKIT_ROOT` as an exported variable (or an explicit make argument on
each target) only for that optional case; never set it while running shared
targets against the default renderer. `make check` validates published
manifests, SHA-256 digests, internal links and headings, and rejects remote
asset loading; when owner source checkouts are supplied (or enforced with
`REQUIRE_SOURCES=1`), it also re-generates and compares against them and runs any
Operation-owned `_adapter.py` checks. `make test` runs the Sites build and
independence tests.
Fix causes rather than deleting or relaxing checks.

Optional local preview, bounded by the exact export manifest:

```sh
make serve AGENTFABRIC_ROOT="$AGENTFABRIC_ROOT" PORT=8766
make serve AGENTFABRIC_ROOT="$AGENTFABRIC_ROOT" OPERATION="$OPERATION_ID" PORT=8766
# only when presenting to a tailnet, with the exact host named:
make serve AGENTFABRIC_ROOT="$AGENTFABRIC_ROOT" TAILNET_HOST=server.example.ts.net
```

Preview binds `127.0.0.1` only and serves manifest-listed files. Do not start
Tailscale Serve/Funnel, an Operation Owner runtime, or any backend as part of
documentation work; those remain separate explicit host actions. Omit
`OPERATION` to preview the whole hub.

Check in a browser when one is available: search, keyboard navigation, narrow
viewport layout, diagram controls, and prose readability. If no browser is
reachable, report the browser check as unrun instead of inferring it from
`make check`.

## 6. Commit the whole surface change together

For agent commits use the eval `commit` namespace so only lines this work wrote
are captured and other agents' staged or unstaged edits stay untouched. Generated
publication files are written by `build_sites.py`, so they are unrecorded and
never preselected:

```python
d = await commit.draft()
await d.show()  # review the summary and hunks
# Keep only categories whose generated matches actually CHANGED in the draft
# summary; a regeneration that reproduces identical bytes is not a change, and an
# unchanged glob can fail as unmatched. Drop every entry this task did not change.
for generated in (
    "knowledgeos/wiki/**",
    "knowledgeos/source/**",
    "knowledgeos/export-manifest.json",
    # "knowledgeos/index.html",  # only if the landing page actually changed
):
    await d.take(generated)
await d.commit("docs(knowledgeos): …", ["- what changed and why"])
```

`d.take()` takes unit IDs and path selections: extra positional arguments are
additional units, not more paths, and a bare directory does not select its
descendants, so pass exact reviewed globs or file paths. Include only categories
whose matches actually changed in this task's draft.

Take only paths this task produced; never `take("**")`, another writer's files,
or output you did not regenerate, and never blanket-stage another writer's
changes. A draft cannot be built while a Git merge is in progress; that merge
commit is made through Git's own merge workflow instead (§8).

One commit (or one coherent commit series) carries authored `_source/` and
`site.json` edits, regenerated landing/wiki/source output, and the Operation's
`export-manifest.json`; shared-scope edits carry the hub files and root
`export-manifest.json` with them. Before committing, confirm no throwaway
preview scripts, downloads, or temporary notes remain in the tree.

## 7. Publish only within the owner's authorization

Remote setup, push, PR creation, merge, remote branch deletion, and deployment
are separate owner decisions. An explicit owner request to publish this surface
covers the push and PR steps it implies for this branch; it does not extend to
other surfaces, deployments, or destructive branch deletion. Do not re-ask for
steps already covered by that bounded request.

Push:

```sh
git -C "$SITE" push -u origin "$BRANCH"
```

A confirmed rejection is only the server refusing the push; read the reported
cause. A non-fast-forward rejection means the remote ref is ahead: fetch, inspect
`git -C "$PRIMARY" log --oneline "$BRANCH".."origin/$BRANCH"`, and reconcile
explicitly. An authentication, permission, or hook rejection means this push was
rejected: fix that cause and retry. It says nothing about the remote ref's state,
so do not fetch-reconcile, reset, or rewrite history on its account.
An unknown outcome (timeout, connection loss) is a third case: do not retry
blindly. Fetch and compare the local and remote refs with
`git -C "$SITE" fetch origin` plus
`git -C "$PRIMARY" rev-parse "$BRANCH" "origin/$BRANCH"` and
`git -C "$SITE" ls-remote origin "$BRANCH"`; retry only once the remote ref is
confirmed not to contain the commit. Never force-push, reset, or stash to
resolve any of these cases.

Pull request: keep exactly one open PR per maintained surface, targeting `main`
from `$BRANCH`. Check for an existing open PR first (for example
`gh pr list --head "$BRANCH" --state open`) and append new commits to it rather
than opening a duplicate. After that PR merges, further updates reuse the same
retained branch in a new PR. Prefer GitHub merge commits; if a squash or rebase
merge happened, reconcile the retained branch history explicitly before the next
cycle.

## 8. Refresh after a merge

With `main` merged and no uncommitted work:

```sh
git -C "$PRIMARY" pull --ff-only origin main
git -C "$SITE" fetch origin
git -C "$SITE" merge origin/main
```

If the merge conflicts: resolve authored `_source/` and `site.json` conflicts
first, then stage only the resolved paths (`git add <resolved paths>`, never
`git add -A`, `git add .`, or another writer's files) and finish the merge
through Git's merge workflow (`git merge --continue`). Never reset, stash, or
abort to escape the conflict, and never blanket-stage: the commit namespace
refuses while a merge is active, so the merge commit itself is made by plain Git
and only the next authored-change draft returns to `commit.draft()`.
Once the merge is complete, regenerate in the surface worktree and run build,
then check, then test, before committing any further authored change. Keep the
persistent branch; never delete it, reset it, stash over it, or force-push it.

## 9. Parallel work inside the persistent surface

Use isolation only for genuinely concurrent editing. One integrator owns each
persistent worktree.

```sh
TASK="$PRIMARY/worktrees/$OPERATION_ID-$SITE_NAME-example"
TASK_BRANCH="task/$OPERATION_ID-$SITE_NAME-example"
git -C "$PRIMARY" worktree add -b "$TASK_BRANCH" "$TASK" "$BRANCH"
```

Task branches start from the surface's persistent branch, stay under
`$PRIMARY/worktrees/`, and are combined locally instead of each opening a PR.
The integrator merges the reviewed task branch into the persistent branch
(merge commit), resolves source conflicts before any regeneration, regenerates
once in the persistent worktree, re-checks, and commits source, metadata,
generated files, and manifest together. Task branches normally stay local.

## 10. Clean up temporary worktrees safely

```sh
if [ -n "$(git -C "$TASK" status --porcelain)" ]; then
  echo "stop: uncommitted work in $TASK" >&2
elif ! git -C "$PRIMARY" merge-base --is-ancestor "$TASK_BRANCH" "$BRANCH"; then
  echo "stop: $TASK_BRANCH has commits not merged into $BRANCH" >&2
else
  git -C "$PRIMARY" worktree remove "$TASK"
fi
```

The guard must pass, or the task commits must be preserved elsewhere (a patch or
another branch), before removal. Keep any branch that still holds unique commits;
delete a branch, remote branch, or preserved work only with explicit
authorization. The persistent worktree and branch are never cleaned up as part
of routine work.

## 11. Report evidence by kind

State separately, without merging categories:

1. Build/check/test: exact commands run and their outcome in the working
   worktree.
2. Browser: which pages, viewport, and controls were actually inspected, or that
   no browser was available.
3. Publication/runtime: local preview only, remote action actually performed, or
   nothing external attempted; deployment/Owner startup/Serve activation remain
   unperformed unless explicitly authorized and observed.

Passing `make check` proves static publication consistency, not Operation
execution, delivery success, or deployment.
