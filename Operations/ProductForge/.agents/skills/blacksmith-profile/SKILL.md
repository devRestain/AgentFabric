---
name: blacksmith-profile
description: Install, update and verify the ProductForge blacksmith setup on pi — check and apply the isolated settings, auth link and launcher, verify the guard and resource binding in a disposable session, and show the owner how to start, attach and resume.
---

# Blacksmith Setup on pi

The tracked source is `Operations/ProductForge/director/blacksmith/`.
Get owner authorization before installing, modifying or verifying the live setup.

## 1. Check, apply, check

Use the primary AgentFabric checkout, never a task worktree. Before an update
or restart, confirm with the owner that every `<project>.blacksmith` is idle and
no workflow is running. Read `hc --skill` before operating panes.

```sh
R=/path/to/live/AgentFabric
PY="$R/Runtimes/productforge/.venv/bin/python"
pi --version
hc --version
hc ls
blacksmith                           # lists blacksmiths and furnaces
"$PY" -m productforge.blacksmith check --af-root "$R"
"$PY" -m productforge.blacksmith apply --af-root "$R"   # only with owner authorization
"$PY" -m productforge.blacksmith check --af-root "$R"
```

- `check` reports all differences without writing anything; the final check
  must exit zero. Stop and report a refusal; don't force a manual repair.
- `apply` merges only keys listed in
  `Operations/ProductForge/director/blacksmith/config.json` into
  `Runtimes/productforge/harness/blacksmith/settings.json`, preserving other
  keys. Read that file for the configured defaults.
- It merges `config/harness/pi-trust.json` into `trust.json` there, so pi trusts
  this checkout but not `Tmp/worktrees/External` or other projects.
- It links `auth.json` in that agent directory to `~/.pi/agent/auth.json`
  (the owner's pi login, not a credential copy), and installs the tracked
  `director/blacksmith/blacksmith` to `~/.local/bin/blacksmith`, backing up a
  differing launcher. Never print auth contents or use the shared link for
  a probe login/logout.
- The Hermes blacksmith profile was retired and removed.

## 2. Launch resources and guard

Read the tracked `blacksmith` launcher for the expected launch arguments,
resource bindings and session paths; read `guard.ts` for the expected hard
blocks and confirmation behavior. The guard is a tripwire, not a sandbox.
A resumed pi session retains its selected model and thinking effort; use
`/model` after changing the configured defaults if the session needs to pick
up the change.

## 3. Verify in a disposable pane, not live blacksmith

Use this procedure only for authorized verification. Check `hc ls` first;
if `bs-probe.blacksmith` already exists, don't reuse or remove it. Keep the agent dir,
working directory and sessions private and temporary. Copy no personal
settings or extensions; turn off quiet startup so you can inspect resources.

```sh
D=$(mktemp -d)
B="$R/Operations/ProductForge/director/blacksmith"
OP="$D/af/Operations/ProductForge"
mkdir -p "$D/agent" "$D/project" "$OP/director" "$OP/.agents"
cp -a "$B" "$OP/director/"
cp -a "$R/Operations/ProductForge/.agents/skills" "$OP/.agents/"
"$PY" - "$B" "$D" <<'PYTHON'
import json
import shlex
import sys
from pathlib import Path

source, scratch = map(Path, sys.argv[1:])
settings = {s["key"]: s["value"] for s in json.loads((source / "config.json").read_text())["settings"]}
settings["quietStartup"] = False
(scratch / "agent/settings.json").write_text(json.dumps(settings))
launcher = (source / "blacksmith").read_text()
for key, old, value in (
    ("af_root", "''", scratch / "af"),
    ("agent_dir", "''", scratch / "agent"),
):
    line = f"\n{key}={old}\n"
    if launcher.count(line) != 1:
        raise SystemExit(f"probe refused: expected one {key} assignment")
    launcher = launcher.replace(line, f"\n{key}={shlex.quote(str(value))}\n")
(scratch / "launcher").write_text(launcher)
PYTHON
# Only for an explicitly authorized model turn, before launching the probe:
# ln -s "$HOME/.pi/agent/auth.json" "$D/agent/auth.json"
(cd "$D/project" && bash "$D/launcher" bs-probe up)
hc get bs-probe.blacksmith --json
hc keys bs-probe.blacksmith ctrl+o   # expand loaded resources
hc read bs-probe.blacksmith --lines 80
```

1. Verify the launcher opens a new scratch session, `hc` reports readiness,
   and observed startup resources match the tracked launcher with no personal
   extensions. If unauthenticated startup cannot reach this point,
   record the limit rather than logging in without authorization.
2. For an authorized model turn, use a short representative scenario with
   no real project or external actions. Check the Director boundary, an
   owner-confirmation wait, and guard refusals against scratch fixtures only
   (never a live repo, remote or protected file). Inspect actual tool results;
   a model declining on its own is not evidence that the guard fired. Check
   hc child-exit wake using a harmless child, and record the cache metrics
   shown by `/session` without treating an earlier session as evidence.
3. After the turn, note the scratch session ID with `/session`. Quit with
   `hc keys bs-probe.blacksmith / q u i t enter`, wait for it to finish, and remove the
   pane. For the resume check, run the same launch command
   again from the same scratch project; use `/session` (via `hc keys`) to
   confirm the same session ID and scratch session path. After checking,
   quit, remove only your probe pane (`hc rm bs-probe.blacksmith`), and delete only the
   temporary directory you created. Don't run the installed `blacksmith` for a probe.

## 4. Start or enter (owner)

| Command | Effect |
|---|---|
| `blacksmith` | List every project's blacksmith and furnace |
| `blacksmith <project>` | From the target checkout: start if needed, then attach |
| `blacksmith <project> up` | Start if needed, without attaching |
| `blacksmith <project> status` | Inspect the terminal and its working directory without starting anything |
| `hc attach <project>.blacksmith` | Enter an existing terminal; add `--observe` to watch without typing |
| `Ctrl+\` | Detach without stopping the session |

Use `/new` for a fresh conversation in the same terminal. `/quit` ends pi;
wait until the terminal finishes before restarting from the project root to
pick up changed settings or from a different root to switch target checkouts.
Each project has its own session, so several can be open at once. Use
`productforge-mode` §4 to park or resume a project and §5 for unavoidable
restart reconciliation.

Report the before/after `check` results, any backup, observed resource,
session, guard and hc behavior, probe cleanup, and whether the live pane was
restarted. Mark unrun checks explicitly.
