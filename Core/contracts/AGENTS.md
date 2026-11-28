# Normative Contract Definitions

## Definition and contents

- Treat `catalog.json` as the normative source for record types, nested field ownership, shared meanings, compatibility, retention, the Operation seed structure, host layout, common ports, execution and ExOps policies, environment ownership, portability, and document roles.
- Treat `source_ownership.json` as the generated index connecting derived files and fields to that source.
- Keep this directory flat; create a subdirectory only when its separately owned contract family needs one.

## Use the contracts

- Select the exact supported version combination before adopting a contract.
- Read a type's field bounds, requiredness, privacy, semantic identity, and unknown-field policy together.
- Apply host layout only to private local configuration; keep public records path-free.
- Distinguish contractual responsibility from a concrete Operation adapter and its demonstrated guarantees.
- Connect Work records to existing GraphAssignment, RunEvaluation, HumanAction, and effect records instead of defining a second authority or receipt system.
- Keep InterOps requester and submission admission owner-policy-driven, never granted by foundation routing roles.
- Keep mandatory Sites wiki responsibilities distinct from optional consoles and owner-selected ExOps exposure/authentication; optional implementation stays in the monorepo `OperationKit/`, outside Core.

## Author definitions

- Change `seed_profile.operation_structure` together with `../templates/` and `../tools/seed.py`.
- Define each meaning and policy once and reference it from consuming contracts.
- Preserve explicit owner boundaries when adding a field or port.
- Reject changed bytes under an already frozen version and coordinate a new artifact identity through `../release/`.
- Preserve original semantic pins when an existing term's meaning has not changed.

## Skills

- `Core/.agents/skills/core-release/SKILL.md` (`core-release`): read before changing `catalog.json` or `source_ownership.json`: catalog-first editing, the missing generators, versioning and re-adoption.
