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

## Use the templates

- Create an Operation with `python3 Core/tools/seed.py new <OperationName> [--id <id>]` from the repository root; do not hand-copy the Operation and Sites templates.
- Copy the ontology templates by hand when needed and replace their placeholders, including `@ONTOLOGY_SOURCE@`.
- Preserve initial unconfigured and unrun claims until owner-specific observations justify an update.
- Add no framework, build tool, fake interface, or runtime scaffold while adapting a seeded document.
- Keep ontology progress in the Operation root state rather than creating another machine-state source in its authoring space.
- Tailor document responsibilities to the domain without copying live state or private host bindings into Core.

## Maintain the templates

- Substitute only `@PLACEHOLDER@` tokens declared by `seed_profile.operation_structure`; change the structure and its templates together.
- Include template bytes in the Core release payload.
- Verify a template change by seeding a disposable Operation in a scratch copy of the repository and building its Sites namespace.
- Treat a seeded document as authoring input rather than installed software or granted authority.
