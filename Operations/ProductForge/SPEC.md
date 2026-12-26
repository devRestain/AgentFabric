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
| Director (`blacksmith`) | Routes owner input and operates admitted Work (§3). The [Director SOUL](director/blacksmith/SOUL.md) owns its authority and write boundaries. |
| Outline and Detail writers | Follow the document ownership and write scopes in §4 and the workflow steps in §5. |
| Feature fixer, feature reviewer and integrated reviewer | Fix or independently judge the scoped evidence as defined in §5. A reviewer never reviews its own output. |
| SPEC Manager (`spec_manager`) | Allocates Cycle rework (§5); produces data only, never edits, reviews the whole spec, or asks the owner. |
| BUILD Manager | Composes one segment's graph data from admitted Work and evidence (§5); does not execute the tasks. |
| Implementers, task reviewers and conflict integrator | Implement the assigned scope, review independently or resolve the assigned integration conflict (§5). |
| EvalOfficer | Independently judges the admitted criteria at the closed segment and, where applicable, the integrated result; never executes a graph task (§5). |
| System 1 | Assists approved-spec change-level intake only (§3); it generates no text, never runs as a graph node and never decides a gate. |
| Approver | Owns human approval and merge (§7). |
- **Korean plain-language spec rule:** `spec/` documents, `brief.md`, `ontology.md` and `STATUS.md`
  are written in plain, friendly, easy-to-read Korean except technical terms and proper nouns. Gate
  markers keep their exact form with Korean content: `## REQ-<n>: <제목>`, `- AC-<n>-<m>: <기준>`,
  `  - Verify: <...>`. See §4 for editorial targets and reviewer treatment.

### Executor registry and skill binding

[Executors](config/executors.json) owns harnesses, role SOULs and skills, and local and API role bindings.
[Role bindings](config/role-bindings.json) owns ordered model selections; the [Team registry](config/registry.json)
owns Team definitions, and the [model guide](config/model-guide.md) owns executor fit.
Admission records the ordered model selections and digest for the admitted Team's Manager,
candidates (including composite internals) and evaluators. Rebinding affects new Work only;
already admitted Work uses its pinned selections and model guide. The harness must still admit
every executor in that Team's snapshot; unrelated role additions and alias removals do not
invalidate the snapshot. Activities
render one role brief from the bound SOULs and skills, name prohibited skills, and disable harness
skill discovery. The Worker writes role files before launch. See `productforge-runtime` for
executor operations and `blacksmith-profile` for Director setup.

## 3. Stages, modes and Manager router

### Lifecycle stages

1. **Intake (optional):** only when the idea is immature or lacks a reference; `blacksmith` writes
   `<project>/brief.md`. A sufficient source (e.g. a clear GitHub issue) goes straight to Outline.
2. **Outline:** the `spec_outline` method prepares and checks the §4 layout (§5). Draft PR
   publication follows §7.
3. **Outline review (human, unlimited):** owner reads `spec/` directly and gives `outline_revise`
   (next Outline round) or `outline_approve` via `blacksmith`.
4. **Cycle n & continuation:** the `spec_cycle` method takes the approved outline through Detail
   and verification (§5). Owner adjustments queue for the next admitted Work.
5. **Converged, PENDING & BUILD:** on convergence (§6), `blacksmith` marks the draft PR ready for
   review and waits in `PENDING` until the owner merges (`APPROVED`). An explicit owner
   build request enters BUILD against the approved `Specs@<sha>` (§5). A spec defect returns to
   the Director for `INTERVIEW` and spec revision (requiring a new owner merge).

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
| 3 | `PENDING` | Current spec PR is `open` with `draft: false` (ready for review, not yet merged), and no newer unapplied `outline_revise` or queued `adjust` exists. | Wait indefinitely for the owner to merge on GitHub; costs no model call. |
| 4 | `BUILD` | Spec PR is `merged` with `<project>` matching `main`, no open spec PR, no newer unapplied `outline_revise` or queued `adjust`, **and** an explicit owner build request or active BUILD Work for that `Specs@<sha>`. | Admit and run BUILD Work (§5), or reconcile the existing Work. |
| 5 | `APPROVED` | Spec PR is `merged` with `<project>` matching `main`, no open spec PR, no newer unapplied `outline_revise` or queued `adjust`, and no active build request/run. | Spec approved at `Specs@<sha>`. Wait for an explicit owner build request or approved-spec change request; never auto-starts `BUILD`. |
| 6 | `OUTLINE_REVIEW` | `spec/index.md` exists without a confirmed `outline_approve` for the current outline; or any `outline_revise` is newer than the latest `outline_approve`, including an applied revision; or the latest cycle stopped on an `outline`-level finding with no newer `outline_approve`. | Owner reviews `spec/` and directs revisions or approval via `blacksmith`. Confirmed `outline_revise` routes to Outline Work; `outline_approve` routes to Cycle Work. |
| 7 | `READY` | Latest cycle ended `converged` at the current `spec/` digest, no newer queued `adjust` exists, and the spec PR is still draft (or not yet marked ready). | `blacksmith` pushes `<project>` if needed and marks the draft PR ready for review (entering `PENDING`). |
| 8 | `HALTED` | Current outline is approved and latest cycle ended `stop` for a non-question, non-outline reason (no progress, cycle budget exhausted, invalid integration directions, or execution error), with no newer queued `adjust`. | Report findings and kept task branches. Await owner direction (`adjust`, `outline_revise` or `park`), or an owner-confirmed full-mode continuation while budget remains or the latest integrated record qualifies for the free review (§5). |
| 9 | `CYCLE` | Current outline is approved and at least one condition holds. No cycle has run under it, the latest cycle ended `continue`, the latest cycle stopped on questions that are now closed, the `spec/` digest changed after convergence, or an `adjust` is queued. | Reconcile active Work first; its segments continue internally (§5). New Cycle Work requires owner confirmation for a new proposal or following an unfinished returned or failed Work, regardless of the derived mode. |
| 10 | `INTAKE` | No `spec/index.md` exists yet (whether `brief.md` is absent or in progress). | Hold optional intake conversation writing `brief.md` (or record a sufficient source), then propose Outline Work. |

See §11 for the workflow boundary before a mode transition or project switch. A slice uses these
same stages, not a new project mode. Serialize slices for a canonical target: do not start the next
slice until the preceding candidate is owner-merged into the verified default branch or withdrawn
and its restored intent reviewed (§7). A Cycle plan amendment is not an unapplied Outline write;
confirm it before the current `outline_approve`. Unknown disposition, authority drift or scope
expansion stops the affected work. Propose independently mergeable slices rather than widening.

### Manager router

`blacksmith` classifies every owner input:

| Class | Basis | Action |
|---|---|---|
| Maturing conversation | Idea lacks basis or reference | Exploration and intake conversation → write/update `brief.md` |
| Exploration | Owner wants to think through an open product question | Hold with a blocking Q if the topic could change an existing spec → explore without starting Work → Q for open points, ADR for confirmed decisions → record the agreed route and release the hold |
| Start outline | `brief.md` or sufficient issue exists, no outline yet | Propose Outline Work |
| Outline revision | Outline not approved, or outline-level change | Record `outline_revise` verbatim → propose Outline round |
| Outline approval | Explicit owner approval words | Record `outline_approve` → run the next Cycle |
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
not repeat the proposal if the owner has already explicitly approved that exact execution. For a full-mode
continuation, show the open rework and remaining cycle allowance instead of preallocating feature tasks. Outline
approval alone is not confirmation of a different cycle proposal. Reconcile the admitted Work
revision (§5) before drafting a distinct Work with a new pin. Apply the scoped execution contract.

