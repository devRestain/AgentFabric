# Seed Adoption Guidance

## Definition and contents

- Use this directory for explanations that help an agent adopt the Core seed.
- Use `HOST_LAYOUT.md` for the monorepo directory layout.
- Use `OWNERSHIP_AND_PORTABILITY.md` for detachable owner State, host Runtime, shared services, independent Vaults, and portability.
- Use `OPERATION_AUTHORING.md` for domain ownership, Capsule responsibilities, and progressive implementation.
- Use `OPERATION_STATE.md` for the minimal document-role model and existing project_state_v1 grammar, without adding parallel coordination ledgers or runtime State authority.
- Use `COMMON_PORTS.md` for adapter seams, retained State, durable admission, and recovery promises.
- Use `EXECUTION_MODEL.md` for Work contracts, bounded Manager composition, independent evaluation, safe control, and Operation-owned Temporal adoption.
- Use `EXOPS_GATEWAY.md` for the common owner ExOps interface, durable command seam, and host surface/export boundary.
- Keep these guides flat; add a subdirectory only for a distinct audience or authoring workflow.

## Use the guidance

- Select the guide for the current adoption task and follow its references to authoritative catalog sections.
- Resolve private host configuration separately from public protocol records.
- Assign concrete implementation choices to the owning Operation and record evidence at that boundary.
- Distinguish setup instructions and static examples from observations of an installed or deployed system.
- Keep host provisioning instructions in the top-level `Host/`, not in these guides.
- Explain the mandatory Sites wiki and optional implemented usage/status/console without turning presentation into State/effect authority.
- Describe the selected local-upstream/Tailscale Serve private-tailnet profile plainly; do not mandate extra login/token machinery or enable Funnel/external exposure.

## Write explanations

- Explain how to apply a contract without defining a competing policy or version table.
- Keep examples portable and make their required owner decisions explicit.
- Update affected explanations when the catalog changes and preserve historical implementation evidence outside this directory.
- Keep local verification reports and deferred development tasks outside the adoption guides.

## Apply the environment model

- Refer Operation authors to `tools/seed.py` and `templates/` without making host provisioning a Core adoption prerequisite.

## Skills

- `Core/.agents/skills/core-release/SKILL.md` (`core-release`): read before changing any guide here; every byte in this directory is release payload.
- `Core/.agents/skills/project-state/SKILL.md` (`project-state`): read for the concrete `project_state_v1` grammar, evidence and validation behind `OPERATION_STATE.md`.
- `Core/.agents/skills/operation-seed/SKILL.md` (`operation-seed`): read for creating and adapting an Operation from the seed that `OPERATION_AUTHORING.md` describes.
