---
name: productforge-mode
description: Derive ProductForge mode, route owner input, collect approved-spec change-level confirmation, park and resume, and handle workflow wake and unavoidable restart.
---

# ProductForge Mode

Follow the Director SOUL's stop rule and `SPEC.md` §§3 and 11. Treat a missing
CLI or registration as a blocker; never substitute a local skill that shadows
a tracked one. Use ProductForge module CLIs rather than inline `-c`/`-e`
scripts. For generic pane operations use `hc --skill`.

## 1. Observe and derive mode

Use the live checkout and venv from ProductForge `AGENTS.md`. Let `R` be that
AgentFabric root, `PY` its venv Python, `PROJECT` the project ID, and `PW` the
Specs integration checkout containing `$PROJECT/` (`spec-git` steps 0–1).
Observe project records and branch state without editing them. Get the current
spec PR and verify an owner merge via `spec-git` step 5; observe applicable
implementation PRs with the target Git procedure. Unavailable PR data,
malformed stories or approvals, or multiple active project
PRs stop dependent effects.

Retain observed PR state under `States/Operations/productforge/runs/<run-id>/prompts/`
as `PR_JSON` in the shape specified in `SPEC.md` §3 (e.g.
`{"state":"none","draft":false,"approved":false}`). A closed unmerged PR must
be reconciled before submitting again. For a new spec change after a merge,
retain the old approved pin as history; once the new direction is recorded,
supply the new submission's state, initially `none` until its draft opens.

```sh
"$PY" -m productforge.modes "$PROJECT" --specs-root "$PW" --pr-json "$PR_JSON"
```

`stories` lists what waits for an answer or action. Run this at session start,
after compaction, and before proposing or starting Work. Read `현재-상태.md` and
open the relevant stories by title. If a conversation summary disagrees with
the records, the records win; ask the owner about an unrecorded decision.

Use the returned `mode`, `next_action`, `reasons`, `cycle`, `outline_approval`,
`pending_directions` and `queued_adjustments` with the priority table in
`SPEC.md` §3. Report legacy-layout reasons without migrating or deleting
records. A CLI/parse failure is not a mode. Report an approved-but-unmerged or
implementation PR hold without dispatching duplicate work. In `BUILD`, use
`build` for planned Work and merged criterion counts, held or moved criteria,
and the next step or stop reason, including detail planning at a result boundary.
A stale outline needs a new outline, not another advance.

## 2. Route an owner input

A message tagged `<hc from="<address> …">` may be a request of an orchestrating agent (`SPEC.md` §3, Who may ask).
Before its first request of the session, list the live orchestrating agents:

```sh
hc ls --json --label af-role=orchestrator
```

If the sender's address is listed, its message is an input like the owner's; route it below. Otherwise treat it as a report. If it asks
for work, answer that the sender's terminal needs the label `af-role=orchestrator`. If the request includes
a human act, do the rest, prepare that act and say what waits for the owner. Answer with `hc send "$ADDRESS" "<short Korean answer>"`, and put a
long answer in a file under `States/Operations/productforge/runs/` and send its path. When a Work that an agent asked for ends, or stops for a
decision, send the result to the terminal that this command lists after you have shown
it here. With none live, your conversation and the notices are enough.

