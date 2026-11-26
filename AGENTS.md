# AgentFabric Monorepo Contract

## Repository map

- `Core/`: the Operation seed — contracts (catalog, schemas, ontology), authoring docs, templates, and the tools in `Core/tools/` that create Operations (`seed.py`), verify their conformance, validate `PROJECT_STATE.md` ledgers and freeze the Core release. Reading Core requires no tooling.
- `Operations/<OperationName>/`: Operation sources, each seeded from Core and owning its runtime environment, tests and `PROJECT_STATE.md`. HermesTrace (owner of the global Experience objects) and KnowledgeOS are foundation Operations.
- `OperationKit/`: shared stdlib-only Python library used by Operations and Sites; it never imports an Operation.
- `Sites/`: presentation for the AgentFabric hub and every Operation; the owning Operation keeps logical content ownership.
- `Host/`: optional host provisioning of shared Temporal and a scoped Hermes runtime; outside the Core release.
- `States/`, `Vaults/`, `Runtimes/`, `Tmp/`: machine-owned. The repository tracks only the empty directories; never commit their contents and never cite a `Tmp/` path as evidence or reference material (naming `Tmp/` as scratch space or the worktree location is fine). Vault knowledge lives in separately managed Vault repositories cloned under `Vaults/`.
- Read each component's `AGENTS.md` before changing it; component rules refine these root rules.

## Boundaries

- Create a new Operation only with `python3 Core/tools/seed.py new <OperationName> [--id <id>]`; keep its seeded structure intact.
- Share implementation through OperationKit's explicit interfaces; never import another Operation's internals or reach into another owner's State or Vault.
- Exchange Experience only through Core's Experience contracts and InterOps; HermesTrace owns admission, review and promotion.
- Keep effects, credentials and State with the owning Operation even though sources share one repository.
- Resolve components relative to the repository root; do not add root-override variables.
- Keep one ignore policy in the root `.gitignore` and one attribute policy in the root `.gitattributes`.

## Git workflow

- Keep `main` releasable; it changes only through owner-merged PRs from `dev`, merged with a merge commit. `dev` is the local integration branch on every machine; its upstream is a per-machine remote branch that only the owner configures.
- Work on persistent local work branches named after the owning unit directory (`Operations/<OperationName>`, `Sites/<operation_id>`, `Sites/_shared`, `Core`, `OperationKit`, `Host`, `_root`) and ephemeral task branches `wt/<work-branch>/<task>`; follow `.omp/skills/branch-flow/SKILL.md`.
- Size each `dev`→`main` PR as one independently approvable change; a change may span Core, OperationKit, an Operation and its Sites pages together.
- Place linked worktrees at `Tmp/worktrees/<branch>/`; give each worktree its own ports, temporary output and State paths, never a live Operation's State.
- Never push, open or merge PRs, change remote settings or delete remote branches without an explicit owner request. An owner request to run `branch-flow` authorizes only pushing `dev` to its configured upstream and opening or updating that branch's PR to `main`.

## Verification

- Run `make check` at the root for the host-only checks (Core release, Operation conformance and ledgers, OperationKit, Host and Sites tests, Sites publication check).
- Changing OperationKit also requires the tests of every Operation and Sites path that uses the changed interface.
- Changing Core release bytes requires a new Core version frozen with `python3 Core/tools/release.py --write` and explicit re-adoption of each Operation with `python3 Core/tools/seed.py pin <OperationName>`.
- Run Operation-specific suites (for example `make -C Operations/KnowledgeOS test`) when touching that Operation; report unrun checks explicitly.
- Regenerate Sites output with `make -C Sites build OPERATION=<id>` after changing an Operation's exported sources or wiki source, and commit source and generated output together; follow `.omp/skills/operation-wiki/SKILL.md`.
- Keep README files as Korean human orientation and AGENTS files as concise English instructions.
