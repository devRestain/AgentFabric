---
name: operationkit-change
description: Change the shared OperationKit library safely (stdlib except optional graphrun for Temporal and LangGraph) — module boundaries, finding every Operation and Sites consumer of a changed interface, running the OperationKit tests, the required consumer checks (Sites, KnowledgeOS container), focused boundary tests, and merge ordering. Use when editing anything under OperationKit/ (canonical, exops, sites, interops, versions, work, notify, wiki, wiki_svg, wiki_assets, tests).
---

# OperationKit Change

`OperationKit/AGENTS.md` owns the library contract and the root `AGENTS.md`
owns the cross-unit test rule and Git policy. This skill is the change
procedure and grants no authority. Work on the `OperationKit` work branch via
`branch-flow`; every path below is repo-root-relative.

## 1. Stay inside the contract

- Runtime (`OperationKit/src/operationkit`) and tests (`OperationKit/tests`)
  import only the Python 3.12+ standard library except `graphrun.py` and
  `tests/graphrun/`, which may import Temporal and LangGraph in the consumer's
  pinned environment. Never import an Operation or `Core/` code; never add
  `pytest`, a dependency or an extra (`pyproject.toml` keeps `dependencies = []`).
- Add no library-owned daemon, State, lockfile, Docker image lifecycle or host
  dev dependency. Keep Experience persistence inside explicitly supplied
  Operation State; see `OperationKit/docs/MAILBOX.md` for the sender boundary.
- Keep each module to its job; push everything else back to its owner:

| Module | Must not take on |
|---|---|
| `canonical` | new state or another hash convention |
| `exops` | authority to admit a request or execute another Owner's effect |
| `sites` | directory listing, serving source trees, State or credentials |
| `interops` | retries, receipt storage, Experience logic |
| `mailbox` | subprocesses outside `_mailbox_cli`, ambient config, owned credentials, journals, scheduling, admission, or adoption |
| `experience` | Work discovery, source proof, Operation imports, policies other than caller-pinned disclosure, scheduling, admission, or credential/notice transport ownership |
| `notify` | subprocess execution, network calls, bot tokens, delivery state or retries |
| `wiki` | domain specification, wiki sources, ownership of Operation diagrams |
| `wiki_svg` | system/feature/workflow diagrams of a specific Operation |
| `core` | importing `Core/` code, reading paths the caller did not pass, caching across adoptions |
| `versions` | a schema engine, historical schema lookup, fallback, State or retries |
| `limits` | network calls, tokens, subprocesses, persistence or retries |
| `work` | Temporal/LangGraph imports, I/O, admission or effect execution |
| `graphrun` (optional) | ownership of effects, admissions, journals or checkpointers; imports by other library modules |

- Operation-specific route, admission, effect, credential, tool-policy and
  profile-persistence logic stays in the owning Operation; Sites authoring,
  generated HTML and Operation diagrams stay in `Sites/`. If a change needs
  either, stop and move that part to its owner.
- Preserve canonical JSON bytes, exact Host/Origin and JSON mutation checks, and
  uncertain InterOps outcomes (no direct-lane retry, no transport-success-as-admission). An
  intentional change to any of them is an interface change: treat every
  consumer as affected.
- `README.md` stays Korean; update it only if it now states something false.

## 2. Find every consumer

Run from the repo root. Replace `<name>` with each changed or removed public
symbol, module or function signature.

```sh
grep -rnE "operationkit|<name>" Operations/*/src Operations/*/tests \
  Sites/*.py Sites/*/_adapter.py Sites/*/_diagrams.py
grep -n "OperationKit" Operations/*/pyproject.toml   # '../../OperationKit' path dependency
```

- Also grep `Operations/*/scripts` and `Sites/*/` when the changed module is
  `wiki`, `wiki_svg` or `wiki_assets`.
- `OperationKit/src/operationkit/wiki_assets/` is copied into
  `Sites/assets/` by the Sites build: a change there alters generated Sites
  output (see 4).
- List the consumers found (Operations and Sites paths) before editing; they
  decide the checks in step 4. Change the consumer call sites in the same cycle
  (clean cutover, no compatibility shim), each in its own unit's work branch.

