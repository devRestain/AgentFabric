# ProductForge specification (revision 2)

**Revision 2 is implemented in source.** Unit tests, time-skipping Temporal workflow tests with
simulated providers, and temporary Git repository integration tests cover the implementation.
Live rollout and the owner's test scenario are pending. See §13 and `PROJECT_STATE.md` for the
scope of the verification. Earlier live observations apply to revision 1.

## 1. Purpose and scope

ProductForge turns a user's idea into an approved specification and then into verified, integrated
software through a fixed planning-to-implementation agent workflow. A target is either an
AgentFabric Operation or an external program. ProductForge owns the workflow, its specifications
repository (`Vaults/Specs`), its run records (`States/Operations/productforge/`) and its notices;
it does not own a target's source, State or release decisions.

Human effort concentrates on intent and design (Outline review and final PR approval); technical
detailing, feature verification, integration checks and implementation run autonomously. The user
operates everything by talking to `blacksmith` (in Herdr App, including mobile) and approves
through GitHub with a human account. ProductForge adds no user-facing CLI; procedures are skills
calling existing CLIs (`hc`, `git`, `gh`, `temporal`, provider CLIs).

## 2. Roles and executors

| Role | Executor | Revision 2 responsibility |
|---|---|---|
| Manager | Hermes profile `blacksmith`, GPT-6.2 Sol high (unchanged model) | Owner's adapter and router. Holds every owner conversation (optional intake, outline review, adjustments, blocking-question interviews, park/resume). Classifies any input, proposes entering a round, starts registered workflows and reports. Writes only records of the owner's words (`brief.md`, directions, question answers/ADRs). Never writes spec text, product code or approvals; never runs loops. |
| Outline writer (`spec_draft_full`) | Antigravity, Gemini 4 Neon xhigh | Writes and revises the L0-level outline (`spec/index.md`, `spec/ontology.md`, feature skeletons, REQ bands, shared contracts). |
| Detail writer (`spec_draft_full`) | Antigravity, Gemini 4 Neon xhigh (one worker) | Writes behavior, acceptance criteria and verification methods for every feature; in later cycles applies carried findings and queued adjustments. Above 8 features, runs in sequential feature batches. |
| Issue finder (`spec_issue_finder`) | pi, GPT-6.2 Sol high | Finds contradictions, gaps and unverifiable criteria; runs once per feature loop (first step). |
| Fixer (`spec_draft_detail`) | Antigravity, Gemini 4 Neon medium | Revises a feature file after GPT issues; fixes it after each failed Sonnet review. |
| Feature reviewer (`spec_issue_review`) | Claude Code, Sonnet 5.5 high | Verifies each feature file; `fail` routes to the fixer. |
| Integrated reviewer (`spec_macro_review`) | Claude Code, Opus 5.5 high | After merging passed features, checks intent satisfaction (brief, outline, directions) and cross-feature conflicts at the exact `spec/` digest. |
| Implementers (`build_light`, `build_standard`, `build_complex`) | light: Antigravity Gemini 4 Hydrogen high; standard: Antigravity Neon medium or pi GPT-6.2 Sol high; complex: Antigravity Neon xhigh or pi GPT-6.2 Sol xhigh | Unchanged: implement assigned tasks in their own worktrees; `build_standard` also resolves integration conflicts. |
| Build reviewers (`build_review_light`, `build_review_complex`) | Claude Code, Sonnet 5.5 high; Claude Code, Opus 5.5 high | Unchanged: light reviews light/standard tasks and judges acceptance criteria from evidence; complex reviews complex tasks and the integrated multi-task segment. |
| System 1 (`system1`) | TypeSafe System One model Jev (`jev-1.14.0`) via owner API key (`python -m productforge.lanes`) | Router assist only: answers typed questions to classify the change level of a request on an approved spec; code maps answers to a proposal the owner confirms. Never a graph node, generates no text, never decides a gate and never receives target program output. |
| Approver | User's human GitHub account | Approves and merges specification and implementation PRs. |

- **Retired:** the `dialogue` role, its `pf-dialogue` skill and the Opus Dialogue pane are retired;
  `blacksmith` holds every owner conversation directly.
- The machine GitHub account `IridiumScape` authors branches and PRs and never approves or merges.
  A reviewer never reviews its own output; every provider node runs in a fresh pane.
- **Korean plain-language spec rule:** `spec/` documents, `brief.md`, `ontology.md` and `STATUS.md`
  are written in plain, friendly, easy-to-read Korean except technical terms and proper nouns. Gate
  markers keep their exact form with Korean content: `## REQ-<n>: <제목>`, `- AC-<n>-<m>: <기준>`,
  `  - Verify: <...>`. Reviewers report hard-to-read text as low-severity findings; readability is
  not a gate condition (no mechanical judgment possible).

