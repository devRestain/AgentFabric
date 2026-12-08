# ProductForge Operation Contract

## Definition and ownership

- Treat this directory as the source and authoring boundary for Operation `productforge`, the planning-to-implementation agent workflow for AgentFabric Operations and external programs.
- Treat ProductForge as implemented in source for `SPEC.md` revision 2: the Outline, Cycle, feature-loop and BUILD runtimes (`src/productforge/`, `tests/`, `pyproject.toml`, `uv.lock`, `Makefile`, `config/executors.json`, `config/notice-templates.ko.json`), the readiness gate, mode derivation, generated STATUS, feature-thread notices, the System 1 change-level tool, the Manager skills and the `blacksmith` profile source (`hermes/blacksmith/`) exist; see `PROJECT_STATE.md` for the scope and revision of observed checks. Never cite an earlier run as evidence for changed behavior. Build the venv only at `Runtimes/productforge/.venv` (`make sync`) and run `make test` before handoff; keep run records, plans, notice routes and the outbox in `States/Operations/productforge/`. Run live workflows only from the primary checkout, where State and the TypeSafe key resolve.
- Treat `SPEC.md` as the behavior contract; define the domain input, output, evaluation, recovery, and effects there before claiming adoption.
- Own the `Vaults/Specs` specifications repository, its layout and its `spec-git` procedure; own run records and the notice outbox under `States/Operations/productforge/`; never own a target's source, State or release decision.
- Keep canonical state and durable control state owned by this Operation with `States/Operations/productforge/` as the default detachable storage.
- Assign reconstructable Runtime and shared service execution to the host through private trusted bindings.
- Own this Operation's landing and mandatory beginner-friendly technical wiki content/presentation in the monorepo `Sites/`; usage/status/console are optional and advertised only when implemented.
- Keep this Operation's distinct outbound Discord bot bound through a private host binding that carries host-owned credentials and connections.

## Run the workflow

- Keep one Manager, the Hermes profile `blacksmith`, per machine. It is the owner's adapter and router: it holds every owner conversation itself, classifies every input, plans runs from latest recorded findings, owner request and exact spec state (tiny proposal once, no repeat if the owner already explicitly approved that exact execution; carries System 1 level approval jointly on approved specs; reports excluded unrelated findings without a parallel ledger), commits owner records before pinning `base_commit` and verifying no intervening spec change, starts registered workflows, independently verifies scope with Git, and reports observed results.
- Let `blacksmith` write only records of the owner's words (`brief.md`, `directions/D-<n>.md`, answers in `questions/Q-<n>.md`, `decisions/ADR-<n>.md`), the question files for questions a build returns, and dispatch plans as data; it never writes spec text, product code or approvals and never runs a loop.
- Derive the mode read-only from `Vaults/Specs` records, project branch and spec PR state in the `SPEC.md` §3 priority order (PARKED, INTERVIEW, PENDING, APPROVED, OUTLINE_REVIEW, READY, HALTED, CYCLE, INTAKE); never keep it only in a conversation. BUILD is never derived from records: it needs the owner's explicit request, or an already active plan or run, at an approved `Specs@<sha>`.
- Mature a spec through optional intake, `SpecOutlineWorkflow`, unlimited human outline review, and `SpecCycleWorkflow` (`SpecFeatureWorkflow` children). The first outline and first Detail of a new/undetailed project, structural additions/full structure changes, a layered layout migration with its full verification cycle, and an owner-confirmed layer-separation `adjust` (unscoped cycle with the named `features`) may use full mode with explicit owner authorization and clear notice (keeping legacy/full `continue`). Otherwise use `scope` (`{mode:"focused"|"micro", base_commit:40hex, edits:[{path:"spec/...md", start:1-based, end:inclusive, issue:text}], verify:{fid:reason}}`, leaving `features: []`, limited to existing files and inclusive ranges; Outline requires at least one edit; `focused` verify-only is valid for cycles; `micro` targets one feature with `verify` containing that same feature and skips Outline and `find_fix`). Scoped runs are bounded within one run (no auto-continuation), run no feature loops for out-of-scope features, carry only intended findings/requirements, reuse unchanged verified evidence, call one integrated model review only when review-ready scope-eligible (else stay draft and stop), never widen or silently fall back, and cap `max_parallel` at 4 for both new spec and BUILD (lower for single). Implement approved specs through `BuildSegmentWorkflow` (graph `build_segment`).
- Classify a request on an approved spec as no spec change, detail-level or outline-level (`SPEC.md` §3) and have the owner confirm it; every spec change needs fresh human approval.
- Keep loops, retries, budgets, child workflows and waits in Temporal Workflows, with graphs registered through `temporalio-langgraph` and the in-memory checkpointer only; the Manager selects registered workflows and writes their inputs as data and never generates executable graph code.
- Leave shared documents—the feature map (`spec/map.md` in layered, else `spec/index.md`), REQ bands, `spec/choices.md` (in layered), shared contracts (`spec/contracts/**` in layered, `spec/contracts.md` in split, or the legacy section of `spec/index.md`), `spec/background/**`, and `spec/ontology.md`—to Outline. New specs use the `layered` layout (`spec/features/<fid>/`); preserve existing `legacy`/`split` layouts unless an owner-confirmed `outline_revise` explicitly directs layered migration (full-mode `SpecOutlineWorkflow` with `layout_migration: "layered"` and explicit owner authorization, followed by a full verification cycle). Run per-feature providers in working folders with only their allowed inputs and prompt rules against reading or editing outside; this scopes context, not OS access. Detail and GPT edit only their own feature (`spec/features/<fid>/` in layered, including `details/<name>.md`, or `spec/features/<fid>.md` in legacy/split), and Sonnet writes only its result. Merge only exact verified SHAs.
- Generate `<project>/STATUS.md` only with `productforge.status`, after every workflow and owner record; never hand-write it or treat it as authority.
- Write `spec/` documents, `brief.md` and `STATUS.md` in plain Korean, keeping technical terms, proper nouns and the exact gate markers (`SPEC.md` §2).
- Run projects strictly one at a time, with no background work for another project. Park or switch only at an intended boundary with no running workflow: record `park`, regenerate STATUS and continue in a fresh session; `resume` records the direction and restarts from the STATUS resume point. Keep all resume context in Specs records and ProductForge State, never only in a conversation or Temporal history.
- Keep provider roles and skill bindings only in `config/executors.json` (`SPEC.md` §2): each role has its executors (`<harness>:<model>:<effort>`), the skills it uses (`worker-skills/`) and the skills it must not use, injected as one role brief with harness skill discovery off; change an assignment only on the owner's decision, by editing that file. System 1 (TypeSafe System One, registry entry `system1` in `config/executors.json`) is only a tool the Manager calls (change-level intake on an approved spec, `productforge.lanes`): it answers typed questions, code turns them into a proposal the user confirms, and it is never a graph node, never decides a gate and never receives target program output.
- Keep the TypeSafe key only in `States/Operations/productforge/typesafe.json` (0600), written by `python -m productforge.system_one set-key`; never in env files, tracked files, logs or reports. `.agents/skills/typesafe-ai/` is the vendored official TypeSafe skill (typesafe-ai/skills v0.6.2); update it only by replacing the whole directory.
- Keep Discord notice wording in `config/notice-templates.ko.json`; code passes values, never display text.
- Send project, cycle and build notices to the main channel and feature-loop notices only to the thread per (project, cycle, feature) mapped in `States/Operations/productforge/notify-threads.json`. Reuse it within that cycle, never across cycles or by falling back to the main channel. Send Manager PR, park and resume notices with `python -m productforge.notify event`.
- Let workflow Activities run every provider as a fresh interactive hc pane with a deterministic name, launched with `--no-notify --outlive-parent`; accept only validated result files and reconcile before any relaunch.
- Wake `blacksmith` through hc child exit notes. Resolve `TEMPORAL=$(command -v temporal)` in its own shell and stop and report if empty. For every workflow it starts, pass `"$TEMPORAL" workflow result` to `hc run` for the child pane with `--outlive-parent` and without `--no-notify`, then report and end the turn without a Manager-side wait or poll loop. Use the note only as a child report and verify the Temporal result and records before acting. After an unavoidable restart, reconcile the active project before dispatching.
- Run `blacksmith` with `display.busy_input_mode: steer`; send slash commands with `hc keys`.
- Open a draft spec PR at the first Outline, push it after every outline round and cycle, and mark it ready only on convergence through the `SPEC.md` §6 readiness gate. Outline approval is a direction record, not a GitHub approval; never approve, merge, or write an approval as the machine account.
- Never start the retired revision 1 spec workflows (`SpecRoundWorkflow`, `SpecMacroReviewWorkflow`, `SpecChangeWorkflow`) or a Dialogue pane; keep existing `levels/`, `steering/` and `changes/` records as history and add none.
- Change mode rules, gates, approval rules, graph shapes and the Manager's no-code and no-spec-text boundary only on the user's decision; let the Manager improve repository-tracked skills only through PRs.

