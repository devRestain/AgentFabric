---
name: productforge-interview
description: Open ProductForge's Opus Dialogue pane for new-idea/lane-3 intake, blocking-question interviews or level-boundary steering, write the intake brief or record accepted user answers/verbatim direction through spec-git, and never edit specification text.
---

# ProductForge Interview

Read ProductForge `AGENTS.md`, `SPEC.md` sections 2–6 and 9–11,
`hermes/blacksmith/SOUL.md`, `config/executors.json`, and
`Vaults/Specs/AGENTS.md`. Load `productforge-mode`, `spec-git` and
`hc --skill`. This is the direct human Dialogue for intake, INTERVIEW or
STEER, not a graph node that decides for the user. The Manager never discusses
idea or spec content; it assembles context, opens this pane and waits. Never
open it before running atomic graphs reach the safe boundary. Pause an
affected BUILD and preserve its approved spec pin and partial evidence.

## Intake path (new idea or lane 3)

Use this path when the user brings a new idea (no Specs project yet) or
confirms a lane-3 re-scope in `productforge-mode`. The Manager picks and
validates the project ID with the user against `spec-git`'s rules
(`^[a-z][a-z0-9]*(-[a-z0-9]+)*$`; `main` and `wt` reserved), never discusses
the idea's content itself, and opens the Dialogue pane. Reconcile any existing
brief and retained intake results before launching; never invent user answers
or proceed before the user says the intake is enough.

Prepare retained prompt/result files under
`States/Operations/productforge/runs/<intake-id>/{prompts,results}/` and
launch/collect with step 2 below (deterministic pane name `<= 32` chars from
`[a-z0-9_-]`, fresh Opus session, `hc wait "$INTERVIEW_PANE" --timeout 20`).
Run with `--cwd "$R"` for a new project without a Specs checkout yet (or
supply bounded read-only paths to the existing spec, ADRs and prior brief for
lane 3). Instruct Opus in the same grill-with-docs style as step 1—ask
focused questions, explain options and trade-offs, challenge contradictions or
unverifiable assumptions, restate ambiguous intent for user acceptance, never
infer consent from silence or invent answers—to mature the idea across goal,
users, core flows, must/should/won't, constraints and open points, stopping
when the user says it is enough.

The Dialogue pane's write allowlist is only the brief at
`States/Operations/productforge/briefs/<project>.md` (mode `0600` not
required) and its retained intake result JSON (brief path, observed user
provenance and summary). Write the brief in Korean with these sections:

```markdown
## 사용자 원문
<verbatim key statements as spoken by the user>

## 합의된 요약
<agreed goal, users, core flows, must/should/won't and constraints>

## 범위 밖
<explicitly excluded scope>

## 열린 질문
<unresolved points to carry into level 0>
```

No `Vaults/Specs` file is written, edited or committed at intake; open
questions stay in the brief and become level-0 "open points". The Manager
verifies the brief sections and observed user provenance, records the absolute
brief path (`$R/States/Operations/productforge/briefs/<project>.md`) for
every later round, and hands off to `productforge-spec` to start the level-0
round (or, only if the user explicitly asks for a tiny project, the one-pass
level-2 round). Retain a pane still awaiting the user and apply step 4's
ownership/cleanup rules once the user is finished.

## Steering path (STEER)

At a ready level-0 or level-1 boundary without a newer steering record for
that level (compare UTC `date` against `levels/L<level>.md`),
`productforge-mode` derives STEER. Use this path instead of the Q/ADR steps
below. Level 2 ready normally routes to macro review/PR through
`productforge-spec`. Reconcile existing steering files and retained Dialogue
results before opening another pane; never fabricate a direction or proceed
while the user has not answered.

Prepare the same retained Dialogue brief/result locations and launch/collect
with step 2 below, using a deterministic identity for this steering event.
Give Opus the exact Specs checkout/commit, completed level, bounded read-only
draft/brief/previous-steering paths and the verified Specs project-branch link
(`https://github.com/devRestain/SpecHub/tree/<project>`). State whether the
local draft commit is actually published at that link; do not push to make a
link appear current. If local-only, explain that and provide its exact commit
and checkout alongside the branch link.

