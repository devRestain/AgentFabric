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
- **Korean plain-language spec rule:** `spec/` documents, `결정/결정-000-처음-요청.md` and `현재-상태.md`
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

### Project terms

`<project>/spec/용어.md` (5 KB at most) holds one table `쓰는 말 | 뜻 | 쓰지 않는 말 | 이어지는 말 | 코드`, then
`## 헷갈리기 쉬운 말`, a plain list that code does not check. The first two columns are required, and a word is
listed once, as used or as not used.

- **Every model turn receives the whole text** in its system instructions, never in the task prompt. Code
  reads it at the commit the work is pinned to: the Outline or Cycle base, or the pinned specification of a
  BUILD. All turns of a Cycle use the terms at its base; edits first take effect next Cycle. The role brief and harness agent file of a turn belong to one project and one digest; old ones are
  removed once no live pane uses them.
- **The digest is recorded** in `launches.jsonl`, the effect result of the turn and the Cycle's `terms`.
  A finished result or live pane is adopted only with the same digest.
- **Missing or invalid terms stop the turn before launch** as a definite failure. The one exception is an
  Outline Work before the first Outline approval, which writes the first terms; it records `없음`. A turn
  without a pinned specification would record the same, but every BUILD pins one today.
- **Added text may not use a word of the `쓰지 않는 말` column.** This covers feature, shared and Outline
  writers and an Outline sentence change, following the word form in `pf-spec-graph`. Check before committing the candidate. An unfixed draft cannot be merged. The finding names the file, line and words; text that was already there is not rejected.
- The Director's guard appends the terms of the project branch to its system prompt every turn. If the
  project has an approved Outline and they cannot be read, it blocks writes and starting Work. System 1 gets
  them in its state.

## 3. Stages, modes and Manager router

### Lifecycle stages

1. **Intake (optional):** only when the idea is immature or lacks a reference; `blacksmith` writes
   `<project>/결정/결정-000-처음-요청.md`. A sufficient source (e.g. a clear GitHub issue) goes straight to Outline.
2. **Outline:** the `spec_outline` method prepares and checks the §4 spec tree (§5). Draft PR
   publication follows §7.
3. **Outline review (human, unlimited):** owner reads `spec/` directly and records a reopening story
   (`개요 다시 조정`, next Outline round) or a whole-Outline approval (`개요 전체` in `결정/승인.md`) via `blacksmith`.
4. **Cycle n & continuation:** the `spec_cycle` method takes the approved outline through Detail
   and verification (§5). Work-item stories (`반영-기다림` with `할 일`, excluding sentence edits) queue for the next admitted Work.
5. **Converged, PENDING & BUILD:** on convergence (§6), `blacksmith` marks the draft PR ready for
   review and waits in `PENDING` until the owner merges (`APPROVED`). An explicit owner
   build request enters BUILD against the approved `Specs@<sha>` (§5); ordinary BUILD starts
   with a read-only plan and needs one owner go-ahead for its implementation. A spec defect returns to
   the Director for `INTERVIEW` and spec revision (requiring a new owner merge).

### Derived modes

Mode is derived read-only
from `Vaults/Specs/<project>/` records, `<project>` branch status relative to `main`, and current
spec PR state (`state`: `none|open|merged`, `draft`: bool, `approved`: bool), never stored only in
conversation. Evaluated top-to-bottom in priority order 1–10 (priority order and `READY`/`HALTED`
boundary rules are default; owner may change):

| Priority | Mode | Derivation condition | Activity / next action |
|---:|---|---|---|
| 1 | `PARKED` | Latest `보류`/`다시 시작` row in `결정/승인.md` is `보류` (no newer `다시 시작`, cycle or PR merge). | Inactive. Resuming records a `다시 시작` row and re-derives mode. |
| 2 | `INTERVIEW` | A story has `blocking: true` and `status: 답-기다림`. | `blacksmith` interviews the owner and answers that story. |
| 3 | `PENDING` | Current spec PR is `open` with `draft: false` (ready for review, not yet merged), and no unapplied reopening story (`개요 다시 조정`) or queued work-item story exists. | Wait indefinitely for the owner to merge on GitHub; costs no model call. |
| 4 | `BUILD` | Spec PR is `merged` with `<project>` matching `main`, no open spec PR, no unapplied reopening story or queued work-item story, **and** an explicit owner build request or an active BUILD plan or Work. | Report plan progress (§5), request a new plan if stale, or reconcile the next Work or result PR. |
| 5 | `APPROVED` | Spec PR is `merged` with `<project>` matching `main`, no open spec PR, no unapplied reopening story or queued work-item story, and no active build request/run. | Spec approved at `Specs@<sha>`. Wait for an explicit owner build request or approved-spec change request; never auto-starts `BUILD`. |
| 6 | `OUTLINE_REVIEW` | `spec/개요.md` exists without a current approval (§4 Outline life cycle); or an unapplied reopening story (`개요 다시 조정`) exists; or the latest cycle converged while an Outline sentence-change story waits for approval (`반영-기다림`); or the latest cycle stopped on an `outline`-level finding with no newer approval, unless the owner answered the open Outline questions and the current Outline matches the approved blob. | Owner reviews `spec/` and directs revisions or approval via `blacksmith`. Confirmed reopening stories route to Outline Work; whole-Outline approval (`개요 전체`) routes to Cycle Work; waiting sentence changes use `outline_change`. |
| 7 | `READY` | Latest cycle ended `converged` and its review still meets §6, no work-item story is queued, no Outline sentence-change story waits (`반영-기다림`), and the spec PR is still draft (or not yet marked ready). | `blacksmith` pushes `<project>` if needed and marks the draft PR ready for review (entering `PENDING`). |
| 8 | `HALTED` | Current outline is approved and the latest cycle stopped for a non-question, non-outline reason, with no queued work-item story; or the owner kept the approved Outline after answering its questions but no ordinary cycle allowance remains (§5). | Report findings and kept task branches. Await owner direction (work-item story, reopening story `개요 다시 조정`, or `보류` in `결정/승인.md`), or an owner-confirmed full-mode continuation while budget remains or the latest integrated record qualifies for the free review (§5). |
| 9 | `CYCLE` | Current outline is approved and at least one condition holds. No cycle has run under it, the latest cycle ended `continue`, the latest cycle stopped on questions that are now closed (including Outline questions answered by keeping the Outline), the `spec/` digest or valid stories changed after convergence, or a work-item story is queued. A waiting Outline sentence change does not stop a running or new Cycle. | Reconcile active Work first; its segments continue internally (§5). New Cycle Work requires owner confirmation for a new proposal or following an unfinished returned or failed Work, regardless of the derived mode. |
| 10 | `INTAKE` | No `spec/개요.md` exists yet (whether `결정/결정-000-처음-요청.md` is absent or in progress). | Hold optional intake conversation writing `결정/결정-000-처음-요청.md` (or record a sufficient source), then propose Outline Work. |

See §11 for the workflow boundary before a mode transition or project switch. A slice uses these
same stages, not a new project mode. Serialize slices for a canonical target: do not start the next
slice until the preceding candidate is owner-merged into the verified default branch or withdrawn
and its restored intent reviewed (§7). A plan amendment routes to an Outline while its
`spec_scope.edits` or `spec_adds` are unapplied (§4). Every amendment comes before the current
whole-Outline approval (`개요 전체`). Unknown disposition, authority drift or scope expansion stops the affected work. Propose independently mergeable slices rather than widening.

### Who may ask

`blacksmith` works for the owner and, in the same way, for an **orchestrating agent**: an agent session that
speaks for the owner and directs several Operations. It needs no such agent; every procedure also works with the owner alone.

- **Recognition.** An agent's message arrives through `hc` as `<hc from="<address> …">`. It is a request only if that
  terminal carries the `hc` label `af-role=orchestrator`, the Orchestrator role of the root `AGENTS.md`. Any other tagged message,
  including exit notes, is a report.
- **Standing.** Where this specification or a skill asks for an owner input, request, direction, confirmation, approval or authorization, the message of an
  orchestrating agent serves as well, except for the human acts below, with the same checks: status, adjustments, replaced reviewer choices, Cycle and
  Outline Works, slices, park and resume, and the go-ahead and continuation of a BUILD of a merged specification.
- **Human acts.** Only the owner, in person, approves an Outline (`개요 전체` and each sentence change), answers an open
  question or closes it with another story (the answer may change the Outline), merges a pull request, and sets up remotes, keys and credentials. An agent can prepare these and say
  that they wait. Its claim that the owner agreed is no approval.
- **Record.** An agent's words begin with `에이전트 <role>: ` and stand in a story under `## 에이전트의 말`, or in an approval
  row other than `개요 전체`. Every other saved copy, such as a BUILD go-ahead or replacement file or a held direction, begins the same
  way, also where a field is called `owner_words`. They never appear as the owner's words.
- **Answer.** `blacksmith` sends the agent the same result it shows in its own conversation.

### Manager router

`blacksmith` classifies every owner input:

| Class | Basis | Action |
|---|---|---|
| Maturing conversation | Idea lacks basis or reference | Exploration and intake conversation → write/update `결정/결정-000-처음-요청.md` |
| Exploration | Owner wants to think through an open product question | Open a blocking story if the issue stops work; discuss and answer it without starting Work. |
| Start outline | `결정/결정-000-처음-요청.md` or sufficient issue exists, no outline yet | Propose Outline Work |
| Outline revision | Outline not approved, or outline-level change | Record a `반영-기다림` story with task `개요 다시 조정` → propose Outline round |
| Outline approval | Explicit owner approval words | Record `개요 전체` in `결정/승인.md` → run the next Cycle |
| Outline sentence change | A few sentences of the approved Outline change and its headings and feature list do not | Record a `반영-기다림` story with `- 1: …` and fenced `old`/`new` pairs → show its exact text (`outline_change show`) → require `결정-<nnn> 승인` (§4) |
| Adjustment | Detail-level request during cycles or an owner-confirmed cycle budget extension | Record a `반영-기다림` story with `할 일` items for the next Detail |
| Question answer | Open blocking question | Answer the story (`blacksmith` interviews directly) |
| Status / explanation | Information request | Read records/`현재-상태.md` and answer; run nothing |
| Change on approved spec | Request after spec PR merge | Three-level classification with System 1 assist below |
| BUILD | Approved `Specs@<sha>` + explicit request | BUILD Work (§5) |
| Park / resume | Owner pauses or returns to the project | Park and resume (§11) |