### Approved-spec change levels

Every request on an approved (merged) spec uses System 1 assist (`productforge.lanes`) and owner
confirmation (which the tiny scope proposal may carry jointly; never bypass System 1):

| Level | When | Path |
|---|---|---|
| No spec change (former lane 0) | Existing ACs already define the wanted behavior (bug), or observable behavior does not change (refactor, dependencies) | No spec work: admit a single-task BUILD Work citing the existing ACs (§5). |
| Detail-level (absorbs former lanes 1–2) | ACs or feature behavior change without altering shared contracts, feature list, REQ bands or `ontology.md` | Queue `adjust` and run Cycle Work under §5, including the separate full-mode route for a layer-separation `adjust`. |
| Outline-level (former lane 3) | New features, structural additions/redesign, layered layout migration, or changes to Outline-owned shared documents or REQ bands (§4) | Record `outline_revise`, run Outline Work, then follow human outline review and `outline_approve` with a cycle using the scope rules in §5. |

System 1 answers typed Noul questions over only
the request, requirement titles and cited criteria (never target program output); code maps answers
via a truth table and returns a `change_level` of `none`, `detail` or `outline`. An unsettled answer
(probability in `[0.3, 0.7]`) that can change the outcome yields the largest possible level and
sets `ask_user`. The owner confirms the level. Any spec change needs fresh human approval on
GitHub. In a slice, apply this rule to behavior governed by an effective approved spec, not
historical target change contracts. If every touched feature is already SpecHub-authoritative,
proceed as an ordinary SpecHub-authoritative change in the slice envelope, with no promotion
step. A pure fix cites the active pin and leaves references and trace unchanged. Otherwise apply
authority per feature; lack of a full baseline does not force a whole-product Outline.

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
  <project>/cycles/C-<n>.md                cycle record, written by the Cycle method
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

### Opt-in sliced map and feature authority

Keep one project per canonical `(repo, component_root)` from its first confirmed slice. Existing
projects and map readers remain unchanged unless explicitly opted in. The sliced layered map
appends a fifth column `목표 권위` (`specs` or `target`) to the existing four: it records destination,
not activation. Map touched features as needed; unmapped continued behavior stays target-owned.
Neither map coverage nor any project-level marker certifies whole-product coverage.

For a `target` row, put one `## Target locator` fenced `json` block in its feature index:
`{"path":"Operations/Example/SPEC.md","section":"Search"}` (use `symbol` instead of `section`
for source/test evidence where undocumented). Paths are repository-relative. A target requirements
file is either one title plus a link to `index.md` (no REQs), or current change-only terms under a
`## Change contract` label with the existing REQ/AC/Verify grammar. A `specs` row carries the full
current norm and uses stable feature IDs and disjoint REQ bands. Do not copy shared rules or treat
an old change contract as the current norm. Greenfield full-baseline projects still use their
approved Specs workflow. Effective authority and transfers for continued targets follow §7.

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
  A slice `outline_revise` adds one `## Slice plan` section with a single fenced UTF-8 `json`
  `SlicePlan` (32 KiB max). Its keys are:
  - `slice_id`: initiating D ID; `source`: `{repo, component_root, commit, read_roots}` (canonical
    identity, exact lowercase commit and declared repo-relative read roots, not machine paths).
  - `change[]`: `{feature, description, requirements?}`; `preserve[]`:
    `{feature, invariant, evidence, requirements?}`; `exclude[]`: descriptions. Evidence supplies a
    pinned `path` and one `line`, `section` or `symbol`. `requirements` names exact `REQ-<n>` IDs.
  - `edited_features[]`, `verify_only_features[]`, `transfers` (feature → `specs|target`),
    `spec_scope` (existing `{mode, edits, verify}` without `base_commit`), `spec_adds[]` (exact
    project-relative new paths), `target_paths[]` (exact repo-relative BUILD files; both sides of
    a rename). IDs, paths and entries must be distinct where applicable; verify-only gets no writes.
  The initial confirmed plan is the Outline envelope. Cycle and BUILD use the applied initiator or
  the latest confirmed amendment with the same slice ID and target. Amend the record by adding a D
  record, never rewriting the confirmed plan. Abandonment uses a confirmed `outline_revise` with
  the original slice ID and a second fenced `json` block under `## Slice abandonment` listing all
  restored feature IDs (§7); it is not a Cycle/BUILD plan.
- **`cycles/C-<n>.md`** (numeric `<n>` order, written by the Cycle method): cycle number, base
  commit, `final_commit` (the spec snapshot after any feature merges and before writing records),
  outline approval, carried inputs, per-feature results (`pass`, `budget_exhausted`, `needs_human`,
  `conflict`, `scope_violation`, `outline_proposal`, `prerequisite_failed`), review counts, findings, retained branches
  and commits, changed/merged features, integrated verdict, digest and findings (`detail|outline`),
  gate result and continuation decision (`continue`, `converged` or `stop` with reason).
  New keys are optional so older records still validate and render:
  - `inputs`: `carry_source_questions` (Q IDs), `excluded_findings` (count), `answered` (rows of
    `question`, `requirement`, `feature`, `adr`) and legacy `source` (`repo`, `commit`, `paths`).
    Slice Cycles instead retain `inputs.slice = {slice_id, direction_id, plan_blob, specs_commit,
    source, evidence}`: exact approved D blob, Specs base, plan source identity/pin and per-feature
    evidence manifests (repo-relative path → `{blob, lines}`).
    `inputs.carried_from` may cross approvals; `inputs.adjustments` records first attempts for the
    budget. In the full-mode loop, `inputs.bootstrap: true` identifies the free review; `inputs.plan`
    records assignments, deferrals (including a deferred feature's own findings), summary, derived
    order, prerequisites and reference selectors. `detail.commit` is the cycle base; `detail.changed_features` combines pre-cycle edits
    and merged features whose Detail ran. Optional `detail.scope`, `reasons`, `skipped` and
    `findings_status` (per-feature rows of `feature`, `requirement`, `status`, `note`) explain it.
  - `features.<fid>.detail_ran`, `verified_commit`, `basis` (`sha256:…` or empty), `review_modes`
    (`full|diff`), `adjustments` (D ID → `applied|not_needed|not_applied`), `evidence_requests`
    and dispatched `references` (`commit`, `path`, `blob`).
  - `integrated.pins` (`outline_approval`, `outline_commit`, `outline_digest`, `brief`,
    `directions`, `decisions`); optional `integrated.directions` (IDs `I-<cycle>-<n>`,
    `question_id` for an owner question) and `integrated.previous` (earlier IDs, statuses and notes).
    `adjustments_status` records each supplied D's `status: applied|queued`, `features` (per-feature
    status) and, for a managed plan, `directives` (`D<k>` → `applied|not_needed|not_applied|deferred`).
