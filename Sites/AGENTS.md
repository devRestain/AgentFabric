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
- Preserve the AgentFabric-to-Operation-to-wiki navigation and distinguish source implementation, plans and observed execution.
- Treat status pages as explanatory or generated views of the owning `PROJECT_STATE.md`, never a second authored coordination ledger.

## Development Workflow

- Specify `AGENTFABRIC_ROOT` explicitly for approved owner source and specification inputs from every worktree.
- Select a separate OperationKit worktree with `OPERATIONKIT_ROOT` when shared rendering changes are under development.
- Use independent Git worktrees and ordinary GitHub PR review for Operation-owned updates.
- Run `make build OPERATION=<id> AGENTFABRIC_ROOT=<path>` for an Operation-only change without rewriting other namespaces or global files.
- Run the matching `make check` and `make test AGENTFABRIC_ROOT=<path>` in the project container before publication.
- Omit `OPERATION` only for initial generation or an explicitly shared registration, navigation or asset change.
- Commit an Operation's source, metadata, generated files and child export manifest together.
- Leave remote connection, push, PR creation and merge to the owner.

## Publication and Handoff

- Serve only exact manifest-listed files through OperationKit ExOps with `make serve AGENTFABRIC_ROOT=<path>` (or `python3 -B -m operationkit.sites`) using Python 3.12+ and OperationKit without requiring a Docker image.
- Bind the static HTTP server only on host loopback and use the documented private Tailscale Serve path for tailnet readers.
- Set the selected tailnet Host explicitly and never activate Serve, Funnel or an Operation runtime as part of documentation generation.
- Restart only the static Sites server after merging changed export manifests.
- Check keyboard navigation, search, narrow layouts, diagram controls and prose readability in a browser.
- Report build, static, browser and runtime evidence separately and mark unrun checks accurately.
