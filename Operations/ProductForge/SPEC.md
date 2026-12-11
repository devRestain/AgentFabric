# ProductForge specification (revision 2)

See [PROJECT_STATE.md](PROJECT_STATE.md) for implementation, verification and rollout evidence.

## 1. Purpose and scope

ProductForge turns a user's idea into an approved specification and then into verified, integrated
software. See [AGENTS.md](AGENTS.md) for the Operation's ownership boundary.

Human effort concentrates on intent and design (Outline review and final PR approval); technical
detailing, feature verification, integration checks and implementation run autonomously. The user
operates everything by talking to `blacksmith` (in Herdr App, including mobile) and approves
through GitHub (§7). Director procedures use ProductForge module CLIs and the Host and target
CLIs; they are not an owner-facing control surface.

## 2. Roles and executors

| Role | Responsibility |
|---|---|
| Director (`blacksmith`; Manager in the revision-2 procedures) | Routes owner input and operates registered workflows (§3). The [Director SOUL](director/blacksmith/SOUL.md) owns its authority and write boundaries. |
| Outline and Detail writers | Follow the document ownership and write scopes in §4 and the workflow steps in §5. |
| Feature fixer, feature reviewer and integrated reviewer | Fix or independently judge the scoped evidence as defined in §5. A reviewer never reviews its own output. |
| BUILD Manager | Composes one segment's graph data from admitted Work and evidence (§5); does not execute the tasks. |
| Implementers, task reviewers and conflict integrator | Implement the assigned scope, review independently or resolve the assigned integration conflict (§5). |
| EvalOfficer | Independently judges acceptance and the integrated diff outside the BUILD graph (§5). |
| System 1 | Assists approved-spec change-level intake only (§3); it generates no text, never runs as a graph node and never decides a gate. |
| Approver | Owns human approval and merge (§7). |
- **Korean plain-language spec rule:** `spec/` documents, `brief.md`, `ontology.md` and `STATUS.md`
  are written in plain, friendly, easy-to-read Korean except technical terms and proper nouns. Gate
  markers keep their exact form with Korean content: `## REQ-<n>: <제목>`, `- AC-<n>-<m>: <기준>`,
  `  - Verify: <...>`. See §4 for editorial targets and reviewer treatment.

### Executor registry and skill binding

[Executors](config/executors.json) owns harnesses and role bindings, the [Team registry](config/registry.json)
owns Team definitions, and the [model guide](config/model-guide.md) owns executor fit. Activities
render one role brief from the bound SOULs and skills, name prohibited skills, and disable harness
skill discovery. The Worker writes role files before launch. See `productforge-runtime` for
executor operations and `blacksmith-profile` for Director setup.

## 3. Stages, modes and Manager router

### Lifecycle stages

1. **Intake (optional):** only when the idea is immature or lacks a reference; `blacksmith` writes
   `<project>/brief.md`. A sufficient source (e.g. a clear GitHub issue) goes straight to Outline.
2. **Outline:** `SpecOutlineWorkflow` prepares the §4 layout and checks it (§5). Draft PR
   publication follows §7.
3. **Outline review (human, unlimited):** owner reads `spec/` directly and gives `outline_revise`
   (next Outline round) or `outline_approve` via `blacksmith`.
4. **Cycle n & continuation:** `SpecCycleWorkflow` takes the approved outline through Detail and
   verification (§5). Owner adjustments queue at any time for the next run.
5. **Converged, PENDING & BUILD:** on convergence (§6), `blacksmith` marks the draft PR ready for
   review and waits in `PENDING` until the human approves and merges (`APPROVED`). An explicit owner
   build request enters BUILD against the approved `Specs@<sha>` (§5). A spec defect returns to
   the Director for `INTERVIEW` and spec revision (requiring fresh human approval).

### Derived modes

Mode is derived read-only
from `Vaults/Specs/<project>/` records, `<project>` branch status relative to `main`, and current
spec PR state (`state`: `none|open|merged`, `draft`: bool, `approved`: bool), never stored only in
conversation. Evaluated top-to-bottom in priority order 1–10 (priority order and `READY`/`HALTED`
boundary rules are default; owner may change):