- **`questions/Q-<n>.md` & `decisions/ADR-<n>.md`:** unchanged formats (`blocking`, `requirement`,
  `raised_by`, `status`, `answer`; `status`, `context`, `decision`, `consequences`,
  `source_question`). Answered questions become ADRs cited by the spec while keeping `Q-<n>.md`.
  Exploration uses the same records: a non-blocking Q holds an open point, and an ADR body may hold
  the owner's words, excluded options, evidence and the condition for reopening. These records, not a
  conversation or its summary, carry decisions across compaction and sessions.
- **Investigation notes:** a window opened with the shared `investigation-window` skill keeps its brief
  and note under `States/Operations/productforge/investigations/`. A note is evidence only. An ADR that
  adopts its conclusion cites the source URLs and the note digest; other notes change no record.
- **`STATUS.md`:** deterministically rendered by `productforge.status render` from records only
  (`brief.md`, directions, cycles, questions, decisions, feature files, PR link) with a static
  Korean template; never hand-written. Shows derived stage/mode, outline approval state, per-cycle
  results, open integration directions, recent allocation and deferrals, remaining cycle allowance,
  open questions, queued adjustments and `재개 지점` (resume point). The feature list
  shows `재검증 대기` when a later recorded change invalidates verification without a newer pass. STATUS is regenerated at the end of every workflow and whenever
  `blacksmith` writes a record. Review evidence pins the `spec/` digest, so record and `STATUS.md`
  commits outside `spec/` never invalidate a review. Generated STATUS is not readiness or
  approval authority. For slices it separates the map's destination from the observed default-branch
  authority and shows dated pending transfers from exact reviewed Specs-merge facts; reviewed
  abandonment is shown separately. Without observations, render authority as unknown rather than
  inferring it from the map, a candidate or PR state alone.

## 5. Graphs and workflows

SPEC and BUILD use the [Core work 3 execution model](../../Core/docs/EXECUTION_MODEL.md).
The native Temporal `WorkRunWorkflow` takes a Work ID and admitted revision. For each segment,
`operationkit.graphrun` compiles the validated, series-parallel GraphSpec into a fresh LangGraph
`StateGraph` with no checkpointer. Parallel branches run as subgraphs within the admitted cap;
a branch's successor need not wait for slower siblings. ProductForge binds registered handlers,
retains the compiled Mermaid drawing as segment evidence, and evaluates the checkpoint outside
the graph. Temporal owns durability, retries and waits; registered Activities perform effects.
The internal `spec_feature` child still uses its registered LangGraph with `InMemorySaver`.

The Work interpreter records usage observations and waits on Temporal timers for resets or reroutes a
not-yet-started assignment within the same admitted role in model-guide order, retaining the new
assignment generation and its evidence. Unknown usage or a provider-limit error is not
availability: provider calls wait and re-observe with backoff from 5 to 30 minutes, up to 6 hours
per decision point, then return work to the Director if still blocked. A node waiting on usage
occupies a parallel slot. See [`usage_policy.py`](src/productforge/usage_policy.py) for provider
classifications and limits.
Definite failures can take failure edges; an unknown outcome stays unresolved, not safe to retry.

### SPEC admission and binding

- The Director submits a content-only draft for `team/spec` and names the ProductForge method
  `spec_outline` or `spec_cycle` v1. Admission resolves `Specs@<40-hex SHA>` to an artifact
  reference at the current project branch head, resolves the checkout locally, and validates
  directions, feature and scope data against that exact tree. The project must exist; Cycle
  requires the current confirmed `outline_approve`. Outline uses the project-local brief. A new
  draft cannot override the brief or supply a target or external source pin.
- `constraints` is a JSON object encoded as a string, at most 512 characters. Outline requires
  `round` and `mode`; Cycle requires the next record number `cycle` and `mode`. The scope rules
  below own the mode-specific fields. Admission resolves confirmed unapplied Outline directions
  and current Cycle approval from the pin; if supplied, their IDs must match the pinned records.
  Cycle `adjustments` names only queued directions. Optional `review_budget`, `issue_cap` and
  `max_parallel` are Cycle bounds, not permission to widen scope or bypass the Team cap.
- Admission canonicalizes the method-specific criteria below and refuses any other criterion set
  or more than Core's 64 criteria. Cycle also refuses if the complete assessment would exceed
  Core's record byte limit. `productforge.admission criteria` previews the draft fields at the
  exact pin without allocating a Work. Admission pins executor selections as described in §2.
  The fixed `spec_method` binds Outline and fixed Cycle segments. The Cycle method also pins its
  interactive Manager independently from the EvalOfficer; the method still instantiates the exact
  nodes and `operation_fixed` assignments from the checked data.
  The interpreter excludes concurrent effects on the same Specs project with a project lock
  and rechecks the exact admitted branch head after acquiring it; an intervening commit stops
  the stale run. Reclaim an abandoned lock only after confirming the old execution is terminal,
  no old provider pane is live or unknown, and the project checkout is clean with no merge in progress.
- The composite feature executor can dispatch only when usage decisions allow every internal
  executor. The Cycle EvalOfficer is gated separately and must be independent of the graph and of
  every internal composite executor. Internal provider launches stay Operation-local (`launches.jsonl`).

Outline receives accepted owner decisions. Feature nodes receive the full text of mapped accepted
ADRs and the source questions/answers. An invalid declared Outline file list gets a corrective
prompt. Outline and feature nodes returning `needs_human: true` must include a blocking question.

### Scoped execution contract (`scope`)

In `constraints`, Outline uses `mode: "scoped"` with a `focused` scope. Cycle uses `mode: "scoped"`
with `scope` (or a non-empty list of preselected `features` under legacy preparation), or
`mode: "micro"` with a `micro` scope. Do not combine `scope` and a non-empty `features` list.
An exact `scope` sets the edit and verification boundaries:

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
  Outline with `scope` requires at least one edit; it preserves unplanned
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
  The owner may also confirm an unfiltered full-mode Cycle to continue an approved, nonconverged
  project. On an unsliced map with open integration directions, only `mode: full` without
  `features` is accepted. Otherwise after approval of a revised or scoped outline, propose a
  narrow scope unless the owner authorized full verification. Opt-in sliced maps do not use this
  loop in v1; earlier directions remain in the records, not in sliced admission or STATUS.

### Slice execution (`scope_ref`)

- A scoped draft names a D ID instead of inline scope (e.g.
  `{"mode":"scoped","cycle":1,"scope_ref":"D-12"}`); the two are mutually exclusive. Admission
  reads the plan from the ordinary Git blob at the exact Specs pin, injects `scope.base_commit`, and
  pins cap, plan, normalized scope, verified authority and the local resolution of the source.
  The independently configured cap defaults to 3 distinct edited or transferred features;
  preservation-only checks do not count but stay bounded by agreed reach and existing graph and
  criteria limits. No other ArtifactReference or Core format is required.
- A first Outline may start without a Specs baseline. Confirm the change, preserve (with evidence),
  exclude and where (target docs/code/tests/trace, spec files/hunks and REQs) with the owner. Use
  only exact `spec_adds` and planned spans, not a layout migration or full fallback. Before or during
  drafting, a writer may request one read-only investigation per attempt (`feature`, `question`,
  exact `paths`). A trusted Activity stages bounded regular blobs at the source commit in a separate
  read-only context; only structured cited findings, disagreement and unknowns return to the writer.
  No target commands, writes, credentials, State/Vault reads or widening. Provisional edits stay
  uncommitted until the resumed writer and boundary checks; a blocking answer discards the draft.
  This is not OS isolation and is distinct from the Director's investigation window (§4).
