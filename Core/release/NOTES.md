# Core release notes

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