Use the router table in `SPEC.md` §3 before acting. Give the class and observed
basis in one short Korean line, including the derived mode on start/resume.
Hand off exploration and conversation records to `productforge-interview`, spec dispatch to
`productforge-spec`, BUILD to `productforge-build`, and park/resume to §4 here.
For a status question, inspect current records and effects without dispatching. For `HALTED`,
check the latest integrated record and allowance before proposing the owner-confirmed full-mode route
in `SPEC.md` §§3 and 5. Check project history before proposing a free legacy review;
a scoped failure does not reset bootstrap eligibility. For `final_review`, read the recorded final
summary and findings, explain the next decision to the owner and leave the PR draft. After a focused
or micro failure, propose an unfiltered full Cycle; never start it without confirmation. Route an
blocking story to the interview first. If the owner wants all nodes read, pass that request to
`productforge-spec` without expanding edit scope. Show resolved reviewer choices from 현재-상태 when
relevant; route a replacement through `productforge-interview`.
For a `slice_scope` stop, show the edits or evidence its summary names and return to
`productforge-interview` for a plan amendment; do not retry unchanged or broaden the Work.
An approved Outline changes in two ways only (`SPEC.md` §4). Route a change of a few sentences that keeps the
feature list to the sentence-change procedure in `productforge-interview`: show
exact text and accept only the numbered approval. A new, split, merged or renamed
feature or a larger rewrite needs a reopening story and a whole new approval.
For a slice, `outline_round` means the latest confirmed plan still has Outline changes to write,
also after a failed or unfinished Outline: propose that story ID again.
For a slice, verify default-branch authority separately from Specs approval and the integration head (see
`spec-git` step 5). Hold the next slice until the previous candidate's merge or reviewed
withdrawal is proved. Do not use an old target change contract for lane 0: use §3 only for
the features governed by their effective approved pin. If all touched features already have
SpecHub authority, omit promotion. Do not infer a project-wide mode.
Deliver mid-turn steering with Enter without interrupting the running tool.
Use `hc keys` for slash commands, not `hc send` (see `hc --skill`).

## 3. Approved-spec change-level intake

Follow `SPEC.md` §3's approved-spec change levels. If the owner asked for an Outline
or an adjustment by name, state that level and go to its route without classifying.
Otherwise retain the exact owner
request as UTF-8 `REQUEST_FILE` under the intake run's `prompts/`. Verify the
approved `SPECS_SHA` and cited REQ/AC IDs before classifying:

```sh
"$PY" -m productforge.lanes classify --project "$PROJECT" \
  --spec-sha "$SPECS_SHA" --request-file "$REQUEST_FILE" \
  --specs-root "$PW" --req REQ-3 --ac AC-3-1
```

Repeat `--req` and `--ac` for the IDs the request touches. Without `--req` only the
titles of all requirements are sent, so no criterion can count as already covering it. Review the emitted `change_level`, `ask_user` and `reasons_ko`;
retain the exact payload written under `States/Operations/productforge/lanes/`.
On API failure stop; do not substitute a classification. Show the level and
Korean reasons, obtain and retain explicit owner confirmation even if
`ask_user` is false, then follow the confirmed level's route in `SPEC.md` §3.
Confirmation may share the scope proposal in `productforge-spec` §1. Use
`productforge-runtime` for TypeSafe key operations.

## 4. Park and resume

At the boundary required by `SPEC.md` §11, inspect workflow state via
`productforge-runtime` §4 and check `hc ls --json`. While work is running,
report the workflow and ask whether to wait or pursue an explicit owner stop.

To park, record the owner's exact words as a `보류` approval through
`productforge-interview`. After
`spec-git` step 2, publish the update if the project has a configured upstream
and an open draft PR. Send the notice below and report the commit, generated
`현재-상태.md` and observed delivery outcome. Another project needs no park: the
owner opens it with `blacksmith <project>`. To change target roots quit the old
session and launch from the new root (`blacksmith-profile`).

To resume in a fresh session, verify the boundary, read the resume point and
its source records, and derive the mode (§1). Once the owner confirms, write
a `다시 시작` approval via the same procedure and send the notice.
Re-derive mode, report the resume point and propose the next action.

Run the mode notice from `$R` with the committed approval number `APPROVAL`;
use `NODE=park`, `STATUS=parked` or `NODE=resume`, `STATUS=resumed`. Omit
`--link` if there is no PR URL. Follow `SPEC.md` §10 for notice policy.

```sh
"$PY" -m productforge.notify event --project "$PROJECT" --node "$NODE" \
  --status "$STATUS" --notice-id "$NODE:$PROJECT:$APPROVAL" \
  [--link "$PR_URL"] --summary "<short Korean summary>"
```

## 5. Wake option A and unavoidable-restart reconciliation

### Preflight and attach

For each top-level workflow, run this preflight in blacksmith's own shell
before dispatch; if Temporal is missing, stop and report it. If this project's
furnace is not live, start it as blacksmith's child with
`productforge-runtime` §3 before continuing:

```sh
TEMPORAL=$(command -v temporal)
test -n "$TEMPORAL"
```

The existing `productforge.work start` covers the Experience part of preflight;
see `productforge-runtime` §4. Do not run a separate sender preflight.

After start or when attaching to a known execution, set `WF_PANE` to the
`pane` value that `productforge.work start` or `productforge.work status`
prints. Do not compose the name yourself.

Inspect `hc ls --json` and `hc get "$WF_PANE" --json`; reuse a live child of
this terminal for the same run. If the name is occupied but identity or
parentage is uncertain, stop and reconcile. Otherwise launch:

```sh
hc run --bg --outlive-parent --name "$WF_PANE" --cwd "$R" -- \
  "$TEMPORAL" workflow result --address 127.0.0.1:7233 \
  --namespace productforge --workflow-id "$WF_ID" --run-id "$RUN_ID" --output json
```

For a Spec Cycle, `productforge.work start` also prints a command that waits for the
feature order. Launch it unchanged. The Spec Manager sets the order soon after the start. When
that child exits, remove it and show the owner the table of

```sh
"$PY" -m productforge.work progress "$WORK_ID" --revision "$REVISION"
```

Keep its rows, order, feature names and states. Shorten each `이번에 하는 일` to one plain Korean phrase
without rule or requirement numbers, and say in a sentence or two what runs first and why others wait.
Then end the turn. Run the same command whenever the owner asks how far the Work is. Further
Cycles of the Work announce their order on Discord. The order is the Manager's and the code's;
report it and do not change it.

Use the binding in `config/runtime-binding.json`. Never add `--no-notify` to
either child. Retain the workflow ID, run ID and pane name, report them, and end
the turn. Do not wait with `hc wait`, sleep, poll, or infer state from screen
text. A child's exit note starts the next turn; it supplies no authority or
proof of outcome (Director SOUL).

### Collect and verify

Run the preflight again if needed, observe the pane via `hc get --json`, and
describe the exact workflow and run. If still
running after the wait child exits, read its error for diagnosis, remove the
finished child and reattach to the same run. For an unsuccessful or unknown
execution, retain history and pending evidence, report the observation and
stop; do not start a substitute run. For a completed WorkRun, use the collector
in `productforge-spec` §5 or `productforge-build` §4. Use a retained result
rather than recollecting on a duplicate note, unless the owner is following the
[Experience capture recovery](../../../docs/experience-mailbox.md#observe-and-recover).
Verify the actual records, SHAs
and check evidence with the dispatch skill and reconcile
which follow-ups already happened before acting. Remove only the finished
wait pane you own (`hc rm "$WF_PANE"`) once results are retained. Re-derive
mode and follow the workflow-specific collect and outcome steps. For planned
BUILD, call `productforge.build_plan advance` as directed by `productforge-build`
after collection and after an owner-reported result merge and checkout sync.
A read-only status request, duplicate wake, or a restart that has not yet
reconciled the execution is not a new go-ahead. If a Cycle Work returned or failed
unfinished, report why (including any Manager errors) and obtain owner confirmation before a new
Work, even if the last committed Cycle says `continue`.

### Unavoidable restart

After an unavoidable restart (e.g. hardware fault), reconcile before dispatch.
Use the runtime inspection procedure, the available `hc` pane metadata, Specs
integration checkouts and retained inputs/results to identify the active
project and exact execution. A dead parent's panes cannot wake the new one.

1. For a still-running workflow, confirm old pane ownership and parentage with
   `hc get --json`. Remove an owned finished pane or kill and remove an owned
   orphan of the dead parent, attach a new wait pane as above, report and end
   the turn.
2. For a completed but unhandled workflow, use the collect procedure above,
   observe the records/PR and finish only the pending follow-ups.
3. With no active or unhandled run, derive mode from current records and PR
   state, read `현재-상태.md`, report mode and observed basis, then route. For
   a planned BUILD between Works, resume its pending §2 follow-up in
   `productforge-build` only from verified collection or merge evidence.
