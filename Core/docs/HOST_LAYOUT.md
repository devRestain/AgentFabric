# Host layout and shared work paths

The catalog's `host_layout` defines the seed layout. Core is static material at `Core/`. Domain software lives under `Operations/`; reconstructable installations live under `Runtimes/`; mutable owner state lives under `States/`; durable domain knowledge lives under `Vaults/`; development and disposable material live under `Tmp/`. A project is an Operation's work context, so the layout has no top-level Projects directory.

After placing Core inside a user-designated Fabric root, an agent may read the catalog and create this structure itself, or run the generated POSIX shell script:

```sh
sh /absolute/fabric/root/Core/setup-host.sh /absolute/fabric/root
sh /absolute/fabric/root/Core/setup-host.sh /absolute/fabric/root example
```

The optional Operation ID creates source, runtime, state, work, artifacts, and exchange directories for that owner. The script creates directories and the relative shared path configuration only. It preserves existing files, rejects symlinks and path conflicts, and accepts an existing configuration only when its exact bytes match. Existing data needs an explicitly selected adoption or migration; directory creation does not convert it.

`States/System/Fabric/paths.json` contains relative paths and a layout version. Resolve them against the designated Fabric root when configuring an Operation or its agent. Keep physical paths in private local configuration; logical public ResourceReference values never carry them. Each Operation may choose a concrete backend and additional private layout while exposing the same contracted identities and ownership.

The setup script needs a POSIX shell and basic local utilities. Reading this seed needs no interpreter, container, service, account, or dependency installation. The seed does not edit global shell settings or automatically start software.

## Optional Core-only provisioning

`setup-host.sh` remains directory-only and executable layout 1.0.0 is unchanged. The separate `bootstrap-host.sh` optionally installs shared Temporal infrastructure and a scoped Hermes runtime from **Core alone**. Reading Core never requires these products. It does not adopt a current installation, copy account configuration, create Operation namespaces/clients/Workers, install a UI, or register autostart.

Prerequisites are preinstalled Python 3.11+, a POSIX shell, Git and extraction utilities for Hermes, and Docker with Compose and a reachable Linux daemon for Temporal. Network access and sufficient disk space are needed for installation, not planning/preparation. The helper never installs host prerequisites, global Python/npm packages, shell startup files, global launchers, or global PATH entries.

Hermes supports native macOS and **glibc Linux** on ARM64/x86_64 in this helper. Linux must already supply `libatomic.so.1`, `libstdc++.so.6`, and `libgcc_s.so.1`; missing libraries are refused before PM can request a system package installation. Musl Linux and native Windows are not supported; use a supported Linux host/VM instead. The Temporal recipe fixes `linux/arm64` and the observed registry digests: run on ARM64 Docker, or explicitly provide working ARM64 emulation on an x86_64 Docker host. These digests are not a claim of multiarchitecture equivalence.

Hermes subprocesses also receive small runtime-local refusal commands ahead of host package managers and `sudo`; unexpected upstream native-library repair cannot silently install system packages. This affects only the scoped process environment, not the account's PATH.

Place this Core copy at `<root>/Core`; the canonical absolute root must already exist and must have no symlink ancestors. Spaces and Unicode are supported. Select `--component temporal`, `--component hermes`, or the default `all`:

```sh
ROOT='/absolute/disposable/fabric verification'
sh "$ROOT/Core/bootstrap-host.sh" --root "$ROOT" --plan
sh "$ROOT/Core/bootstrap-host.sh" --root "$ROOT" --prepare
# Preparation performs no download, daemon access, install, build, or startup.
sh "$ROOT/Core/bootstrap-host.sh" --root "$ROOT" --component temporal
sh "$ROOT/Core/bootstrap-host.sh" --root "$ROOT" --component hermes
```

Installation only pulls the Temporal images and installs/builds Hermes; **it starts no service**. Use these explicit commands afterward:

```sh
python3 "$ROOT/Services/temporal/service.py" start
python3 "$ROOT/Services/temporal/service.py" status
python3 "$ROOT/Services/temporal/service.py" stop
"$ROOT/Runtimes/Hermes-runtime/bin/hermes" --version
```

