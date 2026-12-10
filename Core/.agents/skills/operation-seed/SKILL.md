---
name: operation-seed
description: Use when bootstrapping an environment from Core alone, creating or adapting an Operation, declaring or migrating profile adoption, checking conformance or local records, or opting into ontology authoring.
---

# Operation Seed

Run these commands from the environment root, the directory containing `Core/`.

## Initialize a new machine

Copy only `Core/` into a new directory. With Git, Make and Python 3.12+ (standard
library only), run:

```sh
git init
python3 Core/tools/seed.py init .
make check
```

`init` creates missing directories and placeholders plus root `AGENTS.md`,
`.gitignore` and `Makefile`, keeping existing paths. It defaults to Core's parent.
Portable `make check` verifies the frozen contract and all Operations, even if
none exist yet. No service, credentials or optional component is needed.

## Create and adapt an Operation

```sh
python3 Core/tools/seed.py new Demo --id demo
```

Replace `Demo` with an uppercase-led alphanumeric name. The optional `--id`
uses lowercase letters and digits with single hyphen separators, starts with a
letter, and defaults to the lowercased name. Keep the ID consistent with
`/project id` in the ledger. The seed verifies the frozen Core, refuses name
collisions ignoring case, and refuses IDs already in use (including legacy
Sites collisions). It writes only these files under `Operations/<OperationName>/`:

| File | Adaptation |
|---|---|
| `README.md` | Explain the purpose, structure and implemented usage in Korean. |
| `AGENTS.md` | Keep the reference to Core `docs/OPERATION_RULES.md`; add only Operation-specific ownership, responsibilities and verification in English. |
| `PROJECT_STATE.md` | Define domain goals and acceptance in English using `project-state`. Keep claims unconfigured or unrun until there is evidence. |
| `config/core-adoption.json` | Starts at format 2 with only the required `kernel` range; use `adopt` for changes. |

Do not add a speculative framework, dummy API, runtime scaffold or live State.
A seed is not an implementation or a deployment. Sites is legacy only: the
seed creates no Sites files or registrations, and `sites` cannot be adopted.

## Declare implemented profiles and roles

Declare only what the Operation implements. Put planned profiles and roles in
`PROJECT_STATE.md` goals. Check `catalog.json:profiles` for roles and versions.
For example, if `Demo` implements the `exops` notification role:

```sh
python3 Core/tools/seed.py adopt Demo exops '^1.0' --role notify
```

A `^MAJOR.MINOR` range requires the same major and at least the given minor;
omitting the range uses the installed profile's major and minor. Repeat `--role`
for each implemented role: `adopt` replaces that profile entry, including its
role list. `kernel` takes only a range. To drop an optional profile no longer
implemented, use `--remove` without a range or role flags:

```sh
python3 Core/tools/seed.py adopt Demo exops --remove
```

To migrate a format-1 declaration, including an old file with no `format`
marker but with `core_release_version`, run:

```sh
python3 Core/tools/seed.py adopt Demo kernel
```

This starts format 2 from the current kernel range, discarding old pins and
optional entries. Then declare each implemented optional profile and its roles.
`adopt` verifies frozen Core and the whole resulting declaration and writes only
`config/core-adoption.json`. It neither activates anything nor migrates State.
See `contract-change` for a profile major rollout.

## Check structure and local JSON

```sh
python3 Core/tools/seed.py check Demo
make check
```

`check` is read-only. Without a name it checks all Operations. It verifies Core,
the required files, ledger, unique ID, adoption ranges and roles, and the absence
of forbidden component `.gitignore` or `.gitattributes` files. If a legacy Sites
registry exists, it also checks linkage for registered Operations and Operations
with existing Sites namespaces. Checking all Operations also flags orphan IDs.

For a local shape check, put a record in `records/ResourceReference.json`, for
example:

```json
{"availability":"unknown","classification":"internal","logical_id":"demo.artifact","owner_operation_id":"demo","resource_kind":"artifact"}
```

```sh
python3 Core/tools/seed.py validate ResourceReference records/ResourceReference.json
python3 Core/tools/seed.py check Demo --records records
```

`validate` checks named JSON files against the specified local schema and
supported constraints. `check --records` checks direct files named `<Type>.json`
or `<Type>.<name>.json`, skipping subdirectories. Report results and unrun checks;
neither command proves runtime behavior, semantic acceptance or authority.

## Opt into ontology authoring

Copy `ontology.README.md.in` and `ontology.AGENTS.md.in` from `Core/templates/`
to the Operation's `Ontology/README.md` and `Ontology/AGENTS.md`. Fill in
`@OPERATION_ID@`, `@OPERATION_NAME@` and `@ONTOLOGY_SOURCE@` (the authoritative
path and selector, or unconfigured if none exists). Add `TERMS.md`, `RELATIONS.md`
or `ALIGNMENTS.md` only for real definitions or proposals. Track progress in the
root ledger; these files are not a published bundle or adoption evidence.
