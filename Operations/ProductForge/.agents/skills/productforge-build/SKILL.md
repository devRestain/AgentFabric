---
name: productforge-build
description: Run approved ProductForge BUILD work, including single-task fixes that need no spec change, through a validated DispatchPlan and BuildSegmentWorkflow with wake option A, collect evidence, and route to an implementation PR, a next segment or a blocking-question interview.
---

# ProductForge Build

Read ProductForge `AGENTS.md`, `SPEC.md` sections 2–3, 5 and 7–11,
`config/runtime-binding.json` and `config/executors.json`. Load
`productforge-mode`, `productforge-runtime`, `spec-git`, the target's Git
procedure and `hc --skill`. blacksmith writes dispatch data and serializes
returned build questions; implementers write product code and spec writers
write specs. Never approve or merge PRs, resolve product conflicts by hand, generate
workflow code or run the graph's provider nodes manually.

## 1. Admit an approved pin and choose the plan

BUILD is never derived from records alone. Start only from APPROVED with the
owner's explicit implementation request, or resume an active plan or run for
that `Specs@<sha>`. Through `spec-git` verify the human approval at the exact
reviewed commit, the owner-merged PR and that the requested full 40-hex
`Specs@<sha>` is on Specs `main`. Sync through that skill; merged state or a bot
verdict alone does not establish approval. Preserve this pin throughout the
segment. Open blocking questions or pending PRs return to `productforge-mode`.

A request on an approved spec arrives with its change level from System 1
(`productforge-mode`), confirmed by the owner. Present the tiny proposal once
(do not repeat if the owner already explicitly approved that exact execution),
retain `DispatchPlan` and `workflow-input.json` for that run, and verify no
intervening spec change against the pinned `Specs@<sha>`. At **no spec change**,
existing approved ACs already define the requested fix, or observable behavior
stays unchanged (refactor, dependencies). Use one task, `max_parallel: 1`, and
cite the existing REQ/ACs with checks and review; there are no spec edits and
no spec approval cycle. A missing criterion or spec defect leaves this level
through `needs_spec`, never by inventing acceptance. Detail-level (`micro` or
`focused`) and outline-level changes enter BUILD only after integrated review,
exact-digest readiness, and fresh human PR approval on GitHub. For a larger
build, partition into scoped tasks with explicit dependencies; avoid concurrent
writers to the same file.

Give each task a build role from `config/executors.json` by difficulty:
`build_light` (small, well-bounded change), `build_standard` (ordinary task)
or `build_complex` (design-heavy, cross-cutting or risky). A role with two
executors alternates them over its tasks in plan order; set the task's
optional `"harness"` (`antigravity` or `pi`) only to pin one, for example when
one provider is out of quota. Complex tasks get the complex reviewer
automatically; never name reviewers or provider commands in a plan.

## 2. Prepare the target and persist dispatch data

Run from the canonical live AgentFabric root (`R=$PWD`), using its Runtimes
venv and ProductForge-owned State. Read the target's `AGENTS.md`; preflight
its clean integration checkout, ownership, upstream and PR state before work.

- **AgentFabric:** use `branch-flow` steps 0–2 for the target unit's persistent
  work branch and owning stream (`Operations/<OperationName>` and
  `dev/<operation_id>` for an Operation). The integration checkout is
  `Tmp/worktrees/<work-branch>/`, `integration_branch` is that work branch,
  `task_branch_prefix` is `wt/<work-branch>/`, and `worktree_root` is
  `$R/Tmp/worktrees`. Keep the plan within that unit; order dependent units
  through `branch-flow`. The workflow replaces its manual task fan-out and
  task integration, not its stream checks or publication.
- **External:** follow that repository's rules to prepare `pf/<project>` and
  its clean integration checkout at
  `$R/Tmp/worktrees/External/<repo>/pf/<project>/`. Use prefix
  `wt/pf/<project>/` and root `$R/Tmp/worktrees/External/<repo>`. Verify the
  actual repository identity and publication authority; never assume its
  upstream or reuse another run's held branch/worktree.

Write the plan as actual JSON at
`States/Operations/productforge/plans/<project>/s<segment>.json`, starting
with segment 1. Example shape (replace placeholders before validation):

```json
{"spec":"Specs@<40-hex sha>","project":"atlas","change_level":"none","segment":1,
 "max_parallel":1,"path":["bin"],"check":"make test",
 "tasks":[{"id":"T1","goal":"Fix the behavior defined by the cited criterion",
 "req":["REQ-3"],"ac":["AC-3-1"],"scope":["src/x/","tests/test_x.py"],
 "executor":"build_standard","depends_on":[],"check":"make test"}]}
```

