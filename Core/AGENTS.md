# AgentFabric Static Core Seed

## Definition and directory ownership

- Treat this directory as the portable static AgentFabric environment and Operation Capsule contract layer.
- Use `contracts/` for normative definitions, `schemas/` for derived validation, `ontology/` for the generated common meaning view, `docs/` for adoption guidance, `templates/` for Operation document starters, and `release/` for artifact identity.
- Read each child directory's `AGENTS.md` when using or changing its material.
- Use Core as static reference material; do not require a Core daemon, Python package, Docker environment, or external account.

## Use the seed

- Read the applicable catalog sections and directory guides for authoring; reserve README files for Korean human orientation.
- Apply the catalog and generated schemas when writing an Operation; keep its implementation outside this directory.
- Apply `execution_policy` for Work admission, bounded Manager delegation, independent evaluation, immutable segments, safe control, and selected Temporal ownership.
- Keep native Workflows, Workers, LangGraph bindings, host clients, Web backends, and Discord transports outside Core.
- Use the Fabric root designated in the current user request.
- Place this seed at `<fabric_root>/Core`; use optional `setup-host.sh` for directory setup or `bootstrap-host.sh` for explicitly selected pinned host dependencies.
- Configure shared local paths using the host layout guide.
- Preserve owner data and resolve existing setup conflicts before mutation.
- Prefer the smallest usable owner workflow and put checks at actual trust and effect boundaries, not unrelated global readiness gates.
- Use `docs/OPERATION_STATE.md` and the catalog's `project_state_v1` for one Operation-root authored coordination ledger; evidence is supporting observation, generated status is read-only, and neither replaces durable runtime State.
- Keep specs as behavior, AGENTS as instructions, and README/wiki as explanation; require no parallel PLAN/TASKS/STATUS/DECISIONS/VERIFICATION/HISTORY ledgers or child state files.
- Check coordination semantics at admission, completion and handoff without adding a per-edit parsing/freshness mandate; applicable root validator instructions still apply, and historical references/unresolved effects remain preserved.
- Keep each Operation's content and presentation in the sibling `Sites/` HTML monorepo: `/` is the global hub, `/<operation_id>/` its landing, and `/<operation_id>/wiki/` its mandatory beginner-friendly technical wiki; advertise usage/status/console only when implemented.
- Author canonical wiki/presentation source inside `Sites/<operation_id>/_source`; the Operation retains logical content ownership and domain source/specifications.
- Use Operation-specific Sites branches and independent Git worktrees, then GitHub PR review/merge; do not automate remote setup, push, or merge.
- Build from any Sites worktree using an explicit Fabric root and bounded source/specification references or owner exports; selected-Operation builds must not rewrite other sites or the global hub.
- Keep purpose, source map, inputs/processing/outputs, actual-versus-planned behavior, source/specification references, and accessible visuals current in the wiki.
- Route Sites exports and controls through owner ExOps; presentation owns neither canonical State nor domain effects.
- Let each owner select ExOps ingress, exposure, and authentication with safe local defaults and no silent public bind; apply automatic Host/Origin/JSON/CSRF checks appropriate to the selected mode, never substituting authentication for authorization.
- Permit any authenticated Operation to initiate with explicit sender `INTEROP_REQUEST` scope and recipient authorization; preserve purpose, scope, expiry, correlation, exact pins, and the one-hop bound.
- Keep optional reusable ExOps/wiki implementation in sibling `OperationKit/`, not Core; reading Core requires no package installation.
- Bind one distinct outbound Discord bot per Operation; attention links enter existing admitted Web/native control and never apply a decision.

## Maintain the seed

- Keep development reference code, fixtures, verification, generators, and archive history outside the shareable seed.
- Generate `setup-host.sh` from the catalog's host layout with the external development generator.
- Keep inherited instructions here and put directory-specific instructions in the responsible child file.
- Add a child instruction file when adding a new Core directory; state its purpose, child meanings, and usage without copying parent rules.

## Apply ownership

- Keep mutable Operation State, host Runtime, shared service execution, and independent Vault knowledge with their declared owners.
- Keep optional pinned bootstrap recipes separate from the existing directory helper; installation does not adopt an Operation or start a service.
- Preserve the existing directory helper without extending executable host layout 1.0.0.
- Use workspace Tmp freely for unrelated drafts, experiments, and intermediate checks without per-folder documentation gates.
- Keep current guidance concise and owner-scoped; retire superseded executable instructions and duplicate implementation inventory while preserving required active/unresolved pins and historical evidence.
