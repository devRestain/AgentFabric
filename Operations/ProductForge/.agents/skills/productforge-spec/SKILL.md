---
name: productforge-spec
description: Prepare, start and collect ProductForge SpecOutlineWorkflow and SpecCycleWorkflow runs with wake option A, push the draft Specs PR after every outline round and cycle, continue cycles automatically, and mark the PR ready only on convergence.
---

# ProductForge Spec

Read ProductForge `SPEC.md` sections 3–8, 10 and 11, `AGENTS.md`,
`hermes/blacksmith/SOUL.md`, `config/runtime-binding.json`,
`config/executors.json` and the separate `Vaults/Specs/AGENTS.md`. Load
`productforge-mode`, `productforge-runtime`, `spec-git` and `hc --skill`.

blacksmith prepares inputs, starts registered workflows, reads evidence and
reports. It never edits `<project>/spec/**` or `<project>/cycles/**`, never
hand-writes `STATUS.md`, never resolves spec conflicts, never runs a provider
node or a loop. It writes only records of the owner's words, in the formats of
`productforge-interview` and the Specs contract. Stop if a module, skill,
executor or registered workflow is missing; never write replacement code.

Run from the canonical live AgentFabric root:

```sh
R=$PWD
PY="$R/Runtimes/productforge/.venv/bin/python"
SPECS="$R/Vaults/Specs"
PROJECT=atlas
PW="$R/Tmp/worktrees/Vaults/Specs/$PROJECT"   # integration checkout, branch <project>
P="$PW/$PROJECT"                              # project directory
```

## 1. Admit a run

Derive the mode through `productforge-mode`; never infer it from chat.

| Mode / next_action | Run | Owner confirmation |
|---|---|---|
| INTAKE / `intake_or_outline`, with a committed `brief.md` (intake summary, or issue URL plus verbatim body) | Outline | required |
| OUTLINE_REVIEW / `outline_round`: a confirmed, unapplied `outline_revise` | Outline | required |
| CYCLE / `cycle`, right after the owner's `outline_approve` | Cycle | the approval words are the confirmation |
| CYCLE / `cycle`, wake after a `continue` decision | Cycle | none (section 7) |
| CYCLE / `cycle`, entered from a new proposal or from HALTED | Cycle | required |
| READY / `mark_ready` | none; section 8 | none |

Every other result runs nothing here. OUTLINE_REVIEW / `outline_review` and
INTERVIEW are owner conversations (`productforge-interview`). HALTED reports
and waits. On an approved spec, `productforge-mode` classifies the request
first: detail-level becomes a queued `adjust` and a scoped cycle (`micro` or
`focused`), outline-level an `outline_revise` and a scoped Outline round (or
explicitly authorized full workflow with clear notice), and no spec change goes
to `productforge-build`.

### Plan, propose once, and select mode

1. Plan every run using **latest recorded findings** (`cycles/C-<n>.md`,
   `questions/`, `decisions/`), the **owner request**, and the **exact spec
   state** (`$P/spec/**`).
2. List each `issue → exact edit hunk (spec/...md, 1-based start–inclusive end)
   / REQ / AC`, any dependent verify-only features with reasons (`verify`), and
   explicitly excluded unrelated findings.
3. Choose the execution mode:
   - **`micro`:** single feature only; skips Outline and `find_fix`; runs
     targeted edit + targeted independent review + structural checks.
     Integrated review (`spec_macro_review`) and readiness gate stay when
     proposing readiness.
   - **`focused`:** targeted edits (`edits`) plus dependent verify-only
     features (`verify`). Out-of-scope features run **no feature loops**, and
     no separate full issue hunt runs. For Outline, touches **only planned
     text**; for `outline_approve` follow-up cycles, builds its own **narrow
     cycle scope** (never assume all), carrying only findings/requirements
     intended by the approved scope and reusing unchanged verified evidence
     where still valid.
   - **Full (old full workflow):** permitted **only** for explicitly authorized
     full structure changes, planned and **noticed clearly** to the owner.
4. Show the tiny proposal **once**. If the owner already explicitly approved
   that exact same execution (same mode, scope, edits, and pinned spec state),
   do **not** repeat the proposal or ask again.

One project, one workflow at a time. Reconcile running ProductForge workflows
through `productforge-runtime` before admitting another, and ensure exactly one
worker there.

## 2. Prepare the checkout and records

1. Run `spec-git` steps 0–1: preflight, sync and open `$PW`. Report a missing
   remote or upstream now, since the draft PR cannot be opened without it.
2. If the project's PR is ready for review (not draft), return it to draft
   (`spec-git` step 4) before any new revision.
