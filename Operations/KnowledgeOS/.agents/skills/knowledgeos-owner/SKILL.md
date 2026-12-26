---
name: knowledgeos-owner
description: Owner-authorized live host operation of KnowledgeOS — install or refresh the Runtime venv, write owner.json, create the Temporal namespace, bind the owner's pi login and install the Owner LaunchAgent (dry-run first), start and stop the Owner, and run the maintenance CLI (health, vault-check, index, standardize, job run, reconcile, work export) with what each changes. Use only when the owner asks for live KnowledgeOS Runtime, Owner, profile or maintenance work; source work and tests belong to knowledgeos-dev.
---

# KnowledgeOS Owner Operations

`Operations/KnowledgeOS/AGENTS.md` owns the boundaries: Vault, State
(`States/Operations/knowledgeos/`) and Runtime stay separate and unnested;
State, Runtime and credentials stay outside Git and the Vault; source Core
adoption is separate from live State migration and Runtime activation; ExOps is
loopback-only. The root `AGENTS.md` owns Git and worktree isolation. This skill
is the procedure and grants no authority: each step below that installs,
starts or stops, writes Runtime, State or the pi login binding, creates a Temporal
namespace, runs a job (models, Discord, Vault writes) or records a
reconciliation needs an owner request that names it. "Install the Runtime" does
not authorize a start. Source changes and tests use `knowledgeos-dev`;
Obsidian plugin, profile and device work uses `knowledgeos-obsidian`.

## Paths and ports

| What | Where |
|---|---|
| Source (editable install target) | `Operations/KnowledgeOS/`, `OperationKit/` in the live checkout |
| Runtime | `Runtimes/knowledgeos/`: `.venv`, `logs/`, `owner.json` (the path passed as `--config`) |
| State | `States/Operations/knowledgeos/` |
| Vault | `Vaults/KnowledgeHub/` (a separate repository) |
| pi agent directory | `Runtimes/knowledgeos/harness/pi/`, with only the owner's login linked from their pi configuration |
| Host Temporal | `Runtimes/Temporal-runtime/service.py` (Host unit; `Host/.agents/skills/host-provision/SKILL.md`), frontend `127.0.0.1:7233` |
| Owner / ExOps | `127.0.0.1:8765` unless `owner.json` `port` says otherwise |

Run from the live checkout root, with `R` its absolute path and
`KOS="$R/Runtimes/knowledgeos/.venv/bin/knowledgeos"` (the console
script of `pyproject.toml`; `python -m knowledgeos.cli` is the same). `CFG` is
the `owner.json` path. The LaunchAgent plist records the interpreter that ran
`install service`, so run step 5 with this `$KOS`.

## 0. Preflight

For the operating Mac's one-time Hermes-to-Work 3 transition, use the [Work 3 cutover prompt](../../prompts/owner-cutover-work3.md).

1. Confirm which of steps 1–7 the owner authorized; leave the Owner and Host
   Temporal in the run state you found them unless told otherwise.
2. Install only from the live checkout at the revision the owner approved,
   with a clean `git status`. The install is editable, so the running code is
   that working tree; never install from a task worktree, which `branch-flow`
   removes.
3. `python3 Core/tools/seed.py check KnowledgeOS` (read-only) passes, so source
   adoption (`config/core-adoption.json`) is current before any live adoption.
4. Before a live Runtime or State change, make a recoverable backup of
   `States/Operations/knowledgeos/` and the Runtime (the Core 0.21.1 live
   adoption did, `KNOWLEDGEOS_CORE_021_LIVE_ADOPTION`).
5. Credentials (System One, Host Notify bot, models) are the owner's: never
   read, print, copy or write them into config, plist, Git or the Vault.

## 1. Runtime venv — writes only `Runtimes/knowledgeos/.venv`

```sh
UV_PROJECT_ENVIRONMENT="$R/Runtimes/knowledgeos/.venv" \
  uv sync --project "$R/Operations/KnowledgeOS" --frozen --no-dev
"$KOS" --help        # imports the package
```

