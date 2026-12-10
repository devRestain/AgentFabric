---
name: host-provision
description: Run and verify AgentFabric host provisioning (shared Temporal, scoped Hermes, Discord notify transport) — read-only `--plan` preflight, offline `--prepare`, owner-authorized install per `--component`, explicit Temporal `service.py start|status|stop|sync-clock`, updating an installed Temporal/Notify recipe, Hermes `--version` check, Notify credential placement and offline `status`, disposable-checkout verification and cleanup, refusal handling, and Host maintenance checks. Use when planning, installing, starting, verifying, or cleaning Host-provisioned Temporal/Hermes/Notify, or after editing files under Host/.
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
| `--component {all,temporal,hermes,notify}` | components to handle; default `all` |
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

   Creates `Runtimes/<Temporal|Hermes|Notify>-runtime/` recipes and the matching
   `States/System/<Temporal|Hermes|Notify>/` state (including Temporal's private
   `credentials.json` for a new install and Notify's empty 0700 `bots/` directory,
   never any bot token), each with a `.host-provision.json` marker. Do it only in
   a disposable checkout or when the owner authorized preparing this root. Run
   `--plan` afterwards; `prepare` becoming `install` is expected.
3. **Install (owner-authorized, one component at a time):**

   ```sh
   sh Host/provision.sh --component temporal
   sh Host/provision.sh --component hermes
   sh Host/provision.sh --component notify
   ```

   Prerequisites: preinstalled Python 3.11+ and a POSIX shell; for Notify, no
   extra prerequisites (stdlib only, no network call); for Hermes,
   `git`, `tar` and an extraction utility, plus (Linux) glibc with
   `libatomic.so.1`, `libstdc++.so.6`, `libgcc_s.so.1`; for Temporal, Docker,
   Docker Compose and a reachable Linux daemon, with ARM64 or AMD64 (`linux/arm64`
   or `linux/amd64` selected from the daemon architecture). Missing
   prerequisites are refused up front: never install them on the owner's
   behalf and never override the runtime's package-manager deny wrappers.
   Temporal install pulls images (`service.py pull`); Hermes install fetches the
   pinned upstream commit and runs upstream PM and source completion; Notify
   install materializes `Runtimes/Notify-runtime/notify.py` and the empty 0700
   `States/System/Notify/bots/` directory offline. None starts a service. Never
   run two provisions or `start` for the same root concurrently.
