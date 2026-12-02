# SPEC_FLOW and BUILD_LOOP observations, 2026-12-01

Live observations by the orchestrating agent from the root checkout on host
`Kyusnotebook`. Specs work used a scratch clone of `Vaults/Specs` whose `main`
holds the throwaway project `smoke` merged locally as a stand-in approval
(Specs commit `4de3a029…`); the real Specs repository and SpecHub were not used.

## Lane classification with System 1

`python -m productforge.lanes classify` sent one TypeSafe System One request
per sample request (model `jev-1.14.0`, four Noul questions, payload logged
under `States/Operations/productforge/lanes/`). Observed answers and lanes:

| Request | Cited criteria | Answers (p) | Proposed lane |
|---|---|---|---|
| Fix a miscount that AC-1-1 already specifies | AC-1-1 | redesign 0.07, new requirement 0.08, behavior change 0.97, already specified 0.95 | 0 |
| Change the total line wording to capitals | AC-8-1 | 0.06, 0.08, 0.97, 0.04 | 1 |
| Add a `--lines` option (out of scope in REQ-5) | none | 0.32, 0.78, 0.97, 0.05 | 3, ask the user |
| Turn the tool into an HTTP analytics service | none | 0.62, 0.96, 0.95, 0.05 | 3, ask the user |

The first two match the intended lanes. In the third, the redesign answer fell
in the unsettled band (0.3–0.7), so the tool proposed the larger lane and asked
the user instead of guessing; thresholds were not tuned to these samples.

## Build segments on an external target

Target: a throwaway Git repository `wc-lite` (external target kind, integration
branch `pf/smoke`, task branches `wt/pf/smoke/<task>`), built from the scratch
smoke spec (37 acceptance criteria, 36 with a Verify command) on the live Host
Temporal with the `pf-worker` process.

Segment 1 (`pf-smoke-build-s1`, lane 3, two `pi-worker-high` tasks, T2
depending on T1): T2's branch started from a merge of T1's branch, so it built
on T1's work. The first execution failed at the per-task review: Claude's
folder trust check lists "No, exit" before "Yes, I trust this folder", and
Enter ended the pane on every attempt. After the fix the workflow was reset
with `temporal workflow reset` to the event before that review, so the
completed worker, integration and check activities were not repeated. It then
completed `remaining_work`: integration without conflicts, `make test` 3/3,
T1 review pass, T2 review fail, macro review fail (both found that diagnostics
render non-UTF-8 path bytes as `\udcHH` instead of the specified `\xHH`), and
36 of 37 criteria met. The unmet AC-5-4 runs two invocations in one shell line,
so only the last exit status was recorded and Jev answered 0.21; the program
itself behaved as specified. Nine notices were delivered and every start
notice was muted.

Fixes from these observations: the build panes now receive the cited
requirement sections from `Specs@<sha>` (they had only IDs and criteria, and a
reviewer looked for the spec elsewhere); the segment summary comes from the
macro or task review instead of the eval re-check; each command criterion gets
a second System 1 question on whether the evidence contains every named
observation, and insufficient evidence goes to the Sonnet re-check instead of
counting as unmet (a direct live re-evaluation gave AC-5-4 unsettled with
sufficiency 0.05 and AC-1-1 met at 0.98/0.97); level 2 spec rules require each
invocation's exit status to be observable.

Segment 2 (`pf-smoke-build-s2`, lane 0, one task citing the 14 criteria of
REQ-4 and REQ-5, no spec change) ran prepare, one worker, integration, checks,
one task review, evaluation and the eval re-check, with no macro review, and
completed `pass`: `make test` 2/2, 14 of 14 criteria met (AC-5-4 through the
Sonnet re-check), one low finding, in about 2.5 minutes.

## Spec levels, lanes and a Temporal restart

`SpecRoundWorkflow` `pf-notes-spec-l0-1` (new scratch project `notes`, level 0)
and `SpecChangeWorkflow` `pf-smoke-change-cr1` were running with provider panes
working when the Host Temporal service was stopped and started (about 13
seconds down). The Worker logged connection retries and both workflows
completed with no failed workflow task, failed activity or activity retry.

The level 0 round finished `ready` and committed `notes/levels/L0.md`; after a
fix for quoted values, `python -m productforge.modes notes` derived `STEER`
(level 0 ready without newer steering). No Dialogue steering was run because it
needs the user's own words.

The change records used in these runs carry `confirmed_by: user` although the
orchestrator stood in for the confirmation in the throwaway clone. CR-1 (lane
1, scoped to REQ-8 only) ended `needs_human` after the write: the spec writer
found that four other requirements assert the lowercase word and asked instead
of editing outside the scope. Writing its question as `questions/Q-1.md` made
the mode `INTERVIEW`. CR-2, the same request scoped to the seven requirements
that mention the total line, ran apply_change, commit, snapshot, change review
and the readiness gate and completed `ready_for_pr`; the returned digest equals
an independent `spec_digest`, and the record was set to `applied` with a filled
Delta.

## Not observed

A Dialogue steering conversation, a Manager-driven Specs PR on SpecHub, an
implementation PR, a real (non-scratch) project and blacksmith driving these
skills end to end.

## System 1 limited to the lane intake tool

Owner decision after these runs: System 1 must not carry gate responsibility
and is used only as a tool the Manager calls. The build evaluation now only
runs the command criteria and records the evidence; the Sonnet eval reviewer
judges every cited criterion from it (and may re-run a Verify command). Live
segment `pf-smoke-build-s3` (lane 0, one task citing the 14 criteria of REQ-4
and REQ-5) ran prepare, worker, integration, checks, task review, evidence
collection and the eval review, sent no System One request (no
`system_one_request` file in its evidence), and completed `pass` with 14 of 14
criteria met by the reviewer in about 2.5 minutes; the task review recorded one
medium and one low finding about closed or unflushed stderr. System 1 now
receives only lane intake data: the request, requirement titles and cited
criteria.
