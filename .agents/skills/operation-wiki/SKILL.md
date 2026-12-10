---
name: operation-wiki
description: DEPRECATED (Sites frozen; owner-approved regeneration only). Author and publish the mandatory technical wiki of any AgentFabric Operation (Sites/<operation_id>/) — when to update it, how to write beginner-readable pages that separate implemented, planned and observed behavior, how to fan page work out to worker worktrees on the Sites/<operation_id> work branch, then generate, verify, commit and report once. Use for any wiki or Sites publication change, including the wiki update that follows every Operation change.
---

> **Deprecated.** Sites are frozen legacy (Core 1.0.0). Use this skill only for an owner-approved one-time regeneration of a frozen `Sites/<operation_id>/` namespace with `build_sites.py --refreeze`; no Operation change requires a wiki update.

# Operation Wiki

`Sites/AGENTS.md` is the Sites policy, each Operation's `AGENTS.md` owns its
content, and the root `AGENTS.md` plus the `branch-flow` skill own branches,
worktrees, push and PR. This skill is the wiki procedure and grants no
authority.

## When

- Every Operation change that alters behavior, its `PROJECT_STATE.md`, a
  `public_sources` file or a `documents` file is followed by its
  `Sites/<operation_id>` unit, even when no prose changes, so published output
  regenerates. Open that unit only after the Operation work branch is in its
  stream `dev/<operation_id>`; the wiki then describes merged code, never a
  task branch.
- A new Operation is seeded with `python3 Core/tools/seed.py new <OperationName>
  [--id <id>]` (minimum wiki: `index` and `status`); its first build is a full
  `make -C Sites build`.
- Generator, shared CSS/assets, hub or registration changes belong to the
  `Sites/_shared` unit, merged before any `Sites/<id>` unit that depends on them.

## Files

| Authored input | Generated (never hand-edit, never hand-merge) |
|---|---|
| `Sites/<id>/_source/<slug>.md` | `Sites/<id>/wiki/**`, `Sites/<id>/index.html` |
| `Sites/<id>/site.json` | `Sites/<id>/source/**` (escaped copies) |
| `Sites/<id>/_diagrams.py`, `_adapter.py` | `Sites/<id>/export-manifest.json` |
| Shared: `sites.json`, `content/`, `build_sites.py`, `site_checks.py`, `test_sites.py`, `Makefile` | Hub: `Sites/index.html`, `Sites/export-manifest.json`, `Sites/assets/` |

## Writing rules

The reader is a non-developer following **purpose → flow → code evidence**.
Write Korean prose, matching existing pages.

- One `# ` title per page. Explain what it is for, when it starts, inputs,
  processing, outputs and failure or refusal paths, then point to evidence.
- Keep three kinds of claim apart: **implemented** (cite source),
  **planned** (say so, link nothing as if it worked), **observed** (cite
  `PROJECT_STATE.md` evidence). Passing tests or a build is not observed
  operation. Mark unrun items as unrun.
- `status` explains `PROJECT_STATE.md`; it is never a second ledger. Do not copy
  volatile counts or dates that the ledger already owns; link them.
- Never describe or link a surface (usage, console, task) that is not
  implemented and registered in `site.json`.
- Every diagram is restated in prose; use `{{svg:<name>}}` only for names
  listed in `site.json` `wiki.diagrams`.

Syntax (rendered by `OperationKit/src/operationkit/wiki.py`; violations fail
the build):

- `[[slug]]`, `[[slug#anchor]]`, `[[slug|label]]`: wiki pages. With an adapter
  also its IDs (KnowledgeOS: acceptance IDs such as `[[ORG-3]]`, evidence IDs
  such as `[[E_CORE_0211_WIKI_BROWSER]]`).
- `[text](path)`: resolved from the Operation root (`source_base: "."`). The
  file must be in `public_sources`; a `.md` anchor must exist. Paths outside
  the Operation render as plain, unlinked text, so do not use them as evidence.
