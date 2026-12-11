---
name: productforge-interview
description: Hold direct owner conversations in blacksmith for optional intake (brief.md), outline review and directions (directions/D-<n>.md), detail adjustments, and blocking-question interviews (questions/Q-<n>.md and decisions/ADR-<n>.md), validating with productforge.specs check and regenerating STATUS.md after every record write.
---

# ProductForge Interview

Read ProductForge `AGENTS.md`, `SPEC.md` (§§2–4, 6, 9 and 11), and
`Vaults/Specs/AGENTS.md`. Follow the preloaded `director/blacksmith/SOUL.md`
and `productforge-mode` instructions, and load `spec-git`. `blacksmith` holds
**every** owner conversation directly in plain, friendly Korean — never
launch a separate provider pane or delegate owner conversations. Never edit `<project>/spec/**`,
product code, or GitHub approvals; write only records of the owner's words and
regenerate `STATUS.md` via code.

## 1. Shared conversation discipline and record protocol

### Conversation rules (all paths)

- Read existing project records (`brief.md`, `spec/`, `directions/`, `cycles/`,
  `questions/`, `decisions/`, `STATUS.md`) before asking; never ask for a fact
  you can inspect directly.
- Speak concisely in plain, friendly Korean (except technical terms and proper
  nouns).
- Ask one focused question at a time; present concrete options, trade-offs,
  consequences, and a reasoned recommendation when helpful.
- Challenge contradictions and unverifiable assumptions. Restate ambiguous
  intent and wait for explicit owner acceptance.
- Never invent an owner answer or infer consent from silence, your
  recommendation, a prior summary, or a Discord notice receipt.

### Safe-boundary guard

- Never write or commit inside `$PW` while a Temporal workflow is actively
  running on `$PW`. Let running workflows reach their boundary first.
- If a BUILD defect raises a blocking question (`needs_spec`), pause the
  affected build while keeping its approved `Specs@<sha>` pin and partial
  evidence.

### Record-write sequence (run after every record write)

Resolve canonical live AgentFabric root `R`, `SPECS="$R/Vaults/Specs"`,
`PW="$R/Tmp/worktrees/Vaults/Specs/$PROJECT"`, and
`PY="$R/Runtimes/productforge/.venv/bin/python"`:

```sh
# 1. Allocate numeric ID when creating D-<n>, Q-<n> or ADR-<n> (never reuse retired IDs):
N=$("$PY" -m productforge.specs next "$PW/$PROJECT" D)   # D | Q | ADR

# 2. Write or update the record file under "$PW/$PROJECT/..."

# 3. Validate every record in the project (exit 1 lists errors; fix before commit):
"$PY" -m productforge.specs check "$PW/$PROJECT"

# 4. Commit ONLY the written record file(s) explicitly via spec-git:
git -C "$SPECS" -C "$PW" add -- "$PROJECT/<record-path>"
git -C "$SPECS" -C "$PW" commit -m "docs($PROJECT): <subject>" -m "- <what changed and why>"

# 5. Regenerate STATUS.md via code (never hand-write) and commit it explicitly:
SOURCE_COMMIT=$(git -C "$SPECS" rev-parse "$PROJECT^{commit}")
OBSERVED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
"$PY" -m productforge.status render --specs "$PW" --project "$PROJECT" \
  --source-commit "$SOURCE_COMMIT" --observed-at "$OBSERVED_AT" \
  --pr-state "$PR_STATE" --pr-draft "$PR_DRAFT" --pr-approved "$PR_APPROVED" \
  [--pr-url "$PR_URL"] --write
git -C "$SPECS" -C "$PW" add -- "$PROJECT/STATUS.md"
git -C "$SPECS" -C "$PW" commit -m "docs($PROJECT): regenerate STATUS" \
  -m "- updated after <record>"
```

Omit `--pr-url` when `PR_STATE=none`. Commits outside `<project>/spec/` do not
invalidate a `spec/` digest review. Commit all owner records **before** pinning
`base_commit` and verifying no intervening spec change for any workflow run.
After step 5, re-derive mode with `python -m productforge.modes`
(`productforge-mode` §1).

## 2. Intake conversation (`INTAKE` → `<project>/brief.md`)

Intake is **optional**. Use it when the idea is immature or lacks a sufficient
reference. If a sufficient source (such as a clear GitHub issue) already exists,
skip intake conversation and either propose `SpecOutlineWorkflow` directly or
record `<project>/brief.md` with the issue URL and a verbatim snapshot of its
body.

1. Pick and validate `<project>` ID with the owner
   (`^[a-z][a-z0-9]*(-[a-z0-9]+)*$`; `main`, `wt`, `_contract` reserved) and
   prepare the `<project>` checkout `$PW` via `spec-git`.
2. If `$PW/$PROJECT/brief.md` already exists, read it first and resume from
   `## 대화 재개 지점`.
3. Mature the idea across goal, users, core flows, must/should/won't,
   constraints, out-of-scope items, and open points. Stop when the owner says
   it is enough.
