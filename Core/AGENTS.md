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
- Keep Operation-owned HTML/JavaScript status and administration source under its `frontend/`; all controls reuse the owner's ExOps admission and journal.
- Use loopback Web access with automatic Host/Origin and JSON mutation checks, no cross-origin permissions, and no login, account, or manually copied token gate.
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