- Cycle binds the approved Outline and selected `verify` passes. It may start with a full review
  of a selected feature without a reusable baseline, without increasing write scope. Exact structural
  adds belong to Outline. Do not run `find_fix` or invent passes for neighbors. Staged preservation
  evidence and its verdicts are independent of a stub's nonexistent criteria. Pin integrated review
  to the actual merged digest, owner direction, source and evidence manifest. Reuse a pass only on
  a matching feature/band, dependencies, decisions, plan/source and evidence; a relevant gap or
  unclassified blocker stops and requires reconfirmation, never implicit widening.

### Outline method (`spec_outline` v1)

One Work is one Outline round. Each segment runs `write` → `commit`; the first segment prepends
`migrate` when applicable. The writer edits the §4 layout under the admitted scope, using the
brief and confirmed `outline_revise` directions, and reports each directive's status.

1. **Write and commit.**
   - **Deterministic layout migration (`constraints.layout_migration: "layered"`):** apply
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
2. **Evaluation:** the deterministic `productforge.outline-check` v1 EvalOfficer checks the
   exact committed outline without a model review. `outline-check` requires the mechanical check
   (§4) to pass. `directions-applied` credits each confirmed direction unless the writer explicitly
   reports one of its directives unapplied; omitted reports do not count against it.
3. **Disposition:** a blocking question → `return_to_director` (`needs_human`) without the mechanical
   check. Non-blocking questions do not interrupt the round. Outline requires
   `continuation_policy.max_segments: 2`: only a mechanical failure triggers the corrective segment,
   with the exact check failures and unchanged scope. A second mechanical failure returns
   `check_failed`. After a passing check the status is `outlined`; the Work is `complete` if both
   criteria are met and otherwise returns to the Director without another correction. Technical
   or unresolved effect stops can yield `failed`.
4. **Post-step:** write all returned questions, mark the non-declined confirmed `outline_revise`
   directions applied only after a passing check, regenerate `STATUS.md`, commit records and
   send the Outline round notice. The result carries status, final commit, mechanical failures,
   question IDs, unapplied directions and proposals (plus migration evidence when applicable).

### Cycle method (`spec_cycle` v1)

One segment is one cycle. The fixed graph is `prepare` → one `feature.<fid>` per selected feature
→ `merge` (all-join) → `snapshot`. With no selected feature, `prepare` leads directly to `merge`.
The 64-node bound includes the three mechanical nodes; Admission reserves room for every mapped
feature unless exact `scope.verify` bounds the graph.

1. **Prepare:** derive selection from the pinned project head, current approval and owner records
   before instantiating the graph; the `prepare` node materializes the selected worktrees.
   The carry source is the last project cycle with `integrated.verdict != "skipped"`, regardless of
   outline approval. For scoped follow-ups the Director puts only selected findings into the
   scope's `issue` text. Report exclusions without adding a ledger.
