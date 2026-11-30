# Feasibility observations, 2026-11-30

Prototype spikes run before ProductForge was seeded, on host `Kyusnotebook`
(x86_64 WSL2). The prototype code is not part of this Operation; the facts below
were observed by the orchestrating agent from command output, Temporal
histories and run files. They support the runtime decisions in
[../../SPEC.md](../../SPEC.md); they are not evidence that ProductForge runs.

## Versions

hc 0.1.21; Hermes Agent v0.23.5; agy 1.5.20; codex-cli 0.172.0; Claude Code
2.1.332; temporal CLI 1.10.1; `temporalio-langgraph` 1.0.0 resolving
`temporalio` 1.37.0, `langgraph` 1.2.24, `langchain-core` 1.8.5; Host Temporal
Server 1.31.3 with PostgreSQL 16.14 on `linux/amd64`.

## Interactive provider status under hc

agy, codex (`--no-daemon`) and claude, each started as an interactive hc
terminal, reported OSC 7501 `idle`, `working` and `done` over two turns and woke
`hc wait` with `reason: status`; each wrote the requested result file. agy
reported `blocked` with kind `permission` on the first launch in a new folder.

## spec_round prototype on a temporal dev server

A four-node `StateGraph` (`draft` agy, `find_issues` codex, `revise` agy,
`review` claude) with Activity nodes driving interactive panes completed two
workflows. Killing the Worker during `find_issues` left the pane alive; after
restart the retried Activity adopted the pane's result, launched no duplicate
pane and the workflow completed. Histories showed zero workflow task failures;
13 routing, outbox and replay tests passed.

## spec_round prototype on Host Temporal (PostgreSQL)

On a disposable Host-provisioned stack three workflows completed (131 history
events each, zero workflow task failures, 21 provider activities each):
a happy run that looped `fail` to `budget_exhausted` with live model output, a
Worker kill during `revise`, and a Temporal service stop and start of about 14
seconds during a provider node, after which the Worker reconnected and the
workflow completed. 42 notices carried stable IDs with no duplicates; 15 tests
passed; all three histories replayed without error. Not exercised live:
reattaching to a still-working pane after a Worker crash, outages longer than
the heartbeat timeout, and the `ready_for_approval` and `needs_human` endings.

## Hermes Agent with hc

With Hermes' default `busy_input_mode: interrupt`, hc child notes and
`hc send` reports typed into a busy Hermes redirected the current turn and cut
running tool calls; a report could arrive both as an `hc wait` return and as
typed input. Launching children with `--no-notify` and collecting them with
`hc wait` plus result files produced no interruption, duplicate or stray note.
Other observations: a 0.25-second hold on pasted input, a draft concatenated
with an incoming note, `blocked` status kept after a clarify answer until the
turn ended, `hc send` wrapping slash commands so they are not recognized, and
`reported` staying true after Hermes exited to the shell.
