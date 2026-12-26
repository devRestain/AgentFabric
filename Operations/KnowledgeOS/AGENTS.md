# KnowledgeOS Project Contract

## Project scope

- Follow [Core's common Operation rules](../../Core/docs/OPERATION_RULES.md) for every Operation and each adopted profile; this file adds only KnowledgeOS-specific rules.
- Treat `Operations/KnowledgeOS/` in the AgentFabric monorepo as the KnowledgeOS control and source boundary.
- `OBSIDIAN_VAULT_BLUEPRINT.md` §2 lists the related locations and who owns each; a listing grants no permission to write.
- Bind the independent KnowledgeHub Vault, owner State (`States/Operations/knowledgeos/`) and host Runtime separately; never alias or nest them. Keep State, Runtime and credentials outside Git and the Vault.
- Separate source Core adoption (`config/core-adoption.json`) from live owner State migration and Runtime activation.
- Require an explicit `INTEROP_REQUEST` sender grant, sender-specific signature verification and KnowledgeOS recipient admission for C10 intake and queries through the `compact-http` binding.
- Keep C9 as an Experience producer toward the planned LemnosIsland (`lemnosisland`) receiver; ordinary TeamReview proposals stay local and never enter the delivery outbox.
- Retain KnowledgeOS's owner-selected loopback-only, no-login ExOps policy with Host/Origin/JSON checks, native Obsidian document work, and optional `frontend/` browser console.
- Leave Obsidian GUI, plugin, profile, device and external-transport operations to the user unless separately authorized for agent execution.
- Treat themes, CSS snippets and community plugins as freely user-selected on every device, not an allowlist or a KnowledgeOS admission requirement.
- Preserve user appearance, plugin choices and settings during maintenance; never restore a reference preset over them without explicit scope.

## Specification

- Treat `docs/CAPABILITIES.md` as the user-designated top-level behavior and acceptance specification, supplemented by intent in `USER_FEATURE_SPEC.md` and system constraints in `OBSIDIAN_VAULT_BLUEPRINT.md` (§0).
- Change the spec in the same change as any behavior it describes; delete superseded text instead of annotating it.
- Treat each acceptance example in `docs/CAPABILITIES.md` as an executable test through a public interface.
- Preserve Core contracts and schemas unchanged; resolve implementation gaps without weakening capability acceptance examples.
- Use `Ontology/` for domain term, relation and alignment authoring while treating the Blueprint Vault contract as the authoritative type, property and relation definition.

## Development workflow

- Build in the delivery-order slices of `docs/CAPABILITIES.md`; finish one slice end to end before starting the next.
- Use container Python 3.12.8 and uv 0.8.14 (`mise.toml`) for project tooling.
- `config/roles.json` owns role definitions and grants; `config/role-bindings.json` owns owner-selectable model executors. Work Admission owns immutable runtime and executor resolution; no invocation re-reads model selection for an admitted Work.
- Only OperationKit `graphrun` executes Work graphs. The Owner owns effects, records and outside-graph evaluation, commit, review and Actions. Never reconstruct Core execution evidence for legacy Work.
- Keep tests fast, parallel-safe and behavioral. pi 1.10.0 RPC cannot query active tools; enforce the exact launch allowlist and scoped Owner grant, and verify declarations against a synthetic provider on the pinned binary (CAPABILITIES C11). Do not add a verifier extension.
- Real model routes, Ollama and Obsidian composition require separately authorized smokes.

## Skills

- `Operations/KnowledgeOS/.agents/skills/knowledgeos-dev/SKILL.md` (`knowledgeos-dev`): changing KnowledgeOS behavior, specs, tests, the capability trace, dependencies, Ontology or the ledger; container make targets and pre-handoff checks.
- `Operations/KnowledgeOS/.agents/skills/knowledgeos-owner/SKILL.md` (`knowledgeos-owner`): owner-authorized live Runtime install, `owner.json`, Temporal namespace, pi login and agent directory, Owner LaunchAgent, Owner start and stop, and the maintenance CLI.
- `Operations/KnowledgeOS/.agents/skills/knowledgeos-obsidian/SKILL.md` (`knowledgeos-obsidian`): owner-authorized Thin Client deployment, Mac and iPhone profile maintenance, Apple Shortcuts and device handoff checks.
