# OperationKit Contract

- OperationKit is the shared Python 3.12+ implementation library of the AgentFabric monorepo (`OperationKit/`), consumed by Operations (path dependency `../../OperationKit`) and `Sites/`. Keep it independent of Operations, State, runtime installations, and container images; never import Operations or `Core/` code. Read adopted Core files only through paths the caller passes (`core`); encode Core `work` rules as pure logic over record data (`work`).
- Support only work major 3; do not execute graphs from earlier majors. Work v3 defaults to executor-based evaluator independence; `evaluator_independence: "role"` allows shared executors but requires Core identifiers for `evaluator_role` and the bound `manager_role` (Team) or `officer_role` (Officer), with the evaluator role distinct from the bound role and every task's `role_id`.
- Keep OperationKit static: ship pure Python helpers under `src/operationkit` and packaged static assets with no daemons, state stores, lockfiles, Docker image lifecycle, or host dev dependencies.
- Keep runtime and test imports standard-library-only, except `operationkit.graphrun` and `tests/graphrun/` may import Temporal and LangGraph in a consumer's pinned environment. No other library module imports `graphrun`; do not add packaging dependencies or extras.
- Keep Owner admission, authorization grants, effect execution, credentials, profile persistence, and sessions in the owning Operation.
- `usage` may query provider usage with caller-supplied credentials or read an explicitly supplied pi auth file. The owning Operation obtains credentials, manages refresh and records State. `limits` only parses observations and decides allow, reroute, wait or unknown.
- `models` checks model-role bindings against Operation-supplied roles and admitted executor keys, and ranks approved candidates using already-thresholded traits. Only `allow` permits use; neither bindings nor the guide grant authority. Its only I/O is reading explicit guide or bindings paths and atomically replacing an explicit bindings file on `rebind`.
- For role binding at Admission and during Work, follow [Core's execution model](../Core/docs/EXECUTION_MODEL.md#work-and-immutable-segments).
- Keep Sites/Operation authoring, generated HTML, and Operation-specific diagrams in `Sites/`. Share only generic rendering mechanics, SVG canvas primitives, and packaged static assets here.
- Serve Sites from its explicit emitted-file manifest, never a repository source directory or an Operation's State or credentials.
- Use a local HTTP listener behind privately configured Tailscale Serve. Do not activate Serve/Funnel or add login accounts or token infrastructure.
- Keep exact Host/Origin and JSON mutation checks for private Owner APIs; static educational assets do not require Origin checks.
- Preserve canonical JSON bytes and uncertain InterOps outcomes. Never retry direct-lane requests or reinterpret transport success as owner admission.
- `mailbox` may invoke pinned Git, OpenSSH and gitleaks via `_mailbox_cli` only, on explicit caller inputs in an isolated bare object store. No background work, ambient Git/SSH config, trust from mailbox files, credential storage or admission. The only same-run retry is mailbox publication re-parenting after definite non-fast-forward and verified absence.
- OperationKit tests use `unittest`, never Docker or `pytest`. Only the separate `test-graphrun` suite requires the consumer's pinned packages.
- Keep `README.md` Korean and this `AGENTS.md` concise English; follow the root `AGENTS.md` Git workflow.

## Skills

- `OperationKit/.agents/skills/operationkit-change/SKILL.md` (`operationkit-change`): read before changing anything under `OperationKit/` — module boundaries, finding consumers, running tests (`make -C OperationKit test`), consumer checks, boundary tests, and merge order.
