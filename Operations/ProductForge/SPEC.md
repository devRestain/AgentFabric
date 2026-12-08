# ProductForge specification (revision 2)

**Revision 2 is implemented in source.** See §13 and `PROJECT_STATE.md` for the scope and revision
of observed checks. Earlier runs do not verify the split Outline and scoped feature loop
(#38–#40); their live rollout and validation are separate owner-authorized work.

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
| Manager | Hermes profile `blacksmith`, GPT-6.2 Sol high (unchanged model) | Owner's adapter and router. Holds every owner conversation (optional intake, outline review, adjustments, blocking-question interviews, park/resume). Plans runs from latest recorded findings, owner request and exact spec state (tiny proposal shown once, no repeat if the owner already explicitly approved that exact execution; carries System 1 level confirmation jointly when on an approved spec; reports excluded unrelated findings without a parallel ledger). Commits owner records before pinning `base_commit` and verifying no intervening spec change; retains `workflow-input.json` for that run; never widens or silently falls back; independently verifies scope with Git. Writes only records of the owner's words (`brief.md`, directions, question answers/ADRs). Never writes spec text, product code or approvals; never runs loops. |
| Outline writer (`spec_draft_full`) | Antigravity, Gemini 4 Neon xhigh | Writes or revises the shared outline documents (`index.md`, `map.md`, `choices.md`, `contracts/**`, `background/**`, `ontology.md`) and feature overviews/skeletons (plus `contracts/<name>.md` or `background/<name>.md` only when moving existing shared text; Outline never moves text out of `requirements.md` and never creates `details/`). Under a scoped plan, touches only the planned text; full structure changes and `layout_migration: "layered"` require explicit owner authorization and clear notice. |
| Detail writer (`spec_draft_full`) | Antigravity, Gemini 4 Neon xhigh | Writes detail for one feature in its child workflow. Under `focused` or outline-approval follow-up scope, applies only planned edits and carried findings/requirements intended by the approved scope; in `micro` mode, applies only the targeted single-feature edit. |
| Feature fixer (`spec_feature_fixer`) | pi, GPT-6.2 Sol high | Fixes only supported/open findings within scope (no separate full issue hunt in scoped cycles; `micro` skips `find_fix`). In the explicitly authorized old full workflow, finds issues once and fixes supported ones, then handles open review findings. |
| Feature reviewer (`spec_issue_review`) | Claude Code, Sonnet 5.5 high | Independently judges a feature snapshot without editing it; a failed review within budget routes to the fixer. |
| Integrated reviewer (`spec_macro_review`) | Claude Code, Opus 5.5 high | Checks pinned owner intent and cross-feature conflicts at the exact merged `spec/` digest. |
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
  `  - Verify: <...>`. Reviewers report hard-to-read L1/L2 prose as an advisory, non-blocking
  note only (never as a failing finding); readability is not a gate condition (no mechanical
  judgment possible).

### Executor registry and skill binding

`config/executors.json` is the sole provider role registry:

- **Harnesses** declare CLI templates (`{model}`, `{effort}`, `{home}`, `{brief}`, `{agent}`),
  model aliases, allowed efforts, pre-launch files/links and `max_panes` (§8). **Roles** declare
  `<harness>:<model>:<effort>` executors, `skills.use` (`worker-skills/`) and `skills.deny` (names,
  patterns or `@group`s); two-executor roles alternate across tasks unless a task pins `harness`.
- **Skill binding:** a role's used skills and prohibited list render into one role brief injected
  into the system prompt (pi `--append-system-prompt`, Claude Code `--append-system-prompt-file`,
  Antigravity custom agent body), with harness skill discovery off (pi `--no-skills`, Claude Code
  `--disable-slash-commands`, Antigravity `excludeDefaultComponents` with an explicit tool list).
- **Provider configuration:** Claude models run only in Claude Code, never pi (Anthropic plan billing
  rule), with `--strict-mcp-config`, `--setting-sources user` and only
  `Bash,Read,Edit,Write,Glob,Grep`. The Manager stays GPT. All harnesses use their usual home,
  authentication and generated files in Spec and BUILD. pi uses `Runtimes/productforge/harness/pi`
  (project trust never, built-in tools only, no extensions/MCP, prompt-cache warming only while
  streaming, credentials linked to the owner's pi login) and disables automatic context files
  (`--no-context-files`, including in BUILD).
- `python -m productforge.executors check|install|argv <role>` validates the registry, writes
  generated files and prints a role's command; the Worker writes role files before every launch.
  The TypeSafe API key lives only in `States/Operations/productforge/typesafe.json` (`0600`).
  Manager settings live in `hermes/blacksmith/config.json`, applied via
  `python -m productforge.blacksmith apply`.

## 3. Stages, modes and Manager router

### Lifecycle stages

1. **Intake (optional):** only when the idea is immature or lacks a reference; `blacksmith` writes
   `<project>/brief.md`. A sufficient source (e.g. a clear GitHub issue) goes straight to Outline.
2. **Outline:** `SpecOutlineWorkflow` writes/revises the §4 layout and runs a mechanical
   check only (no model review), reporting per-directive application. Under a scoped plan
   (at least one edit in existing files), Outline touches **only planned text**; the first outline
   of a new/undetailed project and structural additions/full changes require explicit owner
   authorization and clear notice via the old full workflow. On wake, `blacksmith` pushes
   `<project>`, opens/updates the draft PR, independently verifies scope with Git, and reports the
   summary and draft PR link.
3. **Outline review (human, unlimited):** owner reads `spec/` directly and gives `outline_revise`
   (next Outline round) or `outline_approve` via `blacksmith`. The first Detail of a
   new/undetailed project may use the full workflow with explicit owner authorization; an
   `outline_approve` follow-up after an outline revision or scoped outline uses its own narrow
   cycle scope rather than assuming all features.
4. **Cycle n & continuation:** `SpecCycleWorkflow` runs feature children within `scope` (skipping
   out-of-scope features, reusing unchanged verified evidence where still valid) or full mode when
   explicitly authorized, and merges exact verified commits. Scoped runs (`focused`/`micro`) are
   **bounded within one run** with **no auto-continuation**: only review-ready scope-eligible runs
   call one integrated model review (`spec_macro_review`) and gate; other scoped results stay draft
   and stop. Legacy/full runs retain automatic `continue` cycles unless a §5 stop condition holds.
   `blacksmith` verifies changed scope with Git on wake; never widen scope on failures or
   continuation. Owner adjustments queue at any time for the next run.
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

State the class and basis in one line. Every class that starts a run is planned by `blacksmith`
using the latest recorded findings, the owner request and exact spec state, shown as a **tiny
proposal once** listing `issue → exact edit hunk / REQ / AC`, dependent verify-only features with
reasons (`verify`), and excluded unrelated findings (reported only, never a parallel ledger). Do
not repeat the proposal if the owner has already explicitly approved that exact execution. Retain
`workflow-input.json` for that run (reconcile/resume); distinct runs build fresh pinned inputs.
Commit owner records first, then pin `base_commit` (40-hex) and verify no intervening spec change
before starting. Never expand scope or silently fall back to the full workflow, and independently
verify changed diffs with Git on wake. Legacy/full `decision: continue` auto-continues without
asking; scoped runs are bounded within one run and never auto-continue or widen. `blacksmith`'s
growth area is classification accuracy, conversation quality and stop/propose judgment via
tracked-skill PRs; workflows and the Outline own graph topology and parallel partition.

### Approved-spec change levels

Every request on an approved (merged) spec uses System 1 assist (`productforge.lanes`) and owner
confirmation (which the tiny scope proposal may carry jointly; never bypass System 1):

| Level | When | Path |
|---|---|---|
| No spec change (former lane 0) | Existing ACs already define the wanted behavior (bug), or observable behavior does not change (refactor, dependencies) | No spec work: BUILD from approved `Specs@<sha>` citing the ACs (single-task `build_segment`, `max_parallel: 1`). |
| Detail-level (absorbs former lanes 1–2 and `SpecChangeWorkflow`) | ACs or feature behavior change without altering shared contracts, feature list, REQ bands or `ontology.md` | Queue `adjust` and run one bounded `SpecCycleWorkflow` (`§5`): `"micro"` (single feature, skips Outline and `find_fix`, edit + targeted independent review + structural checks) or `"focused"` (`edits` + `verify`, including verify-only, no out-of-scope loops, no separate full issue hunt); except a layer-separation `adjust` (moving existing requirement text into `details/`), which never runs as `micro` or `focused` and instead runs as an explicitly authorized unscoped `SpecCycleWorkflow` with `features: [<named features>]` (`scope` omitted), noticed clearly. |
| Outline-level (former lane 3) | New features, structural additions/redesign, layered layout migration, changes to shared contracts (`spec/contracts/**`, split `spec/contracts.md`, or the legacy index section), `spec/map.md`, `spec/choices.md`, `spec/background/**`, ontology or REQ bands | Record `outline_revise` and run `SpecOutlineWorkflow` touching only planned text (or explicitly authorized full mode for structural additions/full changes/migration, noticed clearly), human outline review, then `outline_approve` follow-up `SpecCycleWorkflow` with its own narrow cycle scope (except first Detail of a new/undetailed project or post-migration full verification cycle, which use full mode if explicitly authorized). |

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
  AGENTS.md                                layout, ID rules, Git via spec-git
  <project>/brief.md                       optional; Korean; written by blacksmith
  <project>/spec/                          new projects use the layered layout below:
    index.md                               L1 human overview (no ## 기능 지도, ## 공유 계약, ## REQ-)
    map.md                                 L3 machine feature map (## 기능 지도 table, REQ bands)
    choices.md                             L2 writer design choices (## 설계 선택; 없음 allowed)
    ontology.md                            L2 terms and relations (## 용어, ## 관계)
    contracts/index.md                     L2/L3 shared rules (## 공유 계약)
    contracts/<name>.md                    L4 optional detail of one shared rule
    background/<name>.md                   L2–L4 optional Outline-owned shared background
    features/<fid>/index.md                L2 feature overview (links to requirements.md; no ## REQ-)
    features/<fid>/requirements.md         L3 machine contract (## REQ-<n>, AC, Verify)
    features/<fid>/details/<name>.md       L4 optional concrete facts (no ## REQ-)
  <project>/directions/D-<n>.md            owner directions, written by blacksmith
  <project>/cycles/C-<n>.md                cycle record, written by SpecCycleWorkflow
  <project>/questions/Q-<n>.md             one question per file (unchanged format); blacksmith interviews
  <project>/decisions/ADR-<n>.md           decision records cited by the spec (unchanged format)
  <project>/STATUS.md                      generated by code (never hand-written)
```

- **Layouts & detection (`layered`, `split`, `legacy`):** new projects use `layered`, detected iff
  `spec/map.md` exists. Otherwise `split` (`spec/contracts.md` exists, `## 공유 계약` there,
  `## 기능 지도` in `spec/index.md`, flat `spec/features/<fid>.md`) or `legacy` (`## 공유 계약` and
  `## 기능 지도` in `spec/index.md`, flat `spec/features/<fid>.md`) applies and remains valid and
  unchanged in behavior. Mixing layouts fails `outline_check` (e.g., `map.md` with `contracts.md`,
  flat `features/<fid>.md`, or `## 기능 지도`/`## 공유 계약` left in `index.md`). Keep existing
  `legacy`/`split` projects as-is by default; migrate only on an owner-confirmed `outline_revise`
  that explicitly asks for layered layout migration (full-mode Outline with
  `layout_migration: "layered"`). The old move-to-`spec/contracts.md` migration route is retired;
  a directive asking for migration without `layout_migration` returns `needs_human`.
- **4 reading layers & editorial targets (never mechanical gates):**
  - **L1 (`spec/index.md`, ~2,000–4,000 Korean chars):** owner's ~3-minute overview linking to
    `map.md`, `choices.md`, `ontology.md`, `contracts/index.md`, every `features/<fid>/index.md`,
    and any `background/<name>.md`.
  - **L2 (`features/<fid>/index.md` ~800–2,000 chars, `choices.md` 0–7 choices or `없음`,
    `ontology.md`, `contracts/index.md` rule summaries, `background/<name>.md`):** one topic each
    in friendly prose; L1/L2 omit machine facts/identifiers (except product/domain proper nouns
    and readable feature links).
  - **L3 (`map.md`, `features/<fid>/requirements.md`, `contracts/index.md`):** machine contract
    (`## 기능 지도` 4-column table linking `[features/<fid>/index.md](features/<fid>/index.md)`,
    disjoint `REQ-<lo>..REQ-<hi>` bands, `## REQ-<n>: <제목>`, `- AC-<n>-<m>: <기준>`,
    `  - Verify: <...>` without reusing retired IDs).
  - **L4 (`features/<fid>/details/<name>.md`, `contracts/<name>.md`, deeper `background/<name>.md`):**
    concrete values, formats, paths, commits, and source evidence. A fact lives in the lowest layer
    that needs it; upper layers summarize it in plain words and link down.
- **Ownership & write scopes:**
  - **Shared (Outline-owned):** `index.md`, `map.md`, `choices.md`, `ontology.md`, `contracts/**`,
    and `background/**` in `layered` (or feature map, REQ bands, `ontology.md`, and shared
    contracts in `legacy`/`split`). Outline also writes/revises feature skeletons
    (`features/<fid>/index.md`, `requirements.md`) and creates `contracts/<name>.md` or
    `background/<name>.md` only when moving existing shared text (Outline never moves text out of
    `requirements.md` and never creates `details/`). Under `scope`, Outline edits only planned
    existing files.
  - **Feature (`spec/features/<fid>/` in `layered`, `spec/features/<fid>.md` in `legacy`/`split`):**
    Detail and `find_fix`/GPT writers may create (including `details/<name>.md`), edit, rename, or
    delete files only inside their assigned feature directory/file. New or rewritten text puts
    concrete facts in `details/`; existing text moves from `requirements.md` into `details/` only
    under an applied `adjust` directive asking for layer separation (never automatically, also not
    after a migration), dispatched as an explicitly authorized unscoped `SpecCycleWorkflow` with
    `features: [<named features>]` (`scope` omitted), noticed clearly — never as `micro` or
    `focused`. Reviewers stay read-only and report layer and L1/L2 readability issues only
    as non-blocking notes on text changed in the run; needed shared changes go to Outline
    (`outline_proposals`).
- **Outline check rules (`layered`):** allowed paths are strictly the `layered` patterns above
  (`<name>` matching feature-ID grammar, `.md`; `details/` and `background/` stay flat, no deeper
  nesting). Every `.md` file has `# <제목>` on line 1, is reachable from `index.md`, and keeps
  links inside `spec/`. `index.md` links `map.md`, `choices.md`, `ontology.md`, and
  `contracts/index.md`; `map.md` links every `features/<fid>/index.md`; `features/<fid>/index.md`
  links `requirements.md`. `choices.md` has `# 설계 선택` and `## 설계 선택` (`없음` allowed);
  `contracts/index.md` has `# <제목>` and non-empty `## 공유 계약`; `ontology.md` has non-empty
  `## 용어` and `## 관계`. `## REQ-` headings appear only in `features/<fid>/requirements.md`
  inside the feature's band; every mapped feature directory has `index.md` and `requirements.md`,
  and every `features/<fid>/` directory appears in the map. Readiness gate grammar
  (`gate._check_specs`) scans all `.md` files under `spec/` unchanged.
- **Retired for new runs:** `levels/`, `steering/` and `changes/` (existing records stay as history).

### Optional read-only impact graph

Existing Markdown, including unannotated legacy projects, stays valid. The impact report builds a
new graph from two exact Git commits; there is no graph file to edit or regenerate during a Spec
edit. The existing `REQ`/`AC`/`Verify` syntax defines the criterion and its parent. Declare only
relationships that cannot be derived from that syntax, next to the text that owns them.

In `ontology.md`, add a small fenced `toml spec-graph` block inside a `###` subsection of
`## 용어` or `## 관계`. `id = "TERM-…"` names that subsection's definition. The `###` title is
its display label, not part of the definition. `is_a`, `distinct_from` and `derived_from` list
other `TERM-…` IDs as descriptive domain edges; they do not assert a verification dependency.
For a shared rule, the same kind of block in a `###` under `## 공유 계약` (`contracts/index.md`
in `layered`, `contracts.md` in `split`, or `index.md` in `legacy`) declares `id = "RULE-…"`. Put
normative prose in the subsection body; in `layered`, keep every `RULE` `###` heading together
with its `toml spec-graph` block in `contracts/index.md` (only prose without `spec-graph` blocks
may move to `contracts/<name>.md`). Keep the old surrounding text and add IDs only as needed;
Ontology and shared contract ownership remain with Outline. In `layered`, changes to
`contracts/<name>.md`, `background/*.md`, `map.md`, or `choices.md` count as shared/auxiliary
changes that make dependent results `unknown` (just as unstructured shared files do), while any
file under `features/<fid>/…` belongs to feature `<fid>`.

After an existing AC's `Verify`, an optional block can record that AC's verification inputs:

```toml spec-graph
inputs_complete = true
depends_on = ["RULE-submission-key"]
source_files = ["tests/test_gateway.py"]
source_symbols = ["src/gateway.py::accept_submission"]
```

The example is illustrative. `depends_on` lists declared term or rule IDs; terms and rules may
also declare `depends_on`, `source_files` or `source_symbols`. `inputs_complete = true` is an
explicit author claim that the listed inputs and their dependencies cover this criterion, including
external dependencies relevant to a selected symbol; it is not a pass. Do not set it merely to
avoid an unknown. Missing or unconfirmed coverage is allowed. No change to a declaration is
needed for an ordinary edit to an AC or its Verify text.

Use `python -m productforge.specs impact <specs-repo> <project> <old-spec-sha> <new-spec-sha>`.
Both `<specs-repo>` and any optional `--source-repo` must be Git repository roots pinned to exact
40-hex commit SHAs (never reading the working tree); when declaring source inputs, pass
`--source-repo`, `--source-base` and `--source-head` together. The report records the resolved
repositories, commit SHAs and exact `spec/` digests (`spec_base_digest`, `spec_head_digest`).
`--graph` also includes the current typed node and edge view without copying spec or source prose.
Source paths use exact Git blob and mode identity; Python top-level function selectors use the
function's AST, directly named local function dependencies and shared module context, never
execute source, and remain unresolved for dynamic or opaque cases (such as reflection, star
imports, decorators on other functions, or ambiguous redefinitions). Use a whole-file input when
that local approximation cannot bound the input, and declare dependencies in other files separately.

The report compares old and new relations, so removing an edge cannot hide an old dependency.
It distinguishes `reverify` (positive impact with a path to the AC), `reuse_candidate` (unchanged
inputs and stated coverage in both versions), `unknown` (gaps such as unresolved source, incomplete
coverage, or changed unstructured shared/feature/auxiliary files under `spec/`) and `removed`.
`unknown` is never a pass. Fenced `toml spec-graph` blocks must follow CommonMark fence indentation
(at most 3 spaces); malformed REQ/AC/Verify markers or annotation errors refuse the report, while
existing `specs check` and readiness behavior are unchanged. This tool neither reads nor upgrades
old passes, admits no work and never starts a workflow. It is not an authority on unrecorded
dependencies or semantic equivalence of free prose.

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
  outline approval, carried inputs, per-feature results (`pass`, `budget_exhausted`, `needs_human`,
  `conflict`, `scope_violation`, `outline_proposal`), review counts, findings, retained branches
  and commits, changed/merged features, integrated verdict, digest and findings (`detail|outline`),
  gate result and continuation decision (`continue`, `converged` or `stop` with reason).
  New keys are optional so older records still validate and render:
  - `inputs`: `carry_source_questions` (Q IDs), `excluded_findings` (count), `answered` (rows of
    `question`, `requirement`, `feature`, `adr`) and `source` (`repo`, `commit`, `paths`).
    `inputs.carried_from` may cross approvals; `inputs.adjustments` records first attempts for the
    budget. `detail.commit` is the cycle base; `detail.changed_features` combines pre-cycle edits
    and merged features whose Detail ran. Optional `detail.scope`, `reasons`, `skipped` and
    `findings_status` (per-feature rows of `feature`, `requirement`, `status`, `note`) explain it.
  - `features.<fid>.detail_ran`, `verified_commit`, `basis` (`sha256:…` or empty), `review_modes`
    (`full|diff`), `adjustments` (D ID → `applied|not_needed|not_applied`) and `evidence_requests`.
  - `integrated.pins` (`outline_approval`, `outline_commit`, `outline_digest`, `brief`,
    `directions`, `decisions`); `adjustments_status` (D ID → `status: applied|queued`,
    `features`: per-feature status map).
- **`questions/Q-<n>.md` & `decisions/ADR-<n>.md`:** unchanged formats (`blocking`, `requirement`,
  `raised_by`, `status`, `answer`; `status`, `context`, `decision`, `consequences`,
  `source_question`). Answered questions become ADRs cited by the spec while keeping `Q-<n>.md`.
- **`STATUS.md`:** deterministically rendered by `productforge.status render` from records only
  (`brief.md`, directions, cycles, questions, decisions, feature files, PR link) with a static
  Korean template; never hand-written. Shows derived stage/mode, outline approval state, per-cycle
  results, open questions, queued adjustments and `재개 지점` (resume point). The feature list
  shows `재검증 대기` when a later recorded change invalidates verification without a newer pass. STATUS is regenerated at the end of every workflow and whenever
  `blacksmith` writes a record. Review evidence pins the `spec/` digest, so record and `STATUS.md`
  commits outside `spec/` never invalidate a review.

## 5. Graphs and workflows

Graphs are LangGraph `StateGraph` topologies registered with `temporalio-langgraph`; Temporal owns
durability, loops, child workflows, retries and budgets. Provider nodes run as Activities
(`execute_in: "activity"`); routing and state updates run deterministically in the Workflow.
LangGraph uses only `InMemorySaver`. Graph composition is registered data; the Manager never
generates executable code.

Outline receives accepted owner decisions. Feature nodes receive full text of their mapped
accepted ADRs and the source questions/answers in workspace context. Outline results with
an invalid declared file list get a corrective prompt. Outline and feature nodes returning
`needs_human: true` must include at least one blocking question.

### Scoped execution contract (`scope`)

Both `SpecOutlineWorkflow` (`focused`) and `SpecCycleWorkflow` (`focused` or `micro`) accept an
optional `scope` object controlling exact edit and verification boundaries (leave `features: []` in
`SpecCycleInput` whenever `scope` is supplied):

```json
{
  "mode": "focused",
  "base_commit": "0123456789abcdef0123456789abcdef01234567",
  "edits": [
    {
      "path": "spec/features/auth/requirements.md",
      "start": 15,
      "end": 28,
      "issue": "Clarify token expiry rule"
    }
  ],
  "verify": {
    "auth": "Edited target",
    "session": "Read-only check against updated auth token contract"
  }
}
```

- **`mode`:** `"focused"` or `"micro"`.
  - `"micro"`: single existing feature only; skips Outline and `find_fix`; runs targeted edit +
    targeted independent review + structural checks; `verify` **must** contain that same single
    feature `<fid>: "<reason>"` (never `{}`).
  - `"focused"`: targeted edits across existing `spec/...md` files and/or verify-only checks;
    `focused` verify-only (`edits: []` with non-empty `verify`) is valid for cycles.
- **`base_commit`:** 40-hex commit pinned **after** owner record commits (`D-<n>.md`, `Q-<n>.md`,
  `ADR-<n>.md`, `STATUS.md`). Verify no intervening spec change before dispatch.
- **`edits`:** planned hunks (`path` of an existing `spec/...md` file within the layout's allowed
  shared or feature paths — in `layered`, `spec/index.md`, `spec/map.md`, `spec/choices.md`,
  `spec/ontology.md`, `spec/contracts/<name>.md` including `index.md`, `spec/background/<name>.md`,
  `spec/features/<fid>/index.md`, `spec/features/<fid>/requirements.md`, and
  `spec/features/<fid>/details/<name>.md` — 1-based `start` line, inclusive `end` line, `issue`
  text) derived from the pinned Markdown at `base_commit`. Cycle edits must be feature paths.
  `SpecOutlineWorkflow` with `scope` requires at least one edit. Structural additions (new files or
  features, REQ bands, full redesign) and `layout_migration: "layered"` require explicit
  **full mode** (not `scope`).
- **`verify`:** `{fid: reason}` map. For cycles, `verify` includes the edited target feature(s)
  plus any read-only dependent features. Scoped cycle targets need a prior passing merged SHA.
  If the migration reuse rule below proves equivalence, use the equivalent layered commit as
  the diff baseline, not as the original verified SHA. If the baseline is missing, stop without
  widening. Out-of-scope features run **no feature loops**.
- **Bounded run, readiness & anti-widening:** scoped runs are **bounded within one run** (no
  auto-continuation). Only runs eligible for readiness call the integrated model review
  (`spec_macro_review`). The mechanical gate still runs when review is skipped; those results
  stay draft. Never expand
  scope or silently fall back to full mode on failures or continuation, and independently verify
  actual changed paths and hunks with Git against `base_commit`. Run the unscoped workflow
  (omitting `scope`) **only** with explicit owner authorization and clear notice: for the first
  outline/first Detail of a new/undetailed project, structural additions/full structure changes,
  `layout_migration: "layered"` and its post-migration full verification cycle, or a
  layer-separation `adjust` with `features: [<named features>]` (never as `micro` or `focused`).

### SpecOutlineWorkflow

1. `outline` (Neon xhigh) writes/revises the §4 layout (new projects with no `spec/` yet use
   `layered`) from the brief, pinned source when supplied, and confirmed `outline_revise`
   directions; reports each directive's status. Under `scope` (at least one edit on existing files),
   Outline touches **only planned text** and preserves unplanned sections/files verbatim. First
   outline of a new project, structural additions/full changes, and `layout_migration: "layered"`
   require full mode (`scope` omitted) with explicit owner authorization and clear notice.
   - **Deterministic layout migration (`SpecOutlineInput.layout_migration: "layered"`):** allowed
     only in full mode (`scope` omitted) on an existing `legacy`/`split` project with an
     owner-confirmed `outline_revise` explicitly requesting it (refused otherwise). Before the
     writer pane starts, a deterministic activity runs `migrate_to_layered` (CLI:
     `python -m productforge.specs migrate-layered <specs-repo> <project>`) in the outline worktree
     and commits `spec(<project>): migrate layout to layered`: moves `features/<fid>.md` to
     `features/<fid>/requirements.md`, extracts `map.md` (rewriting file links to
     `features/<fid>/index.md`), moves `## 공유 계약` to `contracts/index.md` (keeping `###`
     numbers/titles) and `## 설계 선택` (or `없음`) to `choices.md`, creates placeholder
     `features/<fid>/index.md`, keeps remaining `index.md` sections with `## 문서 안내` appended,
     rewrites relative Markdown links (outside inline code/fences), keeps `REQ`/`AC`/`Verify` and
     `toml spec-graph` blocks byte-identical, and validates the layered `outline_check` in memory
     before writing. The writer then receives the migration prompt (rewriting `index.md` to L1,
     moving machine facts into `background/<name>.md`, replacing placeholder feature overviews, and
     optionally splitting long contract prose without `spec-graph` blocks into
     `contracts/<name>.md` verbatim while keeping every `RULE` `###` heading and its
     `toml spec-graph` block in `contracts/index.md`). Follow `outline_approve` with a full-mode
     `SpecCycleWorkflow`: it reuses eligible pre-migration passes as described below, runs Detail
     only for its usual scope, and still runs integrated review and the readiness gate. Separating
     existing requirement text into `details/` is a later owner-confirmed `adjust`, run as an
     explicitly authorized unscoped `SpecCycleWorkflow` with `features: [<named features>]`
     (`scope` omitted), noticed clearly — never as `micro` or `focused`.
   - **Layered writing criteria (editorial, not machine limits):** place each fact in the lowest
     layer (L1–L4) that needs it, summarize and link down, and never duplicate facts across layers.
     Write L1 (`index.md`, last, ~2,000–4,000 Korean chars) and L2 (`features/<fid>/index.md`,
     `choices.md`, `ontology.md`, `contracts/index.md`, `background/<name>.md`) in friendly,
     one-idea-per-sentence Korean without machine-level facts/identifiers (except allowed domain
     proper nouns and readable feature links). Keep `map.md` and `features/<fid>/requirements.md`
     (L3) as the machine contract (new/undetailed REQs use one intent line without bullets; never
     shrink, summarize or delete existing `AC`/`Verify`), write each shared rule in one sentence with
     owner and related features (stating exceptions or deferring to the owner), leave implementation
     facts and L4 `details/` creation to Detail (Outline never moves text out of `requirements.md`
     and never creates `details/`; Outline's moving of existing text covers only `index.md`,
     `contracts/`, and `background/`), and self-check L1–L4 before
     reporting. See `pf-spec-author` for the full rules, targets, Korean examples, and migration
     instructions. Existing `legacy`/`split` projects without `layout_migration` keep their layout
     and existing flat rules plus sentence-style readability guidance on new/revised text (the old
     move-to-`spec/contracts.md` route is retired; a directive asking for migration without
     `layout_migration` returns `needs_human`).
2. `commit_spec` + `outline_check` (mechanical, no model review): verify the `layered`, `split`, or
   `legacy` structure (§4), links, feature IDs, REQ bands, and single REQ ownership.
   On check failure, the writer gets one corrective write with the failures and the check runs
   again; a second failure ends the workflow returning the failures for `blacksmith` to report
   (default; owner may change).
3. Marks applied `outline_revise` directions `applied`, regenerates `STATUS.md`, commits and ends;
   `blacksmith` wakes.

### SpecCycleWorkflow

One workflow per cycle on `<project>`:

1. **Prepare:** pin the clean project base, approval revision, owner records and optional source.
   The carry source is the last project cycle with `integrated.verdict != "skipped"`, regardless of
   outline approval. For scoped follow-ups blacksmith incorporates only selected findings into
   the plan's `issue` text; raw findings do not become worker assignments. Report exclusions
   without adding a ledger. Budget and progress remain approval-local.
2. **Separate Detail and verification scopes (index order):**
   - **First Detail vs. outline-approval follow-up:** the first Detail for a new/undetailed project
     may use full mode with explicit owner authorization (existing skeleton behavior). An
     `outline_approve` follow-up after an outline revision or scoped outline uses its own narrow
     cycle scope (`scope`, never assuming all), reusing unchanged verified evidence where still
     valid, running no separate full issue hunt, and keeping the same exact-digest readiness gate
     (§6) and human PR approval.
   - **Scoped Detail / Micro / Verify-only (`scope` present, `features: []`):** edit only targets in
     `scope.edits` (in `micro`, single existing feature, skipping Outline and `find_fix`).
     `scope.verify` includes edited targets plus read-only dependent features (`focused` verify-only
     with `edits: []` is valid). Out-of-scope features run **no feature loops**.
   - **Explicitly authorized unscoped/full workflow (`scope` omitted):** only when explicitly
     authorized and noticed clearly (first Detail of a new/undetailed project, structural additions,
     full structure changes, post-migration full verification cycle, or a layer-separation `adjust`
     with `features: [<named features>]` — never as `micro` or `focused`) — if no cycle has
     completed Detail, include all features; otherwise include features named by carried findings,
     answered carry-source questions or their accepted ADRs (map by REQ band; record unmappable
     answers), AC/Verify gaps (secondary), and every feature when an `adjust` is queued (or only
     the named `features` when `features: [<named features>]` is passed for layer separation).
     Empty scope means no Detail pane; there is no Detail on the integration branch.
   - **Verify:** in a scoped run use exactly `scope.verify`. For other features, reuse passing
     merged evidence across approvals only if the REQ band and hash basis still match. If shared
     text changed, the plan must identify impacted features; verify reuse against the prior shared
     text and unchanged feature text (covering all files of the feature directory in `layered`),
     ADR blobs, source commit and selected evidence **set**.
     Later Detail changes, failed or unmerged verification, or integrated Detail findings still
     invalidate a pass. Missing basis is not reusable in a scoped or source-pinned run. In full
     mode, ordinary reuse remains approval-local and requires the same REQ band; verify the union
     of Detail, changed features, carried findings and features without a valid pass.
   - **Verification reuse after layered migration (full or scoped):** the newest shape-validated
     migration commit must exactly reproduce `migrate_to_layered` applied to its parent from Git.
     A flat pass still eligible in project history must match the parent's feature, shared
     contracts and ontology using today's decisions, source pin and selected evidence. Its
     `verified_commit` must be included in the original cycle's tip and contain the exact
     flat feature bytes. Reuse it if the current feature's contract files (all except its
     `index.md`), REQ band, `contracts/**` and `ontology.md` still match the migration.
     The checkout must match the pinned Git snapshot, including ignored files. Committed
     overviews, `background/**`, `choices.md` and map descriptions do not themselves invalidate
     the pass. File moves alone schedule neither
     Detail nor feature verification; explicit scoped targets and ordinary Detail triggers still
     apply. The cycle records reused passes with zero reviews, the original `verified_commit`,
     and a fresh layered basis, without recording a merge.
3. **Feature children:** launch a `SpecFeatureWorkflow` per in-scope feature with
   `max_parallel=4` (max **4**; lower, e.g., `1`, for single-feature / `micro`; owner may adjust
   up to 4), matching BUILD's existing upper bound of 4 (§5); independent of provider slots (§8).
   Activities create each child's Specs task branch/worktree serially (`wt/<project>/<fid>-c<n>`);
   provider panes use per-node working folders instead.
4. **Selective merge (`merge`):** in index order, merge only each passing child's exact
   `verified_commit`, never its ref. If the branch tip differs, record `conflict` and refuse.
   Failed/conflicted, out-of-scope, question-blocked and outline-proposal drafts are kept, not
   merged; cycle records name their branches (worktree paths derive from them). Serialize returned
   questions before gating. Mark `adjust` applied only if every recipient Detail reports
   `applied` or `not_needed` with reasons and every recipient passes and merges. Record partial
   results and leave the direction `queued`.
5. **Integrated review (`integrated_review`, Opus 5.5 high):** for scoped runs (`focused`/`micro`),
   run **one** integrated model review **only** when the run is **review-ready scope-eligible**
   (all required in-scope features have valid passes in current state and no blocking/outline stop);
   otherwise skip integrated review so the scoped result stays draft and stops. When run, review
   the merged `spec/` digest against pinned approval `D-<n>`, its outline commit/digest and exact
   brief, direction and ADR blobs. Check intent (`## 설계 선택` included) and cross-feature
   conflicts; tag each finding `detail|outline` and give feature/REQ. No Outline pane transcripts or
   summaries are inputs.
6. **Readiness gate (`readiness_gate`):** checks all 5 conditions (§6) on the exact `spec/` snapshot
   and integrated review digest (required whenever proposing readiness in `micro`, `focused`,
   outline-approval follow-ups, or full runs).
7. **Continuation decision (deterministic):**
   - `converged`: all in-scope and required features have valid passes in current state, integrated
     review and gate passed at the same `spec/` digest, all supplied adjustments applied, and no
     outline or question stop.
   - `stop` (with reason): (a) `outline`-level integrated finding or outline proposal →
     `OUTLINE_REVIEW`; (b) open blocking question → `INTERVIEW`; (c) non-review-ready scoped run →
     stays draft and stops; (d) **no progress** (no newly passed feature and no reduction in open
     findings compared with the last verified cycle in the current sequence) → `HALTED`; (e) **cycle
     budget exhausted** (`3`; default; owner may change) → `HALTED`. The budget starts again after
     convergence, with a new outline approval or at the first cycle attempting a queued `adjust` in
     that sequence. A partial adjust stays queued; retrying it does not reset the budget. Record an
     owner-approved extension as a queued `adjust`.
   - `continue`: **legacy/full runs only** (never used for scoped runs, which are bounded within
     one run); auto-continues on wake without asking the owner and without widening scope.
8. **Cycle record & STATUS:** writes `cycles/C-<n>.md`, regenerates `STATUS.md`, commits outside
   `spec/`, emits the cycle-end notice and ends; `blacksmith` wakes.

### SpecFeatureWorkflow and spec_feature

- **Legacy/full mode (explicitly authorized first Detail, structural additions, or full changes):**
  `spec_feature` routes `[detail → commit_detail] → find_fix → commit_find_fix → review`.
- **`focused` / outline-approval follow-up mode:** runs targeted edit/Detail and independent review
  with **no separate full issue hunt** (`find_fix` does not perform an un-scoped hunt across
  unchanged text); verify-only features in `scope.verify` without `edits` run read-only
  verification against their cited reasons with no edits.
- **`micro` mode:** single feature only (`edits` + same single feature in `verify`); skips Outline
  and `find_fix`; runs one targeted edit and one independent review, followed by structural checks.
A passing review returns `verified_commit`. Full and writable focused runs may route a failure to
`fix → commit_fix → review` within `review_budget` (`5` by default). Micro and review-only runs do
not route to `fix`.
`needs_human`, scope violations and Detail outline proposals go to `finalize` without a pass.
Never widen scope on failure.

- **Detail:** first project Detail writes behavior, AC and Verify for every REQ in scope. Later
  Detail checks carried findings against current text, applies only still-valid findings, relevant
  answers/ADRs and adjustments, and fills listed AC/Verify gaps. `findings_status` records
  `applied|already_resolved|obsolete|deferred` with a note. Report every adjust directive with a
  status and reason; return shared changes as `outline_proposals`.
- **Find+fix (once):** keep every high even over `issue_cap` (10; default; owner may change), fill
  remaining slots with mediums by impact and drop lows. Code enforces the cap and logs drops.
  Report grounded issues as `fixed` or `open`, with `evidence` (`path:line` list) for
  current-behavior claims.
  If no high/medium is reported, discard edits and still run independent review. `fix` does not
  search again; it handles only open Sonnet findings.
- **Read-only review:** first review is full after Detail or without a usable prior baseline.
  Otherwise use the Activity-computed diff (`ctx/review.diff`, covering the feature directory in
  `layered`) from the valid prior review SHA
  or the SHA examined by this loop's full review. Diff mode checks listed items at their cited
  locations, regressions in changed hunks and whole-file gate format. No new medium/low in
  unchanged text; report a pre-existing gate/shared-contract-breaking high as `preexisting_high`.
  Findings can include `kind` (`unresolved|regression|preexisting_high|gate`), `evidence`
  (`path:line` list), `expected` and `replacement`. Pass requires no remaining high/medium; low alone
  does not fail. Accept results only for the exact SHA and inputs reviewed. On reconciliation,
  discard a mismatched result and rerun review; only valid review results count against budget.
- **Working folder:** for `detail`, `find_fix`, `review` and `fix`, a trusted Activity sets the
  pane's cwd to `<run_dir>/workspace/<node>_r<n>/`. It stages only `work/` (in `layered`, the
  entire `features/<fid>/` directory; in `legacy`/`split`, `work/<fid>.md`), `ctx/` (`ctx/contracts.md`
  with the `## 공유 계약` text, plus in `layered` read-only `ctx/contracts/` copies of
  `spec/contracts/*.md` other than `index.md`, ontology, feature metadata, applicable directions,
  ADRs, findings and diff; `spec/background/` is omitted to keep context scoped), optional
  `source/` evidence and `result/`. No full index, other feature, Git data or brief is staged. The
  prompt restricts task reads and edits to this folder: do not open other features, the Specs
  repository, Git history or other paths. This limits context and token use; it is not a security
  boundary.
- **Scope checks:** apart from the node's result in `result/`, writers may create (including
  `details/<name>.md` in `layered`), edit, rename or delete files only under `work/`
  (`spec/features/<fid>/` in `layered`, or `work/<fid>.md` in `legacy`/`split`); the reviewer may
  change nothing. Trusted Activities check the folder, reject out-of-scope changes or extra files
  as `scope_violation`, and copy back and commit only the writer's feature tree/file.

### Pinned target source

Outline and Cycle accept optional `source = {repo, commit, paths}`: absolute repository path,
40-hex commit and non-empty repo-relative roots present at that commit. Invalid pins fail
non-retryably. Outline and Opus read the admitted paths from a clean detached snapshot (read-only
by contract); feature workspaces receive only the allowed regular files from Git blobs at that
commit, never symlinks. Treat `source/` as read-only.
Select at most 30 files (default; owner may change) under the pin, prioritizing paths cited by the
base feature, evidence in carried findings, then recent map entries. Accepted `sources` refresh
map recency; a different repository or commit ignores the old map. `evidence_requests` are recorded for
the next Outline and never add files to the current workspace. Reject a staged or retained workspace
if its source file membership differs from the admitted set. Without `source` there is no source
prompt section.

The feature pass `basis` treats the selected repo-relative paths as a set **after** applying the cap.
It serializes them in sorted order and versions the hash input (`evidence-set-v1`); the record still
stores a `sha256:` digest. Adding, removing or replacing a file still changes the basis. The exact
per-attempt review pin and the integrated `spec/` digest keep their separate roles.

Older ordered hashes are accepted when reproduced exactly. To recover from a reorder, ProductForge
reads the ordered prepare result from the historical run's `results/temporal-history.json` when
retained. If no archive is available, an authorized operator can preserve independently recovered
orders under that run's `results/legacy-evidence-order.json` with `base_commit` and `evidence`
(a map from feature ID to its original ordered path list). In either case the original digest and
current file membership must both match. Missing or unverifiable inputs do not restore a pass;
existing cycle records are never rewritten.

### build_segment

The workflow takes an approved `Specs@<sha>`, target and Manager-written `DispatchPlan`:

```json
{"spec": "Specs@<sha>", "project": "atlas", "change_level": "none", "segment": 1, "max_parallel": 2,
 "tasks": [{"id": "T1", "goal": "Fix the behavior defined by the cited criterion",
            "req": ["REQ-3"], "ac": ["AC-3-1"], "scope": ["src/x/"],
            "executor": "build_standard", "depends_on": [], "check": "make test"}]}
```

Set `change_level` to `none`, `detail` or `outline` according to the confirmed request, or `new`
for the first build of a newly approved spec. `max_parallel` has an admission upper bound of `4`
(lower, e.g., `1`, for single-task plans; default `2`).

Every task, review and evaluation prompt receives the cited `## REQ-<n>` sections as the normative
requirement text. In a `layered` spec they come from `features/<fid>/requirements.md`, each followed
by the same feature's `details/` documents that the section links directly or through other details
files; a missing or unreadable linked detail fails `prepare`.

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
3. Every feature has a valid pass (new or reused) for the current state; no open high-severity finding.
4. The integrated review (`spec_macro_review`) passed at the exact `spec/` digest checked by
   the gate.
5. Structure: `outline_check` accepts the `layered`, `split` or `legacy` layout (§4); links resolve, every spec
   file is reachable from `spec/index.md`, each `REQ-<n>` belongs to one feature inside its band,
   and the current outline has a confirmed `outline_approve`.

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
- **Worker & provider panes:** ProductForge Worker runs in its own `hc` terminal;
  Activity provider panes run with `hc run --bg --no-notify --outlive-parent --name <name> -- <cmd>`
  (deterministic name ≤32 chars `[a-z0-9_-]`, hashed if longer). Activities reconcile before launch
  (adopt valid result, else reattach live pane, else launch), pass prompt file + one-line trigger,
  validate one JSON result (`summary` prose, hashes in named fields, one corrective prompt), and
  heartbeat during `hc wait --timeout 20` (`hc get` status `{app, state, kind, msg}`; never
  infer status from the screen). Added result fields are optional; reconciliation still requires
  the matching review pin (§5).
- **Spec provider slots and timeouts:** Outline, feature nodes and integrated review take a
  host-local per-harness lease (`productforge.provider_slots`) before launch. `max_panes`:
  Antigravity 4, pi 8, Claude Code 8 (default; owner may change). Reconcile leases by deterministic
  pane name; a live pane counts until cleanup. Slot waiting heartbeats and costs no review.
  Spec provider Activities allow 3h start-to-close, 35s heartbeat timeout and up to 5 attempts,
  backing off from 30s to 10min (default; owner may change). BUILD keeps its existing policy and
  takes no slots.
- **Deployment:** deploy changed graph code only with no active workflows.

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

Workflow progress and Manager PR, park and resume events produce notices with a stable `notice_id`
(`<workflow>:<node>:<round>:<phase>`, scoped per feature by child workflow ID or node key; default;
owner may change), recorded in `States/Operations/productforge/outbox.jsonl` by a standalone
Activity and delivered via `Runtimes/Notify-runtime/notify.py` through `operationkit.notify`.
Status-only (linking PRs), no controls; unknown outcomes reconcile.

- **Main channel** (`States/Operations/productforge/notify.json`, `{"channel": "<id>"}`, `0600`):
  project- and cycle-level notices only — outline written/revised, cycle start/end (passed,
  exhausted, merged counts; integrated verdict), stop reasons, PR link, build segment notices, and
  park/resume.
- **Cycle-specific feature threads:** one public thread per `(project, cycle, feature)`, created
  on the first deliverable feature notice of that cycle. The starter and thread creation use the
  same identity for retries within a cycle; host-wide locking serializes creation. Older mappings
  do not route new notices. Feature-loop notices (`feature_detail`, `find_fix`, `review`, `fix`,
  `feature_done`, with review progress against its budget) post only to that thread
  (`notify.py send`; a thread ID is a channel ID). Mapping lives in
  `States/Operations/productforge/notify-threads.json`. Host owns the bot token
  (`States/System/Notify/bots/productforge.json`, `Host/provision.sh --component notify`); bot needs
  Discord permissions "Create Public Threads" and "Send Messages in Threads" (owner-configured).
- **Templates & summaries:** short Korean from `config/notice-templates.ko.json` (lookup
  `<node>.<phase>[.<status>]`, with `feature.` or `cycle.` keys preferred when applicable,
  then `default`). Spec nodes include `outline`,
  `outline_check`, `outline_done`, `feature_start` (including Detail skipped), `merge`,
  `integrated_review`, `readiness_gate`, `cycle_done`, feature-thread nodes, `pr`, `park`, `resume`
  and unchanged `build_segment` nodes. Workflow facts supply progress/elapsed time; `muted`
  events (node starts by default; owner may change) record `muted` and never
  send. Provider `summary` stays short Korean (1–2 sentences, ≤200 chars, no hashes/paths/IDs;
  validation ≤300 chars with Hangul); raw `detail` stays in the outbox.

## 11. State, effects, recovery and context preservation

- `States/Operations/productforge/` holds run records and node workspaces under `runs/`, plans,
  notice routes/outbox, leases in `provider-slots/` and atomic evidence maps in
  `source-maps/<project>/<fid>.json`. The reconstructable source snapshot is
  `Tmp/worktrees/pf-source/<project>-<sha12>/`; reuse only a clean detached worktree at the pinned
  commit in the same repository.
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

`PROJECT_STATE.md` records which checks and rollout steps were observed. Earlier runs do not
establish the behavior of the changes in #38–#40.

| Phase | Scope | Status |
|---|---|---|
| **P1** | Wake option A: `blacksmith` launches `temporal workflow result` wait panes with `--outlive-parent` and without `--no-notify`, drops Manager `hc wait` polling loops, and reconciles on unavoidable restarts. | Procedures and profile are in source. Profile tests use a temporary fixture. See the ledger for live wake and restart evidence. |
| **P1h** | Host and OperationKit thread transport (`dev/structure`): add idempotent per-message public Discord `thread` creation/lookup to Host `notify.py` and `operationkit.notify`. | Transport source and offline tests merged to `main`; see the ledger for deployment and delivery evidence. |
| **P2** | Specs contract, readiness gate and STATUS generator: implement §4 layouts, record parsing, `outline_check`, readiness gate and deterministic `productforge.status render`. | Split layout is supported in source; its separate Specs contract change needs owner approval and merge. |
| **P3** | Outline workflow and Manager router/conversation/park-resume: implement `SpecOutlineWorkflow`, draft PR from first outline, derived modes and BUILD admission, Manager router with 3-level approved-spec System 1 assist, direct `blacksmith` intake/outline-review/interview flows, and park/resume switching. | Outline, mode derivation and change-level routing are implemented and tested with simulated panes, PR state and System 1 responses. The Manager procedures are in source; earlier runs do not verify the new outline layout. |
| **P4** | `SpecCycleWorkflow`, scoped `spec_feature` children, verified-SHA merge, pinned Opus review and gate, feature-thread notices. | See `PROJECT_STATE.md` for checks by revision; live validation of the new loop is separate from earlier runs. |
| **P5** | Retire revision-1 paths, update wiki and verify: retire `dialogue` / `pf-dialogue` / Dialogue pane, `SpecRoundWorkflow`, `SpecMacroReviewWorkflow`, `SpecChangeWorkflow` and `levels/`/`steering/`/`changes/` for new runs; update `Sites/productforge` wiki, run verification checks, then run the owner's test scenario. | Revision 1 retirement is complete in source. The Sites unit handles the wiki update and export checks. The owner's test scenario is pending. |
