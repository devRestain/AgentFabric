---
name: core-release
description: Release a change to the Core payload — derive the payload from the catalog digest policy, edit contracts first (schemas, ontology and ownership index are generated), verify tool and template changes, choose the version, run release.py bump → --write → verify, then re-adopt every Operation with seed.py pin on its own work branch in dev/structure while every Operation stream equals main, and regenerate the affected Sites namespaces. Use when changing any Core file that ships in the release (AGENTS, README, docs, contracts, schemas, ontology, templates, tools) or adopting a new Core release in an Operation.
---

# Core Release

`Core/AGENTS.md`, `Core/release/AGENTS.md` and the catalog's `digest_policy`
own the release policy, the root `AGENTS.md` requires a new version plus
re-adoption of every Operation, and `branch-flow` owns branches and merge order.
This skill is the procedure and grants no authority.

## Payload

`Core/contracts/catalog.json:digest_policy` is normative; re-read it when this
list looks stale.

- `release_payload_paths`: `AGENTS.md`, `README.md`, `docs`, `tools`,
  `contracts/catalog.json`, `contracts/source_ownership.json`, `schemas`,
  `contracts/AGENTS.md`, `release/AGENTS.md`, `templates`, `ontology`.
- Excluded: `release/manifest.json` itself and every path with a part matching
  `.*` or `__pycache__` (`excluded_path_parts`).
- So every file in those paths counts, each `AGENTS.md` and README, `templates/`
  and `tools/test_tools.py` included, byte for byte. Hidden paths do not: these
  skills in `Core/.agents/` are not payload and change without a release, a
  `bump` or a `pin`.
- After editing, `python3 Core/tools/release.py` fails with
  `manifest mismatch for <version>: <paths>` naming exactly the changed payload
  files; no mismatch means no release.

## 1. Edit contracts first

Work in the `Core` work branch (`branch-flow`). The catalog is the normative
source; edit it before anything derived from it and define each meaning once.

- Generated, never by hand (`generated_sources`): `schemas/<Type>.schema.json`
  from `types`, `ontology/common.generated.json` from `semantic_bundle` (the
  bundle object byte for byte: 2-space indent, sorted keys, non-ASCII kept,
  trailing newline) and `contracts/source_ownership.json` from
  `generated_sources`. No generator is maintained in `Core/tools/`.
- A change that touches none of `types`, `semantic_bundle` or `generated_sources`
  (other catalog sections, docs, templates, instructions, tools) needs no
  regeneration. One that does needs a generator first: add a stdlib-only tool
  under `Core/tools/` that reads the catalog, test it in `test_tools.py`, register
  it in `Core/tools/AGENTS.md` and, when it is a host-only check, in the root
  `Makefile`; then regenerate with it. Never hand-edit a generated file to stand
  in for it; when adding a generator is outside the task, stop and report.
