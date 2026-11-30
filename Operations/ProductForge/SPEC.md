# ProductForge specification

Status: SPEC mode runtime implemented (graphs `spec_round`, macro review and
readiness gate on Host Temporal); BUILD mode planned. This document is the
behavior and architecture contract that ProductForge implements. `PROJECT_STATE.md` records what
has been observed. Feasibility observations behind the runtime choices are in
[docs/evidence/2026-11-30-feasibility.md](docs/evidence/2026-11-30-feasibility.md).

## 1. Purpose and scope

ProductForge turns a user's idea into an approved specification and then into
verified, integrated software through a fixed planning-to-implementation agent
workflow. A target is either an AgentFabric Operation or an external program.
ProductForge owns the workflow, its specifications repository, its run records
and its notices; it does not own a target's source, State or release decisions.

The user operates everything by talking to agents (in Herdr App, including
mobile) and approves through GitHub with a human account. ProductForge adds no
user-facing CLI; procedures are skills that call existing CLIs (`hc`, `git`,
`gh`, `temporal`, provider CLIs).

## 2. Roles and executors

| Role | Executor | Responsibility |
|---|---|---|
| Manager | Hermes profile `blacksmith` | Derive the mode, choose and start graphs, write dispatch plans, operate worktrees and panes, report. Never writes product code, specs or approvals. |
| Interviewer | Claude Opus 5.5, interactive pane the user talks to | Resolve open questions with the user; record decisions. |
| Spec writer | Gemini 4 Neon (Antigravity `agy`), interactive pane | Draft and revise specifications. |
| Issue finder | Codex, interactive pane | Find contradictions, gaps and unverifiable criteria. |
| Atomic reviewer | Claude Sonnet 5.5, interactive pane | Review each loop round's result against its inputs. |
| Macro reviewer | Claude Opus 5.5, interactive pane | Review the integrated result (merged spec set or integrated build). |
| Implementer | `pi-worker` template variants (effort tiers), interactive panes | Implement assigned tasks in their own worktrees. |
| System 1 | TypeSafe System One model Jev (`jev-1.14.0`) through the owner's API key, as graph nodes | Answer typed questions to classify, summarize and repair formats. Never decides a gate. |
| Approver | The user's human GitHub account | Approve specification and implementation PRs. |

The machine GitHub account `IridiumScape` authors branches and PRs and never
approves. A reviewer never reviews its own output; every node runs in a fresh
pane.

## 3. Modes

One `blacksmith` process runs per machine with one named Hermes session per
project; projects run one at a time. The mode is derived from the specifications
repository and PR state, never stored in the conversation:

| Mode | Condition | Activity |
|---|---|---|
| INTERVIEW | The project has an open blocking question | Opus pane interviews the user; answers become decision records. |
| SPEC | No open blocking question and the spec is not yet submitted | Run `spec_round` loops, then the macro spec review, then open the spec PR. |
| PENDING | The spec PR is open without human approval | Nothing runs; waiting costs no model call. Indefinite. |
| BUILD | The user asks to implement an approved spec at an exact `Specs` commit | Run `build_segment` graphs from dispatch plans until done or blocked. |

Transitions happen at safe boundaries: running loops finish their current
atomic graph before INTERVIEW starts. A spec defect found in BUILD becomes a
blocking question, pauses the affected build and returns to INTERVIEW and SPEC;
the changed spec needs a new approval.

## 4. Specifications repository

`Vaults/Specs` is a separate Git repository, conceptually part of AgentFabric
and owned by ProductForge.

```text
Vaults/Specs/
  AGENTS.md                 layout, ID rules, Git via the spec-git skill
  <project>/spec/           normative behavior: requirements, acceptance, verification
  <project>/questions/Q-<n>.md   one question per file
  <project>/decisions/ADR-<n>.md decision records cited by the spec
  <project>/STATUS.md       derived summary of the project's spec lifecycle
```

- Requirements carry stable IDs (`REQ-<n>`) with acceptance criteria
  (`AC-<n>-<m>`), each with a verification method checkable by a command or an
  observable behavior.
- A question file records `blocking: true|false`, the related requirement, who
  raised it, and the answer once given. Answered questions move into an ADR.
- Git: work branch `<project>`, task branches `wt/<project>/<task>`, worktrees
  at `Tmp/worktrees/Vaults/Specs/<branch>`; PRs go from `<project>` directly to
  `main`, which requires the human approval (ruleset, CODEOWNERS, stale approval
  dismissal). The `spec-git` skill replaces `branch-flow` there.

## 5. Graphs

Graphs are LangGraph `StateGraph` topologies registered with
`temporalio-langgraph`; Temporal owns durability, loops, retries and budgets.
Provider nodes run as Activities (`execute_in: "activity"`); routing and state
updates run in the Workflow and are deterministic. Graph composition is
registered data; the Manager never generates executable code.

### spec_round

`draft` (Neon) → `find_issues` (Codex) → `revise` (Neon) → `review` (Sonnet) →
route:

- `pass` → `ready` for macro review;
- `fail` with rounds remaining → `find_issues`;
- `fail` with the round budget spent → `budget_exhausted` (default budget 2);
- any node result with `needs_human: true` → `needs_human`, after the node has
  written the question file.

Parallel `spec_round` runs are partitioned by requirement group, one writer per
file, each in its own Specs task worktree. After merging them, the macro
reviewer (Opus) reviews the integrated spec at its exact digest before the PR.

### build_segment

Input: the approved `Specs` commit, the target, and a Manager-written
`DispatchPlan`:

