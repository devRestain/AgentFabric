---
name: host-provision
description: Run and verify AgentFabric host provisioning (shared Temporal, scoped Hermes) — read-only `--plan` preflight, offline `--prepare`, owner-authorized install per `--component`, explicit Temporal `service.py start|status|stop`, Hermes `--version` check, disposable-checkout verification and cleanup, refusal handling, and Host maintenance checks. Use when planning, installing, starting, verifying, or cleaning Host-provisioned Temporal/Hermes, or after editing files under Host/.
---

# Host Provision

`Host/AGENTS.md` owns the Host contract: directory ownership, binding and port
invariants, and refusal rules. This skill is the procedure and grants no
authority. Installs (Docker image pulls, Hermes download/build), service start
and stop, and anything on the live host stay owner-authorized: act only when
the owner asked for that exact step. Run commands from the repository root;
the root is derived from the location of `Host/provision.py` (there is no
`--root` option) and must be a canonical absolute path with no symlink
ancestor and no control characters.

## Flags

`provision.sh` only checks that `python3` exists, then runs
`python3 -B Host/provision.py "$@"`; `provision.py` exits 2 below Python 3.11.

| Flag | Effect |
|---|---|
| `--component {all,temporal,hermes}` | components to handle; default `all` |
| `--plan` | read-only preflight and plan; writes nothing, needs no Docker/network/tools; wins over `--prepare` |
| `--prepare` | writes recipes and ownership markers only; no Docker, network, install, or build |
| (neither) | full install of the selected components; never starts a service |

## Procedure

1. **Preflight (read-only, always first):**

   ```sh
   sh Host/provision.sh --plan
   ```

   One line per component: `already installed`, `prepare`, or `install`;
   all say `no automatic startup`. A refusal means stop (see Refusals).
   `make -C Host plan` runs the same plan with `python3 provision.py --plan`.
2. **Offline materialization (optional):**

   ```sh
   sh Host/provision.sh --prepare
   ```

   Creates `Runtimes/<Temporal|Hermes>-runtime/` recipes and the matching
   `States/System/<Temporal|Hermes>/` state (including Temporal's private
   `credentials.json` for a new install), each with a `.host-provision.json`
   marker. Do it only in a disposable checkout or when the owner authorized
   preparing this root. Run `--plan` afterwards; `prepare` becoming `install`
   is expected.
3. **Install (owner-authorized, one component at a time):**

   ```sh
   sh Host/provision.sh --component temporal
   sh Host/provision.sh --component hermes
   ```

   Prerequisites: preinstalled Python 3.11+ and a POSIX shell; for Hermes,
   `git`, `tar` and an extraction utility, plus (Linux) glibc with
   `libatomic.so.1`, `libstdc++.so.6`, `libgcc_s.so.1`; for Temporal, Docker,
   Docker Compose and a reachable Linux daemon, with ARM64 (native or explicitly
   provided emulation) because the recipe pins `linux/arm64`. Missing
   prerequisites are refused up front: never install them on the owner's
   behalf and never override the runtime's package-manager deny wrappers.
   Temporal install pulls images (`service.py pull`); Hermes install fetches the
   pinned upstream commit and runs upstream PM and source completion. Neither
   starts a service. Never run two provisions or `start` for the same root
   concurrently.
4. **Service control (explicit, owner-authorized; Temporal only):**

   ```sh
   python3 Runtimes/Temporal-runtime/service.py start            # 127.0.0.1:7233
   python3 Runtimes/Temporal-runtime/service.py start --port 17233
   python3 Runtimes/Temporal-runtime/service.py status
   python3 Runtimes/Temporal-runtime/service.py stop
   ```

   - `--port` takes an integer 1–65535 and is the loopback port only; use it
     when another local stack holds 7233. Do not widen the binding, publish
     other ports, or add a Web UI. Ambient `AF_TEMPORAL_*` and `COMPOSE_*`
     variables are stripped by the controller; do not try to set them.
   - `start` waits for PostgreSQL, creates only missing databases, applies
     missing schema, waits for Server health, and is safe to repeat or resume
     after interruption. It creates no namespaces (Operations own those).
   - `status` prints the Compose project, the private network, and the real
     published binding (or the default start address when stopped).
   - `stop` removes only this root's containers/network and keeps the database
     under `States/System/Temporal/`.
   - The frontend is unauthenticated: reachable by any local host process.
   - Never add restart policies or auto-start.
5. **Hermes check (limited):**

   ```sh
   Runtimes/Hermes-runtime/bin/hermes --version
   ```

   Run nothing else: no provider authentication, gateway start, scheduled
   jobs, or model calls.

## Verifying a real install

Never verify installs or services in the live checkout. Use a disposable
worktree or clone (for example under `Tmp/worktrees/`, see `branch-flow`);
the Temporal Compose project name hashes the canonical root, so each checkout
is isolated from the live stack. In that checkout run steps 1–5 with owner
authorization. State plainly which parts were actually exercised: claim a
Docker or Hermes install only if it ran there.

### Disposable cleanup

Ordinary cleanup is `service.py stop`. To delete the disposable install data
completely, first confirm the checkout path (`pwd -P`; it must be the
disposable checkout, not the live root) and preserve any evidence you need:

```sh
python3 Runtimes/Temporal-runtime/service.py stop
rm -rf -- Runtimes/Temporal-runtime Runtimes/Hermes-runtime \
  States/System/Temporal States/System/Hermes
```

Run this only in a disposable checkout. Then remove the checkout via
`branch-flow` cleanup if it is a task worktree. Never run it where live host
state exists.

## Refusals and conflicts

Provisioning refuses, before writing anything: a non-empty unowned
directory, symlink ancestors or leaves, modified managed files, an ownership
marker from another root, a changed recipe, and a Temporal database whose
original credentials file is missing. `service.py` likewise refuses a moved
service, differing ownership markers, non-private credentials (must be mode
0600), or missing state. On any refusal:

- Report the message and stop. Do not adopt, reset, move, or delete the
  existing install; do not clear `.host-provision.json` markers.
- Do not copy credentials, recreate the credentials file, or remove
  `States/System/**`.
- Resolve a conflicting or modified install only by explicitly stopping and
  reconciling it with the owner.
- Never use a global `docker system prune`, volume deletion, or any command
  that touches Docker resources outside this root's Compose project.
- Re-running a finished identical install is a no-op (no reinstall, credential
  rotation, image pull, or restart).

## Maintenance after editing Host

```sh
make -C Host test
sh -n Host/provision.sh
```

`make -C Host test` runs the offline stdlib unit tests
(`python3 -m unittest discover -s . -p 'test_*.py'`); they cover `--plan` and
`--prepare` only and need no Docker or network. Document architecture
restrictions in `Host/README.md` whenever changing registry identities or
container platforms. Leave live Docker/Hermes installation unclaimed unless
actually exercised in a disposable checkout.

## Report

State which commands ran (`--plan`, `--prepare`, install, `start`/`status`/
`stop`, `hermes --version`), in which checkout, the actual binding printed by
`status`, any refusal verbatim, and which parts were not exercised.
