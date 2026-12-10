# Environment ownership and Operation portability

The catalog's `architecture_contract` defines what moves with an Operation and what the host provides. Follow [OPERATION_RULES.md](OPERATION_RULES.md) for owner State and private bindings and [HOST_LAYOUT.md](HOST_LAYOUT.md) for default paths.

| To move or rebind | Ownership and responsibility |
|---|---|
| Operation definition and persistent State | The Operation carries code, configuration definitions, canonical and control State, outboxes, unresolved outcomes, resume identities and operative record pins. |
| Runtime, local endpoints and devices | Rebuild installations and caches; privately rebind credentials, devices and services. PIDs, sockets, container IDs and host-local leases are not portable State. |
| Host services | The host owns provisioning and trusted transport. Subsystems keep their own durable State under `States/System/<Subsystem>`; this grants no global Operation authority. |
| Vault | Independently governed durable knowledge; access and transfer need explicit decisions, not assumption from a reference. |

Quiesce the old writer before enabling a new one. Preserve unresolved markers and original fences; revalidate targets, policy and bindings before any effect. Actual import/export requires an owner-selected procedure and evidence. A directory copy is not a migration or recovery guarantee.

For `work`, shared Temporal history is separate from detachable State. Relocation needs drained execution or explicit reconnection to the current service, with one canonical writer. Host/disk recovery needs its own backup/restore evidence; see [EXECUTION_MODEL.md](EXECUTION_MODEL.md).

Move durable evidence to its owner before citing it. Owner-record retention is not blanket deletion permission for Vaults or historical evidence.
