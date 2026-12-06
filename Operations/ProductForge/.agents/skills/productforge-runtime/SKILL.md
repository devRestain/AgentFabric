---
name: productforge-runtime
description: Check and operate the Host Temporal connection and the single ProductForge pf-worker hc terminal, sync its Runtimes virtual environment, and inspect the registered outline, cycle, feature and build workflows without duplicating workers or claiming unobserved service health.
---

# ProductForge Runtime

Read ProductForge `AGENTS.md`, `SPEC.md` sections 5 and 8–11,
`config/runtime-binding.json`, `Host/AGENTS.md` and
`Host/.agents/skills/host-provision/SKILL.md`. Read `hc --skill` before pane
operations. Use `blacksmith-profile` only for separately authorized profile
or launcher maintenance; ordinary runtime operation does not change them.

Run from the canonical live AgentFabric root (`R=$PWD` below), never a
development worktree pointing at live State. The installed package derives
that root from its location; provide no root override. Preserve current
authorization for requested runtime actions. Read-only checks need no new
permission; Host install, shared service start/stop and worker changes must
be within the owner's requested actions. A missing installation is not
permission to provision it or install prerequisites.

## 1. Observe the Host service and binding

```sh
R=$PWD
sh Host/provision.sh --plan --component temporal
python3 Runtimes/Temporal-runtime/service.py status
temporal operator cluster health --address 127.0.0.1:7233
temporal operator namespace describe --address 127.0.0.1:7233 \
  --namespace productforge
hc ls --json
```

Require the binding's `address`, `namespace`, `task_queue` and Python version
to agree with this procedure: `127.0.0.1:7233`, `productforge`, `productforge`,
Python 3.12. Stop and report a mismatch instead of quietly editing the
binding. A status command's exit code or an advertised default address alone
is not proof that Temporal is healthy. Report actual published address,
cluster health and namespace observation separately.

If installed but stopped, and startup is authorized, use the Host controller:

```sh
python3 Runtimes/Temporal-runtime/service.py start
python3 Runtimes/Temporal-runtime/service.py status
temporal operator cluster health --address 127.0.0.1:7233
```

Then repeat namespace observation. Host startup creates no namespaces; a
missing `productforge` namespace is a configuration blocker, not a reason to
guess its retention or run a substitute server. Do not start a dev server,
change the port/bind, auto-start policy, credentials or another root's stack.
An absent or refused install goes through `host-provision` with its exact
refusal intact. Never repair ownership markers or delete Host State here.

## 2. Sync the Operation environment

Before changing an environment used by a live worker, inspect and coordinate
its stop at a safe boundary. For an authorized sync in this root:

```sh
UV_PROJECT_ENVIRONMENT="$R/Runtimes/productforge/.venv" \
  make -C Operations/ProductForge sync
```

This uses the committed frozen lockfile and the Runtimes venv. Do not create
`.venv` in sources, loosen pins, run `lock` as a repair, or install packages
ad hoc. Missing Makefile/lock/package means not installed/implemented; report
it instead of filling in code. Stop on failed sync and retain its error.

### Executors and harness files

`config/executors.json` assigns each workflow role its executors
(`<harness>:<model>:<effort>`) and the skills it uses and must not use. Check
it, and see whether the generated files on this host are current:

```sh
"$R/Runtimes/productforge/.venv/bin/python" -m productforge.executors check
"$R/Runtimes/productforge/.venv/bin/python" -m productforge.executors install
```

`check` is read-only (exit 1 lists drift). After role changes, run `install`
as part of the authorized rollout. It writes each role's brief
under `Runtimes/productforge/harness/briefs/`, the worker pi profile
`Runtimes/productforge/harness/pi/` (settings plus an `auth.json` link to
`~/.pi/agent/auth.json`) and the Antigravity agents
`~/.gemini/config/agents/pf-<role>.md`. The Worker also writes a role's files
before each launch; running panes keep their session.

### Spec sandbox probes and provider slots

At an owner-authorized deployment boundary with no running workflows, run a
probe from the primary checkout before the first isolated node on each
harness. Repeat after changes to the sandbox profile, argv, templates or
launcher that stale its digest:

```sh
PY="$R/Runtimes/productforge/.venv/bin/python"
"$PY" -m productforge.sandbox probe antigravity &&
  "$PY" -m productforge.sandbox probe pi &&
  "$PY" -m productforge.sandbox probe claude
```

Stop and report on the first probe failure. The default probe boots a
disposable pane and checks isolation without a model prompt.
`python -m productforge.sandbox check <harness>` checks eligibility;
missing, stale or failed probes block launch without fallback. `probe --auth`
adds a model call; only the owner runs it. A boot check is not authentication
or token-refresh evidence.

All spec providers take per-harness leases in
`States/Operations/productforge/provider-slots/` (`max_panes`: Antigravity 4,
pi 8, Claude Code 8; defaults, owner may change). A live pane counts until
cleanup. Waiting heartbeats without consuming a review round. Do not hand-edit
leases, kill panes to free slots or start extra workers. BUILD takes no slots.

## 3. Reconcile and start exactly one worker

Programs launched in `hc` panes inherit the `hc` core environment. Pass
absolute executable paths for programs outside `~/.local/bin` and the system
paths.

Inspect `hc ls --json`, then `hc get pf-worker --json` and `hc read pf-worker
--lines 60` if the name exists. Inspect other apparent ProductForge workers
as well, including the observed command, cwd and foreground process. The
shared name is machine-wide, not per project; provider panes are not workers.

- A live matching worker is reused. Observe Temporal task-queue pollers below;
  do not launch another because a provider is idle or a result wait times out.
