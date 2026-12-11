# Author and mature an Operation

Read [OPERATION_RULES.md](OPERATION_RULES.md) for common responsibilities. An Operation owns a domain, not a project or run; a project identifier has meaning within its Operation. Start with the smallest useful workflow and grow it on evidence rather than scaffolding.

## Seed and adapt

If the environment has only `Core/`, start with [the portable host layout](HOST_LAYOUT.md). From the environment root, run `python3 Core/tools/seed.py new <OperationName> [--id <operation_id>]`. The catalog's `seed_profile.operation_structure` creates the README, AGENTS, PROJECT_STATE and a format-2 `config/core-adoption.json` with the `kernel` range. No code or runtime is installed; the seed does not create owner State or a Vault.

Tailor the Korean README to purpose and usage and the English AGENTS to domain-specific authority and verification. Give the initial [coordination ledger](OPERATION_STATE.md) domain goals and acceptance criteria, preserving unconfigured and unrun status until observed. Keep maintained source, tests, configuration and specifications with the owner. Run `python3 Core/tools/seed.py check <OperationName>` to verify the seed, adoption and ledger. Use `seed.py adopt` to update declared ranges or roles when implementation justifies the change.

## Implement the adopted profiles

Use the catalog's `capsule_functions` to select responsibilities: identity/manifest, domain ownership, policy/authority and State/evidence are kernel responsibilities. Control and evaluation, runtime lifecycle, gateway, Experience extraction and human observation apply with the corresponding profiles. One program can satisfy several responsibilities; the contracts do not prescribe a process or agent count.

Implement storage, policy and effect adapters with their owner. See [COMMON_PORTS.md](COMMON_PORTS.md) for profile-specific seams, [EXECUTION_MODEL.md](EXECUTION_MODEL.md) for durable Work, and [EXOPS_GATEWAY.md](EXOPS_GATEWAY.md) for optional external surfaces. Verify representative workflows, revocation, restart and uncertain outcomes where applicable. An installed adapter or passing shape check does not establish domain acceptance.

## Optional ontology authoring

Use the [ontology templates](../templates/README.md) for an owner-maintained `Ontology/` space. Declare the authoritative definition source before adding terms or mappings, and keep existing registries authoritative. Local domain pages do not extend the recipient's Core semantic bundle or establish adoption. See the [common ontology](../ontology/README.md) for the validation boundary.
