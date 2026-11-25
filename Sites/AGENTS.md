# Sites Project Contract

## Scope and Authority

- Treat this repository as the single HTML publication monorepo for the AgentFabric hub and every Operation; logical content ownership stays with the Operation named in each `<operation_id>/site.json`, and Sites itself remains an upstream publication layer independent of any downstream Operation's presence, runtime, or container images.
- Read the project-local `sites-workflow` skill (`.omp/skills/sites-workflow/SKILL.md`) before performing Sites maintenance; it is the operational playbook and never an independent policy authority.
- Keep State, Vault contents, credentials, and runtime installations out of this publication.
- Keep reusable Markdown rendering, SVG canvas primitives, and shared wiki assets in the sibling `OperationKit` repository; keep Operation-specific diagrams in `<operation_id>/_diagrams.py` and optional Operation-specific adapters in `<operation_id>/_adapter.py`, never hardcoded in shared `Sites` tooling (`Makefile`, `build_sites.py`, `site_checks.py`).

## Structure and Navigation

- Register Operation IDs in `sites.json` and owner metadata in `<operation_id>/site.json`; author each mandatory beginner-readable technical wiki canonically in `<operation_id>/_source/`.
- Generate landing pages, wiki HTML, source viewers, and exact-file export manifests rather than hand-editing generated files.
- Export only files listed in the owning Operation's `public_sources` as escaped, non-executable source viewers, and serve only exact manifest entries.
- Support only the current builder's landing and wiki surfaces until new surfaces are implemented; advertise optional usage, status, console, or task surfaces—and wire them through owner metadata, generation, and export manifests—only when implemented and connected.
- Preserve navigation from the AgentFabric homepage to each Operation landing page to its implemented wiki, console, and task pages under owner-namespaced routes (`/<operation_id>/...`), with links back to the Operation landing page and Fabric homepage.
- Retain owning Operation ExOps authority regardless of navigation or branch naming, distinguish source implementation, planned surfaces, and observed execution throughout navigation, and keep status pages as explanatory or generated views of `PROJECT_STATE.md` rather than a second authored coordination ledger.

## Worktrees, Branches, and Verification

- Maintain one persistent branch `<operation_id>/<site_name>` and fixed worktree at the primary Sites checkout's `worktrees/<operation_id>-<site_name>/` per surface; never use a redundant `sites/` prefix or bare `<operation_id>` parent branch.
- Place temporary parallel task worktrees directly under the primary checkout's `worktrees/` directory, never under Fabric `Tmp/` or nested inside another linked worktree.
- Allow a persistent branch and worktree for an explicitly scoped, real new-surface implementation before completion, but never publish or advertise speculative placeholders.
- Assign one integrator per fixed worktree, branch temporary parallel tasks from the owning surface branch, combine reviewed task commits locally, resolve source/metadata conflicts before regenerating, and retire temporary worktrees only after confirming no uncommitted or unpreserved work remains.
- Keep one open PR per maintained surface, retain the fixed branch after merge (reconciling `origin/main` or squash/rebase merges explicitly), and never force-rewrite history or discard user work.
- Pass `AGENTFABRIC_ROOT` when building or verifying against owner source checkouts, and set `OPERATIONKIT_ROOT` only when developing shared rendering in a separate worktree (defaulting to `$(AGENTFABRIC_ROOT)/OperationKit` or sibling `../OperationKit`).
- Run `make test`, standalone `make check`, and `make serve` using Python 3.12+ standard library and `OperationKit` without requiring Docker or downstream `Operations/*` checkouts; run operation-scoped `make build` and `make check AGENTFABRIC_ROOT=... REQUIRE_SOURCES=1` for affected publication changes (including authored wiki Markdown), committing authored source, metadata, generated output, and export manifest together; run a full build only for initial generation or actual shared registration, generator, navigation, or asset changes, and exempt only workflow-guide edits limited to `AGENTS.md`, `README.md`, and the `sites-workflow` skill.
- Coordinate shared Operation-wide `site.json` and export manifests across surface branches until surface-scoped generation exists.

## Serving, External Actions, and Reporting

- Serve only exact manifest-listed files on host loopback (`127.0.0.1`) using Python 3.12+ and OperationKit ExOps without requiring a Docker image.
- Treat tailnet exposure as separately authorized with an explicit host; never activate Tailscale Serve, Funnel, or an Operation Owner/runtime as part of documentation or generation work, and restart only the static Sites server after publishing changed manifests.
- Require separate explicit owner authorization for remote setup, push, PR creation, merge, remote branch deletion, and deployment; invoking `sites-workflow` never grants blanket external authorization.
- Verify browser behavior (search, keyboard navigation, narrow layouts, diagram controls, prose readability) when applicable, report build/check/test, static, browser, and runtime/publication evidence separately, and mark unrun checks and limits accurately.
