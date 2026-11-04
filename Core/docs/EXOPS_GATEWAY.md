# ExOps Gateway common contract

`contracts/catalog.json:exops_gateway_contract` is normative. ExOps is one boundary inside each Operation for direct human and authorized external-client work. It accepts Web and CLI intent, reads owner-controlled status/evidence, and supplies admitted exports to host transports. InterOps is the separate Operation-to-Operation boundary.

```mermaid
flowchart LR
  U[User CLI] --> X[Operation ExOps]
  W[Operation loopback HTML and JavaScript] --> X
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

Each Operation keeps HTML and JavaScript status/administration source under `frontend/` and serves it through its own loopback backend. The backend binds loopback, automatically validates Host and Origin, accepts JSON-only mutations, and grants no cross-origin permissions. A trusted startup owner actor maps to current owner policy; a login, account, session, or manually copied token is not required. Caller-supplied proxy identity headers confer no authority. Exact action targets and revisions still pass ExOps checks. Remote or multi-user exposure is outside this selected boundary and needs separate adoption.

Each owner export binds audience, destination and surface generation, observation time, expiry and allowed evidence references. Status shows progress, pending human actions, and outcomes, distinguishing received, applied, and unknown. Kanban has only read routes and consumes such an export; it does not mount owner State, dispatch Workers, or accept approvals. A disconnected stream or failed runtime Query is displayed as stale/unavailable independently from recorded domain progress. KnowledgeOS document workflows stay in native Obsidian; its Web surface is status and administration.

Discord delivery starts with an Operation-owned durable intent and a fresh export/route policy check. Each Operation uses one distinct outbound bot identity, privately bound by the host. Host transport owns the bot token, connection and rate-limit response; the Operation records the outcome in its existing journal/outbox. Approval-needed and resume-needed notices link to existing admitted owner Web/native controls. A successful Discord message, reaction, button, link visit, or read never applies a human decision. On ambiguous send outcomes, the owner reconciles the same notice instead of blind reposting. Destination or audience generation changes fence queued bytes.

## Adoption boundary

The static Core contract defines responsibilities and exact release identity, not a global implementation/deployment inventory. `Services/clients/` supplies host transport source. Each adopting Operation provides its own ExOps backend, current authorization callbacks, durable journals, exact Workflow methods, and export broker. Current adoption, credentials, bot destinations, external delivery, native Worker recovery, and device behavior require owner-scoped evidence. Optional host bootstrap installs selected pinned dependencies separately; it does not establish any of those guarantees.
