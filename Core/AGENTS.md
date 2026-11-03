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
- Place this seed at `<fabric_root>/Core` and use the optional `setup-host.sh` only for authorized local directory setup.
- Configure shared local paths using the host layout guide.
- Preserve owner data and resolve existing setup conflicts before mutation.

## Maintain the seed

- Keep development reference code, fixtures, verification, generators, and archive history outside the shareable seed.
- Generate `setup-host.sh` from the catalog's host layout with the external development generator.
- Keep inherited instructions here and put directory-specific instructions in the responsible child file.
- Add a child instruction file when adding a new Core directory; state its purpose, child meanings, and usage without copying parent rules.

## Apply ownership

- Keep mutable Operation State, host Runtime, shared service execution, and independent Vault knowledge with their declared owners.
- Describe Bootstrap as abstract and low priority until another host is actually needed.
- Preserve the existing directory helper without extending executable host layout 1.0.0.
- Use workspace Tmp freely for unrelated drafts, experiments, and intermediate checks without per-folder documentation gates.
