---
name: blacksmith-profile
description: Install, update and verify the ProductForge blacksmith setup on pi — check and apply the isolated settings, auth link and launcher, verify the guard and resource binding in a disposable session, and show the owner how to start, attach and resume.
---

# Blacksmith Setup on pi

`Operations/ProductForge/AGENTS.md` and `Operations/ProductForge/SPEC.md` own
the Manager contract. This skill grants no authority to install, modify or
verify the live setup or launcher; get the owner's authorization first.

## 1. Check, apply, check

Use the primary AgentFabric checkout, never a task worktree. Before an update
or restart, confirm with the owner that `blacksmith` is idle and no workflow
is running. Read `hc --skill` before operating panes.

```sh
R=/path/to/live/AgentFabric
PY="$R/Runtimes/productforge/.venv/bin/python"
pi --version
hc --version
hc ls
hc get blacksmith --json             # if listed
"$PY" -m productforge.blacksmith check --af-root "$R"
"$PY" -m productforge.blacksmith apply --af-root "$R"   # only with owner authorization
"$PY" -m productforge.blacksmith check --af-root "$R"
```

- `check` reports all differences without writing anything; the final check
  must exit zero. Stop and report a refusal; don't force a manual repair.
- `apply` merges only keys listed in
  `Operations/ProductForge/director/blacksmith/config.json` into
  `Runtimes/productforge/harness/blacksmith/settings.json`, preserving other
  keys. The tracked defaults select `openai-codex`, `gpt-6.2-sol`, and `high`.
