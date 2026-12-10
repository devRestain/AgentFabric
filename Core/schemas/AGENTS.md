# Generated Record Schemas

- Each `<Type>.schema.json` is the flat, generated Draft 2020-12 view of a catalog type. Its `$id` contains the owning profile version; record version and digest fields validate by pattern rather than matching the latest release as constants.
- Validate complete records against locally available schemas, including the declared date-time checks. Never fetch a dependency merely because a record names it. Shape validation is not authentication, owner authorization or proof of operative meaning.
- For `SemanticTerm`, the schema reserves the `agentfabric.core` namespace, not an inventory of terms. Validate individual definitions and `profile` membership against the recipient's local bundle.
- Use `../tools/release.py generate` after editing the catalog; never hand-edit generated fields, constraints, IDs or inventory.

Read `Core/.agents/skills/contract-change/SKILL.md` before changing the catalog or regenerating schemas.
