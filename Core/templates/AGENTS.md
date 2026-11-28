# Operation Seed Templates

## Definition and contents

- Treat this directory as the templates of the Operation seed; the structure that selects them is `contracts/catalog.json:seed_profile.operation_structure`.
- Use `operation.README.md.in` (Korean orientation), `operation.AGENTS.md.in` (English guidance), `operation.PROJECT_STATE.md.in` (English machine state) and `operation.core-adoption.json.in` (exact Core pins) for the Operation directory.
- Use `site.json.in`, `site.index.md.in` and `site.status.md.in` for the Operation's minimum `Sites/` namespace: landing plus a wiki with `index` and `status` pages.
- Use `ontology.README.md.in` and `ontology.AGENTS.md.in` only when an Operation opts into an ontology authoring space with a declared definition source.
- Describe mandatory Sites landing/wiki content, optional implemented usage/status/console, owner-selected ExOps exposure/authentication, and owner export/action admission; presentation owns no canonical State or effects.
- Keep canonical presentation/wiki authoring in `Sites/<operation_id>/_source`, with domain code/specifications at the Operation.
- Keep the Operation-root `PROJECT_STATE.md` as the sole authored coordination ledger under `project_state_v1`.
- Keep these templates flat.

## Maintain the templates

- Substitute only `@PLACEHOLDER@` tokens declared by `seed_profile.operation_structure`; change the structure and its templates together.
- Include template bytes in the Core release payload.
- Treat a seeded document as authoring input rather than installed software or granted authority.

## Skills

- `Core/.agents/skills/operation-seed/SKILL.md` (`operation-seed`): read before seeding an Operation from these templates, adapting a seeded document or copying the ontology templates.
- `Core/.agents/skills/core-release/SKILL.md` (`core-release`): read before changing a template, including the scratch-seed check of the `site.*.in` templates.