2. **Separate Detail and verification scopes (index order):**
   - **Scoped Detail:** edit only targets in `scope.edits`, under the scoped execution contract.
   - **First Detail:** when no cycle with an integrated review has completed Detail, unfiltered full
     mode keeps the fixed parallel graph. The free review below takes precedence. Legacy feature-list
     execution retains its existing selection. No Detail writes on the integration branch.
   - **Later unfiltered full segments:** if the latest integrated review failed and no Cycle in the
     project has used the directions protocol or recorded a bootstrap, run one free review-only
     bootstrap: verify features without a valid pass, then run the full integrated review. Edit no
     spec files, attempt no adjustments and consume no cycle allowance. A legacy pass is not a
     bootstrap, and a later scoped failure cannot restore eligibility. The Manager runs only if there is rework: open
     directions, supplied unfinished adjust directives, carried findings, AC/Verify gaps or unapplied
     answers mapped to features. With no rework use the fixed review-only graph. For any feature in
     these segments without a valid pass or writing assignment, review its own carried items once
     without Detail, `find_fix` or `fix`.
   - **Allocation:** give the usage-gated Manager those items, feature one-liners, relation groups,
     file sizes and remaining segments, not the full spec. The Manager provides goals, assigns each
     whole direction to all its affected features and covers each adjust directive, or defers items
     with reasons. Code derives affected features from `changes`, or from the named features of
     the findings a direction resolves if `changes` is empty. Own items attach to the feature, or
     are deferred together by feature ID. A finding covered by an open direction for one of its
     affected features is not a separate own item, even when the feature takes other directions.
     Deferral keeps work open. Code refuses assignments with shared-file edits, no affected features
     or an unanswered owner question. It allows one corrective turn; if still invalid, send an
     error and return the Work without starting the segment.
   - **Verify:** with an exact `scope`, use exactly `scope.verify`. For other features, reuse passing
     merged evidence across approvals only if the REQ band and hash basis still match. If shared
     text changed, the plan must identify impacted features; verify reuse against the prior shared
     text and unchanged feature text (covering all files of the feature directory in `layered`),
     ADR blobs, source commit and selected evidence **set**.
     Later Detail changes, failed or unmerged verification, or integrated Detail findings still
     invalidate a pass. Missing basis (or a layout migration, which changes every feature's basis)
     is not reusable in a scoped or source-pinned run. In full mode,
     reuse remains approval-local and requires the same REQ band. Managed segments additionally
     check recorded neighbor references for staleness and review assignments plus missing passes.
3. **Composite features:** each assigned feature node invokes one internal `SpecFeatureWorkflow`
   through the composite handler. The interpreter admits no more than **4** concurrent branches
   (independent of provider slots, §8). Activities create task worktrees serially; provider panes
   use per-node working folders. Code groups assigned features linked by a shared direction, a
   shared D record or a reference (including authority). Independent groups run in parallel; each
   group is one chain ordered by compatible `after` hints, then authority count, then feature-map
   order. An earlier directly related assignment without a verified pass blocks its consumer
   before any provider runs (`prerequisite_failed`); keep the consumer's own items and directions
   available for reallocation. Other domain non-passes likewise supply evidence rather than
   failing the graph, so passing siblings can merge.
4. **Selective merge and snapshot:** in derived order for assigned features, otherwise in index
   order, merge only each passing child's exact
   `verified_commit`, never its ref. If the branch tip differs, record `conflict` and refuse.
   Failed/conflicted, out-of-scope, question-blocked and outline-proposal drafts are kept, not
   merged; cycle records name their branches (worktree paths derive from them). Serialize returned
   questions before gating. Mark `adjust` applied only if every recipient Detail reports
   `applied` or `not_needed` with reasons and every recipient passes and merges. Managed plans
   record that evidence cumulatively per directive; the D remains queued until every directive
   is done. Snapshot the merged commit and its exact `spec/` digest.
5. **Integrated review:** the independent Opus EvalOfficer runs outside the graph. For an exact
   `scope` (`focused`/`micro`), run it once only if all required features have current passes and
   no blocking question, outline stop, high issue or unapplied supplied adjustment remains.
   Otherwise skip the review and record its criterion `not_run`. When run, review
   the merged `spec/` digest against pinned approval `D-<n>`, its outline commit/digest and exact
   brief, direction and ADR blobs. Check intent (`## 설계 선택` included) and cross-feature
   conflicts; tag each finding `detail|outline` and give feature/REQ. No Outline pane transcripts or
   summaries are inputs. Without an exact `scope` or slice, also review when a feature fails;
   a feature-list Cycle still records the direction protocol and returns for owner-confirmed
   unfiltered work if it opens directions. Inventory interfaces, cover each high or medium finding
   with a direction or owner question, and judge every
   earlier open direction (including deferred ones) as `resolved`, `partial`, `unresolved` or
   `obsolete`. Once earlier directions exist, focus on them, changed text and its interfaces;
   on unchanged text raise only contradictions or high findings, except for earlier findings supplied
   for explicit recheck. Pass uncovered findings from the latest integrated review, including all
   legacy findings for bootstrap. Recheck each and report it again only if it still holds; these
   findings do not get a `previous` status. Code checks coverage and citations against the pinned
   snapshot; preserve findings with an unknown feature as featureless. Do not invent product
   behavior or uncited external rules. List known edit locations in owner-question directions;
   leave `changes` empty only when the locations are unknown. Write a blocking Q record after
   review. Its pinned answer and any accepted ADR accompany the direction for Manager, feature and
   integrated review inputs, independent of the question's REQ band. Once answered, a direction with
   affected features but no listed edits can be assigned; use the answer and the check to identify
   necessary edits inside each assigned feature. If the direction packet is still invalid
   after one correction, retain findings, store `directions: []` without applying review status
   updates, and stop with `invalid_directions`.
   A valid integrated `resolved` closes a direction irrespective of its allocation or merge results.
   Accept `obsolete` if relevant text was removed, an answered owner question or newer Outline
   can supersede it, or all assigned participants merged. When code closes a direction because a
   path disappeared, its findings remain eligible for allocation and review. After a newer approval
   or owner answer, mark shared-file directions and directions with no affected feature obsolete
   and issue a new
   direction for every edit still needed, shared files included. Open directions and outstanding
   deferrals prevent convergence.
   Admission pins the external excerpts configured for the project, reading config and sources at
   the same AgentFabric `main` commit. Stage them read-only for review, with JSON Pointer extraction
   where configured; cap at 128 KiB per item and 512 KiB total, fail closed.
6. **Readiness evaluation:** the deterministic gate applies §6 to the same snapshot even if
   integrated review was skipped. Cycle admits `gate-no-blocking-question`, `gate-verify-acs`,
   `gate-integrated-review`, `gate-structure` and `feature-<fid>-pass` for each reserved feature,
   using the same feature set as the graph bound above. Project-wide blockers (including any
   missing pass outside a scoped Work, open high-severity issues, unapplied supplied adjustments
   and outline stops) keep `gate-structure` unmet. The review verdict is evidence for
   `gate-integrated-review`, not authority to bypass the gate. If review did not run,
   `productforge.readiness-gate.v1` is the independent evaluator of record.
7. **Disposition (in order):** all criteria satisfied without an outline/question stop →
   `complete` (`converged`); invalid directions, outline finding/proposal or blocking question →
   `return_to_director` (`stop`, route by §3). Scoped and micro Cycles admit no continuation and
   stop after one incomplete segment. An unfiltered full Cycle stops `no_progress` when it assigned
   at least one direction and none of the previously open directions is judged resolved, partial or
   obsolete in this review. Otherwise record `RemainingWork` and continue with cycle n+1 inside the
   same Work, without a Director wake. The segment limit stops as `cycle_budget`; technical stops
   can yield `failed`. A Work is capped at three segments and three repeated-gap assessments; the
   direction progress rule does not depend on whether the unmet criterion IDs change.
   The allowance is three non-converged cycles per Outline approval, since convergence or the first
   Cycle that takes or defers a newly queued `adjust` directive. List that D in `inputs.adjustments`
   only on the first attempt. Admission caps full Work to the remaining allowance plus an eligible
   free bootstrap, within the Work cap. Reattempting a partially applied D does not reset the allowance.
8. **Post-step:** every cycle commits `cycles/C-<n>.md`, applied adjustment records and `STATUS.md`
   outside `spec/`, and sends the cycle-end notice. The terminal result carries the final cycle's
   domain fields and record commit; earlier cycles remain in their committed records. The
   Director wakes at Work completion, not between segments.

### SpecFeatureWorkflow and spec_feature

- **Fixed legacy/first Detail:**
  `spec_feature` routes `[detail → commit_detail] → find_fix → commit_find_fix → review`.
- **Managed Detail:** use the assigned goal, directions, directive subset and own items. Run `find_fix`
  only without a historical passing baseline. Writers, fixers and reviewers get read-only
  `ctx/task.json` and `ctx/references/`: exact verified files from passed earlier chain members,
  base files for other references, and only the assigned external excerpts. Where the owner answer
  settles a direction, it takes precedence, then the rule, verified predecessor text, base text and
  goal. Match field values exactly and link to the authority rather than restating it. Omit missing
  optional citations; a missing authority remains an error. Reference overflow stops the feature, never truncates (128 KiB
  per file and 1 MiB total). Review each direction's check and report unassigned behavior changes
  at least `medium`.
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
  `source/` evidence and `result/`. Beyond the assigned read-only copies in managed segments,
  do not stage the full index, other features, Git data or the brief. The prompt restricts task
  reads and edits to this folder: do not open other features, the Specs
  repository, Git history or other paths. This limits context and token use; it is not a security
  boundary.
- **Scope checks:** apart from the node's result in `result/`, writers may create (including
  `details/<name>.md` in `layered`), edit, rename or delete files only under `work/`
  (`spec/features/<fid>/` in `layered`, or `work/<fid>.md` in `legacy`/`split`); the reviewer may
  change nothing. Trusted Activities check the folder, reject out-of-scope changes or extra files
  as `scope_violation`, and copy back and commit only the writer's feature tree/file.

### Pinned target source in retained evidence

Historical runs may carry `source = {repo, commit, paths}`: a repository path, exact 40-hex commit
and non-empty repo-relative roots at that commit. This is not an input to new SPEC Work drafts.
In source-pinned evidence the Outline and integrated reviewer read the allowed paths from a clean
read-only detached snapshot; feature workspaces used only allowed regular Git blobs, never
symlinks. Treat retained `source/` as read-only.
The retained selection is bounded to 30 files by default, prioritizing base feature citations,
carried findings, then recent map entries. Accepted `sources` refresh map recency only for the
same repository and commit. `evidence_requests` do not add files to the current workspace.
Reject a retained workspace with different membership from the pinned set. With no source pin
there is no source prompt section.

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

The Director translates the confirmed request into a content-only WorkSpec draft; it does not
write assignments, graph data or control records. Single-task changes still use the `build` Team,
not an Officer. `productforge-build` supplies the Director procedure.

