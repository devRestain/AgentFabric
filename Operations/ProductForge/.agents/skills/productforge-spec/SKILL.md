---
name: productforge-spec
description: Dispatch level-aware spec rounds, lane-1 SpecChangeWorkflow or lane-2 focused rounds and macro review, hand steering to Dialogue, and publish only exact-digest readiness-gated Specs PRs.
---

# ProductForge Spec

Read ProductForge `SPEC.md` sections 3–11, `AGENTS.md`,
`hermes/blacksmith/SOUL.md`, `config/runtime-binding.json`,
`config/executors.json`, and the separate `Vaults/Specs/AGENTS.md`. Load
`productforge-mode`, `productforge-runtime`, `spec-git` and `hc --skill`.
Start only in derived SPEC mode. Stop if the package, registered workflows,
required skill or executor is missing; do not write replacement code or
hand-run the graph. The Manager never edits `<project>/spec/**` or discusses
spec content; route every content conversation to the Dialogue pane through
`productforge-interview`. Only `SpecRoundWorkflow` writes/commits level
records; STATUS remains a derived summary under Specs rules. Verify installed
inputs support `SpecRoundInput.level` and `SpecMacroReviewInput.focus` before
dispatch; an older registered workflow without those fields is insufficient.

## Select the level or confirmed change path

Use `productforge-mode`'s `level` and `next_action`, plus its retained
user-confirmed lane/CR when changing an approved spec. Never infer human
scope or direction. For a new project or confirmed lane 3, explicitly admit
level 0, preserving prior records for a redesign. Only an explicit user
request for a small one-pass spec starts directly at level 2 (the input's
compatibility default); do not accidentally omit level on a staged project.

| Level | Writer/reviewer scope |
|---|---|
| 0 | Whole-project skeleton: goal, scope, glossary, flows, requirement titles/intent, open points. Coherence; missing ACs are not issues. |
| 1 | Expected behavior per requirement; missing flows and contradictions. |
| 2 | ACs, Verify methods and edge cases; readiness applies before submission. |

Levels 0–1 use one writer over the whole-project document. Level-2 parallelism
is permitted only on section boundaries the user accepted in the skeleton,
with disjoint files. Supply every `<project>/steering/S-<n>.md` to all writer
and reviewer nodes in their input brief. Require review evidence
`steering_applied: [{"directive":"S-<n>/D<k>","applied":true,"note":"..."}]`
covering every directive; any false or missing application blocks readiness.
The registered workflow owns enforcement, not a Manager self-review.

After each level, integrate its scoped result and workflow-committed level
record, then derive mode again. A ready level 0 or 1 with no newer steering
record for that level enters STEER: open only `productforge-interview`'s
steering path and wait. Advance/repeat resumes at the derived level; `finish` or level 2 ready selects
`macro_review_and_pr` (step 5). A finished early level is not a readiness pass;
finish still needs all submission checks. Never auto-advance past steering.

For **lane 2**, use the confirmed CR's related requirement IDs to restrict
`SpecRoundInput.requirements` at levels 1–2. Keep that scope in each brief,
including allowed spec files and the CR: the writer fills its Delta and marks
it applied when the change is applied. Coordinate one writer for that shared
CR. At the level-1 boundary use Dialogue steering as above. Pass changed REQ
IDs as `SpecMacroReviewInput.focus` in step 5; review the changed sections and
neighbors. Lane 1 uses the separate path below instead of rounds/macro.

## 1. Prepare a finite dispatch batch

Use `spec-git` steps 0–2 to preflight/sync the separate Specs repository,
open the persistent `<project>` branch/integration checkout, and open task
branches `wt/<project>/<task>` under
`Tmp/worktrees/Vaults/Specs/wt/<project>/<task>/`. Do not use monorepo streams
in Specs. Respect held/dirty worktrees and configured remote/upstream guards.
Reattach only to worktrees proven to belong to this retained dispatch;
unrelated leftovers remain a conflict under `spec-git`.

At levels permitting partitioning, use requirement groups with disjoint spec
files, one writer per file, stable REQ/AC IDs and explicit dependencies. Tasks
sharing a file run in separate batches after integration, never concurrently.
The full scope and file ownership belong in the task's brief; input has no
extra scope field. Store the user's intent/brief at a retained absolute path
readable by the task and all provider nodes; never synthesize missing human
decisions. Record each task's base commit, allowed files, brief path/revision,
requirement labels/IDs, level, all steering revisions, worktree and round
budget (default 2). Include workflow-owned `<project>/levels/L<level>.md`
in the expected changed paths; serialize its integration across parallel tasks.
Tell writers to use Markdown files under `<project>/spec/`, requirement
headings exactly `## REQ-<n>: <title>`, acceptance bullets
`- AC-<n>-<m>: <criterion>`, and an indented `  - Verify: ...` bullet for each
AC containing a backticked command with expected result or an observable
behavior. These are the gate's level-2/submission input formats; do not
require AC/Verify coverage at skeleton/behavior levels.

