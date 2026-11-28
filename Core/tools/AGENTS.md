# Core Tooling Contract

## Definition and contents

- Treat this directory as the executable part of the Core seed; it ships inside the release payload, so changing it is a Core release change.
- `seed.py new|check|pin`: create an Operation and its Sites namespace from `contracts/catalog.json:seed_profile.operation_structure`, verify Operations against it, and re-adopt the current Core pins.
- `release.py`: verify `Core/release/manifest.json` against the release payload; `--write` freezes the manifest for the catalog's Core version; `bump <version>` rewrites the release version pins in the catalog, schemas and guides.
- `project_state.py`: validate a `PROJECT_STATE.md` against `project_state_v1` and the source provenance rule; the KnowledgeOS Sites adapter also imports its parser.
- `test_tools.py`: consumer-visible tests of these tools on temporary copies, without network or git.

## Bound the tools

- Run them from any directory with Python 3.12+.
- `new` writes only the declared seed files and the `Sites/sites.json` registration; it refuses existing names, ids and namespaces and never touches `States/`, `Vaults/`, `Runtimes/`, `Tmp/`, generated Sites output or git.
- `new`, `check` and `pin` first verify the release and stop on any manifest mismatch.
- `check` is read-only. It requires every directory in `Operations/` to be a seeded Operation with current Core pins, and each registered Sites id to belong to exactly one of them.
- `pin` rewrites one seeded Operation's `config/core-adoption.json` and is an explicit owner re-adoption, not activation of live State or Runtime.

## Maintain the tools

- Keep every tool standard-library-only and resolve components relative to the repository root.
- Read the Operation structure from the catalog instead of repeating it in code.
- Put component-internal tests in the component; add a tool here only when it creates or checks a Core contract.
- Register each new tool in this file and in the root `make check` when it is a host-only check.

## Skills

- `Core/.agents/skills/operation-seed/SKILL.md` (`operation-seed`): read before running `seed.py new` or `check`.
- `Core/.agents/skills/core-release/SKILL.md` (`core-release`): read before changing a tool or its tests, running `release.py bump` or `--write`, or running `seed.py pin`.
- `Core/.agents/skills/project-state/SKILL.md` (`project-state`): read before running `project_state.py` or changing its rules.
