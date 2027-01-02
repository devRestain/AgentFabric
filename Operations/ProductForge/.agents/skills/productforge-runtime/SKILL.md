---
name: productforge-runtime
description: Operate ProductForge's Temporal binding, Worker, virtual environment, executor files and TypeSafe credentials; inspect registered runs without dispatching them.
---

# ProductForge Runtime

Read ProductForge `AGENTS.md`, `SPEC.md` sections 5 and 8–11,
`config/runtime-binding.json`, `Host/AGENTS.md` and
`Host/.agents/skills/host-provision/SKILL.md`. Use the preloaded `hc` manual in
`blacksmith`, or read `hc --skill` before operating panes elsewhere. Use
`blacksmith-profile` only for separately authorized setup or launcher
maintenance; ordinary runtime operation does not change them.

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

Check the address, namespace, task queue and Python against the runtime
binding; the commands here use its current values. Stop and report a mismatch
instead of editing the binding. A status command's exit code or an advertised default address alone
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

Before changing an environment used by a live Worker, inspect and coordinate
its stop at a safe boundary. For a Worker swap, run the running-execution
query in `SPEC.md` §8 after stopping dispatch and before changing the Worker
or its environment; stop if the query fails or returns any executions. For the SPEC Manager and
integration-record rollout, also reconcile admitted SPEC Work that has not started before swapping
(the Team definition and Activity history change). Do not roll back to a Worker that cannot parse
already-written managed Cycle records. For an authorized sync in this root:

```sh
UV_PROJECT_ENVIRONMENT="$R/Runtimes/productforge/.venv" \
  make -C Operations/ProductForge sync
```

This uses the committed frozen lockfile and the Runtimes venv. Do not create
`.venv` in sources, loosen pins, run `lock` as a repair, or install packages
ad hoc. Missing Makefile/lock/package means not installed/implemented; report
it instead of filling in code. Stop on failed sync and retain its error.

### Executors and harness files

To swap a model, edit `config/role-bindings.json` or replace a role's ordered
executor list with `bindings set`. For example:

```sh
"$R/Runtimes/productforge/.venv/bin/python" -m productforge.executors bindings set \
  build_eval claude:opus-5.6:xhigh --and spec_macro_review claude:opus-5.6:xhigh
"$R/Runtimes/productforge/.venv/bin/python" -m productforge.executors bindings check
```

Omit `--and` for one role; repeat it to validate and apply several changes
atomically. Build implement and review selections must match the model guide's
coverage. Run `bindings check` after either edit path; it does not inspect
installed files. Swaps affect newly admitted Work only.

Give `spec_draft_full` exactly one executor. A draft cannot choose between several: a feature loop always writes
with the first and waits for the usage of all of them. Choose the writer of coming Work here, with the owner's
approval: `antigravity:helium:high`, or `claude:opus-5.6:medium` when the Antigravity week is short.

Check `config/executors.json` and the generated files on this host separately:

```sh
"$R/Runtimes/productforge/.venv/bin/python" -m productforge.executors check
"$R/Runtimes/productforge/.venv/bin/python" -m productforge.executors install
```

`check` is read-only (exit 1 lists drift). Run `install` as part of the authorized
rollout after role changes or when the Mermaid checker needs installing. It prepares
role briefs and registered file/link destinations, and uses npm with the committed lock
to install the checker in `Runtimes/productforge/mermaid/`, never globally. Have
Node.js 20 or later and npm on the operator's PATH, and Node.js on the Worker's PATH.
After install, repeat `check` before dispatching Outline. Existing panes retain their sessions. For a slot hold, inspect the
pane and lease under `States/Operations/productforge/provider-slots/$PROJECT/` per
`SPEC.md` §8. Do not hand-edit leases, kill panes to free slots or add furnaces.

## 3. Reconcile and start this project's furnace

A furnace is the Temporal Worker process of one project: a program, not an AI
worker. `$PROJECT.furnace` serves only the queue `productforge.$PROJECT`, with
its own provider slots and log (`States/Operations/productforge/furnace/`).
Other projects' furnaces are normal; never use, stop or replace one of them.

Use absolute paths for executables not on the `hc` core PATH (see `hc --skill`).

Inspect `hc ls --json`, then `hc get "$PROJECT.furnace" --json` and
`hc read "$PROJECT.furnace" --lines 60` if the name exists, including the
observed command, cwd and foreground process. Provider panes are not furnaces.

- A live matching furnace is reused. Observe Temporal task-queue pollers below;
  do not launch another because a provider is idle or a result wait times out.
