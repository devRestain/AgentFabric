# Host Provisioning

`Host/` is the top-level host-provisioning directory in the repository map, separate from the `Core/` seed and Core's release manifest.

## Contents

- `provision.sh`: POSIX wrapper that checks Python 3.11+ and invokes `provision.py`.
- `provision.py`: repository-root-derived host provisioner for shared Temporal, scoped Hermes, and Discord notify transport.
- `hermes_env.py`: scoped environment helper copied into the materialized Hermes runtime.
- `temporal/`: independently startable shared PostgreSQL, schema, and Temporal Server recipe:
  - `compose.yaml`: index-digest-pinned PostgreSQL, schema tools, and Temporal Server containers whose platform (`linux/arm64` or `linux/amd64`) `service.py` derives from the Docker daemon architecture.
  - `setup-postgres.sh`: one database's schema setup and versioned migration.
  - `service.py`: root-scoped `pull`, `start`, `stop`, `status`, and `sync-clock` controller.
  - `dynamicconfig.yaml`: static dynamic-configuration input for Temporal Server.
  - `agentfabric-temporal.service.in`: explicitly opted-in Linux user-systemd boot service for the existing controller; not a provisioned recipe asset.
- `notify/`: stdlib-only single-attempt outbound Discord REST API v10 transport recipe:
  - `notify.py`: root-scoped `send` (reads UTF-8 stdin, posts one message per Operation bot identity, emits one JSON receipt line), `thread` (creates one public thread from an existing message, emits one JSON receipt line) and offline `status` (lists Operations with a valid 0600 token file).
- `test_provision.py`, `test_notify.py`, and `Makefile`: offline stdlib unit tests for `--plan`, `--prepare`, `notify` install, receipts, exit codes, and refusals.

## Ownership

- Derive the repository root from `Host/provision.py`; reject symlink ancestors, non-canonical paths, and control characters.
- Materialize reconstructable runtime assets under `Runtimes/Temporal-runtime`, `Runtimes/Hermes-runtime`, and `Runtimes/Notify-runtime`, marked with `.host-provision.json`.
- Preserve durable host subsystem state under `States/System/Temporal` (database bytes and private `credentials.json`), `States/System/Hermes` (Hermes home, profiles, sessions, and `private-home/`), and `States/System/Notify` (owner-placed `bots/<operation_id>.json` token files under a 0700 `bots/` directory; provisioning never creates a token).
- Derive the Temporal Compose project and private network identity from the canonical repository root.
- Publish only Temporal's frontend on `127.0.0.1:7233` for host-run Operation clients; `start --port` may select a loopback port in 1–65535. Keep PostgreSQL/schema solely on the internal private network and attach only Server to the additional non-internal publication network.
- Treat the unauthenticated loopback frontend as accessible to local host processes; do not widen its binding or publish other ports or a Web UI. Strip ambient `AF_TEMPORAL_*` selectors and report the actual running binding in `status`.
- Keep Discord bot tokens, HTTP transport, and rate-limit response parsing (`retry_after`) with the Host `notify` component; leave channel routing, durable intent, notice composition, and delivery reconciliation to each owning Operation.
- Leave namespaces, clients, Workers, host credential integration, and domain software to their owning Operations.

## Invariants

- Install only after the read-only `--plan` preflight and only when the owner authorized the installation; `--prepare` materializes recipes offline. `--component notify` install performs no network call and starts nothing.
- Invoke upstream Hermes PM and source completion rather than duplicating environment management or using a plain editable pip install.
- Refuse conflicting ownership, root, or recipe bytes without adopting, resetting, or deleting an existing installation.
- Require `States/System/Notify/bots` to be mode `0700` and each `bots/<operation_id>.json` to be a non-symlink regular file of mode `0600` containing `{"token": "..."}`; validate operation ids against `^[a-z][a-z0-9]*(-[a-z0-9]+)*$` and numeric channel/thread/message ids; never retry automatically and never print any token.
- Emit one JSON receipt line (`success`, `error`, `status`, `message_id`, `retry_after`) on stdout for `notify.py send` with exit codes `0` (delivered), `1` (definitely not delivered: HTTP 4xx incl. 429, invalid stdin, missing/invalid token), `3` (unknown outcome: timeout/connection loss, 5xx, unparsable response), and `2` (usage/ownership/permission refusal on stderr).
- `notify.py thread --operation <id> --channel <channel_id> --message <message_id> --name <name> [--auto-archive 60|1440|4320|10080]` (default 10080) needs the bot permissions "Create Public Threads" and "Send Messages in Threads" (the reconciliation read also needs "View Channel" and "Read Message History"). Validate the name (non-empty after strip, at most 100 characters, no control characters) before any request. POST once; only on HTTP 400 with error `code` 160004 read the message once and report its `thread.id` as `existing`.
- Emit one JSON receipt line (`success`, `error`, `status` of the decisive response, `thread_id`, `existing`, `retry_after`) on stdout for `notify.py thread` with exit codes `0` (created or existing thread found), `1` (definitely not created: other HTTP 4xx incl. 429, missing/invalid token), `3` (unknown outcome: timeout/connection loss, 5xx, unparsable response, or 160004 whose read failed or lacked `thread.id`), and `2` (usage/ownership/permission refusal on stderr).
- Query PostgreSQL schema state on every `start` so interrupted setup resumes without database deletion; `stop` removes only this root's containers/network and preserves bind-mounted data.
- Provisioning remains install-only with no startup registration. An owner may explicitly opt an installed Temporal stack into the Linux user-systemd boot service; require lingering for login-independent startup. It starts only Temporal and its PostgreSQL, retries controller startup failures, and does not monitor containers after readiness or start Operation workers. Keep container restart policies off and use systemctl for service-owned start/stop.
- Temporal's PostgreSQL, superuser credential and internal tables belong only to the Temporal subsystem. Future Operation databases need separately authorized provisioning, isolated database/role credentials and owner-scoped access (prefer a separate application PostgreSQL service); never pre-grant access or expose this database. Obtain workflow observations through Temporal APIs, not its internal tables.
- `sync-clock` aligns only the Docker VM clock on macOS hosts (where Docker always runs in a VM that pauses with host sleep): it reads the VM clock through the running PostgreSQL container and steps it to the host clock in a one-shot container from the pinned PostgreSQL image with only `CAP_SYS_TIME`, `--network none`, and `--pull never`. Elsewhere Docker shares the host kernel clock and the command changes nothing; never step a host clock.
- Document architecture restrictions whenever changing registry identities or container platforms.
- Leave live Docker/Hermes installation and live Discord delivery or thread creation unclaimed unless actually exercised.

## Skills

- `Host/.agents/skills/host-provision/SKILL.md` (`host-provision`): read before running `--plan`/`--prepare`/install, controlling Temporal, checking Hermes, verifying or cleaning a disposable install, handling a refusal, or after editing `Host/`.
