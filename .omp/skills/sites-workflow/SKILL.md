---
name: sites-workflow
description: Maintain the AgentFabric Sites publication (hub, Operation landing pages, mandatory wiki pages). Use when editing Operation site sources or metadata under Sites/, regenerating and verifying with make -C Sites build/check/test, previewing through make -C Sites serve, or committing and reporting publication changes.
---

# Sites Maintenance Workflow

`Sites/AGENTS.md` is the normative Sites policy, `Sites/README.md` is the
human-facing Korean guide, and the root `AGENTS.md` owns the monorepo Git
workflow (topic branches, worktrees under `Tmp/worktrees/`, and PR/push
authorization). This is the operational sequence for `Sites/` maintenance; it
grants no additional authority.

## 1. Edit the owning input files

- New Operation: seed with `python3 Core/tools/seed.py new <OperationName> [--id <id>]`,
  which creates `Operations/<OperationName>/`, `Sites/<id>/`, and the
  `Sites/sites.json` registration; then author `_source/*.md` and run a full
  `make -C Sites build` so the hub updates.
- Operation surface change: `Sites/<operation_id>/_source/*.md`,
  `Sites/<operation_id>/site.json`, and optional
  `Sites/<operation_id>/_diagrams.py` / `_adapter.py` are inputs; generated
  landing/wiki/search output, `Sites/<operation_id>/source/` copies, and
  `Sites/<operation_id>/export-manifest.json` are build outputs, never hand
  edits.
- Shared change: `Sites/sites.json`, `Sites/content/`, `Sites/build_sites.py`,
  `Sites/site_checks.py`, `Sites/test_sites.py`, or `Sites/Makefile` are
  authored inputs; hub `Sites/index.html`, `Sites/export-manifest.json`, and
  `Sites/assets/` are generated build outputs, never hand edits. Needs the
  full build/check.
- Documentation-only change to `Sites/AGENTS.md`, `Sites/README.md`, or this
  skill (`.omp/skills/sites-workflow/SKILL.md`): no build or freshness check.
  Verify each claim against the current files and links directly.
- `public_sources`, surface availability, and navigation rules are owned by
  `Sites/AGENTS.md`; apply them rather than restating them here.

## 2. Generate and verify

`Sites/` builds and verifies directly with host Python 3.12+ standard library
and `OperationKit/src` without Docker. `build_sites.py` resolves sibling
components from the monorepo root directly.

Regenerate for input, metadata, or shared publication changes (authored Operation
wiki `_source/*.md` is a publication input, not exempt). Choose Operation-scoped
commands for an Operation change, or shared commands for actual shared
generation, registration, navigation, or asset changes:

```sh
OPERATION_ID=knowledgeos

# Operation-scoped build and check: writes only this Operation's namespace
make -C Sites build OPERATION="$OPERATION_ID"
make -C Sites check OPERATION="$OPERATION_ID"
make -C Sites test

# Actual shared generation, registration, navigation, or asset change (and first generation):
# rebuilds the hub and every registered Operation
make -C Sites build
make -C Sites check
make -C Sites test
```

`make -C Sites build` (without `OPERATION`) rebuilds the hub and every
registered Operation; every registered Operation must have its `source_root`
under `Operations/`. `make -C Sites check` validates published manifests,
SHA-256 digests, internal links and headings, rejects remote asset loading,
re-generates and compares against the published files for the hub and every
registered Operation, and runs any Operation-owned `_adapter.py` publication
checks. `make -C Sites test` runs the Sites build, lint, manifest, and ExOps
serving tests. Fix causes rather than deleting or relaxing checks.

Optional local preview, bounded by the exact export manifest:

```sh
make -C Sites serve PORT=8766
make -C Sites serve OPERATION="$OPERATION_ID" PORT=8766
# only when presenting to a tailnet, with the exact host named:
make -C Sites serve TAILNET_HOST=server.example.ts.net
```

Preview binds `127.0.0.1` only and serves manifest-listed files. Do not start
Tailscale Serve/Funnel, an Operation Owner runtime, or any backend as part of
documentation work; those remain separate explicit host actions. Omit
`OPERATION` to preview the whole hub.

Check in a browser when one is available: search, keyboard navigation, narrow
viewport layout, diagram controls, and prose readability. If no browser is
reachable, report the browser check as unrun instead of inferring it from
`make -C Sites check`.

## 3. Commit and follow the root Git workflow

Follow the root `AGENTS.md` Git workflow for topic branches, linked worktrees
under `Tmp/worktrees/`, PR scope (an Operation source change and its `Sites/`
update may land in one PR), and external-action authorization (never push, open
PRs, or merge without an explicit owner request).

For agent commits using the eval `commit` namespace, generated publication files
are written by `build_sites.py`, so select only the changed generated categories
explicitly:

```python
d = await commit.draft()
await d.show()  # review the summary and hunks
# Keep only categories whose generated matches actually CHANGED in the draft
# summary; drop every entry this task did not change.
for generated in (
    "Sites/knowledgeos/wiki/**",
    "Sites/knowledgeos/source/**",
    "Sites/knowledgeos/export-manifest.json",
    # "Sites/knowledgeos/index.html",  # only if the landing page actually changed
):
    await d.take(generated)
await d.commit("docs(knowledgeos): …", ["- what changed and why"])
```

`d.take()` takes unit IDs and path selections; pass exact reviewed globs or file
paths, never `take("**")` or another writer's files. One commit (or one coherent
commit series) carries authored `_source/` and `site.json` edits, regenerated
landing/wiki/source output, and the Operation's `export-manifest.json`;
shared-scope edits carry the hub files and root `Sites/export-manifest.json`
with them. Before committing, confirm no throwaway preview scripts, downloads,
or temporary notes remain in the tree.

## 4. Report evidence by kind

State separately, without merging categories:

1. Build/check/test: exact commands run and their outcome.
2. Browser: which pages, viewport, and controls were actually inspected, or that
   no browser was available.
3. Publication/runtime: local preview only, remote action actually performed, or
   nothing external attempted; deployment/Owner startup/Serve activation remain
   unperformed unless explicitly authorized and observed.

Passing `make -C Sites check` proves static publication consistency, not
Operation execution, delivery success, or deployment.
