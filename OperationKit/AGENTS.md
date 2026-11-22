# OperationKit Contract

- Keep this sibling repository outside static Core and independent from Operation State and runtime installations.
- Ship optional Python helpers under `src/operationkit`; runtime imports must remain standard-library-only.
- Keep Owner admission, authorization grants, effect execution, credentials, profile persistence and sessions in the adopting Operation.
- Keep Sites authoring and generated HTML in the sibling Sites repository. Share only rendering mechanics and packaged assets here.
- Serve Sites from its explicit emitted-file manifest, never a workspace directory or an Operation's State or credentials.
- Use a local HTTP listener behind privately configured Tailscale Serve. Do not activate Serve/Funnel or add login accounts or token infrastructure.
- Keep exact Host/Origin and JSON mutation checks for private Owner APIs; static educational assets do not require Origin checks.
- Preserve canonical JSON bytes and uncertain InterOps outcomes. Never retry requests or reinterpret transport success as owner admission.
- Run `make test` with the existing pinned KnowledgeOS development image; do not install development dependencies on the host.
- Keep README Korean and this contract English. Add focused behavioral tests when changing an export, framing or validation boundary.
