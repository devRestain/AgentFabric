---
name: productforge-interview
description: Explore an idea or an open product question with the owner, conduct intake, outline review, adjustment and blocking-question conversations, and write the resulting ProductForge owner records.
---

# ProductForge Interview

Follow the Director SOUL for authority and conduct, `SPEC.md` §§3–4 for routing
and record formats, and `spec-git` for the Specs checkout and commits.

## 1. Conversation and record protocol

Read the relevant records before asking. Ask one focused question at a time;
name concrete options, trade-offs and a reasoned recommendation where helpful.
Challenge contradictions, restate ambiguous intent and wait for acceptance.

Use `PY` (live venv), `PROJECT` and `PW` from `productforge-mode` §1. Allocate
new numeric IDs without reusing retired IDs:

```sh
N=$("$PY" -m productforge.specs next "$PW/$PROJECT" D)   # D | Q | ADR
```

After writing, run `spec-git` step 2 to validate, commit the explicit records
and regenerate and commit `STATUS.md`. Re-derive mode via `productforge-mode`
§1. For words received during SPEC Work, follow `productforge-spec` §4
before writing in the checkout.

## 2. Exploration

Use this for intake and whenever the owner wants to think something through. It
starts no Work and changes no `spec/` file. Match the depth to the question: a
small one needs only steps 1, 5 and 6.

**Hold first.** When the project already has an outline and the topic could change
the spec, open one Q with `blocking: true` whose text starts with `탐색 보류:` and
names the topic, before discussing options. Only the finishing step below answers
it. It keeps the project in `INTERVIEW`, so no Cycle, publication or BUILD proceeds on
a spec the owner is reconsidering. If the spec PR is ready for review, return it to
draft (`spec-git`) and confirm that it is. While Work runs or the project is parked, talk and take notes in
the conversation, and write records only when `productforge-spec` §4 or the owner's
`resume` allows it.

1. **Walk the real use.** Take one recent or concrete occasion and fill a table
   in the owner's words: how they learn of it, where and on which device they
   read, decide and confirm, and what happens when they are late, mistaken or
   offline. Compare it with the current spec and point out every empty cell.
2. **Imagine the failure.** Ask why this would be unused in six months, and what
   would be hard to undo. Name the assumption that matters most and is least
   supported.
3. **Widen the options.** Give two to four real alternatives, including doing
   less. Before leaning on an option the owner already prefers, get an
   independent proposal or critique when the choice is costly to reverse.
4. **Investigate only what could change the choice.** Follow the
   `investigation-window` skill with
   `ROOT=$R/States/Operations/productforge/investigations`. Read answers that
   exist in local files yourself.
5. **Compare and recommend.** Show a table of the options with advantages,
   disadvantages and conflicts with recorded decisions, then your recommendation
   and what would change it. When behavior is hard to picture, show the message
   or screen as text, a Mermaid diagram or a window's sketch.
6. **Settle one point at a time.** Record it as below before moving on.

Record in `SPEC.md` §4 formats, so nothing depends on the conversation:

- **Open point:** a Q with `blocking: false`, `raised_by: blacksmith` and the REQ
  it concerns, or `none`. Set aside points stay open Qs.
- **Decision:** restate it in one sentence and wait for the owner's confirmation.
  Then answer the Q and write its ADR as in §5. Both the answer and `decision`
  must be complete sentences that are clear without the conversation, because
  later readers receive only them.
