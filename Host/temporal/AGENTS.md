# Optional Temporal Recipe

## Definition and contents

- Use `compose.yaml` for digest-pinned ARM64 PostgreSQL, schema tools, and Temporal Server containers.
- Use `setup-postgres.sh` for one database's schema setup and versioned migration.
- Use `service.py` for explicit root-scoped pull, start, stop, and status commands.
- Use `dynamicconfig.yaml` for the shared server's static dynamic-configuration input.

## Ownership

- Retain database bytes and their original private credential binding together under `States/System/Temporal`.
- Derive the Compose project and private network identity from the canonical Fabric root.
- Leave namespaces, clients, Workers, host credential integration, and domain software to their owning Operations.

## Use and maintenance

- Query PostgreSQL schema state on every explicit start so interrupted setup resumes without database deletion.
- Stop only the selected root's Compose project and preserve its bind-mounted data.
- Document architecture restrictions whenever changing registry identities or container platforms.