`--frozen` follows `uv.lock` without re-locking and `--no-dev` omits
pytest/ruff; `knowledgeos` and `operationkit` install editable
(`[tool.uv.sources]`). Use uv 0.8.14 (`mise.toml`). Add `--dry-run` first to
see the plan. It does not start the Owner or rewrite State. An installation still at
the former `Runtimes/knowledgeos-runtime/` moves only in an owner-approved activation:
create the new venv (a venv cannot be moved), copy `owner.json` with `runtime` and
any path into the old folder updated, then step 5 again because the plist embeds
absolute paths. Keep the old folder until the new Owner passes health. The pi agent
directory `Runtimes/knowledgeos/harness/pi/` stays where it is.
A runtime binding update is not a history migration. With ingress and jobs
paused, verify that no Work or Action is still running in the old Temporal
namespace/queue and that State has no admitted/running request or unresolved
in-flight dispatch. A stopped Owner is not drain proof. List pending C2 previews
separately and ask the owner how to dispose of them under the old binding; never
apply them under the new binding. Preserve terminal unknowns and retained
responses. Work history `knowledgeos.work.v1` is not replayed by the `v2` worker.

## 2. `owner.json`

Required: `vault`, `state`, `runtime` (absolute, or relative to the config file;
they must not equal or nest in each other). Optional: `root` (control root,
default this Operation), `host` (`127.0.0.1` or `localhost` only), `port`
(default 8765), `instance_id` (default `knowledgeos-local`), `workers` (4),
`settings`. Unknown top-level keys are rejected.

```json
{
  "vault": "/abs/Vaults/KnowledgeHub",
  "state": "/abs/States/Operations/knowledgeos",
  "runtime": "/abs/Runtimes/knowledgeos",
  "settings": {
    "runtime": {"address": "127.0.0.1:7233", "namespace": "knowledgeos"},
    "pi": {"node": "/abs/node", "cli": "/abs/pi-1.10.0/dist/bundle/cli.js", "director_timeout_seconds": 600}
  }
}
```

| Setting | Meaning |
|---|---|
| `runtime.address`, `namespace` | Host Temporal frontend (default `127.0.0.1:7233`, `knowledgeos`); also `task_queue`, `connect_timeout_seconds` (10), `activity_timeout_seconds` (120; Work model invocations stop before this window closes to allow cleanup and settlement) |
| `pi.node`, `pi.cli` | Absolute Node executable and pi 1.10.0 CLI entrypoint (not the managed shell launcher). Omit `settings.pi` for no model runner; model steps then fail visibly. |
| `pi.director_timeout_seconds` | Positive wall-clock budget for the free-text Director outside Work (default 600), shared by both turns and used during graceful drain. |
| `C3.semantic` | `ollama_url` (loopback only) and `model`; blank disables semantic search |
| `C7` | `scheduler_enabled` (true), `startup_delay_minutes` (3), `tick_seconds` (30) |
| `C8.notify_route_file` | Absolute path to the private notice route below; unset means no sends |
| `C9` | `lemnosisland_socket` and `lemnosisland_credential_file` (both absolute paths; keep the private credential outside Git and the Vault); `lemnosisland_timeout_seconds` (default 5). Leave both paths unset until the planned LemnosIsland receiver is available. |
| `system_one.api_key_file` | Absolute path of a private `0600` file outside Git and the Vault; absent means unconfigured |

Edit only what the owner asked; keep other keys as found.

### Optional Discord route (C8 and C12)

Host Notify is provisioned separately under [host-provision](../../../../../Host/.agents/skills/host-provision/SKILL.md).
The owner places the independent KnowledgeOS bot's token in Host's private
`States/System/Notify/bots/knowledgeos.json` and uses the materialized
`Runtimes/Notify-runtime/notify.py status` for an offline Host permission/format
check. This does not prove Discord identity, destination permissions or delivery.
Remove old `C8.discord_channel`, `C8.notifier_command` and
`C8.notifier_timeout_seconds` keys before enabling the new route; old destination
or command settings disable transport rather than falling back.

Point `settings.C8.notify_route_file` to an owner-owned `0600` JSON file outside
Git and the Vault. Only the owner should populate it, after independently
confirming the bot identity and private channel membership:

```json
{
  "operation": "knowledgeos",
  "route": "owner-notices",
  "audience": "private-owner",
  "channel": "123456789012345678",
  "generation": 1,
  "bot_revision": "bot-v1"
}
```

`channel` is a single numeric string: for an existing thread, use its thread
ID **as the channel ID**, not `parent:thread`. `bot_revision` is a non-secret
owner label (1–64 ASCII letters, digits, `.`, `_` or `-`, starting with a letter
or digit), never a token or token hash. Host status cannot detect a bot change;
remove the route before rotating credentials, then publish it atomically with a
new `bot_revision` and incremented `generation`. Also increment `generation`
for destination or audience changes. Removing the route revokes sends; route
changes do not resend retained notices. Notices raised while delivery is
unconfigured are not sent later when the route is enabled.
`/api/health` reports only local notifier readiness; a real Discord smoke
requires separate authorization with a disposable Vault and private channel.

