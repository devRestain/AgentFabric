# OperationKit Contract

- Keep OperationKit an upstream AgentFabric provider layer independent from static Core and from any adopting Operation, its State, its runtime installations, or its container images.
- Keep OperationKit as static as possible: ship pure Python helpers under `src/operationkit` and packaged static assets with no daemons, state stores, lockfiles, Docker image lifecycle, or host dev dependencies.
- Keep both runtime and test imports strictly Python 3.12+ standard-library-only.
- Keep Owner admission, authorization grants, effect execution, credentials, profile persistence and sessions in the adopting Operation.
- Keep Sites authoring, generated HTML, and Operation-specific diagrams in the adopting Operation or sibling Sites repository. Share only generic rendering mechanics, SVG canvas primitives, and packaged static assets here.
- Serve Sites from its explicit emitted-file manifest, never a workspace directory or an Operation's State or credentials.
- Use a local HTTP listener behind privately configured Tailscale Serve. Do not activate Serve/Funnel or add login accounts or token infrastructure.
- Keep exact Host/Origin and JSON mutation checks for private Owner APIs; static educational assets do not require Origin checks.
- Preserve canonical JSON bytes and uncertain InterOps outcomes. Never retry requests or reinterpret transport success as owner admission.
- Run `make test` with Python 3.12+ `unittest` (`PYTHONDONTWRITEBYTECODE=1`); do not require Docker, `pytest`, or external packages to verify OperationKit.
- Keep README Korean and this contract English. Add focused behavioral tests when changing an export, framing or validation boundary.