## 3. Test OperationKit

```sh
make -C OperationKit test                         # all of tests/
make -C OperationKit test TESTS='tests/test_exops.py tests/test_sites.py'
make -C OperationKit test PYTHON=python3.12
```

The target runs `unittest` with `PYTHONDONTWRITEBYTECODE=1` and
`PYTHONPATH=OperationKit/src`; it needs no Docker. `TESTS` defaults to `tests`
(`discover -v -s tests`); a narrowed `TESTS` is for iteration only — finish with
the full run.
`graphrun` is not exercised by the default target or root `make check`;
run `make -C OperationKit test-graphrun PYTHON=<consumer venv python>` for
changes to `work` graph validation, compile rules, or the interpreter, using
ProductForge's pinned environment.

Changing an export, framing or validation boundary (public names, frame
format/size limits, HMAC checks, Host/Origin or JSON checks, manifest path
validation, profile/settings validation) requires focused behavioral tests in
`OperationKit/tests/` asserting the observable behavior, including the rejected
cases, using only `unittest`.

## 4. Check consumers

Changing OperationKit requires the tests of every Operation and Sites path that
uses the changed interface (root `AGENTS.md`). Run after step 3, from the repo
root:

| Consumer | Command | Notes |
|---|---|---|
| Sites (`build_sites.py`, `knowledgeos/_adapter.py`, `_diagrams.py`; any `wiki*` change) | `make -C Sites test` then `make -C Sites check` | host-only; verifies frozen publication. Do not regenerate frozen namespaces without explicit owner approval (`operation-wiki`). |
| KnowledgeOS (`operationkit.canonical`, `exops`, `interops`, `models`, `notify`, `sites`, `work`, optional `graphrun`) | `make -C Operations/KnowledgeOS test` | needs Docker and the `KnowledgeOS` dev image |
| ProductForge (`operationkit.canonical`, `core`, `limits`, `mailbox`, `models`, `notify`, `usage`, `work`, optional `graphrun`) | `make -C Operations/ProductForge test` | use its pinned environment and disposable test services |
| KnowledgeOS image | `make -C Operations/KnowledgeOS image-build` | the image copies `OperationKit` (`Dockerfile` `COPY OperationKit`) and `uv sync`s it from `pyproject.toml`; rebuild when OperationKit packaging or dependencies change, before `test`; runs `docker build` — only where Docker use is permitted |
| Anything else | `make -s check` at the root | host-only aggregate (Core, Operations, OperationKit, Host, Sites); runs no Operation container suite |

- `make -C Operations/KnowledgeOS test TESTS='tests/<file>.py'` narrows the
  pytest run (default: whole suite, `-n auto`); finish with the full run when
  the changed interface is broad.
- The KnowledgeOS test container bind-mounts `OperationKit` read-only and puts
  `OperationKit/src` on `PYTHONPATH`, so source changes are tested from the
  working tree without a rebuild.
- If Docker is unavailable or not authorized, report that KnowledgeOS was not
  run; do not claim the interface is verified for it.

## 5. Merge order

- `OperationKit` merges into `dev/structure` before any `Sites/_shared` unit
  that adapts to it (stream order: `Core` → `OperationKit` → `Host` →
  `Sites/_shared`). Operation streams adapt only after the structure PR is
  merged into `main` and their stream is synced. Change an interface by
  widening first (old and new side by side), migrating each consumer on its
  own stream, then narrowing; carrying consumer units in `dev/structure` needs
  the owner's approval (`branch-flow` lockstep exception).
- Consumer edits to Operations or Sites are not made on the `OperationKit`
  branch; leave them for their own units.

## Never

Import an Operation, use third-party packages outside the `graphrun` exception,
add a dependency, make OperationKit own state, admission, authorization or credentials, activate Tailscale
Serve/Funnel or add accounts/token infrastructure, retry InterOps requests, or
report consumer checks as passed that were not run.

## Report

Changed modules and interface, consumers found (step 2), `make -C OperationKit
test` result, each consumer check run or explicitly not run (with the reason),
and the follow-up units required (Operations, `Sites/_shared`, `Sites/<id>`).
