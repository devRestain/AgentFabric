# Sites Project Contract

## Project Scope

- Treat this repository as the single HTML presentation monorepo for the AgentFabric hub and every Operation.
- Keep logical content ownership with the Operation named by each namespace's `site.json`.
- Use the pinned KnowledgeOS development container through this repository's Makefile for build, check and test; static serving requires only Python 3.12+ and OperationKit.
- Keep State, credentials, Vault contents and runtime installations outside this publication.

## Project Structure

- Register Operation IDs only in `sites.json` and keep owner-specific metadata in `<operation_id>/site.json`.
- Author each mandatory beginner-readable technical wiki only in `<operation_id>/_source/`.
- Generate landing pages, wiki HTML, source viewers and exact-file export manifests instead of editing them manually.
- Keep reusable Markdown rendering, SVG and shared wiki assets in the sibling OperationKit repository.
- Export only files explicitly listed in the owning Operation's `public_sources` and escape them as non-executable source viewers.
- Advertise optional usage, status or console surfaces only when implemented and connected.
- Preserve navigation from the AgentFabric homepage through each Operation landing page to its implemented wiki, console and task-specific surfaces.
- Keep surface routes under their owning Operation's URL namespace and provide navigation back to the Operation landing page and Fabric homepage.
- Add optional surfaces through owner metadata, generation and exact-file exports only when their implementation is ready.
- Distinguish source implementation, planned surfaces and observed execution throughout the navigation.
- Treat status pages as explanatory or generated views of the owning `PROJECT_STATE.md`, never a second authored coordination ledger.

## Development Workflow

- Specify `AGENTFABRIC_ROOT` explicitly for approved owner source and specification inputs from every worktree.
- Select a separate OperationKit worktree with `OPERATIONKIT_ROOT` when shared rendering changes are under development.
- Reuse one persistent integration branch `<operation_id>/<site_name>` and worktree at the primary Sites checkout's `worktrees/<operation_id>-<site_name>/` for each maintained surface.
- Use the Operation prefix as a naming namespace, never a bare parent branch or the redundant `sites/` prefix.
- Place every Sites linked worktree under the primary Sites checkout's ignored `worktrees/` directory, never under Fabric `Tmp/` or another linked worktree.
- Keep normal Operation changes inside `<operation_id>/` and treat shared tooling, registration and workflow changes as explicitly shared scope.
- Assign one integrator to each persistent integration worktree and use temporary task branches and worktrees only when concurrent work needs isolation.
- Start temporary task branches from the owning surface's integration branch and combine their reviewed commits locally instead of publishing a PR per task.
- Resolve authored source and metadata conflicts before regenerating publication artifacts in the integration worktree.
- Coordinate shared Operation metadata and export manifests across surface branches and retain Operation-scoped generation until a dedicated surface build exists.
- Run `make build OPERATION=<id> AGENTFABRIC_ROOT=<path>` for an Operation-only change without rewriting other namespaces or global files.
- Run the matching `make check` and `make test AGENTFABRIC_ROOT=<path>` in the project container before publication.
- Omit `OPERATION` only for initial generation or an explicitly shared registration, navigation or asset change.
- Commit an Operation's source, metadata, generated files and child export manifest together on its integration branch before publication.
- Publish each persistent surface branch through one open PR and append subsequent updates to that PR until it merges.
- Preserve the integration branch after PR merge and fetch and merge `origin/main` into it before the next update cycle.
- Prefer GitHub merge commits for persistent branches and reconcile squash or rebase merges explicitly without force-pushing or discarding local work.
- Retire temporary worktrees only after preserving their changes and confirming they contain no uncommitted work.
- Leave remote setup, push, PR creation, merge and remote branch deletion to explicit owner requests.

## Publication and Handoff

- Serve only exact manifest-listed files through OperationKit ExOps with `make serve AGENTFABRIC_ROOT=<path>` (or `python3 -B -m operationkit.sites`) using Python 3.12+ and OperationKit without requiring a Docker image.
- Bind the static HTTP server only on host loopback and use the documented private Tailscale Serve path for tailnet readers.
- Set the selected tailnet Host explicitly and never activate Serve, Funnel or an Operation runtime as part of documentation generation.
- Restart only the static Sites server after merging changed export manifests.
- Check keyboard navigation, search, narrow layouts, diagram controls and prose readability in a browser.
- Report build, static, browser and runtime evidence separately and mark unrun checks accurately.
