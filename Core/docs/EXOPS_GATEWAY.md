# ExOps Gateway common contract

`contracts/catalog.json:exops_gateway_contract` is normative. ExOps is one boundary inside each Operation for direct human and authorized external-client work. It accepts Web and CLI intent, reads owner-controlled status/evidence, and supplies admitted exports to host transports. InterOps is the separate Operation-to-Operation boundary.

```mermaid
flowchart LR
  U[User CLI] --> X[Operation ExOps]
  W[Optional Operation Web surface] --> X
  X --> P[Owner identity and policy]
  P --> D[Director admission or HumanAction and steering]
  D --> J[Owner command and effect journal]
  J --> T[Scoped Temporal client]
  T --> R[Operation Workflow and Worker]
  J --> V[Owner status and export policy]
  V --> K[Read only Kanban]
  V --> N[Host Discord transport]
```

## Operation interface

An adopting Operation implements `submit_work`, `submit_human_action`, `submit_steering`, `read_work`, `export_projection`, `queue_notice`, and `record_delivery` against one owner authority. These are responsibilities, not a second wire record family. Reuse WorkSpec/WorkRun, HumanActionRequest/Response, SteeringDirective, ExecutionIntent/Receipt/RecoveryMarker, StatusSnapshot, and evidence references. A Web handler and CLI command call the same admission path. A foreign Operation request still enters the target InterOps Gateway under its requester rules.

New work passes Director admission before dispatch. Commands bind a trusted actor, exact owner/work/run/action target, accepted revision, generation, expiry and stable action ID. ExOps persists the owner admission receipt and dispatch intent before acknowledging receipt. A same-ID/same-digest replay returns the prior receipt; a changed digest conflicts. Worker or Service downtime leaves an accepted command pending. Application rechecks current authority and target at a safe boundary and records a correlated effect receipt and owner revision. `received`, `accepted human decision`, and `applied` are different states. An uncertain external effect remains unresolved until the owner reconciles it.

The Operation may use a scoped Temporal Client for a fixed Workflow type, task queue and namespace. Its owner journal is not atomically committed with Temporal history. Workflow ID and Update ID preserve logical identity; Query only observes runtime state, Signal carries admitted asynchronous events, and Update returns an application result when the Operation Workflow implements it. Temporal task queue and namespace names do not prove authorization. Workflow/Worker code and domain effects stay with the Operation.

## Surface exports

Each owner explicitly selects ingress, bind address, exposure, authentication, and audience. Safe local defaults may use loopback and a trusted startup actor; they are not universal no-login or loopback requirements. Never silently bind publicly or activate Internet access. Automatically enforce Host allowlists, Origin policy, JSON-only API mutations, and mode-appropriate CSRF protection (including session/cookie modes). Cross-origin permissions require explicit owner configuration. Authentication and trusted proxy identity require a declared trust boundary and never replace current owner authorization. Caller-supplied proxy headers confer no authority. Exact action targets, expiry, revisions and replay fences still pass ExOps checks.

The selected Sites host profile is straightforward: a local upstream on the server, published by Tailscale Serve to the private tailnet only. Tailscale supplies the access boundary; no extra login/token framework is mandated. Owner export/action authorization remains required. This profile does not use Funnel or automatically activate external exposure; configuration is not evidence that Serve is running.

The sibling `Sites/` single HTML monorepo has the AgentFabric hub at `/`, each Operation landing at `/<operation_id>/`, and a mandatory beginner-friendly technical wiki at `/<operation_id>/wiki/`. Each Operation owns its content and presentation. Its wiki explains purpose, source map, inputs/processing/outputs, source/specification references, actual versus planned behavior, and accessible visuals. Usage/status/console are optional and linked only when implemented. Sites consumes owner-ExOps-authorized exports, never raw State/Vault mounts; presentation has no canonical State or effect authority. Controls, if offered, return to owner admission.

Canonical wiki and presentation authoring is `Sites/<operation_id>/_source`; domain source/specifications remain with the Operation. Work in an Operation-specific branch and independent Sites Git worktree, build that Operation, and merge through a GitHub PR. An explicit Fabric root resolves bounded source/spec references or approved exports from any worktree location. Operation builds change only that site's output; global hub regeneration is separate. Do not automate remote configuration, push or merge, or add another orchestrator.

Each owner export binds audience, destination, surface generation, observation time, expiry and permitted evidence references. Status, when offered, distinguishes progress, pending human actions and received/applied/unknown outcomes. Kanban is read-only and cannot dispatch Workers or approve actions. Disconnected streams and failed runtime Queries are stale/unavailable observations, not new domain outcomes. Native clients remain owner-selected.

Discord delivery starts with an Operation-owned durable intent and a fresh export/route policy check. Each Operation uses one distinct outbound bot identity, privately bound by the host. Host transport owns the bot token, connection and rate-limit response; the Operation records the outcome in its existing journal/outbox. Approval-needed and resume-needed notices link to existing admitted owner Web/native controls. A successful Discord message, reaction, button, link visit, or read never applies a human decision. On ambiguous send outcomes, the owner reconciles the same notice instead of blind reposting. Destination or audience generation changes fence queued bytes.

## Adoption boundary

The static Core contract defines responsibilities and exact release identity, not a global implementation/deployment inventory. Optional sibling `OperationKit/` owns reusable ExOps/wiki implementation; no package is required to read Core. Each Operation retains policy, domain adapters, content, adoption, durable journals and export admission. `Services/clients/` supplies host transport source. Credentials, destinations, external delivery, native recovery and device behavior require owner-scoped evidence. Host bootstrap neither adopts a package nor establishes these guarantees.