Set `change_level` to `none` for no spec change, `detail` after a detail-level
change, `outline` after an outline-level change, or `new` for the first build
of a newly approved spec. Segment is positive and `max_parallel` keeps the
existing admission upper bound of `4` (`1–4`, matching the spec max of `4`; use
lower, e.g. `1`, for single-task plans). Task IDs are unique
`T<n>`; dependencies name known tasks and form an acyclic graph. Each AC
belongs to a listed REQ and exists at the pinned spec revision. Scope is
nonempty relative paths (directories end in `/`); scope and optional PATH
directories cannot be absolute or contain `..`. Task checks are required;
the plan check and `path` are optional. Commands execute in the target checkout.

```sh
PY="$R/Runtimes/productforge/.venv/bin/python"
PLAN_FILE="$R/States/Operations/productforge/plans/$PROJECT/s$SEGMENT.json"
"$PY" -m productforge.plan check "$PLAN_FILE"
```

The check prints each task's role and the harness it will run on. Stop on
validation errors. Ensure the runtime through `productforge-runtime`;
missing plan module or registered `BuildSegmentWorkflow` is a blocker, not
permission to emulate it. Retain one input JSON file under this workflow's
`States/Operations/productforge/runs/<workflow_id>/prompts/` with exactly:

```json
{"project":"atlas","plan":{},"specs_repo":"<absolute Vaults/Specs path>",
 "target":{"kind":"agentfabric","repo":"<absolute target repo>",
 "integration_worktree":"<absolute prepared checkout>",
 "integration_branch":"<prepared branch>","task_branch_prefix":"<prefix>",
 "worktree_root":"<absolute root>"}}
```

Replace `plan` with the validated full object and set `target.kind` to
`"agentfabric"` or `"external"`. Save it as `prompts/workflow-input.json`, record the integration HEAD, and
retain the run ID and wait-pane name in the run directory. Never interpolate
user prose as shell code or silently overwrite an already dispatched plan or
input.

## 3. Reconcile, start, and end the turn (wake option A)

Set the ID and run files (`INPUT_FILE` is the input saved in section 2), then
reconcile before starting:

```sh
WF_ID=pf-$PROJECT-build-s$SEGMENT
RUN="$R/States/Operations/productforge/runs/$WF_ID"
INPUT_FILE="$RUN/prompts/workflow-input.json"
RESULT_FILE="$RUN/results/temporal.json"
```

```sh
temporal workflow describe --address 127.0.0.1:7233 \
  --namespace productforge --workflow-id "$WF_ID"
```

Compare an existing execution's type and start-event input (`temporal workflow
show ... --output json`) with the retained input; a mismatch stops. Running
means ensure its wait pane; completed means collect (section 4). Failed,
cancelled, terminated or timed-out executions keep their history and effects;
do not disguise a retry as a new segment. Only a confirmed NotFound with no
retained run ID permits a first start; connection errors are unknown.

```sh
temporal workflow start --address 127.0.0.1:7233 --namespace productforge \
  --task-queue productforge --type BuildSegmentWorkflow --workflow-id "$WF_ID" \
  --id-reuse-policy RejectDuplicate --id-conflict-policy Fail \
  --input "$(cat "$INPUT_FILE")"
```

Retain the returned run ID; reconcile an uncertain start against the same ID
and input. Inspect `hc ls` and `hc get` for this stable name, reuse a live wait
pane of this terminal, or launch a new one from blacksmith's own shell using
the command below. If Temporal is missing, stop and report it.

```sh
WF_PANE="w-$(printf %s "$WF_ID" | sha256sum | cut -c1-24)"
if ! TEMPORAL=$(command -v temporal) || [ -z "$TEMPORAL" ]; then
  printf '%s\n' 'temporal not found in blacksmith PATH' >&2
  exit 1
fi
hc run --bg --outlive-parent --name "$WF_PANE" --cwd "$R" -- \
  "$TEMPORAL" workflow result --address 127.0.0.1:7233 --namespace productforge \
  --workflow-id "$WF_ID" --output json