```json
{"spec": "Specs@<sha>", "max_parallel": 2,
 "tasks": [{"id": "T1", "req": ["REQ-3"], "ac": ["AC-3-1"], "scope": ["src/x/"],
            "executor": "pi-worker-high", "depends_on": [], "check": "make test"}]}
```

`run_workers` (one Activity launching the plan's panes and waiting with
`hc wait --children all`) → `integrate` (conflicts go to a pi worker) →
`checks` → `review` (Sonnet, per task) → `macro_review` (Opus, integrated) →
`eval` (map every AC to evidence) → route: `pass`, `remaining_work` (Manager
writes a new plan for the next segment) or `needs_spec` (question file).
Executors are chosen only from the registered list.

## 6. Spec readiness gate

A spec may be submitted for approval only when all hold:

1. no open blocking question;
2. every requirement has acceptance criteria with a command-checkable or
   observable verification method;
3. no open high-severity issue from the issue finder;
4. the macro reviewer passed the exact integrated digest.

## 7. Targets and Git

- AgentFabric Operation target: work on the target's units in its stream
  `dev/<operation_id>` with `branch-flow`; the PR from that stream to `main` is
  approved and merged by the user; ProductForge waits in PENDING until the
  merge and then syncs.
- External target: branches `pf/<project>` and `wt/pf/<project>/<task>`,
  worktrees at `Tmp/worktrees/External/<repo>/<branch>`, PRs under that
  repository's own rules.
- Implementation PRs cite `Specs@<sha>` and the requirement IDs; the spec's
  implemented status is recorded by a separate Specs PR.

## 8. Runtime binding

- Temporal: the Host-provisioned shared service on loopback, ProductForge
  namespace `productforge`; exact SDK, `temporalio-langgraph`, LangGraph and
  Server versions are pinned in the owner binding. LangGraph uses only the
  in-memory checkpointer.
- The ProductForge Worker runs in its own hc terminal; provider panes run with
  `hc run --bg --no-notify --outlive-parent --name <name> -- <command>`.
- Pane names are deterministic per (workflow, node, round) and at most 32
  characters (`[a-z0-9_-]`, hashed when longer). Before launching, an Activity
  reconciles: adopt a valid result file, otherwise reattach to a live pane,
  otherwise launch.
- A node receives its full prompt as a file and a one-line trigger; it writes
  one JSON result validated against the node schema (prose field `summary`,
  hashes in separately named fields); one corrective prompt on invalid output.
- Waiting uses `hc wait --timeout 20` in a loop with Activity heartbeats and a
  35-second heartbeat timeout; never sleep or screen-scrape for status. `hc get`
  status is an object `{app, state, kind, msg}`.

## 9. Manager operating rules

- `blacksmith` runs with `display.busy_input_mode: steer`, so user input during a
  turn steers it without interrupting tool calls.
- Children are launched with `--no-notify` and collected with `hc wait` plus
  result files; a `reason: message` return is processed and waited again.
- Slash commands go through `hc keys`, never `hc send`.
- Self-improvement changes only repository-tracked skills through PRs; mode
  rules, gates, approval and the no-code boundary change only by the user.

## 10. Notices

Every node start and end and every mode change produces a notice with a stable
`notice_id` (`<workflow>:<node>:<round>:<phase>`), recorded in the ProductForge
outbox by a standalone Activity and delivered to Discord through the Host
outbound transport (one ProductForge bot). Notices report status and link PRs;
they offer no controls. Unknown delivery outcomes are reconciled, never blindly
resent.

- Text is short Korean rendered from static templates in
  `config/notice-templates.ko.json` (lookup `<node>.<phase>.<status>`, then
  `<node>.<phase>`, then `default`; `${name}` placeholders filled from the
  project, task, round, translated status and verdict and per-event counts).
  Existing provider nodes write only their `summary` in Korean: 1–2 short sentences,
  at most 200 characters, plain words without hashes, paths or IDs (validation
  allows up to 300 characters and requires a Hangul syllable). End notices show
  this summary on an optional line, normalized and capped at 200 characters;
  raw `detail` stays in the outbox. Workflow facts provide round/budget, node
  step/steps and whole elapsed minutes from Temporal time; static templates own
  the progress bar markers, the elapsed-time forms (under a minute, minutes,
  hours and minutes) and the Korean wording. Round 1 has four steps, later
  rounds three, and macro review plus the readiness gate two; spec round
  endings report rounds used and macro endings the completed steps, both with
  total elapsed time. The outbox intent records the summary and the exact text
  sent. Events listed under `muted` in the same file (by default every node
  start) are recorded in the outbox with outcome `muted` and never sent.

- The Host owns the bot token (`States/System/Notify/bots/productforge.json`,
  provisioned by `Host/provision.sh --component notify`); ProductForge owns the
  route in `States/Operations/productforge/notify.json` (`{"channel": "<id>"}`,
  mode 0600; a thread id is a channel id).
- Delivery runs `Runtimes/Notify-runtime/notify.py send` through
  `operationkit.notify` (`render_notice`, `notice_argv`, `classify`) with the
  `notice_id` as idempotency key; Discord returns the original message for a
  repeated key, so a retried notice does not post twice.

## 11. State, effects and recovery

- Canonical run records and the outbox live in `States/Operations/productforge/`;
  Temporal history is separate.
- Effects are pane launches, Git commits and pushes, PR creation and notices.
  Each carries a stable identity and is reconciled before retry.
- Worker loss resumes from history without re-running completed nodes; Temporal
  service restart resumes from PostgreSQL.

## 12. Not in scope

Running several projects concurrently, a Web console, Discord controls, merging
PRs on the user's behalf, and approving anything as the machine account.
