# AgentFabric Core

## Definition and directory ownership

- Treat this directory as the portable seed of an AgentFabric environment: the versioned contract profiles every Operation adopts, plus the guidance and tools that create, verify and evolve Operations.
- Copying only `Core/` to a new machine is enough: with Git and Python 3.12+ (standard library only), `tools/seed.py init` creates the environment and `new`, `check`, `adopt` and `validate` work without any other component.
- Use `contracts/` for the normative catalog, `schemas/` and `ontology/` for generated views, `release/` for the frozen contract identity, `docs/` for guidance, `templates/` for seed templates, `tools/` for the tools. Read each child `AGENTS.md` before using or changing it.

## Three layers

- Contract layer (`contracts/catalog.json`, `contracts/source_ownership.json`, `schemas/`, `ontology/common.generated.json`): versioned per profile in `catalog.json:profiles` and frozen in `release/manifest.json`.
- Kit and seed layer (`tools/`, `templates/`): unversioned head; a change needs passing tests, never a release or re-adoption.
- Guidance layer (`AGENTS.md`, `README.md`, `docs/`, `.agents/skills/`): unversioned head; changed by an ordinary reviewed change.

## Profiles

- `kernel` is required; `interop`, `experience`, `work` and `exops` are optional; `sites` is legacy and never newly adopted. Each type is `stable` (implemented, breaking change needs a major), `draft` (free to change with a patch) or `legacy`.
- A profile references kernel types only and names other profiles' payloads by type name, never by embedding.
- An Operation declares `^MAJOR.MINOR` ranges for the profiles and roles it implements now in `config/core-adoption.json`; planned profiles stay in its `PROJECT_STATE.md` goals. A range is satisfied by the current major with at least the declared minor, or by a major in `previous_majors` (any minor). `check` reports a migration notice for the latter; it still rejects unsatisfied entries. `adopt` requires a valid changed entry and only warns about other invalid or unsatisfied entries.
- `core_release_version` is a display number derived by `release.py bump`; it never decides adoption.

## Change the contract

- Edit `catalog.json` first and regenerate with `tools/release.py generate`; never hand-edit generated files.
- Additions are a profile minor, draft changes a patch, and breaking changes to stable content a major. Widen by listing the old major in `previous_majors`, migrate each Operation, then narrow by removing the old major once no Operation declares it. This is range acceptance, not validation with historical schemas. `release.py compat` checks bumps against the last manifest-changing commit reachable from `origin/main` (or `main` if `origin/main` is absent), falling back to the repository's last such commit; `--base` overrides it. Mark meaning changes explicitly because the tool cannot detect them.
- Freeze with `release.py bump <profile> <level>` then `release.py freeze`. Operations change only when they adopt a new major.

## Keep the seed small

- Put a rule in the contract only when it crosses an Operation boundary or is needed for portability; everything else is guidance or belongs to the owning Operation.
- Keep common Operation rules once in `docs/OPERATION_RULES.md`; Operation documents reference it instead of copying it.
- Keep Operation implementations, runtimes, host provisioning and State outside Core; Core starts no service and needs no account.
- Use `Tmp/` freely for drafts and intermediate checks; never cite it from tracked files.

## Verify

- `python3 Core/tools/release.py` (contract identity and generated files), `python3 Core/tools/release.py compat`, and `python3 -m unittest discover -s Core/tools`; report every unrun check.

## Skills

- `Core/.agents/skills/contract-change/SKILL.md` (`contract-change`): read before changing anything under `contracts/`, `schemas/`, `ontology/` or `release/`, or when an Operation adopts a new profile major.
- `Core/.agents/skills/operation-seed/SKILL.md` (`operation-seed`): read before running `seed.py init`, `new`, `check`, `adopt` or `validate`, or adapting seeded documents.
- `Core/.agents/skills/project-state/SKILL.md` (`project-state`): read before writing or validating an Operation's `PROJECT_STATE.md`.
