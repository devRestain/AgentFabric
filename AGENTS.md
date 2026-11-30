# AgentFabric Monorepo Contract

## Repository map

- `Core/`: the Operation seed — contracts (catalog, schemas, ontology), authoring docs, templates, and the tools in `Core/tools/` that create Operations (`seed.py`), verify their conformance, validate `PROJECT_STATE.md` ledgers and freeze the Core release. Reading Core requires no tooling.
- `Operations/<OperationName>/`: Operation sources, each seeded from Core and owning its runtime environment, tests and `PROJECT_STATE.md`. HermesTrace (owner of the global Experience objects) and KnowledgeOS are foundation Operations.
- `OperationKit/`: shared stdlib-only Python library used by Operations and Sites; it never imports an Operation.
- `Sites/`: presentation for the AgentFabric hub and every Operation; the owning Operation keeps logical content ownership.
- `Host/`: optional host provisioning of shared Temporal, a scoped Hermes runtime and the per-Operation outbound Discord notice transport; outside the Core release.
- `States/`, `Vaults/`, `Runtimes/`, `Tmp/`: machine-owned. The repository tracks only the empty directories; never commit their contents and never cite a `Tmp/` path as evidence or reference material (naming `Tmp/` as scratch space or the worktree location is fine). Vault knowledge lives in separately managed Vault repositories cloned under `Vaults/`. `Vaults/Specs` is ProductForge's specifications repository (a separate Git repository cloned there, owned by ProductForge; its Git work follows ProductForge's `spec-git` skill instead of `branch-flow`).
- Read each component's `AGENTS.md` before changing it; component rules refine these root rules.

## Boundaries

- Bring an Operation's sources into this repository only when it changes together with Core or OperationKit, benefits from same-PR verification, shares readers and agents, and has no near-term independent collaboration or publication boundary; otherwise keep it in its own repository.
- Create a new Operation only with `Core/tools/seed.py new`; keep its seeded structure intact.
- Share implementation through OperationKit's explicit interfaces; never import another Operation's internals or reach into another owner's State or Vault.
- Exchange Experience only through Core's Experience contracts and InterOps; HermesTrace owns admission, review and promotion.
- Keep effects, credentials and State with the owning Operation even though sources share one repository.
- Resolve components relative to the repository root; do not add root-override variables.
- Keep one ignore policy in the root `.gitignore` and one attribute policy in the root `.gitattributes`.

## Git workflow

- Keep `main` releasable; it changes only through owner-merged PRs from integration streams, merged with a merge commit. Streams are local branches on every machine: `dev/structure` integrates `Core`, `OperationKit`, `Host`, `Sites/_shared` and root files; `dev/<operation_id>` integrates one Operation and its `Sites/<operation_id>`. Each stream's upstream is a per-machine remote branch that only the owner creates and configures.
- Start streams from `main` and sync them only with `main`; never merge one stream into another. A change that needs another stream's change waits until that stream's PR is merged into `main`. A `dev/structure` change whose Operation consumers must change in the same merge (a Core release with pin re-adoption, a breaking OperationKit interface) carries those Operation and Sites units in `dev/structure`, started only while the affected Operation streams equal `main`.
- Work on persistent local work branches named after the owning unit directory (`Operations/<OperationName>`, `Sites/<operation_id>`, `Sites/_shared`, `Core`, `OperationKit`, `Host`, `_root`), each merged only into its own stream, and ephemeral task branches `wt/<work-branch>/<task>`.
- Size each stream→`main` PR as one independently approvable change; a change may span every unit of its stream.
- Place linked worktrees at `Tmp/worktrees/<branch>/`; give each worktree its own ports, temporary output and State paths, never a live Operation's State.
- Never push, open or merge PRs, change remote settings or delete remote branches without an explicit owner request, with one standing exception: every `branch-flow` cycle that changes a stream ends, before the final answer, by pushing that stream to its configured upstream and opening or updating that branch's PR to `main`. Merging PRs and updating local `main` stay with the owner.

## Verification

- Run `make check` at the root for the host-only checks (Core release, Operation conformance and ledgers, OperationKit, Host and Sites tests, Sites publication check).
- Changing OperationKit also requires the tests of every Operation and Sites path that uses the changed interface.
- Changing Core release payload bytes requires a new Core release and re-adoption of every Operation's Core pins in the same cycle.
- Run Operation-specific suites (for example `make -C Operations/KnowledgeOS test`) when touching that Operation; report unrun checks explicitly.
- Regenerate the affected Sites namespace after changing an Operation's exported sources or wiki source, and commit source and generated output together.
- Keep README files as Korean human orientation and AGENTS files as concise English instructions: AGENTS hold definitions, ownership and invariants; step-by-step procedures live in skills.

## Skills

Skills are procedures; policy and authority stay in the AGENTS files. Each lives at `<component>/.agents/skills/<name>/SKILL.md` (the harness-neutral Agent Skills layout). Harnesses (`pi`, `omp`) discover `.agents/skills` from the session cwd up to the repository root, so a component's skills are listed when the cwd is inside that component; root `.pi/settings.json` also registers every component's skills for `pi` sessions started at the repository root. Otherwise read them by path.

- `.agents/skills/branch-flow/SKILL.md` (`branch-flow`): any change — streams, work branches, task worktrees and subagents, merges into a stream, the automatic push and stream→`main` PR, cleanup, and the sync after the owner merges a PR.
- `.agents/skills/operation-wiki/SKILL.md` (`operation-wiki`): any Operation wiki or `Sites/<id>/` publication change, including the update that follows every Operation change.
- `Sites/.agents/skills/sites-publish/SKILL.md` (`sites-publish`): serving or tailnet-publishing Sites, and `Sites/_shared` changes.
- `Core/.agents/skills/operation-seed/SKILL.md` (`operation-seed`): creating or checking an Operation, adapting seeded documents, opting into Ontology templates.
- `Core/.agents/skills/core-release/SKILL.md` (`core-release`): any change to Core release payload bytes, and re-pinning Operations.
- `Core/.agents/skills/project-state/SKILL.md` (`project-state`): writing or validating any Operation's `PROJECT_STATE.md`.
- `OperationKit/.agents/skills/operationkit-change/SKILL.md` (`operationkit-change`): any change under `OperationKit/` and its consumer checks.
- `Host/.agents/skills/host-provision/SKILL.md` (`host-provision`): planning, installing, starting, verifying or cleaning host Temporal/Hermes or the outbound Discord notify transport, or editing `Host/`.
- `Operations/KnowledgeOS/.agents/skills/knowledgeos-dev/SKILL.md` (`knowledgeos-dev`): developing or testing a KnowledgeOS capability slice.
- `Operations/KnowledgeOS/.agents/skills/knowledgeos-owner/SKILL.md` (`knowledgeos-owner`): owner-authorized KnowledgeOS runtime install, configuration, start/stop and maintenance.
- `Operations/KnowledgeOS/.agents/skills/knowledgeos-obsidian/SKILL.md` (`knowledgeos-obsidian`): owner-authorized Thin Client deployment, Mac/iPhone Obsidian profile maintenance, Apple Shortcuts and device handoff.
- `Operations/ProductForge/.agents/skills/spec-git/SKILL.md` (`spec-git`): any Git work in the `Vaults/Specs` specifications repository — project branches, task worktrees under `Tmp/worktrees/Vaults/Specs/`, direct PRs to its `main` with human approval, sync and cleanup.