Use ProductForge-owned files under
`States/Operations/productforge/runs/<workflow_id>/{prompts,results}/` for
dispatch inputs and evidence. Keep a stable cycle identifier for this admitted
batch; for example `spec-<project>-<task>-<cycle>` and
`macro-<project>-<cycle>`. Save the exact IDs and inputs before dispatch.
Restarts reuse them; timestamps generated on resume would defeat deduplication.
A genuinely revised task/budget or changed macro input gets a newly admitted
cycle, never an automatic new ID to evade a failed or spent run.

## 2. Reconcile, then start one SpecRoundWorkflow per task

Ensure the runtime via `productforge-runtime`. For each planned ID first use:

```sh
temporal workflow describe --address 127.0.0.1:7233 \
  --namespace productforge --workflow-id "$WF_ID"
```

Compare an existing execution's type and input with the retained task. Running
means reattach; completed means collect its result. Failed, cancelled,
terminated or timed-out means retain the history and report/reconcile, not
restart under a new ID. Only a confirmed NotFound permits a first start;
connection/authentication errors mean unknown. An ID/input mismatch stops.
For an existing execution, read its start-event input from history rather
than assuming that describe includes the input:

```sh
temporal workflow show --address 127.0.0.1:7233 --namespace productforge \
  --workflow-id "$WF_ID" --run-id "$RUN_ID" --output json
```

Use this one-argument input shape, substituting validated values and absolute
paths. Serialize actual JSON, preserving strings and escaping; do not paste
untrusted text into shell code. Do not add fields to the workflow contract.

```json
{"project":"atlas","task":"requirements","worktree":"<absolute task worktree>","brief":"<absolute brief file>","requirements":["REQ-1"],"budget":2,"level":2}
```

```sh
temporal workflow start --address 127.0.0.1:7233 --namespace productforge \
  --task-queue productforge --type SpecRoundWorkflow --workflow-id "$WF_ID" \
  --id-reuse-policy RejectDuplicate --id-conflict-policy Fail --input '<json>'
```

Retain its run ID. If start times out or returns AlreadyExists, describe that
same ID and compare inputs before doing anything else. Never terminate a live
execution, reset history or loosen reuse policy to obtain another attempt.
The registered `spec_round` graph owns
`draft → find_issues → revise → review → route`, retries and the budget.
The roles and their executors come from `config/executors.json` (drafts:
`spec_draft_full`/`spec_draft_detail`, issues: `spec_issue_finder`, review:
`spec_issue_review`); fresh interactive provider panes, their skill briefs and
result-schema validation are Activity responsibilities.
Activities commit writer edits under `<project>/spec` after each writer node
as `spec(<project>): <node> r<round>`, skipping unchanged trees. Do not start
the same provider nodes manually or duplicate these commits. At completion
`SpecRoundWorkflow` alone commits `<project>/levels/L<level>.md` with
flat front matter `level`, `result` (`ready|budget_exhausted|needs_human`),
`digest` (`sha256:<hex>`), `workflow_id` and ISO-8601 UTC datetime `date`;
an optional Korean summary follows. A repeated level overwrites its record
while Git preserves history. Validate it against the result, input and spec
digest; never repair it by hand. Steering dates must be newer than this
record for mode derivation to consume them.

## 3. Wait without polling

Assign a deterministic wait-pane name per workflow, at most 32 characters
from `[a-z0-9_-]`; use a retained hash-based name if necessary. Reconcile
`hc ls`, `hc get` and any existing result before starting a wait pane:

```sh
hc run --bg --no-notify --outlive-parent --name "$WF_PANE" --cwd "$R" -- \
  temporal workflow result --address 127.0.0.1:7233 --namespace productforge \
  --workflow-id "$WF_ID" --run-id "$RUN_ID" --output json
hc wait "$WF_PANE" --timeout 20
```