The steering brief tells the Dialogue pane to explain this level's draft in
Korean with that link, walk the user through choices and take direction.
Use step 1's direct-user/provenance rules; the Manager supplies no content
answers. Confirm whether the user wants `advance`, `repeat` or `finish`;
`finish` requests macro review/PR and never bypasses readiness. Do not use
`stop` as a record value. Silence and a pane becoming idle are not direction.

Allocate a fresh positive project-local S number from current/history IDs
and retain the mapping for retries; the filename number is independent of
`level` (0–2), so repeat boundaries retain earlier records. The only Specs
write allowlist for this path is `<project>/steering/S-<n>.md`:

```markdown
---
level: 0
next: advance
recorded_by: dialogue
date: 2026-12-01T10:00:00Z
---
## User words
<verbatim Korean words as spoken by the user>

## Directives
- D1: <one faithful restatement of the user's instruction>
```

Use the actual completed level, confirmed next action and current ISO-8601
UTC datetime, strictly newer than the level result. Keep front matter flat,
one-line scalars. Number directives D1, D2, … within the record; preserve the user's wording separately from Opus's faithful
restatements. Clarify ambiguous direction directly with the user. Opus commits
only this steering file via `spec-git`'s explicit-file convention in `PW`,
never pushes or edits any other Specs file on this path.
Retain the commit, file, directive IDs and observed user provenance in the
Dialogue result. No interview Q/ADR record is required for steering alone.

The Manager verifies those records and the clean scoped diff, then re-runs
`productforge-mode`: advance/repeat hands the exact steering commit to
`productforge-spec`; finish hands off `macro_review_and_pr`. Preserve all
records for writer/reviewer input. Report remaining uncertainty and retain a
pane awaiting the user; use step 4's ownership/cleanup rules. No other work
runs while STEER is awaiting direction.

## 1. Assemble the unresolved questions (INTERVIEW)

Use the project integration checkout prepared through `spec-git`. Read all
open questions and their requirement references, associated spec context,
prior ADRs and the original user brief. Inspect any completed workflow results
not yet serialized; the Manager allocates/writes returned questions in that
checkout through `productforge-spec` before opening the interview. Do not
start another project or concurrently write the same question/ADR files.

Create a retained interview brief under ProductForge-owned
`States/Operations/productforge/runs/<interview-id>/prompts/`, with:

- The exact project checkout and input commit, the Q IDs and their current
  metadata/text, related REQ/AC IDs, and bounded read-only spec/ADR/brief paths.
- An explicit write allowlist of the question files and allocated
  `decisions/ADR-<n>.md` files; allocate positive project-local ADR numbers
  against current/history IDs without reusing retired IDs. No `spec/**` edits,
  implementation work, Git branches/worktrees/remotes/push/PR or further agents.
- The record formats below, and a result path under the interview's `results/`
  for answered/unanswered Q IDs, ADR paths, decision provenance and summary.
  Keep uncertain decisions open; a summary is not evidence of user acceptance.

Give the interviewer this grill-with-docs style instruction in the brief:

> Read the supplied documents before asking. Find facts in those documents
> yourself. Walk the user through unresolved choices and their dependencies;
> ask one focused question at a time, explain concrete options, consequences
> and a reasoned recommendation when useful, and challenge contradictions or
> unverifiable assumptions. Let the user answer directly in this pane. When
> the answer is ambiguous, restate the proposed decision and get the user's
> acceptance. Do not infer consent from silence, your recommendation, a
> Manager message, an earlier model summary or a Discord receipt. Never
> invent an answer. Preserve unresolved questions and report the remaining
> blocker instead of choosing for the user.

## 2. Open or reattach the interactive Opus pane

Take the command from the `dialogue` role of `config/executors.json`
(interactive Claude Opus 5.5 with only the `pf-dialogue` skill bound; slash
commands are disabled in that pane). Never type a provider command yourself,
and never replace it with another model, a headless print invocation or a
Hermes child.
Use a deterministic retained interview-pane name with at most 32
`[a-z0-9_-]` characters. Inspect `hc ls`, `hc get` and existing results before
launching: reattach to this interview if live, adopt its proven completed
records if finished, and stop on an unrelated occupant. A fresh interview
gets a fresh provider session; never reuse the macro reviewer's session.

