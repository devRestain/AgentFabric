# Common Ontology View

- `common.generated.json` is generated from `contracts/catalog.json:semantic_bundle`; change the catalog and run `../tools/release.py generate` rather than editing the view.
- The kernel contains one bundle, versioned by `semantic_bundle.version`, with a `profile` on each term. Operations do not adopt a separate bundle pin. When a record carries semantic interpretation fields, check them and required terms against the recipient's local bundle without network lookup.
- `SemanticTerm` reserves the Core namespace at the schema boundary; per-term checks use the local bundle. Descriptive relationships grant no authority and do not establish truth.
- Keep domain vocabulary with its Operation; mappings require participant review and purpose-bounded adoption. Experience assertions retain their source and review constraints.

Read `Core/.agents/skills/contract-change/SKILL.md` before changing common definitions or generated output.
