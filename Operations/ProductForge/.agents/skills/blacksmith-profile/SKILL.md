---
name: blacksmith-profile
description: Install, update and verify the ProductForge `blacksmith` Hermes profile (`~/.hermes/profiles/blacksmith`), its settings, `SOUL.md` and the `~/.local/bin/blacksmith` launcher — creation from `default` without `--clone`, `python -m productforge.blacksmith check|apply` for the tracked settings (with backup, bundled-skill opt-out, SOUL and launcher install), a disposable `bs-probe` session check, and how the owner starts and enters `blacksmith`. Use only when the owner authorizes creating, updating or verifying the live profile or launcher.
---

# Blacksmith Hermes Profile

`Operations/ProductForge/AGENTS.md` and `Operations/ProductForge/SPEC.md` own
the ProductForge Manager contract. This skill is the install, update and
verification procedure for the live `blacksmith` Hermes profile and its
launcher; it grants no authority on its own.

Creating or modifying `~/.hermes/profiles/blacksmith` or
`~/.local/bin/blacksmith` is a live host effect and requires explicit owner
authorization.

## What is tracked

- `Operations/ProductForge/hermes/blacksmith/config.json`: every profile
  setting ProductForge owns, each with its reason (model, reasoning effort,
  enabled toolsets, skill binding, memory and background review off, deny
  rules). `{AF_ROOT}` stands for the live checkout. Profile settings not
  listed there (credentials, `_config_version`, owner choices) are never
  touched.
- `hermes/blacksmith/SOUL.md` and the launcher `hermes/blacksmith/blacksmith`.

The Manager's skill binding: it uses the tracked Manager skills
(`Operations/ProductForge/.agents/skills`, with `typesafe-ai` disabled) and
`herdr-core`; `herdr-core` and `productforge-mode` are always loaded. Bundled
Hermes skills are opted out, repository skills of the project root are not
discovered, and worker skills (`worker-skills/`) are never mounted.

## Invariants

- **Never use `--clone`, `--clone-from` or `--clone-all`** when creating the
  profile: cloning copies another profile's `SOUL.md`, memories, plugins and
  local skills, and local skills shadow tracked ones.
- **Never touch other profiles or live terminals** (`default`, etc.).
- **Never overwrite `~/.hermes/profiles/blacksmith/config.yaml` wholesale**;
  change settings only through `python -m productforge.blacksmith apply`.
- **Never create a Hermes alias for `blacksmith`** (`--no-alias` keeps
  `~/.local/bin/blacksmith` reserved for the tracked launcher).
- **`skills.external_dirs` always names the live checkout**, never a
  `Tmp/worktrees/` path; the tool refuses a worktree as `--af-root`.
- **Never run bare `blacksmith` during automated verification** — it ends with
  `exec hc attach blacksmith`. `blacksmith status` is read-only; `blacksmith up`
  starts the live Manager and needs the owner's go-ahead.

## 1. Preflight

```sh
R=/path/to/live/AgentFabric          # live checkout (never Tmp/worktrees/)
PY="$R/Runtimes/productforge/.venv/bin/python"
hermes --version; hc --version; hermes profile list
hc get blacksmith --json 2>/dev/null || true
```

If `blacksmith` is live, confirm with the owner that no conversation is in
progress; settings and `SOUL.md` apply to the next session. Run the tool from
the checkout whose tracked files you install (the live checkout, or a task
worktree before merge with `PYTHONPATH=<worktree>/Operations/ProductForge/src`
and `--af-root "$R"`).

## 2. Create the profile only if absent

```sh
if [ ! -d "$HOME/.hermes/profiles/blacksmith" ]; then
  env -u HERMES_TUI_GATEWAY_URL hermes -p default profile create blacksmith --no-alias
fi
```

## 3. Check, apply, check

```sh
"$PY" -m productforge.blacksmith show --af-root "$R"    # settings and reasons
"$PY" -m productforge.blacksmith check --af-root "$R"   # read-only, exit 1 on any difference
"$PY" -m productforge.blacksmith apply --af-root "$R"
"$PY" -m productforge.blacksmith check --af-root "$R"   # must print nothing and exit 0
```

`apply` first copies `config.yaml`, `SOUL.md` and the launcher into
`~/.hermes/profiles/blacksmith/backups/blacksmith-profile-<UTC>/`, then sets
each differing key with `hermes -p blacksmith config set` (re-reading it),
runs `hermes -p blacksmith skills opt-out --remove --yes` once (unmodified
bundled skills only), and installs `SOUL.md` (0600) and the launcher (0755).
A key Hermes refuses stops the run; report it instead of forcing it.

Then confirm the binding:

```sh
hermes -p blacksmith skills list     # 8 enabled tracked/external skills, typesafe-ai disabled, 0 builtin
hermes -p blacksmith tools list      # enabled: terminal, file, skills, todo, clarify
```

Check that no profile-local skill in `~/.hermes/profiles/blacksmith/skills/`
shares a name with a tracked skill; report a duplicate to the owner before
removing it.

## 4. Verify without attaching

### Disposable chat probe (OSC 7501 status, role, and `steer` check)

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

If `blacksmith` itself must pick up new settings, the owner (or you, with the
owner's go-ahead while it is idle) ends it with `/exit` and starts it again
with `blacksmith up` from the project root; wait until the old terminal is
`finished` before `up`. Never kill a running Hermes: its chat stays marked
open in the gateway for minutes.

A resumed session keeps the model it last used, not `model.default`
("세션에서 모델 복원됨"). After a model change, switch the running session once
with `/model <model>` (send the characters with `hc keys`, then `enter`; a
second `enter` may be needed to close the completion menu).

## Starting and entering `blacksmith` (normal user operation)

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

Record: created or updated (and the backup directory), the `check` output
before and after `apply`, the `skills list` and `tools list` findings, the
disposable `bs-probe` observations and cleanup, whether `blacksmith` was
restarted, and that other profiles were untouched.