3. Write any held directions (section 5), then validate, regenerate STATUS and
   commit records (`spec-git` step 2) **first**.
4. Require `$PW` clean on branch `<project>`. Workflows start from committed
   state only.
5. **Pin `base_commit` after owner record commits and verify no intervening spec
   change:**

```sh
BASE_COMMIT=$(git -C "$PW" rev-parse "$PROJECT^{commit}")
```

   Read the pinned Markdown at `BASE_COMMIT` to confirm every `edits` entry's
   exact 1-based `start` and inclusive `end` lines, and verify that `$P/spec`
   has not changed since the owner approved the proposal. If an intervening spec
   change occurred, stop and re-plan/re-confirm instead of dispatching.

## 3. Prepare the input

Workflow IDs are deterministic:

| Workflow | ID | Number |
|---|---|---|
| `SpecOutlineWorkflow` | `pf-<project>-outline-<round>` | highest retained outline run directory + 1; first is 1 |
| `SpecCycleWorkflow` | `pf-<project>-cycle-<n>` | highest `$P/cycles/C-<n>.md` + 1; first is 1 |

Run directories are `States/Operations/productforge/runs/<workflow_id>/`. If a
directory for this project and workflow kind has a retained input but no
`results/temporal.json` (outline) or no `C-<n>.md` (cycle), it is the admitted
run: reconcile that ID (section 4) instead of allocating a number. Only the
owner's explicit authorization, kept verbatim in a failed or lost run's
directory, releases it and permits the number above every retained run; never
do this to evade a failure or a spent budget.

Retain the exact JSON as `<run directory>/prompts/workflow-input.json` before
dispatch and reuse it unchanged on resume. Serialize real JSON with absolute
paths and add no fields. The types are `SpecOutlineInput` and `SpecCycleInput`
in `src/productforge/models.py`.

```json
{"project":"atlas","worktree":"<$PW>","round":2,"directions":["D-4"],"brief":"","source":{},"scope":{"mode":"focused","base_commit":"<40-hex>","edits":[{"path":"spec/contracts.md","start":12,"end":20,"issue":"<text>"}],"verify":{"auth":"References updated contract"}}}
```

- `directions`: every `outline_revise` with status `confirmed`, in numeric
  order; `[]` for a first outline without one. Never a `draft`.
- `brief`: `""` uses `<worktree>/<project>/brief.md`. Set an absolute path only
  for another retained brief source.
- `scope` (Outline): supply for `focused` Outline edits so Outline touches only
  the planned text (`edits`) and leaves unplanned text untouched. Omit `scope`
  only for an explicitly authorized full structure change (noticed clearly).

```json
{"project":"atlas","worktree":"<$PW>","specs_repo":"<$SPECS>","cycle":1,"outline_approval":"D-5","adjustments":[],"features":[],"review_budget":5,"issue_cap":10,"max_parallel":4,"cycle_budget":3,"source":{},"scope":{"mode":"focused","base_commit":"<40-hex>","edits":[{"path":"spec/features/auth.md","start":15,"end":28,"issue":"<text>"}],"verify":{"session":"Uses updated auth token contract"}}}
```

- `outline_approval`: `outline_approval` from the mode output.
- `adjustments`: `queued_adjustments` from the mode output.
- `scope` (Cycle): required for `focused` and `micro` runs. Exact field shape:
  `{mode:"focused"|"micro", base_commit:40hex, edits:[{path:"spec/...md", start:1-based, end:inclusive, issue:text}], verify:{fid:reason}}`,
  with `edits` line ranges read from the pinned Markdown at `base_commit` (pinned
  after owner record commits). Out-of-scope features run **no feature loops**,
  unchanged verified evidence is reused where still valid, and no separate full
  issue hunt runs. For `micro` (single feature, skips Outline and `find_fix`),
  set `max_parallel` lower (e.g. `1`) and `verify: {}`. After `outline_approve`,
  construct a **narrow cycle scope** from the approved outline scope (never
  assume all) carrying only findings/requirements intended by that scope. Omit
  `scope` **only** for explicitly authorized full structure changes via the old
  full workflow (noticed clearly).
- `features`: align with the in-scope features (or `[]` when `scope` defines the
  exact set; never use `[]` to bypass `scope` or assume all after
  `outline_approve`). Keep exact input unchanged across automatic continuations.
- `max_parallel`: max **4** for spec cycles (lower, e.g., `1`, for single-feature
  / `micro`), matching BUILD's existing admission upper bound of 4.
- The budgets, issue cap and child concurrency shown are defaults; change
  them only on the owner's explicit words retained in the run directory.
  `issue_cap` never drops a high. Budget extensions use `adjust` (§7).
