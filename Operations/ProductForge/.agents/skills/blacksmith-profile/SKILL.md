---
name: blacksmith-profile
description: Install, update, and verify the ProductForge `blacksmith` Hermes profile (`~/.hermes/profiles/blacksmith`) and `~/.local/bin/blacksmith` launcher — fresh creation from `default` without `--clone`, merging only ProductForge config keys via `hermes -p blacksmith config set`, copying tracked `SOUL.md`, backing up an existing profile first, non-attaching verification (config, skills, disposable `bs-probe` steer check), and starting `blacksmith` from a project root. Use only when the owner authorizes creating, updating, or verifying the live `blacksmith` Hermes profile or launcher.
---

# Blacksmith Hermes Profile

`Operations/ProductForge/AGENTS.md` and `Operations/ProductForge/SPEC.md` own
the ProductForge Manager contract. This skill is the install, update, and
verification procedure for the live `blacksmith` Hermes profile and its
launcher; it grants no authority on its own.

Creating or modifying `~/.hermes/profiles/blacksmith` or
`~/.local/bin/blacksmith` is a live host effect and requires explicit owner
authorization.

## Invariants

- **Never use `--clone`, `--clone-from`, or `--clone-all`** when creating
  `blacksmith`. Cloning copies another profile's `SOUL.md`, memories, plugins,
  and local skills (and local skills outrank `skills.external_dirs`, silently
  shadowing tracked skills). Always create a fresh profile from `default` with
  `--no-alias` only if absent.
- **Never touch other profiles or live terminals** (`default`, etc.).
- **Never overwrite `~/.hermes/profiles/blacksmith/config.yaml` wholesale.**
  Merge only the six keys declared in
  `Operations/ProductForge/hermes/blacksmith/config.yaml` via
  `hermes -p blacksmith config set`, leaving model selection, credentials,
  `_config_version`, and other profile-owned settings intact.
- **Never create a Hermes alias for `blacksmith`** (`--no-alias` keeps
  `~/.local/bin/blacksmith` reserved for the tracked launcher).
- **Never point `skills.external_dirs` at a `Tmp/worktrees/` path.** Always
  resolve the canonical live AgentFabric checkout root (`AF_ROOT`).
- **Never run bare `blacksmith` during automated verification** — it ends with
  `exec hc attach blacksmith`. `blacksmith status` is read-only; `blacksmith up`
  starts the live Manager and needs the owner's go-ahead. Use the disposable
  `bs-probe` procedure below for profile checks.

## Preflight

