---
name: productforge-spec
description: Prepare, start and collect ProductForge Outline and Cycle runs, check their evidence, and publish the Specs PR.
---

# ProductForge Spec

Read `SPEC.md` §§3–7, `productforge-mode`, `productforge-runtime` and `spec-git`.
Use live root `R` and its venv Python `PY` from `AGENTS.md`, project ID `PROJECT`,
Specs repository `SPECS`, and integration checkout `PW` from `spec-git`.
`P="$PW/$PROJECT"` is the project directory.

## 1. Admit a run

Use `productforge-mode` §§1–3 and `SPEC.md` §3 to determine whether to start an
Outline, start a Cycle or publish only (§8 here). For a new proposal, read the
latest cycle, questions/decisions, exact `spec/` and owner request. Present the
§3 proposal and obtain confirmation where that section requires it. Apply the
scope contract in `SPEC.md` §5; explain any proposed full-mode run explicitly.

For a legacy evidence order mismatch, use the recorded cycle's retained
`results/temporal-history.json` or the authorized recovery file in `SPEC.md`
§5; otherwise report missing proof and propose the next scoped action. Do not
use today's source map or STATUS to reconstruct unknown historical inputs.

## 2. Prepare the checkout and records

1. Use `spec-git` steps 0–1 for the integration checkout. Report unavailable
   publication. Confirm the runtime through `productforge-runtime`.
2. If the spec PR is ready for review, return it to draft (`spec-git` step 4).
3. Process held directions (§5 below) via `productforge-interview`. Pin the
   clean project checkout **after** owner record commits:

```sh
BASE_COMMIT=$(git -C "$PW" rev-parse "$PROJECT^{commit}")
```

   Re-read the approved hunks at `BASE_COMMIT` and compare `spec/` to the state
   the owner approved. If it changed meanwhile, re-plan and re-confirm.

## 3. Prepare the input

Use `pf-<project>-outline-<round>` (highest retained outline run number + 1)
or `pf-<project>-cycle-<n>` (highest `cycles/C-<n>.md` number + 1), starting at 1.
If a matching run directory retained an input but has no `results/temporal.json`
(Outline) or no corresponding cycle record, reconcile that ID first. Only
explicit owner authorization, kept verbatim in the failed or lost run's
directory, permits allocating a replacement above every retained run number;
do not use it to evade a failure or a spent budget.

Write the exact JSON, with absolute paths, to `INPUT_FILE` at
`States/Operations/productforge/runs/$WF_ID/prompts/workflow-input.json`.
Use `SpecOutlineInput` or `SpecCycleInput` in `src/productforge/models.py` for
field names. For example, a planned Outline repair:

```json
{"project":"atlas","worktree":"<$PW>","round":2,"directions":["D-4"],"scope":{"mode":"focused","base_commit":"0123456789abcdef0123456789abcdef01234567","edits":[{"path":"spec/contracts/index.md","start":12,"end":20,"issue":"Clarify token expiry rule"}],"verify":{}}}
```

- **Outline:** list the confirmed `outline_revise` IDs in numeric order. Use
  the project's `brief.md` by default; set `brief` to an absolute path only for
  another retained brief source. Set `layout_migration` only for the route in
  `SPEC.md` §§4–5.
- **Cycle:** set `specs_repo` to `$SPECS`, `cycle` to the selected number,
  `outline_approval` from mode output, and `adjustments` to applicable queued
  direction IDs. If a direction mixes changes, confirm a scope for the entire
  direction or leave it queued. Serialize `features`, `scope` and any
  owner-confirmed budget or parallelism overrides under `SPEC.md` §5. Retain
  the owner's exact words for any override with the input, and check that the
  prior passes required by the scope contract exist before dispatch.
- **Both:** if the owner confirmed a source baseline, pass its exact `{repo,
  commit, paths}`; retain that pin for applicable follow-ups. Otherwise omit
  `source`. See the pinned target source contract in `SPEC.md` §5.

## 4. Reconcile, then start