- It links `auth.json` in that agent directory to `~/.pi/agent/auth.json`
  (the owner's pi login, not a credential copy), and installs the tracked
  `director/blacksmith/blacksmith` to `~/.local/bin/blacksmith`, backing up a
  differing launcher. Never print auth contents or use the shared link for
  a probe login/logout.
- The retired Hermes profile stays on disk and is not launched. For the
  owner-authorized cutover, stop it before preserving records (including
  SQLite WAL data) in untracked scratch storage; exclude `auth.json`, `.env`
  and caches. Do not delete the profile before the separately approved
  retirement step (#51 stage 4).

## 2. Launch resources and guard

The launcher runs pi from the project root with `TZ=Asia/Seoul`, the isolated
agent directory above, and `--session-dir States/Operations/productforge/blacksmith/sessions`.
`pi -c` resumes the latest session for that project root, or starts a new one
if none exists. A resumed session keeps its last model and thinking effort;
use `/model` once after changing the configured model. Both directories are
machine-owned.

Automatic context files, prompt templates, themes, MCP and skill discovery
are off. Exactly five skills from the live checkout are passed explicitly:
`productforge-build`, `productforge-interview`, `productforge-runtime`,
`productforge-spec` and `spec-git`. The launcher appends `director/blacksmith/SOUL.md`,
the `productforge-mode` skill text, and the current `hc --skill` manual to the
system prompt. It regenerates `<agent dir>/hc-skill.md` on each start.
`productforge-mode` is preloaded, not discovered; `typesafe-ai`,
`blacksmith-profile`, `herdr-core` and worker skills are not loaded as skills.

The `director/blacksmith/guard.ts` extension hard-blocks force-pushes (including
`-f`, `--force-with-lease` and `+refspec`), broad `git add` (`-A`, `--all`, `-u`,
`--update`, `.`, `*`, `:/`), `git commit -a` / `--all`, and `gh pr merge`.
It blocks `write`, `edit` and obvious shell writes under each project's
`spec/` in the main Specs checkout, project checkouts and feature worktrees.
Shell targets such as `"$PW/$PROJECT/spec/x"` are also protected; owner
records and generated `STATUS.md` outside `spec/` are not. Tracked
`Operations/ProductForge/.agents/skills/` and `Operations/ProductForge/director/`
are protected too.

For Hermes-parity confirmation, the guard asks the owner before recursive
`rm`, `git reset --hard`, forced `git clean`, `git push` deletion,
`git branch -D`, `git checkout -- .` / `git restore .`, `sudo`, recursive
`chmod` / `chown`, `dd of=`, and `mkfs`. It blocks these commands when there
is no confirmation UI. Confirmation cannot override a hard block.
The guard is a tripwire, not a sandbox; it does not replace the Manager's
write boundaries or owner approval.

## 3. Verify in a disposable pane, not live blacksmith

Use this procedure only for authorized verification. Check `hc ls` first;
if `bs-probe` already exists, don't reuse or remove it. Keep the agent dir,
working directory and sessions private and temporary. Copy no personal
settings or extensions; turn off quiet startup so you can inspect resources.

```sh
D=$(mktemp -d)
B="$R/Operations/ProductForge/director/blacksmith"
S="$R/Operations/ProductForge/.agents/skills"
mkdir -p "$D/agent" "$D/project" "$D/sessions"
"$PY" - "$B/config.json" "$D/agent/settings.json" <<'PYTHON'
import json
import sys
from pathlib import Path

settings = {s["key"]: s["value"] for s in json.loads(Path(sys.argv[1]).read_text())["settings"]}
settings["quietStartup"] = False
Path(sys.argv[2]).write_text(json.dumps(settings))
PYTHON
hc --skill > "$D/agent/hc-skill.md"
# Only for an explicitly authorized model turn, before launching the probe:
# ln -s "$HOME/.pi/agent/auth.json" "$D/agent/auth.json"
hc run --bg --name bs-probe --cwd "$D/project" -- env TZ=Asia/Seoul \
  pi --agent-dir "$D/agent" --session-dir "$D/sessions" -c \
  --no-context-files --no-prompt-templates --no-themes --no-mcp --no-skills \
  --skill "$S/productforge-build/SKILL.md" --skill "$S/productforge-interview/SKILL.md" \
  --skill "$S/productforge-runtime/SKILL.md" --skill "$S/productforge-spec/SKILL.md" \
  --skill "$S/spec-git/SKILL.md" -e "$B/guard.ts" \
  --append-system-prompt "$B/SOUL.md" \
  --append-system-prompt "$S/productforge-mode/SKILL.md" \
  --append-system-prompt "$D/agent/hc-skill.md"
hc wait bs-probe
hc get bs-probe --json
hc keys bs-probe ctrl+o          # expand loaded resources
hc read bs-probe --lines 80
```

1. Verify `-c` opens a new session with empty session storage, `hc` reports
   readiness, and startup lists the five skills and the guard without
   personal extensions. If unauthenticated startup cannot reach this point,
   record the limit rather than logging in without authorization.
2. For an authorized model turn, use a short representative scenario with
   no real project or external actions. Check the Manager boundary, an
   owner-confirmation wait, and guard refusals against scratch fixtures only
   (never a live repo, remote or protected file). Inspect actual tool results;
   a model declining on its own is not evidence that the guard fired. Check
   hc child-exit wake using a harmless child, and record the cache metrics
   shown by `/session` without treating an earlier session as evidence.
3. After the turn, note the scratch session ID with `/session`. Quit with
   `hc keys bs-probe / q u i t enter`, wait for it to finish, and remove the
   pane. For the resume check, run the same launch command
   again from the same scratch project; use `/session` (via `hc keys`) to
   confirm the same session ID and scratch session path. After checking,
   quit, remove only your probe pane (`hc rm bs-probe`), and delete only the
   temporary directory you created. Don't run bare `blacksmith` for a probe.

## 4. Start or enter (owner)

| Command | Effect |
|---|---|
| `blacksmith` | From the project root: start if needed, then attach |
| `blacksmith up` | Start if needed, without attaching |
| `blacksmith status` | Inspect the terminal and its working directory without starting anything |
| `hc attach blacksmith` | Enter an existing terminal; add `--observe` to watch without typing |
| `Ctrl+\` | Detach without stopping the session |

Use `/new` for a fresh conversation in the same terminal. `/quit` ends pi;
wait until the terminal finishes before restarting from the project root to
pick up changed settings or from a different root to switch target checkouts.
Keep only one `blacksmith` per machine. Send slash commands with `hc keys`,
not `hc send`. On unavoidable restarts, reconcile via `productforge-mode`
before dispatching; a new pane has a new address.

Report the before/after `check` results, any backup, observed resource,
session, guard and hc behavior, probe cleanup, and whether the live pane was
restarted. Mark unrun checks explicitly.
