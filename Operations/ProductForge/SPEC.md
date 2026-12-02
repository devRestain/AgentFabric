# ProductForge specification

Status: SPEC and BUILD runtimes implemented (`spec_round` with levels and steering, `SpecChangeWorkflow`, macro review, readiness gate, `build_segment`); a first real project end to end is pending. This document is the behavior and architecture contract that ProductForge implements.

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
| Manager | Hermes profile `blacksmith` | Derive the mode, choose and start graphs, write dispatch plans, operate worktrees and panes, report. Never writes product code, specs or approvals, and never discusses spec content: content conversations go to the Dialogue pane. |
| Dialogue (`dialogue`) | Claude Code, Opus 5.5 high; interactive pane the user talks to | Interview: resolve blocking questions and record decisions. Steering: at each spec level boundary explain the draft and record the user's direction verbatim. |
| Whole-spec drafter (`spec_draft_full`) | Antigravity, Gemini 4 Neon xhigh | Write and revise the whole-project draft of level 0 and 1 rounds. |
| Detail drafter (`spec_draft_detail`) | Antigravity, Gemini 4 Neon medium | Write and revise level 2 and requirement-subset drafts; apply lane 1 change deltas. |
| Issue finder (`spec_issue_finder`) | pi, GPT-6.2 Sol high | Find contradictions, gaps and unverifiable criteria. |
| Issue-resolution reviewer (`spec_issue_review`) | Claude Code, Sonnet 5.5 high | Review each round's revision and each lane 1 delta. |
| Spec macro reviewer (`spec_macro_review`) | Claude Code, Opus 5.5 high | Review the integrated spec at its exact digest. |
| Implementers (`build_light`, `build_standard`, `build_complex`) | light: Antigravity Gemini 4 Hydrogen high; standard: Antigravity Neon medium or pi GPT-6.2 Sol high; complex: Antigravity Neon xhigh or pi GPT-6.2 Sol xhigh | Implement assigned tasks in their own worktrees; `build_standard` also resolves integration conflicts. |
| Build reviewers (`build_review_light`, `build_review_complex`) | Claude Code, Sonnet 5.5 high; Claude Code, Opus 5.5 high | Light: review light and standard tasks, and judge acceptance criteria from evidence. Complex: review complex tasks and the integrated multi-task segment. |
| System 1 | TypeSafe System One model Jev (`jev-1.14.0`) through the owner's API key, only as a tool the Manager calls (today: lane intake, `python -m productforge.lanes classify`) | Answer typed questions about the request, requirement titles and cited criteria; code maps the answers to a proposal the user confirms. Not a graph node; generates no text, never decides a gate and never receives target program output. |
| Approver | The user's human GitHub account | Approve specification and implementation PRs. |

The machine GitHub account `IridiumScape` authors branches and PRs and never
approves. A reviewer never reviews its own output; every node runs in a fresh
pane.

### Executor registry and skill binding

`config/executors.json` is the only place these assignments live:

- **Harnesses** declare how to start one CLI: an argv template with
  `{model}`, `{effort}`, `{home}`, `{brief}` and `{agent}`, model aliases,
  allowed efforts, and files or links to write before a launch. Adding a model
  is one alias line; adding a harness is one entry, plus a template file when
  the CLI needs one.
- **Roles** list executors as `<harness>:<model>:<effort>` and the skills the
  role uses (`skills.use`, from `worker-skills/`) and must not use
  (`skills.deny`, names, patterns or `@group`s). A role with two executors
  alternates them over a plan's tasks unless a task pins `harness`.
- **Skill binding:** a role's skills are rendered, with its prohibited list,
  into one role brief that the harness injects into the system prompt (pi
  `--append-system-prompt`, Claude Code `--append-system-prompt-file`, the
  body of an Antigravity custom agent), while the harness's own skill
  discovery is off (pi `--no-skills`, Claude Code `--disable-slash-commands`,
  Antigravity `excludeDefaultComponents` with an explicit tool list). A worker
  therefore always has exactly its role's skills and no other.
