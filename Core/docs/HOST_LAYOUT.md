# Host layout

The AgentFabric monorepo checkout provides the layout declared by the catalog's `host_layout`; no setup step or path configuration file is needed. Core is the seed at `Core/`. Domain software lives under `Operations/`; each Operation's presentation lives under `Sites/<operation_id>/`; reconstructable installations live under `Runtimes/`; mutable owner state lives under `States/`; durable domain knowledge lives under `Vaults/`; development and disposable material live under `Tmp/`. A project is an Operation's work context, so the layout has no top-level Projects directory.

The contents of `States/`, `Vaults/`, `Runtimes/`, and `Tmp/` belong to the machine and are never tracked. Vault content comes from separately managed Vault repositories cloned under `Vaults/`. `host_layout.operation_paths` names where one Operation's source, Sites namespace, runtime, state, work, artifacts, and exchange belong; its owner creates the machine-owned ones when needed. Keep physical paths in private local configuration; logical public ResourceReference values never carry them. Existing data needs an explicitly selected adoption or migration.

## Host provisioning

Provisioning shared host dependencies is not part of the Core seed or its release. Its source, pins, prerequisites, commands and effects belong to the top-level `Host/` directory; see `Host/README.md`. Reading Core and seeding an Operation require no provisioned dependency.