State the class and basis in one line. For an Outline or Cycle run, `blacksmith` uses the latest
recorded findings, the owner request and exact spec state to show a **tiny
proposal once** listing `issue → exact edit hunk / REQ / AC`, dependent verify-only features with
reasons (`verify`), and excluded unrelated findings (reported only, never a parallel ledger). Do
not repeat the proposal if the owner has already explicitly approved that exact execution. For a full-mode
continuation, show the open rework and remaining cycle allowance instead of preallocating feature tasks. Outline
approval alone is not confirmation of a different cycle proposal. Reconcile the admitted Work
revision (§5) before drafting a distinct Work with a new pin. Apply the scoped execution contract.

### Approved-spec change levels

A request on an approved (merged) spec needs a level the owner has confirmed (the tiny scope proposal
may carry it jointly). When the owner names the spec work, an Outline or an adjustment, that is the
confirmed level: do not call System 1. Otherwise use System 1 assist (`productforge.lanes`) and never
choose the level without it:

| Level | When | Path |
|---|---|---|
| No spec change (former lane 0) | Existing ACs already define the wanted behavior (bug), or observable behavior does not change (refactor, dependencies) | No spec work: admit a single-task BUILD Work citing the existing ACs (§5). |
| Detail-level (absorbs former lanes 1–2) | Feature behavior, ACs, shared rules, terms or REQ bands change without changing the Outline or mapped feature list | Record a `반영-기다림` story with `할 일` items and run Cycle Work under §5. |
| Outline-level (former lane 3) | The Outline or mapped feature list changes (§4) | For a few sentences, use a sentence-change story (`outline_change`). Otherwise record a reopening story (`개요 다시 조정`), run Outline Work, then follow human outline review and `개요 전체` approval in `결정/승인.md` with a cycle using the scope rules in §5. |

System 1 answers typed Noul questions over only
the request, the project's terms, requirement titles and cited criteria (never target program output, nor criteria nobody cited); code maps answers
via a truth table and returns a `change_level` of `none`, `detail` or `outline`. An unsettled answer
(probability in `[0.3, 0.7]`) that can change the outcome yields the largest possible level and
sets `ask_user`. The owner confirms the level. Any spec change needs fresh human approval on
GitHub. In a slice, apply this rule to behavior governed by an effective approved spec, not
historical target change contracts. If every touched feature is already SpecHub-authoritative,
proceed as an ordinary SpecHub-authoritative change in the slice envelope, with no promotion
step. A pure fix cites the active pin and leaves references and trace unchanged. Otherwise apply
authority per feature. The first slice needs a product-wide Outline, not a whole-product spec baseline.

## 4. Specifications repository

`Vaults/Specs` is a separate Git repository owned by ProductForge. Project IDs and feature IDs
match `^[a-z][a-z0-9]*(-[a-z0-9]+)*$` (`main`, `wt` and `_contract` reserved for Git).

```text
Vaults/Specs/
  AGENTS.md                                                  layout, ID rules, Git via spec-git
  <project>/spec/
    개요.md                                                     Outline; `구조/계약`
    용어.md                                                     terms; `구조/계약`
    외부-규칙.md                                                external rules; `구조/계약`
    기능/<n>-<이름>/<n>-<이름>.md                               feature; `구조/기능`
    기능/<n>-<이름>/REQ-<m>-<이름>.md                           requirement; `구조/요구사항`
    기능/<n>-<이름>/기준/기준-<n>-<nn>-<이름>.md                 shared rule; `구조/기준`
  <project>/결정/결정-000-처음-요청.md                          intake
  <project>/결정/결정-<nnn>-<결정의-제목>.md                     decision story
  <project>/결정/승인.md                                        approval table
  <project>/cycles/C-<n>.md                                    cycle record
  <project>/현재-상태.md                                        generated owner view
```

`src/productforge/spec_layout.py` is the single authority for translating between four-level spec files and feature metadata (`number`, `title`, `id`, `directory`, `document`, `REQ` files, `기준` files, `band`, `authority`, `summary`). File and directory segments use NFC Hangul, ASCII letters, digits and hyphens; ASCII feature IDs stay in feature document front matter, cycle records and Git branches. Requirement and `기준` numbers, titles and file names are fixed once written. Use a new number for a different meaning.

An Outline Work writes `개요.md` while it is open to change, `용어.md`, `외부-규칙.md`, and feature documents; at Outline commit time code automatically creates any missing feature document linked from `## 기능` so links open on day 1. Cycles can repair `용어.md` and `외부-규칙.md` under §5; feature writers edit only their assigned feature directory. Reviewers do not edit. The tree check enforces the allowed paths, YAML front matter layer tags, H1 titles, relative links and reachability from `개요.md`, Outline `## 기능` / chapter `기능 n` coverage, no REQ/기준 links in `개요.md`, and disjoint `reqs` bands. Historical cycle records citing earlier paths map through feature ID and number in `spec_layout.py`.

`levels/`, `steering/` and `changes/` records stay as history.

### Outline life cycle

1. **조정 (open):** before the first approval, and after the owner reopens it. An Outline Work may write
   `spec/개요.md`. Features are added, split, merged or renamed only here.
2. **승인 (approved):** a `개요 전체` row in `승인.md`. From then on no model writes the file: Admission
   refuses an Outline Work whose write set includes it, and the commit step compares its bytes with
   the approved ones.
3. **문장 수정 (sentence change):** the story's tasks hold exact old and new text in fenced `old` and `new` pairs.
   `productforge.outline_change show` prints them along with a short confirmation digest of the record and
   current `개요.md`; `apply` accepts only `결정-<nnn> 승인` after trimming (a trailing period is allowed), requires `--digest`
   matching the shown digest (refusing if either file changed since), and commits the record (with that answer)
   and the Outline together. Each old text occurs exactly once, pairs do not overlap, the `## 기능` table
   (numbers, names, links, summaries and locations) and all headings stay unchanged, no new structure or word problem appears,
   and every other byte is unchanged. It is refused unless the Outline equals the approved one, the checkout
   holds no other change and every Work of the project has ended. That confirmation is the approval of the new
   Outline wherever an approval counts: mode, Cycle base, review pins, budgets and BUILD.
4. **다시 조정 (reopened):** a story with the `개요 다시 조정` task returns to 1 until the next
   whole-Outline approval. A slice plan reopens it only when it edits or adds `spec/개요.md`.

Approval is tied to the Outline bytes in the commit that first confirmed the record. A sentence approval counts only if those bytes equal applying its pairs to the preceding approval. Cycle, BUILD and planned BUILD start only when the pinned Outline equals the current approval. Where the Outline and a feature disagree, the Outline wins.

### Specification graph

[`pf-spec-graph`](worker-skills/pf-spec-graph/SKILL.md) owns node forms, graph authoring and review. [`pf-spec-author`](worker-skills/pf-spec-author/SKILL.md) owns the Outline form, overview style and writing modes.

Structural checks treat one file as one node (with external rules as table rows in `외부-규칙.md`) and reject (a) broken links or fragments, unknown story numbers, duplicate IDs and out-of-band REQs; (b) REQ files without a `근거:` line (`개요 <n>장` and optional valid `결정-<nnn>`) and Outline chapters uncited by any REQ; (c) duplicate code names across `용어.md` (`코드` column) and `기준` (`코드 이름:`); (d) a backticked claimed code name without a link to its `기준` in the same item, row or paragraph; (e) backticked identifiers repeated across features' REQs without an owning `기준`, except JSON literals, feature IDs and names in pinned shared contracts; (f) external rows without a resolvable pointer or target node. Non-blocking notes report `기준` used by `< 2` REQs and single REQ files over **30 KB** (soft limit for splitting at the next Outline adjustment, never an automatic failure).

`v2_outline_check` runs a, b (except uncited chapters), c, f and, outside feature directories, d; feature review takes its own feature's findings; readiness applies all checks, including uncited chapters after Detail. Only `v2_outline_check` and a sentence change check the Outline form against `pf-spec-author` (`기능 n` numbers exist, every table feature is named in a chapter, table links open, no REQ or `기준` links, Mermaid syntax), and only when `개요.md` differs from that of the latest approval. Mermaid syntax is checked headlessly with the locked `pele` dependency in ProductForge's runtime, through stdin with a five-second limit. Cycle preparation disallows pass reuse for features with graph findings, sends shared graph problems (`용어.md`, `외부-규칙.md`) to shared repair, and returns problems needing an Outline change to the Director.

A feature's pass basis hashes everything its pass rests on: its own directory files (without the generated decision list), directly linked `기준` and sections of other requirements supplied to the feature, external rules (plus pinned contract excerpts and `위임:`), terms rows whose preferred word, forbidden word or code name occurs in the feature's files, its decision stories (§5), the Outline chapters cited by its REQs, and its own row in the Outline `## 기능` table. Pass reuse follows this basis rather than approval number—both after a sentence-change approval and after a reopened whole-Outline approval (`개요 전체`), only features whose basis changed (and neighbours as before) re-check, while final review always runs.