- Claude models run in Claude Code, never pi: pi warns that Anthropic
  subscription use from a third-party harness is billed per token as extra
  usage, while Claude Code draws on the plan. Claude Code workers also run
  without MCP servers or project settings (`--strict-mcp-config`,
  `--setting-sources user`) and with only Bash, Read, Edit, Write, Glob and
  Grep.
- pi workers use their own profile directory `Runtimes/productforge/harness/pi`
  (project trust never, built-in tools only, no extensions or MCP, prompt-cache
  warming only while streaming, credentials linked to the owner's pi login).
- `python -m productforge.executors check|install|argv <role>` validates the
  registry, writes the generated files and prints a role's command; the
  Worker writes a role's files before every launch.

The Manager's own settings and skill binding live in
`hermes/blacksmith/config.json`, applied with
`python -m productforge.blacksmith apply` (`blacksmith-profile` skill).

## 3. Modes

One `blacksmith` process runs per machine with one named Hermes session per
project; projects run one at a time. The mode is derived from the specifications
repository and PR state, never stored in the conversation:

| Mode | Condition | Activity |
|---|---|---|
| INTERVIEW | The project has an open blocking question | The Dialogue pane interviews the user; answers become decision records. |
| STEER | The current spec level is finished and has no steering record | The Dialogue pane walks the user through the draft; the user's direction becomes a steering record. Nothing else runs. |
| SPEC | No open blocking question, no pending steering and the spec is not yet submitted | Run `spec_round` for the current level (or the change lane's path), then at the last level the macro spec review and the spec PR. |
| PENDING | The spec PR is open without human approval | Nothing runs; waiting costs no model call. Indefinite. |
| BUILD | The user asks to implement an approved spec at an exact `Specs` commit | Run `build_segment` graphs from dispatch plans until done or blocked. |

Transitions happen at safe boundaries: running loops finish their current
atomic graph before INTERVIEW starts. A spec defect found in BUILD becomes a
blocking question, pauses the affected build and returns to INTERVIEW and SPEC;
the changed spec needs a new approval.

### Spec levels and steering

A new idea starts with an intake interview in the Dialogue pane: the Manager
agrees the project ID with the user and opens the pane, which matures the idea
with the user and writes `States/Operations/productforge/briefs/<project>.md`
(the user's key words verbatim, the agreed summary, out of scope, open
questions); no Specs file is written at intake. The spec then matures in
levels over one whole-project document, written by one writer so the big
picture stays coherent:

| Level | Content | Checks at that level |
|---|---|---|
| 0 Skeleton | Goal, scope, glossary, main flows, the requirement list (title and one-line intent), open points | Coherence only; missing acceptance criteria are not issues yet |
| 1 Behavior | Expected behavior per requirement | Missing flows, contradictions |
| 2 Acceptance | Acceptance criteria, verification methods, edge cases | The readiness gate (§6) |

Each level is one `spec_round` with the level as input; at its end the workflow
commits `<project>/levels/L<n>.md` with the result and digest. When a level
0 or 1 round is ready, the mode becomes STEER: the Manager only opens the Dialogue pane through the
`productforge-interview` skill's steering path and waits. The Dialogue pane
explains the draft in Korean, takes the user's direction and writes
`<project>/steering/S-<n>.md` with `level`, the user's words verbatim and
`next: advance|repeat|finish` (`finish` goes to the macro review and the spec PR). The next round must apply every steering record
of the project and the round reviewer checks that it did. Parallel rounds are
allowed only at level 2 and only along section boundaries the user accepted in
the skeleton; the macro review then reviews the whole. A small new project may
run levels 0–2 in one pass when the user says so.

### Change lanes

Every request to a project that already has an approved spec is classified
into a lane before anything runs:

| Lane | When | Path |
|---|---|---|
| 0 Spec unchanged | Existing acceptance criteria already define the wanted behavior (a bug), or observable behavior does not change (refactor, dependencies) | No spec work: BUILD from the approved `Specs@<sha>` citing the acceptance criteria, usually one task with checks and review |
| 1 Small spec change | A few acceptance criteria are added or changed | `<project>/changes/CR-<n>.md` holds only the delta; one write and one review, no issue loop or macro review; the readiness gate covers the touched requirements; small spec PR; then BUILD |
| 2 Feature | New requirements | Levels 1–2 on the affected sections only; macro review of the changed sections and their neighbors |
| 3 New or major | New project or large redesign | All levels with steering |

The Manager proposes the lane with its reasons through the System 1 tool: Jev
answers Noul questions (does observable behavior change; do existing criteria
already define it; is a new requirement needed) over the request and the cited
requirement texts, and code maps the answers to a lane with a truth table. An
unsettled answer (between 0.3 and 0.7) proposes the next larger lane or asks
the user. The user confirms the lane in one line. Any spec change still needs
the human approval. A run that turns out larger than its lane (for example a
lane 0 build that finds a spec defect) escalates to the next lane.

## 4. Specifications repository

`Vaults/Specs` is a separate Git repository, conceptually part of AgentFabric
and owned by ProductForge.

```text
Vaults/Specs/
  AGENTS.md                 layout, ID rules, Git via the spec-git skill
  <project>/spec/           normative behavior: requirements, acceptance, verification
  <project>/questions/Q-<n>.md   one question per file
  <project>/decisions/ADR-<n>.md decision records cited by the spec
  <project>/steering/S-<n>.md    the user's direction at a level boundary, verbatim
  <project>/changes/CR-<n>.md    a lane 1–2 change request, its lane decision and delta
  <project>/levels/L<n>.md       result and digest of the latest round at level n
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

`draft` → `find_issues` (`spec_issue_finder`) → `revise` → `review`
(`spec_issue_review`) → route. `draft` and `revise` use `spec_draft_full` for a
whole-project level 0 or 1 round (no requirement subset) and
`spec_draft_detail` otherwise. Routes:

- `pass` → `ready` for macro review;
- `fail` with rounds remaining → `find_issues`;
- `fail` with the round budget spent → `budget_exhausted` (default budget 2);
- any node result with `needs_human: true` → `needs_human`, after the node has
  written the question file.

Parallel `spec_round` runs are partitioned by requirement group, one writer per
file, each in its own Specs task worktree. After merging them,
`spec_macro_review` reviews the integrated spec at its exact digest before the PR.

### build_segment

Input: the approved `Specs` commit, the target, and a Manager-written
`DispatchPlan`:

```json
{"spec": "Specs@<sha>", "max_parallel": 2,
 "tasks": [{"id": "T1", "req": ["REQ-3"], "ac": ["AC-3-1"], "scope": ["src/x/"],
            "executor": "build_standard", "depends_on": [], "check": "make test"}]}
```

`run_workers` (one Activity launching the plan's panes and waiting with
`hc wait --children all`) → `integrate` (conflicts go to `build_standard`) →
`checks` → `review` (per task: `build_review_light`, or `build_review_complex`
for complex tasks) → `macro_review` (`build_review_complex`, integrated) →
`eval` (code runs every command criterion and records the output as evidence; `build_review_light` judges every cited AC from that evidence and may re-run a Verify command) → route: `pass`, `remaining_work` (Manager
writes a new plan for the next segment) or `needs_spec` (question file).
Each task names a build role (`build_light`, `build_standard`,
`build_complex`) and optionally a `harness`; nothing else about executors is
chosen in a plan. A plan may hold a single
task (lanes 0 and 1); a single-task segment skips `macro_review` because the
per-task review already covers the whole change, and `eval` maps only the
cited acceptance criteria.

## 6. Spec readiness gate

A spec may be submitted for approval only when all hold:

1. no open blocking question;
2. every requirement has acceptance criteria with a command-checkable or
   observable verification method;
3. no open high-severity issue from the issue finder;
4. the macro reviewer passed the exact integrated digest (for a lane 1 change,
   the round reviewer's pass on the exact digest takes its place).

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
