---
name: knowledgeos-dev
description: Develop KnowledgeOS behavior in Operations/KnowledgeOS — one delivery-order capability slice end to end with spec, acceptance tests, docs/CAPABILITY_TRACE.md, the containerized make targets (image-build, test, trace-check, lock, state-check), PROJECT_STATE.md evidence kinds, and pre-handoff checks. Use when changing KnowledgeOS source, specs, tests, the trace, dependencies, Ontology or its ledger.
---

# KnowledgeOS Development

`Operations/KnowledgeOS/AGENTS.md` (and the AGENTS in `docs/`, `scripts/`,
`Ontology/`) own the rules: spec precedence, spec-with-behavior, acceptance
examples as tests, tool pins, the single ledger, evidence separation. The root
`AGENTS.md` and `branch-flow` own Git.
This skill is the procedure and grants no authority: it never installs, starts
the Owner, deploys a plugin, touches a device or calls a real model. Those are
owner-authorized (`knowledgeos-owner`, `knowledgeos-obsidian`).

Run every command from `Operations/KnowledgeOS/` of the worktree that holds the
change. The Makefile derives `REPO_ROOT` as `../..`, so a task worktree mounts
itself into the test container.

## Targets

| Target | Does | Notes |
|---|---|---|
| `make image-build` | Builds `agentfabric-knowledgeos-dev:py3.12.8-uv0.8.14` (override `KNOWLEDGEOS_DEV_IMAGE`) from a tar of `Dockerfile`, `pyproject.toml`, `uv.lock` and `OperationKit/` | Run on a new machine and after any of those change. Needs Docker and network (base images; Temporal CLI 1.5.1 archive, checksum-verified). The image tag is machine-wide: a build from one worktree replaces the image every worktree uses. |
| `make image-id` | Prints the image ID | For evidence. |
| `make test [TESTS="…"]` | `python -m pytest -n auto` in the container | `TESTS` is space-separated node IDs or paths relative to `Operations/KnowledgeOS/` (`TESTS="tests/test_c2_standardize.py tests/test_c3_search.py::test_SRC_1_…"`); empty runs all of `tests/`. Container: no network, read-only root and read-only mounts of `Operations/KnowledgeOS`, `OperationKit`, `Core` and the `Host/notify` recipe; all capabilities dropped; `/tmp` tmpfs; `Vaults/KnowledgeHub/99_System` mounted read-only as `KNOWLEDGEOS_VAULT_SYSTEM` only when that directory exists. Tests cannot write into the source tree. Without that Vault directory `tests/test_mobile_capture.py` skips, so a green run then leaves the Vault `CaptureNote.js` contract unchecked: say so. |
| `make test-real-pi` | Runs the pinned pi 1.10.0 loopback-provider tests on the host | Uses `.venv/bin/python` unless `REAL_PI_PYTHON` is set. See Real-environment smokes for setup. |
| `make trace-check` | Runs `scripts/trace_check.py` in the container | Fails unless every acceptance ID (a `- **ID** ` line in `docs/CAPABILITIES.md`) has exactly one `docs/CAPABILITY_TRACE.md` row and no row lacks an acceptance example or says unimplemented/todo/tbd; each row must name an existing implementation `file::symbol` (`src/knowledgeos/**.py`, `thin-client/**`, `frontend/**`) and at least one existing top-level pytest function `tests/<file>.py::<function>`. Prints the counts, then all node IDs on the last line. |
| `make lock` | `uv lock` with uv 0.8.14 in `ghcr.io/astral-sh/uv:0.8.14-python3.12-bookworm-slim`; mounts the Operation writable and `OperationKit` read-only | Rewrites `uv.lock`; needs network. Follow with `make image-build` and `make test`. |
| `make state-check` | `python3 Core/tools/project_state.py PROJECT_STATE.md` on the host | No Docker. |

Traced suite — run `make trace-check` first, because the substitution below
hides its exit status and would pass an `ERROR` line as `TESTS`:

```sh
make test TESTS="$(make -s trace-check | tail -n 1)"
```

Pins: `mise.toml` (Python 3.12.8, uv 0.8.14) is mirrored by the `Dockerfile` base
and uv images, the Makefile image tag and `lock` image, and `requires-python`
in `pyproject.toml`. A pin change edits all of them together, then `make lock`,
`make image-build`, `make test`. Dependency changes go in `pyproject.toml`,
then `make lock`; the live Runtime follows the lock only through an
owner-authorized `knowledgeos-owner` step. For SDK changes, run the existing
replay/compatibility tests using the same pinned LangGraph plugin on Worker and
Replayer. Replay histories fetched from the disposable Temporal server (success,
successor, cancellation, recovery and Action). This is not old-history replay
or evidence of safely switching a live runtime binding. `ruff` is configured in
`pyproject.toml` and installed in the dev image, but no make target runs it.

## Slice procedure

On the `Operations/KnowledgeOS` work branch (`branch-flow`).

1. **Pick the slice.** The next unfinished slice in the delivery order of
   `docs/CAPABILITIES.md`; read `PROJECT_STATE.md` for the current goal first.
