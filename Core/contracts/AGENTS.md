# Normative Contract Definitions

- Treat `catalog.json` as authoritative. `source_ownership.json` is its generated index of definitions and derived views.
- Assign each type to one profile and each catalog value to the longest matching owned pointer. A profile may reference kernel types; other profiles' payloads are named, not embedded.
- Keep privacy, ownership, field bounds, requiredness and meaning together. Define shared policy once and keep owner authorization separate from record structure.
- Edit the catalog first, then use `../tools/release.py generate` to update the index, schemas and semantic bundle. When a seed layout rule changes, update the relevant tools and templates as needed.
- Follow `profile_policy` for stability, compatibility and adoption. Mark meaning changes explicitly; mechanical compatibility checking cannot detect them.

Read `Core/.agents/skills/contract-change/SKILL.md` before changing contracts or their derived output.
