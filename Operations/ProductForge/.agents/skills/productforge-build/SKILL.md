---
name: productforge-build
description: Prepare and admit a BUILD WorkSpec draft, start and collect its WorkRun, and route to an implementation PR or an owner interview.
---

# ProductForge Build

## 1. Confirm the request and prepare the checkout

Confirm the owner request and route under [SPEC.md §§3 and 5](../../../SPEC.md#3-stages-modes-and-manager-router)
via `productforge-mode`. Verify the approved `Specs@<sha>` with `spec-git`
step 5. Inspect any existing Work, execution or implementation PR before
admitting new work; reconcile a hold or unfinished follow-up instead of
allocating a replacement ID.

Use `R`, `PY` and `PROJECT` from `productforge-mode` §1. Read the target's
`AGENTS.md` and use its Git procedure to prepare a clean integration checkout,
verify repository identity, branch and PR state, and record the full HEAD SHA.
For AgentFabric use `branch-flow` steps 0–2 for the target Operation; the
checkout is under `$R/Tmp/worktrees` on the Operation work branch, which also
holds the Operation's own pages in `Sites/<operation_id>/`. When the work changes
pages, include `make -C Sites check` in the verification and follow
`Sites/AGENTS.md`. For an
external target use the branch/worktree layout in [SPEC.md §7](../../../SPEC.md#7-targets-and-git).

## 2. Plan an ordinary BUILD and get one go-ahead

The owner's request to build permits the read-only product outline.
Keep slices and a confirmed single-task no-spec-change fix on the direct path
below. Do not assign criteria or order results or Works yourself. In State save
`TARGET_FILE`, a JSON object containing the prepared target's `kind`, `repo`
(absolute Git checkout root), `integration_worktree`, `integration_branch`,
`worktree_root` and `task_branch_prefix` (`wt/<integration_branch>/`). The
prepared repository's GitHub `origin` is pinned for result PR observation.

```sh
"$PY" -m productforge.build_plan propose "$PROJECT" --goal "$GOAL" \
  --spec-sha "$SPECS_SHA" --target-file "$TARGET_FILE"
```

Start and collect the returned outline Work with §§3–4; it produces ordered
owner deliverables, held criteria and the checks that remain for the real environment, not implementation Works. If planning stops,
report the unresolved findings in Korean. Show the collected outline to the owner:

```sh
"$PY" -m productforge.build_plan show "$PROJECT"
```

Tell the owner that merging a change to a Core or OperationKit rule the specification cites
stops the plan until a new Cycle and a new outline. Ask whether to proceed with that exact outline.
Explain that details are planned on the synchronized head at each result's start and a criterion may move
only to a later result, with the reason shown in `show`. Save the owner's affirmative
words verbatim in `WORDS_FILE` (UTF-8, in State); an orchestrating agent's go-ahead (`SPEC.md` §3) begins with
`에이전트 orchestrator: `. Use the displayed `DIGEST`:

```sh
"$PY" -m productforge.build_plan authorize "$PROJECT" "$DIGEST" --words-file "$WORDS_FILE"
```

Do the `productforge-mode` §5 preflight before advance. Call it once after
this go-ahead, after collecting each detail-planning or implementation Work, and after the owner
reports a result PR merged and the checkout has been synchronized:

```sh
"$PY" -m productforge.build_plan advance "$PROJECT"
```

The first Work for each result plans only that result. Collect it before calling
`advance` to start implementation. If `advance` prints criterion moves instead of
starting a Work, tell the owner which criteria moved, where and why, and use `show`
to explain what this result will now deliver. Then call `advance` again; no second
go-ahead or PR is needed for the details. If it starts or reports a running Work, use its exact run and pane identity
with `productforge-mode` §5. If it asks for a PR, check the collected result
and publish one PR for the entire result using §4, with the exact
`ProductForge-Build:` line it prints. Report the PR link and wait for the
owner; do not start a watcher or publish after an intermediate Work. When the
owner reports merge, follow the target's Git sync procedure (`branch-flow` steps
0–2 for AgentFabric; step 0 alone leaves a checked-out work branch behind) so the
prepared checkout is clean at the verified default tip, then advance. For a changed
specification use `show` to report the affected criteria and ask for a fresh
plan. For any other stop, verify the record and return to the owner.

If detail planning stops, show the owner the proposed Works or moves you have and
the unresolved findings or stop reason. If collection returned a `build_plan_digest`,
read the matching `<hex>.detail.json` in `build-plans/<project>/` in State. Ask
whether to leave it stopped or plan
that result again, and what to fix. Save the exact words in `WORDS_FILE`, an agent's with its prefix.
Use the replacement command below without `--replan-result`. Planning is read-only:
unknown planning effects do not block that replacement. It receives the previous
proposal, findings and owner words; it does not rerun the lost planning pane.

If a code Work stops, show the owner what failed, the relevant planned paths or
order, and which Works of this result have already completed. If none has completed,
the owner can ask to redo the details for just this result and say what to change.
Otherwise the owner can leave it stopped or retry the stopped Work with its existing
details. The new Work or plan receives the remaining
gaps, the last failed reviews and the words, so say only what those do not. Neither choice changes the outline or merged results. Save the exact
replacement instruction in `WORDS_FILE`, an agent's with its prefix. Unresolved code effects block both forms
of replacement: report them and ask for a new plan.

If the code Work left commits, the owner must also approve taking the work branch
back. Only when the checkout is clean and its HEAD is the collected `integration_head`,
keep that tip under a named ref and return this one work branch to the recorded
head that `advance` printed; for any other HEAD stop and ask:

```sh
git -C "$INTEGRATION_WORKTREE" update-ref "refs/productforge/stopped/$WORK_ID" HEAD ""
git -C "$INTEGRATION_WORKTREE" reset --keep "$RECORDED_HEAD"
```

Then run the replacement command. Append `--replan-result` only when the owner
asked to redo the details after a stopped code Work. If asked to synchronize
before planning or the first code Work, follow the target's sync procedure and
repeat the same command; do not reset to an earlier synchronized tip.

```sh
"$PY" -m productforge.build_plan advance "$PROJECT" --replace-with-words-file "$WORDS_FILE"
```

An uncertain admission/start is not permission for a replacement. Reconcile
with `work status` first and start an admitted Work that has no execution with §3;
do not retry an unknown effect. Never reuse stopped
Work commits. Held criteria are not completed or authorized by this procedure.

### Direct BUILD draft (slice or single-task fix)

Save a JSON draft in ProductForge State with content fields only. Use the
confirmed objective and change level, and cite ACs from the approved pin by
`criterion_id` only. Do not supply descriptions. See [SPEC.md §5](../../../SPEC.md#build-workrunworkflow) for
admission requirements. For example, a no-spec-change fix:

```json
{
  "objective": "Restore the behavior defined by the cited criterion.",
  "target_kind": "team",
  "target_name": "build",
  "constraints": "{\"change_level\":\"none\",\"max_tasks\":1}",
  "acceptance_criteria": [{"criterion_id": "ac-3-1"}],
  "input_references": [
    {"kind": "specs", "ref": "Specs@<40-hex Specs SHA>"},
    {"kind": "target", "repo": "<absolute target repo root>", "commit": "<40-hex target HEAD>"}
  ]
}
```

For a slice add `scope_ref` to `constraints` and one `target_default` input reference
(§5) separate from the integration pin. Join acceptance to the exact AC/Verify set at the
reviewed head, including preservation and transfer obligations. Verify the receipt's original
base, paths and effective feature snapshot. A pure fix against an already authoritative slice
feature uses its active Specs pin and the default pin, without `scope_ref`. No external slice
admission until #50.

Pass the prepared checkout as CLI options, not as draft control records.
`TARGET_KIND` is `agentfabric` or `external`; `WORKTREE_ROOT` is the root for
that target's worktrees. The task prefix defaults to `wt/<integration-branch>/`.

```sh
"$PY" -m productforge.admission admit --draft "$DRAFT_FILE" --project "$PROJECT" \
  --target-kind "$TARGET_KIND" --integration-worktree "$INTEGRATION_WORKTREE" \
  --integration-branch "$INTEGRATION_BRANCH" --worktree-root "$WORKTREE_ROOT"
```

Retain the returned Work ID, revision and digest. Stop on a refusal. If
publication is uncertain, inspect the local admission with `productforge.admission
show` before retrying.

## 3. Start and attach wake pane

Check the binding and WorkRun registration with `productforge-runtime` and
use the preflight in `productforge-mode` §5. Start the admitted revision:

```sh
"$PY" -m productforge.work start "$WORK_ID" --revision "$REVISION"
```

Use the printed identities and wake command with `productforge-mode` §5.
For a duplicate or uncertain start, inspect with `productforge.work status
"$WORK_ID" --revision "$REVISION"` and reconcile the exact execution under
that procedure before any retry.

## 4. Collect, report, and route

Follow `productforge-mode` §5 for wake and restart reconciliation. For the
completed Temporal execution, collect its verified result:

```sh
"$PY" -m productforge.work collect "$WORK_ID" --revision "$REVISION"
```

Report the approved pin, Work and run IDs, outcome, integration head, evidence,
and outstanding effects (unknown if collection could not verify a WorkRun).
For an outline or detail-planning Work, use §2 instead of publishing. For
`complete`, report the cleanup results and any retained checkouts or
branches; see [SPEC.md §7](../../../SPEC.md#7-targets-and-git). Independently
check the actual clean integration HEAD against the collected SHA and inspect the pinned assessment,
check/review evidence and changed paths against the admitted scope. Missing or
contradictory evidence stops publication. For a planned code Work call
`advance` in §2; publish only when it reports a result boundary. At that
boundary, check all its Work heads and scope and run the target's cumulative checks.
For AgentFabric finish the target's
`branch-flow` integration, checks and publication steps; for an external target
follow its Git/PR rules. For slices verify the aggregate decision's proof is for the exact
candidate (including the target spec/trace, offline target checks and independent review),
then recheck the diff and basis at publication and at handoff for owner merge. Observe current
Specs `main` and the target PR disposition again: compare the latest plan record and project `spec/`
tree with the admitted head, and check that no target PR of the slice has merged (`SPEC.md` §5).
In the PR include
the body marker in `SPEC.md` §7 for later disposition observation. Do not report activation
from the integration head or the Specs merge. Cite the approved pin, REQ/ACs and verification in the
implementation PR, and list the real-environment checks (`실제 확인`) of its criteria as still open. Report the observed link, then follow [SPEC.md §7](../../../SPEC.md#7-targets-and-git)
and the target's Git procedure after the human merge.

For `return_to_director` or `failed`, preserve partial work and report the
blocker, verified gaps or unknown effects. For planned Work use §2 to
observe the stop. Do not retry unknown effects or start a replacement without reconciliation. For returned questions, prepare the
project checkout via `spec-git` §1 and use the `question_map` from `work collect`.
It maps each one-based question index to matching `story_ids`. Reuse a confirmed
match and reconcile ambiguity before writing. For an unmatched question pass the
returned JSON object unchanged to `"$PY" -m productforge.records "$PW/$PROJECT"
question "$QUESTION_JSON"`. Collect again to verify the mapping, commit by
`spec-git` step 2, re-derive mode and take blocking stories to the interview.

Once an implementation PR is observed, use the existing PR-link notice:

```sh
"$PY" -m productforge.notify event --project "$PROJECT" --node pr --status open \
  --notice-id "$WF_ID:pr:$PR_NUMBER:open" --link "$PR_URL"
```

Use the notice reconciliation procedure in `spec-git` §3 and report the actual
delivery outcome separately from the PR.
