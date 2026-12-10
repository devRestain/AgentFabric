# Sites Project Contract

## Scope and Authority

- `Sites/` is the legacy static publication for the AgentFabric hub and existing Operations. Frozen namespaces stay as published; no Operation is required to maintain a site or wiki, and Core seeding creates no Sites namespace or registration.
- The Operation named in each `<operation_id>/site.json` owns its content; `Sites/` owns presentation and static checks. Skills are procedures, not independent policy authority.
- Keep State, Vault contents, credentials, and runtime installations out of this publication.
- Keep reusable Markdown rendering, SVG canvas primitives, and shared wiki assets in `OperationKit/`; keep Operation-specific diagrams in `<operation_id>/_diagrams.py` and optional Operation-specific adapters in `<operation_id>/_adapter.py`, never hardcoded in shared `Sites/` tooling (`Makefile`, `build_sites.py`, `site_checks.py`).

## Structure and Navigation

- `sites.json` lists existing Operation IDs and the subset in `frozen`. Owner metadata is in `<operation_id>/site.json`; wiki originals are in `<operation_id>/_source/`.
- Generate landing pages, wiki HTML, source viewers, and exact-file export manifests rather than hand-editing generated files.
- Export only files listed in the owning Operation's `public_sources` as escaped, non-executable source viewers, and serve only exact manifest entries.
- Support only the current builder's landing and wiki surfaces until new surfaces are implemented; advertise optional usage, status, console, or task surfaces—and wire them through owner metadata, generation, and export manifests—only when implemented and connected.
- Preserve navigation from the AgentFabric homepage to each Operation landing page to its implemented wiki, console, and task pages under owner-namespaced routes (`/<operation_id>/...`), with links back to the Operation landing page and AgentFabric homepage.
- Retain owning Operation ExOps authority regardless of navigation, distinguish source implementation, planned surfaces, and observed execution throughout navigation, and keep status pages as explanatory or generated views of `PROJECT_STATE.md` rather than a second authored coordination ledger.

## Workflow, Build, and Verification

- Follow the root Git workflow: `Sites/_shared` integrates through `dev/structure`, an authorized `Sites/<operation_id>` change through its Operation stream.
- Build, check, test and serve with host Python 3.12+ standard library and `OperationKit/src` without Docker. `build_sites.py` resolves components from the repository root.
- Explicit full builds regenerate the hub (including its structure map) and unfrozen namespaces. Scoped builds leave frozen output unchanged. Use `build_sites.py --operation <id> --refreeze` only for an explicit owner-approved one-time regeneration of one frozen ID; add the legacy mark to its landing page and keep the ID frozen afterward.
- Checks verify published manifests, digests, links and local assets for the hub and selected namespaces (only the selected namespace in a scoped check). Compare regenerated output and run source-dependent adapter checks only for unfrozen namespaces. The published hub and map are snapshots; checks do not compare them with live repository topology.
- Allow a new surface only for an explicitly scoped, real implementation; never publish or advertise speculative placeholders.

## Serving, External Actions, and Reporting

- Serve only exact manifest-listed files on host loopback (`127.0.0.1`) using Python 3.12+ and OperationKit ExOps without requiring a Docker image; if a container is used, bind `0.0.0.0` only inside it and publish the port only to host loopback.
- Legacy publication is read-only and adds no Operation control ingress. Where the owner has authorized private-tailnet publication, Tailscale identity is the access boundary; no Funnel. Restart the static Sites server after a merge that changes a published manifest.
- Treat tailnet exposure as separately authorized with an explicit host; never activate Tailscale Serve, Funnel, or an Operation Owner/runtime as part of documentation or generation work, and restart only the static Sites server after publishing changed manifests.
- Follow the root `AGENTS.md` authorization rules for external Git and deployment actions (push, PR creation, merge, branch deletion, deployment); invoking `operation-wiki` or `sites-publish` never grants blanket external authorization.
- Verify browser behavior (search, keyboard navigation, narrow layouts, diagram controls, prose readability) when applicable, report build/check/test, static, browser, and runtime/publication evidence separately, and mark unrun checks and limits accurately.

## Skills

- `.agents/skills/operation-wiki/SKILL.md` (`operation-wiki`): deprecated; use only for an owner-approved one-time regeneration.
- `Sites/.agents/skills/sites-publish/SKILL.md` (`sites-publish`): local preview (`make -C Sites serve`), standalone server and container binding, restart, private-tailnet publication, and the `Sites/_shared` unit change procedure.
