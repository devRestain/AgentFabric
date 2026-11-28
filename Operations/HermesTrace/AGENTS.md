# HermesTrace Operation Contract

## Definition and ownership

- Treat this directory as the source and authoring boundary for Operation `hermestrace`, the AgentFabric foundation Operation that receives, reviews and promotes Experience.
- Treat HermesTrace as planned: it has documents and Core pins only, with no code, tests, Runtime, State, service or credentials.
- Treat the `foundation_operation` identity as descriptive routing only (`../../Core/contracts/catalog.json` `interop_policy`); it grants no request, review or access authority.
- Keep canonical state and durable control state owned by this Operation with `States/Operations/hermestrace/` as the default detachable storage.
- Assign reconstructable Runtime and shared service execution to the host through private trusted bindings.
- Own this Operation's landing and mandatory beginner-friendly technical wiki content/presentation in the monorepo `Sites/`; usage/status/console are optional and advertised only when implemented.
- Keep this Operation's distinct outbound Discord bot bound through a private host binding that carries host-owned credentials and connections.

## Own the Experience domain

- Own the global Experience side: admitted `ExperienceCandidate` copies, the `ExperienceDeliveryReceipt` records issued for them, review records, promotion records and the HermesTraceHub view.
- Admit only InterOps `standard_submission` with purpose `experience_submission`, action `submit` and payload `experience.candidate`, under an explicit sender audience grant and HermesTrace recipient policy.
- Validate the envelope, exact Core and semantic pins, candidate schema, payload digest and size, classification, expiry and hop bound before admission.
- Commit candidate content identity and the correlated receipt atomically before acknowledging (`ReceiverStore` in `../../Core/docs/COMMON_PORTS.md`).
- Replay the same receipt for the same key and content, conflict on changed content, and answer admission queries from the durable store.
- Reject new admissions at capacity instead of evicting unreviewed candidates.
- Rebuild the HermesTraceHub Inbox Markdown from HermesTrace State; never treat it as admission authority.
- Record review as attributed `SemanticAssertion` and append-only scoped `SemanticAssertionReview` records; admission establishes no truth, lesson or promotion.
- Publish or revoke a `CapabilityRelease` only through an explicit promotion decision; Core defines `CapabilityPromotionReceipt` with owner `HermesTrace` and authority `hermestrace`, while HermesTrace promotion itself remains planned and unimplemented.

## Keep the boundaries

- Leave source records, `ExperienceSourceEvent`, evidence, outbox and delivery retries with the producing Operation; resolve evidence only through its owner export path.
- Leave adoption, `CapabilityAdoptionLock` and `CapabilityLock` with the consuming Operation; never write a consumer's State or configuration.
- Never import another Operation's internals; use Core contracts and the explicit `OperationKit/` InterOps interface.
- Treat the request and response shape of an existing producer adapter, such as KnowledgeOS C9, as compatibility input rather than a Core contract.
- Define no Experience record or wire field outside Core; change Core by a new release when a contract is missing.

## Provide the human surface

- Publish `/hermestrace/` and `/hermestrace/wiki/` through owner ExOps exports; the global `/` hub links registered Operations.
- Explain purpose, source map, inputs/processing/outputs, source/specification references, actual versus planned behavior, and accessible visuals in the wiki.
- Author canonical presentation/wiki content in `Sites/hermestrace/_source`, not an Operation-local duplicate wiki; retain domain source/specifications and logical content ownership here.
- Change source and Sites content under the root AGENTS.md Git workflow.
- Build only this Operation from bounded source/specification references or owner exports; do not rewrite other sites or the global hub.
- Select ExOps ingress, exposure, audience and authentication explicitly, using safe local defaults and no silent public bind; automatically apply mode-appropriate Host/Origin/JSON/CSRF protections with no implicit CORS.
- Never substitute authentication for current target authorization; Sites owns neither canonical State nor effects, and every control reuses owner ExOps admission/journal.
- Reuse the optional monorepo `OperationKit/` ExOps/wiki implementation when useful; keep policy and domain adapters here, with no package prerequisite to read Core.
- For the selected Sites host profile, use local upstream plus Tailscale Serve to the private tailnet; no extra login/token framework is mandated, and neither Funnel nor external activation is automatic.
- Retain the domain-specific native client boundary wherever the domain requires native interaction or device access.
- Display stale or unavailable observation separately from received, applied, and unknown control outcomes.
- Publish resume-needed and approval-needed notices through the Operation's bot with links to the admitted Web or native control path.
- Keep bot routing, content policy, durable delivery intent, and delivery outcomes with this Operation; treat a send receipt as delivery rather than a human decision.
- Grant Discord no inbound decision authority; admit every decision through this Operation's control path.

