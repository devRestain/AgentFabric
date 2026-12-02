---
name: productforge-build
description: Run approved ProductForge BUILD work, including single-task lane 0 fixes, through a validated DispatchPlan and BuildSegmentWorkflow, collect evidence, and route to an implementation PR, a next segment or INTERVIEW.
---

# ProductForge Build

Read ProductForge `AGENTS.md`, `SPEC.md` sections 2–3, 5, 7 and 9–11,
`config/runtime-binding.json` and `config/executors.json`. Load
`productforge-mode`, `productforge-runtime`, `spec-git`, the target's Git
procedure and `hc --skill`. The Manager writes dispatch data and serializes
returned questions; implementers write product code and spec writers write
specs. Never approve or merge PRs, resolve product conflicts by hand, generate
workflow code or run the graph's provider nodes manually.

## 1. Admit an approved pin and choose the plan

Start only in derived BUILD mode with the user's implementation request.
Through `spec-git` verify the human approval at the exact reviewed commit,
the owner-merged PR and that the requested full 40-hex `Specs@<sha>` is on
Specs `main`. Sync through that skill; merged state or a bot verdict alone
does not establish approval. Preserve this pin throughout the segment.
Open blocking questions or pending PRs return to `productforge-mode`.

Retain the user-confirmed lane and its reasons under `SPEC.md` section 3.
For **lane 0**, existing approved ACs already define the requested fix, or
observable behavior stays unchanged (refactor/dependencies). Use one task,
`max_parallel: 1`, and cite the existing REQ/ACs with checks and review; no
spec edits or spec approval cycle is needed. A missing criterion or spec
defect leaves lane 0 through `needs_spec`, never by inventing acceptance.
Other lanes enter BUILD only after their spec changes have human approval.
For a larger build, partition into scoped tasks with explicit dependencies;
avoid concurrent writers to the same file.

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
{"spec":"Specs@<40-hex sha>","project":"atlas","lane":0,"segment":1,
 "max_parallel":1,"path":["bin"],"check":"make test",
 "tasks":[{"id":"T1","goal":"Fix the behavior defined by the cited criterion",
 "req":["REQ-3"],"ac":["AC-3-1"],"scope":["src/x/","tests/test_x.py"],
 "executor":"build_standard","depends_on":[],"check":"make test"}]}
```

Lane is 0–3, segment positive and parallelism 1–4. Task IDs are unique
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
 "target":{"kind":"agentfabric|external","repo":"<absolute target repo>",
 "integration_worktree":"<absolute prepared checkout>",
 "integration_branch":"<prepared branch>","task_branch_prefix":"<prefix>",
 "worktree_root":"<absolute root>"}}
```

Replace `plan` with the validated full object and select one target kind.
Record the integration HEAD and exact input. Retain `INPUT_FILE`, `RUN_ID`,
result path and pane identity in the run record; never interpolate user prose
as shell code or silently overwrite an already dispatched plan/input.

## 3. Reconcile, start and wait

Set `WF_ID=pf-$PROJECT-build-s$SEGMENT`. Use `productforge-spec` steps 2–3's
reconciliation: describe that exact ID, compare any existing execution's
type and start-event input through history, reattach if running or collect
if completed. Only confirmed NotFound permits a first start. Failed,
cancelled, timed-out or unknown executions retain their history/effects;
do not disguise a retry as a new segment. Start with the retained JSON:

```sh
temporal workflow start --address 127.0.0.1:7233 --namespace productforge \
  --task-queue productforge --type BuildSegmentWorkflow --workflow-id "$WF_ID" \
  --id-reuse-policy RejectDuplicate --id-conflict-policy Fail \
  --input "$(cat "$INPUT_FILE")"
```

Retain the returned run ID; reconcile an uncertain start against this same
ID/input. Choose a deterministic wait-pane name of at most 32 `[a-z0-9_-]`
characters; inspect `hc ls`, `hc get` and retained results before launch:

```sh
hc run --bg --no-notify --outlive-parent --name "$WF_PANE" --cwd "$R" -- \
  temporal workflow result --address 127.0.0.1:7233 --namespace productforge \
  --workflow-id "$WF_ID" --run-id "$RUN_ID" --output json
hc wait "$WF_PANE" --timeout 20
```

Handle `reason: message`, then wait again; a timeout stays on the same wait.
Do not poll or infer completion from provider screens. The workflow owns
worker scheduling, task worktrees/commits, conflict resolution by a pi pane,
checks, Sonnet task reviews, Opus macro review and AC evaluation. A one-task
plan skips only macro review; checks, task review and evaluation still run.
Code runs every command criterion and records the evidence; the Sonnet eval
reviewer judges every cited AC. System 1 is not used in BUILD.

After successful completion collect once into an absolute `RESULT_FILE`
under this run's `results/`, following the CLI-envelope handling in
`productforge-spec`:

```sh
temporal workflow result --address 127.0.0.1:7233 --namespace productforge \
  --workflow-id "$WF_ID" --run-id "$RUN_ID" --output json > "$RESULT_FILE"
```

## 4. Read evidence and route at the boundary

Require a valid result with `status`, `segment`, `integration_head`, `tasks`,
`checks`, `acceptance`, `findings`, `questions` and Korean `summary`. Compare
segment/input, actual integration HEAD, task commits and changed paths with
the plan. Inspect check exits, scope violations, review findings and per-AC
evidence under the run's `evidence/`. Missing or contradictory evidence is
unknown; it cannot authorize publication. Process returned questions even
when status claims pass.

- **pass:** require clean integration, all checks zero, all applicable reviews
  passed, every cited AC met and no unresolved scope violation or blocking
  question. For AgentFabric finish `branch-flow` steps 4–6 for unit checks,
  required Sites follow-up, work-branch→stream integration, full checks and
  configured-upstream push/PR to `main`. For external targets push/open or
  update the implementation PR under their rules. Cite `Specs@<sha>`, REQ
  IDs, checks and acceptance evidence. Enter PENDING and wait for human
  approval/merge. After observing that merge, sync with the target Git
  procedure; have a designated writer record implemented status and the
  implementation PR/commit evidence through a separate `spec-git` Specs PR.
  A segment pass or open implementation PR alone is not implemented status.
- **remaining_work:** retain the integrated work and findings. Write a finite
  next plan with incremented segment, the same approved pin and only remaining
  work/ACs; validate and dispatch that new segment. Reconcile failed checks,
  unresolved merges and scope findings before proceeding; never override a
  review or retry an unknown effect. If findings need a spec decision, use
  `needs_spec` instead.
- **needs_spec:** preserve partial code and evidence, admit no further affected
  segment and let in-flight atomic graphs reach their safe boundary. Serialize
  returned questions through `productforge-spec` step 4's Q allocation,
  deduplication and metadata format in the Specs integration checkout; commit
  only those question files through `spec-git`. Preserve the returned blocking
  flag; if no usable blocking question exists, report the inconsistency rather
  than inventing one. Derive INTERVIEW and open `productforge-interview`.
  Changed specs go through SPEC and fresh human approval before a new BUILD pin.

No workflow pushes or opens PRs. The Manager never approves or merges.
Report the pin, lane/segment, commits, PR URLs, checks and unknowns, remaining
worktrees/panes and actual notice outcomes. Notices use the existing outbox
and Korean templates; receipts are not decisions. Clean up only finished
panes and clean, integrated worktrees this dispatch created, through the
owning Git skill; retain partial work and unknown effects for reconciliation.
