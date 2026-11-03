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

Physical State placement does not transfer logical ownership. Moving an Operation conceptually carries its definition and persistent State, rebuilds Runtime, and rebinds secrets, local endpoints, devices, and shared services. Caches, PIDs, sockets, container IDs, and host-local leases/locks are reconstructable host artifacts. Preserve unresolved owner markers and their original fences until explicit reconciliation; prevent duplicate canonical writer activation. Preserve approval history and revalidate current targets, policy, and bindings before effects. This guide defines responsibilities; export/import execution is deferred.

Selected Temporal persistence is host-owned shared execution history with Operation-owned logical WorkRun identities. It is separate from the detachable domain/control State and is not included by copying an Operation State directory. Operation Workflows/Workers and exact bindings remain with the owner. Later relocation requires safely drained/quiescent execution or an explicit connection to the existing Temporal service; recovery from host/disk loss needs its own backup/restore evidence.

A shared Discord service owns client credentials, connections, and transport rate limits. The Operation owns logical destinations, route/export policy, approved content, durable delivery intent, and outcomes. The service remains outbound-only and does not acquire requester, human-decision, or canonical-state authority.

Bootstrap is the abstract low-priority capability to prepare an AgentFabric landing environment on another host from Core contracts. Its implementation starts when another host is actually needed. The existing optional setup helper and executable host layout 1.0.0 retain their current behavior.

Maintained README documents are Korean human orientation. AGENTS instructions describe directory functions and usage in English. PROJECT_STATE records English machine state at its declared owner scope. Operation starters begin unconfigured and unrun; they do not establish installation or adoption.

Use Tmp freely for non-Operation unfinished work and intermediate verification. Naming, nesting, formats, registration, per-folder documents/state, and prevalidation are not mandatory. Keep maintained Operation source, tests, configuration, and documents with their owner regardless of Git dirty status. Existing workspace/container boundaries still apply. Promote accepted results to the maintained owner and leave useful experiments and evidence in Tmp.