| Priority | Mode | Derivation condition | Activity / next action |
|---:|---|---|---|
| 1 | `PARKED` | Latest confirmed `park`/`resume` direction is `park` (no newer `resume`, cycle or PR merge). | Inactive; owner switches project or opens a fresh session. `resume` records a `resume` direction and re-derives mode. |
| 2 | `INTERVIEW` | Any `questions/Q-<n>.md` has `blocking: true` and `status: open`. | `blacksmith` interviews the owner directly, records answers in `Q-<n>.md` and promotes them to `decisions/ADR-<n>.md`. |
| 3 | `PENDING` | Current spec PR is `open` with `draft: false` (ready for review, not yet merged), and no newer unapplied `outline_revise` or queued `adjust` exists. | Wait indefinitely for human approval and merge on GitHub; costs no model call. |
| 4 | `BUILD` | Spec PR is `merged` with `<project>` matching `main`, no open spec PR, no newer unapplied `outline_revise` or queued `adjust`, **and** an explicit owner build request or active BUILD Work for that `Specs@<sha>`. | Admit and run BUILD Work (§5), or reconcile the existing Work. |
| 5 | `APPROVED` | Spec PR is `merged` with `<project>` matching `main`, no open spec PR, no newer unapplied `outline_revise` or queued `adjust`, and no active build request/run. | Spec approved at `Specs@<sha>`. Wait for an explicit owner build request or approved-spec change request; never auto-starts `BUILD`. |
| 6 | `OUTLINE_REVIEW` | `spec/index.md` exists without a confirmed `outline_approve` for the current outline; or any `outline_revise` is newer than the latest `outline_approve`, including an applied revision; or the latest cycle stopped on an `outline`-level finding with no newer `outline_approve`. | Owner reviews `spec/` and directs revisions or approval via `blacksmith`. Confirmed `outline_revise` runs `SpecOutlineWorkflow`; `outline_approve` starts Cycle 1. |
| 7 | `READY` | Latest cycle ended `converged` at the current `spec/` digest, no newer queued `adjust` exists, and the spec PR is still draft (or not yet marked ready). | `blacksmith` pushes `<project>` if needed and marks the draft PR ready for review (entering `PENDING`). |
| 8 | `HALTED` | Current outline is approved and latest cycle ended `stop` for a non-question, non-outline reason (no progress, cycle budget exhausted, or workflow/activity stop), with no newer queued `adjust`. | Report findings and kept task branches. Wait for owner direction (`adjust`, including a budget extension, `outline_revise` or `park`). |
| 9 | `CYCLE` | Current outline is approved and at least one condition holds. No cycle has run under it, the latest cycle ended `continue`, the latest cycle stopped on questions that are now closed, the `spec/` digest changed after convergence, or an `adjust` is queued. | Run `SpecCycleWorkflow` (auto-continues on wake after `continue`; requires owner confirmation when entering from a new proposal or exiting `HALTED`). |
| 10 | `INTAKE` | No `spec/index.md` exists yet (whether `brief.md` is absent or in progress). | Hold optional intake conversation writing `brief.md` (or record a sufficient source), then propose `SpecOutlineWorkflow`. |

See §11 for the workflow boundary before a mode transition or project switch.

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
| BUILD | Approved `Specs@<sha>` + explicit request | BUILD Work (§5) |
| Park / resume | Owner reprioritizes projects | Project switching (§11) |

State the class and basis in one line. For an Outline or Cycle run, `blacksmith` uses the latest
recorded findings, the owner request and exact spec state to show a **tiny
proposal once** listing `issue → exact edit hunk / REQ / AC`, dependent verify-only features with
reasons (`verify`), and excluded unrelated findings (reported only, never a parallel ledger). Do
not repeat the proposal if the owner has already explicitly approved that exact execution; outline
approval alone is not confirmation of a different cycle proposal. Retain `workflow-input.json`
for that run (reconcile/resume); distinct runs build fresh pinned inputs.
Apply the scoped execution contract in §5.

### Approved-spec change levels

Every request on an approved (merged) spec uses System 1 assist (`productforge.lanes`) and owner
confirmation (which the tiny scope proposal may carry jointly; never bypass System 1):

