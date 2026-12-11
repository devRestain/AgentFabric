# OperationKit Contract

- OperationKit is the shared Python 3.12+ standard-library-only implementation library of the AgentFabric monorepo (`OperationKit/`), consumed by Operations (path dependency `../../OperationKit`) and `Sites/`. Keep it independent of Operations, State, runtime installations, and container images; OperationKit never imports Operations, `Core/` code or third-party packages. It may read an Operation's adopted Core files only through paths the caller passes (`core`), and it encodes Core `work` rules only as pure functions over record data (`work`).
- Keep OperationKit static: ship pure Python helpers under `src/operationkit` and packaged static assets with no daemons, state stores, lockfiles, Docker image lifecycle, or host dev dependencies.
- Keep both runtime and test imports strictly Python 3.12+ standard-library-only.
- Keep Owner admission, authorization grants, effect execution, credentials, profile persistence, and sessions in the owning Operation.
- `usage` may query provider usage with caller-supplied credentials or read an explicitly supplied pi auth file. The owning Operation obtains credentials, manages refresh and records State. `limits` only parses observations and decides allow, reroute, wait or unknown.
- `models` ranks registry-approved candidates using already-thresholded traits. Only `allow` permits use; the guide never grants authority. Its only I/O is reading an explicit guide path.
- Keep Sites/Operation authoring, generated HTML, and Operation-specific diagrams in `Sites/`. Share only generic rendering mechanics, SVG canvas primitives, and packaged static assets here.
- Serve Sites from its explicit emitted-file manifest, never a repository source directory or an Operation's State or credentials.
- Use a local HTTP listener behind privately configured Tailscale Serve. Do not activate Serve/Funnel or add login accounts or token infrastructure.
- Keep exact Host/Origin and JSON mutation checks for private Owner APIs; static educational assets do not require Origin checks.
- Preserve canonical JSON bytes and uncertain InterOps outcomes. Never retry requests or reinterpret transport success as owner admission.
- OperationKit tests run with `unittest` and never require Docker, `pytest`, or external packages.
- Keep `README.md` Korean and this `AGENTS.md` concise English; follow the root `AGENTS.md` Git workflow.

## Skills

- `OperationKit/.agents/skills/operationkit-change/SKILL.md` (`operationkit-change`): read before changing anything under `OperationKit/` — module boundaries, finding consumers, running tests (`make -C OperationKit test`), consumer checks, boundary tests, and merge order.
