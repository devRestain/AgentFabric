# Environment ownership and Operation portability

The catalog's `architecture_contract` defines Core as the portable static AgentFabric environment and Operation Capsule contract layer. Core carries definitions, derived schemas, guidance, and adopted document starters. Each instantiated component retains its own execution, state, and authority.

| Component | Logical owner | Default placement and responsibility |
|---|---|---|
| Operation definition | Operation | Code, configuration, identity, and domain contracts in Operations |
| Persistent Operation State | Operation | Detachable storage at States/Operations/<operation_id>; canonical state, durable control records, outboxes, unresolved outcomes, resume records, and exact pins |
| Runtime | Host | Reconstructable installation and dependencies under Runtimes |
| Shared services | Host | Service execution under Services; private credentials, endpoints, connections, and transport limits |
| Host/shared subsystem State | Explicit subsystem | States/System; no implicit global Operation or Graph authority |
| Vault | Independent governed owner | Durable knowledge under Vaults; separate transfer and access decisions |
| Temporary work | Workspace development | Flexible drafts, experiments, intermediate algorithms, reports, and optional reference mechanisms under Tmp |
| Sites | Respective Operation | One sibling HTML Git monorepo; canonical presentation/wiki authoring at Sites/<operation_id>/_source; global hub, per-Operation landing and mandatory wiki; optional implemented usage/status/console; owner ExOps exports only, no canonical State or effects |
| OperationKit | Shared implementation maintainers | Optional sibling reusable ExOps/wiki mechanisms; owner policy/adapters/content stay with each Operation; no package needed to read Core |

Sites collaboration uses Operation-specific branches and independent Git worktrees followed by GitHub PR review/merge. Domain code/specifications stay with each Operation. Resolve bounded references/exports with an explicit Fabric root so builds work from arbitrary Sites worktrees; build only the selected Operation, with hub regeneration separate. Remote configuration, push and merge are user-managed, not automated orchestration.

Physical State placement does not transfer logical ownership. Moving an Operation conceptually carries its definition and persistent State, rebuilds Runtime, and rebinds secrets, local endpoints, devices, and shared services. Caches, PIDs, sockets, container IDs, and host-local leases/locks are reconstructable host artifacts. Preserve unresolved owner markers and their original fences until explicit reconciliation; prevent duplicate canonical writer activation. Preserve approval history and revalidate current targets, policy, and bindings before effects. Actual export/import requires an owner-selected implementation and evidence, not a folder-copy assumption.

Selected Temporal persistence is host-owned shared execution history with Operation-owned logical WorkRun identities. It is separate from the detachable domain/control State and is not included by copying an Operation State directory. Operation Workflows/Workers and exact bindings remain with the owner. Later relocation requires safely drained/quiescent execution or an explicit connection to the existing Temporal service; recovery from host/disk loss needs its own backup/restore evidence.

A shared Discord transport binds one distinct outbound bot identity per Operation. The host owns private tokens, connections, and transport rate limits. The Operation owns logical destinations, route/export policy, approved content, durable delivery intent, and outcomes. Approval-needed and resume-needed notices link to existing admitted Web/native controls. The transport remains outbound-only and does not acquire requester, human-decision, or canonical-state authority.

The optional `bootstrap-host.sh` helper prepares explicitly selected host-owned Temporal/PostgreSQL and directory-scoped Hermes dependencies from pinned recipes under `bootstrap/`. Those assets, not a second version table in the catalog, own exact dependency pins. Durable host-owned Temporal database/credentials live under `States/System/Temporal`; Hermes home/profile live under `States/System/Hermes`. Reconstructable Hermes tools/caches remain under `Runtimes/Hermes-runtime`. Installation does not start services, select an Operation adoption, migrate existing owner State, transfer existing credentials, or modify the global shell. Reading/adopting Core needs no Python, Docker, account, or running service; the helper has its own prerequisites. The separate `setup-host.sh` and executable host layout 1.0.0 remain unchanged. See [HOST_LAYOUT.md](HOST_LAYOUT.md) for commands and effects.

Maintained README documents are Korean human orientation. AGENTS instructions describe directory functions and usage in English. PROJECT_STATE records English machine state at its declared owner scope. Operation starters begin unconfigured and unrun; they do not establish installation or adoption.

Use Tmp freely for non-Operation unfinished work and intermediate verification. Naming, nesting, formats, registration, per-folder documents/state, and prevalidation are not mandatory. Keep maintained Operation source, tests, configuration, and documents with their owner regardless of Git dirty status. Existing workspace/container boundaries still apply. Promote accepted results to the maintained owner and leave useful experiments and evidence in Tmp.

Keep current guidance focused on maintained ownership and use. Remove superseded work orders and duplicate deployment inventory from the current path; keep current adoption evidence with the owner. Preserve historical evidence and exact artifacts required by active or unresolved pins without treating their completed implementation plans as new authority. The latest100/12-hour owner-record policy is not blanket deletion permission for drafts, Vaults, or historical evidence.