Temporal has no published host ports. `status` prints this root's project/network identity; an authorized Operation client joins that private network and uses `server:7233`. No namespace, worker queue, SDK client, Web UI, or domain mount is included. Explicit `start` waits for PostgreSQL, creates only missing shared databases, inspects actual schema-version tables, applies pending schemas, and waits for Server health. Repeating `start` preserves the databases. `stop` removes this project's containers/network but retains all private database bytes. No service has a restart/autostart policy.

### Installation ownership and pins

The helper materializes reconstructable assets in `Services/temporal/` and `Runtimes/Hermes-runtime/`, and durable host subsystem state in `States/System/Temporal/` and `States/System/Hermes/`. It does not change the shared path configuration, Operation State/source, or Vaults. PostgreSQL data and fresh private credentials live together in `States/System/Temporal/`; protect and back up both as host service state, not as an Operation export. Credential files are created with mode 0600 and are never printed. Runtime/service asset deletion must not delete or relocate this durable state.

The two nonsecret container bind-mount inputs, `setup-postgres.sh` and `dynamicconfig.yaml`, are materialized with mode 0644 so the containers' non-root user can read them on native Docker hosts. Private credentials and ownership markers remain mode 0600 within private host directories.

Temporal's recipe is the pin authority: PostgreSQL 16.14, Temporal Server/admin-tools 1.31.3, each with a registry digest and explicit ARM64 platform. Hermes installs the official `NousResearch/hermes-agent` repository at commit `bf0203a794a07aac3ff764972ab9087baa4e4f4e` (v0.22.5). Its committed `pm/lock.json`, `pm/uv.lock`, root `uv.lock`, and npm lockfiles control the managed tools and dependencies; Core does not maintain a second tool-version table. Upstream PM creates its own locked runtime and application generations with the default `all` extras; `agent-browser` and `cua-driver` remain omitted. Canonical upstream source completion builds the CLI/TUI/Web products, not Desktop.

Hermes gets a fresh durable home at `States/System/Hermes/` with `cli.expose_on_path: false`; profiles, sessions, configuration and its isolated subprocess `private-home/` remain there. Upstream PM also keeps its per-install generations in this home under `installs/`. Reconstructable managed tools, download caches and source/products remain under `Runtimes/Hermes-runtime/`; the wrapper explicitly binds `HERMES_RUNTIME_DIR` to that runtime's `tools/`. Its wrapper supplies these scoped paths only to its subprocess and does not inherit provider credentials or user Python/uv/npm/Git configuration. Configure the new private Hermes home explicitly if later authorized; existing profiles, sessions, `.env`, OAuth files and user configuration are not copied. Recreating missing runtime/service assets at the same root reuses a matching bootstrap-owned durable state directory; it never adopts an unowned home or changes its credential binding.

All selected destinations are checked before installation writes. Nonempty unowned directories, symlink ancestors/leaves, changed managed assets, another root's ownership marker, or a changed recipe are refused without overwriting. A matching completed rerun does not reinstall, rotate credentials, pull images, or restart services. An interrupted same-owned install resumes through Git/upstream PM and PostgreSQL schema state, without automatic data deletion. A database without its original credential file is refused. Do not run concurrent bootstrap/start operations against the same root; stop and reconcile a conflicting/changed installation explicitly rather than removing its ownership marker. Moving a materialized installation requires explicit reconstruction/rebinding because managed launchers and project identities are root-specific.

### Disposable exercise and cleanup

Use an unrelated fresh directory containing **only a Core copy**, not the current Services/Runtimes/States trees. Run plan/prepare, repeat prepare and compare generated recipes/credential bytes, then perform the selected installs and explicit Temporal start/status commands above. Run the Hermes version command without provider authentication, gateway startup, scheduled work, or model calls. Bootstrap behavior tests are maintained outside Core in `Tmp/CoreDevelopment/conformance/test_bootstrap_host.py`; offline tests are not proof of a real installation.

For a disposable root, `stop` is the safe ordinary cleanup. To remove all disposable installation data afterward, first check the exact root and preserve any desired evidence:

```sh
python3 "$ROOT/Services/temporal/service.py" stop
# Destructive: only for the fresh disposable root chosen above, never a live Fabric.
rm -rf -- "$ROOT/Services/temporal" "$ROOT/Runtimes/Hermes-runtime" \
  "$ROOT/States/System/Temporal" "$ROOT/States/System/Hermes"
```

No global Docker prune, volume deletion, credential copy, existing-service restart, or live Operation source/Core-pin migration is part of bootstrap.
