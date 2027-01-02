---
name: productforge-spec
description: Draft and admit Outline or Cycle Work, start and collect its WorkRun, and publish the Specs PR.
---

# ProductForge Spec

Read `SPEC.md` §§3–7, `productforge-mode`, `productforge-runtime` and `spec-git`.
Use `R`, `PY`, `PROJECT` and `PW` from `productforge-mode` §1, and let
`P="$PW/$PROJECT"`. Work only from the live root when authorized to run SPEC.

## 1. Confirm the action and pin the project

Use `productforge-mode` §§1–3 to route to Outline, Cycle, or publication only
(§6 here). Reconcile any existing project Work and pending publication before
allocating a new ID. For a new proposal, inspect the exact `spec/`, latest cycle,
owner request and decision stories. Follow `SPEC.md` §3 for proposal and confirmation
and §5 for scope, including when full mode is authorized. For historical evidence
order recovery use the retained inputs named in `SPEC.md` §5, not today's map or 현재-상태.
For an eligible full-mode continuation confirm the Work, not a feature allocation; show the latest
review, open rework and budget. Draft `mode: "full"` without `features` or `scope`. Do not draft
or write a plan record; the Manager's checked allocation belongs to the Work. When the owner asks
for a full final read, add `"final_scope": "full"` to the Cycle constraints; explain that it is a
read request, not permission to edit more files.

Before asking for confirmation of a full Cycle on an existing specification, run
`"$PY" -m productforge.usage_policy forecast "$PROJECT" --specs-root "$PW"`,
with `--final-scope full` when a full final read was asked for. It estimates one round including its
final review. When a provider does not fit, say that the Work would pause until `pauses_until` and offer to start
after that reset; start at once only if the requester accepts the pause. Further rounds need more.
For any Work run `"$PY" -m productforge.usage_policy show` as well. Report each
provider's used percentage and reset time. If `spec_draft_full` in `config/role-bindings.json` is an `antigravity`
executor, add for a Cycle the likely Antigravity five-hour use: the number of
features to write times `antigravity_percent_per_draft`. This is an estimate for one segment; a later segment
adds more. If it exceeds the remaining room, say that the Work will wait for resets, and offer to start later.

Prepare the clean checkout using `spec-git` steps 0–1 and confirm availability
with `productforge-runtime`. If a stale lock cannot be reclaimed, follow `SPEC.md` §5 and reconcile the old run/panes and checkout with the owner before retrying; do not clear the lock manually.
Return an existing ready PR to draft before revision
(`spec-git` step 4). Commit applicable owner records via `productforge-interview`
and `spec-git` step 2, then pin the clean branch:

```sh
BASE_COMMIT=$(git -C "$PW" rev-parse "$PROJECT^{commit}")
```

Admission refuses a Cycle whose Outline differs from the approved one, and an Outline Work that could write
an approved Outline that no confirmed direction reopened; route both through `productforge-interview`. It also
stops when `spec/용어.md` is missing or invalid.
Re-read the approved hunks at that pin. If the approved spec changed, re-plan
and re-confirm. Check any prior passes required by the scope contract before dispatch.
For a slice, verify the S-D20 hold and the prior disposition (`spec-git`), then use
`scope_ref` in place of inline `scope`: `mode: "scoped"` for Outline, `mode: "full"` for
Cycle (see `SPEC.md` §5). Both use the slice's latest confirmed plan record; mode says which
Work it needs. Verify the resolved source, cap, authority and plan in
`admission show`. If evidence is missing, allow a bounded Outline investigation or return
to the owner; never send a whole checkout or widen the scope after admission.

## 2. Draft and admit

Save a content-only JSON draft as `DRAFT_FILE` in ProductForge State. Supply no
identity, local paths, assignments or graph data. For example, an initial Outline:

```json
{
  "objective": "Draft the agreed project outline.",
  "target_kind": "team",
  "target_name": "spec",
  "method_contract_ref": {"owner_operation_id": "productforge", "method_id": "spec_outline", "method_version": 1},
  "input_references": [{"kind": "specs", "ref": "Specs@<BASE_COMMIT>"}],
  "constraints": "{\"round\":1,\"mode\":\"full\"}"
}
```

Replace `<BASE_COMMIT>` with the exact 40-hex SHA. Encode `constraints` as a
compact JSON **string** following `SPEC.md` §5 for the selected method and scope.
Get the exact criterion IDs and continuation cap for this pinned draft from Admission:

```sh
"$PY" -m productforge.admission criteria --draft "$DRAFT_FILE" --project "$PROJECT"
```

Copy the returned fields into the draft. Omit `continuation_policy` if the helper
omits it. Admission supplies the canonical criterion descriptions and enforces the
limits in `SPEC.md` §5 again at admission.

Number Outline rounds from 1, above retained admitted rounds for that project
(reconcile unfinished work first). Use the next `C-<n>` number for Cycle. Omit
Outline `directions` and Cycle `outline_approval` to have Admission resolve them
at the pin; compare them to the confirmed records. Pass Cycle `adjustments`
explicitly from `modes`' `queued_adjustments` (Admission does not resolve them),
so feature writers and the integrated review pin the same waiting stories. Do not
apply part of a mixed work-item story without agreement on the whole story. For owner-confirmed Cycle
bounds, see `SPEC.md` §5. Do not add paths, alternative briefs or direct source pins to the draft.
If Admission refuses an exhausted budget, follow `SPEC.md` §5 and the `HALTED`
route in `productforge-mode`; do not change a running Work.

```sh
"$PY" -m productforge.admission admit --draft "$DRAFT_FILE" --project "$PROJECT"
```

