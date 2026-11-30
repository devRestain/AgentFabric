---
name: productforge-mode
description: Derive ProductForge INTERVIEW, STEER, SPEC, PENDING and APPROVED state from Specs and PR observations, confirm change lanes with System 1, and route explicitly requested implementation to BUILD.
---

# ProductForge Mode

Read ProductForge `AGENTS.md`, `SPEC.md` sections 2–3, 6 and 9–11,
`hermes/blacksmith/SOUL.md` and the separate `Vaults/Specs/AGENTS.md`.
Load `spec-git` to locate the project integration checkout (`PW`) and active
worktrees. Run one project at a time. The Manager reports state and routes;
all spec-content conversation goes to the `productforge-interview` Dialogue
pane, including requests needing clarification. Never keep mode only in chat.

## 1. Observe, then derive

Resolve the canonical AgentFabric root (`R`) without a root override. Inspect
integrated local `<project>/questions/`, `spec/`, `decisions/`, `STATUS.md`,
`levels/`, `steering/` and `changes/`; include local work not on Specs main.
Level records are workflow-owned lifecycle input; STATUS remains a derived
summary, never proof of approval/readiness.
Through `spec-git`, verify the configured remote is `devRestain/SpecHub` and
observe the current submission:

```sh
gh pr list --repo devRestain/SpecHub --base main --head "$PROJECT" \
  --state all --json number,url,state,headRefName,headRefOid,reviewDecision,mergeCommit
gh pr view --repo devRestain/SpecHub <number> \
  --json state,url,headRefOid,reviewDecision,reviews,mergeCommit
gh api "repos/devRestain/SpecHub/pulls/<number>/reviews"
```

Verify the owner's human identity and exact reviewed `commit_id`, honoring
dismissals and later changes-requested reviews. `IridiumScape`, bots, closure,
merge state alone and stale approval do not establish human approval. Inspect
any applicable implementation PR in its actual repository too. Unavailable
GitHub data, malformed records, inconsistent answer/ADR provenance or multiple
active project PRs are unknown; stop dependent effects instead of guessing.

Write the observed current spec submission as JSON to a retained `PR_JSON`
file under `States/Operations/productforge/runs/<workflow_id>/prompts/`:
`{"state":"none|open|merged","approved":false}`. Choose one actual state;
`approved` is the verified exact-revision human approval boolean. A closed
unmerged PR is not approval; reconcile its closure before another submission.
After explicitly admitting a new spec-change cycle, retain the previous
approved pin as history and supply that cycle's current submission (`none`
until submitted), rather than letting an older merged PR mask new spec work.

```sh
PY="$R/Runtimes/productforge/.venv/bin/python"
"$PY" -m productforge.modes "$PROJECT" --specs-root "$PW" --pr-json "$PR_JSON"
```

`PW` is the Specs checkout root containing `<project>/`, not the project
subdirectory. The helper returns `mode`, `level`, `next_action`, `reasons`:

1. Unanswered blocking question → INTERVIEW.
2. Open unapproved spec PR → PENDING; merged → APPROVED.
3. The highest `levels/L<n>.md` is ready at level 0 or 1 and no steering
   record for that level has a newer UTC `date` → STEER.
4. Otherwise SPEC: no level record starts level 0 / `spec_round`; last steering
   `advance` selects the next level, `repeat` the same level, and `finish`
   selects `macro_review_and_pr`. Level 2 ready also selects that final action.

Do not reimplement these rules in prose heuristics or rewrite records to select
a mode. Stop on a missing module or CLI/parse error. Before action report one
short Korean line with the helper's mode, level/next action and observed basis
(Q ID, level/steering path or PR URL/SHA). APPROVED reports approval state;
it never launches BUILD by itself. An open approved-but-unmerged spec PR or
pending implementation PR still waits for its owner merge: report this
operational hold without overriding the helper or dispatching duplicate work.

## 2. Confirm a lane for requests on approved specs

Before running any work on an approved project, retain the user's exact
request in an absolute UTF-8 `REQUEST_FILE` under this intake run's `prompts/`.
Verify the full approved `SPECS_SHA`, cited REQ/AC IDs and approval provenance.
Use the runtime Python above:

```sh
"$PY" -m productforge.lanes classify --project "$PROJECT" \
  --spec-sha "$SPECS_SHA" --request-file "$REQUEST_FILE" \
  --specs-root "$PW" --req REQ-3 --ac AC-3-1
```

Repeat `--req` / `--ac` for supplied references; omit `--req` to use all
requirements and cite only relevant ACs. System 1 answers typed questions;
code chooses the proposal. Preserve its `lane`, `ask_user`, `answers` and
`reasons_ko`; the CLI logs the exact payload under
`States/Operations/productforge/lanes/`. API failure exits 1: no guessed lane,
manual classification or dispatch. Observe runtime/key availability through
`productforge-runtime`; keep credentials out of prompts and logs.

Show the proposed lane and returned Korean reasons, then take one explicit
user line confirming or correcting the lane (for example `lane 1로 진행`).
Always wait for confirmation, including when `ask_user` is false; unsettled
answers already propose the larger candidate and require user resolution.
The Manager discusses routing only; the Dialogue pane handles content choices.
Preserve the actual confirmation and proposal in the intake run record.

For confirmed lanes 1–2 allocate a fresh positive project-local CR number
against current/history IDs, retain its mapping for retry deduplication, and
write only `<project>/changes/CR-<n>.md` in the project checkout:

```markdown
---
lane: 1
status: open
requirements: REQ-3, REQ-7
confirmed_by: user
---
## Request
<user's exact request>

## Lane
<System 1 answers, proposed lane/reasons and the user's actual confirmation>

## Delta
```

Use the confirmed lane and actual related REQ IDs. Keep front matter flat,
with one-line scalar values; the spec writer fills Delta and marks applied.
Commit only this CR through `spec-git`'s explicit-file convention; do not push
an unreviewed spec revision or change STATUS/spec text. Then route:

| Confirmed lane | Skill/action |
|---|---|
| 0 | `productforge-build`: requested BUILD at the approved pin, usually one task citing existing ACs, checks/review/evaluation; no spec work. |
| 1 | `productforge-spec`: one `SpecChangeWorkflow` for this CR. |
| 2 | `productforge-spec`: levels 1–2 restricted to affected requirements, then focused macro review. |
| 3 | `productforge-interview` (intake path), then `productforge-spec`: mature the re-scope brief in the Dialogue pane first, then explicitly admit a new level-0 whole-project cycle with steering; preserve prior approval/records. |

For a new idea (no Specs project yet), pick/validate the project ID with the
user and route to `productforge-interview`'s intake path to write
`States/Operations/productforge/briefs/<project>.md` before
`productforge-spec` starts level 0 (or, only on explicit user request for a
tiny project, the one-pass level 2 round). Lane confirmation is neither spec
approval nor permission to merge. Changed specs need fresh human approval
before BUILD at a new pin.

## 3. Route at a safe boundary

Use `productforge-runtime` to reconcile running workflows/retained inputs.
Let active atomic graphs reach their boundary before INTERVIEW or STEER;
admit no conflicting next work. New-idea/lane-3 intake, INTERVIEW and STEER
load `productforge-interview`; SPEC loads `productforge-spec` (with `spec-git`
once a Specs project exists).
STEER runs only the Dialogue conversation. APPROVED waits unless the user
requests implementation or a classified change. BUILD additionally requires
the user's implementation request, verified human approval and an exact
40-hex `Specs@<sha>` on Specs main, synced through `spec-git`; then load
`productforge-build` and the target's Git procedure. A BUILD spec defect pauses
affected work, records blocking questions and routes through Dialogue/SPEC.
Missing skills, modules or registered workflows stop dispatch; never emulate
loops or provider nodes.

PENDING and merge holds wait indefinitely without model calls, PR watchers
or periodic workflow launches. Re-observe on user/resume events. Reconcile
panes and unknown effects before changing projects. Mode notices use the
Operation-owned outbox/templates in SPEC section 10; if no Manager-callable
notice path exists, report that omission. A delivery receipt is no decision.
