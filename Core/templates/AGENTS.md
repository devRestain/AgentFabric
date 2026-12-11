# Seed Templates

- The catalog's `seed_profile.operation_structure` selects templates. `root.*.in` supplies missing environment files for `seed.py init`; `operation.*.in` supplies the Operation documents and format-2 kernel adoption for `seed.py new`.
- Keep root templates harness-neutral. Put shared rules in `../docs/OPERATION_RULES.md`, not in every seeded AGENTS. Keep seeded status unconfigured or unrun until observed.
- Render only declared placeholders. Ontology templates are opt-in and filled by hand; they are not runtime or package installation.
- Templates are unversioned. Test changed output with a disposable portable seed rather than freezing a contract for template edits.

Read `Core/.agents/skills/operation-seed/SKILL.md` before seeding, adapting seeded documents or copying ontology templates.