```sh
PY="$R/Runtimes/productforge/.venv/bin/python"   # R: live AgentFabric root
eval "set -- $("$PY" -m productforge.executors argv dialogue --shell)"
hc run --bg --no-notify --outlive-parent --name "$INTERVIEW_PANE" \
  --cwd "$PW" -- "$@" \
  'Read <absolute interview brief> and begin the direct user interview.'
```

`argv` also writes the role brief the command injects; stop if it fails.

Use a brief path safely quoted as data, not shell-expanded user text. The
first prompt is only the one-line file trigger. Check `first_message.sent`
where provided and the pane's actual readiness; on a failed/uncertain launch
or send, read and reconcile before resending. Give the user the pane name and
how to select it in Herdr App; `hc attach <pane>` is the optional terminal
route, with `Ctrl+\` to detach. The user talks directly to Opus in that pane;
the Manager routes content discussion there, never answers for the user or
attaches its own tool call to the live session.

Inspect OSC 7501 `hc get` status as an object (`app`, `state`, `kind`, `msg`).
Use `hc wait "$INTERVIEW_PANE" --timeout 20` for collection. An interactive
agent becoming idle/done may merely mean it asked a question; check the
records and its message, never assume the interview is complete. `reason:
message` is processed before waiting again; timeout is no reason to relaunch.
When Opus is waiting for the user, report the pane and open Q IDs and yield
without a background model/polling loop. Send ordinary clarification through
`hc send` only after state/read inspection; slash commands use `hc keys`.

## 3. Record only accepted user answers

The interviewer writes the human's actual accepted answer to the existing
question, preserving its original body and required metadata. While unresolved
retain `status: open` and `answer: null`; do not use an empty string or a
guessed default to make the gate pass. Once answered, use:

```yaml
---
blocking: true
requirement: REQ-1
raised_by: spec_writer
status: answered
answer: <YAML-safe text of the actual accepted answer>
---
<original question text>
```

Keep the originating `blocking`, `requirement` and `raised_by` values intact.
Retain the question as provenance. For each accepted decision write the
allocated `decisions/ADR-<n>.md` recording all fields required by Specs AGENTS:

```yaml
---
status: accepted
context: <the documented choice and originating question>
decision: <the user's accepted decision>
consequences: <consequences discussed and accepted by the user>
source_question: ../questions/Q-1.md
---
```

Use block scalars/quoting for multiline or special-character values; the ADR
may contain supporting prose but must preserve those fields. A proposed
interpretation remains `status: proposed` until the user accepts it. Do not
present inferred consequences as accepted facts; ask if material consequences
remain undecided. Link the answer/ADR in the interview result to the observed
user turn or retained user statement and the source question. A later spec
writer will cite the ADR from the spec; neither Opus interviewer nor Manager
edits normative spec text during this step.

The interviewer explicitly stages/commits only its assigned Q/ADR files in
`$PW`; it never pushes. It cannot load `spec-git`, so the brief spells out the
exact `git add -- <paths>` and the commit subject/body in `spec-git`'s format.
The Manager checks the diff, exact metadata, provenance, ADR links and clean
checkout. If evidence of a claimed human answer is missing, report it as
unverified and return it for clarification, rather than manufacturing it.

## 4. Return to SPEC or preserve the block

Re-read questions/ADRs and PR state with `productforge-mode`. If blocking
questions remain, report their IDs and the interview pane and stay in
INTERVIEW; user absence, silence or a pane crash never resolves them. Preserve
partial accepted records and resume the same interview context after recovery.

When all blocking questions have accepted answers/ADRs, derive the next mode.
For SPEC, hand the exact decision commit and ADR references to
`productforge-spec`; a fresh registered spec task applies the decisions and
repeats readiness/macro review before submission. If an old PR is still open,
report PENDING and coordinate the explicitly requested correction through
SPEC without treating old approval as approval of the new spec. Any changed
spec needs new human approval; never resume BUILD just because answers exist.

Report Q/ADR IDs, exact commit, still-open questions, observed versus claimed
answers, next mode, retained panes and actual notice outcomes. Kill/remove only
an interview pane this run started, after records are retained and the user is
finished with it; preserve a pane still awaiting a direct user conversation.