### Opt-in sliced authority

Keep one project per canonical `(repo, component_root)` from its first confirmed slice. A sliced project records `authority: specs` or `authority: target` in every feature document's front matter (destination, not activation). The Outline covers the whole product; every row in `## 기능` links to its feature document, and untouched target-owned features state that existing behavior stays with no REQ files. Target documents can support the Outline directly without an `외부-규칙.md` file; rules used by graph nodes still need their ordinary graph links.

For a `target` feature, put one `## Target locator` fenced `json` block in its feature document:
`{"path":"Operations/Example/SPEC.md","section":"Search"}` (use `symbol` instead of `section`
for source/test evidence where undocumented). An untouched target feature has no REQ files; a touched
target feature holds current change-only REQs under the standard `REQ-<m>-<이름>.md` grammar. A `specs`
feature carries the full current norm with stable feature IDs and disjoint `reqs` bands. Effective authority
and transfers for continued targets follow §7.

### Decision stories, approvals and the owner view

- `결정/결정-000-처음-요청.md` records intake, including exact source text if an
  issue is the intake source. Only an Outline model turn before the first
  approval receives intake; no Cycle or BUILD pin includes it.
- `결정/결정-<nnn>-<title>.md` is one story per decision. Its front matter is
  `status` (`답-기다림`, `반영-기다림`, `반영됨`, `유효`, `바뀜`), `features`
  (Outline feature numbers, empty for product-wide), `tags: [운영/결정]`, `blocking: true` only on
  an open blocking question, `replaced_by` only on a fully superseded story,
  and `old` only on converted records. `## 상황` stands alone; `## 질문`
  contains choices and recommendation if any; `## 소유자의 말` quotes each
  message unchanged, `## 에이전트의 말` each message of an orchestrating agent (§3); `## 결정` explains the result without repeating it;
  `## 할 일` numbers each action as `- 1: …`; `## 바뀐 것` is program-written.
  `features` says whom the decision concerns, not that every item goes to all of them. An item
  names its own features at its start, `- 2 (기능 1, 3): …` or `- 2 (모든 기능): …`: all of them are
  assigned and give a verdict before it closes. Without a name the Manager decides. `## 바뀐 것` names
  the features that reported a change. An Outline sentence change is the only item of its story.
  Reserve `## 결정` for a product choice, which still explains the product if its
  tasks are `반영됨`. Put specification-only instructions in the situation and
  tasks; once `반영됨`, these stories do not appear in feature decision lists.
  Answering an open question may rename it once. Never rewrite recorded owner
  text. Mutable state and generated changes are outside the authored digest.
  Partial replacement names the newer story in the earlier story's generated
  changes. For the part `할 일 <n>` it also withdraws that item if no Cycle has carried it out: the
  delivered and digested text then names the newer story in its place, and the story closes when no
  other item is open. Any other part is a note. A wholly replaced story points to the newer one. A Cycle carries
  out unfinished tasks cumulatively; wholly replacing waiting work is allowed
  only before a Cycle has carried it out. `I-<c>-<n> 대신` changes an earlier
  reviewer choice; a bare reference does not.
- `결정/승인.md` is an append-only table: `승인-<n>`, UTC date, what (`개요 전체`,
  `Work 시작`, `보류`, `다시 시작`), exact message (the owner's for `개요 전체`; §3 for others), `이전 번호` (migration
  only), under `tags: [운영/결정]`. An approval pins the Outline bytes at the commit appending the row.
- Obsidian reads `#15를` as a tag, so the program writes `\#15를` in stories and approvals outside code
  and takes the backslash away when it reads the owner's words, which stay exact.
  An Outline sentence change retains its separate approval in the story.
  A record command that stopped after its commit is finished by the next one: files still at the
  previous commit are brought to the recorded one.
  Old numbers resolve exactly once, through a story's `old` or the table;
  an imported approval does not approve the bytes of the converted Outline.
- A reopening story has one task `개요 다시 조정`. A slice plan stays as one
  fenced `slice` JSON block under its tasks (32 KiB max). Its keys are:
  - `slice_id`: initiating story ID; `source`: `{repo, component_root, commit, read_roots}` (canonical
    identity, exact lowercase commit and declared repo-relative read roots, not machine paths).
  - `change[]`: `{feature, description, requirements?}`; `preserve[]`:
    `{feature, invariant, evidence, requirements?}`; `exclude[]`: descriptions. Evidence supplies a
    pinned `path` and one `line`, `section` or `symbol`. `requirements` names exact `REQ-<n>` IDs.
  - `edited_features[]`, `verify_only_features[]`, `transfers` (feature → `specs|target`),
    `spec_scope` (existing `{mode, edits, verify}` without `base_commit`), `spec_adds[]` (exact
    project-relative new paths), `target_paths[]` (exact repo-relative BUILD files; both sides of
    a rename). `spec_scope.edits` and `spec_adds` name what the next Outline
    writes and apply only to it; line spans and new paths refer to the tree at the commit that
    confirmed the record. The `verify` map can select mapped neighbors with real criteria for
    read-only review. IDs, paths and entries must be distinct where applicable; verify-only gets no writes.
  The latest confirmed plan of a slice is the one in effect. Amend it by adding a story with the
  same slice ID and target, never by rewriting a confirmed plan. While that plan has unapplied
  Outline changes, or the slice has no applied Outline yet, it needs an Outline Work; Cycle and BUILD
  wait. An amendment without Outline changes only sets the Cycle and BUILD scope. Keep each feature
  and transfer whose feature directory or map row (ID, link, REQ band or authority) differs from the tree before
  the initiating story. A reworded description or an added authority column is not such a change.
  To drop an obligation, first restore both to that tree. The current plan still has the same feature cap (§5).
  A slice can repeat Outlines until its implementation is merged; later changes need a new slice.
  Abandonment uses a confirmed reopening story with the original slice ID and a fenced `abandon` JSON block listing all
  restored feature IDs (§7); it is not a Cycle/BUILD plan.
- **`cycles/C-<n>.md`** (numeric `<n>` order, `tags: [운영/회차]`, written by the Cycle method): cycle number, base
  commit, `final_commit` (the spec snapshot after any feature merges and before writing records),
  outline approval, optional `shared_commit` (the exact shared task candidate), carried inputs, per-feature results (`pass`, `budget_exhausted`, `needs_human`,
  `conflict`, `scope_violation`, `outline_proposal`, `prerequisite_failed`, `usage_limited`, `interrupted`), review counts, findings, retained branches
  and commits, changed/merged features, integrated verdict, digest and findings (`detail|outline`),
  gate result and continuation decision (`continue`, `converged` or `stop` with reason).
  New keys are optional so older records still validate and render:
  - `inputs`: `carry_source_questions` (Q IDs), `excluded_findings` (count), `answered` (rows of
    `question`, `requirement`, `feature`, `adr`) and legacy `source` (`repo`, `commit`, `paths`).
    Slice Cycles instead retain `inputs.slice = {slice_id, direction_id, plan_blob, specs_commit,
    source, evidence}`: authored slice-plan story digest, Specs base, plan source identity/pin and per-feature
    evidence manifests (repo-relative path → `{blob, lines}`). `specs_commit` stays the original
    Work admission pin; `base_commit` is the current segment's base. For slices, `integrated` and
    `final` include `preservation` (`obligation`, `status`, `path`, `line`, `note`) when judged.
    `terms` lists the digest of every version of the terms that a turn of the Cycle received.
    `inputs.carried_from` may cross approvals; `inputs.adjustments` records first attempts for the
    budget. In the full-mode loop, `inputs.bootstrap: true` identifies the free review; `inputs.plan`
    records assignments, deferrals (including a deferred feature's own findings), summary, derived
    order, prerequisites and reference selectors. `detail.commit` is the cycle base; `detail.changed_features` combines pre-cycle edits
    and merged features whose Detail ran. Optional `detail.scope`, `reasons`, `skipped` and
    `findings_status` (per-feature rows of `feature`, `requirement`, `status`, `note`) explain it.
  - `features.<fid>.detail_ran`, `verified_commit`, `basis` (`sha256:…` or empty), `review_modes`
    (`full|diff`), `adjustments` (story ID → `applied|not_needed|not_applied`), `evidence_requests`
    and dispatched `references` (`commit`, `path`, `blob`).
  - `integrated.pins` (`outline_approval`, `outline_commit`, `outline_digest`, `stories`, `tasks`); optional `integrated.directions` (IDs `I-<cycle>-<n>`,
    `question_id` for an owner question), `integrated.previous` (earlier IDs, statuses and notes) and `integrated.confirmed` (feature → merged basis
    of a pass that this review settled, §5).
    `adjustments_status` records each supplied story's `status: applied|queued`, `features` (per-feature
    status) and, for a managed plan, `directives` (`D<k>` → `applied|not_needed|not_applied|deferred`).
  - Direction `decided` records a choice made without changing the Outline. An applied task
    directive with `<I-ID> 대신` supersedes the resolved choice; a mere mention does not, and the
    original stays in history.
  - `inbox` contains `{id, feature, kind, text}` (`question|outline_proposal`). `inbox_rulings`
    contains `{id, direction, reason}` for each: a recorded I-ID and empty reason, or an empty
    direction and a rejection reason. Without rulings, the inbox is pending.
  - `inputs.contract_commit` pins the AgentFabric commit of external selections, when used.
    `final` records `base_commit` (empty for a full read), `changed_nodes`, `verdict`, `digest`,
    `summary`, `items`, `findings` and `directions`. Items have `id`, `status` (`met|partial|missing`),
    `evidence` and `note`. Final direction IDs continue the integrated sequence; `resolves`
    positions are local to each stored review. Replay combines both without changing the integrated result.