1. **Admission:** verify the draft names `team/build`, contains one exact approved Specs PR
   head (§7) and one target base commit still on the prepared integration branch, and maps each
   criterion `ac-<n>-<m>` to the exact `AC-<n>-<m>: <text>` at that pin. `constraints` is bounded
   data: `change_level` is `none`, `detail`, `outline` or `new` (first build of a new spec);
   `max_tasks` may lower the method's implement-node limit.
   Admission resolves the Team and target locally, pins the live Core contract, and publishes the
   immutable draft, validated WorkSpec and resolution receipt together. Changed acceptance or
   authorization must go through Admission again. Slice BUILD additionally names the confirmed
   `scope_ref` and a `{kind:"target_default",repo,branch:"main",commit}` pin. Verify the current
   remote default tip and local ancestry to the clean integration base; resync and re-pin if needed.
   Require exact scoped convergence at the reviewed Specs head. Take all final AC/Verify for each
   transfer or target change contract; otherwise join the explicitly named final REQs to their ACs.
   Preserve-only BUILD checks must join ACs owned by a touched feature without granting neighbor
   writes. Reject a subset or arbitrary old criteria. The BUILD base may be a clean descendant of
   the Outline source pin only if the declared source-root trees are identical. In a slice Admission
   receipt, spec Work stores `authority_snapshot` and `source` directly under `resolution.method_inputs`,
   while BUILD stores them at `resolution.authority_snapshot` and `resolution.method_inputs.slice.source`,
   respectively. An authoritative pure fix needs the default pin and uses its exact active Specs pin,
   without a slice plan.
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
   references in the new GraphSegment's inputs. A slice or authoritative pure fix instead requires
   the exact admitted base for its first segment; continuations use the recorded accepted head.
   For each segment the Team's bound Manager receives the admitted objective, target summary,
   eligible executors, usage decisions and any carried gaps/findings.
   The cited REQ sections, ACs and Verify text come from the Specs pin; in `layered` this includes
   the linked `details/` files for each cited REQ (including links through another detail file).
   Missing detail fails preparation. The Manager emits graph data only, or returns questions
   when the admitted work is blocked. At run binding and composition, BUILD rechecks the Team
   digest and compares only executor selections with the admitted definition (§2). SOUL text,
   skill text and capability prompt or schema edits alone do not invalidate Admission; BUILD
   composes with current profiles and checks those profile pins at node dispatch. SPEC still
   compares its full resolved definition with the Admission copy.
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
   graph returns to the Director without task execution. For a slice, task scopes name exact
   admitted target paths. ProductForge inserts an assignment-free aggregate decision directly
   after integrate, before the Manager check. Compare the entire candidate diff to the original
   admitted base (including merges and continuations), and verify docs, trace, pinned criteria and
   handoff (§7). On a pure fix against the active pin, the same decision guards against repinning.
   A mechanical failure blocks acceptance and publication.
4. **Evaluation and continuation:** after each segment closes, code runs the command Verifies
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

### Shared Work records and collection

ProductForge keeps `draft.json`, `workspec.json` and the Operation-local admission `receipt.json`
under `work/<work_id>/r<revision>/` in its State. Core-validated WorkRun revisions, GraphSegments,
graph definitions and assignments, GraphCheckpoints, RunEvaluations, CompletionAssessments and
RemainingWork are immutable under `work/<work_id>/records/<Type>/`. The evaluation pins the exact
WorkSpec, checkpoint and evidence; the assessment judges all admitted criteria as `satisfied`,
`unmet` or `not_run`. The continuation signature uses the criteria revision and unmet/not-run
criterion IDs, not changes in wording. ExecutionIntents and ExecutionReceipts journal effectful
steps, including Cycle's child launches; usage and evidence artifacts are Work-local. A completed
WorkRun pins the accepted integration head by artifact reference.

The collector verifies terminal records and retains the result at
`work/<work_id>/r<revision>/results/temporal.json` without replacing an existing result. If a
verified Temporal execution fails before creating a WorkRun, collection reports the failure
without claiming verified WorkRun evidence. For returned questions, it reports matching Q IDs
from the project checkout if known. SPEC also commits its domain records in Specs (§4); these
neither replace Core records nor grant approval. Experience reads verified collection output and
its pinned owner-local records; it never invokes collection or changes Work State (§13).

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

For a slice, only the admitted mapped feature obligations need current passes; a preservation-only
invariant needs supported evidence, not a synthetic feature pass. Only a question positively
classified outside the admitted reach can be excluded. Structural/grammar checks still run across
the project, and independent integrated review and exact digest/approval equality still apply.

## 7. Targets and Git

- **Specifications repository (`Vaults/Specs`):**
  - Persistent branch `<project>` from `main`; feature task branches `wt/<project>/<fid>-c<n>`,
    worktrees under `Tmp/worktrees/Vaults/Specs/`. Workflow Activities create, commit and merge
    feature worktrees. Task branches/worktrees referenced by cycle records stay.
  - A **draft PR** from `<project>` to `main` opens at the first Outline. Publish every completed
    round and cycle at the terminal Work boundary; if a Work ran several cycles, publish their
    committed history together in cycle order. Mark the PR ready only on convergence (§6), at the
    pushed head with no newer queued `adjust`; return it to draft before another revision.
  - Outline approval is a direction record (§4), not GitHub approval. Only the owner's human
    account merges specification and implementation PRs, and that merge is the approval: Admission
    requires a merge by the owner's account whose PR head is the exact pinned commit. A separate
    GitHub review is optional and never replaces the merge. The machine account authors branches and PRs only. See `spec-git` for Git procedure.
- **AgentFabric Operation target:** stream `dev/<operation_id>` with `branch-flow`. BUILD scopes stay
  inside `Operations/<OperationName>/` and that Operation's own pages in `Sites/<operation_id>/`, so an
  API and its page can change in one Work and PR. Slice BUILD keeps to its component;
  user approves and merges stream→`main`; ProductForge waits in `PENDING` until merge then syncs.
- **External target** (unchanged): branches `pf/<project>` and `wt/pf/<project>/<task>`, worktrees
  at `Tmp/worktrees/External/<repo>/<branch>`, PRs under that repository's rules. Implementation
  PRs cite `Specs@<sha>` and requirement IDs; implemented status uses a separate Specs PR.
- **BUILD task cleanup:** collecting a verified `complete` WorkRun removes its recorded clean
  task worktrees and corresponding task branches only when their exact recorded tips remain
  merged in the integration branch. Unmerged, dirty, locked, changed or unrelated checkouts and
  branches are not forcibly removed. Cleanup outcomes are reported separately from the BUILD result.
- **Experience mailbox:** one private append-only Git repository with separate producer and hub
  refs, not a target repository, Specs PR or approval surface (§13).

### Slice activation and withdrawal

A slice has two distinct PRs. The approved Specs merge records intent and the reviewed head for
BUILD; it and the target integration/stream head do **not** activate authority. The target PR cites
source and base, exact Specs head, feature/REQ/AC, docs/trace and checks. Include one body line
`ProductForge-Slice: devRestain/SpecHub/<project>/<slice-id>@<reviewed-head-sha>`. Recheck the
actual reviewed candidate and basis immediately before publication and merge. A stale basis needs
re-pin, owner confirmation and verification, not just ancestry. Only an observed owner merge into
the verified default branch can activate or replace the reference. A missing or conflicting former
pin is drift, not a return to local authority.

- **Promotion:** inventory the full observable post-change behavior of the touched feature,
  preserving still-valid examples, failures/recovery, limits, dependency and privacy rules. Distinguish
  actual, intended and disputed behavior; send contradictions to Q/ADR. Preserve stable IDs only
  where meaning is unchanged; map local handles to exact accepted criteria without copying prose.
