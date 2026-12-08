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
| CYCLE / `cycle`, wake after a `continue` decision (legacy/full only) | Cycle | none (section 7) |
| CYCLE / `cycle`, entered from a new proposal or from HALTED | Cycle | required |
| READY / `mark_ready` | none; section 8 | none |

Every other result runs nothing here. OUTLINE_REVIEW / `outline_review` and
INTERVIEW are owner conversations (`productforge-interview`). HALTED reports
and waits. On an approved spec, `productforge-mode` classifies the request
first: detail-level becomes a queued `adjust` and a scoped cycle (`micro` or
`focused`, except a layer-separation `adjust`, which runs as an explicitly
authorized unscoped cycle with `features: [<named features>]`, noticed clearly),
outline-level an `outline_revise` and a scoped Outline round (or
explicitly authorized full workflow with clear notice), and no spec change goes
to `productforge-build`.

### Plan, propose once, and select mode

1. Plan from latest recorded findings (`cycles/C-<n>.md`, `questions/`,
   `decisions/`), the owner request, and exact spec state (`$P/spec/**`).
2. Show a **tiny proposal once** listing `issue → exact edit hunk (existing
   spec/...md, 1-based start–inclusive end) / REQ / AC`, dependent verify-only
   features (`verify`) with reasons, and excluded unrelated findings (report
   only, not a parallel ledger). Do not repeat if the owner already explicitly
   approved that exact execution.
3. Choose the execution mode (`SPEC.md` §5):
   - **`micro`:** single existing feature; skips Outline and `find_fix`; runs
     targeted edit + targeted independent review + structural checks; `verify`
     contains that same single feature.
   - **`focused`:** targeted edits on existing files (`edits`) and/or
     read-only checks (`verify`, which includes edited targets for cycles plus
     dependent features; `focused` verify-only is valid for cycles; Outline
     requires ≥1 edit). Out-of-scope features run no feature loops, no
     separate full issue hunt runs, and unchanged verified evidence is reused
     where still valid. After `outline_approve` on an outline revision or scoped
     outline, build a narrow cycle scope (never assume all).
   - **Full (`scope` omitted):** permitted **only** with explicit owner
     authorization and clear notice — for the **first** outline or **first**
     Detail of a new/undetailed project (new outlines use `layered`), for
     structural additions (new files/features, REQ bands) and full redesigns, or
     for **layered layout migration** (`layout_migration: "layered"` on an
     existing `legacy`/`split` project backed by an owner-confirmed
     `outline_revise` explicitly asking for layered migration, followed after
     `outline_approve` by a **full-mode cycle**). The cycle skips feature loops
     for still-valid passes at an exact deterministic migration when contracts,
     REQ bands, decisions and source evidence still match (SPEC.md §5). Overview,
     background, choice and map description edits alone do not force feature
     loops. Ordinary Detail triggers still apply, and integrated review and the
     readiness gate still run. Moving existing concrete facts from
     `requirements.md` into `details/` is never automatic: after the migration
     converges, propose a queued `adjust` asking for layer separation in the
     named features and run it only on the owner's explicit confirmation as an
     unscoped `SpecCycleWorkflow` with `features: [<named features>]` (`scope`
     omitted), noticed clearly — never as `micro` or `focused` (scoped runs
     forbid creating `details/` files and moving text between files).
   - **Bounded scoped execution:** scoped runs (`micro`/`focused`) are bounded
     within one run (no auto-continuation). Only runs eligible for readiness
     call an integrated reviewer; other runs still report the mechanical gate
     and stay draft. Never widen or silently fall back.

When an old ordered evidence fingerprint no longer matches, do not treat the
current source map or `STATUS.md` as proof of its original inputs. Use retained
`results/temporal-history.json` for the recorded cycle, or report missing proof
and propose the next scoped action. If an owner-authorized recovery supplies a
`results/legacy-evidence-order.json` for that run, the Activity still checks the
old digest and current file set (§5); it never edits a cycle record. A later
integrated Detail finding is not eligible for recovery by changing the order.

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

Retain the exact JSON as `<run directory>/prompts/workflow-input.json` for that
run (reconcile/resume); distinct runs build fresh pinned inputs. Serialize real
JSON with absolute paths and add no fields. The types are `SpecOutlineInput`
and `SpecCycleInput` in `src/productforge/models.py`.

```json
{"project":"atlas","worktree":"<$PW>","round":2,"directions":["D-4"],"brief":"","source":{},"layout_migration":"","scope":{"mode":"focused","base_commit":"0123456789abcdef0123456789abcdef01234567","edits":[{"path":"spec/contracts/index.md","start":12,"end":20,"issue":"Clarify token expiry rule"}],"verify":{}}}
```

- `directions`: every `outline_revise` with status `confirmed`, in numeric
  order; `[]` for a first outline without one. Never a `draft`.