The pane blocks in Temporal; it is not a provider and costs no model call.
On `reason: message`, handle the message, then wait again; on timeout, remain
attached to the same wait. This is result collection, not a Manager-owned
semantic retry loop. Never sleep, repeatedly call describe/result to poll,
or infer workflow completion from a provider's screen/status. A failed wait
client can be replaced after checking its exit and the same execution; that
does not authorize a new workflow. Once the wait finishes, inspect its exit,
the actual Temporal result and the referenced result files. For a successfully
completed execution, collect its now-immediate result once into a retained
file (not as a polling operation):

```sh
temporal workflow result --address 127.0.0.1:7233 --namespace productforge \
  --workflow-id "$WF_ID" --run-id "$RUN_ID" --output json > "$RESULT_FILE"
```

`RESULT_FILE` is an absolute file under that workflow's `results/`. Require
successful command exit and inspect the decoded workflow result, accounting
for the CLI's JSON envelope; terminal prose alone is not validated node
evidence. The temporal CLI prints empty result lists (`questions`,
`gate.failures`) as `null`; treat `null` there as an empty list. Remove only finished wait panes this dispatch created after evidence
is retained.

The SpecRoundWorkflow output is:

```json
{"status":"ready|budget_exhausted|needs_human","round":1,"commit":"<sha>","open_high_issues":0,"questions":[{"requirement":"REQ-1","text":"<question>","blocking":true,"raised_by":"spec_writer"}],"summary":"<prose>","results_dir":"<absolute path>"}
```

Check field types, recognized status, budget/round, result provenance and that
the returned commit exists in the assigned task history. Read actual changed
paths and final issue/review evidence. Missing, malformed or contradictory
results are unknown and stop integration/publication; the Manager must not
invent a passing result or repair provider prose into gate evidence.

## 4. Handle the ending at the graph boundary

- **ready:** require a clean task checkout with only assigned paths changed;
  integrate its exact commit through `spec-git` step 3. Send authored merge
  conflicts back to a spec writer; the Manager never resolves spec prose.
  Preserve issue/review/steering evidence and derive mode as above: early
  levels hand off to STEER; level 2 or finish is eligible for macro review,
  never automatic publication.
- **budget_exhausted:** retain the worktree, commit, issue list, consumed
  rounds and results directory. Report them and ask the user whether to revise
  scope/inputs, authorize another explicit budget, or stop. No extra round,
  replacement workflow, PR or silent escalation while awaiting that decision.
- **needs_human:** retain/integrate the completed task's scoped committed work
  through `spec-git` where it can be integrated cleanly; preserve unresolved
  tasks/conflicts. Admit no further batch or macro review. Let other in-flight
  atomic graphs reach their safe boundary before INTERVIEW. Write returned
  questions in the project integration checkout as below, then derive the
  mode again and load `productforge-interview`.

Graph nodes return questions in JSON and never write question files. The
Manager serializes them after integration for these registered workflows.
This metadata-only assignment does not permit specification-text edits.
Allocate positive, project-local
Q numbers serially after inspecting current and historical IDs; never reuse a
retired number. Retain a mapping from workflow/question index to Q ID in the
run record, reconcile it and existing files before retrying the write, and
deduplicate the same returned question. Use exactly these required metadata
fields, with YAML-safe text and the question in the body:

```yaml
---
blocking: true
requirement: REQ-1
raised_by: spec_writer
status: open
answer: null
---
<the returned question text>
```

Preserve the returned `blocking` boolean. A nonblocking question by itself
does not force INTERVIEW; if `needs_human` has no usable blocking question,
report the inconsistency for user resolution rather than inventing one.
Explicitly commit only the numbered question files through `spec-git`'s
convention. Handle returned questions on any ending before the next gate;
an open blocking question overrides a claimed ready result.

## 5. Macro-review the integrated project

After all required tasks are ready/integrated, no unresolved effect or blocking
question remains, and the project checkout is clean, reconcile IDs, ADR
citations and derived STATUS through the designated writer in `spec-git`.
Preserve workflow-owned level records unchanged.
Complete all such commits before macro review. Run only agreed spec checks.
Derive `open_high_issues` from the retained final issue evidence across tasks;
unknown evidence is never zero. Record the integrated HEAD, Git tree SHA and
remote main/project tips as required by `spec-git` steps 4–5.

Start or reattach to one `SpecMacroReviewWorkflow` by the same reconciliation
and wait procedure, with task queue/namespace `productforge` and input:

```json
{"project":"atlas","worktree":"<absolute project integration worktree>","open_high_issues":0,"focus":[]}
```

For lane 2 replace empty `focus` with the changed REQ IDs, for example
`["REQ-3"]`; an empty list is the ordinary whole-project review.