4. Write `$PW/$PROJECT/brief.md` in plain, friendly Korean with these exact
   sections (updating before any pause so nothing is lost):

```markdown
## 사용자 원문
<verbatim key statements as spoken by the owner>

## 합의된 요약
<agreed goal, users, core flows, must/should/won't and constraints>

## 범위 밖
<explicitly excluded scope>

## 열린 질문
<unresolved points to carry into Outline>

## 대화 재개 지점
<where to resume if paused, or ready-for-outline status>
```

(Issue-source alternative: record the issue URL and a verbatim snapshot of the
issue body.)

5. Run §1's validate → commit → STATUS → re-derive sequence.
6. When intake is sufficient, propose `SpecOutlineWorkflow` (`productforge-spec`)
   and wait for one-line owner confirmation.

## 3. Outline review and directions (`OUTLINE_REVIEW` / `adjust` → `directions/D-<n>.md`)

Use this path when mode is `OUTLINE_REVIEW` (after an Outline round, after a
cycle stopped on an `outline`-level finding or outline proposal, or after
confirming an outline-level change on an approved spec) and whenever recording
a detail-level `adjust` direction.

1. For `OUTLINE_REVIEW`, lead with a concise Korean summary of `spec/index.md`,
   especially `spec/choices.md` (in layered; or `## 설계 선택` in `index.md` for
   legacy/split: choices, alternatives, reasons, affected features) and
   `spec/map.md` (when layered). Mention only changed rules from
   `spec/contracts/index.md` / `spec/contracts/<name>.md` (or split
   `spec/contracts.md` / the legacy index section). Read the ontology,
   `background/` (when present), feature files (`features/<fid>/index.md`,
   `requirements.md`, `details/` in layered; `features/<fid>.md` in
   legacy/split), latest cycle and directions as needed to explain directive
   status and outline-level findings/proposals. Share the draft PR link or say
   the result is local-only. Keep existing `legacy` or `split` layout unless the
   owner explicitly directs **layered layout migration**: before recording that
   `outline_revise`, explain and get explicit owner authorization for the full
   route — full-mode `SpecOutlineWorkflow` with `layout_migration: "layered"`
   (mechanical move followed by writer L1/L2 rewrite) and, after
   `outline_approve`, a **full verification cycle** because every feature's
   verification basis changes. Splitting existing requirement text into
   `details/` is a later, separate `adjust` direction that the owner confirms,
   run as an explicitly authorized unscoped `SpecCycleWorkflow` with
   `features: [<named features>]` (`scope` omitted), noticed clearly — never
   as `micro` or `focused`.
   (The `knowledgeos` project migration is the owner's planned test run of this
   route; never claim it has run.)
2. Allocate `N` with `productforge.specs next "$PW/$PROJECT" D` and write
   `$PW/$PROJECT/directions/D-$N.md` with flat one-line `key: value` front
   matter:

```markdown
---
kind: outline_revise
status: confirmed
recorded_by: blacksmith
date: 2026-12-04T01:02:03Z
---
## User words
<verbatim owner words, immutable once recorded>

## Directives
- D1: <faithful restatement of the owner's instruction>
```

Allowed `kind` / `status` pairs and `## Directives` rules:

| `kind` | Allowed `status` | `## Directives` | Usage |
|---|---|---|---|
| `outline_revise` | `draft` \| `confirmed` \| `applied` | Required (`- D<k>: ...`) | `draft` saves an ongoing outline-review conversation across turns/pauses; `confirmed` marks owner-confirmed edits ready for `SpecOutlineWorkflow`; `applied` is set by workflow only. |
| `outline_approve` | `confirmed` | May be empty | Recorded only on explicit owner approval words for the current outline (direction record only, never a GitHub approval). |
| `adjust` | `queued` \| `applied` | Required (`- D<k>: ...`) | Detail-level request inside `spec/features/<fid>/` (layered) or `spec/features/<fid>.md` (legacy/split) (no shared-contract, feature-list, REQ-band, or `ontology.md` change), or an owner cycle-budget extension after `HALTED` (the first cycle attempting the `adjust` resets the budget; never raise `cycle_budget` instead). Queued for next Detail; only the workflow marks it `applied` after all recipients pass and merge. Partial results stay queued. |
| `park` | `confirmed` | May be empty | Project parking (`productforge-mode` §4). |
| `resume` | `confirmed` | May be empty | Resuming a parked project (`productforge-mode` §4). |

Rules:
- `recorded_by` is always `blacksmith`; `date` is ISO-8601 UTC
  (`YYYY-MM-DDTHH:MM:SSZ`).
- Always keep both `## User words` and `## Directives` headings; the
  `## Directives` body may be empty only for `outline_approve`, `park`, and
  `resume`.
- Never alter recorded owner words in `## User words`. When continuing a `draft`
  `outline_revise`, keep prior verbatim lines intact and append new verbatim
  owner turns before updating `## Directives`, `date`, and (once confirmed)
  `status: confirmed`. Never edit `confirmed`, `queued`, or `applied` records.