| Level | When | Path |
|---|---|---|
| No spec change (former lane 0) | Existing ACs already define the wanted behavior (bug), or observable behavior does not change (refactor, dependencies) | No spec work: admit a single-task BUILD Work citing the existing ACs (§5). |
| Detail-level (absorbs former lanes 1–2 and `SpecChangeWorkflow`) | ACs or feature behavior change without altering shared contracts, feature list, REQ bands or `ontology.md` | Queue `adjust` and run `SpecCycleWorkflow` under §5, including the separate full-mode route for a layer-separation `adjust`. |
| Outline-level (former lane 3) | New features, structural additions/redesign, layered layout migration, or changes to Outline-owned shared documents or REQ bands (§4) | Record `outline_revise`, run `SpecOutlineWorkflow`, then follow human outline review and `outline_approve` with a cycle using the scope rules in §5. |

System 1 answers typed Noul questions over only
the request, requirement titles and cited criteria (never target program output); code maps answers
via a truth table and returns a `change_level` of `none`, `detail` or `outline`. An unsettled answer
(probability in `[0.3, 0.7]`) that can change the outcome yields the largest possible level and
sets `ask_user`. The owner confirms the level. Any spec change needs fresh human approval on
GitHub.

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
    after a migration); see §5 for dispatch. Reviewers stay read-only and report layer and L1/L2
    readability issues only as non-blocking notes on text changed in the run. Send needed shared
    changes to Outline (`outline_proposals`).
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
  `applied` marks workflow-consumed `outline_revise` or `adjust` directions. Both headings are
  required; `## Directives` may be empty only for `outline_approve`, `park` and `resume`.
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
  commits outside `spec/` never invalidate a review. Generated STATUS is not readiness or
  approval authority.

## 5. Graphs and workflows

SPEC uses LangGraph `StateGraph` topologies registered with `temporalio-langgraph` and
`InMemorySaver` only. BUILD uses a native Temporal workflow and interprets registered graph data.
Temporal owns durability, retries, waits and budgets. Provider calls run in Activities; routing
and state updates run deterministically in workflows.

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
  `SpecOutlineWorkflow` with `scope` requires at least one edit; it preserves unplanned
  sections and files verbatim.
- **`verify`:** `{fid: reason}` map. For cycles, `verify` includes the edited target feature(s)
  plus any read-only dependent features. Scoped cycle targets need a prior passing merged SHA
  for diff review. If the baseline is missing, stop without widening. Out-of-scope features run
  **no feature loops**.
- **Anti-widening:** never expand scope or silently fall back to full mode on failures or
  continuation. The Director independently verifies actual changed paths and hunks with Git
  against `base_commit` before publication or follow-up.
- **Full mode (`scope` omitted):** only with explicit owner authorization and clear notice: first
  Outline/first Detail of a new/undetailed project, structural additions (new files/features or
  REQ bands) or full structure changes, layered layout migration and its full verification cycle, or a
  layer-separation `adjust` with `features: [<named features>]` (never as `micro` or `focused`).
  After `outline_approve` on a revised or scoped outline, build a new narrow cycle scope rather
  than assuming all features, except for the authorized full verification after migration.

### SpecOutlineWorkflow

