# Revision 2 live setup, 2026-12-04

Observations by the orchestrating agent on host `Kyusnotebook` (hc 0.1.21,
Hermes 0.23.5, temporal CLI 1.10.1) after the owner merged AgentFabric PR #36
and SpecHub PR #3 and pulled the live checkout (`main` at `b1535b5`). No
revision 2 spec workflow (`SpecOutlineWorkflow`, `SpecCycleWorkflow`) has run
live yet; these are setup and transport checks only.

## Worker restart

Before the restart `temporal workflow list` with `ExecutionStatus="Running"`
returned no workflow in namespace `productforge`, and cluster health was
`SERVING`. The revision 1 worker (pid 119115) was stopped with `hc kill`, and
`python -m productforge.worker` was started as `pf-worker` from the live
checkout with `--no-notify --outlive-parent`. Its log reported
`ProductForge Worker ready` and `temporal task-queue describe` showed workflow
and activity pollers for the new pid 1319780.

## Notify runtime and Discord threads

The installed `Runtimes/Notify-runtime/notify.py` differed from
`Host/notify/notify.py`; provisioning refused it as a changed recipe. Following
the host-provision "Updating an installed Notify recipe" procedure, the file
and both ownership markers were replaced; `--plan --component notify` then
reported `already installed`, and the bot token directory was untouched.

A probe in the ProductForge notice channel used the Host transport directly:
`send` with an idempotency key returned HTTP 200 and a message id; `thread`
on that message returned HTTP 201 with `existing: false`; a `send` to the
thread id returned HTTP 200; repeating `thread` on the same message returned
HTTP 200 with the same thread id and `existing: true` (the 160004
reconciliation read). The probe message and its thread remain in the channel.

## blacksmith profile

`python -m productforge.blacksmith check` (it takes over two minutes) reported
only `SOUL.md` as different; `apply` wrote a backup under
`~/.hermes/profiles/blacksmith/backups/blacksmith-profile-20261203T162839.907196Z`
and installed `SOUL.md`; a second `check` printed nothing and exited 0.
`skills list` showed the eight tracked Manager skills enabled, `typesafe-ai`
disabled and one builtin `hermes-agent` enabled; `tools list` showed terminal,
file, skills, todo and clarify. No profile-local skill shares a tracked name.
The idle Manager was ended with `/exit`, started again with `blacksmith up`
(terminal `t1bk`) and given a fresh session with `/new`.

## Wake through hc child exit notes

Disposable `hermes -p blacksmith chat -q <probe>` sessions in a scratch
directory, seeded through `-q` so the probe turn is an owner turn:

1. A child `sleep 25` started with `hc run --bg --outlive-parent` (no
   `--no-notify`) after the probe ended its turn: the exit note started a new
   turn, the probe checked the exit code with `hc get` and removed the pane.
2. A wait pane exiting while the probe ran a 30-second shell command: Hermes
   showed the note as steered into the running turn (`조정됨`) and the command
   completed without interruption.
3. A wait pane `sh -c 'sleep 15; <absolute temporal path> workflow result ...'`
   on the completed workflow `pf-knowledgeos-spec-macro-3`: the note woke the
   idle probe, which reported exit 0 and a completed workflow result.

## Defects found

- Programs started with `hc run` get the hc core environment, whose PATH lacks
  `/home/linuxbrew/.linuxbrew/bin`; `temporal workflow result` started as
  `hc run ... -- temporal ...` exited 127 (`temporal: not found`), and `gh` is
  missing there too. The same pane with the absolute `temporal` path exited 0.
- Hermes' dangerous-command guard stopped a probe on an inline
  `python3 -c` script ("script execution via -e/-c flag") and waited about five
  minutes for an owner choice; `spec-git` used `"$PY" -c` for the spec digest.

Both are corrected in the same change as this record (absolute `temporal`
path for wait panes, `python -m productforge.specs digest`, and a rule against
inline scripts).

## Not exercised

Revision 2 Outline and Cycle workflows with provider panes, the draft Specs PR
from the live Manager, feature-loop notices through ProductForge's own thread
routing, reconciliation after an unavoidable restart, and the owner scenario.
