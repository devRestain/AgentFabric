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
