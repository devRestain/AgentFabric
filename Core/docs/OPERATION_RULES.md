# Common Operation rules

Every Operation follows these rules. An Operation's own `AGENTS.md` references this file instead of copying it and keeps only what is specific to that Operation. The catalog (`contracts/catalog.json`) stays the normative source; this guide explains how to apply it.

## Every Operation (kernel)

- Own one coherent domain: its decisions, canonical and durable control State, evaluation, recovery and effects. Keep State under `States/Operations/<operation_id>/` as detachable owner storage; Runtime is rebuildable and host-specific resources are rebound through private owner configuration.
- Keep secrets, endpoints and physical paths in private owner configuration, never in public records. A reference grants no filesystem access.
- Keep one Operation-root `PROJECT_STATE.md` as the sole authored coordination ledger (`project_state_v1`, see [OPERATION_STATE.md](OPERATION_STATE.md)). Specifications define behavior, `AGENTS.md` gives instructions, README explains, durable runtime State stays a separate authority. Add no parallel PLAN/TASKS/STATUS ledgers.
- In format-2 `config/core-adoption.json`, declare `^MAJOR.MINOR` ranges only for profiles and roles the Operation implements now; planned adoption stays a `PROJECT_STATE.md` goal. `python3 Core/tools/seed.py check` verifies the ranges.
- Start with a direct human request and a bounded domain result. Keep absence as unknown, task completion distinct from evaluated acceptance, and claims bounded to observed evidence (static, runtime, deployment, device), marking unrun checks.
- Put checks at actual trust and effect boundaries, not at unrelated full-tree readiness gates. Preserve owner data, active pins and unresolved outcomes when retiring material.
- Use `Tmp/` freely for drafts and intermediate checks; never cite it from tracked files.
- Keep README files in Korean for people; keep AGENTS files and machine state in English.

## When adopting `interop`

- Accept a request only with an explicit sender grant for its purpose, recipient and scope and recipient-owned admission; descriptive foundation roles grant nothing. Keep expiry, correlation, one hop and payload digest checks, and commit the receipt before responding.
- Use the `envelope` binding for full records or the `compact-http` binding for signed loopback HTTP; both follow `interop_policy`.

## When adopting `experience`

- A producer commits an `ExperienceSourceEvent` with an exact `ExperienceSourceReference` before extracting a bounded candidate (no raw logs or free text) and keeps an outbox with retry and unknown-outcome handling.
- The receiver commits the candidate and receipt before acknowledging; delivery is not learning or adoption. Review and promotion belong to the Experience authority, the planned Operation LemnosIsland (`lemnosisland`); each consumer owns its own adoption.

## When adopting `work`

- For `work` 2.0, follow [EXECUTION_MODEL.md](EXECUTION_MODEL.md) and `execution_policy`: put every Work through Operation-owned Admission. Accept natural language only through the Director; deterministic adapters may fix a structured task without interpreting its free text. Changes to objectives, criteria, permissions, or budgets require recorded human owner authorization.
- The Manager composes registered `GraphSpec` data unless the Operation fixes the Team method; the Operation supplies Officer graphs and validates every graph before admission, including the fan-out and join rules in the execution guide. Enforce hard limits before admission and each invocation. Record checks that change or delay selection and cite them in the new assignment, run checkpoint, or run observation; a limit-reroute assignment requires evidence. Immutable Graph segments, independent evaluation, safe control and unknown-effect reconciliation stay with the owner. Native Workflows, Workers and executor bindings live in the Operation; host Temporal is used through limited trusted bindings.

## When adopting `exops`

- `gateway`: the owner selects ingress, exposure, audience and authentication with safe local defaults and no silent public bind; Host/Origin/JSON/CSRF protections match the mode; authentication never replaces current target authorization. See [EXOPS_GATEWAY.md](EXOPS_GATEWAY.md).
- `health`: report health and status with observation time, showing stale or unavailable observation separately from received, applied and unknown outcomes.
- `notify`: outbound notices use the Host transport; the Operation owns destination and content policy, durable intent and outcomes. A send receipt is delivery, not a human decision; notices link to admitted control paths and never carry decision authority.