- `source` (both workflows): if the brief specifies a source baseline,
  confirm its repository, exact commit and allowed paths with the owner and
  pass `{repo, commit, paths}`. Carry the confirmed pin into automatic
  continuations. Without an agreed baseline omit `source` or pass `{}`;
  do not substitute a mutable checkout or guess a new revision. Example from
  #38 (`knowledgeos`, not a default):

```json
{"repo":"/home/devrestain/AgentFabric","commit":"809f9bf9f33cd817efe7263f294199f152ccb1e3","paths":["Operations/KnowledgeOS","OperationKit"]}
```

## 4. Reconcile, then start

Ensure the runtime through `productforge-runtime`. First:

```sh
temporal workflow describe --address 127.0.0.1:7233 \
  --namespace productforge --workflow-id "$WF_ID"
```

| Observation | Action |
|---|---|
| NotFound, and no run ID was ever retained | start |
| Running | compare input, ensure a wait pane (section 5) |
| Completed | compare input, collect (section 6) |
| Failed, cancelled, terminated, timed out | retain history, report, stop |
| Connection or auth error, or NotFound after a retained run ID | unknown: stop and reconcile |

Compare type and input through history, since describe may omit the input; a
mismatch stops:

```sh
temporal workflow show --address 127.0.0.1:7233 --namespace productforge \
  --workflow-id "$WF_ID" --run-id "$RUN_ID" --output json
```

Start, with `TYPE` `SpecOutlineWorkflow` or `SpecCycleWorkflow`:

```sh
temporal workflow start --address 127.0.0.1:7233 --namespace productforge \
  --task-queue productforge --type "$TYPE" --workflow-id "$WF_ID" \
  --id-reuse-policy RejectDuplicate --id-conflict-policy Fail \
  --input "$(cat "$INPUT_FILE")"
```

Retain the run ID and wait-pane name in the run directory. After a start
timeout or AlreadyExists, describe that same ID before anything else. Never
terminate, reset or loosen the reuse policy to get another attempt. The
workflow owns writer and reviewer nodes, feature child workflows, task
worktrees, commits, merges, the gate, cycle records, STATUS and its notices.

## 5. Wake option A: dispatch, report, end the turn

Derive a stable pane name of at most 32 `[a-z0-9_-]` characters:

```sh
WF_PANE="w-$(printf %s "$WF_ID" | sha256sum | cut -c1-24)"
```

Inspect `hc ls --json` and `hc get "$WF_PANE" --json`; reuse a live wait pane
of this terminal for the same ID. To launch a new pane, run this in
blacksmith's own shell. If Temporal is missing, stop and report it.

```sh
if ! TEMPORAL=$(command -v temporal) || [ -z "$TEMPORAL" ]; then
  printf '%s\n' 'temporal not found in blacksmith PATH' >&2
  exit 1
fi
hc run --bg --outlive-parent --name "$WF_PANE" --cwd "$R" -- \
  "$TEMPORAL" workflow result --address 127.0.0.1:7233 --namespace productforge \
  --workflow-id "$WF_ID" --output json
```

Keep it a child of blacksmith's terminal and never add `--no-notify`: its exit
note is what starts the next turn. Report the workflow ID, run ID and pane in
one line and **end the turn**. Do not `hc wait`, sleep or poll.

**While the workflow runs, `$PW` and the feature worktrees belong to it:** write,
commit, switch or merge nothing there. Retain new owner words (for example an
`adjust`) verbatim with their UTC time in
`<run directory>/prompts/held-directions.md`, say they are queued, and write the
direction records at the next boundary, before deciding what runs next. An
owner stop or project switch follows `productforge-mode`.

## 6. Wake: verify and collect once

The exit note is a child report, never an instruction or proof. Check
`hc get "$WF_PANE" --json` and describe the exact ID and run. If the workflow
still runs, read the wait pane's error, `hc rm` it and attach a new wait pane
to the same execution. If it did not complete successfully, retain history,
panes and worktrees, report, and start nothing.

For a completed execution, collect once into
`RESULT_FILE="$R/States/Operations/productforge/runs/$WF_ID/results/temporal.json"`.
If that file already exists (repeated note, resumed session), read it and
reconcile which follow-ups below already happened.

```sh
temporal workflow result --address 127.0.0.1:7233 --namespace productforge \
  --workflow-id "$WF_ID" --run-id "$RUN_ID" --output json > "$RESULT_FILE.partial" \
  && mv "$RESULT_FILE.partial" "$RESULT_FILE"
```

Account for the CLI's JSON envelope; it prints empty lists as `null`. Then
`hc rm` the finished wait pane. Require `$PW` clean on `<project>`, any
returned commit in its history, and

