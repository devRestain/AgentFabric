# Sites Project Contract

## Scope and Authority

- `Sites/` is the HTML publication directory for the AgentFabric hub and every Operation; logical content ownership stays with the Operation named in each `<operation_id>/site.json`, while `Sites/` owns presentation and static publication checks.
- Skills listed under Skills are operational playbooks and never an independent policy authority; read `operation-wiki` before authoring any Operation wiki or performing Sites maintenance.
- Keep State, Vault contents, credentials, and runtime installations out of this publication.
- Keep reusable Markdown rendering, SVG canvas primitives, and shared wiki assets in `OperationKit/`; keep Operation-specific diagrams in `<operation_id>/_diagrams.py` and optional Operation-specific adapters in `<operation_id>/_adapter.py`, never hardcoded in shared `Sites/` tooling (`Makefile`, `build_sites.py`, `site_checks.py`).

## Structure and Navigation

- Register Operation IDs in `sites.json` and owner metadata in `<operation_id>/site.json`; author each mandatory beginner-readable technical wiki canonically in `<operation_id>/_source/`. New Operations are seeded with `python3 Core/tools/seed.py new <OperationName> [--id <id>]`, which creates the `Sites/<id>/` namespace and registers it in `sites.json`.
- Generate landing pages, wiki HTML, source viewers, and exact-file export manifests rather than hand-editing generated files.
- Export only files listed in the owning Operation's `public_sources` as escaped, non-executable source viewers, and serve only exact manifest entries.
- Support only the current builder's landing and wiki surfaces until new surfaces are implemented; advertise optional usage, status, console, or task surfaces—and wire them through owner metadata, generation, and export manifests—only when implemented and connected.
- Preserve navigation from the AgentFabric homepage to each Operation landing page to its implemented wiki, console, and task pages under owner-namespaced routes (`/<operation_id>/...`), with links back to the Operation landing page and AgentFabric homepage.
- Retain owning Operation ExOps authority regardless of navigation, distinguish source implementation, planned surfaces, and observed execution throughout navigation, and keep status pages as explanatory or generated views of `PROJECT_STATE.md` rather than a second authored coordination ledger.

## Workflow, Build, and Verification

- Follow the root `AGENTS.md` Git workflow (work branches `Sites/<operation_id>` and `Sites/_shared`, opened after the Operation changes they publish are merged into the Operation's stream `dev/<operation_id>` (`Sites/_shared` in `dev/structure`); linked worktrees under `Tmp/worktrees/`; one PR per independently approvable change—which may include an Operation's source change together with its `Sites/` update).
- Build, check, test, and serve with host Python 3.12+ standard library and `OperationKit/src` without Docker.
- `build_sites.py` resolves components from the repository root directly. Every registered Operation must have its source directory under `Operations/`. A full build rebuilds the hub and every registered Operation; a full check verifies published manifests, digests, links, source freshness, and any `_adapter.py` publication checks for the hub and every registered Operation.
- Scope builds and checks to the affected Operation for Operation changes (including authored wiki Markdown), committing authored source, metadata, generated output, and export manifest together; run a full build only for initial generation or actual shared registration, generator, navigation, or asset changes, and exempt only documentation-only edits limited to `Sites/AGENTS.md`, `Sites/README.md`, `.agents/skills/operation-wiki/SKILL.md`, and `Sites/.agents/skills/sites-publish/SKILL.md`.
- Allow a new surface only for an explicitly scoped, real implementation; never publish or advertise speculative placeholders.

## Serving, External Actions, and Reporting

- Serve only exact manifest-listed files on host loopback (`127.0.0.1`) using Python 3.12+ and OperationKit ExOps without requiring a Docker image; if a container is used, bind `0.0.0.0` only inside it and publish the port only to host loopback.
- Unless the owner states otherwise for an Operation, select its ExOps surfaces as follows and record the selection in its `PROJECT_STATE.md`: exposure through the static Sites server on host loopback published to the private tailnet only by the existing Tailscale Serve (no Funnel); no additional login, with Tailscale identity as the access boundary; no Web or CLI control ingress until the Operation implements one (decisions stay on the Operation's native or GitHub paths); read-only static pages whose status page explains `PROJECT_STATE.md`; and a restart of the static Sites server after every merge that changes a published manifest.
- Treat tailnet exposure as separately authorized with an explicit host; never activate Tailscale Serve, Funnel, or an Operation Owner/runtime as part of documentation or generation work, and restart only the static Sites server after publishing changed manifests.
- Follow the root `AGENTS.md` authorization rules for external Git and deployment actions (push, PR creation, merge, branch deletion, deployment); invoking `operation-wiki` or `sites-publish` never grants blanket external authorization.
- Verify browser behavior (search, keyboard navigation, narrow layouts, diagram controls, prose readability) when applicable, report build/check/test, static, browser, and runtime/publication evidence separately, and mark unrun checks and limits accurately.

## Skills

- `.agents/skills/operation-wiki/SKILL.md` (`operation-wiki`): authoring, building (`make -C Sites build|check|test`, scoped by `OPERATION=<id>`), browser-checking, committing and reporting any Operation wiki.
- `Sites/.agents/skills/sites-publish/SKILL.md` (`sites-publish`): local preview (`make -C Sites serve`), standalone server and container binding, restart, private-tailnet publication, and the `Sites/_shared` unit change procedure.
