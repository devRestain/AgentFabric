# AgentFabric Static Core Seed

## Definition and directory ownership

- Treat this directory as the static contract directory of the AgentFabric monorepo: the portable AgentFabric environment and Operation Capsule contract layer.
- Use `contracts/` for normative definitions, `schemas/` for derived validation, `ontology/` for the generated common meaning view, `docs/` for adoption guidance, `templates/` for Operation document starters, and `release/` for artifact identity.
- Read each child directory's `AGENTS.md` when using or changing its material.
- Use Core as static reference material; do not require a Core daemon, Python package, Docker environment, or external account.

## Use the seed

- Read the applicable catalog sections and directory guides for authoring; reserve README files for Korean human orientation.
- Apply the catalog and generated schemas when writing an Operation; keep its implementation outside this directory.
- Apply `execution_policy` for Work admission, bounded Manager delegation, independent evaluation, immutable segments, safe control, and selected Temporal ownership.
- Keep native Workflows, Workers, LangGraph bindings, host clients, Web backends, and Discord transports outside Core.
- Take the directory layout from the monorepo checkout (see the host layout guide); use optional `bootstrap-host.sh` only for explicitly selected pinned host dependencies.
- Let Operations maintained outside this monorepo participate through the same contracts.
- Preserve owner data and resolve existing setup conflicts before mutation.
- Prefer the smallest usable owner workflow and put checks at actual trust and effect boundaries, not unrelated global readiness gates.
- Use `docs/OPERATION_STATE.md` and the catalog's `project_state_v1` for one Operation-root authored coordination ledger; evidence is supporting observation, generated status is read-only, and neither replaces durable runtime State.
- Keep specs as behavior, AGENTS as instructions, and README/wiki as explanation; require no parallel PLAN/TASKS/STATUS/DECISIONS/VERIFICATION/HISTORY ledgers or child state files.
- Check coordination semantics at admission, completion and handoff without adding a per-edit parsing/freshness mandate; applicable root validator instructions still apply, and historical references/unresolved effects remain preserved.
- Keep each Operation's content and presentation in the monorepo `Sites/` HTML directory: `/` is the global hub, `/<operation_id>/` its landing, and `/<operation_id>/wiki/` its mandatory beginner-friendly technical wiki; advertise usage/status/console only when implemented.
- Author canonical wiki/presentation source inside `Sites/<operation_id>/_source`; the Operation retains logical content ownership and domain source/specifications.
- Change Sites content under the root AGENTS.md Git workflow; do not automate remote setup, push, or merge.
- Build from bounded source/specification references or owner exports; selected-Operation builds must not rewrite other sites or the global hub.
- Keep purpose, source map, inputs/processing/outputs, actual-versus-planned behavior, source/specification references, and accessible visuals current in the wiki.
- Route Sites exports and controls through owner ExOps; presentation owns neither canonical State nor domain effects.
- Let each owner select ExOps ingress, exposure, and authentication with safe local defaults and no silent public bind; apply automatic Host/Origin/JSON/CSRF checks appropriate to the selected mode, never substituting authentication for authorization.
- Permit any authenticated Operation to initiate with explicit sender `INTEROP_REQUEST` scope and recipient authorization; preserve purpose, scope, expiry, correlation, exact pins, and the one-hop bound.
- Keep optional reusable ExOps/wiki implementation in the monorepo `OperationKit/` directory, not Core; reading Core requires no package installation.
- Bind one distinct outbound Discord bot per Operation; attention links enter existing admitted Web/native control and never apply a decision.

## Maintain the seed

- Keep reference code, fixtures, verification, generators, and archive history outside the shareable seed; maintain verifiers and generators in the monorepo's tracked `Validation/`.
- For a release, bump the version pins, freeze with `python3 Validation/core_release.py --write` from the repository root, and verify with `python3 Validation/core_release.py`.
- No schema, ontology, or ownership-index generator is currently maintained; add one under `Validation/` before changing catalog types or the semantic bundle.
- Keep inherited instructions here and put directory-specific instructions in the responsible child file.
- Add a child instruction file when adding a new Core directory; state its purpose, child meanings, and usage without copying parent rules.

## Apply ownership

- Keep mutable Operation State, host Runtime, shared service execution, and independent Vault knowledge with their declared owners.
- Keep optional pinned bootstrap recipes separate from contract adoption; installation does not adopt an Operation or start a service.
- Use `Tmp/` freely for unrelated drafts, experiments, and intermediate checks without per-folder documentation gates; its contents are never tracked.
- Keep current guidance concise and owner-scoped; retire superseded executable instructions and duplicate implementation inventory while preserving required active/unresolved pins and historical evidence.
