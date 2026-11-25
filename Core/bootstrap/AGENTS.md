# Optional Host Bootstrap Assets

## Definition and contents

- Use `bootstrap.py` for the optional `bootstrap-host.sh` implementation and scoped Hermes installation.
- Use `temporal/` for the independently startable shared PostgreSQL, schema, and Temporal Server recipe.

## Ownership

- Materialize reconstructable service/runtime assets beneath the explicit target's `Services/temporal` and `Runtimes/Hermes-runtime` directories.
- Preserve Temporal data and private credentials under `States/System/Temporal`, and durable Hermes home/profile state under `States/System/Hermes`.

## Use and maintenance

- Run `--plan` for read-only preflight or `--prepare` for offline recipe materialization before an authorized installation.
- Invoke upstream Hermes PM and source completion rather than duplicating environment management or using a plain editable pip install.
- Refuse conflicting ownership or recipe bytes without adopting, resetting, or deleting an existing installation.
- Include bootstrap payload changes in the Core release manifest through the catalog allowlist.
- No offline bootstrap conformance test is currently maintained; leave bootstrap behavior unclaimed unless it was exercised.