- **Body of the ADR:** `## 사용자 원문` (verbatim), `## 제외한 선택지` (each with
  its reason), `## 근거` (source URLs, and the checked note's file name and digest),
  `## 다시 검토할 조건`. Omit a heading that has nothing to say.
- **Changed mind:** answer a new Q with an ADR whose `context` names the one it
  replaces, and set that one to `superseded`. Never rewrite an accepted decision.
- Lasting preferences about how to work are decisions too. Permission to run
  something is not; it ends with that run.

Commit each decision when it is made (§1). When the owner calls the exploration
finished, list the new Q and ADR IDs and agree on one route:

| Result | Route |
|---|---|
| No outline yet | Carry it into the brief (§3) |
| Nothing in the spec changes | None |
| The merged spec changes | `productforge-mode` §3 |
| Something the owner sees in the Outline changes | One `outline_revise` that cites the ADRs (§4) |
| Only detail changes | One `adjust` that cites the ADRs (§4) |

Record the direction first, then answer the holding Q in the same commit with the
route and the direction ID, or with the owner's confirmation that nothing changes.
An accepted ADR that changes behavior always needs a direction.

## 3. Intake brief

Use intake as routed by `SPEC.md` §3 and explore as in §2. Confirm the project ID (`SPEC.md` §4) and prepare
its checkout with `spec-git`. If a brief exists, resume from `## 대화 재개 지점`.
Discuss goal, users, core flows, must/should/won't, constraints, excluded scope
and open points until the owner says it is enough. Keep the brief current
before pauses. For a sufficient issue source, use the issue URL and a verbatim
snapshot of its body if recording it in the brief.

Write `$PW/$PROJECT/brief.md` in the `SPEC.md` §4 format. Keep key statements
verbatim under `## 사용자 원문`, distinguish agreements from open questions,
and leave a usable resume point. Apply §1 and hand off Outline proposals to
`productforge-spec` §1.

## 4. Outline review and directions

For outline review, summarize what changed, starting with `spec/Outline.md`,
design choices and their alternatives/reasons, the feature map, and shared
contracts. Use the §4 paths. Read related terms,
background, feature files and the latest cycle/directives as needed. Report
unapplied directives and outline findings. Share the observed draft PR link
or say the result is local-only.

Record the owner's direction in `$PW/$PROJECT/directions/D-$N.md`; for
example:

```markdown
---
kind: outline_revise
status: confirmed
recorded_by: blacksmith
date: 2026-12-04T01:02:03Z
---
## User words
<verbatim owner words>

## Directives
- D1: <faithful restatement of the owner's instruction>
```

Use the kind/status and heading rules in `SPEC.md` §4 (including `park` and
`resume` for `productforge-mode` §4). Number directives uniquely within the
record. Put into `## Directives` only what the writer must do to the specification.
Your own steps, such as updating the PR, showing the result or stopping, stay in
`## User words`: a writer reports them as unapplied and the Work returns unfinished. Keep prior verbatim lines intact when appending turns to a draft;
update the directives, UTC date and status only to reflect the conversation.
Do not edit confirmed, queued or applied directions. If the owner replaces a
queued adjustment, confirm which one it replaces and record the new `adjust`
with `replaces: D-<n>` (§4 of `SPEC.md`). Submit only the new adjustment to the
Cycle. The earlier record stays queued on disk until the replacement is applied;
do not close it by hand. To replace a choice shown under `대신 정한 것` in STATUS, confirm
its I-ID and the owner's replacement. In the new `adjust`, write the directive as
`I-<cycle>-<n> 대신 <replacement>` and name the behavior and locations it affects. An I-ID
without `대신` is only a mention and leaves the choice in effect.
Do not use the D-only `replaces` field or rewrite the Cycle record. If the requested choice
changes the Outline, use an Outline sentence change (below) or an `outline_revise` instead.

### Change sentences of an approved Outline

No model writes the Outline after its approval (`SPEC.md` §4). For a few sentences that leave the feature
list alone, while no Work of the project is open:

1. Open a fresh `reason` investigation window. It first reads the whole Outline, then the owner's words, and
   returns every sentence that must change together, each as exact old and new text. Do not propose the
   sentence the owner mentioned and find the others later.
2. Write one `outline_edit` draft with all pairs, long enough that each old text occurs once:

   ````markdown
   ---
   kind: outline_edit
   status: draft
   recorded_by: blacksmith
   date: 2026-12-04T01:02:03Z
   ---
   ## User words
   <verbatim owner words>

   ## Directives

   ## Outline edits

   ```old
   <exact current text>
   ```

   ```new
   <exact new text>
   ```
   ````

3. Run `"$PY" -m productforge.outline_change show "$PW/$PROJECT" D-<n>` and give the owner its whole output
   unchanged. Do not summarize the text.
4. Wait for an answer to that change by its number. Another "go on", or approval of something else said
   before or after, is not approval. If the owner wants other words, edit the draft and show it again.
5. Run `"$PY" -m productforge.outline_change apply "$PW/$PROJECT" D-<n> --answer "<the owner's exact answer>"`.
   It commits the record and the Outline together, and that is the approval; do not also record an
   `outline_approve`.

If the command refuses, follow its reason; never edit the Outline by hand. When the feature list, a whole
chapter or the flow of the product changes, reopen the Outline with an `outline_revise` instead, and say that
the whole Outline then needs a new approval.

### Slice plans

For opted-in work, run the S-D20 preflight in `spec-git` before writing slice records.
Every `outline_revise` in a sliced project carries a plan. A new slice uses its own D ID as
`slice_id`. Any later change to it (an owner's Outline change, an answered Outline question, a
`slice_scope` stop) is a new D record with the same `slice_id`: put what the Outline must write
now in `spec_scope.edits` and `spec_adds`, and leave both empty when only the Cycle or BUILD
scope changes. An Outline that failed or did not finish needs no new record: propose it again
with the same D ID. Keep earlier changes under the same plan until restored (`SPEC.md` §4).
After the slice's implementation is merged, start a new slice.

Confirm the canonical target, initiating source pin, changes, preserved invariants with
citations, exclusions, exact Outline/BUILD paths and REQ joins. For a promotion, confirm the
current local path and heading or symbol for the writer's `Target locator` (`SPEC.md` §7).
If the slice uses shared
contracts configured for the project, include `spec/external.md` in `spec_adds` when it does not
exist: a Cycle cannot create a missing shared file. Show the current Outline, when it exists.
After its approval, a plan that edits or adds `spec/Outline.md`, even for one feature link, reopens it: say so,
and that the whole Outline needs a new approval afterwards. If its text calls a planned feature
`기존 방식 유지`, plan that wording as an edit too. Before asking for confirmation, explain the
exact feature directories and permitted shared files:

> 이 계획을 확인해 주시면, 마지막으로 승인하신 Outline이 그대로일 때 Outline도 승인한 것으로 기록하겠습니다. 처음 쓰는 Outline이거나 바뀐 내용이 있으면 Outline을 보여 드리고 따로 승인을 받겠습니다.
>
> 상세 검증에서는 수정하거나 권위를 옮기기로 한 기능의 폴더 전체와 허용된 공통 문서를 고칠 수 있습니다. 허용된 공통 문서는 용어, 공통 규칙, 설계 선택, 배경 설명, 외부 규칙, 그리고 기능 지도의 번호 범위입니다. 검증만 하기로 한 기능은 파일을 바꾸지 않습니다. 그 밖의 수정이 필요하면 멈추고 범위를 다시 확인하겠습니다.

Embed the plan in the `outline_revise` using `SPEC.md` §4. When mode returns `outline_review`,
after a successful Outline or after committing a plan that needs none, check the committed Outline
against the last approved one:

```sh
"$PY" -m productforge.specs outline-unchanged "$(git -C "$PW" rev-parse "$PROJECT^{commit}")" \
  --project-dir "$PW/$PROJECT"
```

If the check succeeds and the confirmation covered this approval, record an ordinary
confirmed `outline_approve` with the verbatim plan confirmation in `## User words`.
Otherwise show the current Outline and ask: `Outline을 확인해 주세요. 이대로 상세 검증을 시작해도 될까요?`
For a first Outline say `첫 Outline을 만들었습니다. 이대로 상세 검증을 시작해도 될까요?`
Do not record approval until the owner agrees. On cap overflow propose independently mergeable slices, not fewer required checks.
For withdrawal, prove the candidate cannot land, then record the restoration as an
abandonment Outline and follow its separate review (§7), not an `adjust`.

Before recording any `outline_approve`, run the full `specs check "$PW/$PROJECT"` from the
ProductForge venv. A record-only check does not approve a draft. Apply §1. Continue the conversation
for a draft; for confirmed revisions, approvals or queued adjusts, hand off to `productforge-spec` §1.

## 5. Question interview

Inspect open Qs, cited REQ/ACs, relevant spec files and earlier decisions and
cycle evidence. Use only recorded questions: from spec workflows, from
`productforge-build` or from exploration (§2). Do not turn feature inbox items or invalid
review packets into Q records. Leave unresolved questions open
with `answer: null`. A `탐색 보류:` question belongs to §2.

For an explicitly accepted answer to an Outline question, make the needed sentence change or record the
`outline_revise` (§4) before closing the question. If the owner keeps the Outline, say so in the answer.
Keep the question body and provenance unchanged; update only `status: answered` and `answer`. Use a one-line scalar;
JSON-double-quote text containing colons, `#`, quotes or other special
characters. Do not use YAML block scalars. Allocate an ADR ID and write
`$PW/$PROJECT/decisions/ADR-$M.md`, for example:

```yaml
---
status: accepted
context: "Documented choice and originating question"
decision: "Owner's accepted decision"
consequences: "Consequences discussed and accepted by the owner"
source_question: ../questions/Q-1.md
---
```

Put longer supporting prose below the front matter. Keep an unaccepted ADR
`proposed`; do not record inferred consequences as accepted. Apply §1 for the
Q/ADR paths. Report unresolved Q IDs, or report the answered Q/ADR IDs, commit
and derived mode and route the next proposal through `productforge-mode`.