```sh
temporal workflow start --address 127.0.0.1:7233 --namespace productforge \
  --task-queue productforge --type SpecMacroReviewWorkflow \
  --workflow-id "$MACRO_ID" --id-reuse-policy RejectDuplicate \
  --id-conflict-policy Fail --input '<json>'
```

The workflow computes `productforge.gate.spec_digest`, obtains an independent
Opus `macro_review` echoing that digest, and calls `productforge.gate.check`.
Its output has `verdict`, `digest` (`sha256:...`), `commit`, `findings`,
`gate: {ready, failures}` and `ready_for_pr`. The spec-files digest differs
from the Git tree SHA; retain both, never substitute one for the other.
Require `ready_for_pr: true`, `verdict: pass`, `gate.ready: true`, no gate
failures, valid exact-digest review evidence, and `commit` equal to the still
clean integration HEAD. The four gate conditions are no open blocking Q,
REQ/AC/Verify coverage, zero open high issues and independent macro pass at
the current spec digest. Any change after review, including a metadata or
STATUS commit, invalidates the reviewed commit pin and needs review again.

A failed macro/gate is reported with its findings; a blocking question goes
to INTERVIEW, and spec corrections go to a newly scoped registered SPEC run.
Do not manually iterate reviews, override the gate or publish a partial pass.

## Lane 1: one delta write and review

Require the confirmed `<project>/changes/CR-<n>.md` from
`productforge-mode`. Prepare an isolated Specs task checkout through
`spec-git`, containing that committed CR and all steering records. Scope the
writer to the CR's related spec sections and its Delta/status. Reconcile,
start and collect using steps 2–3's same ID/input guards and wait procedure,
replacing type/input with:

```json
{"project":"atlas","change":"CR-1","worktree":"<absolute task worktree>","budget":1}
```

```sh
temporal workflow start --address 127.0.0.1:7233 --namespace productforge \
  --task-queue productforge --type SpecChangeWorkflow --workflow-id "$WF_ID" \
  --id-reuse-policy RejectDuplicate --id-conflict-policy Fail --input '<json>'
```

Verify installed registration explicitly; an older runtime listing other
workflows is not evidence this one exists. The workflow owns `apply_change`
(spec writer applies the delta, fills `## Delta`, sets `status: applied`) →
`change_review` (round reviewer at the exact digest) → readiness gate with
that review as the macro record. No issue loop, extra round or separate
Opus macro workflow runs on this path. Its result is:

```json
{"status":"ready_for_pr|not_ready|needs_human","digest":"sha256:...","gate":{},"summary":"..."}
```

Require `ready_for_pr`, a passing gate and independent review evidence at the
same unchanged spec digest, applied CR, clean scoped checkout and resolvable
commits. Integrate only through `spec-git`; check that integration preserved
the reviewed spec digest and retain the integrated commit/tree pins. A changed
digest invalidates the review; do not claim a pass or silently rerun a spent
budget. `not_ready` retains findings for a newly authorized scope/budget;
`needs_human` routes to Dialogue with its retained evidence (serialize any
returned blocking questions through step 4). Missing usable question evidence
is an inconsistency, never permission to invent one. Only this lane's
registered review-as-macro gate result replaces step 5's Opus evidence when
publishing the small spec PR in step 6. BUILD still waits for fresh human
approval/merge and the explicit implementation request.

## 6. Publish and enter PENDING

Only with that complete, unchanged pass execute `spec-git` step 5: recheck
remote identity, existing upstream, unchanged remote tips, clean tree and
exact commit/tree/spec digest evidence; push only the project branch and
open/update its direct PR to `main` in `devRestain/SpecHub`. Missing upstream,
remote movement, rejected/unknown push or uncertain PR creation must be
reconciled as that skill specifies; never force, create an upstream or blindly
repeat effects. Include `Specs@<sha>`, scope, both digests, review/gate evidence
and actual checks in the PR. The machine account never approves or merges.

Re-derive PENDING, report the PR URL and exact reviewed SHA, then stop running
work. Apply `spec-git` step 7 only to clean, fully integrated worktrees/task
branches created by this dispatch after all their workflows/panes are done;
preserve partial or unknown work for recovery. Waiting is indefinite and
costs no model call. After the owner merges,
verify current human approval and sync through `spec-git` step 6; BUILD still
needs the user's explicit request at an exact approved commit. Report remaining
worktrees/panes, checks not run, actual notices and all unknown effects without
claiming readiness from STATUS or a delivery receipt.
