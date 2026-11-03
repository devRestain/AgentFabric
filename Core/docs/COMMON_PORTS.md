# Common ports and retained State

`contracts/catalog.json:common_ports` defines the shared promises. A host chooses explicit owner/principal/resource/backend bindings; identity and authorization providers remain Operation-selected. A small explicit programmatic factory may compose the ports. Composition does not confer permissions or start execution.

An OwnerJournal records State with an explicit version, owner, Core digest, and revision. A cooperating filesystem implementation can commit with exact previous-byte compare-and-swap, atomic replacement, and fsync. An unknown State version or Core pin is rejected before mutation. An Operation may provide an explicit reviewed codec or migration; the seed never silently translates old State. Local filesystem evidence does not establish power-loss safety on another host or coordination with unrelated writers.

The retention policy keeps the latest 100 detailed history records by owner commit order. An unprocessed request expires after 12 hours, and deduplication lasts 12 hours. A shorter request deadline may be selected explicitly. Active operating State is not disposable history: preserve it or reject capacity before admitting more work. When detail is removed within the deduplication window, retain the minimum content digest and correlated receipt. A result whose execution is uncertain keeps only the identity, content digest, generation, and fence needed for reconciliation until the owner resolves it. Never evict an unresolved marker to satisfy a history limit or storage pressure.

An EffectExecutor receives a pinned owner intent with an effect ID, content digest, generation, and fencing token. Persist the intent before dispatch. Return definite success, definite failure, or `outcome_unknown`; query the exact intent after recovery before any retry. Lease expiry or a process restart cannot prove that the effect did not happen. A resolved result binds its exact digest to the original intent. Concrete provider execution and reconciliation belong to each Operation.

A ProcessLifecycle port starts only the owner-selected locked package and generation, drains before stopping when work remains, acknowledges observed termination, and recovers by observing the current generation. The seed provides the promises and record shapes; it has no process launcher.

A sending Operation's Transport submits a bounded authenticated envelope with a stable key and absolute expiry. A receiving Operation's ReceiverStore atomically commits content identity and the correlated admission receipt before acknowledging it. Same key and content replay the same receipt; changed effective content conflicts. Recovery reconstructs admission from the receiver-owned store. Uncertain delivery queries receiver admission before retry. Receiver admission does not prove domain evaluation, learning, promotion, or adoption.

The optional isolated development reference demonstrates these promises locally. Host-specific guarantees, provider calls, production identity, real inbox routing, and actual process behavior require the adopting Operation's implementation and evidence.

The HermesTrace Inbox slice supplies a local adopting receiver. It uses a separate HermesTrace owner journal extension for unreviewed candidates and their admission receipts, with capacity rejection instead of eviction. HermesTraceHub Markdown is rebuilt from this State after admission. This local path does not establish network delivery, review, or institutional publication.

`WorkExecution` and `WorkControl` reference the catalog's single execution policy. They connect existing Graph, evaluation, HumanAction, OwnerJournal, and EffectExecutor promises to WorkSpec/WorkRun, immutable segments, and received-versus-applied steering. These are contract promises rather than new implementations in the reference composition factory. See EXECUTION_MODEL.md for the selected Temporal ownership and adoption boundary.

The common ExOps responsibilities are defined by `contracts/catalog.json:exops_gateway_contract` and explained in `EXOPS_GATEWAY.md`. They bind direct Web/CLI ingress to the owning Operation's existing work, HumanAction, steering, journal and export ports. A host client carries an admitted dispatch or permitted view; it does not gain an owner store or InterOps requester identity.

## Cancellation observations

`contracts/catalog.json:experience_policy.cancellation` defines the `cancellation` category with the existing `aborted` lifecycle outcome. Its source is a safely applied owner CANCEL, not a received command, stopped process, Worker outage, native Activity cancellation, unknown effect, or inferred rollback. It says nothing about acceptance criteria passing.

Before observing it, the producer must resolve the same owner's committed WorkSpec, previous WorkRun, applied cancel SteeringDirective, admitted HumanAction decision, successful control ExecutionReceipt, and terminal cancelled WorkRun. Validate existing WorkControl relationships first. The receipt result digest must equal the exact cancelled WorkRun digest; application closes exactly the next run and control revisions under the same generation and fence. Both run snapshots have no unresolved effects, and the terminal snapshot has no pending action or active Graph. A label or minimized evidence object is not admission authority.

Retain the existing `ArtifactReference` to exact owner evidence in the committed source event, and bind `source_run_id` to that WorkRun and `source_instance_id` to its producer instance. Use one stable logical source identity per owner instance, WorkRun, directive, and applied run revision across retries and reconstruction. The owner event's existing `source_record` preserves revision/digest provenance before extraction; do not rewrite historical records to create a new signal or embed a second proof protocol in candidates. Preserve source classification and authorized evidence export availability. Unavailable journal evidence remains unavailable and is not promoted into an exportable candidate reference; no candidate pointer grants source access.

Existing classifications, eligibility/redaction, candidate/outbox bounds, and delivery acknowledgement boundaries still apply. Core adoption selects a new exact release/schema/digest; it does not migrate an Operation's live owner State. Old pins must reject new source bindings until a separately authorized exact migration or reconstruction against the preserved old release.

## Host services and logical persistence

Operation-owned port policy and durable intent may use a host-owned shared transport adapter. Shared Discord credentials/connections/rate limits belong to Services; destination policy, export decisions, persistent delivery intent, and outcomes remain with the Operation. The existing abstract outbound ports do not implement that host service.

OwnerJournal persists detachable Operation State rather than reconstructable Runtime. Apply latest-100 and 12-hour retention to the contracted records, retain unresolved effect markers until owner reconciliation, and avoid applying those limits to arbitrary Tmp drafts. Host-binding and migration responsibilities are defined in OWNERSHIP_AND_PORTABILITY.md without adding transfer wire schemas.