- Directives, each alone on its line: `{{sources}}` (the `documents` table),
  `{{map}}` (`purpose_map`), `{{include:<DOC>#<heading>}}`, `{{svg:<name>}}`;
  adapter-only `{{acceptance:<cap>}}`, `{{state:<kind>}}`.
- Callouts: `> [!note|tip|warning|status] optional title`.
- A page exists exactly when `_source/<slug>.md` exists and `<slug>` is in
  `wiki.groups` (slug `[a-z][a-z0-9-]*`, `index` required); add its `labels`
  entry too.

## Flow on the `Sites/<id>` work branch

Follow `branch-flow` steps 0–2 with `W=Sites/<id>`, then:

1. **Plan by page.** One task per page or disjoint page set. The orchestrator
   keeps `site.json` (groups, labels, `public_sources`, `documents`,
   `purpose_map`, diagrams), `_diagrams.py` and `_adapter.py`, unless exactly
   one task needs one of them.
2. **Fan out** (`branch-flow` step 3). Each task prompt adds: the Operation
   facts to cover with the range merged into the stream by the Operation unit
   (`git log M^1..M^2` for its merge commit `M`); read
   `Operations/<Name>/` inside its own worktree as evidence, never edit it;
   edit only its assigned `_source/*.md`; never run `make -C Sites` (generated
   files would conflict); check every link target and directive against
   `site.json` by reading it.
3. **Integrate** (`branch-flow` step 4). Then, once, in the integration
   worktree `Tmp/worktrees/Sites/<id>`:

   ```sh
   make -C Sites build OPERATION=<id>      # full `make -C Sites build` only for
   make -C Sites check OPERATION=<id>      # first generation or Sites/_shared
   make -C Sites test
   ```

   A build error names the page and target; fix the source, never the output
   or the checks.
4. **Browser check** when a browser is reachable: run
   `make -C Sites serve OPERATION=<id> PORT=<port unique to this worktree>` in
   the background (for example `hc run --bg --name <id>-preview ...`; binds
   `127.0.0.1`, serves manifest files only) and inspect changed pages, search,
   keyboard navigation, a narrow viewport and diagram controls. Stop it
   afterwards. Never start Tailscale Serve/Funnel, an Owner or a runtime.
5. **Commit** authored and generated files together. `build_sites.py` writes
   generated files, so stage every authored and generated path explicitly:

   ```sh
   WT="<abs>/Tmp/worktrees/Sites/<id>"
   git -C "$WT" status --short                    # review every changed path
   git -C "$WT" add -- \
     Sites/<id>/_source/ \
     Sites/<id>/wiki/ Sites/<id>/source/ \
     Sites/<id>/export-manifest.json Sites/<id>/index.html
   # stage Sites/<id>/site.json (and _diagrams.py, _adapter.py) when changed
   git -C "$WT" diff --cached --stat              # staged set = intended set
   git -C "$WT" commit -m "docs(<id>): <subject>" -m "- what changed and why"
   ```

   Never `git add -A`, `git add .`, `git add -u`, `git commit -a`, or a broad
   unit pathspec (`Sites/<id>`). A full build also carries the hub files
   (`Sites/index.html`, `Sites/export-manifest.json`, `Sites/assets/`).
6. Continue with `branch-flow` step 5.

Edits limited to `Sites/AGENTS.md`, `Sites/README.md`, this skill or
`Sites/.agents/skills/sites-publish/SKILL.md` need no build; verify each claim
against the files instead. Serving, tailnet publication and `Sites/_shared`
changes follow `sites-publish`.

## Report

State separately:

1. Build/check/test: exact commands and outcomes.
2. Browser: pages, viewport and controls inspected, or "no browser available".
3. Publication: local preview only, or the external action actually performed.
   `make -C Sites check` proves static consistency, not Operation execution or
   deployment.
