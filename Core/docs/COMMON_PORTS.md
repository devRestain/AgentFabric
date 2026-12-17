# Common ports and retained State

The `kernel` profile defines the common ownership and persistence seams in `contracts/catalog.json:common_ports`. The `interop`, `experience` and `work` profiles each add ports described below. Operations implement the ports they use; Core supplies no runtime adapters. See [OPERATION_RULES.md](OPERATION_RULES.md) for shared admission and ownership rules.

## Kernel: composition, journal and lifecycle

Compose an Operation with explicit identity, policy, journal and handler dependencies. Host bindings resolve logical resources through private trusted configuration; composition grants no permission and starts nothing.

`OwnerJournal` commits against the exact previous bytes using atomic replacement and fsync. Check owner, revision, State version and Core digest before mutation; migration needs an explicit owner codec or procedure. A local filesystem test proves neither remote power-loss safety nor coordination with unrelated writers.

Keep the latest 100 detailed history records by owner commit order. Unprocessed requests expire after 12 hours by default; deduplication lasts 12 hours, retaining at least the receipt and content digest when detail is evicted. Preserve active State or reject new admissions at capacity. Retain unresolved effect identity, digest, generation and fence until the owner reconciles them; expiry never proves an effect failed.

`ProcessLifecycle` starts only the owner-selected locked package and generation, drains in-flight work before stop, acknowledges observed termination, and recovers by observing the current generation without an implicit restart.

## Interop and experience: transport and receipt

On the direct lanes, `Transport` submits with a stable key and absolute expiry. The stable `envelope` binding carries the full `InterOpsEnvelope` over authenticated framing. The draft `compact-http` binding carries a signed subset over owner loopback HTTP: the recipient checks sender identity and a per-peer HMAC-SHA256 over canonical `{method, route, body}`, then maps fields per `interop_policy.bindings`. Neither binding replaces recipient policy or payload validation. Query receiver admission before retrying uncertain direct delivery.

For the draft `git-mailbox` binding, follow [the catalog](../contracts/catalog.json)'s `interop_policy.bindings.git-mailbox`, `interop_policy.experience_delivery_mailbox` and `experience_policy.mailbox`. Schema validation alone does not check the binding.

For versioned Experience delivery over `envelope`, configure the receiver's accepted payload versions and the sender's accepted receipt versions on the binding; do not infer them from Core adoption ranges. Follow [the catalog](../contracts/catalog.json)'s `interop_policy.experience_delivery` for marker validation and `experience_policy.delivery_versioning` for queue recovery.

`ReceiverStore` atomically commits candidate identity, content digest and correlated receipt. Same key and content replay the receipt; changed effective content conflicts. Recover from the durable receiver store, and reject new admissions at capacity rather than evicting unreviewed candidates. Review, promotion and consumer adoption are separate decisions.

For a cancellation candidate, use only a safely applied owner CANCEL. Validate the same owner's committed WorkSpec, prior WorkRun, applied SteeringDirective, admitted HumanAction decision, successful control ExecutionReceipt and terminal cancelled WorkRun. The receipt must name the exact terminal digest; revisions advance by one under the same generation and fence. Both snapshots have no unresolved effect, and the terminal snapshot has no active Graph or pending action. A stopped process, received command or unknown outcome is not a cancellation observation or proof of acceptance.

Use the owner `ArtifactReference` and exact source-record revision and digest in the source event. Keep one source identity per owner instance, WorkRun, directive and applied revision. Preserve evidence classification and export availability; do not reconstruct proof from a label or turn missing evidence into an exportable reference.

## Work: control, execution and effects

`WorkControl` and `WorkExecution` connect immutable segments and owner admission to the execution policy in [EXECUTION_MODEL.md](EXECUTION_MODEL.md). `EffectExecutor` dispatches only a persisted intent with effect ID, content digest, generation and fencing token. Return definite success, definite failure or `outcome_unknown`. Query the exact intent before retrying; a lease expiry or restart proves nothing about completion. A resolved result binds its digest to the original intent.