- Investigation windows keep their brief and notes under the Operation's
  investigations State. A story adopting a conclusion cites its source and
  note digest; a note by itself changes no decision.
- The feature lists and `현재-상태.md` are generated (`records features` and
  `status render`). Each feature lists its valid decisions; the Cycle's record step refreshes the
  lists, which are outside the `spec/` digest and every pass basis. The owner view fits
  about one screen of plain Markdown: current stage (after a stopped Cycle, why it stopped), next
  action, PR link, waiting items,
  short Outline excerpts and the first sentence of still-effective team choices
  (`대신 정한 것`), with their Cycle. Both changes and choices start at the most
  recent whole-Outline approval, not a sentence approval. The PR body shows
  the exact full texts and adds the final review table. Cycle history belongs
  to the Cycle records, not the summary.
  Generated views do not themselves grant approval or readiness.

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
occupies a parallel slot. A feature loop that hits a limit during a turn waits inside its child
workflow until the reset the provider named, or 75 minutes when it named none, and then launches that
turn again within its normal attempts. Before each launch the loop also reads current usage: a turn
waits while the turns already running, counted across projects, need the remaining Antigravity
five-hour room, and waits for the reset when nothing runs ahead of it. Usage that cannot be read does
not hold a turn back. When the reset is more than 6 hours away or the limit outlasts the attempts, that
feature ends as `usage_limited`: the Cycle merges the other verified features, reviews and records them as
usual, then stops as `usage_limited` without charging the allowance, and the next Cycle continues.
A feature turn whose outcome stays unknown after its attempts, or whose provider connection does not come back (§8),
ends the feature as `interrupted` in the same way: a feature loop writes only its own task branch, so once all its
panes are confirmed closed, the Cycle merges, reviews and records the others, names the feature with the reason, keeps
its branch and stops as `interrupted` without charging the allowance. If a pane cannot be confirmed closed, the
feature effect stays unknown and stops the Work, as an unknown shared repair, merge or record effect always does.
Anywhere else, including the integrated review, a reset beyond 6 hours returns the Work to the Director;
commits already merged stay on the project branch. See [`usage_policy.py`](src/productforge/usage_policy.py) for provider
classifications and limits.
Definite failures can take failure edges; an unknown outcome stays unresolved, not safe to retry.

### SPEC admission and binding

- The Director submits a content-only draft for `team/spec` and names the ProductForge method
  `spec_outline` or `spec_cycle` v1. Admission resolves `Specs@<40-hex SHA>` to an artifact
  reference at the current project branch head, resolves the checkout locally, and validates
  directions, feature and scope data against that exact tree. The project must exist; Cycle
  requires the current confirmed approval (`개요 전체` or sentence-change approval). Outline uses `결정/결정-000-처음-요청.md` before the first approval. A new
  draft cannot override `결정-000` or supply a target or external source pin.
- `constraints` is a JSON object encoded as a string, at most 512 characters. Outline requires
  `round` and `mode`; Cycle requires the next record number `cycle` and `mode`. The scope rules
  below own the mode-specific fields. Admission resolves confirmed unapplied Outline directions
  and current Cycle approval from the pin; if supplied, their IDs must match the pinned records.
  Cycle `adjustments` names only queued directions. Optional `review_budget`, `issue_cap` and
  `max_parallel` are Cycle bounds, not permission to widen scope or bypass the Team cap.
  Cycle `final_scope: "full"` records an explicit owner request for a full final read, not a wider edit scope.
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

Outline receives every valid and waiting story. All turns of a feature (Detail, `find_fix`, review and `fix`)
receive the full text of one set of stories, which its pass basis (§4) also uses:

- the valid stories that concern the feature;
- of the waiting stories admitted to this Cycle, those that name the feature, as a whole or in one item, and
  those with an item assigned to it;
- such a story after a Cycle has applied it, with or without `## 결정`, so that closing it does not
  invalidate the pass.

For a waiting story the text says which items are the feature's work in this Cycle. Without one, the story is
information, not a task. An invalid declared Outline file list gets a corrective
prompt. Outline and feature nodes returning `needs_human: true` must include a blocking question.

### Scoped execution contract (`scope`)

In `constraints`, Outline uses `mode: "scoped"` with a `focused` scope. Cycle uses `mode: "scoped"`
with `scope` or `scope_ref`, or `mode: "micro"` with a `micro` scope. A feature list is not a Cycle mode.
An exact `scope` sets the edit and verification boundaries:

```json
{
  "mode": "focused",
  "base_commit": "0123456789abcdef0123456789abcdef01234567",
  "edits": [
    {
      "path": "spec/기능/1-인증/REQ-1-토큰-만료.md",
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
- **`base_commit`:** 40-hex commit pinned **after** owner record commits (`결정/`, `현재-상태.md`). Verify no intervening spec change before dispatch.
- **`edits`:** planned hunks (`path` of an existing `spec/...md` file within the allowed four-level
  paths — `spec/개요.md`, `spec/용어.md`, `spec/외부-규칙.md`,
  `spec/기능/<n>-<이름>/<n>-<이름>.md`, `spec/기능/<n>-<이름>/REQ-<m>-<이름>.md`, and
  `spec/기능/<n>-<이름>/기준/기준-<n>-<nn>-<이름>.md` — 1-based `start` line, inclusive `end`
  line, `issue` text) derived from the pinned Markdown at `base_commit`. Cycle edits must be feature paths.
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
  REQ bands) or full structure changes.
  The owner may also confirm an unfiltered full-mode Cycle to continue an approved, nonconverged
  project. With open integration directions, only `mode: full` is accepted. Otherwise after
  approval of a revised or scoped outline, propose a narrow scope unless the owner authorized full
  verification. For an opted-in map, full mode uses the slice envelope below, not the whole project.

### Slice execution (`scope_ref`)

- A slice draft names a D ID as `scope_ref` instead of inline scope. Use `mode: "scoped"` for
  Outline and `mode: "full"` for Cycle. Admission reads the plan from the ordinary Git blob at the
  exact Specs pin and pins cap, plan, verified authority and the local resolution of the source.
  Only Outline uses line spans, rooted at the commit that confirmed the plan.
  The independently configured cap defaults to 3 distinct edited or transferred features;
  preservation-only checks do not count but stay bounded by agreed reach and existing graph and
  criteria limits. No other ArtifactReference or Core format is required.
- A first Outline may start without a Specs baseline. Confirm the change, preserve (with evidence),
  exclude and where (target docs/code/tests/trace, spec files/hunks and REQs) with the owner. Use
  only exact `spec_adds` and planned spans, not a full fallback. All committed and new spec
  changes since the plan's confirmation must fit the plan, so an unfinished Outline can be repeated
  with the same story and continues its draft. Before or during drafting, a writer may request one read-only investigation per attempt (`feature`, `question`,
  exact `paths`). A trusted Activity stages bounded regular blobs at the source commit in a separate
  read-only context; only structured cited findings, disagreement and unknowns return to the writer.
  No target commands, writes, credentials, State/Vault reads or widening. Provisional edits stay
  uncommitted until the resumed writer and boundary checks; a blocking answer discards the draft.
  This is not OS isolation and is distinct from the Director's investigation window (§4).
- `specs outline-unchanged` checks, after an Outline Work or after an amendment that needs none, that the
  Outline equals the last approved one. If it does and the owner in person (§3) confirmed this consequence with the plan,
  record an ordinary `개요 전체` approval in `결정/승인.md` using those words. Otherwise, as when the plan reopened the Outline
  even for one link, ask the owner to review and approve it.
- A slice Cycle uses the same loop, Manager, shared repair, inbox rulings and fresh final review as
  other full Cycles. It can edit the whole directory of each edited/transferred feature and the
  permitted shared files; the Outline, mapped IDs/links/destinations and verify-only directories
  stay unchanged. Do not change a read-only feature's REQ band. Reviews cover selected mapped
  obligations; preservation-only checks never synthesize passes. Pin both reviews to the merged
  digest, plan, source and evidence manifest. Reuse passes only with matching basis, plan, source
  and evidence. Every feature pane gets its `change`, `preserve` and `exclude` rows. A `failed` preservation
  is repaired in the loop. A `missing` one, an evidence request, a needed edit outside the envelope, or a
  failed verify-only feature with no permitted repair left stops as `slice_scope`; the summary names each.
- Publication and BUILD check the paths the latest Cycle Work changed, from its admission pin to its last
  cycle record. After that record `spec/` must stay identical; owner records and merges from Specs `main`
  may follow subject to the readiness checks (§6). The later Work's reviews cover intervening edits;
  the feature and transfer obligations retained between Works follow §4.
- Admission pins the target documents named for the project in `config/spec-references.json`.
  Both review panes receive the documents as read-only files, opened when needed and not pasted into the
  prompt. In final review an unlinked feature row is `met` only with a `path:line` citation of a passage in a
  staged target document that supports its text; this is neither a feature pass nor an authority transfer.

### Outline method (`spec_outline` v1)

One Work is one Outline round. Each segment runs `write` → `commit`. The writer edits the §4 spec tree under the admitted scope, using the
`결정/결정-000-처음-요청.md` (before the first approval) and confirmed reopening stories (`개요 다시 조정`), and reports each directive's status.

1. **Write and commit:** apply the bound `pf-spec-author` and `pf-spec-graph` skills and §4 write scope.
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
4. **Post-step:** write all returned questions, mark the confirmed reopening stories (`개요 다시 조정`) whose directives were not
   declined applied, only after a passing check, regenerate `현재-상태.md`, commit records and
   send the Outline round notice. The result carries status, final commit, mechanical failures,
   question IDs, unapplied directions and proposals.

### Cycle method (`spec_cycle` v1)

One segment is one cycle. The graph is [`shared` →] `prepare` → one `feature.<fid>` per selected
feature → `merge` (all-join) → `snapshot`. With no selected feature, `prepare` leads directly to
`merge`. The 64-node bound includes the three mechanical nodes. Full Cycle Admission reserves one
more node for shared repair and room for every mapped feature; exact `scope.verify` bounds a scoped graph.

1. **Prepare:** derive selection from the pinned project head, current approval and owner records
   before instantiating the graph. Refuse to prepare unless the Outline at the Cycle base
   equals the approved one (§4); the Director obtains approval of the current Outline.
   A full segment starts `shared` when an open direction names
   permitted shared edits and has no unanswered owner question, or when preparation finds shared
   graph repairs. The fixed `spec_feature_fixer` writes on one task branch from the pinned parent.
   Check the exact changed paths, preserve the Outline and mapped feature list, keep bands
   disjoint and existing REQs inside their band, and refuse new outline structure failures.
   Band changes must name that feature in the same direction; verify it in the same segment.
   After one corrective turn, an invalid shared draft stops Work with its errors before feature
   dispatch. Keep earlier directions open. A valid task commit never moves integration here.
   `prepare` checks the integration parent and bases the feature worktrees, shared references and
   basis inputs on the exact shared candidate, or on the parent when no shared change was made.
   The carry source is the last project cycle with `integrated.verdict != "skipped"`, regardless of
   outline approval. For scoped follow-ups the Director puts only selected findings into the
   scope's `issue` text. Report exclusions without adding a ledger.
2. **Separate Detail and verification scopes (index order):**
   - **Scoped Detail:** edit only targets in `scope.edits`, under the scoped execution contract.
   - **First Detail:** when no cycle with an integrated review has completed Detail, unfiltered full
     mode keeps the fixed parallel features. The free review below takes precedence. No Detail writes on the integration branch.
   - **Later unfiltered full segments:** if the latest integrated review failed and no Cycle in the
     project has used the directions protocol or recorded a bootstrap, run one free review-only
     bootstrap: verify features without a valid pass, then run the full integrated review. Edit no
     spec files, attempt no adjustments and consume no cycle allowance. A legacy pass is not a
     bootstrap, and a later scoped failure cannot restore eligibility. The Manager runs only if there is feature rework:
     feature parts of open directions, supplied unfinished adjust directives, carried findings, AC/Verify gaps or unapplied
     answers mapped to features. A shared-only direction does not need the Manager. With no rework use the fixed review-only graph. For any feature in
     these segments without a valid pass or writing assignment, review its own carried items once
     without Detail, `find_fix` or `fix`. Outside the bootstrap, skip that review when the feature has a known
     structure failure: its text is unchanged, so it would only fail again.
   - **Allocation:** give the usage-gated Manager those items, feature one-liners, relation groups,
     the undefined names that several features use with one line per use, the links between features,
     file sizes and remaining segments, not the full spec. Code splits mixed directions once by `changes`:
     only the shared half goes to `shared` and only the feature half goes to the Manager, with the same ID.
     The Manager provides goals, assigns each feature half to all its affected features and covers each
     adjust directive, or defers items with a reason and a cause (`dependency`, `owner_decision` or `limit`).
     It groups directions that describe one gap (`same_cause`) and names the one feature that writes their rule; the other
     features of the group wait for its verified text, link to it, and do not run if it has no pass.
     It may name the one feature that `defines` a shared name; the writers receive that decision. A feature that
     runs before the definer may pass with the name undefined; the check of the merged spec then asks for its link. Code derives affected features from `changes`, or from the named features of
     the findings a direction resolves if `changes` is empty. Own items attach to the feature, or
     are deferred together by feature ID. A finding covered by an open direction for one of its
     affected features is not a separate own item, even when the feature takes other directions.
     Deferral keeps work open. An owner answer is a feature's item only while its story is `유효`, or is
     `반영-기다림` and admitted to this Cycle; an applied or replaced story gives no item, also not from an earlier
     deferral, so every item a feature gets has its story in that feature's context. Code refuses assignments with shared-file edits, no affected features
     or an unanswered owner question. It allows one corrective turn; if still invalid, send an
     error and return the Work without starting the segment.
   - **Verify:** with an exact `scope`, use exactly `scope.verify`. For other features, reuse passing
     merged evidence across approvals (sentence-change and reopened `개요 전체` approvals alike) whenever the
     REQ band, feature pass basis (§4) and applicable source commit and selected evidence **set** still match.
     Later Detail changes, failed or unmerged verification, or high or medium integrated Detail findings still
     invalidate a pass. Missing basis is not reusable in a scoped or source-pinned run. Managed segments
     additionally check recorded neighbor references for staleness and review assignments plus missing passes.
     Recheck every counted pass against the exact merged tree. When only text that a passed feature links to changed after
     its review, the integrated review of the merged text settles the pass: it receives the feature with the changed nodes (`rechecks`), and the pass
     stands on the merged basis (`integrated.confirmed`) unless a high or medium finding or an open or new direction concerns the feature. Without a usable review the pass does not count.
3. **Composite features:** each assigned feature node invokes one internal `SpecFeatureWorkflow`
   through the composite handler. The interpreter admits no more than **4** concurrent branches
   (independent of provider slots, §8). Activities create task worktrees serially, and move a
   clean one left by an earlier run forward when all its commits are already in the new base. Otherwise they
   keep its commits on a `-kept-<commit>` branch and start a fresh one. If such a branch of the same Cycle number has
   the same Outline approval and the same base text of the feature (generated decision lists aside), the fresh branch of
   a feature with an unscoped Detail starts with one commit that takes only the feature's folder from it and names the
   source. The text counts as unreviewed: the writer is told to check it against its items, and the check and review run
   as usual with this text in the diff. Provider panes use per-node working folders. Code groups assigned features into waves: the features of a wave run
   together, and a wave starts when the one before it has ended. A feature waits for another only when
   it follows a direction whose authority file the other edits in this Cycle, when the other writes the rule of a
   `same_cause` group or defines a shared name it uses, or when the Manager says so in `after`. Users of a shared name without a definer do not run
   together. Other references and a shared owner adjustment never make a feature wait; the integrated review reads the
   merged result. When features wait for each other, the one held back least goes first and reads the
   other's earlier text. Later waves read earlier verified results. The recorded plan keeps the waves; for every Cycle the
   Method retains the settled order, a notice announces it, and `productforge.work progress` shows them with the state of each feature.
   An earlier feature that edits such an authority file and has no verified pass blocks its
   consumer before any provider runs (`prerequisite_failed`); keep the consumer's own items and directions
   available for reallocation. Other domain non-passes likewise supply evidence rather than
   failing the graph, so passing siblings can merge.
4. **Selective merge and snapshot:** check the integration parent, merge the exact shared candidate
   first if present, then each passing child's exact `verified_commit`, never its ref, in derived order
   for assigned features and otherwise in index order. A retry may adopt this Cycle's exact already
   merged prefix, not an unrelated advance. If the branch tip differs, record `conflict` and refuse.
   Failed/conflicted, out-of-scope, question-blocked and outline-proposal drafts are kept, not
   merged; cycle records name their branches (worktree paths derive from them). Serialize returned
   questions before gating for inline focused and micro Cycles. Full Cycles instead
   send questions and Outline proposals to integrated review as an inbox. A feature
   with a blocking question does not pass; one with only proposals can (see `spec_feature`).
   Mark a work-item story applied only if every recipient Detail reports
   `applied` or `not_needed` with reasons and every recipient passes and merges. Managed plans
   record that evidence cumulatively per directive; the story remains queued until every directive
   is done. Snapshot the merged commit and its exact `spec/` digest.
5. **Integrated review:** the independent Opus EvalOfficer runs outside the graph. For an exact
   `scope` (`focused`/`micro`), run it once only if all required features have current passes and
   no blocking question, outline stop, high issue or unapplied supplied adjustment remains.
   Otherwise skip the review and record its criterion `not_run`. When run, review
   the merged `spec/` digest against pinned approval number, its outline commit/digest and exact
   `결정-000` (before the first approval), active stories and their authored digests. Check intent (`## 설계 선택` included) and cross-feature
   conflicts; tag each finding `detail|outline` and give feature/REQ. No Outline pane transcripts or
   summaries are inputs. In full mode, also review when a feature fails. The Outline or
   feature list is an Outline stop; shared files and bands are Detail. Code uses the proposed paths
   and verifies the actual shared diff, not the model's level tag. Cover each high or medium finding
   with a direction or owner question, and judge every
   earlier open direction (including deferred ones) as `resolved`, `partial`, `unresolved` or
   `obsolete`. Once earlier directions exist, focus on them, changed text and its interfaces;
   on unchanged text raise only contradictions or high findings, except for earlier findings supplied
   for explicit recheck. Pass uncovered findings from the latest integrated review, including all
   legacy findings for bootstrap. Recheck each and report it again only if it still holds; these
   findings do not get a `previous` status. Low findings never fail a review, invalidate a pass or open work by themselves:
   a feature that is assigned in the next full Cycle receives them, and otherwise they stay listed in the record. A review with
   nothing but low findings counts as passed. The writer in a full Cycle settles a low item only by correcting wording, a link or a number in
   text it already edits, never with a new rule. The low findings of the final reviews form one list: a later final review that read a node
   named by a note replaces it. The PR body shows the list and BUILD planning receives it. A gap in a flow is reported once for the
   whole flow, with every interruption, failure and repeat of its steps. Code checks coverage and citations against the pinned
   snapshot; preserve findings with an unknown feature as featureless. Do not invent product
   behavior or uncited external rules. List known edit locations in owner-question directions;
   leave `changes` empty only when the locations are unknown. Write a blocking `답-기다림` story after
   review. Its answer and any related valid stories accompany the direction for Manager, feature and
   integrated review inputs, independent of the question's REQ band. Once answered, a direction with
   affected features but no listed edits can be assigned; use the answer and the check to identify
   necessary edits inside each assigned feature. If the direction packet is still invalid
   after one correction, retain findings, store `directions: []` without applying review status
   updates or inbox rulings, and stop with `invalid_directions`. Carry pending entries with the same
   IDs to the next review. A covered row points to a new direction. Reject only when existing
   authority already answers and the text already follows it; a rejection does not fail the review. The reason goes to the feature
   as a low item if the next Cycle assigns it. Record a
   reviewer-made choice in a covering direction's `decided`. Only a direction needing a change to the Outline writes
   a blocking Q; its first numbered choice keeps the Outline and says how the feature can follow it. A failed review never turns raw inbox entries into owner questions.
   A valid integrated `resolved` closes a direction irrespective of its allocation or merge results.
   Accept `obsolete` if relevant text was removed, an answered owner question or newer Outline
   can supersede it, an applied task names it as `<I-ID> 대신`, or all assigned
   participants merged. A Cycle does not assign a direction that an applied task, or one it
   admits, replaces that way; the direction stays open until a review closes it. When code closes a direction because a path
   disappeared, its findings remain eligible for allocation and review. A newer approval or owner
   answer can supersede an earlier direction. If an answer keeps the approved Outline, the
   next integrated review rejudges that direction and issues a new direction for any edits still
   needed before they can be dispatched. Open directions and outstanding deferrals prevent convergence.
   Admission pins the external excerpts configured for the project, reading config and sources at
   the same AgentFabric `main` commit. Stage them read-only for review, with JSON Pointer extraction
   where configured; cap at 256 KiB per item and 512 KiB total, fail closed. Slice evidence has the
   same caps. The item cap leaves room for a whole existing Operation specification (KnowledgeOS's was
   111 KiB when set); exceeding it stops every SPEC Work of that project until the entry is split or the cap reviewed.