Retain the returned Work ID, revision and digest. Use `admission show "$WORK_ID"
--revision "$REVISION"` to verify the pin, resolved method-input data and receipt
or reconcile an uncertain admission. Resolve a refusal before any start.

## 3. Start and attach wake pane

Check WorkRun registration with `productforge-runtime` §4 and run the wake
preflight in `productforge-mode` §5. Start the admitted revision:

```sh
"$PY" -m productforge.work start "$WORK_ID" --revision "$REVISION"
```

Use the printed identities and wake command via `productforge-mode` §5. For a
duplicate or uncertain start, use `productforge.work status "$WORK_ID" --revision
"$REVISION"` to reconcile that exact execution before any retry. Continuation
within the admitted Work does not require a new start or Director wake.

## 4. Hold new directions while work runs

Leave the integration checkout and feature worktrees untouched. Retain new owner
words, or an agent's with its prefix (`SPEC.md` §3), verbatim with UTC time alongside the admitted Work revision (e.g.
`prompts/held-directions.md`). Acknowledge them, then process them via
`productforge-interview` at the next safe boundary. Route a stop or project switch
through `productforge-mode` §4.

## 5. Collect, verify and update the draft PR

Follow `productforge-mode` §5 for wake and restart reconciliation. Use the collector:

```sh
"$PY" -m productforge.work collect "$WORK_ID" --revision "$REVISION"
```

Use the collector's `result_file` and assessment reference. A failed run, missing
or contradictory evidence, or unresolved effects stop publication and redispatch.
An `outcome_unknown` allocation or review effect (`*.compose`, `*.eval`) wrote nothing
to the specification, and a feature effect (`*.feature.<id>.n<k>`) writes only to its own task branch.
Either is settled for a redispatch once you observe that the Work is closed in Temporal, no provider
pane of that Work is live, and the checkout is clean at the last recorded merge or record commit.
For a feature effect also observe that its task worktree is clean, and stop the project's furnace so
that no old write can finish later; the next dispatch starts it again. A new Work for the same cycle
number starts that feature afresh and keeps unmerged commits on a `-kept-<commit>` branch. Report those observations
and the lost result, leave the old receipt as it is, and start a new Work only on the owner's
confirmation. An unknown shared repair, merge or record effect stays blocking.
Require the checkout clean on `$PROJECT` at the reported `integration_head`, with
the admitted base and returned commits in its history. Check the actual hunks
against the scope, including that verify-only files did not change:

```sh
FINAL_COMMIT=$(git -C "$PW" rev-parse "$PROJECT^{commit}")
"$PY" -m productforge.specs check "$P"
git -C "$PW" diff -U0 "$BASE_COMMIT".."$FINAL_COMMIT" -- "$PROJECT/spec"
```

For Outline, report `status`,
`commit`, `failures`, `summary`, `proposals` and any unapplied directions. For
Cycle, read every `C-<n>.md` bound to this run in cycle order, match the final one
to the collected result and approval, and report scopes, review/merge results,
partial adjustments, gate evidence and retained task branches. Where present, check the bootstrap
against an unchanged spec tree, the recorded allocations and deferrals against the Cycle results,
and reported reference pins against the verified producers. Report the final verdict separately,
including its scope and any item gaps. A pending inbox is not a question for the owner. On a
final-review stop (`final_review` or `error`, see `SPEC.md` §5), leave the PR draft and use the halt route in `productforge-mode`.
On a `usage_limited` stop, report which features finished and which did not, and the provider and reset time
from `usage_policy show`. Propose a new Cycle after that reset; the allowance is not charged.
On an `interrupted` stop, report the named features with their reasons and kept branches. Check that the
connection and the project's furnace work before you propose a new Cycle; the allowance is not charged.
A Work that ended without a Cycle record keeps its task branches. Do not move or delete them: a new Work with the
same Cycle number and Outline approval starts its writers from their text and reviews it anew (SPEC §5).
On a compose error report the final
errors from the Work and the last committed cycle; do not infer a record for the rejected segment.
For a slice Outline, use `productforge-interview` to settle the Outline approval from the committed
result. For a slice Cycle, compare the authored story digest, source and evidence manifest to the
admitted plan and exact digest; require real selected passes and supported preservation for
convergence. Run `spec-git` step 3's cumulative check with the original admission pin.
Do not publish a stale approval basis. Check that returned
questions have corresponding committed stories; do not duplicate them or repair
contradictory evidence by hand. After the owner answers an integration question, commit the answered story before pinning any new Work. Follow §1 for the unfiltered full continuation.

At the terminal Work boundary, process held directions, then publish each
completed Outline round or Cycle to the draft PR via `spec-git` step 3. For a
multi-cycle Work, include the recorded cycles in order in the draft update and
push their committed history together at the verified head; do not push while the
Work runs. A rejected, divergent or unreconciled publication stops follow-up;
report local-only work if publication is not configured. Re-derive mode before
following `SPEC.md` §§3 and 5. `continue` in an earlier cycle is not a request to
start another Work; reconcile an unfinished Work and follow the confirmation rule in `productforge-mode` §5.

## 6. Mark ready only on convergence

For `READY` at the pushed head, use `spec-git` step 4 and `SPEC.md` §§6–7. For an
approved withdrawal request, use step 4's separate abandonment review path; do not start
Cycle or BUILD against the restoration. Otherwise leave the PR draft. Re-derive mode,
report the observed head and PR URL, and end
the turn. After the owner merges, sync via `spec-git` step 5. Report checks,
unknowns and actual effects. Follow `SPEC.md` §10 and `spec-git` for notices.
