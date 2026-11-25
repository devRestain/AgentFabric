# Common Ontology View

## Definition and contents

- Treat `common.generated.json` as the generated view of `contracts/catalog.json:semantic_bundle`.
- Use the Korean README to locate the common terms, relations, dimensions, and authoring boundaries.
- Keep this directory limited to static common meaning and its usage guidance.

## Use the common meanings

- Reference the catalog package identity and exact semantic version and digest when adopting a common meaning.
- Apply existing record schemas and recipient admission in addition to descriptive ontology relations.
- Preserve the reserved `agentfabric.core` namespace for the catalog's protocol vocabulary.
- Keep domain vocabulary with its Operation and require participant adoption for a purpose-bounded alignment.
- Treat Experience-oriented assertion contracts according to their declared source and review scope.

## Maintain the view

- Change common definitions in the catalog rather than editing the generated view.
- Regenerate this projection and its ownership entry outside Core, from tooling in the monorepo `Validation/` directory; no ontology generator is currently maintained.
- Verify projection bytes against the catalog before freezing the static release.
- Record implementation and verification progress in the owning project state rather than in this directory.