- **Same implementation PR:** in the AgentFabric Operation update its spec docs and trace with the
  behavior. A promoted primary heading contains only a `specs-reference` fence with JSON
  `{repo,project,feature,ref,path}` and optional resolving local links. `ref` is `Specs@<sha>`;
  `path` is `<project>/spec/features/<fid>/requirements.md` in that repository. Other target docs
  link locally to the primary section, not to mutable SpecHub main. In a separate Markdown trace
  file put a `specs-trace` fence `{feature,aliases}` with local handles mapped to arrays of AC IDs.
  Require an offline target-side section/alias check; routine checks must not need private Specs.
  BUILD checks ordinary Git blobs, ownership, exact AC joins and unaffected sections at the pinned
  trees. Independent review and the owner still check conflicting prose and retired handles.
- **Demotion:** the approved change contract or feature index links the previous requirements blob
  at `https://github.com/<repo>/blob/<old-sha>/<path>`. Restore the local normative section, REQ,
  acceptance/verification and trace in the implementation PR, and remove the reference. Until the
  owner merge, the old Specs pin remains active. The old Specs text stays in history.
- **Abandonment:** if unmerged, close the candidate PR if opened and verify the candidate cannot
  later enter the integration branch or stream. Restore map intent and matching requirements or
  pointer through the narrowly scoped abandonment Outline (§4) and a small, separately reviewed
  Specs PR. It cannot be admitted as BUILD. If the implementation merged, use a new transfer.

## 8. Runtime binding

- **Temporal:** use the Host service and [runtime binding](config/runtime-binding.json).
- **Experience:** Work CLI hooks use the common sender and local activation fence (§13).
  See the [operator runbook](docs/experience-mailbox.md) for configuration and activation.
- **Worker & provider panes:** ProductForge Worker runs in its own `hc` terminal. Registered
  Activities run provider nodes in fresh interactive panes, never one-shot print modes, with
  commands resolved from the executor registry. Provider panes run with `hc run --bg --no-notify --outlive-parent --name <name> -- <cmd>`
  (deterministic name ≤32 chars `[a-z0-9_-]`, hashed if longer). The isolated pi agent directories
  trust this checkout except `Tmp/worktrees/External` (`config/harness/pi-trust.json`). agy trusts
  exact folders only, so each agy launch first trusts its own folder. Activities reconcile before launch
  (adopt valid result, else reattach live pane, else launch), pass prompt file + one-line trigger,
  validate one JSON result (`summary` prose, hashes in named fields, one corrective prompt), and
  heartbeat during `hc wait --timeout 20` (`hc get` status `{app, state, kind, msg}`; never
  infer status from the screen). Added result fields are optional; reconciliation still requires
  the matching review pin (§5).
- **Provider slots:** Outline, feature nodes, integrated review and BUILD provider panes take a
  host-local per-harness lease (`productforge.provider_slots`) before launch, using `max_panes`
  from the executor registry. Reconcile leases by deterministic pane name; a live pane counts
  until cleanup. Slot waiting heartbeats and costs no review. Work usage gating is in §5.
- **Activity limits:** feature child provider Activities and the integrated spec review allow 3h
  start-to-close, a 35s heartbeat timeout and up to 5 attempts, backing off from 30s to 10min
  (default; owner may change). The interpreter's default limits apply to BUILD effects and the
  Outline writer, migration and commit nodes: 3h schedule-to-close, a 45s heartbeat timeout and
  up to 3 attempts with backoff.
  Mechanical checks rerun idempotently on retry. After heartbeat loss, a pane Activity retry
  first adopts the surviving pane or its existing valid result.
  Deterministic input errors are not retried; an unreconciled effect may still stop the run.
  Activity retry does not grant additional graph attempts.
