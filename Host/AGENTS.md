# Host Provisioning

`Host/` is the top-level host-provisioning directory in the repository map, separate from the `Core/` seed and Core's release manifest.

## Contents

- `provision.sh`: POSIX wrapper that checks Python 3.11+ and invokes `provision.py`.
- `provision.py`: repository-root-derived host provisioner for shared Temporal and scoped Hermes.
- `hermes_env.py`: scoped environment helper copied into the materialized Hermes runtime.
- `temporal/`: independently startable shared PostgreSQL, schema, and Temporal Server recipe:
  - `compose.yaml`: index-digest-pinned PostgreSQL, schema tools, and Temporal Server containers whose platform (`linux/arm64` or `linux/amd64`) `service.py` derives from the Docker daemon architecture.
  - `setup-postgres.sh`: one database's schema setup and versioned migration.
  - `service.py`: root-scoped `pull`, `start`, `stop`, `status`, and `sync-clock` controller.
  - `dynamicconfig.yaml`: static dynamic-configuration input for Temporal Server.
- `test_provision.py` and `Makefile`: offline stdlib unit tests for `--plan` and `--prepare`.

## Ownership

- Derive the repository root from `Host/provision.py`; reject symlink ancestors, non-canonical paths, and control characters.
- Materialize reconstructable runtime assets under `Runtimes/Temporal-runtime` and `Runtimes/Hermes-runtime`, marked with `.host-provision.json`.
- Preserve durable host subsystem state under `States/System/Temporal` (database bytes and private `credentials.json`) and `States/System/Hermes` (Hermes home, profiles, sessions, and `private-home/`).
- Derive the Temporal Compose project and private network identity from the canonical repository root.
- Publish only Temporal's frontend on `127.0.0.1:7233` for host-run Operation clients; `start --port` may select a loopback port in 1–65535. Keep PostgreSQL/schema solely on the internal private network and attach only Server to the additional non-internal publication network.
- Treat the unauthenticated loopback frontend as accessible to local host processes; do not widen its binding or publish other ports or a Web UI. Strip ambient `AF_TEMPORAL_*` selectors and report the actual running binding in `status`.
- Leave namespaces, clients, Workers, host credential integration, and domain software to their owning Operations.

## Invariants

- Install only after the read-only `--plan` preflight and only when the owner authorized the installation; `--prepare` materializes recipes offline.
- Invoke upstream Hermes PM and source completion rather than duplicating environment management or using a plain editable pip install.
- Refuse conflicting ownership, root, or recipe bytes without adopting, resetting, or deleting an existing installation.
- Query PostgreSQL schema state on every explicit `start` so interrupted setup resumes without database deletion; `stop` removes only this root's containers/network and preserves bind-mounted data.
- `sync-clock` aligns only the Docker VM clock on macOS hosts (where Docker always runs in a VM that pauses with host sleep): it reads the VM clock through the running PostgreSQL container and steps it to the host clock in a one-shot container from the pinned PostgreSQL image with only `CAP_SYS_TIME`, `--network none`, and `--pull never`. Elsewhere Docker shares the host kernel clock and the command changes nothing; never step a host clock.
- Document architecture restrictions whenever changing registry identities or container platforms.
- Leave live Docker/Hermes installation unclaimed unless actually exercised.

## Skills

- `Host/.agents/skills/host-provision/SKILL.md` (`host-provision`): read before running `--plan`/`--prepare`/install, controlling Temporal, checking Hermes, verifying or cleaning a disposable install, handling a refusal, or after editing `Host/`.
