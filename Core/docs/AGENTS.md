# Core Guidance

This directory is unversioned guidance. Explain how to apply the [catalog](../contracts/catalog.json) without defining a competing policy. Keep common Operation rules in [OPERATION_RULES.md](OPERATION_RULES.md); link rather than copy them.

- [HOST_LAYOUT.md](HOST_LAYOUT.md) and [OWNERSHIP_AND_PORTABILITY.md](OWNERSHIP_AND_PORTABILITY.md): portable environment, owner storage and host rebinding.
- [OPERATION_AUTHORING.md](OPERATION_AUTHORING.md) and [OPERATION_STATE.md](OPERATION_STATE.md): how to seed an Operation, develop it and maintain its coordination ledger.
- [COMMON_PORTS.md](COMMON_PORTS.md), [EXECUTION_MODEL.md](EXECUTION_MODEL.md) and [EXOPS_GATEWAY.md](EXOPS_GATEWAY.md): profile-specific adapter, execution and external-surface guidance.

Keep guides portable, harness-neutral and flat. Host provisioning and evidence of actual deployment belong with their owners. Distinguish instructions and examples from observations; historical reports are not current instructions.

- `Core/.agents/skills/operation-seed/SKILL.md` (`operation-seed`): seeding and adapting Operation documents.
- `Core/.agents/skills/project-state/SKILL.md` (`project-state`): writing and validating the coordination ledger.