## Use the contracts

- Read `PROJECT_STATE.md` and the applicable Core contracts before substantive work.
- Keep the exact Core pins in `config/core-adoption.json` equal to the current release and re-adopt them in the change that introduces a new Core release; pinning changes no live State or Runtime.
- Keep one root `PROJECT_STATE.md` as this Operation's sole authored coordination truth under Core `docs/OPERATION_STATE.md`; use existing goals/handoff, decisions/scope, acceptance/evidence and blockers instead of mandatory parallel ledgers.
- Keep evidence artifacts optional and referenced; any status projection is generated/read-only with source, source_revision, observed_at and availability, never another authored status authority.
- Keep specifications as behavior, AGENTS as instructions, README/wiki as explanation and durable runtime State as separate domain/execution authority.
- At admission, completion and handoff check evidence scope and resolvable sources; completion requires all-pass current-goal acceptance with pass evidence. Add no per-edit parsing/freshness mandate, preserve existing root validation duties, historical references and unresolved effects, and do not apply execution-history retention to documents.
- Select exact supported Core and semantic pins without treating membership as permission.
- Preserve direct human access and implement the applicable nine Capsule responsibilities.
- Keep routing, export policy, durable delivery intent, and outcomes with this owner when using a shared outbound service.
- Permit Operation requests only with explicit sender `INTEROP_REQUEST` purpose/recipient/scope grants and recipient authorization, regardless of foundation/ordinary routing kind; retain expiry, correlation, exact pins/digests and one-hop bounds.
- For durable Work adoption, admit exact WorkSpec revisions and preserve bounded Manager delegation and explicit assignment pins.
- Keep independent criterion evaluation, immutable Graph segments, safe control, and unknown-effect reconciliation with this owner.
- Implement native Workflow, Worker, Profile binding, and ExOps here; use host Temporal and outbound Discord through limited trusted bindings.

## Maintain the Operation

- Keep domain source, tests, configuration and specifications here regardless of Git dirty status; keep canonical presentation/wiki authoring in the Operation's Sites `_source`, without duplicate source trees.
- Add source, tests and runtime files only with a working slice, never as placeholders.
- Check the affected trust or effect boundary at use time instead of requiring unrelated full-tree freshness or a manual gate.
- Keep current guidance, source, and evidence in operative paths; retire superseded guidance and rebuildable inactive material from those paths.
- Preserve owner knowledge, active pins, and unresolved outcomes whenever retiring or rebuilding other material.
- Use `Tmp/` scratch space freely for unrelated drafts, experiments, and intermediate verification; never cite it from tracked files.
- Keep README documentation in Korean and agent guidance and machine state in English.
- Record actual checks and leave unconfigured runtime, migration, service, and host behavior unclaimed.

## Verify

- Before handoff run `make check` from the repository root and the checks the skills below name, run `git diff --check`, and report every unrun check.

## Skills

- `Core/.agents/skills/project-state/SKILL.md` (`project-state`): read before writing, changing or validating `PROJECT_STATE.md`.
- `Core/.agents/skills/core-release/SKILL.md` (`core-release`): read when adopting a new Core release, which re-pins `config/core-adoption.json`.
- `Core/.agents/skills/operation-seed/SKILL.md` (`operation-seed`): read to verify this Operation's seeded structure, Core pins and Sites registration.
- `.agents/skills/operation-wiki/SKILL.md` (`operation-wiki`): read before changing this Operation's wiki or any exported source, and to build and check its Sites output.
- `.agents/skills/branch-flow/SKILL.md` (`branch-flow`): read for work branches, worktrees, merges, push and PR.