1. `outline` writes/revises the §4 layout under the scoped execution contract, from the brief,
   pinned source when supplied, and confirmed `outline_revise` directions. It reports each
   directive's status.
   - **Deterministic layout migration (`SpecOutlineInput.layout_migration: "layered"`):** apply
     the migration admission rules in §4 and the full-mode contract above. Before the writer
     pane starts, a deterministic activity runs `migrate_to_layered` (CLI:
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
     `toml spec-graph` block in `contracts/index.md`). The post-migration cycle verifies every
     feature because its basis changed, but runs Detail only for the usual full-mode Detail scope.
   - **Editorial pass:** apply §2's language rule and §4's writing layers and file ownership.
     Write L1 last, keep new/undetailed REQs to one intent line without bullets, and never shrink,
     summarize or delete existing `AC`/`Verify`. Write each shared rule in one sentence with
     owner and related features (stating exceptions or deferring to the owner), then self-check
     L1–L4. Keep sentence-style guidance for new/revised text in legacy/split layouts. See
     `pf-spec-author` for the authoring procedure and Korean examples.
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
   - **Scoped Detail:** edit only targets in `scope.edits`, under the scoped execution contract.
   - **Full-mode Detail:** if no cycle has completed Detail, include all features; otherwise
     include features named by carried findings,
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
     invalidate a pass. Missing basis (or a layout migration, which changes every feature's basis)
     is not reusable in a scoped or source-pinned run. In full mode,
     reuse remains approval-local and requires the same REQ band; verify the union of Detail,
     changed features, carried findings and features without a valid pass.
3. **Feature children:** launch a `SpecFeatureWorkflow` per in-scope feature with
   `max_parallel` default and cap **4** (lower for single-feature / `micro`); independent of
   provider slots (§8).
   Activities create each child's Specs task branch/worktree serially (`wt/<project>/<fid>-c<n>`);
   provider panes use per-node working folders instead.
4. **Selective merge (`merge`):** in index order, merge only each passing child's exact
   `verified_commit`, never its ref. If the branch tip differs, record `conflict` and refuse.
   Failed/conflicted, out-of-scope, question-blocked and outline-proposal drafts are kept, not
   merged; cycle records name their branches (worktree paths derive from them). Serialize returned
   questions before gating. Mark `adjust` applied only if every recipient Detail reports
   `applied` or `not_needed` with reasons and every recipient passes and merges. Record partial
   results and leave the direction `queued`.
5. **Integrated review (`integrated_review`):** for scoped runs (`focused`/`micro`),
   run **one** integrated model review **only** when the run is **review-ready scope-eligible**
   (all required in-scope features have valid passes in current state and no blocking/outline stop);
   otherwise skip integrated review so the scoped result stays draft and stops. When run, review
   the merged `spec/` digest against pinned approval `D-<n>`, its outline commit/digest and exact
   brief, direction and ADR blobs. Check intent (`## 설계 선택` included) and cross-feature
   conflicts; tag each finding `detail|outline` and give feature/REQ. No Outline pane transcripts or
   summaries are inputs.
6. **Readiness gate (`readiness_gate`):** applies §6 to the exact `spec/` snapshot, even when
   integrated review is skipped.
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
     one run); auto-continues on wake without asking or widening scope unless the owner has asked
     to stop or park.
8. **Cycle record & STATUS:** writes `cycles/C-<n>.md`, regenerates `STATUS.md`, commits outside
   `spec/`, emits the cycle-end notice and ends; `blacksmith` wakes.

### SpecFeatureWorkflow and spec_feature

- **Legacy/full mode:**
  `spec_feature` routes `[detail → commit_detail] → find_fix → commit_find_fix → review`.
- **`focused` / outline-approval follow-up mode:** runs targeted edit/Detail and independent review
  with **no separate full issue hunt** (`find_fix` does not perform an un-scoped hunt across
  unchanged text); verify-only features in `scope.verify` without `edits` run read-only
  verification against their cited reasons with no edits.