## 3. Temporal namespace — one container run against Host Temporal

Host and Owner never create the namespace. After the owner has started Host
Temporal (`python3 Runtimes/Temporal-runtime/service.py start [--port PORT]`;
a non-default port must match `settings.runtime.address`), the Operation owner
runs once from the repository root (skip if `knowledgeos` already exists):

```sh
python3 Runtimes/Temporal-runtime/service.py status     # prints "private network: <name>"
HOST_TEMPORAL_NETWORK='<that private network name>'     # differs per checkout
docker run --rm --platform linux/arm64 --network "$HOST_TEMPORAL_NETWORK" \
  temporalio/admin-tools:1.31.3@sha256:76a70ead160808b54acdbc98944dfc07990d9637dda999118a2d9ee1f58b9bc9 \
  temporal operator namespace create --namespace knowledgeos --address server:7233
```

The image is the digest pin of `Host/temporal/compose.yaml`; a non-ARM64 Docker
host needs working ARM64 emulation (Host README). `README.md` says its own
change did not run this command: report the real outcome.

## 4. pi login and agent directory

With the Owner stopped and only on the owner's request, validate the configured
absolute executables and link the existing owner pi login. The owner signs in
with `pi --agent-dir "$HOME/.pi/agent" auth login openai-codex` if needed; do not
log in or out through the shared link. Never print or copy credentials.

```sh
"$PI_NODE" "$PI_CLI" --version   # the paths in settings.pi; must be 1.10.0
PI_AGENT="$R/Runtimes/knowledgeos/harness/pi"
install -d -m 700 "$PI_AGENT"
ln -s "$HOME/.pi/agent/auth.json" "$PI_AGENT/auth.json"   # first install only, never overwrite
PI_OFFLINE=1 "$PI_NODE" "$PI_CLI" --agent-dir "$PI_AGENT" auth check --provider openai-codex --no-refresh
```

An existing link must already point to the exact owner login path; stop on
anything else. Use a dedicated real directory with no personal settings or
`models.json`/prompt overrides. The Owner generates its own `settings.json`
and `mcp.json` on invocation. Remove obsolete private `settings.hermes` only
as part of the approved cutover. Before removing the old Hermes role profiles
and the Host Hermes install, hand their conversation records to LemnosIsland as
confidential L0 copies (its `AGENTS.md` owns the rule), then retire Hermes with the
host-provision skill's manual retirement note. The non-refresh check tests local credential readiness, not model
access. The console reports local configuration, not provider health; a live
smoke needs separate approval and disposable bindings.

### Swap a model binding

`"$KOS" bindings check --config "$CFG"` reads only the source bindings and
validates all roles and executors against KnowledgeOS's pi catalog. It needs
neither a running Owner nor provider authentication. A swap is a repository
change. With explicit owner approval, edit `config/role-bindings.json` in a
working checkout or run `knowledgeos bindings set ROLE EXECUTOR [EXECUTOR ...]
--config <working-config>` with the config's `root` pointing to that checkout's
`Operations/KnowledgeOS/`, for example `bindings set classifier pi:gpt-6.1-sol:high`.
The first executor is selected; later entries are eligible declarations, not
fallbacks. Run `bindings check` against the working checkout, report the changed
role and digest, and commit through the normal `branch-flow` / PR process. The
deploy checkout pulls the approved revision through `owner-update`, which stops
on a dirty checkout. Never edit bindings or run `bindings set` there.
Already admitted Work keeps its exact executors, including successors and
TeamReview. This check is not a provider smoke.

## 5. LaunchAgent — `"$KOS" install service --config "$CFG" [--label L] [--plist P] [--dry-run]`

macOS only (`launchctl`). `--dry-run` prints the plist and `launchctl` argv and
writes nothing; run it first. Without it: writes the plist (default
`~/Library/LaunchAgents/com.agentfabric.knowledgeos.owner.plist`) and
`<runtime>/logs/` (`owner.out.log`, `owner.err.log`), runs `launchctl bootout`
then `launchctl bootstrap gui/<uid> <plist>` (replacing a loaded service of the
same label), and ends loaded but not running (`RunAtLoad` and `KeepAlive` off).
The plist runs `<interpreter> -m knowledgeos.cli serve --config <CFG>
--start-host-temporal` with `PATH` for Host tooling; no pi environment or
credentials. The label must match
`[A-Za-z0-9][A-Za-z0-9._-]*`; a non-default label needs the same label in the
Thin Client settings, which the user owns.

