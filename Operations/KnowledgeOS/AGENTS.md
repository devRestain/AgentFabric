# KnowledgeOS Project Contract

## Project scope

- Treat `Operations/KnowledgeOS/` in the AgentFabric monorepo as the KnowledgeOS control and source boundary.
- Bind the independent KnowledgeHub Vault, owner State (`States/Operations/knowledgeos/`) and host Runtime separately; never alias or nest them.
- Keep Operation State, Runtime and credentials outside Git and outside the Vault.
- Separate source Core adoption (`config/core-adoption.json`) from live owner State migration and Runtime activation.
- Admit InterOps requests and submissions from any authenticated Operation only under explicit sender `INTEROP_REQUEST` grant and KnowledgeOS recipient admission; foundation labels confer no authority.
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
- Keep the mandatory owner-readable technical wiki in `Sites/knowledgeos/`, with its only explanation originals under `Sites/knowledgeos/_source/`.
- Explain each feature's actual inputs, processing sequence, outputs, Hermes Profiles, Graph composition and Temporal boundaries from current implementation evidence, following Sites `knowledgeos/_source/philosophy.md` instead of repeating common principles or copying specifications into feature bodies.

## Development workflow

- Build in the delivery-order slices of `docs/CAPABILITIES.md`; finish one slice end to end before starting the next.
- Use container Python 3.12.8 and uv 0.8.14 (`mise.toml`) for project tooling.
- Keep tests fast, parallel-safe and behavioral; prove real Hermes, Ollama, model-route and Obsidian composition through small smokes in the real environment.

## Verification and state

- Keep `Operations/KnowledgeOS/PROJECT_STATE.md` as the sole authored coordination ledger under `Core/docs/OPERATION_STATE.md` without adding parallel ledgers; preserve history and unresolved records.
- Record static, runtime, deployment and device evidence separately; mark unrun checks accurately.
- Keep README documents in Korean and directory guidance and machine state in English.

## Skills

- `Operations/KnowledgeOS/.agents/skills/knowledgeos-dev/SKILL.md` (`knowledgeos-dev`): changing KnowledgeOS behavior, specs, tests, the capability trace, dependencies, Ontology or the ledger; container make targets, evidence kinds, the spec-review duty of every wiki update and the pre-handoff checks.
- `Operations/KnowledgeOS/.agents/skills/knowledgeos-owner/SKILL.md` (`knowledgeos-owner`): owner-authorized live Runtime install, `owner.json`, Temporal namespace, Hermes profiles, Owner LaunchAgent, Owner start and stop, and the maintenance CLI.
- `Operations/KnowledgeOS/.agents/skills/knowledgeos-obsidian/SKILL.md` (`knowledgeos-obsidian`): owner-authorized Thin Client deployment, Mac and iPhone profile maintenance, Apple Shortcuts and device handoff checks.
- `.agents/skills/operation-wiki/SKILL.md` (`operation-wiki`): the `Sites/knowledgeos/` wiki, including the wiki update that follows every KnowledgeOS change.
- `.agents/skills/branch-flow/SKILL.md` (`branch-flow`): branches, worktrees, merges, push and PR for KnowledgeOS work.
- `Core/.agents/skills/project-state/SKILL.md` (`project-state`): writing or validating `PROJECT_STATE.md`.