- **`micro` mode:** follow the single-feature route in the scoped execution contract above.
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
  search again; it handles only open review findings.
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
non-retryably. Outline and the integrated reviewer read the admitted paths from a clean detached snapshot (read-only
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

### BUILD (`WorkRunWorkflow`)

BUILD uses the [Core work 2 execution model](../../Core/docs/EXECUTION_MODEL.md). The
Director translates the confirmed request into a content-only WorkSpec draft; it does not write
assignments, graph data or control records. Single-task changes still use the `build` Team, not an
Officer. `productforge-build` supplies the Director procedure.

1. **Admission:** verify the draft names `team/build`, contains one exact approved Specs PR
   head (§7) and one target base commit still on the prepared integration branch, and maps each
   criterion `ac-<n>-<m>` to the exact `AC-<n>-<m>: <text>` at that pin. `constraints` is bounded
   data: `change_level` is `none`, `detail`, `outline` or `new` (first build of a new spec);
   `max_tasks` may lower the method's implement-node limit.
   Admission resolves the Team and target locally, pins the live Core contract, and publishes the
   immutable draft, validated WorkSpec and resolution receipt together. Changed acceptance or
   authorization must go through Admission again.
2. **Run binding and composition:** `WorkRunWorkflow` takes only `{work_id, work_spec_revision}`.
   It reloads and verifies the admission, rechecks the target and binds the run to that revision.
   A Work stays `admitted` until its predecessors complete and it acquires the integration branch
   lock. Eligible branch waiters acquire the lock in admission order, not poll order. Send one notice
   when a Work starts waiting and one when it enters `running`. Poll with backoff from 1 to 30 minutes.
   A failed, cancelled, blocked or unknown predecessor returns it to the Director. Release the
   branch lock at terminal state unless integration cleanup was refused and recorded as a blocker.
   Reclaim a stale lock only when Temporal confirms the holder is no
   longer running, the integration checkout is clean with no merge in progress, and hc shows no live
   integrator pane for that run. Record reclamation or why it is blocked. After acquiring the lock, re-read the
   integration head and require it to descend from the admitted base; include predecessor result
   references in the new GraphSegment's inputs.
   For each segment the Team's bound Manager receives the admitted objective, target summary,
   eligible executors, usage decisions and any carried gaps/findings.
   The cited REQ sections, ACs and Verify text come from the Specs pin; in `layered` this includes
   the linked `details/` files for each cited REQ (including links through another detail file).
   Missing detail fails preparation. The Manager emits graph data only, or returns questions
   when the admitted work is blocked. Use the [Team registry](config/registry.json) and
   [executor registry](config/executors.json) for bindings.
3. **Method `build` v1:** at most 12 scoped implement nodes, each followed by exactly one
   independent review of its exact output. A review node has one graph attempt; rework is only
   via a failure edge back to its implementation, with at most two traversals. Review success
   unlocks dependent implementations; overlapping scopes must be ordered. Together implement
   scopes and criteria must cover the segment's admitted work without widening it. A single
   integrate handler joins all review paths and merges only the reviewed commits; its fixed
   executor handles conflicts only. For an unresolved merge, returned spec questions, a provider
   limit or invalid integrator output, abort an unfinished merge only while the WorkRun holds the
   lock, the checkout is on the admitted branch at the recorded pre-merge head, `MERGE_HEAD` is the
   reviewed commit, and no path outside that merge has changed. Save and record the merge files in
   the run directory first. An abort does not move the branch. If cleanup is refused, record why,
   retain the lock for stale-lock checks, and preserve the questions or provider-limit wait outcome.
   Roll back a rejected committed merge only while holding the lock on a clean checkout at the
   exact recorded output. Save and record that commit under `refs/productforge/rollback/<work_id>/<n>`,
   then compare-and-swap the branch to the pre-merge head and update the checkout without resetting
   the branch again. If the branch has moved, refuse and record the observed head. A single
   mechanical check follows integration. The evaluator is never a
   graph executor. ProductForge compiles the
   bounded graph into Core `GraphSpec`, nodes, edges and assignments, and validates the method
   and OperationKit graph before execution. One corrective prompt is allowed; a still invalid
   graph returns to the Director without task execution.
4. **Interpreter:** OperationKit schedules dependency-ready nodes in stable order within the
   [Team registry](config/registry.json) cap; registered Activities run the effectful steps. Usage
   policy and provider classifications are owned by [`usage_policy.py`](src/productforge/usage_policy.py).
   The Workflow records observations and waits on Temporal timers for resets or reroutes a
   not-yet-started assignment within the same admitted role in model-guide order, recording a new
   assignment generation and its evidence. Unknown usage or a detected provider-limit error is
   not availability: the Manager, graph nodes and evaluator wait and re-observe with backoff
   from 5 to 30 minutes, up to 6 hours per decision point, then return work to the Director
   with the reason if still blocked by usage. Definite activity failures can take failure edges;
   an unknown effect outcome stays unresolved and is not permission to repeat the effect.
5. **Evaluation and continuation:** after each segment closes, code runs the command Verifies
   for all admitted criteria on the current integration head. Each check and command Verify runs
   in the target worktree with plain `bash -c`, resolving tools from the environment the Worker
   inherits from the account's interactive shell (see [`productforge-runtime`](.agents/skills/productforge-runtime/SKILL.md)).
   Commands are not sandboxed and have a 15-minute timeout each. The independent EvalOfficer judges every admitted criterion
   with current evidence and reviews the full integrated diff for cross-task conflicts. A
   criterion passing in an earlier segment must still pass now. `complete` requires a completed
   graph and all admitted criteria `satisfied` in the current assessment. `RemainingWork` records
   the `unmet` or `not_run` gaps. Without a WorkSpec `continuation_policy`, return to the Director
   after the first incomplete segment. With a policy, continuation targets only the gaps with
   the same Manager, within admitted bounds and the ceilings in the [Team registry](config/registry.json).
   Reaching a bound, a spec question or an exhausted admitted budget
   returns work to the Director; technical stops can yield `failed`. Return the integration head,
   recorded segment count, assessment reference, questions and summary. The Director routes returned questions into
   the Specs records (§4), not into another affected run with the same missing decision.
6. **Records:** ProductForge keeps `draft.json`, `workspec.json` and `receipt.json` under
   `work/<work_id>/r<revision>/` in its State. Core-validated WorkRun revisions, GraphSegments,
   graph definitions and assignments, GraphCheckpoints, RunEvaluations, CompletionAssessments
   and RemainingWork are immutable under `work/<work_id>/records/<Type>/`. Effectful graph
   Activities bind ExecutionIntents and ExecutionReceipts; observed usage and immutable evidence
   artifacts are Work-local. A completed WorkRun pins the accepted integration head by artifact
   reference. The collector verifies the terminal records and retains the Temporal result at
   `work/<work_id>/r<revision>/results/temporal.json` without replacing a retained result.
   If a verified Temporal execution fails before creating a WorkRun, collection reports the
   failure summary without claiming verified WorkRun evidence. For returned questions, collection
   reports the matching Q IDs from the project checkout, if known.

## 6. Spec readiness gate

A spec converges and may be marked ready for review only when all five hold (missing/malformed
files fail closed):

1. No open blocking question (`questions/Q-<n>.md` with `blocking: true`, `status: open`).
2. Every `REQ-<n>` has `AC-<n>-<m>` criteria each with a command-checkable or observable `Verify`.
3. Every feature passed its `spec_feature` loop in current state; no open high-severity finding.
4. The integrated review (`spec_macro_review`) passed at the exact `spec/` digest checked by
   the gate.
5. Structure: `outline_check` accepts the `layered`, `split` or `legacy` layout (§4); links resolve, every spec
   file is reachable from `spec/index.md`, each `REQ-<n>` belongs to one feature inside its band,
   and the current outline has a confirmed `outline_approve`.

## 7. Targets and Git

- **Specifications repository (`Vaults/Specs`):**
  - Persistent branch `<project>` from `main`; feature task branches `wt/<project>/<fid>-c<n>`,
    worktrees under `Tmp/worktrees/Vaults/Specs/`. Workflow Activities create, commit and merge
    feature worktrees. Task branches/worktrees referenced by cycle records stay.
  - A **draft PR** from `<project>` to `main` opens at the first Outline; `blacksmith` pushes
    `<project>` and updates it after every completed Outline round and cycle. Mark it ready only
    on convergence (§6), at the pushed head with no newer queued `adjust`; return it to draft
    before starting another revision.
  - Outline approval is a direction record (§4), not GitHub approval. Only the owner's human
    account approves and merges specification and implementation PRs. A Specs approval is for
    the exact reviewed commit, subject to ruleset, CODEOWNERS and dismissal of stale reviews;
    the machine account authors branches and PRs only. See `spec-git` for Git procedure.
- **AgentFabric Operation target** (unchanged): stream `dev/<operation_id>` with `branch-flow`;
  user approves and merges stream→`main`; ProductForge waits in `PENDING` until merge then syncs.
- **External target** (unchanged): branches `pf/<project>` and `wt/pf/<project>/<task>`, worktrees
  at `Tmp/worktrees/External/<repo>/<branch>`, PRs under that repository's rules. Implementation
  PRs cite `Specs@<sha>` and requirement IDs; implemented status uses a separate Specs PR.
- **BUILD task cleanup:** collecting a verified `complete` WorkRun removes its recorded clean
  task worktrees and corresponding task branches only when their exact recorded tips remain
  merged in the integration branch. Unmerged, dirty, locked, changed or unrelated checkouts and
  branches are not forcibly removed. Cleanup outcomes are reported separately from the BUILD result.

## 8. Runtime binding

- **Temporal:** use the Host service and [runtime binding](config/runtime-binding.json).
- **Worker & provider panes:** ProductForge Worker runs in its own `hc` terminal. Registered
  Activities run provider nodes in fresh interactive panes, never one-shot print modes, with
  commands resolved from the executor registry. Provider panes run with `hc run --bg --no-notify --outlive-parent --name <name> -- <cmd>`
  (deterministic name ≤32 chars `[a-z0-9_-]`, hashed if longer). Activities reconcile before launch
  (adopt valid result, else reattach live pane, else launch), pass prompt file + one-line trigger,
  validate one JSON result (`summary` prose, hashes in named fields, one corrective prompt), and
  heartbeat during `hc wait --timeout 20` (`hc get` status `{app, state, kind, msg}`; never
  infer status from the screen). Added result fields are optional; reconciliation still requires
  the matching review pin (§5).
- **Provider slots:** Outline, feature nodes, integrated review and BUILD provider panes take a
  host-local per-harness lease (`productforge.provider_slots`) before launch, using `max_panes`
  from the executor registry. Reconcile leases by deterministic pane name; a live pane counts
  until cleanup. Slot waiting heartbeats and costs no review. BUILD also gates on usage (§5).
- **Activity limits:** Spec provider Activities allow 3h start-to-close, a 35s heartbeat timeout
  and up to 5 attempts, backing off from 30s to 10min (default; owner may change). BUILD effects
  allow 3h schedule-to-close, a 45s heartbeat timeout and up to 3 attempts with backoff.
  Mechanical checks rerun idempotently on retry. After heartbeat loss, a pane Activity retry
  first adopts the surviving pane or its existing valid result.
  Deterministic input errors are not retried; an unreconciled effect may still stop the run.
  Activity retry does not grant additional graph attempts.
- **Deployment:** deploy changed graph code only with no active workflows.

### Director workflow completion

See [`productforge-mode` §5](.agents/skills/productforge-mode/SKILL.md#5-wake-option-a-and-unavoidable-restart-reconciliation)
for wake and unavoidable-restart reconciliation.

## 9. Policy changes and retired workflows

Mode rules, readiness gates, approval rules, graph shapes, Director SOUL and Director authority
boundaries change only on explicit owner decision. Proposed skill and SOUL changes stay small,
apply across projects and omit project details. The `dialogue` role, `pf-dialogue` skill and
Dialogue pane, and `SpecRoundWorkflow`, `SpecMacroReviewWorkflow` and `SpecChangeWorkflow` are
retired for new runs. Historical records remain as described in §4.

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
  `States/Operations/productforge/notify-threads.json`. The Host-provisioned bot needs Discord
  permissions "Create Public Threads" and "Send Messages in Threads" (owner-configured).
- **Templates & summaries:** use [notice templates](config/notice-templates.ko.json) (lookup
  `<node>.<phase>[.<status>]`, with `feature.` or `cycle.` keys preferred when applicable,
  then `default`). Workflow facts supply progress and elapsed time; events configured as muted
  record `muted` and never send. Provider `summary` stays short Korean (1–2 sentences, ≤200 chars, no hashes/paths/IDs;
  validation ≤300 chars with Hangul); raw `detail` stays in the outbox.

## 11. State, effects, recovery and context preservation

- `States/Operations/productforge/` holds run records and node workspaces under `runs/`, BUILD
  records under `work/` (§5), notice routes/outbox, leases in `provider-slots/` and atomic evidence maps in
  `source-maps/<project>/<fid>.json`. The reconstructable source snapshot is
  `Tmp/worktrees/pf-source/<project>-<sha12>/`; reuse only a clean detached worktree at the pinned
  commit in the same repository.
- All resume context lives in `Vaults/Specs` records (`brief.md`, `directions/`, `cycles/`,
  `questions/`, `decisions/`, generated `STATUS.md`) and ProductForge State — never only in
  conversation or Temporal history. Effects (panes, Git ops, PRs, notices/threads) carry stable
  IDs and reconcile before retry. On Worker restart, Temporal replays Workflow history; pane
  recovery follows the Activity reconciliation limits in §8. Temporal restart uses PostgreSQL.
- **Safe boundary:** let running work reach a boundary before entering `INTERVIEW`. Park or
  switch only with no workflow running; otherwise propose waiting or ask for an explicit owner
  stop. Park and resume require confirmed direction records. See `productforge-mode` §4 for the
  session switch and record procedure.

## 12. Not in scope

A Web console and recovery from operator-error restarts. See the Director SOUL for the single-project
conduct boundary, §7 for PR authority and §10 for notice authority.
