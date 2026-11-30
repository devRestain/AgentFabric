---
name: operation-seed
description: Create and verify an AgentFabric Operation with Core/tools/seed.py new|check — what the seed writes and refuses, the follow-up (authoring, full Sites build, conformance check, make check), the branch-flow cross-unit exception, adapting the seeded README/AGENTS/PROJECT_STATE without scaffolds or overclaims, and opting into the Ontology templates by hand. Use when creating a new Operation, verifying seeded structure, Core pins or Sites registration, adapting seeded documents, or adding an Ontology authoring space.
---

# Operation Seed

The root `AGENTS.md` requires `seed.py new` for every new Operation and owns
Git policy; `Core/tools/AGENTS.md` and `Core/templates/AGENTS.md` own the seed
policy; the catalog's `seed_profile.operation_structure` defines the structure.
This skill is the procedure and grants no authority. Re-adopting a newer Core
release is `core-release`, not this skill.

## Names

- `<OperationName>` matches `^[A-Z][A-Za-z0-9]*$` (`KnowledgeOS`) and names the
  directory under `Operations/`.
- `<id>` matches `^[a-z][a-z0-9]*(-[a-z0-9]+)*$`; the default is the lowercased
  name, `--id` overrides it. Treat it as permanent: it is the `/<id>/` route,
  `Sites/<id>/`, the ledger's `/project id` and `States/Operations/<id>/`.

## Branch

Seeding is the one cross-unit change of `branch-flow`. Run it in the
`Operations/<OperationName>` work branch of the new stream `dev/<id>`, created
from `main` after the Core it needs is merged there (`branch-flow` steps 0–2).
Besides the Operation, that branch then changes `Sites/<id>/` and
`Sites/sites.json` (the exception `branch-flow` names) and, because the root
`AGENTS.md` keeps source and generated output together, the full-build output
the registration forces, hub files included. Change nothing else outside the
Operation.

## 1. Seed

From the worktree root:

```sh
python3 Core/tools/seed.py new <OperationName> [--id <id>]
```

It verifies the Core release first (a manifest mismatch stops it: `core-release`),
then writes exactly:

- `Operations/<OperationName>/README.md`, `AGENTS.md`, `PROJECT_STATE.md`,
  `config/core-adoption.json` (the exact Core pins);
- `Sites/<id>/site.json`, `_source/index.md`, `_source/status.md` (landing plus
  a wiki of `index` and `status`);
- `<id>` appended to `operations` in `Sites/sites.json` (rewritten as 2-space
  JSON).

Templates take `@OPERATION_ID@`, `@OPERATION_NAME@`, `@CREATED_AT@` (UTC now)
and the uppercased adoption pin names; any other `@TOKEN@` aborts the run.

It refuses and writes nothing on: an invalid name or id; an existing
`Operations/<x>` equal to the name ignoring case; an id already declared by
another Operation's `/project id` or already registered; an existing
`Operations/<OperationName>` or `Sites/<id>`; a missing `Operations/` or a
malformed `Sites/sites.json`. A write failure removes what it had created. Read
the printed `next:` lines, then continue below.

## 2. Adapt and author

Author `Operations/<OperationName>/` first, then build, so the generated copies
under `Sites/<id>/source/` come from final text.

| Seeded file | Language | Adapt |
|---|---|---|
| `README.md` | Korean | purpose, usage, structure for humans |
| `AGENTS.md` | English | domain responsibilities; keep the inherited rules it was seeded with |
| `PROJECT_STATE.md` | English | goals and acceptance of the domain, by `project-state` |
| `config/core-adoption.json` | JSON | never by hand; only `seed.py pin` writes it |
| `Sites/<id>/site.json`, `_source/*.md` | Korean prose | wiki pages, `public_sources`, `documents`, by `operation-wiki` |

Rules for every seeded document:

- Preserve the initial unconfigured and unrun claims (`PROJECT_STATE.md`
  `unconfigured`/`not_run`, `site.json` `availability`, the `status` page's
  "미구성") until an owner observation justifies a change; then record the
  observation in the ledger first and align the wiki to it.