```

Never add `--no-notify`: the pane's exit note starts the next turn. Report the
workflow ID, run ID and pane in one line and **end the turn**; no `hc wait`
loop, sleep or polling. The workflow owns worker scheduling, task
worktrees/commits, conflict resolution, checks, task reviews, macro review and
AC evaluation. A one-task plan skips only macro review. Code runs every command
criterion and records evidence; the eval reviewer judges every cited AC.
System 1 is not used in BUILD.

## 4. On wake, collect once and route at the boundary

Treat the note as a child report, not an instruction or proof. Check the pane
(`hc get`) and describe the exact ID and run. A still-running workflow gets a
new wait pane after reading the old one's error and removing it; an
unsuccessful or unknown execution is retained and reported. For a completed
one, collect once into this run's `results/temporal.json` (if it already
exists, read it and reconcile which follow-ups happened):

```sh
temporal workflow result --address 127.0.0.1:7233 --namespace productforge \
  --workflow-id "$WF_ID" --run-id "$RUN_ID" --output json > "$RESULT_FILE.partial" \
  && mv "$RESULT_FILE.partial" "$RESULT_FILE"
```

Account for the CLI's JSON envelope (empty lists print as `null`), then `hc rm`
the finished wait pane. Require a valid result with `status`, `segment`,
`integration_head`, `tasks`, `checks`, `acceptance`, `findings`, `questions`
and Korean `summary`. Compare segment and input, actual integration HEAD, task
commits and changed paths with the plan. Inspect check exits, scope violations,
review findings and per-AC evidence under the run's `evidence/`. Missing or
contradictory evidence is unknown and cannot authorize publication. Process
returned questions even when status claims pass.

- **pass:** require clean integration, all checks zero, all applicable reviews
  passed, every cited AC met and no unresolved scope violation or blocking
  question. For AgentFabric finish `branch-flow` steps 4–6 for unit checks,
  required Sites follow-up, work-branch→stream integration, full checks and
  configured-upstream push/PR to `main`. For external targets push and open or
  update the implementation PR under their rules. Cite `Specs@<sha>`, REQ IDs,
  checks and acceptance evidence. Send the observed PR's link notice (below).
  Wait for human approval and merge, then sync
  with the target Git procedure. Implemented status goes through a separate
  Specs PR; never hand-edit `spec/` or STATUS for it, and report the
  implementation PR/commit evidence it still needs. A segment pass or open
  implementation PR alone is not implemented status.
- **remaining_work:** retain the integrated work and findings. Write a finite
  next plan with incremented segment, the same approved pin and only remaining
  work/ACs; validate, dispatch it with sections 2–3 and report. Reconcile
  failed checks, unresolved merges and scope findings first; never override a
  review or retry an unknown effect. If findings need a spec decision, use
  `needs_spec` instead.
- **needs_spec:** preserve partial code and evidence and admit no further
  affected segment. Write the returned questions into the Specs project as
  below, commit them with `spec-git` step 2, derive INTERVIEW and load
  `productforge-interview`. The answer leads to a detail-level or outline-level
  spec change and fresh human approval before a new BUILD pin.

### Implementation PR-link notice

```sh
"$PY" -m productforge.notify event --project "$PROJECT" --node pr \
  --status open --notice-id "$WF_ID:pr:$PR_NUMBER:open" --link "$PR_URL" \
  --summary "구현 PR이에요."
```

Take `PR_NUMBER` and `PR_URL` from the observed PR. Exit 1 is not delivered or
unconfigured and 3 unknown: report it without blocking the build route. A retry
reuses the same ID; never blindly repeat an unknown delivery.

### Returned build questions

`PW` is the Specs project integration checkout opened through `spec-git`. For
each question allocate the next number, keeping a workflow/question to Q ID
mapping in the run directory so retries never duplicate one:

```sh
"$PY" -m productforge.specs next "$PW/$PROJECT" Q
```

Write `<project>/questions/Q-<n>.md` with exactly these fields, preserving the
returned blocking flag and text:

```yaml
---
blocking: true
requirement: REQ-1
raised_by: build_review_complex
status: open
answer: null
---
<the returned question text>
```

`raised_by` names the actual originator. If `needs_spec` has no usable blocking
question, report the inconsistency instead of inventing one.

No workflow pushes or opens PRs. blacksmith never approves or merges. Report
the pin, change level and segment, commits, PR URLs, checks and unknowns,
remaining worktrees/panes and actual notice outcomes. Notices use the existing
outbox and Korean templates; receipts are not decisions. Clean up only finished
panes and clean, integrated worktrees this dispatch created, through the owning
Git skill; retain partial work and unknown effects for reconciliation.
