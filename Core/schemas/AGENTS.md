# Generated Record Schemas

## Definition and contents

- Treat each `<Type>.schema.json` as the generated JSON Schema for that catalog record type.
- Keep this directory flat; one schema file represents one named type, with no runtime, fixtures, or embedded owner data.
- Use the generated contract and field metadata to identify the normative source and applicable release.

## Use the schemas

- Validate the complete record with a Draft 2020-12 validator and the declared date-time checks.
- Use locally adopted schema bytes; do not fetch a schema or semantic dependency merely because a record names it.
- Check compatible release and semantic pins in addition to structural validation.
- Treat schema success as record-shape evidence; apply current authentication, owner authorization, and operative meaning at admission.

## Maintain derived output

- Regenerate schemas from the catalog with tooling maintained in the monorepo `Validation/` directory, outside Core; no schema generator is currently maintained, and a release-only bump replaces version pins mechanically.
- Preserve the exact generated inventory and remove stale schema types only through a versioned catalog revision.
- Do not edit generated schema fields, constraints, IDs, or metadata by hand.
