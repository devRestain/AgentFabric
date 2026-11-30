---
name: sites-publish
description: Serve and publish the static AgentFabric Sites — local loopback preview with make -C Sites serve, the standalone operationkit.sites server and its flags, container port publishing, restart after manifest changes, private-tailnet exposure via a separately owner-authorized Tailscale Serve, and the Sites/_shared (hub, generator, assets, registration) change procedure. Use when previewing or serving Sites, preparing a tailnet publication, or changing shared Sites tooling.
---

# Sites Publish

`Sites/AGENTS.md` owns the serving, exposure and authorization policy, the root
`AGENTS.md` owns Git and deployment authorization, and the `operation-wiki`
skill (`.agents/skills/operation-wiki/SKILL.md`) owns per-Operation wiki build,
check, commit and report. This skill is the serving and `Sites/_shared`
procedure and grants no authority.

## Local preview

Host Python 3.12+ and `OperationKit/src` only; no Docker, no install. From the
repo root or a worktree root:

```sh
make -C Sites serve                              # hub + every registered Operation, port 8766
make -C Sites serve OPERATION=<id> PORT=<port>   # only that Operation's files
```

Makefile variables: `PYTHON` (default `python3`), `OPERATION` (becomes
`--owner`), `PORT` (default `8766`), `TAILNET_HOST` (becomes `--allowed-host`).
The target always binds `--host 127.0.0.1`. Serve only what is built: run the
build first (`operation-wiki` flow), since the server reads manifests, not
sources. Run it in the background (for example
`hc run --bg --name sites-preview ...`), use a port unique to the worktree,
and stop it afterwards. Local `Host` headers stay allowed.

## Standalone server

```sh
PYTHONPATH=OperationKit/src python3 -B -m operationkit.sites \
  --root Sites --port 8766 [--owner <id>] [--manifest <file>] \
  [--host 127.0.0.1] [--allowed-host <authority>]...
```

| Flag | Meaning |
|---|---|
| `--root` (required) | Directory holding `export-manifest.json` and the generated files (`Sites/`). |
| `--manifest` | Root manifest; default `<root>/export-manifest.json`. A symlink is refused. |
| `--host` | Bind address; default `127.0.0.1`. |
| `--port` | Default `8766`. |
| `--owner` | Serve only that Operation's manifest entries (`<id>` lowercase, as on disk). |
| `--allowed-host` | Extra exact `Host` authority (repeatable), e.g. the tailnet name. No wildcards, paths, `@`, `?`, `#`. |

Behavior to rely on: only exact manifest-listed files are served (GET/HEAD;
no API route, no directory listing, no `sites.json`, `_source`, `.git`);
traversal, hidden paths and symlinks are refused; the root manifest and each
registered Operation's `export-manifest.json` are read once at start, so
**restart the static Sites server after every build or merge that changes a
manifest**. Restart only this server, never an Operation Owner or runtime.

## Container

Bind `--host 0.0.0.0` only inside the container and publish the port to
loopback only: `-p 127.0.0.1:<port>:<port>`. Never publish on all host
interfaces. A container is optional; the standard path is `make -C Sites serve`.

## Private-tailnet publication (owner-authorized host action)

Documentation, generation and local preview never run this. Only on the
owner's explicit request, with an explicit host:

1. Serve the static Sites on loopback with the tailnet authority allowed:

   ```sh
   make -C Sites serve PORT=<port> TAILNET_HOST=<host>.<tailnet>.ts.net
   ```

   (or the standalone command with `--allowed-host`).
2. The owner runs on the host, separately:

   ```sh
   tailscale serve --bg http://127.0.0.1:<port>
   ```

Serve's private-tailnet access control is the entry boundary. Report the exact
host and port used. A changed publication is followed by a server restart
(see above).

## Shared Sites change (`Sites/_shared` unit)

Scope: anything in `Sites/` outside Operation directories — `Makefile`,
`build_sites.py`, `site_checks.py`, `test_sites.py`, `sites.json`, `content/`,
the hub (`Sites/index.html`, `Sites/export-manifest.json`, `Sites/assets/`),
and shared AGENTS/README/skills. Reusable rendering belongs in
`OperationKit/`, Operation-specific diagrams and adapters in
`Sites/<id>/_diagrams.py` and `_adapter.py`; never in shared tooling.

1. Follow `branch-flow` steps 0–2 with `W=Sites/_shared`; it opens only after
   the OperationKit changes it depends on are in `dev/structure` and the
   Operation changes it depends on are in `main`.
2. Change authored shared files only; generated files are never hand-edited.
3. Once, in the integration worktree `Tmp/worktrees/Sites/_shared`, run a full
   build because shared output changed for every site:

   ```sh
   make -C Sites build
   make -C Sites check
   make -C Sites test
   ```

   Fix source on failure, never the output or the checks. A pure Makefile,
   test or documentation change needs no full build when the generated output
   is unaffected; say so in the report.
4. Browser check as in `operation-wiki` step 4 (hub plus at least one
   Operation), when a surface or asset changed.
5. Commit authored and generated files together (with
   `WT=<abs>/Tmp/worktrees/Sites/_shared`), staging each authored file, the
   hub files (`Sites/index.html`, `Sites/export-manifest.json`,
   `Sites/assets/`), and each affected `Sites/<id>/` generated path explicitly
   as listed by `git status`; never `git add -A`, `git add .`, `git add -u`,
   or `git commit -a`:

   ```sh
   git -C "$WT" status --short                    # review every changed path
   git -C "$WT" add -- <path> [<path> …]          # each authored/generated path explicitly
   git -C "$WT" diff --cached --stat              # staged set = intended set
   git -C "$WT" commit -m "<type>(<scope>): <subject>" -m "- what changed and why"
   ```
6. Continue with `branch-flow` step 5. Its full build already carries every
   `Sites/<id>` output; later `Sites/<id>` units regenerate in their own
   streams after the structure PR is merged into `main` and synced.

Documentation-only edits limited to `Sites/AGENTS.md`, `Sites/README.md`,
`.agents/skills/operation-wiki/SKILL.md` or this skill need no build; verify
each claim against the Makefile and sources instead.

## Never

- Listen on a non-loopback host outside a container, publish all interfaces,
  or use Funnel / any public-internet exposure.
- Start Tailscale Serve, an Operation Owner or a runtime as part of
  documentation, generation or preview work.
- Serve `sites.json`, `_source`, `.git`, State, Vault, credentials or any file
  not in a manifest.
- Treat `make -C Sites check` or a running preview as proof of Operation
  execution or deployment.

## Report

State separately: build/check/test commands and outcomes; static and browser
evidence; and publication — local preview only (port, owner scope), or the
exact owner-authorized action performed (host, port). Mark unrun checks.