- Number directives uniquely `D1`, `D2`, ...; restate faithfully without
  inventing unasked scope.
- If a workflow is currently running in `$PW` when the owner gives a
  detail-level adjustment, acknowledge the owner's verbatim words and write/commit
  the queued `adjust` `D-<n>.md` at the workflow boundary right before launching
  the next `SpecCycleWorkflow`.

3. Run §1's validate → commit → STATUS → re-derive sequence, prepare the
   plan (`productforge-spec` §1: tiny proposal shown once, reporting excluded
   unrelated findings without a parallel ledger; no repeat if that exact
   execution was already explicitly approved), then route:
   - `outline_revise` (`draft`) → stay in `OUTLINE_REVIEW` and continue the
     conversation.
   - `outline_revise` (`confirmed`) → propose `SpecOutlineWorkflow`
     (`productforge-spec`, scoped with ≥1 edit on existing files, or clearly
     noticed full mode for first outline, structural additions/full changes, or
     explicit layered migration with `layout_migration: "layered"`).
   - `outline_approve` (`confirmed`) → hand off to `productforge-spec`
     (first Detail of a new/undetailed project and post-migration full verification cycle
     use explicitly authorized full mode; outline-revision/scoped follow-ups
     use their own narrow cycle scope, never assuming all). Get one-line
     confirmation if the approval did not already explicitly approve that
     execution.
   - `adjust` (`queued`) → propose bounded `SpecCycleWorkflow`
     (`productforge-spec`: `micro` or `focused` with `features: []`, never
     widening without owner approval), or — for a layer-separation `adjust`
     moving existing requirement text into `details/` — propose an explicitly
     authorized unscoped `SpecCycleWorkflow` with `features: [<named features>]`
     (`scope` omitted), noticed clearly (never `micro` or `focused`).

## 4. Blocking-question interview (`INTERVIEW` → `questions/Q-<n>.md` + `decisions/ADR-<n>.md`)

Use this path when mode is `INTERVIEW` (any `questions/Q-<n>.md` has
`blocking: true` and `status: open`). `SpecOutlineWorkflow` and
`SpecCycleWorkflow` serialize their own returned questions via Activity; if
BUILD ends in `needs_spec`, serialize the returned questions first with `productforge.specs next "$PW/$PROJECT" Q` (one
file per question, `status: open`, `answer: null`, exact 5 fields below), run
§1's validate → commit → STATUS sequence, and re-derive `INTERVIEW`.

1. Read all open questions, their referenced `REQ-<n>` / `AC-<n>-<m>`, related
   `spec/` files, prior `decisions/ADR-<n>.md`, `brief.md`, and latest
   `cycles/C-<n>.md`.
2. Interview the owner directly (§1 discipline). Keep any unresolved question
   at `status: open` and `answer: null` — never write an empty string or a
   guessed default to satisfy the gate.
3. For each question with an explicitly accepted owner answer:
   - Update `$PW/$PROJECT/questions/Q-<n>.md`, preserving `blocking`,
     `requirement`, `raised_by`, and the original question body verbatim,
     changing only `status` and `answer` (flat one-line `key: value` front
     matter; exact 5 fields):

```yaml
---
blocking: true
requirement: REQ-101
raised_by: spec_writer
status: answered
answer: "Owner's actual accepted answer as a YAML-safe one-line scalar"
---
<original question text>
```

     Keep `answer` on one line and JSON double-quote (`"..."`) whenever it
     contains colons (`: `), `#`, quotes, or special characters; never use YAML
     block scalars (`|`, `>`) in `Q-<n>.md` (`gate._check_question` parses flat
     one-line scalars only). Retain `Q-<n>.md` as provenance.

   - Allocate `M` with `productforge.specs next "$PW/$PROJECT" ADR` and write
     `$PW/$PROJECT/decisions/ADR-$M.md`:

```yaml
---
status: accepted
context: "Documented choice and originating question"
decision: "Owner's accepted decision"
consequences: "Consequences discussed and accepted by the owner"
source_question: ../questions/Q-1.md
---
```

     Use flat one-line scalars (JSON-quoted when needed) in front matter and
     put any longer supporting prose in the Markdown body below `---`. Keep
     `status: proposed` until the owner explicitly accepts the decision; never
     record inferred consequences as accepted facts.
4. Run §1's validate (`productforge.specs check "$PW/$PROJECT"`) → commit
   (explicit `Q-<n>.md` and `ADR-<n>.md` paths) → STATUS → re-derive sequence.
5. Route on the re-derived mode:
   - Blocking questions still open → report remaining open Q IDs and stay in
     `INTERVIEW`.
   - All blocking questions answered → report Q/ADR IDs, commit SHA, and
     derived next mode (`OUTLINE_REVIEW`, `CYCLE`, etc.), and propose the next
     workflow (`productforge-spec`) for one-line owner confirmation. Never edit
     `spec/**` directly and never resume `BUILD` until the revised spec passes
     verification and receives fresh human GitHub approval.
