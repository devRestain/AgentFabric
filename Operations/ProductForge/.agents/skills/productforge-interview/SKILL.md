---
name: productforge-interview
description: Conduct intake, outline review, adjustment and blocking-question conversations, and write the resulting ProductForge owner records.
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

## 2. Intake brief

Use intake as routed by `SPEC.md` §3. Confirm the project ID (§4) and prepare
its checkout with `spec-git`. If a brief exists, resume from `## 대화 재개 지점`.
Discuss goal, users, core flows, must/should/won't, constraints, excluded scope
and open points until the owner says it is enough. Keep the brief current
before pauses. For a sufficient issue source, use the issue URL and a verbatim
snapshot of its body if recording it in the brief.

Write `$PW/$PROJECT/brief.md` in the `SPEC.md` §4 format. Keep key statements
verbatim under `## 사용자 원문`, distinguish agreements from open questions,
and leave a usable resume point. Apply §1 and hand off Outline proposals to
`productforge-spec` §1.

## 3. Outline review and directions

For outline review, summarize what changed, starting with `spec/index.md`,
design choices and their alternatives/reasons, the feature map, and shared
contracts. Use the paths appropriate to the §4 layout. Read related ontology,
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
record. Keep prior verbatim lines intact when appending turns to a draft;
update the directives, UTC date and status only to reflect the conversation.
Do not edit confirmed, queued or applied directions. For migration or layer
separation directions, explain the applicable §5 route before confirmation.

For opted-in work, run the S-D20 preflight in `spec-git` before writing slice records.
Confirm the canonical target, initiating source pin, and scope with four views: change,
preserved invariants with citations, exclusions, and exact edit/add/target paths and REQ joins.
Embed the plan in the initiating `outline_revise` using `SPEC.md` §4. After Outline, record
any Cycle spans and verify reasons in a new confirmed D record under the same slice ID,
then confirm the current outline. A preservation-only feature is not an extra write. On
cap overflow propose independently mergeable slices, not fewer required checks. For withdrawal,
prove the candidate cannot land, then record the restoration as an abandonment Outline (§7),
not an `adjust`.

Apply §1. Continue the conversation for a draft; for confirmed revisions,
approvals or queued adjusts, hand off to `productforge-spec` §1.

## 4. Blocking-question interview

Inspect open Qs, cited REQ/ACs, relevant spec files and earlier decisions and
cycle evidence. Use the questions actually committed by spec workflows, or
questions recorded by `productforge-build`. Leave unresolved questions open
with `answer: null`.

For an explicitly accepted answer, keep the question body and provenance
unchanged; update only `status: answered` and `answer`. Use a one-line scalar;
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