- A `semantic_bundle` change that alters a meaning gets a new `version`, and
  `supported_combinations` must keep listing the exact combination Operations
  pin (KnowledgeOS's conformance test requires it). The semantic version and
  digest reach Operations through `seed.py pin`, computed from the catalog per
  `digest_policy.semantic_digest_input`; the catalog stores no digest.
- Change `seed_profile.operation_structure`, `templates/` and `tools/seed.py`
  together.
- Never touch version pins by hand; `bump` moves them. A guide may quote the
  current release only as `` `X.Y.Z` `` in backticks, so `bump` can rewrite it.
- Leave Korean READMEs alone unless a sentence became false.

## 2. Verify by kind of change

From the repository root:

- Tools, templates or `operation_structure`:
  `python3 -B -m unittest discover -s Core/tools -v`. The tests copy Core to a
  temporary root and refreeze it there, so they need no network or git and do not
  depend on the checkout's manifest. They do not build Sites.
- Catalog `types`, `semantic_bundle` or `generated_sources`: before freezing,
  compare each regenerated file with its catalog source (the ontology projection
  must equal `semantic_bundle` encoded as in step 1); `release.py` hashes bytes
  and does not check this.
- `site.*.in` templates: seed a disposable Operation in a scratch copy and build
  its Sites namespace.

  ```sh
  S=$(mktemp -d)
  git ls-files -z --cached --others --exclude-standard \
    | rsync -a --from0 --ignore-missing-args --files-from=- ./ "$S"/
  cd "$S"
  rm Core/release/manifest.json && python3 Core/tools/release.py --write   # scratch only
  python3 Core/tools/seed.py new Scratch
  make -C Sites build OPERATION=scratch
  make -C Sites check OPERATION=scratch
  cd - && rm -rf "$S"
  ```

  The refreeze lets `new` verify the edited payload; never run it in the
  checkout.

## 3. Choose the version

`release.py bump <version>` requires `MAJOR.MINOR.PATCH` (no leading zeros)
strictly greater than the catalog's `core_release_version` and enforces nothing
else. Use the version the task or owner names; otherwise:

- **patch** when only wording or guidance bytes change (instructions, guides,
  README prose) and no contract, schema, template output or tool behavior moves;
- **minor** when a contract, schema, semantic bundle, template output or tool
  behavior changes (as 0.22.0 layout and tooling, 0.23.0 seed tools and
  templates, 0.24.0 contract ownership and tool behavior did);
- **major** only when the owner asks.

## 4. Freeze

```sh
python3 Core/tools/release.py bump <version>   # rewrites the pins, not the manifest
python3 Core/tools/release.py --write          # freeze the manifest
python3 Core/tools/release.py                  # verify
make core                                      # verify again plus Core tool tests
```

`bump` rewrites `catalog_version`, `core_release_version`,
`schema_bundle_version`, `python_binding_version` and the `core_release`,
`schema_bundle`, `python_binding` entries of `supported_combinations` that equal
the current version; each schema's `$id`, `catalog_version`, `release_version`
and release-pinned `const`; and `` `<current>` `` in payload `.md` files. It
leaves the semantic bundle and every other version alone, and cannot be combined
with `--write`. `--write` prints the version, file count, `release_digest` and
`manifest_sha256` (report them) and refuses with `already frozen with different
bytes` when payload bytes changed under the frozen version: run `bump` again
rather than editing or deleting the manifest.

On this branch `make -s check` fails at `seed.py check` until the Operations are
re-adopted (step 6); `make core` is the Core unit's check.

## 5. Commit and merge the Core unit

`bump`, `--write` and any generator write files, so stage their output
explicitly by path, the same as authored files
(`WT=<abs>/Tmp/worktrees/Core`):

```sh
git -C "$WT" status --short                    # review every changed path
git -C "$WT" add -- Core/release/manifest.json Core/contracts/catalog.json \
  <changed Core/schemas/*.schema.json and payload files>
git -C "$WT" diff --cached --stat              # staged set = intended set
git -C "$WT" commit -m "feat(core): release Core <version>" \
  -m "- what changed and why"
```

Also stage each `Core/schemas/*.schema.json` that changed and every payload
file whose bytes changed (guides whose quoted version moved, edited `AGENTS.md`,
templates or tools). Never `git add -A`, `git add .`, `git add -u`,
`git commit -a`, or a pathspec covering the whole tree. Merge it into `dev/structure`
(`branch-flow` step 5) before any Operation unit opens. A release cycle is the
`branch-flow` lockstep exception: start it only while every Operation stream
equals `main`, and carry the re-adoptions below in `dev/structure`.

## 6. Re-adopt every Operation

`python3 Core/tools/seed.py check` lists each Operation with stale pins. In each
`Operations/<OperationName>` work branch, opened from the updated `dev/structure`
(`branch-flow` steps 0–2):

```sh
python3 Core/tools/seed.py pin <OperationName>     # writes only config/core-adoption.json
python3 Core/tools/seed.py check <OperationName>
```

`pin` verifies the release first, so it follows `--write`. It is an explicit
re-adoption that the root `AGENTS.md` requires for every Core release change; it
activates no live State or Runtime, so do not claim any. Record the re-adoption
in the Operation's `PROJECT_STATE.md` the way that Operation does (KnowledgeOS
adds a `/decision` per re-pin; `project-state`), and run the Operation's own suite
when it has one (`make -C Operations/<OperationName> test`): KnowledgeOS
asserts its pins against the manifest, catalog and `WorkSpec` schema. Report a
suite as unrun when its prerequisites, such as a container, are missing. Commit,
staging `Operations/<OperationName>/config/core-adoption.json` (and the ledger
when edited) explicitly by path, and merge each Operation into `dev/structure`.

## 7. Regenerate Sites

After an Operation is in `dev/structure`, its `Sites/<id>` unit regenerates output when the
change touched a file in its `site.json` `public_sources` or `documents`:

```sh
grep -l '"config/core-adoption.json"' Sites/*/site.json    # today: knowledgeos
make -C Sites build OPERATION=<id>
make -C Sites check OPERATION=<id>
```

A seeded namespace also lists `PROJECT_STATE.md`, `AGENTS.md` and `README.md`,
so a ledger decision recorded in step 6 needs it as well. Run each unit with
`operation-wiki`, then finish with `make -s check` in the `dev/structure` checkout and
`branch-flow` step 6.

## Never

- Edit version pins, generated files or `release/manifest.json` by hand, or
  rewrite an earlier frozen manifest.
- Run `--write` before `bump` for changed bytes, or `pin` before `--write`.
- Pin an Operation inside the Core unit, or merge Core after an Operation.

## Report

State the payload files changed, the version and why, the `--write` identity
(version, files, `release_digest`, `manifest_sha256`), the test and `make core`
results, each Operation pinned with its check result, each Sites namespace
rebuilt, and every check left unrun.
