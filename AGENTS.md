# AgentFabric Monorepo Contract

## Repository map

- `Core/`: the portable seed — versioned contract profiles (catalog, generated schemas and ontology, frozen manifest), guidance, templates and the tools in `Core/tools/` (`seed.py init|new|check|adopt|validate`, `release.py`, `project_state.py`). Copying `Core/` alone is enough to create and verify Operations elsewhere.
- `Operations/<OperationName>/`: Operation sources, each seeded from Core and owning its runtime environment, tests and `PROJECT_STATE.md`. KnowledgeOS and the planned LemnosIsland (experience receiver and owner preference layer; replaces HermesTrace) are foundation Operations.
- `OperationKit/`: shared Python library for Operations and Sites; only the optional `graphrun` integration uses third-party imports (Temporal and LangGraph). It never imports an Operation.
- `Sites/`: static frontends. Each Operation owns its page folder; `Sites/AGENTS.md` defines shared ownership and exposure.
- `Host/`: optional host provisioning of shared Temporal and the per-Operation outbound Discord notice transport; outside Core.
- `States/`, `Vaults/`, `Runtimes/`, `Tmp/`: machine-owned. The repository tracks only the empty directories; never commit their contents and never cite a `Tmp/` path as evidence or reference material (naming `Tmp/` as scratch space or the worktree location is fine). Vault knowledge lives in separately managed Vault repositories cloned under `Vaults/`. `Vaults/Specs` is ProductForge's specifications repository (a separate Git repository cloned there, owned by ProductForge; its Git work follows ProductForge's `spec-git` skill instead of `branch-flow`).
- Read each component's `AGENTS.md` before changing it; component rules refine these root rules.

## Boundaries

- Bring an Operation's sources into this repository only when it changes together with Core or OperationKit, benefits from same-PR verification, shares readers and agents, and has no near-term independent collaboration or publication boundary; otherwise keep it in its own repository.
- Create a new Operation only with `Core/tools/seed.py new`; keep its seeded structure intact.
- Share implementation through OperationKit's explicit interfaces; never import another Operation's internals or reach into another owner's State or Vault.
- Exchange Experience only through Core's `experience` and `interop` profiles; LemnosIsland owns admission, review and promotion.
- Keep effects, credentials and State with the owning Operation even though sources share one repository.
- Resolve components relative to the repository root; do not add root-override variables.
- Keep one ignore policy in the root `.gitignore` and one attribute policy in the root `.gitattributes`.

## Git workflow