4. **Service control (explicit, owner-authorized; Temporal only):**

   ```sh
   python3 Runtimes/Temporal-runtime/service.py start            # 127.0.0.1:7233
   python3 Runtimes/Temporal-runtime/service.py start --port 17233
   python3 Runtimes/Temporal-runtime/service.py status
   python3 Runtimes/Temporal-runtime/service.py stop
   python3 Runtimes/Temporal-runtime/service.py sync-clock   # macOS: align Docker VM clock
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
   - Never add container restart policies. Provisioning never registers auto-start;
     an owner may explicitly opt into the Linux user-systemd service below.
   - `sync-clock` (needs a running stack) samples the VM clock three times
     through `postgres`, does nothing within 0.5 s, otherwise steps the VM
     clock to the host and fails unless the residual is within 0.5 s. It is a
     no-op off macOS. The KnowledgeOS Owner calls it before a Work after each
     host suspend; run it by hand only to diagnose.
5. **Hermes check (limited):**

   ```sh
   Runtimes/Hermes-runtime/bin/hermes --version
   ```

   Run nothing else: no provider authentication, gateway start, scheduled
   jobs, or model calls.
6. **Notify credential placement & offline check (owner-managed):**

   Provisioning creates only `States/System/Notify/bots/` (mode `0700`) and
   never creates a bot token. For each Operation that sends Discord notices,
   the owner creates a distinct bot token file manually with mode `0600`:

   ```sh
   umask 077
   printf '{"token": "<bot token>"}\n' > States/System/Notify/bots/<operation_id>.json
   chmod 600 States/System/Notify/bots/<operation_id>.json
   python3 -B Runtimes/Notify-runtime/notify.py status
   ```

   - `<operation_id>` must match `^[a-z][a-z0-9]*(-[a-z0-9]+)*$`.
   - `notify.py status` is offline and prints only Operations with a valid,
     non-symlink `0600` token file (never prints any token).
   - Operations invoke `notify.py send --operation <id> --channel <channel_id> [--idempotency-key <key>]`
     with UTF-8 text (1–2000 chars) on stdin.
   - Operations invoke `notify.py thread --operation <id> --channel <channel_id> --message <message_id> --name <name> [--auto-archive 60|1440|4320|10080]`
     to create a public thread from a message; the bot needs "Create Public Threads"
     and "Send Messages in Threads".
   - Do not send live Discord messages or create live threads during provisioning
     verification unless explicitly authorized by the owner.

## Opt-in Linux user-systemd startup

Only on an explicit owner request, register `temporal/agentfabric-temporal.service.in`
for an already installed stack. This is a user service, not a system service:
no privileged install or Docker dependency in the user manager. Startup failures
(including Docker not ready) retry every 15 seconds. It runs only the existing
controller, keeping PostgreSQL private and Operation workers stopped. Container
restart policies stay off.

1. From the canonical live root, run `sh Host/provision.sh --plan --component temporal`
   and `python3 -B Runtimes/Temporal-runtime/service.py status`. Inspect
   `systemctl --user show agentfabric-temporal.service -p LoadState -p FragmentPath`,
   the target file and `loginctl show-user "$USER" -p Linger` before writing.
   Refuse an existing unit/file or another stack manager instead of overwriting it.
   Require `Linger=yes` for login-independent startup; enabling linger if absent
   is a separate owner-authorized host change. Check no other controller is running.
2. Render the approved template into the user's unit directory (not into the
   provisioned recipe). This example reads the template from the live sources;
   when rolling out an approved work-branch template, read that exact file instead,
   but continue deriving the runtime root from the canonical live cwd. Never
   point a live unit at a development worktree. No credentials go into the unit:

   ```sh
   python3 -B - <<'PY'
   from pathlib import Path
   root = Path.cwd()
   if root != root.resolve() or any(ord(c) < 32 or ord(c) == 127 for c in str(root)):
       raise SystemExit('Refuse non-canonical root or control characters')
   if not (root / 'Runtimes/Temporal-runtime/service.py').is_file():
       raise SystemExit('Temporal controller is not installed in this root')
   template = (root / 'Host/temporal/agentfabric-temporal.service.in').read_text()
   escaped = str(root).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%')
   unit = Path.home() / '.config/systemd/user/agentfabric-temporal.service'
   unit.parent.mkdir(parents=True, exist_ok=True)
   with unit.open('x') as output:
       output.write(template.replace('@REPO_ROOT@', escaped))
   print(unit)
   PY
   systemd-analyze --user verify "$HOME/.config/systemd/user/agentfabric-temporal.service"
   systemctl --user daemon-reload
   systemctl --user enable --now agentfabric-temporal.service
   ```

   `enable --now` waits for readiness; use an hc background terminal for it.
   If it times out, inspect the existing unit/job and journal; don't launch a
   second controller. A failure may leave PostgreSQL running for the next retry.
3. Observe independently:

   ```sh
   systemctl --user is-enabled agentfabric-temporal.service
   systemctl --user status agentfabric-temporal.service --no-pager
   python3 -B Runtimes/Temporal-runtime/service.py status
   temporal operator cluster health --address 127.0.0.1:7233
   temporal operator namespace describe --address 127.0.0.1:7233 --namespace productforge
   ```

   Verify both containers healthy, only `127.0.0.1:7233` published, and namespaces
   preserved. `active (exited)` means startup completed, not continuous health.
   Check Operation workers remain in their prior state. Do not start workflows
   or read Temporal's application tables to test the DB.
4. While enabled, use `systemctl --user start|stop|restart agentfabric-temporal.service`,
   not parallel direct controller commands. After a Docker/container outage,
   inspect first, then restart this unit on request; it has no ongoing watchdog.
   To roll back **on request**: `systemctl --user disable --now agentfabric-temporal.service`,
   verify stopped, remove only this installed unit, and `systemctl --user daemon-reload`.
   Controller stop preserves database bytes.

WSL caveat: this starts with the distribution, not necessarily with Windows.
Windows scheduled startup of WSL, DNS changes and a reboot test need separate
owner authorization. Report lingering, enablement, real readiness and reboot
verification separately. Future Operation storage requires its own database/role
and credentials, preferably a separate application PostgreSQL service; this step
neither shares Temporal's credentials nor creates application databases.

## Verifying a real install

For development verification, never test installs or services in the live checkout. Use a disposable
worktree or clone (for example under `Tmp/worktrees/`, see `branch-flow`);
the Temporal Compose project name hashes the canonical root, so each checkout
is isolated from the live stack. In that checkout run steps 1–6 with owner
authorization. State plainly which parts were actually exercised: claim a
Docker install, Hermes install, or live Discord delivery only if it ran there.

### Disposable cleanup

Ordinary cleanup is `service.py stop`. To delete the disposable install data
completely, first confirm the checkout path (`pwd -P`; it must be the
disposable checkout, not the live root) and preserve any evidence you need:

```sh
python3 Runtimes/Temporal-runtime/service.py stop
rm -rf -- Runtimes/Temporal-runtime Runtimes/Hermes-runtime Runtimes/Notify-runtime \
  States/System/Temporal States/System/Hermes States/System/Notify
