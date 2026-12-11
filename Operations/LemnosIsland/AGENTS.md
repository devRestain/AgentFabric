# LemnosIsland Operation

## Definition and ownership

- Treat this directory as the source and authoring boundary of Operation `lemnosisland`.
- Follow Core `docs/OPERATION_RULES.md` for the common rules of every Operation and of each adopted profile; this file adds only what is specific to this Operation.
- Describe the domain input, output, evaluation, recovery and effects here as they become defined.

## Verify

- Run `python3 Core/tools/seed.py check LemnosIsland` and `git diff --check` before handoff, and report every unrun check.

## Skills

- `Core/.agents/skills/project-state/SKILL.md` (`project-state`): read before writing or validating `PROJECT_STATE.md`.
- `Core/.agents/skills/operation-seed/SKILL.md` (`operation-seed`): read to adapt seeded documents, change `config/core-adoption.json` or verify this Operation.