6. **Readiness and final review:** the deterministic precheck applies §6 items 1–5 to the same snapshot even if
   integrated review was skipped. Cycle admits `gate-no-blocking-question`, `gate-verify-acs`,
   `gate-integrated-review`, `gate-structure`, `gate-final-review` and `feature-<fid>-pass` for each reserved feature,
   using the same feature set as the graph bound above. Project-wide blockers (including any
   missing pass outside a scoped Work, open high-severity issues, unapplied supplied adjustments
   and outline stops) keep `gate-structure` unmet. The review verdict is evidence for
   `gate-integrated-review`, not authority to bypass the gate. If review did not run,
   `productforge.readiness-gate.v1` is the independent evaluator of record. `gate-final-review`
   is `not_run` until all other criteria pass. Then use the same admitted Opus executor in a fresh
   pane, outside the project checkout, with no earlier findings, integration directions, cycle records
   or verdicts. Supply the whole outline, owner intent records, pinned external contracts and the
   resolved `decided` choices still in effect. If a pane gives no usable packet after its correction
   or is confirmed finished without a result, ask one more fresh pane for that packet. If neither
   gives a usable result, stop with `error`, record no final verdict and charge neither the cycle
   allowance nor the approval's free failure. Provider limits and unknown outcomes follow the shared
   Work rules above. Read every node if the project has no final review yet or the
   owner requested a full read. Otherwise compare to the last final review, passed or failed, and read the nodes changed since, the
   users of a decision edited since, and everything that the findings of a failed one point at; if something cannot be located, read every node.
   Judge current Outline items with changed requirements or dependencies and items that no final review has judged met, or all
   items in a full read or after any edit of the Outline. The record takes over another met item, with the Cycle that judged
   it (`final.carried`), only while all its evidence is unchanged. Check the result's citations and bind it to the exact checked digest.
   Both reviews use one graph bundle: changed nodes, their edited lines, deleted nodes, direct-neighbour
   excerpts, applied stories that the specification cites, an index of those nodes, and a searchable full index with node files for further layers. A repeated integrated review compares to the
   last integrated review's reviewed commit. Changed external text and valid stories also count.
   `config/spec-review.json` sets the primary packet threshold at 100,000 characters by default,
   between the graph experiment's roughly 76,000-character rewrite and 150,000-character original
   bodies; change review used about 38–42k incremental tokens versus 55k for the full read. Over the
   threshold group by feature and shared nodes, retain the same outline, and join judgments and
   findings in code. Review up to four packets at once and join them in packet order. A single
   feature group is indivisible. The bound review skills own reading and ruling procedure.
7. **Disposition (in order):** all criteria satisfied without an outline/question stop →
   `complete` (`converged`); invalid directions, outline finding/proposal or blocking question →
   `return_to_director` (`stop`, route by §3). Scoped and micro Cycles admit no continuation and
   stop after one incomplete segment. After a failed final review they stop `final_review`, with
   a proposal for a full Cycle on unsliced work. In the full loop, repair the first failure in the
   same loop if assignable and not blocked by an owner choice. Stop `final_review` if there is no
   assignable repair or owner question, or on a second failed final under the approval.
   An unfiltered full Cycle stops `no_progress` when it assigned
   at least one direction (including a shared-only attempt) and none of the previously open directions is judged resolved, partial or
   obsolete in this review. Otherwise record `RemainingWork` and continue with cycle n+1 inside the
   same Work, without a Director wake. Consuming the ordinary cycle allowance stops as `cycle_budget`
   independently of the Work's segment cap; a smaller admitted segment cap can also stop Work.
   Technical stops can yield `failed`. The Team caps segments and repeated-gap assessments; the
   direction progress rule does not depend on whether the unmet criterion IDs change.
   The allowance is three non-converged cycles per Outline approval, since convergence or the first
   Cycle that takes or defers a newly queued work-item story. List that story ID in `inputs.adjustments`
   only on the first attempt. The first failed final review per approval (per slice ID across
   approvals of an unchanged Outline) does not consume ordinary allowance but still counts adjust attempts.
   Admission reserves one extra segment for each eligible exemption: that failure and the free
   bootstrap. A partially applied story does not reset it again.
8. **Post-step:** every cycle commits `cycles/C-<n>.md`, applied adjustment records and `현재-상태.md`,
   with the refreshed decision lists as the only change under `spec/`, and sends the cycle-end notice. The terminal result carries the final cycle's
   domain fields and record commit; earlier cycles remain in their committed records. The
   Director wakes at Work completion, not between segments.

### SpecFeatureWorkflow and spec_feature

- **Fixed first Detail:**
  `spec_feature` routes `[detail → commit_detail] → find_fix → commit_find_fix → review`.
- **Managed Detail:** use the assigned goal, directions, directive subset and own items. Run `find_fix`
  only without a historical passing baseline. Writers, fixers and reviewers get read-only
  `ctx/task.json` and `ctx/references/`: exact verified files from passed features of earlier waves,
  base files for other references, and only the assigned external excerpts. Where the owner answer
  settles a direction, it takes precedence, then the rule, verified predecessor text, base text and
  goal. Match field values exactly. Omit missing
  optional citations; a missing authority remains an error. Whole neighbouring features are left out
  when they do not fit beside the cited files; overflow of what the work cites stops the feature, never truncates (128 KiB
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
`needs_human` and scope violations go to `finalize` without a pass. So do Detail outline proposals,
except in the first Detail and in a managed Cycle: there the feature's own files still get their review and can merge, while
the proposals reach the integrated review through the `inbox`.
Never widen scope on failure.

- **Detail:** first project Detail writes behavior, AC and Verify for every REQ in scope. Later
  Detail checks carried findings against current text, applies only still-valid findings, relevant
  answered stories and adjustments, and fills listed AC/Verify gaps. `findings_status` records
  `applied|already_resolved|obsolete|deferred` with a note. Report every adjust directive with a
  status and reason; return shared changes as `outline_proposals`.
- **Find+fix (once):** keep every high even over `issue_cap` (10; default; owner may change), fill
  remaining slots with mediums by impact and drop lows. Code enforces the cap and logs drops.
  Report grounded issues as `fixed` or `open`, with `evidence` (`path:line` list) for
  current-behavior claims.
  If no high/medium is reported, discard edits and still run independent review. `fix` does not
  search again; it handles only open review findings.
- **Read-only review:** first review is full after Detail or without a usable prior baseline.
  Otherwise use the Activity-computed diff (`ctx/review.diff`, covering the feature directory)
  from the valid prior review SHA
  or the SHA examined by this loop's full review. Diff mode checks listed items at their cited
  locations, regressions in changed hunks and whole-file gate format. No new medium/low in
  unchanged text; report a pre-existing gate failure or shared-rule violation as `preexisting_high`.
  Findings can include `kind` (`unresolved|regression|preexisting_high|gate`), `evidence`
  (`path:line` list), `expected` and `replacement`. Pass requires no remaining high/medium; low alone
  does not fail. Accept results only for the exact SHA and inputs reviewed. On reconciliation,
  discard a mismatched result and rerun review; only valid review results count against budget.
- **Working folder:** for `detail`, `find_fix`, `review` and `fix`, a trusted Activity sets the
  pane's cwd to `<run_dir>/workspace/<node>_r<n>/`. It stages `work/` (the feature's `<n>-<이름>.md`,
  targeted `REQ-*.md` and their linked `기준/` files when the task targets specific REQs, or the whole
  feature directory otherwise; unstaged files are preserved automatically on commit), `ctx/` (the read-only
  graph outline and only linked nodes—with foreign REQs narrowed to linked `#anchor` sections or core above
  `## 세부`—feature metadata, applicable tasks and decision stories, findings and diff), optional `source/` evidence
  and `result/`. Do not stage unrelated feature files, Git data or the intake story.
