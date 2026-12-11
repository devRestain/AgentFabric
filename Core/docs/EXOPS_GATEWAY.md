# External Operations Gateway

This guide applies to the optional `exops` profile, especially its `gateway` role. `contracts/catalog.json:exops_gateway_contract` defines direct human and external-client ingress, owner-controlled observation and permitted outbound exports. Foreign Operation requests enter through the separate `interop` boundary. See [OPERATION_RULES.md](OPERATION_RULES.md) for common rules and role selection.

## Ingress and durable control

Web, CLI and native clients reuse one owner admission and journal. The owner chooses clients, bind address, exposure, audience and authentication. A trusted startup actor and loopback are possible local defaults, not universal requirements. Cross-origin access requires explicit configuration, cookie/session modes require CSRF protection, and caller-supplied proxy headers are not trusted identity.

When exposing `work` controls, reuse WorkSpec/WorkRun, HumanAction, steering, and existing effect records rather than defining a second authority. Bind the stable action ID to the trusted actor, exact owner/work/run target, action, revision, generation and expiry. Persist the admission receipt and dispatch intent before acknowledging. Same ID and digest return the original receipt; changed digest conflicts. Outages leave accepted commands pending. Recheck current authority and target at a safe boundary and record the correlated effect receipt and owner revision on application. See [EXECUTION_MODEL.md](EXECUTION_MODEL.md) for native Work delivery.

## Observation and notices

Each export binds audience, destination, surface generation, observation time, expiry and permitted evidence references. A passive status view cannot dispatch work or accept human decisions. A disconnected stream or failed runtime query is a stale or unavailable observation, not a domain outcome.

The `notify` role checks current export and route policy before recording a durable delivery intent. A changed destination or audience generation fences queued bytes. Host transport binds a distinct outbound identity per Operation and owns its credentials, connections and rate limits. Reconcile ambiguous delivery under the same notice identity rather than reposting blindly. A notification or interaction with it is not an admitted decision.

Core defines the boundary, not an implementation or deployment inventory. Host provisioning and reusable adapters are optional and outside Core; policy, decisions, records and evidence of delivery stay with the adopting Operation.
