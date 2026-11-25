# AgentFabric Monorepo Contract

## Repository map

- `Core/`: static contract layer (catalog, schemas, ontology, docs, templates, release manifest). Reading it requires no runtime or package.
- `OperationKit/`: shared stdlib-only Python library used by Operations and Sites; it never imports an Operation.
- `Operations/<OperationName>/`: Operation sources, each with its own runtime environment, lockfile, tests and `PROJECT_STATE.md`.
- `Sites/`: presentation for the Fabric hub and every Operation; the owning Operation keeps logical content ownership.
- `Validation/`: tracked development verifiers and generators kept outside the static Core seed (Core release freeze/verify, `PROJECT_STATE.md` validation).
- `States/`, `Vaults/`, `Runtimes/`, `Tmp/`: machine-owned. The repository tracks only the empty directories; never commit their contents. Vault knowledge lives in separately managed Vault repositories cloned under `Vaults/`. `Services/temporal/` (bootstrap output) is machine-owned as well.
- Read each component's `AGENTS.md` before changing it; component rules refine these root rules.

## Boundaries

- Share implementation through OperationKit's explicit interfaces; never import another Operation's internals or reach into another owner's State or Vault.
- Keep effects, credentials and State with the owning Operation even though sources share one repository.
- Operations outside this repository still participate by following Core contracts.
- Resolve sibling components relative to the repository root; do not add per-component root-override variables for other checkouts.
- Keep one ignore policy in the root `.gitignore` and one attribute policy in the root `.gitattributes`.

## Git workflow

- Keep `main` releasable. Work on short-lived topic branches named `<scope>/<topic>`, where scope is `core`, `operationkit`, `sites`, `validation`, `repo`, or an Operation id such as `knowledgeos`.
- Size each PR as one independently approvable change; a change may span Core, OperationKit, an Operation and its Sites pages together.
- Place linked worktrees under the ignored `Tmp/worktrees/<branch-slug>/`; give each worktree its own ports, temporary output and State paths, never a live Operation's State.
- Never push, open or merge PRs, change remote settings or delete remote branches without an explicit owner request.

## Verification

- Run `make check` at the root for the host-only checks (Core release manifest, `PROJECT_STATE.md` ledgers, OperationKit tests, Sites tests and publication check).
- Changing OperationKit also requires the tests of every Operation and Sites path that uses the changed interface.
- Changing Core release payload bytes requires a new Core version frozen with `python3 Validation/core_release.py --write` and explicit re-adoption by each Operation that pins Core.
- Run Operation-specific suites (for example `make -C Operations/KnowledgeOS test`) when touching that Operation; report unrun checks explicitly.
- Regenerate Sites output with `make -C Sites build OPERATION=<id>` after changing an Operation's exported sources or wiki source, and commit source and generated output together.
- Keep README files as Korean human orientation and AGENTS files as concise English instructions.