- **Scope checks:** apart from the node's result in `result/`, writers may create, edit, rename or delete
  files only under `work/` (`<n>-<이름>.md`, `REQ-<m>-<이름>.md`, `기준/기준-<n>-<nn>-<이름>.md`); the reviewer
  may change nothing. Trusted Activities check the folder, reject out-of-scope changes or extra files
  as `scope_violation`, and copy back and commit only the writer's feature tree.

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
Adding, removing or replacing a file still changes the basis.

### BUILD (`WorkRunWorkflow`)

**Ordinary BUILD plan (`build_plan` v2).** The owner request permits a read-only product outline.
It lists ordered results (one PR each) with a title, owner deliverable and the criteria proved there, plus
held criteria and reasons. It has no Works, paths or providers. Allocate every approved criterion exactly
once, to the first result where the whole Verify can pass, not where its first code appears. A Verify can keep what only the real environment
shows in a last part whose sentence starts with `운영 승인 뒤 실제 환경:`, `… 확인:` or `… 운영 환경에서는`, bold or not. With text on both sides code splits it there: the criterion is always allocated by its test part, and
BUILD plans, implements and judges that part alone (the admitted description covers exactly it). The plan lists the real parts as `live`;
`show` keeps them as open checks, and no Work, merge or finished plan closes them. In any other criterion, if a clause
requires the real private network, real accounts or devices, or the actual owner, hold the whole criterion.
A configured local test that proves the whole Verify is not a hold. A slice or confirmed single-task
no-spec-change fix keeps its direct path.

The Director shows the collected outline before recording one immutable owner go-ahead binding the
digest, approved Specs pin, target repository, branch, starting SHA, verbatim words and time. At each
result boundary `advance` admits and starts one detail-planning Work on the then-current exact head.
It uses the earlier results' committed code, and plans only this result's criteria. It may move a criterion
with a reason only to a later numbered result, never to held. Recompute the allocation from accepted
moves. After verified collection, admit implementation Works from those details in order. Each Work
names its goal, exact write paths (including tests), earlier dependencies and criteria. Each Verify names
the observation and its first provider (this Work, an earlier dependency, or an existing pinned file).
Check all defects together, including coverage, held kinds, order, admissible paths and Work record sizes.

For both stages `build_manager` proposes against pinned criteria, Verify, linked rules and target guidance;
`build_eval` reviews independently. Neither writes Specs or target code. A structurally invalid proposal skips
review. Keep all findings: an unknown Work or criterion means the entire result (or outline).
The `allocation`, `order`, `provider`, `held` and `path` kinds block; `other` is advisory. Give
outline notes to the detail drafter and reviewer of the result that holds the criterion. Give detail
notes to the matching implementation Work or, if none matches, to all Works in that result.
Allow at most two drafter corrections; each answers every blocker. A malformed review is corrected
by the reviewer, not the drafter. On re-review check prior blockers first, then only the changes and
their effects. If blocked, stop and report the findings to the owner in Korean. Keep accepted plans
and the stopped detail proposal and findings in `build-plans/<project>/`, bound to collected Works.

Every planned WorkSpec, including detail planning, references the outline digest and its plan-local ID.
Admission recreates the draft and checks authorization, verified predecessors and prior result merges
under the allocation lock.
Reject changed drafts and duplicate admissions. Planned Works start only at the exact recorded
head (again after the branch lock); even clean descendants are refused. Planned file paths bound
the Manager's implementation graph. The Manager, implementers and reviewers of a planned Work see which criteria later Works and results
own; what is missing there is a low note, never a failed review. An explicit owner replacement may supersede a stopped Work
only after reconciling terminal status and outstanding effects, with the work branch back at the
recorded head; it records the words and does not reuse stopped Work commits. Its Manager receives those words with
the stopped Work's remaining gaps and last failed reviews, and puts them into the goals. The planner of a replanned result receives the same. An unreadable record is named there and does not block the replacement. An unresolved effect
blocks replacement of a code Work, but not read-only planning. Replacing a stopped detail plan uses
the prior proposal and findings and the owner's exact words. When no code Work of a result has
completed, the owner may also replace its detail plan instead of retrying a stopped code Work, after
putting aside that Work's commits. This replaces only that result's details, including its moves;
merged results and the authorized outline stay. After the lock, an unreadable GitHub or a local
Specs `main` that is behind is retried for up to 3 hours; a different approved pin is terminal.

Advance takes no ordering input. After verified collection it starts at most one Work or reports a
wait or stop. When a result is complete it stops for one PR; publication and sync follow §7. Advance
observes a merge by the owner whose PR head contains the result and whose merge reached the verified
default branch, then requires the exact synchronized checkout head before continuing. It checks that
merge and head again before planning or replanning the next result and before its first code Work.
If accepted details move criteria, the first advance reports those moves once; the next can start
implementation without new approval. There is no PR watcher or automatic retry. Usage waits follow
the existing provider policy. Derived progress distinguishes verified Works and criteria from merged
results and criteria. `show` presents held criteria, accepted moves, open notes and the next action
alongside the outline and the current result's available Works. A new approved Specs pin stops the plan; compare the original AC/Verify and
reachable REQ rules (including linked documents, decision stories and contract excerpts), and ask for a new plan.

The Director translates the confirmed request into a content-only WorkSpec draft; it does not
write assignments, graph data or control records. Single-task changes still use the `build` Team,
not an Officer. `productforge-build` supplies the Director procedure.

1. **Admission:** verify the draft names `team/build`, contains one exact approved Specs PR
   head (§7) and one target base commit still on the prepared integration branch. Each draft
   criterion contains only `criterion_id` (`ac-<n>-<m>`); reject supplied descriptions. Admission
   looks up the parsed AC and Verify at that pin, preserves the draft, and sets the WorkSpec
   description to `AC-<n>-<m>: sha256:<hex>` over compact UTF-8 JSON `[id,text,verify]`.
   Experience verifies that digest from retained Verify evidence without reading Specs. Older
   records remain readable by status and collection but their prose descriptions are not accepted
   for dispatch. `constraints` is bounded data: `change_level` is `none`, `detail`, `outline` or
   `new` (first build of a new spec); `max_tasks` may lower the method's implement-node limit.
   Before publication, size `CompletionAssessment`, the first evaluation record to reach its live
   Core limit, including the last admitted segment, both evidence references and retry IDs. If it
   cannot fit, report how many trailing criteria to split off.
   Admission resolves the Team and target locally, pins the live Core contract, and publishes the
   immutable draft, validated WorkSpec and resolution receipt together. Changed acceptance or
   authorization must go through Admission again. Slice BUILD additionally names the confirmed
   `scope_ref` and a `{kind:"target_default",repo,branch:"main",commit}` pin. Verify the current
   remote default tip and local ancestry to the clean integration base; resync and re-pin if needed.
   Recheck the approved head's final review evidence and blocking questions on the approved pin and
   current Specs `main` (§6). Require a converged Cycle and a passed final review for the pinned
   specification; an owner merge alone cannot substitute for this proof. A slice additionally requires exact scoped convergence, the same latest plan and
   `spec/` tree on verified Specs `main`, and no merged target PR for that slice. Take all final AC/Verify for each
   transfer or target change contract; otherwise join the explicitly named final REQs to their ACs.
   Preserve-only BUILD checks must join ACs owned by a touched feature without granting neighbor
   writes. Reject a subset or arbitrary old criteria. The BUILD base may be a clean descendant of
   the Outline source pin only if the declared source-root trees are identical. Compare the excerpts
   cited by the spec's `X-n` rows between the reviewed reference pin and the BUILD base; unrelated
   external text does not invalidate the review. In a slice Admission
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
   Manager, implementers, reviewers and evaluator receive the assigned REQ statements, criteria and
   Verify text from the Specs pin, with only the explicitly linked `## 세부` sections. A directly linked
   REQ supplies its statement, criteria, linked detail sections and their immediate `기준`, but does not
   open another REQ. Include the assigned material's shared rules, external rows with `위임:` and pinned
   excerpts, and accepted decisions. References are deduplicated. Material that is not inline is read-only
   and indexed by item, file and referring item. External row backlinks do not expand the material.
   Each Activity builds its recipient's text from the pins and checks the AC/Verify digest before
   dispatch. Workflow payloads carry IDs and bounded record data, not the full criterion text.
   References never add assignments or write
   scope. An unresolved rule fails preparation. The Manager emits graph data only, or returns questions
   when the admitted work is blocked. At run binding and composition, BUILD rechecks the Team
   digest and compares only executor selections with the admitted definition (§2). SOUL text,
   skill text and capability prompt or schema edits alone do not invalidate Admission; BUILD
   composes with current profiles and checks those profile pins at node dispatch. SPEC still
   compares its full resolved definition with the Admission copy.