2. **Change spec and behavior together.** Edit the spec in the same change,
   deleting superseded text (Blueprint §0: current truth only, no history or
   evidence in the spec). Behavior and acceptance examples live in
   `docs/CAPABILITIES.md`; intent in `USER_FEATURE_SPEC.md`; system constraints
   in `OBSIDIAN_VAULT_BLUEPRINT.md`; use `config/capabilities/Cn.json` for
   capabilities, `config/roles.json` and `roles/` for role definitions,
   `config/role-bindings.json` for model selection, and `config/jobs.json` for schedules. Resolve an implementation gap in code or test
   infrastructure, never by weakening or deleting an acceptance example.
   Declare only implemented profiles and roles in format-2
   `config/core-adoption.json` using `^MAJOR.MINOR` ranges (see Blueprint §7).
   Use [contract-change](../../../../../Core/.agents/skills/contract-change/SKILL.md)
   to migrate to a new major. A compatible Core release does not require
   re-adoption if the range remains satisfied. Verify a source adoption change
   from the repository root with `python3 Core/tools/seed.py check KnowledgeOS`
   and run the full Operation suite. Source adoption does not migrate State or
   activate the live Runtime.
3. **One public-interface test per acceptance example.** Through the ExOps API,
   role tools, job entrypoints or the CLI, on disposable Vault fixtures with
   scripted role responses for model steps (fixtures in `tests/conftest.py`:
   `vault`, `runner`, `make_kos`, `kos`, `clock`, `temporal_settings`). Name it
   `test_<ID>_<behavior>` as existing tests do. Keep tests behavioral, fast and
   parallel-safe (`-n auto`): use `tmp_path`, ephemeral ports and the fake
   clock; share nothing between tests.
4. **Update `docs/CAPABILITY_TRACE.md`.** One row per acceptance ID: the ID,
   its implementation `file::symbol` entries, and its pytest node IDs (`;`
   separated, each in backticks). The first node exercises the example
   directly; later nodes are related regressions. Then `make trace-check`.
5. **Test.** While iterating, `make test TESTS="<nodes touched>"`. Thin Client
   (`thin-client/`) changes run in the same container through
   `make test TESTS=tests/test_c11_thin_client.py`, which wraps
   `node --test thin-client/tests/thin-client.test.mjs`.
6. **Ledger.** Write `PROJECT_STATE.md` per
   `Core/.agents/skills/project-state/SKILL.md`, then `make state-check` after
   every write. When tasks fan out, the orchestrator owns the ledger
   (`branch-flow` step 1).
7. **Before handoff.** `git diff --check`, `make state-check` if the ledger
   changed, `make trace-check`, and `make test` (the whole suite; the traced
   suite alone omits untraced tests). Before handing off pi role changes, also
   run `make test-real-pi`. Then the `branch-flow` merge steps.

## Ontology changes

Before a substantive change in `Ontology/` (`TERMS.md`, `RELATIONS.md`,
`ALIGNMENTS.md`), read `PROJECT_STATE.md`; record the evidence there when done
(step 6).

## Real-environment smokes

The suite scripts model roles and uses fake pi RPC, `launchctl` and Host Notify
send fixtures. The default Host path test runs real offline `status` in a disposable
layout (`docs/CAPABILITY_TRACE.md`). The dev image does not ship pi. For the
required pi pre-handoff check, use the host test venv (`uv sync --frozen
--no-install-project` with the project's Python and uv pins) and run
`make test-real-pi`. It defaults to Node on `PATH` and the managed pi 1.10.0
entrypoint; override `KOS_TEST_PI_NODE` and `KOS_TEST_PI_CLI` with absolute
executable/entrypoint paths (not the managed shell launcher). On Linux, run
this check in a fresh loopback-only network namespace:

```sh
unshare -Urn sh -ec 'ip link set lo up; exec make test-real-pi'
```

The `real_pi` tests stay opt-in in the container. To run them there, mount a
compatible Node binary and the pinned pi release read-only in the network-disabled
container, ensure `libatomic.so.1` is available for Node 26 (Debian `libatomic1`),
set the two path variables to the mounted paths, and run
`python -m pytest -m real_pi tests/test_pi_roles.py`. Only a loopback synthetic
provider and disposable login fixture are used; never mount personal pi auth or
configuration for this test. Prove live Ollama,
model routes, Discord and Obsidian composition only in a small smoke the owner asks
for, against a disposable `owner.json` (its own `vault`, `state`, `runtime`
under scratch space and a free `port`; never the live State or port 8765).
Commands: `knowledgeos-owner`; plugin and GUI: `knowledgeos-obsidian`. Without
an authorized smoke, record the item as `not_run`.

## Evidence kinds

One `/evidence` record per observed scope. A source change alone leaves the live
Runtime, pi login link, LaunchAgent and plugin unchanged.

| Class | KnowledgeOS observations (as `PROJECT_STATE.md` already records them) |
|---|---|
| `static` | `make trace-check`, `make state-check`, `git diff --check`, spec review |
| `runtime` | `make test` (scripted roles, fake pi/`launchctl`, a disposable real Temporal dev server and LangGraph); a disposable Owner exercised in a browser |
| `artifact` | `make image-build` / `make image-id`; Vault file hashes compared before and after |
| `semantic` | A resolved contract or spec conflict |
| `deployment` | Runtime venv install, pi login link setup, LaunchAgent registration, plugin payload install |
| `external_service` | Live pi model routes, Ollama embeddings, System One, Discord delivery |
| `device` | Real Obsidian GUI, iPhone, Shortcuts |

A passing suite is never deployment, external-service or device evidence.
State what was not run.

## Report

List per class the exact commands and outcomes, the checks left `not_run`, and
which live surfaces (Runtime, pi login link, LaunchAgent, plugin, Vault settings) the
change makes stale until the owner authorizes the matching skill.