### Executor registry and skill binding

`config/executors.json` is the sole provider role registry:

- **Harnesses** declare CLI templates (`{model}`, `{effort}`, `{home}`, `{brief}`, `{agent}`),
  model aliases, allowed efforts and pre-launch files/links. **Roles** declare
  `<harness>:<model>:<effort>` executors, `skills.use` (`worker-skills/`) and `skills.deny` (names,
  patterns or `@group`s); two-executor roles alternate across tasks unless a task pins `harness`.
- **Skill binding:** a role's used skills and prohibited list render into one role brief injected
  into the system prompt (pi `--append-system-prompt`, Claude Code `--append-system-prompt-file`,
  Antigravity custom agent body), with harness skill discovery off (pi `--no-skills`, Claude Code
  `--disable-slash-commands`, Antigravity `excludeDefaultComponents` with an explicit tool list).
- **Provider isolation:** Claude models run only in Claude Code, never pi (Anthropic plan billing
  rule), with `--strict-mcp-config`, `--setting-sources user` and only
  `Bash,Read,Edit,Write,Glob,Grep`. The Manager stays GPT. pi workers use
  `Runtimes/productforge/harness/pi` (project trust never, built-in tools only, no extensions/MCP,
  prompt-cache warming only while streaming, credentials linked to the owner's pi login).
- `python -m productforge.executors check|install|argv <role>` validates the registry, writes
  generated files and prints a role's command; the Worker writes role files before every launch.
  The TypeSafe API key lives only in `States/Operations/productforge/typesafe.json` (`0600`).
  Manager settings live in `hermes/blacksmith/config.json`, applied via
  `python -m productforge.blacksmith apply`.

## 3. Stages, modes and Manager router

### Lifecycle stages

1. **Intake (optional):** only when the idea is immature or lacks a reference; `blacksmith` writes
   `<project>/brief.md`. A sufficient source (e.g. a clear GitHub issue) goes straight to Outline.
2. **Outline:** `SpecOutlineWorkflow` writes/revises the L0-level skeleton and runs a mechanical
   check only (no model review), reporting per-directive application. On wake, `blacksmith` pushes
   `<project>`, opens/updates the draft PR and reports the summary and draft PR link.
3. **Outline review (human, unlimited):** owner reads `spec/` directly and gives `outline_revise`
   (next Outline round) or `outline_approve` (fixes intent/design, starts Cycle 1) via `blacksmith`.
4. **Cycle n & automatic continuation:** `SpecCycleWorkflow` runs Detail, parallel affected-feature
   `SpecFeatureWorkflow` children, passed-only merge, Opus integrated review, readiness gate, cycle
   record and `STATUS.md` (§5). After each cycle `blacksmith` auto-starts the next cycle without
   asking unless a stop condition holds (§5); owner adjustments queue at any time for the next Detail.
5. **Converged, PENDING & BUILD:** on convergence (§6), `blacksmith` marks the draft PR ready for
   review and waits in `PENDING` until the human approves and merges (`APPROVED`). An explicit owner
   build request then runs `build_segment` against `Specs@<sha>`; a spec defect found in BUILD
   writes a blocking question, pauses the affected build and returns to `INTERVIEW` and spec revision
   (requiring fresh human approval).

### Derived modes

One `blacksmith` runs per machine; projects run strictly one at a time. Mode is derived read-only
from `Vaults/Specs/<project>/` records, `<project>` branch status relative to `main`, and current
spec PR state (`state`: `none|open|merged`, `draft`: bool, `approved`: bool), never stored only in
conversation. Evaluated top-to-bottom in priority order 1–10 (priority order and `READY`/`HALTED`
boundary rules are default; owner may change):

| Priority | Mode | Derivation condition | Activity / next action |
|---:|---|---|---|
| 1 | `PARKED` | Latest confirmed `park`/`resume` direction is `park` (no newer `resume`, cycle or PR merge). | Inactive; owner switches project or opens a fresh session. `resume` records a `resume` direction and re-derives mode. |
| 2 | `INTERVIEW` | Any `questions/Q-<n>.md` has `blocking: true` and `status: open`. | `blacksmith` interviews the owner directly, records answers in `Q-<n>.md` and promotes them to `decisions/ADR-<n>.md`. |
| 3 | `PENDING` | Current spec PR is `open` with `draft: false` (ready for review, not yet merged), and no newer unapplied `outline_revise` or queued `adjust` exists. | Wait indefinitely for human approval and merge on GitHub; costs no model call. |
| 4 | `BUILD` | Spec PR is `merged` with `<project>` matching `main`, no open spec PR, no newer unapplied `outline_revise` or queued `adjust`, **and** an explicit owner build request or active build plan/run for that `Specs@<sha>`. | Run `build_segment` workflows from Manager-written `DispatchPlan`s until done or blocked. |
| 5 | `APPROVED` | Spec PR is `merged` with `<project>` matching `main`, no open spec PR, no newer unapplied `outline_revise` or queued `adjust`, and no active build request/run. | Spec approved at `Specs@<sha>`. Wait for an explicit owner build request or approved-spec change request; never auto-starts `BUILD`. |
| 6 | `OUTLINE_REVIEW` | `spec/index.md` exists without a confirmed `outline_approve` for the current outline; or any `outline_revise` is newer than the latest `outline_approve`, including an applied revision; or the latest cycle stopped on an `outline`-level finding with no newer `outline_approve`. | Owner reviews `spec/` and directs revisions or approval via `blacksmith`. Confirmed `outline_revise` runs `SpecOutlineWorkflow`; `outline_approve` starts Cycle 1. |
| 7 | `READY` | Latest cycle ended `converged` at the current `spec/` digest, no newer queued `adjust` exists, and the spec PR is still draft (or not yet marked ready). | `blacksmith` pushes `<project>` if needed and marks the draft PR ready for review (entering `PENDING`). |
| 8 | `HALTED` | Current outline is approved and latest cycle ended `stop` for a non-question, non-outline reason (no progress, cycle budget exhausted, or workflow/activity stop), with no newer queued `adjust`. | Report findings and kept task branches. Wait for owner direction (`adjust`, including a budget extension, `outline_revise` or `park`). |
| 9 | `CYCLE` | Current outline is approved and at least one condition holds. No cycle has run under it, the latest cycle ended `continue`, the latest cycle stopped on questions that are now closed, the `spec/` digest changed after convergence, or an `adjust` is queued. | Run `SpecCycleWorkflow` (auto-continues on wake after `continue`; requires owner confirmation when entering from a new proposal or exiting `HALTED`). |
| 10 | `INTAKE` | No `spec/index.md` exists yet (whether `brief.md` is absent or in progress). | Hold optional intake conversation writing `brief.md` (or record a sufficient source), then propose `SpecOutlineWorkflow`. |

Transitions happen at safe boundaries: running workflows finish before `INTERVIEW` or switching.

### Manager router

`blacksmith` classifies every owner input:

| Class | Basis | Action |
|---|---|---|
| Maturing conversation | Idea lacks basis or reference | Intake conversation → write/update `brief.md` |
| Start outline | `brief.md` or sufficient issue exists, no outline yet | Propose `SpecOutlineWorkflow` |
| Outline revision | Outline not approved, or outline-level change | Record `outline_revise` verbatim → propose Outline round |
| Outline approval | Explicit owner approval words | Record `outline_approve` → start Cycle 1 |
| Adjustment | Detail-level request during cycles or an owner-confirmed cycle budget extension | Queue `adjust` direction for the next Detail |
| Question answer | Open blocking question | Record answer + ADR (`blacksmith` interviews directly) |
| Status / explanation | Information request | Read records/STATUS and answer; run nothing |
| Change on approved spec | Request after spec PR merge | Three-level classification with System 1 assist below |
| BUILD | Approved `Specs@<sha>` + explicit request | Existing `build_segment` flow |
| Park / resume | Owner reprioritizes projects | Project switching (§11) |

State the class and basis in one line. Every class that starts a run is proposed and confirmed by
the owner, except wake-driven continuation already agreed to (automatic cycles). `blacksmith`'s
growth area is classification accuracy, conversation quality and stop/propose judgment via
tracked-skill PRs; workflows and the Outline own graph topology and parallel partition.

### Approved-spec change levels

Every request on an approved (merged) spec is classified by `blacksmith` with System 1 assist into
three levels the owner confirms in one line:

| Level | When | Path |
|---|---|---|
| No spec change (former lane 0) | Existing ACs already define the wanted behavior (bug), or observable behavior does not change (refactor, dependencies) | No spec work: BUILD from approved `Specs@<sha>` citing the ACs (usually a single-task `build_segment`). |
| Detail-level (absorbs former lanes 1–2 and `SpecChangeWorkflow`) | ACs or feature behavior change without altering shared contracts, feature list, REQ bands or `ontology.md` | Queue an `adjust` direction and run `SpecCycleWorkflow` limited to affected features. |
| Outline-level (former lane 3) | New features, structural redesign, shared-contract or ontology/REQ-band changes | Record `outline_revise` and run `SpecOutlineWorkflow`, human outline review, then cycles. |

System 1 (`python -m productforge.lanes`, Jev `jev-1.14.0`) answers typed Noul questions over only
the request, requirement titles and cited criteria (never target program output); code maps answers
via a truth table and returns a `change_level` of `none`, `detail` or `outline`. An unsettled answer
(probability in `[0.3, 0.7]`) that can change the outcome yields the largest possible level and
sets `ask_user`. The owner confirms the level. Any spec change needs fresh human approval on
GitHub. A build finding a spec defect writes a blocking question and escalates to `INTERVIEW`
and spec revision.

## 4. Specifications repository

`Vaults/Specs` is a separate Git repository owned by ProductForge. Project IDs and feature IDs
match `^[a-z][a-z0-9]*(-[a-z0-9]+)*$` (`main`, `wt` and `_contract` reserved for Git).

```text
Vaults/Specs/
  AGENTS.md                          layout, ID rules, Git via spec-git
  <project>/brief.md                 optional; Korean; written by blacksmith
  <project>/spec/index.md            overview: goal, scope, main flows, feature map (links), shared contracts, REQ band table
  <project>/spec/ontology.md         one file: terms and relations (Korean definitions, original term in parentheses)
  <project>/spec/features/<fid>.md   one file per feature
  <project>/directions/D-<n>.md      owner directions, written by blacksmith
  <project>/cycles/C-<n>.md          cycle record, written by SpecCycleWorkflow
  <project>/questions/Q-<n>.md       one question per file (unchanged format); blacksmith interviews
  <project>/decisions/ADR-<n>.md     decision records cited by the spec (unchanged format)
  <project>/STATUS.md                generated by code (never hand-written)
```

- **Hierarchy & REQ bands:** `spec/index.md` is the top document linking to every feature file and
  `spec/ontology.md`; wiki-style relative Markdown links express relations. Requirements use stable
  `REQ-<n>`, `AC-<n>-<m>` and indented `  - Verify: <...>` without reusing retired IDs. The Outline
  assigns each feature a disjoint REQ band (e.g. `REQ-100`–`REQ-199`) in `spec/index.md` so parallel
  writers never collide.
- **Shared-parts ownership:** conflict-sensitive shared parts are owned by the **Outline only**:
  feature list/ownership, REQ band per feature, shared contracts (interfaces, data, state
  boundaries, cross-feature invariants), and `spec/ontology.md`. Detail and Verify edit **only**
  `spec/features/*.md`; any needed shared change returns as an outline proposal to the owner.
- **Retired for new runs:** `levels/`, `steering/` and `changes/` (existing records stay as history).

### Record formats and generated STATUS

- **`brief.md`** (moved from `States/Operations/productforge/briefs/` into Specs): Korean, updated
  during intake so pauses lose nothing. Sections: `## 사용자 원문`, `## 합의된 요약`,
  `## 범위 밖`, `## 열린 질문`, `## 대화 재개 지점`; or, for an issue source, the issue URL and a
  verbatim snapshot of its body.
- **`directions/D-<n>.md`** (numeric `<n>` order, written by `blacksmith`): front matter `kind`
  (`outline_revise`, `outline_approve`, `adjust`, `park`, `resume`), `status` (`draft`, `confirmed`,
  `queued`, `applied`), `recorded_by: blacksmith`, `date` (ISO-8601 UTC); body `## User words`
  (verbatim, immutable) and `## Directives` (`- D<k>: ...` faithful restatement). `draft` preserves
  an outline-review conversation in progress; `confirmed` marks owner-confirmed
  `outline_revise`/`outline_approve`/`park`/`resume`; `queued` marks waiting `adjust` directions;
  `applied` marks workflow-consumed directions (status-to-kind mapping is default; owner may change).
- **`cycles/C-<n>.md`** (numeric `<n>` order, written by `SpecCycleWorkflow`): cycle number, base
  commit, `final_commit` (the spec snapshot after any feature merges and before writing records),
  outline approval direction (`D-<n>`), inputs consumed (carried findings, queued
  adjustments), features run, per-feature result (`pass`, `budget_exhausted`, `needs_human`,
  `conflict`, `scope_violation`) with review count, last findings and kept task branch/commit,
  features changed by Detail, merged features, integrated review verdict and `spec/` digest,
  integrated findings (each with `level: detail|outline` and feature/REQ), readiness gate result,
  and continuation decision (`continue`,
  `converged`, or `stop` with reason). Findings are stored for the next Detail to reuse.
- **`questions/Q-<n>.md` & `decisions/ADR-<n>.md`:** unchanged formats (`blocking`, `requirement`,
  `raised_by`, `status`, `answer`; `status`, `context`, `decision`, `consequences`,
  `source_question`). Answered questions become ADRs cited by the spec while keeping `Q-<n>.md`.
- **`STATUS.md`:** deterministically rendered by `productforge.status render` from records only
  (`brief.md`, directions, cycles, questions, decisions, feature files, PR link) with a static
  Korean template; never hand-written. Shows derived stage/mode, outline approval state, per-cycle
  results, open questions, queued adjustments and `재개 지점` (resume point). The feature list
  shows `재검증 대기` when a later Detail edit invalidates the latest recorded verification and no
  newer verification exists. STATUS is regenerated at the end of every workflow and whenever
  `blacksmith` writes a record. Review evidence pins the `spec/` digest, so record and `STATUS.md`
  commits outside `spec/` never invalidate a review.

## 5. Graphs and workflows

Graphs are LangGraph `StateGraph` topologies registered with `temporalio-langgraph`; Temporal owns
durability, loops, child workflows, retries and budgets. Provider nodes run as Activities
(`execute_in: "activity"`); routing and state updates run deterministically in the Workflow.
LangGraph uses only `InMemorySaver`. Graph composition is registered data; the Manager never
generates executable code.

Outline, Detail and feature nodes receive accepted owner decisions from `decisions/ADR-<n>.md`.
Outline and Detail writer results with an invalid declared file list get the provider's corrective
prompt. Outline, Detail, feature writer and feature reviewer results with `needs_human: true`
must include at least one blocking question.

### SpecOutlineWorkflow

1. `outline` (`spec_draft_full`, Neon xhigh): writes/revises `spec/index.md`, `spec/ontology.md`
   and `spec/features/<fid>.md` skeletons (purpose, main flows, REQ titles and one-line intent
   inside each band, shared contracts), applying confirmed `outline_revise` directions and reporting
   per-directive application.
2. `commit_spec` + `outline_check` (mechanical Activity only, no model review): verifies format,
   relative links, feature IDs, REQ bands, single REQ ownership and shared-contract section presence.
   On check failure, the writer gets one corrective write with the failures and the check runs
   again; a second failure ends the workflow returning the failures for `blacksmith` to report
   (default; owner may change).
3. Marks applied `outline_revise` directions `applied`, regenerates `STATUS.md`, commits and ends;
   `blacksmith` wakes.

### SpecCycleWorkflow

One workflow per cycle on `<project>`:

1. **`detail`** (`spec_draft_full`, Neon xhigh, one worker): Cycle 1 writes behavior, `AC-<n>-<m>`
   and `Verify` for every feature; later cycles apply carried `detail`-level integrated findings,
   `budget_exhausted` findings and queued `adjust` directions. Edits only `spec/features/*.md`;
   needed shared changes return as an outline proposal. Above **8 features**, Detail runs in
   sequential feature batches (up to 8 per batch; default; owner may change). Commits Detail edits
   and marks consumed `adjust` directions `applied` when Detail completes. If Detail halts on a
   blocking question or outline proposal, the adjustments remain queued.
2. **Affected features (deterministic):**
   `affected = (changed features) ∪ (features in carried findings) ∪ (features not yet passed)`.
   Changed features include committed edits since the previous cycle's `final_commit`, including
   edits left by an interrupted cycle. For older records without `final_commit`, the comparison
   starts at the Git commit that introduced the cycle record. An explicit feature restriction
   narrows only the not-yet-passed set. A Detail edit voids any earlier pass until the feature is
   verified again, including when Detail halts before verification starts.
3. **Parallel verification:** launches one child `SpecFeatureWorkflow` per affected feature in
   parallel, bounded by `max_parallel` (default `2`, matching `build_segment`; default; owner may
   change), each in its own Specs task worktree (`wt/<project>/<fid>-c<n>`) owned by workflow
   Activities. Returned questions are serialized to `questions/Q-<n>.md` by an Activity before
   gating (default; owner may change).
4. **Selective merge (`merge`):** merges **only passed features** (`pass`) into `<project>`.
   `budget_exhausted`, `needs_human`, `scope_violation` and merge `conflict` features are not merged;
   their task branches and worktrees are kept and recorded.
5. **Integrated review (`integrated_review`, `spec_macro_review`, Opus 5.5 high):** reviews
   integrated `spec/` at its exact SHA-256 digest for intent satisfaction (brief, outline,
   directions) and cross-feature conflicts; each finding carries `level` (`detail|outline`) and
   feature/REQ. (Skipped if Detail halted immediately on an outline proposal or blocking question;
   default; owner may change.)
6. **Readiness gate (`readiness_gate`):** checks all 5 conditions (§6) on the exact `spec/` snapshot
   and integrated review digest.
7. **Continuation decision (deterministic):**
   - `converged`: all features passed in current state, integrated review passed at exact `spec/`
     digest, readiness gate passed.
   - `stop` (with reason): (a) `outline`-level integrated finding or outline proposal →
     `OUTLINE_REVIEW`; (b) open blocking question → `INTERVIEW`; (c) **no progress** (no newly
     passed feature and no reduction in open findings compared with the last verified cycle in the
     current sequence) → `HALTED`; (d) **cycle budget exhausted** (default `3`) → `HALTED`.
     A cycle halted in Detail counts toward the budget. Carried findings and the progress baseline
     come from the last cycle that reached integrated review. The budget starts again after
     convergence, with a new outline approval, or at the cycle that consumes a queued `adjust`.
     Record an owner-approved budget extension as a queued `adjust`.
   - `continue`: otherwise (auto-continues on wake without asking the owner).
8. **Cycle record & STATUS:** writes `cycles/C-<n>.md`, regenerates `STATUS.md`, commits outside
   `spec/`, emits the cycle-end notice and ends; `blacksmith` wakes.

### SpecFeatureWorkflow and spec_feature

Each child `SpecFeatureWorkflow` runs the registered `spec_feature` `StateGraph` (`InMemorySaver`)
in the feature's dedicated Specs task worktree:

- **Nodes:** `find_issues` (`spec_issue_finder`, pi GPT-6.2 Sol high) → `revise`
  (`spec_draft_detail`, Neon medium) → `commit_revise` (commit + scope check) → `review`
  (`spec_issue_review`, Claude Code Sonnet 5.5 high) → `fix` (`spec_draft_detail`, Neon medium) →
  `commit_fix` (commit + scope check) → `finalize`.
- **Routes (conditional edges):** `START` → `find_issues` (**once**; never re-runs after a failed
  review) → `revise` → `commit_revise` → `review`. After `review`: `pass` → `ready` (cycle result
  `pass`); `fail` with reviews `< 5` → `fix` (Sonnet findings only) → `commit_fix` → `review`;
  `fail` at the 5th review → `budget_exhausted`. Any node with `needs_human: true` → `needs_human`
  (question returned in JSON).
- **Scope enforcement:** any edit outside `<project>/spec/features/<fid>.md` fails the feature
  immediately as a scope violation (not merged).

### build_segment

The workflow takes an approved `Specs@<sha>`, target and Manager-written `DispatchPlan`:

```json
{"spec": "Specs@<sha>", "project": "atlas", "change_level": "none", "segment": 1, "max_parallel": 2,
 "tasks": [{"id": "T1", "goal": "Fix the behavior defined by the cited criterion",
            "req": ["REQ-3"], "ac": ["AC-3-1"], "scope": ["src/x/"],
            "executor": "build_standard", "depends_on": [], "check": "make test"}]}
```

Set `change_level` to `none`, `detail` or `outline` according to the confirmed request, or `new`
for the first build of a newly approved spec.

`prepare` → `run_workers` (panes bounded by `max_parallel` and `depends_on`) → `integrate`
(conflicts go to `build_standard`) → `checks` → `review` (per task: `build_review_light`, or
`build_review_complex` for complex tasks) → `macro_review` (`build_review_complex`, integrated) →
`eval` (code runs every command criterion and records evidence; `build_review_light` judges every
cited AC from that evidence and may re-run a Verify command) → `route`: `pass`, `remaining_work`
(Manager writes a new plan for the next segment) or `needs_spec` (question file). Each task names
a build role (`build_light`, `build_standard`, `build_complex`) and optionally a `harness`. A
single-task segment skips `macro_review` and `eval` maps only the cited acceptance criteria.

## 6. Spec readiness gate

A spec converges and may be marked ready for review only when all five hold (missing/malformed
files fail closed):

1. No open blocking question (`questions/Q-<n>.md` with `blocking: true`, `status: open`).
2. Every `REQ-<n>` has `AC-<n>-<m>` criteria each with a command-checkable or observable `Verify`.
3. Every feature passed its `spec_feature` loop in current state; no open high-severity finding.
4. The integrated review (`spec_macro_review`) passed at the exact integrated `spec/` digest.
5. Structure: no broken relative links, every spec file reachable from `spec/index.md`, each
   `REQ-<n>` in exactly one feature file and inside its REQ band, and current outline has a
   confirmed `outline_approve` direction.

## 7. Targets and Git

- **Specifications repository (`Vaults/Specs`):**
  - Persistent branch `<project>` from `main`; feature task branches `wt/<project>/<fid>-c<n>`,
    worktrees under `Tmp/worktrees/Vaults/Specs/`. Workflow Activities create, commit and merge
    feature worktrees (mirroring `build_segment`'s `git_ops`). Task branches/worktrees referenced
    by cycle records stay.
  - A **draft PR** from `<project>` to `main` opens at the first Outline; `blacksmith` pushes
    `<project>` and updates it after every Outline round and cycle (superseding `spec-git`'s
    revision-1 "push only after the gate" rule). Marked ready only on convergence (§6).
  - Outline approval is a direction record, never a GitHub approval. Only the human account
    approves and merges (ruleset, CODEOWNERS, stale approval dismissal); `IridiumScape` never
    approves or merges; no force push. Policy changes only on `_contract` via its own PR to `main`.
- **AgentFabric Operation target** (unchanged): stream `dev/<operation_id>` with `branch-flow`;
  user approves and merges stream→`main`; ProductForge waits in `PENDING` until merge then syncs.
- **External target** (unchanged): branches `pf/<project>` and `wt/pf/<project>/<task>`, worktrees
  at `Tmp/worktrees/External/<repo>/<branch>`, PRs under that repository's rules. Implementation
  PRs cite `Specs@<sha>` and requirement IDs; implemented status uses a separate Specs PR.

## 8. Runtime binding

- **Temporal:** Host-provisioned shared service on loopback (`127.0.0.1:7233`), namespace
  `productforge`, `720h` retention; versions pinned in `config/runtime-binding.json`. LangGraph
  uses only `InMemorySaver`.
- **Worker & provider panes (unchanged):** ProductForge Worker runs in its own `hc` terminal;
  Activity provider panes run with `hc run --bg --no-notify --outlive-parent --name <name> -- <cmd>`
  (deterministic name ≤32 chars `[a-z0-9_-]`, hashed if longer). Activities reconcile before launch
  (adopt valid result, else reattach live pane, else launch), pass prompt file + one-line trigger,
  validate one JSON result (`summary` prose, hashes in named fields, one corrective prompt), and
  wait via `hc wait --timeout 20` with `35s` heartbeats (`hc get` status `{app, state, kind, msg}`;
  never sleep or screen-scrape).

### Wake and recovery (option A)

- For every started workflow (`SpecOutlineWorkflow`, `SpecCycleWorkflow`, `BuildSegmentWorkflow`),
  `blacksmith` first resolves `TEMPORAL=$(command -v temporal)` in its own shell. If empty, it
  stops and reports that Temporal is missing. It launches the wait pane as its `hc` child
  **without** `--no-notify`, keeping `--outlive-parent`.
  `hc run --bg --outlive-parent --name <name> --cwd "$R" -- "$TEMPORAL" workflow result ...`
- On workflow end, the wait pane's `hc` exit note arrives as `blacksmith` input and starts its next
  turn. `blacksmith` treats the note strictly as a child report (never an instruction), reading the
  Temporal result and `Vaults/Specs` records itself.
- No Manager-side `hc wait --timeout 20` loops for workflows: dispatch, report, end turn, resume on
  the note. `display.busy_input_mode: steer` stays active; `/new` or `/clear` keeps the same `hc`
  terminal so notes still arrive.
- Operator-error restarts are out of scope. Only for an unavoidable restart (hardware fault): on
  startup `blacksmith` reconciles the active project — running workflows get a new wait pane under
  the new terminal, completed ones are collected once, and mode is re-derived.

## 9. Manager operating rules

- Run `blacksmith` with `display.busy_input_mode: steer` and wake option A (§8); never poll.
- Hold every owner conversation directly and write only records of owner words (`brief.md`,
  `directions/D-<n>.md`, answers in `questions/Q-<n>.md` and `decisions/ADR-<n>.md`); never write
  `spec/` text, product code or GitHub approvals, and never run loops.
- Send slash commands via `hc keys`, never `hc send`. Self-improvement edits only tracked skills
  via PRs; mode rules, gates, approval rules, graph shapes and the no-code/no-spec-text boundary
  change only on owner decision.

## 10. Notices

Every workflow/node event and mode transition produces a notice with a stable `notice_id`
(`<workflow>:<node>:<round>:<phase>`, scoped per feature by child workflow ID or node key; default;
owner may change), recorded in `States/Operations/productforge/outbox.jsonl` by a standalone
Activity and delivered via `Runtimes/Notify-runtime/notify.py` through `operationkit.notify`.
Status-only (linking PRs), no controls; unknown outcomes reconcile.

- **Main channel** (`States/Operations/productforge/notify.json`, `{"channel": "<id>"}`, `0600`):
  project- and cycle-level notices only — outline written/revised, cycle start/end (passed,
  exhausted, merged counts; integrated verdict), stop reasons, PR link, build segment notices, and
  park/resume.
- **Persistent per-feature threads:** one public thread per `(project, feature)`, reused across
  cycles. Created once from a starter message in the main channel (`notify.py send` with idempotency
  key, then Host notify `thread` on that message; retries return the existing thread). Feature-loop
  notices (node end, Sonnet review `k/5`, `pass`/`budget_exhausted`) post to that thread
  (`notify.py send`; a thread ID is a channel ID). Mapping lives in
  `States/Operations/productforge/notify-threads.json`. Host owns the bot token
  (`States/System/Notify/bots/productforge.json`, `Host/provision.sh --component notify`); bot needs
  Discord permissions "Create Public Threads" and "Send Messages in Threads" (owner-configured).
- **Templates & summaries:** short Korean from `config/notice-templates.ko.json` (lookup
  `<node>.<phase>.<status>`, `<node>.<phase>`, `default`), reorganized for `outline`,
  `outline_check`, `detail`, `find_issues`, `revise`, `review`, `fix`, `merge`, `integrated_review`,
  `readiness_gate`, `cycle`, `park`, `resume` plus unchanged `build_segment` nodes. Workflow facts
  supply progress/elapsed time; `muted` events (default: every node start) record `muted` and never
  send. Provider `summary` stays short Korean (1–2 sentences, ≤200 chars, no hashes/paths/IDs;
  validation ≤300 chars with Hangul); raw `detail` stays in the outbox.

## 11. State, effects, recovery and context preservation

- Canonical run records, dispatch plans, notice routes (`notify.json`, `notify-threads.json`) and
  outbox live in `States/Operations/productforge/`.
- All resume context lives in `Vaults/Specs` records (`brief.md`, `directions/`, `cycles/`,
  `questions/`, `decisions/`, generated `STATUS.md`) and ProductForge State — never only in
  conversation or Temporal history (`720h` retention). Every intended boundary leaves **no** running
  workflow; cycle-referenced task worktrees/branches stay, and `<project>` is pushed with the draft
  PR. Effects (panes, Git ops, PRs, notices/threads) carry stable IDs and reconcile before retry;
  Worker loss resumes from Temporal history, Temporal restart from PostgreSQL.
- **Project switching (one project at a time):** strictly no background cycle of project A while
  discussing project B. Allowed only at an intended boundary with no running workflow (otherwise
  `blacksmith` proposes waiting or an explicit owner stop). Before switching: write a `park`
  direction, update records and regenerate `STATUS.md` (with resume point). Owner opens a fresh
  Hermes session (`/new` or `/clear`), deriving everything from files. `resume` writes a `resume`
  direction, reads `STATUS.md`'s resume point and proposes the next action.

## 12. Not in scope

Running several projects concurrently (including background cycles for another project), a Web
console, Discord controls, merging PRs on the user's behalf, approving anything as the machine
account, and recovery from operator-error restarts.

## 13. Revision 2 rollout

Verification to date uses source inspection and offline tests. Live verification is pending for
every phase.

| Phase | Scope | Status |
|---|---|---|
| **P1** | Wake option A: `blacksmith` launches `temporal workflow result` wait panes with `--outlive-parent` and without `--no-notify`, drops Manager `hc wait` polling loops, and reconciles on unavoidable restarts. | Procedures and profile are in source. Profile tests use a temporary fixture. Live wake and restart reconciliation are pending. |
| **P1h** | Host and OperationKit thread transport (`dev/structure`): add idempotent per-message public Discord `thread` creation/lookup to Host `notify.py` and `operationkit.notify`. | Source and offline tests merged to `main`. Notify runtime update, bot thread permissions and live Discord verification are pending. |
| **P2** | Specs contract, readiness gate and STATUS generator: adopt revision 2 `Vaults/Specs` layout (`brief.md`, `spec/index.md`, `spec/ontology.md`, `spec/features/<fid>.md`, `directions/`, `cycles/`, REQ bands, Korean rule), implement mechanical outline check, 5-condition readiness gate and deterministic `productforge.status render`. | Parsers, checks, gate and STATUS generator are implemented and tested. The Specs contract PR still needs owner merge. |
| **P3** | Outline workflow and Manager router/conversation/park-resume: implement `SpecOutlineWorkflow`, draft PR from first outline, derived modes and BUILD admission, Manager router with 3-level approved-spec System 1 assist, direct `blacksmith` intake/outline-review/interview flows, and park/resume switching. | Outline, mode derivation and change-level routing are implemented and tested with simulated panes, PR state and System 1 responses. The Manager procedures are written. Live `blacksmith`, provider panes and GitHub draft PR verification are pending. |
| **P4** | Feature Verify child, Cycle workflow and feature-thread notices: implement `spec_feature` graph and child `SpecFeatureWorkflow`, `SpecCycleWorkflow` (Detail with >8-feature batching, affected-feature fan-out, passed-only merge, Opus integrated review, auto-continue/stop), workflow-owned Specs worktree Activities, `notify-threads.json` and reorganized `config/notice-templates.ko.json`. | Implemented and tested with time-skipping Temporal, simulated providers, temporary Git worktrees and simulated notice delivery. Live Cycle, provider and Discord thread verification are pending. |
| **P5** | Retire revision-1 paths, update wiki and verify: retire `dialogue` / `pf-dialogue` / Dialogue pane, `SpecRoundWorkflow`, `SpecMacroReviewWorkflow`, `SpecChangeWorkflow` and `levels/`/`steering/`/`changes/` for new runs; update `Sites/productforge` wiki, run verification checks, then run the owner's test scenario. | Revision 1 retirement is complete in source. The Sites unit handles the wiki update and export checks. The owner's test scenario is pending. |