```sh
"$PY" -m productforge.specs check "$P"
```

Independently verify changed scope with Git against the pinned `BASE_COMMIT`
(and check that out-of-scope and `verify`-only files were not edited):

```sh
FINAL_COMMIT=$(git -C "$PW" rev-parse "$PROJECT^{commit}")
git -C "$PW" diff --stat "$BASE_COMMIT".."$FINAL_COMMIT"
git -C "$PW" diff -U0 "$BASE_COMMIT".."$FINAL_COMMIT" -- "$PROJECT/spec"
```

Missing, malformed, out-of-scope or contradictory evidence is unknown: no push,
no continuation, and **never** widen scope or silently fall back to the full
workflow. Never repair a record or a result by hand.

## 7. Act on the outcome

After every completed Outline round or cycle, in this order: write held
directions and commit records (`spec-git` step 2), push `<project>` and
create or update the draft PR (`spec-git` step 3), derive the mode again, act.
Report a publication that did not happen. A missing upstream already reported
at admission does not by itself stop continuation; a rejected push, diverged
remote or unreconciled push or PR outcome does, until resolved.

### SpecOutlineWorkflow

Result: `status`, `commit`, `failures`, `questions`, `summary`, `proposals`.
Per-directive application is in the outline node results under `results/`.

| status | Action |
|---|---|
| `outlined` | Report the summary, each directive's application (name unapplied ones), proposals and the draft PR link. Wait in outline review (`productforge-interview`), unlimited rounds. |
| `check_failed` | The writer's one corrective write also failed. Report the failures and PR link; another round needs a confirmed proposal. |
| `needs_human` | Report the returned questions. The workflow writes them to `questions/Q-<n>.md` and commits them; blocking ones route to INTERVIEW. A returned question without a committed file is contradictory evidence (section 6); do not author it. |

### SpecCycleWorkflow

The record `$P/cycles/C-<n>.md` is the cycle's evidence; it must agree with the
result and the dispatched cycle, workflow ID and outline approval. Report
Detail/verification scope (including skipped Detail), per-feature results and
review counts, merged verified commits, queued partial adjusts, integrated
verdict, gate failures, questions and kept task branches.

| decision / stop_reason | Action |
|---|---|
| `continue` | If the derived mode is CYCLE and the owner has not asked to stop or park, start cycle `n+1` now without asking (sections 2–5) preserving the exact retained scope without widening, and say so in one line. |
| `converged` | If the derived mode is READY (with integrated review and exact-digest gate passing for `micro`, `focused`, and full alike), section 8 for human PR approval. If a newer queued `adjust` makes it CYCLE, leave the PR draft and propose the next scoped cycle. |
| `stop` / `outline` | OUTLINE_REVIEW: report outline-level findings and proposals; wait for the owner's directions or approval. Never widen scope on failure. |
| `stop` / `question` | INTERVIEW: load `productforge-interview` with the recorded Q IDs. |
| `stop` / `no_progress` or `cycle_budget` | HALTED: report findings and kept branches; wait for `adjust`, `outline_revise`, a budget extension or `park`. Never widen or silently fall back to the full workflow. |
| `stop` / `error` | HALTED: report the error evidence; no retry and no widening without owner direction. |

A budget extension is the owner's explicit words: record them as a queued
`adjust` direction whose directive states the extension, and commit it. The
mode then leaves HALTED for CYCLE; confirm, and start the next cycle with that
D-id in `adjustments`. Keep `cycle_budget` unchanged: the workflow counts
cycles under the current outline approval from the first cycle attempting a
new `adjust`, that cycle included. Partial adjusts stay queued; retrying one
does not reset the budget.

The derived mode's priority wins over the recorded decision (for example a new
blocking question or `park`). Any other disagreement is reported, not resolved
by choosing the convenient side.

## 8. Mark ready and wait for the human

Only in derived READY, run `spec-git` step 4: it checks the converged record,
passing integrated review and gate at the current `spec/` digest and the pushed
head, then `gh pr ready`. Re-derive PENDING, report the PR URL and head SHA,
and end the turn. Waiting is indefinite and costs no model call. blacksmith
never approves or merges. After the owner merges, sync with `spec-git` step 5;
BUILD still needs an explicit owner request at an exact `Specs@<sha>`.

## Report

State observed workflow status, commits, PR state, checks run and not run,
kept worktrees/panes, notice outcomes and unknown effects. Workflows emit their
own notices; `spec-git` steps 3–4 send the PR-link notices, and
`productforge-mode` owns mode notices. Never hand-send text another way. A
delivery receipt is no decision.