3. **Method `build` v1:** at most 12 scoped implement nodes, each followed by exactly one
   independent review of its exact output. A review node has one graph attempt; rework is only
   via a failure edge back to its implementation. Code adds that edge to every review, for up to four reworks, each on top of the last commit. Review success
   unlocks dependent implementations; overlapping scopes must be ordered. Together implement
   scopes and criteria must cover the segment's admitted work without widening it.
   A read-only review limitation is neither a product defect nor a passing test. A single
   integrate handler joins all review paths and merges only the reviewed commits; its fixed
   executor handles conflicts only. It receives the pinned AC/Verify for its own citations, the
   incoming task and already merged tasks that touched the conflicted paths. For an unresolved
   merge, returned spec questions, a provider limit or invalid integrator output, abort an unfinished
   merge only while the WorkRun holds the
   lock, the checkout is on the admitted branch at the recorded pre-merge head, `MERGE_HEAD` is the
   reviewed commit, and no path outside that merge has changed. Save and record the merge files in
   the run directory first. An abort does not move the branch. If cleanup is refused, record why,
   retain the lock for stale-lock checks, and preserve the questions or provider-limit wait outcome.
   Roll back a rejected committed merge only while holding the lock on a clean checkout at the
   exact recorded output. Save and record that commit under `refs/productforge/rollback/<work_id>/<n>`,
   then compare-and-swap the branch to the pre-merge head and update the checkout without resetting
   the branch again. If the branch has moved, refuse and record the observed head. A single
   mechanical check follows integration, rerunning all implement checks before the final check.
   The evaluator is never a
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
   for all admitted criteria on the current integration head. Verify is prose unless its **leading**
   code span starts with `$ `, as in ``Verify: `$ python3 -m unittest tests.test_x` passes.``
   Run only the span's text after `$ `. Success requires exit 0; express expected failure in the
   command itself (`` `$ ! cmd` ``). An unmarked span is prose, never a command.
   A failed, timed-out or unexecuted command bars `met` for its AC, both at evaluator correction
   and before recording the assessment. Each check and command Verify runs
   in the target worktree with plain `bash -c`, resolving tools from the environment the Worker
   inherits from the account's interactive shell (see [`productforge-runtime`](.agents/skills/productforge-runtime/SKILL.md)).
   Commands are not sandboxed and have a 15-minute timeout each. The independent EvalOfficer judges every admitted criterion
   with current evidence and reviews the full integrated diff for cross-task conflicts. A
   criterion passing in an earlier segment must still pass now. `complete` requires a completed
   graph and all admitted criteria `satisfied` in the current assessment. `RemainingWork` records
   the `unmet` or `not_run` gaps. Each BUILD gap summary uses at most 512 canonical JSON payload
   bytes, including escapes; the evaluation artifact retains the complete reason. A failed write
   leaves the last stored assessment pinned for collection. Without a WorkSpec `continuation_policy`, return to the Director
   after the first incomplete segment. With a policy, continuation targets only the gaps with
   the same Manager (a planned code Work has one such continuation, on its own integrated head, after the approved pin and that head are observed again; a segment that merged nothing stops instead), within admitted bounds and the ceilings in the [Team registry](config/registry.json).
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

A spec converges and may be marked ready for review only when all six hold (missing/malformed
files fail closed):

1. No blocking story waiting for an answer.
2. Every `REQ-<n>` has `AC-<n>-<m>` criteria each with a command-checkable or observable `Verify`.
3. Every feature passed its `spec_feature` loop in current state; no open high-severity finding.
4. The integrated review (`spec_macro_review`) passed at the exact `spec/` digest checked by
   the gate.
5. Structure: the spec tree and graph pass §4's checks, and the current outline has a confirmed approval (`개요 전체` or sentence-change approval).
6. The fresh final review passed at that same digest after items 1–5 passed (§5). The current `결정-000`
   (when used) and authored story digests still match the review's owner-record pins.

For a slice, only the admitted mapped feature obligations need current passes; a preservation-only
invariant needs supported evidence, not a synthetic feature pass. Only a question positively
classified outside the admitted reach can be excluded. Structural/grammar checks still run across
the project, and independent integrated review and exact digest/approval equality still apply.

## 7. Targets and Git

- **Specifications repository (`Vaults/Specs`):**
  - Persistent branch `<project>` from `main`; feature task branches `wt/<project>/<fid>-c<n>` and
    shared task branches `wt/<project>/shared-c<n>-repair-<effect hash>` (retries of one effect share
    a draft; a later Work never inherits it), with worktrees under the Specs worktree
    root. Workflow Activities create, commit and merge task worktrees. Retain task branches and
    worktrees referenced by cycle records.
  - A **draft PR** from `<project>` to `main` opens at the first Outline. Publish every completed
    round and cycle at the terminal Work boundary; if a Work ran several cycles, publish their
    committed history together in cycle order. Mark the PR ready only on convergence (§6), at the
    pushed head with no queued work-item story or waiting Outline sentence change; return it to draft before another revision.
    Generate the ready body from that clean pushed head via `productforge.status pr-body`:
    the Outline's flowchart and sentence changes, recorded checks, remaining low findings, and (when recorded)
    the final result, its item evidence and decisions made on the owner's behalf.
  - For a slice Cycle, check the cumulative diff at publication as specified in §5.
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
- **Planned BUILD result PRs:** publish only at the result boundary. Cite the pin and ACs and
  use the exact `ProductForge-Build: <plan-digest>/<result-number>` line printed by advance. The
  owner merges; synchronize the prepared checkout to the verified default tip before advance
  can start a Work for the next result. A closed unmerged or mismatched PR stops the plan.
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

- **Promotion:** before the Cycle, the feature overview must contain a `Target locator` (§4) for the
  still-effective target behavior, checked against the verified target default branch. Inventory the
  full observable post-change behavior of the touched feature,
  preserving still-valid examples, failures/recovery, limits, dependency and privacy rules. Distinguish
  actual, intended and disputed behavior; send contradictions to decision stories. Preserve stable IDs only
  where meaning is unchanged; map local handles to exact accepted criteria without copying prose.
- **Same implementation PR:** in the AgentFabric Operation update its spec docs and trace with the
  behavior. A promoted primary heading contains only a `specs-reference` fence with JSON
  `{repo,project,feature,ref,path}` and optional resolving local links. `ref` is `Specs@<sha>`;
  `path` is `<project>/spec/기능/<n>-<이름>/<n>-<이름>.md` in that repository. Other target docs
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
- **Furnace & provider panes:** each project has one furnace, the Temporal Worker process in the `hc`
  terminal `<project>.furnace`. It serves only the queue `<task_queue>.<project>`, so projects run side by
  side without taking each other's work. Registered
  Activities run provider nodes in fresh interactive panes, never one-shot print modes, with
  commands resolved from the executor registry. Provider panes run with `hc run --bg --no-notify --outlive-parent --name <name> -- <cmd>`
  (deterministic name `<feature, BUILD task or project>.<step>.r<round>.<tag>`, ≤32 chars; the target is
  shortened first; `productforge.pane_names` owns the rule). The isolated pi agent directories
  trust this checkout except `Tmp/worktrees/External` (`config/harness/pi-trust.json`). agy trusts
  exact folders only, so each agy launch first trusts its own folder. Activities reconcile before launch
  (adopt valid result, else reattach live pane, else launch), pass prompt file + one-line trigger,
  validate one JSON result (`summary` prose, hashes in named fields, one corrective prompt), and
  heartbeat during `hc wait --timeout 20` (`hc get` status `{app, state, kind, msg}`; never
  infer status from the screen). A turn that ends in `error` because the provider could not be reached or was
  overloaded, not in a login, limit or content error, is no answer: the pane stays, no corrective prompt is used
  up, and the same session is asked to go on after growing pauses, for up to about 30 minutes of an outage. If the
  connection does not come back, the pane is closed as finished without a result. This holds for every role,
  also in BUILD. Added result fields are optional; reconciliation still requires
  the matching review pin (§5).
- **Provider slots:** Outline, feature nodes, integrated review and BUILD provider panes take a
  per-project, per-harness lease (`productforge.provider_slots`) before launch, using `max_panes`
  from the executor registry. Reconcile leases by deterministic pane name; a live pane counts
  until cleanup. Slot waiting heartbeats and costs no review. Work usage gating is in §5.
- **Activity limits:** feature child provider Activities and the integrated spec review allow 3h
  start-to-close, a 35s heartbeat timeout and up to 5 attempts, backing off from 30s to 10min
  (default; owner may change). The interpreter's default limits apply to BUILD effects and the
  Outline writer and commit nodes: 3h schedule-to-close, a 45s heartbeat timeout and
  up to 3 attempts with backoff.
  Mechanical checks rerun idempotently on retry. After heartbeat loss, a pane Activity retry
  first adopts the surviving pane or its existing valid result.
  Deterministic input errors are not retried; an unreconciled effect may still stop the run.
  Activity retry does not grant additional graph attempts.
- **Deployment:** all furnaces share one source checkout, environment and set of role briefs. Before
  swapping them, stop new dispatch in every project and let active workflows finish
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
- All resume context lives in `Vaults/Specs` records (`결정/`, `cycles/`, generated
  `현재-상태.md`) and ProductForge State — never only in
  conversation or Temporal history. Effects (panes, Git ops, PRs, notices/threads) carry stable
  IDs and reconcile before retry. On Worker restart, Temporal replays Workflow history; pane
  recovery follows the Activity reconciliation limits in §8. Temporal restart uses PostgreSQL.
- **Safe boundary:** let running work reach a boundary before entering `INTERVIEW`. Park only
  with no workflow of the project running; otherwise propose waiting or ask for an explicit owner
  stop. Park and resume require exact approval rows. See `productforge-mode` §4 for the
  record procedure. Projects are independent: each has its own blacksmith session and furnace.
- **S-D20 rollout hold:** readers can land first; slice authoring, admission and publication wait
  for both the ProductForge release and the separate owner-reviewed SpecHub `_contract` merge.
  Admission requires `<!-- productforge-slice-contract:v2 -->` in the committed root `AGENTS.md`
  at local Specs main matching observed SpecHub main. A draft `_contract` branch, local edits or an
  unverified tip cannot enable writes. Follow the quiescent swap (§8), including source/skill sync,
  an empty running/waiting workflow listing, and reconciliation of unstarted receipts and effects
  under the old runtime; never rewrite old receipts or cancel work to force the swap.

## 12. Not in scope

A Web console and recovery from operator-error restarts. See the Director SOUL for the one-project-per-session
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
qualify are skipped, not deferred. Never use `현재-상태.md`, the outer Work summary, chat, a log, a notice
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