- A live shell or unrelated process named `pf-worker` is a conflict, not a
  working worker. Do not send a command into it or kill it to acquire the name.
- A finished worker is read for its exit/error first. Remove its retained hc
  record only when ownership is established and restart is authorized.
- Ambiguous ownership, another worker under a different name, a detached
  worker or a start timeout requires reconciliation before launch. Never
  conclude absence solely from one failed `hc get` or stale poller record.

Only after confirming no live ProductForge worker remains:

```sh
hc run --bg --no-notify --outlive-parent --name pf-worker --cwd "$R" -- \
  "$R/Runtimes/productforge/.venv/bin/python" -m productforge.worker
hc get pf-worker --json
temporal task-queue describe --address 127.0.0.1:7233 \
  --namespace productforge --task-queue productforge
```

Use `hc read` for diagnostics, not screen-scraping to infer health. The worker
is a plain long-running program; lack of provider OSC status is expected.
Report hc process state and observed pollers separately. Reconcile missing
pollers/registration failures; never resolve them with a second worker.

## 4. Inspect or resume a workflow

```sh
temporal workflow list --address 127.0.0.1:7233 --namespace productforge
temporal workflow describe --address 127.0.0.1:7233 \
  --namespace productforge --workflow-id "$WF_ID"
```

| Registered type | Graph | Workflow ID | Started by |
|---|---|---|---|
| `SpecOutlineWorkflow` | — | `pf-<project>-outline-<round>` | `productforge-spec` |
| `SpecCycleWorkflow` | — | `pf-<project>-cycle-<n>` | `productforge-spec` |
| `SpecFeatureWorkflow` | `spec_feature` | `<cycle id>-f-<fid>` | its cycle only |
| `BuildSegmentWorkflow` | `build_segment` | `pf-<project>-build-s<segment>` | `productforge-build` |

Start only the types listed above and report any unfinished revision 1 run to
the owner. Verify the running worker registers the required type and graph.
A local source update takes effect on the worker's next authorized restart.
Missing registration stops dispatch.

Check type, run ID, input identity, status and pending or error details against
the retained input and run records under
`States/Operations/productforge/runs/<workflow_id>/`. For a build also compare
the plan, approved Specs pin and target checkout. Never start, signal, wait on
or terminate a feature child on your own: its parent cycle owns it. Restarting
the worker resumes history and is no reason to start a workflow again. A CLI or
API failure is unknown, never proof of a nonexistent workflow.

Results arrive through wake option A: each outline, cycle and build workflow
has a wait pane that is blacksmith's `hc` child, with `--outlive-parent` and
without `--no-notify`. Resolve `TEMPORAL=$(command -v temporal)` in blacksmith's
own shell and stop and report if empty. Pass `"$TEMPORAL" workflow result` to
`hc run` and collect as in `productforge-spec` sections 5–6. Do not poll it.
After an unavoidable restart, follow `productforge-mode`'s recovery. Launch a
new wait pane for each running workflow under the new terminal, collect each
completed workflow once, then re-derive the mode. Provider panes started by
Activities keep `--no-notify --outlive-parent`; they are not blacksmith's to wait on.

## 5. Stop only the requested process

For an authorized worker stop, inspect the matching terminal and active
workflows, stop new dispatch, and report any in-flight activities/panes. Then:

```sh
hc kill pf-worker
hc get pf-worker --json
hc read pf-worker --lines 60
hc rm pf-worker
```

Confirm the worker is finished before removing its record; don't remove it
on a kill timeout. Provider panes use `--outlive-parent` and may remain live;
preserve them and their results for Activity reconciliation on restart.
Worker stop does not cancel a workflow, reset history or stop shared Temporal.

Only if the owner separately requested shared Temporal stop, coordinate other
Operations' use and call `python3 Runtimes/Temporal-runtime/service.py stop`,
then `status`. Keep its PostgreSQL data. Never stop the user's hc core.

Report commands and root, observed service/namespace/worker/poller/workflow
states, unknowns, refusals, remaining provider panes and actual effects. No
live service, provider call, notice delivery or recovery is proven by merely
reading this skill or syncing packages.

## System 1 (TypeSafe) key

The server-side key lives only in
`States/Operations/productforge/typesafe.json` (`{"api_key": "<key>"}`),
with file mode 0600 and private directories mode 0700. The `system1` API
executor in `config/executors.json` pins `jev-1.14.0`; System 1 is only the
router assist that classifies changes on an approved spec
(`productforge.lanes`), never a graph node or a gate. Keep the key out of
commands, environment files, logs, notices and reports.

From the canonical live root, open an owner input pane using herdr-core:

```sh
hc run --bg --no-notify --outlive-parent --name pf-typesafe-key --cwd "$R" -- \
  "$R/Runtimes/productforge/.venv/bin/python" -m productforge.system_one set-key
hc attach pf-typesafe-key
```

The owner types the key directly into the hidden `getpass` prompt. Do not
send it through `hc send`, `hc keys`, command arguments or agent messages.
Reconcile an existing pane with that name before starting another. Success
prints only the credential path and a mask showing at most the last four
characters. Rotate by running `set-key` again; it atomically replaces the
private file. Afterward:

```sh
"$R/Runtimes/productforge/.venv/bin/python" -m productforge.system_one check
```

`check` calls only the model listing endpoint, reports listed names and the
registry model's listing/documented version-ID acceptance, and exits nonzero
on failure. Unlisted versioned IDs are accepted per TypeSafe documentation;
listing success does not prove model execution. No test or maintenance check
sends System One question requests. Unit tests use fake clients and private
temporary credentials; live key entry and model-list checks belong to the
owner's authorized runtime procedure.