```

On Linux Docker the PostgreSQL directory belongs to the container user (UID
999), so `rm` reports `Permission denied` for `States/System/Temporal/postgres`.
Delete it through the pinned image, mounting only this checkout's directory,
then rerun the `rm -rf` above:

```sh
IMAGE=$(sed -n 's/^ *image: \(postgres:[^ ]*\)$/\1/p' Host/temporal/compose.yaml)
docker run --rm --pull never --network none \
  -v "$PWD/States/System/Temporal:/d" --entrypoint sh "$IMAGE" -c 'rm -rf /d/postgres'
```

Run this only in a disposable checkout. Then remove the checkout via
`branch-flow` cleanup if it is a task worktree. Never run it where live host
state exists.

## Refusals and conflicts

Provisioning refuses, before writing anything: a non-empty unowned
directory, symlink ancestors or leaves, modified managed files, an ownership
marker from another root, a changed recipe, a non-`0700` `States/System/Notify/bots`
directory, and a Temporal database whose original credentials file is missing.
`service.py` and `notify.py` likewise refuse a moved runtime, differing
ownership markers, non-private credentials (files must be mode `0600`;
`States/System/Notify/bots` must be mode `0700`), symlinks, or missing state. On any refusal:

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

### Updating an installed Temporal recipe

An edited `Host/temporal/` file makes provisioning refuse the existing
install (`Different host provisioning ownership/root/recipe`). With the
owner's authorization for that root, reconcile it explicitly:

```sh
for f in compose.yaml setup-postgres.sh dynamicconfig.yaml service.py; do
  cmp -s "Host/temporal/$f" "Runtimes/Temporal-runtime/$f" || echo "differs: $f"
done
# Only service.py differs: no stop needed. Any other file: service.py stop first.
install -m 600 Host/temporal/service.py Runtimes/Temporal-runtime/service.py
# (compose.yaml 0600; setup-postgres.sh and dynamicconfig.yaml 0644)
python3 -B -c 'import json, sys; sys.path.insert(0, "Host"); import provision as p
t = p.REPO_ROOT / "Runtimes/Temporal-runtime"
r = json.dumps(p.receipt("temporal", p.REPO_ROOT, p.generated_files("temporal", t)), sort_keys=True) + "\n"
for d in (t, p.REPO_ROOT / "States/System/Temporal"): (d / ".host-provision.json").write_text(r)'
sh Host/provision.sh --plan --component temporal   # must say: already installed
```

Never touch `credentials.json` or `States/System/Temporal/postgres/`; restart
(`stop` then `start`) only when a non-`service.py` file changed.

### Updating an installed Notify recipe

An edited `Host/notify/notify.py` makes provisioning refuse the existing
install (`Different host provisioning ownership/root/recipe`). With the
owner's authorization for that root, reconcile `notify.py` and the markers
without touching `States/System/Notify/bots/`:

```sh
install -m 600 Host/notify/notify.py Runtimes/Notify-runtime/notify.py
python3 -B -c 'import json, sys; sys.path.insert(0, "Host"); import provision as p
t = p.REPO_ROOT / "Runtimes/Notify-runtime"
r = json.dumps(p.receipt("notify", p.REPO_ROOT, p.generated_files("notify", t)), sort_keys=True) + "\n"
for d in (t, p.REPO_ROOT / "States/System/Notify"): (d / ".host-provision.json").write_text(r)'
sh Host/provision.sh --plan --component notify   # must say: already installed
```

## Maintenance after editing Host

```sh
make -C Host test
sh -n Host/provision.sh
```

`make -C Host test` runs the offline stdlib unit tests
(`python3 -m unittest discover -s . -p 'test_*.py'`); they cover `--plan`,
`--prepare`, `notify` install/receipts/exit codes/refusals, and need no Docker
or network. Document architecture restrictions in `Host/README.md` whenever
changing registry identities or container platforms. Leave live Docker/Hermes
installation and live Discord delivery unclaimed unless actually exercised in a
disposable checkout.

## Report

State which commands ran (`--plan`, `--prepare`, install, `start`/`status`/
`stop`, `hermes --version`, `notify.py status`), in which checkout, the actual
binding printed by `status`, any configured Notify operations listed by
`notify.py status` (never tokens), any refusal verbatim, and which parts were
not exercised.