- A live shell or unrelated process under that name is a conflict, not a
  working furnace. Do not send a command into it or kill it to acquire the name.
- A finished furnace is read for its exit/error first; report it. The Director
  is authorized to remove that finished record and start the furnace below as
  part of its dispatch preflight; it does not wait for a separate approval.
- Ambiguous ownership, another process polling this project's queue, a detached
  furnace or a start timeout requires reconciliation before launch. Never
  conclude absence solely from one failed `hc get` or stale poller record.

Only after confirming that this project has no live furnace, start it from
blacksmith's own shell so blacksmith is its `hc` parent (`--outlive-parent`
keeps running workflows served when blacksmith restarts). Do not start it with
`--no-parent` or from another session:

```bash
shell=$(getent passwd "$(id -un)" | cut -d: -f7)
shell=${shell:-/bin/bash}
printf -v start '%q ' exec "$R/Runtimes/productforge/.venv/bin/python" -m productforge.worker --project "$PROJECT"
hc run --bg --no-notify --outlive-parent --name "$PROJECT.furnace" --cwd "$R" -- \
  "$shell" -ic "$start"
hc get "$PROJECT.furnace" --json
temporal task-queue describe --address 127.0.0.1:7233 \
  --namespace productforge --task-queue "productforge.$PROJECT"
```

Use `hc read` for diagnostics, not screen-scraping to infer health. The furnace
is a plain long-running program; lack of provider OSC status is expected.
Report hc process state and observed pollers separately. Reconcile missing
pollers/registration failures; never resolve them with a second furnace.

## 4. Inspect a workflow

```sh
temporal workflow list --address 127.0.0.1:7233 --namespace productforge
temporal workflow describe --address 127.0.0.1:7233 \
  --namespace productforge --workflow-id "$WF_ID"
```

Verify the registrations in `src/productforge/worker.py` against the running
worker's observed startup: `WorkRunWorkflow` (Director entry for SPEC and BUILD)
and `SpecFeatureWorkflow` (internal Cycle child, bound to `spec_feature`). Report
any unfinished retired execution (`SPEC.md` §9). A source update takes effect on
the next authorized Worker restart, subject to the deployment boundary in
`SPEC.md` §8. Missing registration stops dispatch.

Check type, run ID, input identity, status and pending or error details against
the retained records with `productforge.work status <work_id> --revision <revision>`
and `productforge.admission show <work_id> --revision <revision>` using the live
venv. See `SPEC.md` §5 for Work records and `productforge-spec` or
`productforge-build` for dispatch and collection. Never start, signal, wait on or
terminate a feature child on your own: its parent Work owns it.
After a Worker restart, inspect the same execution; see `SPEC.md` §§8 and 11
for recovery limits. A CLI or API failure is unknown, never proof of a
nonexistent workflow. For an owner-authorized BUILD stop, cancel the Workflow
rather than terminating it so it can reconcile in-flight effects and release
its branch lock before closing.

For Director preflight, wait panes, collection and restart reconciliation, see
`productforge-mode` §5. The existing Work start and collect commands run the
bounded Experience hooks in SPEC §13; inspection does not trigger delivery.
Use the [Experience runbook](../../../docs/experience-mailbox.md) for owner
activation, read-only observation and capture recovery. Do not operate
Activity-owned provider panes as Director wait panes.

## 5. Stop only the requested process

For an authorized stop of this project's furnace, inspect the matching terminal and active
workflows, stop new dispatch, and report any in-flight activities/panes. Then:

```sh
hc kill "$PROJECT.furnace"
hc get "$PROJECT.furnace" --json
hc read "$PROJECT.furnace" --lines 60
hc rm "$PROJECT.furnace"
```

Confirm the furnace is finished before removing its record; don't remove it
on a kill timeout. Preserve surviving provider panes and their results for Activity reconciliation.
Stopping it does not cancel a workflow, reset history or stop shared Temporal.

Only if the owner separately requested shared Temporal stop, coordinate other
Operations' use and call `python3 Runtimes/Temporal-runtime/service.py stop`,
then `status`. Keep its PostgreSQL data. Never stop the user's hc core.

Report commands and root, observed service/namespace/worker/poller/workflow
states, unknowns, refusals, remaining provider panes and actual effects. No
live service, provider call, notice delivery or recovery is proven by merely
reading this skill or syncing packages.

## System 1 (TypeSafe) key

Follow the credential placement in ProductForge `AGENTS.md`. From the
canonical live root, open an owner input pane using herdr-core:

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
