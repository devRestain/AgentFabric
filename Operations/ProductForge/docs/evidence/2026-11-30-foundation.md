# FOUNDATION observations, 2026-11-30

Observations from the first FOUNDATION cycle on host `Kyusnotebook` (x86_64
WSL2). "Orchestrator" marks what the orchestrating agent checked itself;
"delegated" marks what a delegated agent reported and the orchestrator did not
repeat.

## Specifications repository

- Orchestrator: `Vaults/Specs` is a Git repository on `main` with one commit
  (`docs(specs): establish ProductForge specifications contract`), no remote, a
  clean tree, and `AGENTS.md` (layout, ID and record rules, Git and approval
  policy, readiness gate) plus a Korean `README.md`.
- Delegated: the local parts of the `spec-git` procedure (project branch, task
  worktree, integration, cleanup) ran on a throwaway project in a scratch clone.
- Not done: the remote, upstreams and the `main` ruleset; the owner configures them.

## blacksmith profile

- Orchestrator: `hermes -p blacksmith config get` returns `display.busy_input_mode`
  `steer`, the five `HC_*` passthrough variables, `skills.external_dirs` with the
  ProductForge skills directory of the live checkout and `~/.agents/skills`,
  `skills.auto_load` `herdr-core`, `terminal.backend` `local`,
  `terminal.home_mode` `real`; the installed `SOUL.md` is byte-identical to
  `hermes/blacksmith/SOUL.md`; `~/.local/bin/blacksmith` execs
  `hermes-hc-launch blacksmith blacksmith blacksmith`.
- Delegated: a disposable `hermes -p blacksmith chat` probe under hc reported
  OSC 7501 `idle`, `working` and `done`, and a message sent during a 20-second
  tool call was shown as `Steered` (not `Redirected current turn`) and answered
  after the tool call completed.

## Temporal binding

- Orchestrator: on the live Host Temporal (`linux/amd64`, loopback 7233)
  namespace `productforge` is `NAMESPACE_STATE_REGISTERED` with a retention of
  2592000 seconds (720 hours); the service was stopped again afterwards.
- Delegated: the pins in `config/runtime-binding.json` installed together in a
  Python 3.12 scratch environment and `temporalio.langgraph.LangGraphPlugin`
  imported.

## Notice transport (stream dev/structure)

- Orchestrator: `make -C Host test` (24 tests) and `make -C OperationKit test`
  (86 tests) pass with the new Host `notify` component and
  `operationkit.notify`; root `make check` passes on `dev/structure`.
- Orchestrator: after the owner placed the ProductForge bot token, the token
  file was converted to `{"token": ...}` (mode 0600) without displaying it; the
  `notify` component was provisioned in the live root (the token was moved aside
  while the unowned state directory was replaced and restored unchanged);
  `notify.py status` lists `productforge`.
- Orchestrator: one notice rendered with `operationkit.notify` and sent with key
  `productforge:foundation:a6:test-1` to the owner-configured channel returned
  exit 0, HTTP 200 and message `1576953275196907625` (`classify`: delivered); a
  second send with the same key returned the same message id.

## Specs remote

- Orchestrator: `Vaults/Specs` has remote `origin` for the private GitHub
  repository `devRestain/SpecHub`, local `main` tracks `origin/main`, and the
  active ruleset `protect-main-for-agent` on the default branch requires one
  approving review, dismisses stale approvals on push and blocks deletion and
  non-fast-forward updates. Its allowed merge methods also include squash and
  rebase, which the Specs policy does not use.