## 6. Start and stop — each only on request

- **Foreground:** `"$KOS" serve --config "$CFG" [--start-host-temporal]`; prints
  `KnowledgeOS ExOps listening on <url>`; stops on SIGINT/SIGTERM. With
  `--start-host-temporal`, if `settings.runtime.address` is loopback and its port
  is closed, it runs `Runtimes/Temporal-runtime/service.py start --port PORT`
  (after `colima start` only when Docker is down and `colima` is on `PATH`);
  failures are logged and the Owner still starts.
- **Service:** start with `launchctl kickstart gui/$(id -u)/<label>`; stop with
  `launchctl kill SIGTERM gui/$(id -u)/<label>` (exactly what the Thin Client's
  **Owner 시작** / **Owner 중지** send). Confirm with `"$KOS" health`; allow
  about 180 s after a start for Docker and Temporal cold starts. Stop does not
  stop Temporal or Docker. Look for running Works (console Work list) before
  stopping.
- A start runs missed C7 schedule slots (after `startup_delay_minutes`),
  recovery and notifications, which can write the Vault and send Discord
  messages. Never start the Owner only to run a read-only check.

## 7. Maintenance CLI — needs a running Owner

Maintenance commands other than `serve`, `install` and `bindings` call the running Owner over
loopback; endpoint is `--endpoint URL`, else `--config` host and port, else
`$KNOWLEDGEOS_ENDPOINT`, else `http://127.0.0.1:8765`. Exit 0 success, 1
failed or unhealthy result, 2 usage, config or unreachable Owner. Invoke as
`"$KOS" <command> [args] --config "$CFG"` (for example `"$KOS" health --config
"$CFG"`, `"$KOS" standardize . --dry-run --config "$CFG"`).

| Command | What it does and changes |
|---|---|
| `health` | `GET /api/health`; changes nothing; 0 only when `healthy`. Read `blockers` and `dependencies` (semantic search, System One, notifier, role runner) |
| `vault-check` | Lists invalid YAML, conflict markers, duplicate IDs; changes nothing; 1 if any |
| `index verify` | Compares the index with the files; changes nothing; reports semantic readiness |
| `index rebuild` | Rebuilds the Owner's search index from the Vault; writes no note |
| `index embed` | Repeats `index.embed` Works until none pending or no progress; calls the local Ollama and writes vectors under `<State>/semantic/`; Work records in State |
| `standardize PATH --dry-run` | Prints planned changes and diffs for a Vault-relative note or folder (`.` = all); writes no note, though the request is recorded in State |
| `standardize PATH --apply` | Writes the C2 autofixes into Vault notes. Dry-run first and review the diff |
| `job run NAME` | Triggers a job from `config/jobs.json` and follows its separately admitted execution request; the trigger receipt only confirms triggering, exit 0 needs the execution to complete; a paused job is refused. `standardize` writes notes (C2 auto), `embed` calls Ollama, `curate` runs models and creates Proposals (at most 10 targets), `daily` writes the daily note and sends the task reminder, `digest` sends the Discord digest |
| `work export WORK_ID` | Prints one Work record; changes nothing |
| `reconcile UNKNOWN_ID --resolution applied\|not_applied --yes` | Records the owner's own observation of an unknown effect outcome; never reruns the effect; refused without `--yes`. Use only with the resolution the owner states |

`health`, `vault-check`, `index verify` and `work export` only need an Owner
that is already running. Every other row needs the owner's request naming it.

## Never

Start or stop the Owner, Host Temporal or Docker unasked; run against live State
from a worktree or test; hand-edit State records, `owner.json` keys the owner did
not name, the plist, or `.obsidian*`; bind beyond loopback or start Tailscale
Serve/Funnel; read or print credentials; rerun an effect whose outcome is
unknown.

## Report

State separately, with exact commands and outcomes: `deployment` (venv,
pi login link, LaunchAgent), `runtime` (`health` output summary),
`external_service` (pi model routes, Ollama, Discord, System One calls actually made),
what stayed `not_run`, the files changed by path, and whether the Owner and Host
Temporal are running or stopped at the end.