- Add no framework, build tool, fake interface or runtime scaffold, and create
  nothing under `States/`, `Vaults/`, `Runtimes/` or `Tmp/`.
- Tailor responsibilities to the domain, but copy no live state or private host
  binding into Core or into a seeded document.
- Keep `/project id`, `site.json` `id`/`owner`, `source_root`
  (`Operations/<OperationName>`) and `wiki_source.path` (`<id>/_source`) as
  seeded; `check` enforces them.
- Add wiki pages, groups and labels only through `operation-wiki`, and
  advertise usage, status or console surfaces only once implemented.

## 3. Build, check, commit

```sh
make -C Sites build                                  # full: registration changes the hub
python3 Core/tools/seed.py check <OperationName>
make check
```

`check` is read-only (with no name it covers every Operation). It verifies:
all four seeded files, a valid ledger (`project-state`), Core pins equal to the
current release, `/project id` valid and unique, the id registered exactly once,
the Sites files and `site.json` linkage, and no `.gitignore` or `.gitattributes`
in the Operation or its Sites namespace; without a name it also requires every
directory under `Operations/` to be seeded and every registered id to have an
owning Operation. It does not prove generated output is current (`make check`
runs the Sites check) or that anything runs. A stale-pin line goes to
`core-release`, a ledger line to `project-state`; fix anything else in source.

The scripts write files on disk, so stage their output explicitly by path, the
same as authored files (`WT=<abs>/Tmp/worktrees/Operations/<OperationName>`):

```sh
git -C "$WT" status --short                    # review every changed path
git -C "$WT" add -- Operations/<OperationName>/ Sites/<id>/ \
  Sites/sites.json Sites/index.html Sites/export-manifest.json Sites/assets/
git -C "$WT" diff --cached --stat              # staged set = intended set
git -C "$WT" commit -m "feat(<id>): seed <OperationName>" \
  -m "- what was authored and checked"
```

Include only the paths `git status` lists as changed (directory pathspecs are
fine for a freshly seeded Operation's own directories; never `git add -A`,
`git add .`, `git add -u`, `git commit -a`, or a pathspec covering the whole
tree). Continue with `branch-flow` step 5. Wiki pages beyond the seeded two,
and every later change to exported sources, follow as a `Sites/<id>` unit with
`operation-wiki`.

## Ontology (optional, by hand)

`seed.py` does not render the ontology templates. To open an authoring space:

1. Copy `Core/templates/ontology.README.md.in` to
   `Operations/<OperationName>/Ontology/README.md` and
   `Core/templates/ontology.AGENTS.md.in` to `…/Ontology/AGENTS.md`.
2. Replace every placeholder: `@OPERATION_ID@` with the id, `@OPERATION_NAME@`
   with the name, and `@ONTOLOGY_SOURCE@` with the path and selector of the
   Operation's existing authoritative definition source. When none exists, do
   not invent one; keep the draft unconfigured and say so.
3. Confirm none is left:
   `grep -nE '@[A-Z][A-Z0-9_]*@' Operations/<OperationName>/Ontology/*.md`
   must print nothing.
4. Write `TERMS.md`, `RELATIONS.md`, `ALIGNMENTS.md` only when they hold real
   definitions, referencing the existing registry instead of copying it.
5. Keep ontology progress in the Operation root `PROJECT_STATE.md`; add no second
   machine-state file in `Ontology/`. The copied draft is an unconfigured
   authoring input, not a published package or an adoption.

## Never

- Hand-copy the Operation or Sites templates, or edit `Sites/sites.json` to
  register an Operation.
- Run `new` anywhere but the Operation's own work branch.
- Claim runtime, deployment, device or adoption status because a seed exists.
- Start a server, an Owner, a runtime or Tailscale Serve.

## Report

Name the commands run with outcomes (`new`, full build, `seed.py check`,
`make check`), the checks left unrun, and what the Operation still marks
unconfigured.