## Provide the human surface

- Publish `/productforge/` and `/productforge/wiki/` through owner ExOps exports; the global `/` hub links registered Operations.
- Explain purpose, source map, inputs/processing/outputs, source/specification references, actual versus planned behavior, and accessible visuals in the wiki.
- Author canonical presentation/wiki content in `Sites/productforge/_source`, not an Operation-local duplicate wiki; retain domain source/specifications and logical content ownership here.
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
- `.agents/skills/branch-flow/SKILL.md` (`branch-flow`): read for work branches, worktrees, merges, push and PR in this repository; ProductForge develops on the `dev/productforge` stream.
- Read `hc --skill` (the installed herdr-core manual) before driving panes.
- `Operations/ProductForge/.agents/skills/productforge-mode/SKILL.md` (`productforge-mode`): read for every Manager request: mode derivation, input routing, approved-spec change levels, park and resume, and wake or restart reconciliation.
- `Operations/ProductForge/.agents/skills/productforge-interview/SKILL.md` (`productforge-interview`): read for `blacksmith`'s own owner conversations and their records: intake brief, outline review and directions, adjustments, and blocking-question interviews.
- `Operations/ProductForge/.agents/skills/productforge-spec/SKILL.md` (`productforge-spec`): read to prepare, start and collect Outline and Cycle workflows, continue or stop cycles, and publish the draft spec PR or mark it ready.
- `Operations/ProductForge/.agents/skills/productforge-build/SKILL.md` (`productforge-build`): read for BUILD from an approved `Specs@<sha>`: dispatch plan, build workflow, evidence and implementation PR routing.
- `Operations/ProductForge/.agents/skills/productforge-runtime/SKILL.md` (`productforge-runtime`): read to check or operate Host Temporal access, the Worker, executor files, registered workflows and the TypeSafe key.
- `Operations/ProductForge/.agents/skills/spec-git/SKILL.md` (`spec-git`): read for any Git work in `Vaults/Specs`; it replaces `branch-flow` there.
- `Operations/ProductForge/.agents/skills/blacksmith-profile/SKILL.md` (`blacksmith-profile`): read before installing, updating or verifying the live `blacksmith` profile or launcher; keep `hermes/blacksmith/` as the tracked source.