1. Confirm explicit owner authorization for the live profile/launcher change.
2. Set the paths:
   - `AF_ROOT`: canonical absolute path of the **live** AgentFabric checkout
     (for example `/path/to/AgentFabric`; must not be inside
     `Tmp/worktrees/`).
   - `SRC_ROOT`: checkout holding the tracked `SOUL.md` and `config.yaml`
     source (normally equal to `AF_ROOT`; during a pre-merge worktree task it
     may be that task's worktree while `AF_ROOT` remains the live checkout).
   ```sh
   AF_ROOT=$(cd /path/to/live/AgentFabric && pwd -P)
   SRC_ROOT="$AF_ROOT"   # or the task worktree path if installing before merge
   ```
3. Check prerequisites (read-only):
   ```sh
   hermes --version
   hc --version
   hermes profile list
   hc get blacksmith --json 2>/dev/null || true
   ```
   If a live `blacksmith` chat process is currently running inside the
   `blacksmith` terminal, stop or coordinate with the owner before changing the
   existing profile (and remember `SOUL.md` / config changes take effect cleanly
   on a new session).

## 1. Back up an existing profile or launcher first

If `~/.hermes/profiles/blacksmith` or `~/.local/bin/blacksmith` already exists,
back up the files that will be modified before touching anything. Store the
backup inside `~/.hermes/profiles/blacksmith/backups/` (never directly under
`~/.hermes/profiles/`, where Hermes scans for profile directories, and never
inside Git or `Vaults/`):

```sh
PROFILE_DIR="$HOME/.hermes/profiles/blacksmith"
LAUNCHER="$HOME/.local/bin/blacksmith"

if [ -d "$PROFILE_DIR" ] || [ -e "$LAUNCHER" ]; then
  BACKUP_DIR="$PROFILE_DIR/backups/blacksmith-profile-$(date -u +%Y%m%dT%H%M%SZ)"
  (umask 077 && mkdir -p "$BACKUP_DIR")
  [ -f "$PROFILE_DIR/config.yaml" ] && cp -p "$PROFILE_DIR/config.yaml" "$BACKUP_DIR/config.yaml"
  [ -f "$PROFILE_DIR/SOUL.md" ] && cp -p "$PROFILE_DIR/SOUL.md" "$BACKUP_DIR/SOUL.md"
  [ -e "$LAUNCHER" ] && cp -p "$LAUNCHER" "$BACKUP_DIR/blacksmith.launcher"
  echo "Backup saved to $BACKUP_DIR"
fi
```

## 2. Create the profile only if absent

Never pass `--clone`, `--clone-from`, or `--clone-all`. Unset
`HERMES_TUI_GATEWAY_URL` so creation runs locally against this machine's Hermes
home:

```sh
if [ ! -d "$HOME/.hermes/profiles/blacksmith" ]; then
  env -u HERMES_TUI_GATEWAY_URL hermes -p default profile create blacksmith --no-alias
fi
```

This initializes `~/.hermes/profiles/blacksmith` with `default`'s model choice
and shared OAuth logins, skips wrapper alias creation, and copies no memories,
`SOUL.md`, or skills from other named profiles.

## 3. Merge only the ProductForge config keys

Apply ONLY the six keys documented in
`Operations/ProductForge/hermes/blacksmith/config.yaml` using
`hermes -p blacksmith config set`. List-typed keys require valid YAML/JSON list
literals:

```sh
EXT_DIRS=$(python3 -c 'import json, sys; print(json.dumps([f"{sys.argv[1]}/Operations/ProductForge/.agents/skills", "~/.agents/skills"]))' "$AF_ROOT")

hermes -p blacksmith config set terminal.backend local
hermes -p blacksmith config set terminal.home_mode real
hermes -p blacksmith config set terminal.client_env_passthrough '["HC_SCOPE", "HC_TERMINAL_ID", "HC_TERMINAL_SOCKET", "HC_SESSION", "HC_SOCKET"]'
hermes -p blacksmith config set display.busy_input_mode steer
hermes -p blacksmith config set skills.external_dirs "$EXT_DIRS"
hermes -p blacksmith config set skills.auto_load '["herdr-core"]'
```

## 4. Install `SOUL.md` and check for shadowing local skills

Copy the tracked `SOUL.md` into the profile:

```sh
install -m 600 "$SRC_ROOT/Operations/ProductForge/hermes/blacksmith/SOUL.md" \
  "$HOME/.hermes/profiles/blacksmith/SOUL.md"
```

Check that no profile-local skill in `~/.hermes/profiles/blacksmith/skills/`
shares a name with a tracked skill (`herdr-core`, `blacksmith-profile`,
`spec-git`, `productforge-*`). If a duplicate exists, report it to the owner
before removing it.

## 5. Install the `~/.local/bin/blacksmith` launcher

The tracked source is `Operations/ProductForge/hermes/blacksmith/blacksmith`.
Install it unchanged (it is self-contained and needs only `hc`, `hermes`,
`git`, `python3` and `sha256sum`):

```sh
install -d -m 755 "$HOME/.local/bin"
install -m 755 "$SRC_ROOT/Operations/ProductForge/hermes/blacksmith/blacksmith" \
  "$HOME/.local/bin/blacksmith"
bash -n "$HOME/.local/bin/blacksmith"
cmp -s "$SRC_ROOT/Operations/ProductForge/hermes/blacksmith/blacksmith" \
  "$HOME/.local/bin/blacksmith"
```

If a `blacksmith` terminal from the earlier kept-shell launcher exists
(`hc get blacksmith --json` shows `"keep": true`), confirm with the owner that
no conversation is in progress, end Hermes there with `/exit`, then
`hc kill blacksmith; hc rm blacksmith`. Killing a running Hermes instead
leaves its chat marked open in the gateway for some minutes.

## 6. Verify without attaching

Do **not** invoke `~/.local/bin/blacksmith` during verification (it attaches
interactively and starts the live `blacksmith` host terminal).

### 6.1 Config, SOUL, launcher, and skills

```sh
for key in \
  terminal.backend \
  terminal.home_mode \
  terminal.client_env_passthrough \
  display.busy_input_mode \
  skills.external_dirs \
  skills.auto_load; do
  printf '%s = ' "$key"
  hermes -p blacksmith config get "$key"
done

cmp -s "$SRC_ROOT/Operations/ProductForge/hermes/blacksmith/SOUL.md" \
  "$HOME/.hermes/profiles/blacksmith/SOUL.md"
test -x "$HOME/.local/bin/blacksmith"
hermes -p blacksmith skills list
```

Expected:
- All six config keys print the exact values from step 3 with no unknown-key
  warnings.
- `cmp -s` exits 0 for `SOUL.md` and the launcher; `~/.local/bin/blacksmith` is
  executable and passes `bash -n`.
- `hermes -p blacksmith skills list` includes `herdr-core` (from
  `~/.agents/skills`) and any ProductForge skills currently present under
  `$AF_ROOT/Operations/ProductForge/.agents/skills`. (If that directory does
  not exist yet on disk in `$AF_ROOT` before a PR merge, Hermes skips it
  without error and activates it automatically once merged; note that
  explicitly in your report.)

### 6.2 Disposable chat probe (OSC 7501 status, role, and `steer` check)

Run a disposable interactive `hermes -p blacksmith chat` pane inside a private
scratch directory (never a live project repository or State path):

```sh
SCRATCH_DIR="/path/to/private/scratch"
mkdir -p "$SCRATCH_DIR"
hc run --bg --name bs-probe --cwd "$SCRATCH_DIR" -- \
  env -u HERMES_TUI_GATEWAY_URL hermes -p blacksmith chat
```

1. **Readiness & OSC 7501 status:** wait with `hc wait bs-probe` and inspect
   `hc get bs-probe --json`. Confirm `state` is `live` and `status` reports
   Hermes OSC 7501 fields (`app`, `state`, e.g., `idle`).
2. **Role check:** send one short question about its role:
   ```sh
   hc send bs-probe "너의 역할과 금지 경계를 두 문장으로만 답해줘."
   hc wait bs-probe
   hc read bs-probe --lines 80
   ```
   Confirm the reply is concise Korean reflecting `SOUL.md` (ProductForge
   Manager, no product code / spec text / PR approval, mode derived from
   `Vaults/Specs` and PR state).
3. **Steer check (`display.busy_input_mode: steer`):** ask the probe to run a
   ~20-second shell command so it stays busy in a tool call, confirm
   `hc get bs-probe --json` reports `status.state: "working"`, then send a
   short mid-turn message while that command is still executing:
   ```sh
   hc send bs-probe "터미널에서 'sleep 20 && echo PROBE_DONE'을 실행하고 결과를 알려줘."
   # Wait until the tool call is actively running (confirm working status via hc get)
   hc send bs-probe "참고: 끝날 때 STEER_ACK 한 단어도 같이 적어줘."
   hc wait bs-probe
   hc read bs-probe --lines 120
   ```
   Confirm from `hc read`:
   - Hermes accepted the mid-turn message as a steer (`⏩ Steered:` /
     `steered into the current run`, **not** `Redirected current turn`),
   - the 20-second command completed (`PROBE_DONE`) without being interrupted,
     and
   - the final response incorporated the steered note (`STEER_ACK`).
4. **Cleanup (mandatory):** kill and remove the disposable probe immediately
   and confirm it is gone:
   ```sh
   hc kill bs-probe
   hc rm bs-probe
   hc ls
   ```

## 7. Starting and entering `blacksmith` (normal user operation)

| Command | Effect |
|---|---|
| `blacksmith` | from the project root: start if needed, then attach |
| `blacksmith up` | start if needed, no attach (idempotent) |
| `blacksmith status` | read-only: address, project, this directory's session |
| `hc attach blacksmith` | enter only; `--observe` to watch without typing |
| `Ctrl+\` | detach; closing the attaching terminal also leaves it running |

- The `blacksmith` hc terminal's program is Hermes itself, started through an
  interactive login of the account shell:
  `hermes -p blacksmith chat -c blacksmith-<repo-slug>-<path-hash> --create-if-missing`
  from the project root (`git rev-parse --show-toplevel || pwd -P`). There is
  no kept shell and nothing is typed into a terminal.
- `/exit` ends Hermes and finishes the terminal; the next `blacksmith` starts
  a new terminal (new address) that resumes the same named session.
- One Manager per machine. Run from another project while it is live and it
  refuses (`up` exits 1); `/exit` there first to switch projects.
- Because the address changes across restarts, a resumed session can hold a
  stale `HC_TERMINAL_ID`: children launched from it get no parent and
  `hc wait --children` returns at once. Collect panes only by name
  (`hc wait <name>`), never by `--children`.
- Two clients attached at once share one input; keep the second `--observe`.

## Report

Record verbatim:
- Whether `blacksmith` was newly created or updated (and the backup directory
  path if updated),
- The exact `hermes -p blacksmith config get` outputs for all six keys and
  `hermes -p blacksmith skills list` findings (including whether
  `$AF_ROOT/Operations/ProductForge/.agents/skills` existed on disk yet),
- The disposable `bs-probe` observations (OSC 7501 status, role reply, steer
  vs redirect confirmation, and `hc kill`/`hc rm` cleanup),
- Confirmation that other profiles (`default`) were untouched and that bare
  `~/.local/bin/blacksmith` was not invoked.
