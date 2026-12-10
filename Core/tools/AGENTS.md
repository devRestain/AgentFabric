# Core Tools

Tools and templates are unversioned head. Follow `contracts/catalog.json:seed_profile.tooling` and keep the tools Python 3.12+ standard-library-only. Use Git for compatibility checks. Resolve paths from the environment root, not from optional monorepo components.

| `seed.py` command | Boundary |
|---|---|
| `init [<root>]` | Create missing environment directories and files from `host_layout.init_directories` and the seed structure; default to Core's parent; never overwrite. |
| `new <OperationName> [--id <operation_id>]` | Create only the declared Operation files and initial kernel range, not owner State or Runtime. Refuse duplicate names and IDs. |
| `check [<OperationName>] [--records <dir>]` | Read-only structure, adoption and ledger checks; all Operations when no name is given. With records, validate direct files named `<Type>.json` or `<Type>.<name>.json`, skipping subdirectories. |
| `adopt <OperationName> <profile> [<range>] [--role <role> ...] [--remove]` | Record ranges and roles in format-2 `config/core-adoption.json`, including conversion from format 1. No activation or runtime State migration. |
| `validate <Type> <file…>` | Validate JSON records with the local schemas and supported constraints. |

`release.py` verifies when run without a subcommand, regenerates contract views (`generate`), checks version compatibility (`compat [--base <git-rev>]`), increments a profile (`bump <profile> <patch|minor|major>`) and freezes contract identity (`freeze`). `project_state.py` validates `project_state_v1` and source provenance.

Test changed tool behavior with disposable environments, including a root containing only `Core/` for portability. Keep schema generation and validation consistent with the catalog and leave component runtime tests with their owners.

- `Core/.agents/skills/operation-seed/SKILL.md`: seed commands and adapting their output.
- `Core/.agents/skills/contract-change/SKILL.md`: contract regeneration, compatibility and freeze.
- `Core/.agents/skills/project-state/SKILL.md`: ledger validation.
