# Core release notes

## Core 1.15.0 — `experience` 1.3.0

Git mailbox content no longer names Hermes conversation originals as a
separate exclusion, because Hermes is retired. A conversation excerpt follows
the same rules as any other text: `public` or `internal` only, redacted before
it is sent, complete within the payload bound and never published raw to the
hub. `confidential` and `restricted` content stays excluded, which still covers
the preserved Hermes records. This relaxes one rule, so the profile takes a
minor bump. Record shapes, limits and adoption ranges are unchanged.

## Core 1.14.0 — `kernel` 1.3.0

`host_layout.operation_paths` adds the optional `pages` location, `Sites/<operation_id>`, and names the default runtime `Runtimes/<operation_id>` without the former `-runtime` suffix. An installed runtime at the former path keeps working through its private configuration until its owner moves it. The seeded Operation `AGENTS.md` lists related locations and the only writer of each. Record shapes are unchanged.

## Core 1.13.0 — `kernel` 1.2.0

Retire the unused legacy `sites` profile and its registration, linkage and
routing rules. Sites is an optional monorepo component outside the seed;
OperationKit no longer owns wiki rendering. `compat` requires a kernel minor
for the catalog wording changes. Record shapes, meanings and adoption ranges
are unchanged. No checked-out Operation declared `sites`.

## Core 1.12.0 — `interop` 1.4.0

Git mailbox instances on a machine may share an SSH transport identity.
Host-side signed-commit checks are optional; local verification of the pinned
owner-signed genesis and each stream's signer authority is unchanged. The
minor bump reflects `compat`'s requirement for binding policy changes. Record
shapes, adoption ranges, and the effective-request digest projection are unchanged.

## Core 1.11.0 — `interop` 1.3.0

One Git mailbox repository can now host independent producer and hub refs
from a common owner-signed root. Each stream pins its exact ref and logical
`repo_id`; shared-layout result slots hash that ID with the source path,
not the path alone. The shared layout requires an explicitly pinned codec
that supports it. Default-ref mailboxes keep their existing IDs, slots and
codec rules. Record shapes, direct bindings and their effective-request
digest projection, adoption ranges, and the `experience` profile are unchanged.

## Core 1.10.3 — `interop` 1.2.2

The `interop` patch states that a quarantined mailbox commit's signature,
paths, changes and data limits are not enforced and cannot halt, matching
the existing rule that its additions are never accepted. Record shapes,
adoption ranges and the effective-request digest projection are unchanged.

## Core 1.10.2 — `interop` 1.2.1 and `experience` 1.2.1

The `interop` patch clarifies SSH-only commit signatures, owner quarantine on
linear history, nonempty data commits, and commit-level frame limits versus
per-item payload limits. The `experience` patch clarifies the one-to-one
pairing of inline evidence and artifact references. Valid records, schema
constraints, and adoption ranges are unchanged.

## Core 1.10.0 — `interop` 1.2.0 and `experience` 1.2.0

These minor releases add the draft Git mailbox binding, optional inline
candidate content, and draft result and capability-distribution records.
Existing direct lanes keep their routes and bounds despite the wider envelope
schema. Existing record meanings, adoption ranges, the effective-request digest
projection, and the semantic bundle are unchanged. This release does not adopt
the binding in any Operation.

## Core 1.8.3 — `interop` 1.1.2

The `interop` patch states that a receiver may accept earlier patch as well as
minor versions of the current major whose schemas it still installs. Record
shapes, adoption ranges and the effective-request digest projection are
unchanged.

## Core 1.8.2 — `interop` 1.1.1 and `experience` 1.1.1

The `interop` patch clarifies marker checks, per-binding acceptance of installed
same-major minors and the owner-only path after a definite refusal. The
`experience` patch clarifies per-binding receipt codecs, query-only recovery
for unknown deliveries and replay of retained receipts before version checks.
Record shapes, adoption ranges and the effective-request digest projection are
unchanged.

## Core 1.8.0 — `interop` 1.1.0 and `experience` 1.1.0

Both profiles take additive minor bumps for exact delivery schema markers.
Existing records, adoption ranges, and the effective-request digest projection
are unchanged. Core owns `payload_schema_version` as a release pin, like the
adjacent version pins; it names the payload's profile, not the envelope's.
See [Common ports](../docs/COMMON_PORTS.md#interop-and-experience-transport-and-receipt)
for binding guidance.

## Core 1.6.0 — `work` 3.1.0

KnowledgeOS and ProductForge now declare `^3.0`. The minor bump removes major
2 from `previous_majors`, so `^2.x` adoption ranges are no longer accepted.
The major 3 record shapes and execution rules are unchanged. Retained major 2
records are for offline inspection with the frozen major 2 contracts from Git
history, not for replay or automatic migration.

## Core 1.5.0 — `work` 3.0.0

Work graphs now use series-parallel branches compiled to LangGraph subgraphs.
This is a breaking change: overlapping fan-outs accepted by work 2 are no
longer valid, and executing graphs pin AgentFabric compile rules `1.0.0`.
A failed nested join with neither a `failure` nor an `always` edge now
propagates the failure to the enclosing branch’s closing join; work 2 failed
the entire GraphRun. See the [execution guide](../docs/EXECUTION_MODEL.md)
for the new model.

An engine-scoped minor was rejected: it would preserve the work 2 rules for
`deterministic_graph` alongside the new rules for `temporal_langgraph`. The
owner wants one execution rule set, and ProductForge is the only Operation
executing work 2 graphs.

`previous_majors: [2]` keeps the existing `^2.0` declarations of KnowledgeOS
and ProductForge valid until they migrate. This release does not migrate either
runtime or its records.