- **Deployment:** before swapping the Worker, stop new dispatch and let active workflows finish
  or reconcile them under the old Worker. Check the ProductForge namespace with
  `temporal workflow list --address 127.0.0.1:7233 --namespace productforge --query 'ExecutionStatus="Running"'`;
  proceed only on a successful empty result. Any bump to the compile-rules version, LangGraph or
  temporalio-langgraph pins requires the same quiesce. Work 2 `WorkRunWorkflow` histories are
  intentionally not replayable by the work 3 Worker; this swap does not migrate histories or State.
  If an unstarted Work's receipt predates role binding snapshots, keep the old receipt and
  re-admit the draft under a new `work_id`. Do not dispatch the old ID. If an execution already
  exists but is still waiting to run, use the existing [cancel and close procedure](.agents/skills/productforge-runtime/SKILL.md#4-inspect-a-workflow)
  with owner authorization; if no execution exists, leave the old receipt undispatched as
  superseded. For dependents that name the old ID in `after_work_ids`, cancel and close any
  waiting executions and leave receipt-only dependents undispatched. Re-admit the dependent
  drafts under new IDs referencing the replacement predecessors; never edit an admitted dependency list.

### Director workflow completion

See [`productforge-mode` §5](.agents/skills/productforge-mode/SKILL.md#5-wake-option-a-and-unavoidable-restart-reconciliation)
for wake and unavoidable-restart reconciliation.

## 9. Policy changes and retired workflows

Mode rules, readiness gates, approval rules, graph shapes, Director SOUL and Director authority
boundaries change only on explicit owner decision. Proposed skill and SOUL changes stay small,
apply across projects and omit project details. The `dialogue` role, `pf-dialogue` skill and
Dialogue pane are retired, as are `SpecRoundWorkflow`, `SpecMacroReviewWorkflow`,
`SpecChangeWorkflow`, `SpecOutlineWorkflow`, `SpecCycleWorkflow` and `BuildSegmentWorkflow`.
Historical records remain as described in §4.

## 10. Notices

Workflow progress and Manager PR, park and resume events produce notices with a stable `notice_id`
(`<workflow>:<node>:<round>:<phase>`, scoped per feature by child workflow ID or node key; default;
owner may change), recorded in `States/Operations/productforge/outbox.jsonl` by a standalone
Activity and delivered via `Runtimes/Notify-runtime/notify.py` through `operationkit.notify`.
Status-only (linking PRs), no controls; unknown outcomes reconcile.

- **Main channel** (`States/Operations/productforge/notify.json`, `{"channel": "<id>"}`, `0600`):
  project- and cycle-level notices — outline written/revised, cycle start/end (passed,
  exhausted, merged counts; integrated verdict), stop reasons, PR link, build segment notices and
  park/resume — and Operation-level Experience alerts (§13). Managed cycle-end notices include short
  goals, deferrals with reasons, open direction count, obsolete IDs and remaining allowance. The
  Manager's rejected allocation sends a compose error instead of a cycle-end notice for that segment.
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
  validation ≤300 chars with Hangul); raw `detail` stays in the outbox except for the selected
  allocation facts and compose errors above.

## 11. State, effects, recovery and context preservation

- `States/Operations/productforge/` holds provider and child run workspaces under `runs/`,
  admitted Work records under `work/` (§5), notice routes/outbox, leases in `provider-slots/` and evidence maps in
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
- **S-D20 rollout hold:** readers can land first; slice authoring, admission and publication wait
  for both the ProductForge release and the separate owner-reviewed SpecHub `_contract` merge.
  Admission requires `<!-- productforge-slice-contract:v1 -->` in the committed root `AGENTS.md`
  at local Specs main matching observed SpecHub main. A draft `_contract` branch, local edits or an
  unverified tip cannot enable writes. Follow the quiescent swap (§8), including source/skill sync,
  an empty running/waiting workflow listing, and reconciliation of unstarted receipts and effects
  under the old runtime; never rewrite old receipts or cancel work to force the swap.

## 12. Not in scope

A Web console and recovery from operator-error restarts. See the Director SOUL for the single-project
conduct boundary, §7 for PR authority and §10 for notice authority. External slice admission is
blocked by #50 before any source staging or command execution until enforceable worker and Verify
read/write, process, credential and network isolation is verified. An external BUILD adapter,
branch name, read-only staging directory or prompt is not that boundary.

## 13. Experience export

`work collect` calls the common sender after it verifies and retains the result, prints the
normal JSON and flushes stdout. This includes re-collecting a retained result. A valid admitted
collect attempt without a verified result only services the backlog; a valid but ineligible result
creates no candidate and still services it. `work start` services the backlog for BUILD and SPEC
once local checks pass and before Temporal dispatch. Invalid input or admission triggers nothing.
Each call is bounded and awaited without altering Work output, exit status or outcome. The sender
never runs in a Worker, workflow or wait pane. There is no sender CLI, schedule or background sweep.

Absent or disabled binding creates no sender State or effects. An enabled valid header permits
capture of the exact retained locator before full validation; a later configuration error keeps
that locator but does not open transport stores, use keys or connect. A bad header cannot capture.
Recover unconfirmed capture by re-collecting only the same known retained Work. Adoption declares
support, not activation. The [operator runbook](docs/experience-mailbox.md) owns configuration,
read-only observation and the owner-approved activation order.

### Eligible proof

Only a **settled BUILD evaluation failure** or a **terminal BUILD Verify-evidence command timeout**
qualifies. The Work revision must have a valid admission time at or after the instance's immutable
UTC `eligible_from` in local `experience/binding.json`; no backfill. Read owned immutable regular
files, not symlinks or result-supplied paths: admission, start, collected result, Work records and
evidence. Missing or invalid proof stays local; uncollected Work and terminal outcomes that never
qualify are skipped, not deferred. Never use STATUS, the outer Work summary, chat, a log, a notice
or arbitrary provider output as eligibility proof.

- **Failure / `failed`:** the verified collected outcome and final WorkRun are `failed`, at least
  one segment started, and there is no active graph or unresolved effect. Match the exact final
  segment's settled `evaluate` intent and receipt (including any provider-limit lineage) and the
  result artifact digest. Require a failed receipt, literal `failed: true`, no `provider_limit`
  field and no current CompletionAssessment. Evaluation is `not_evaluated`, not failed criteria
  or a diagnosed cause.
- **Timeout / `timed_out`:** use the final settled `evaluate` result of a collected closed WorkRun
  with no active graph or unresolved effect; `return_to_director` / `blocked` is normal. Bind the
  successful receipt, result, evidence bundle and exact Verify command observations to the final
  checkpoint and integration head, and link a literal timeout to an unmet or not-run WorkSpec
  criterion in RunEvaluation, CompletionAssessment and digest-linked RemainingWork. The observed
  consequence is a Verify command's 900-second deadline, not a WorkRun timeout or a sole cause.
  Evaluation is `fail` for a proved unmet timeout criterion, `unknown` if only not run. An earlier
  recovered attempt, mechanical check, live retry, service expiry or caller wait is not this proof.

One event at most per terminal revision. Pin the exact local locators and raw SHA-256 digests read;
wire provenance is the final GraphCheckpoint with its opaque record ID, revision and raw digest.
Occurrence time is the settled receipt's UTC observation time, not exact command expiry. Other
methods and stages need their own typed proofs. Routine progress, unusual success, policy denial
and crash recovery are out of scope. Cancellation or human correction would first require an
authenticated writer proving the applied directive or exact correction; neither is exported.

### Content and source accounting

The exact bytes of [the redaction policy](config/experience-redaction.json) pin a closed vocabulary,
versions, fields, terms and templates. Report the admitted Team/method and evaluator binding,
segment index/count, prior pinned assessment counts when available, final evaluation effect and
generation, and proved count of recorded evaluation attempts (including settled provider limits,
not internal retries). Timeout adds Verify/deadline and timed-out/total command counts. Preserve
states, units, uncertainty and evidence; a previous segment's counts are not a current result.

Export is `internal` only, without relabeling, and only for the exact project in the admission
receipt when it appears in `allowed_projects` (empty by default). The single inline settlement
snapshot contains only the structured facts and these designated source fields:

- **Verify timeout:** for each timed-out command, ordered by AC ID, include the exact AC ID and
  admitted text, command, recorded exit code (including `null`) and `stdout_tail`/`stderr_tail`,
  including empty tails. These are the **last ≤4000 characters recorded by Verify; earlier output
  is neither included nor relied on**. Join the bundle, original evidence and receipt digests with
  exact typed fields and the admitted AC, without executing commands or re-reading Specs.
- **Evaluate failure:** include only the settled evaluate result artifact's summary from the cause
  message, never the outer Work result or evaluator prose. It is diagnostic, not proof of cause or
  failed criteria. Invalid evaluator output wrapped by `Schema validation failed at ` or
  `failed schema validation after corrective prompt` stays local because it can quote model values.

Mask secret-like assignments, pinned home/worktree path prefixes and emails deterministically.
Scan each sanitized field and the exact frame with pinned Gitleaks. A finding, unsafe mask or proof,
wrong classification or oversized candidate holds the whole event. Do not truncate recorded
fields, split the account or substitute pointers. The scanner does not prove content is harmless
for the approved audience. Exclude transcripts, owner words/chat, diffs, unrelated logs and other
raw source fields. Omit `source_run_id`; the checkpoint reference is provenance, not fetch authority.
The single exact UTF-8 snapshot has one same-owner `text/plain`, `unavailable` reference with its
size and digest. Check the complete assembled payload against the closed policy before freezing.

### Transport, results and alerts

The [common sender](../../OperationKit/docs/MAILBOX.md#event-triggered-sender) owns durable locator
capture, freeze and deduplication, bounded transport, result correlation and evidence retention.
Only push unchanged intent bytes after verified absence, and never infer absence from timeout or
partial history. Known publication is not admission; only the verified LemnosIsland hub supplies
an exact correlated admission or coded rejection. No direct-lane queries, expiry deletion,
eviction or automatic lineage repair. Retain exact proof and delivery evidence.

Send status-only Experience alerts through the independent ProductForge notice route (§10): codes
and counts only, no Work/project identifiers or source or tool output. Configuration and capture
failures alert immediately with `experience.<config|capture>.<code>.<UTC yyyy-mm-dd>`; confirmed
notices deduplicate per code and UTC day. Other persistent failures alert after three actual
consecutive failures; integrity, privacy and history alerts are immediate. An unknown notice
outcome retries with the same identity, within the sender's reserved budget.

After **20 correlated admissions**, review usefulness with the owner. This review is not an
activation gate.
