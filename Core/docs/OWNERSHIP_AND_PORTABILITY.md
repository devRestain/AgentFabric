# Environment ownership and Operation portability

The catalog's `architecture_contract` defines Core as the portable AgentFabric environment and Operation Capsule contract layer and the Operation seed. Core is a directory of the AgentFabric monorepo and carries definitions, derived schemas, guidance, seed templates, and the standard-library tools that seed and verify Operations. Each instantiated component retains its own execution, state, and authority. Operations maintained outside the monorepo participate through the same contracts.

| Component | Logical owner | Default placement and responsibility |
|---|---|---|
| Operation definition | Operation | Code, configuration, identity, and domain contracts in Operations |
| Persistent Operation State | Operation | Detachable storage at States/Operations/<operation_id>; canonical state, durable control records, outboxes, unresolved outcomes, resume records, and exact pins |
| Runtime | Host | Reconstructable installation and dependencies under Runtimes |
| Shared services | Host | Installations under `Runtimes/<Subsystem>-runtime` from provisioning source in `Host/`; private credentials, endpoints, connections, and transport limits |
| Host/shared subsystem State | Explicit subsystem | States/System; no implicit global Operation or Graph authority |
| Vault | Independent governed owner | Durable knowledge under Vaults; separate transfer and access decisions |
| Temporary work | Repository development | Flexible drafts, experiments, intermediate algorithms, and reports under Tmp; never tracked or cited from tracked files |
| Sites | Respective Operation | One HTML directory of the monorepo; canonical presentation/wiki authoring at Sites/<operation_id>/_source; global hub, per-Operation landing and mandatory wiki; optional implemented usage/status/console; owner ExOps exports only, no canonical State or effects |
| OperationKit | Shared implementation maintainers | Optional reusable ExOps/wiki mechanisms in the monorepo; owner policy/adapters/content stay with each Operation; no package needed to read Core |

Sites changes follow the root AGENTS.md Git workflow. Domain code/specifications stay with each Operation. Builds read bounded references or owner exports and rewrite only the selected Operation, with hub regeneration separate. Push and merge are not automated orchestration.

Physical State placement does not transfer logical ownership. Moving an Operation conceptually carries its definition and persistent State, rebuilds Runtime, and rebinds secrets, local endpoints, devices, and shared services. Caches, PIDs, sockets, container IDs, and host-local leases/locks are reconstructable host artifacts. Preserve unresolved owner markers and their original fences until explicit reconciliation; prevent duplicate canonical writer activation. Preserve approval history and revalidate current targets, policy, and bindings before effects. Actual export/import requires an owner-selected implementation and evidence, not a folder-copy assumption.

Selected Temporal persistence is host-owned shared execution history with Operation-owned logical WorkRun identities. It is separate from the detachable domain/control State and is not included by copying an Operation State directory. Operation Workflows/Workers and exact bindings remain with the owner. Later relocation requires safely drained/quiescent execution or an explicit connection to the existing Temporal service; recovery from host/disk loss needs its own backup/restore evidence.

A shared Discord transport binds one distinct outbound bot identity per Operation. The host owns private tokens, connections, and transport rate limits. The Operation owns logical destinations, route/export policy, approved content, durable delivery intent, and outcomes. Approval-needed and resume-needed notices link to existing admitted Web/native controls. The transport remains outbound-only and does not acquire requester, human-decision, or canonical-state authority.

Host provisioning lives in the top-level `Host/` directory, outside the Core seed and its release identity. Its recipes, not a version table in the catalog, own exact dependency pins, prerequisites, commands and effects; see `Host/README.md`. Durable host-owned subsystem State lives under `States/System/<Subsystem>` and reconstructable installations under `Runtimes/<Subsystem>-runtime`. Installing host dependencies does not adopt an Operation or migrate existing owner State. Reading Core needs no tooling, and seeding or verifying an Operation needs only Python 3.12+.

Maintained README documents are Korean human orientation. AGENTS instructions describe directory functions and usage in English. PROJECT_STATE records English machine state at its declared owner scope. Seeded Operation documents begin unconfigured and unrun; they do not establish installation or adoption.

Use Tmp freely for non-Operation unfinished work and intermediate verification. Naming, nesting, formats, registration, per-folder documents/state, and prevalidation are not mandatory. Keep maintained Operation source, tests, configuration, and documents with their owner regardless of Git dirty status. Existing repository and container boundaries still apply. Promote accepted results to the maintained owner and keep throwaway experiments in Tmp and move any evidence a tracked file must cite to its owner.

Keep current guidance focused on maintained ownership and use. Remove superseded work orders and duplicate deployment inventory from the current path; keep current adoption evidence with the owner. Preserve historical evidence and exact artifacts required by active or unresolved pins without treating their completed implementation plans as new authority. The latest100/12-hour owner-record policy is not blanket deletion permission for drafts, Vaults, or historical evidence.