- `brief`: `""` uses `<worktree>/<project>/brief.md`. Set an absolute path only
  for another retained brief source.
- `layout_migration`: `""` (default) or `"layered"`. Allowed **only** in full
  mode (`scope` omitted) on an existing `legacy` or `split` project with an
  owner-confirmed `outline_revise` explicitly requesting layered layout
  migration (explicit owner authorization and clear notice required; refused
  otherwise). A deterministic activity runs `migrate_to_layered` and commits
  `spec(<project>): migrate layout to layered` before the Outline writer pane
  runs. Follow `outline_approve` with a full-mode cycle that reuses eligible
  passes and records their refreshed layered bases.
- `scope` (Outline): for `focused` Outline edits (requires ≥1 edit on existing
  files), Outline touches only planned text. Omit `scope` only for an
  explicitly authorized first outline of a new project, structural
  additions/full changes, or `layout_migration: "layered"` (noticed clearly).

```json
{"project":"atlas","worktree":"<$PW>","specs_repo":"<$SPECS>","cycle":2,"outline_approval":"D-5","adjustments":[],"features":[],"review_budget":5,"issue_cap":10,"max_parallel":4,"cycle_budget":3,"source":{},"scope":{"mode":"focused","base_commit":"0123456789abcdef0123456789abcdef01234567","edits":[{"path":"spec/features/auth/requirements.md","start":15,"end":28,"issue":"Clarify token expiry rule"}],"verify":{"auth":"Edited target","session":"Read-only check against updated auth token contract"}}}
```

Micro cycle example (`max_parallel: 1`, `verify` naming the same single feature as `edits`):

```json
{"project":"atlas","worktree":"<$PW>","specs_repo":"<$SPECS>","cycle":2,"outline_approval":"D-5","adjustments":["D-6"],"features":[],"review_budget":5,"issue_cap":10,"max_parallel":1,"cycle_budget":3,"source":{},"scope":{"mode":"micro","base_commit":"0123456789abcdef0123456789abcdef01234567","edits":[{"path":"spec/features/auth/requirements.md","start":15,"end":28,"issue":"Fix AC-3-1 timeout wording"}],"verify":{"auth":"Verify single micro target"}}}
```

- `outline_approval`: `outline_approval` from the mode output.
- `adjustments`: queued adjust IDs from the mode output. For scoped runs,
  include only directions fully covered by the approved plan, not unrelated
  queue entries. If a direction mixes unrelated changes, confirm a scope for
  the entire direction or leave it queued.
- `scope` (Cycle): required for `focused` and `micro` runs (`SPEC.md` §5):
  `edits` use 1-based inclusive ranges on existing `spec/...md` files at
  `base_commit`, and `verify` includes edited targets plus any read-only
  dependent features (`focused` verify-only with `edits: []` is valid; `micro`
  targets one feature with `verify` containing that same feature). Require a
  prior passing merged SHA for each scoped target. When migration reuse proves
  equivalence, the layered snapshot is the diff baseline; the original verified
  SHA still identifies the pass. Stop if a usable baseline is missing; do not
  switch to full mode without authorization. Omit `scope` only with
  explicit authorization (noticed clearly) for initial verification, full
  structure changes, the post-migration full-mode cycle, or a layer-separation
  `adjust` moving existing
  requirement text into `details/` (with `features: [<named features>]`; never
  run layer separation as `micro` or `focused`).
- `features`: leave `[]` whenever `scope` is supplied; set
  `features: [<named features>]` (with `scope` omitted) for an explicitly
  authorized layer-separation `adjust`.
- `max_parallel`: max **4** for spec cycles (lower, e.g., `1`, for single-feature
  / `micro`), matching BUILD's existing admission upper bound of 4.
- The budgets, issue cap and child concurrency shown are defaults; change
  them only on the owner's explicit words retained in the run directory.
  `issue_cap` never drops a high. Budget extensions use `adjust` (§7).
- `source` (both workflows): if the brief specifies a source baseline,
  confirm its repository, exact commit and allowed paths with the owner and
  pass `{repo, commit, paths}`. Carry the confirmed pin into a follow-up run
  when applicable. Without an agreed baseline omit `source` or pass `{}`;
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
| `continue` | **Legacy/full runs only** (scoped runs never auto-continue): if derived mode is CYCLE and the owner has not asked to stop or park, start cycle `n+1` now without asking (sections 2–5) and say so in one line. |
| `converged` | If derived mode is READY, section 8 for human PR approval. If a queued `adjust` makes it CYCLE, leave the PR draft and propose the next scoped cycle. |
| `stop` / non-review-ready scoped run | Scoped results that are not review-ready stay draft and stop (no integrated model review, no auto-continuation). Report findings, excluded items, and kept branches; wait for owner direction without widening. |
| `stop` / `outline` | OUTLINE_REVIEW: report outline-level findings and proposals; wait for owner directions or approval. Never widen scope on failure. |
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