- Keep `main` releasable; it changes only through owner-merged PRs from integration streams, merged with a merge commit. Streams are local branches on every machine: `dev/structure` integrates `Core`, `OperationKit`, `Host`, `Sites/_shared` and root files; `dev/<operation_id>` integrates one Operation and its `Sites/<operation_id>`. Each stream's upstream is a per-machine remote branch that only the owner creates and configures.
- Start streams from `main` and sync them only with `main`; never merge one stream into another. A change that needs another stream's change waits until that stream's PR is merged into `main`. Core contract and OperationKit interface changes reach Operations through widen, migrate, narrow transitions, each Operation on its own stream. Only when that is impossible and the owner approves it may a `dev/structure` change carry the affected Operation units, started only while those Operation streams equal `main`.
- Work on persistent local work branches named after the owning unit directory (`Operations/<OperationName>`, which includes that Operation's `Sites/<operation_id>/`, `Sites/_shared`, `Core`, `OperationKit`, `Host`, `_root`), each merged only into its own stream, and ephemeral task branches `wt/<work-branch>/<task>`.
- Size each stream→`main` PR as one independently approvable change; a change may span every unit of its stream.
- Place linked worktrees at `Tmp/worktrees/<branch>/`; give each worktree its own ports, temporary output and State paths, never a live Operation's State.
- Never push, open or merge PRs, change remote settings or delete remote branches without an explicit owner request, with one standing exception: every `branch-flow` cycle that changes a stream ends, before the final answer, by pushing that stream to its configured upstream and opening or updating that branch's PR to `main`. Merging PRs and updating local `main` stay with the owner.

## Verification

- Run `make check` at the root for the host-only checks (Core contract identity, compatibility and tool tests, Operation conformance and ledgers, OperationKit and Host tests, and the Sites link and asset check).
- Changing OperationKit also requires the tests of every Operation and Sites path that uses the changed interface.
- Changing the Core contract layer follows `contract-change` (profile bump and freeze); tools, templates and guidance change without a release, and Operations change only when they adopt a new profile major.
- Run Operation-specific suites (for example `make -C Operations/KnowledgeOS test`) when touching that Operation; report unrun checks explicitly.
- Keep README files as Korean human orientation and AGENTS files as concise English instructions: AGENTS hold definitions, ownership and invariants; step-by-step procedures live in skills.
- Give every document, SOUL, skill and configuration file one responsibility: codify only what it alone owns, and point to the owning file instead of restating its content (rosters, limits, tables, procedures, commands). Each component's AGENTS names which file owns what.

## Skills

Skills are procedures; policy and authority stay in the AGENTS files. Each lives at `<component>/.agents/skills/<name>/SKILL.md` (the harness-neutral Agent Skills layout). Harnesses discover `.agents/skills` from the session cwd up to the repository root; the harness-specific root files named under Harness roles also register every component's skills for sessions started at the root. Otherwise read them by path.

- `.agents/skills/branch-flow/SKILL.md` (`branch-flow`): any change — streams, work branches, task worktrees and subagents, merges into a stream, the automatic push and stream→`main` PR, cleanup, and the sync after the owner merges a PR.
- `.agents/skills/investigation-window/SKILL.md` (`investigation-window`): opening, checking and closing a separate window for external research or independent reasoning during an owner conversation.
- `Sites/.agents/skills/sites-publish/SKILL.md` (`sites-publish`): checking, serving and privately exposing Sites and Operation API mounts.
- `Core/.agents/skills/operation-seed/SKILL.md` (`operation-seed`): initializing an environment, creating, adopting profiles for or checking an Operation, adapting seeded documents, opting into Ontology templates.
- `Core/.agents/skills/contract-change/SKILL.md` (`contract-change`): any change to the Core contract layer (catalog, generated schemas and ontology, manifest) and adopting a new profile major.
- `Core/.agents/skills/project-state/SKILL.md` (`project-state`): writing or validating any Operation's `PROJECT_STATE.md`.
- `OperationKit/.agents/skills/operationkit-change/SKILL.md` (`operationkit-change`): any change under `OperationKit/` and its consumer checks.
- `Host/.agents/skills/host-provision/SKILL.md` (`host-provision`): planning, installing, starting, verifying or cleaning host Temporal or the outbound Discord notify transport, or editing `Host/`.
- `Operations/KnowledgeOS/.agents/skills/knowledgeos-dev/SKILL.md` (`knowledgeos-dev`): developing or testing a KnowledgeOS capability slice.
- `Operations/KnowledgeOS/.agents/skills/knowledgeos-owner/SKILL.md` (`knowledgeos-owner`): owner-authorized KnowledgeOS runtime install, configuration, start/stop and maintenance.
- `Operations/KnowledgeOS/.agents/skills/knowledgeos-obsidian/SKILL.md` (`knowledgeos-obsidian`): owner-authorized Thin Client deployment, Mac/iPhone Obsidian profile maintenance, Apple Shortcuts and device handoff.
- `Operations/ProductForge/.agents/skills/spec-git/SKILL.md` (`spec-git`): any Git work in the `Vaults/Specs` specifications repository — project branches, task worktrees under `Tmp/worktrees/Vaults/Specs/`, direct PRs to its `main` with human approval, sync and cleanup.

## Harness roles

- Default harness: development and everyday sessions from the repository root.
- Orchestrator harness: holds owner conversations, starts registered workflows, never runs work loops itself.
- Orchestrating agent: an orchestrator session that speaks for the owner to the Directors of several Operations. Its terminal carries the `hc` label `af-role=orchestrator`; a request from one Operation to another uses Core's `interop` profile.
- Every Operation's Director takes requests from the owner and from an orchestrating agent, and stays complete without one. It records an agent's words as the agent's. Product approvals and pull request merges stay with the owner in person; each Operation's specification names its own human acts.
- Investigation window: a helper that the session holding the owner conversation starts directly. It shares that session's purpose with a separate context, has no authority and writes only its own folder; each Operation owns how a conclusion is adopted.
- Worker harness: started by a workflow with an isolated configuration directory and only its role's skills.
- No harness runs autonomous self-improvement or memory extensions; growth belongs to LemnosIsland.
- Every harness discovers skills from `.agents/skills`; harness-specific root files only register paths.
- Current assignment: default and orchestrator `pi` (root `.pi/settings.json`); workers per Operation executor configuration (ProductForge `config/executors.json`).
