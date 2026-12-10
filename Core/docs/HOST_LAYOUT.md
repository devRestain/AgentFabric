# Host layout

With only `Core/` present, run `python3 Core/tools/seed.py init .` from the environment root. It creates missing `host_layout.init_directories` (`Operations/`, `States/`, `Vaults/`, `Runtimes/`, `Tmp/`) and `seed_profile.operation_structure.environment_files` (harness-neutral `AGENTS.md`, `.gitignore`, `Makefile`), without replacing existing files. An existing checkout may already supply the layout. `Host/`, `OperationKit/` and `Sites/` are optional monorepo components; `Sites/` is frozen legacy and never newly seeded.

`host_layout.operation_paths` names the default source, runtime, state, work, artifact and exchange locations. The last three are within Operation-owned State. Owners create machine-owned paths as needed and keep physical paths in private configuration. See [OWNERSHIP_AND_PORTABILITY.md](OWNERSHIP_AND_PORTABILITY.md) for storage and relocation.