Use `productforge-mode` §5's wake preflight and inspect the exact workflow ID
with `productforge-runtime` §4. For an existing execution, compare type and
start-event input against `INPUT_FILE` (`temporal workflow show --workflow-id
"$WF_ID" --run-id "$RUN_ID" --output json`, with the runtime binding). A
mismatch stops. For running or completed executions, follow
`productforge-mode` §5 and continue here at §6 if completed. Retain history and
stop on failed, cancelled, terminated or timed-out execution. A connection or
auth error, or NotFound after a retained run ID, is unknown.

Only confirmed NotFound with no prior run ID permits start. Use `TYPE`
`SpecOutlineWorkflow` or `SpecCycleWorkflow`:

```sh
"$TEMPORAL" workflow start --address 127.0.0.1:7233 --namespace productforge \
  --task-queue productforge --type "$TYPE" --workflow-id "$WF_ID" \
  --id-reuse-policy RejectDuplicate --id-conflict-policy Fail \
  --input "$(cat "$INPUT_FILE")"
```

Retain the returned run ID. After a timeout or AlreadyExists, inspect the same
ID and input before doing anything else. Do not terminate, reset or loosen the
reuse policy to get another attempt. Hand off to `productforge-mode` §5 to
attach the wait child.

## 5. Handle new directions during a run

Leave the active checkout and feature worktrees untouched. Retain new owner
words verbatim, with UTC time, in the run's `prompts/held-directions.md`;
acknowledge them and process them through `productforge-interview` at the next
boundary. Route a stop or project switch through `productforge-mode` §4.

## 6. Verify collected evidence

Use `productforge-mode` §5 with `RESULT_FILE` set to
`States/Operations/productforge/runs/$WF_ID/results/temporal.json`. For a
completed run, require `$PW` clean on `$PROJECT`, returned commits in its
history, and `"$PY" -m productforge.specs check "$P"` to pass. Compare the
retained input and actual changes:

```sh
FINAL_COMMIT=$(git -C "$PW" rev-parse "$PROJECT^{commit}")
git -C "$PW" diff --stat "$BASE_COMMIT".."$FINAL_COMMIT"
git -C "$PW" diff -U0 "$BASE_COMMIT".."$FINAL_COMMIT" -- "$PROJECT/spec"
```

Check against the exact hunks in scoped inputs, including that verify-only
files did not change. Missing, malformed, contradictory or out-of-scope
evidence stops publication and continuation; do not repair it by hand.

## 7. Act on the outcome

Process held directions, publish via `spec-git` step 3, and re-derive mode
before following the lifecycle and continuation rules in `SPEC.md` §§3 and 5.
Report local-only work if publication was not configured; a rejected push,
divergence or unreconciled publication effect blocks follow-up dispatch.

- **Outline:** read `status`, `commit`, `failures`, `questions`, `summary` and
  `proposals`, plus per-directive application in `results/`. Report unapplied
  directives, remaining checks and the draft PR link. A returned question
  without the workflow-committed Q record is contradictory evidence.
- **Cycle:** match the result to `cycles/C-<n>.md`, workflow ID, cycle and
  outline approval. Report Detail/verification scope and skips, feature
  outcomes and review counts, verified merges, partial adjusts, integrated
  verdict, gate failures, questions and retained task branches. Apply the
  `SPEC.md` §5 outcome under the new derived mode: use §§2–4 for an allowed
  continuation, §8 for READY, or the routed conversation skill if required.
  A confirmed budget extension is a queued `adjust` record, not an override
  of `cycle_budget`; include the D ID in the next cycle as §5 specifies.

The derived mode takes priority over a recorded decision if a newer owner
record intervened. Report other disagreements rather than choosing a side.

## 8. Publish for human review

For READY, use `spec-git` step 4. Re-derive mode and report the PR URL and
observed head; end the turn. After owner merge, sync via `spec-git` step 5.
Report actual effects, checks run and omitted, retained panes/worktrees and
unknowns. See `SPEC.md` §10, `spec-git` steps 3–4 and `productforge-mode` §4
for notice policy and the respective notice procedures.
