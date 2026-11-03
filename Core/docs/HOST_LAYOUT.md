# Host layout and shared work paths

The catalog's `host_layout` defines the seed layout. Core is static material at `Core/`. Domain software lives under `Operations/`; reconstructable installations live under `Runtimes/`; mutable owner state lives under `States/`; durable domain knowledge lives under `Vaults/`; development and disposable material live under `Tmp/`. A project is an Operation's work context, so the layout has no top-level Projects directory.

After placing Core inside a user-designated Fabric root, an agent may read the catalog and create this structure itself, or run the generated POSIX shell script:

```sh
sh /absolute/fabric/root/Core/setup-host.sh /absolute/fabric/root
sh /absolute/fabric/root/Core/setup-host.sh /absolute/fabric/root example
```

The optional Operation ID creates source, runtime, state, work, artifacts, and exchange directories for that owner. The script creates directories and the relative shared path configuration only. It preserves existing files, rejects symlinks and path conflicts, and accepts an existing configuration only when its exact bytes match. Existing data needs an explicitly selected adoption or migration; directory creation does not convert it.

`States/System/Fabric/paths.json` contains relative paths and a layout version. Resolve them against the designated Fabric root when configuring an Operation or its agent. Keep physical paths in private local configuration; logical public ResourceReference values never carry them. Each Operation may choose a concrete backend and additional private layout while exposing the same contracted identities and ownership.

The setup script needs a POSIX shell and basic local utilities. Reading this seed needs no interpreter, container, service, account, or dependency installation. The seed does not edit global shell settings or automatically start software.

## Logical ownership and deferred provisioning

`States/Operations/<operation_id>/` is detachable persistent storage logically owned by the Operation. Runtime and shared service execution belong to the host; independently governed Vault knowledge has separate ownership. See `OWNERSHIP_AND_PORTABILITY.md` for classification and document roles.

The architecture's `Services/` boundary is documentation for future shared service work. It is not added to this helper's directory list or path configuration. Executable host layout 1.0.0 is unchanged. Bootstrap is abstract, low priority, and implemented only when another host is actually needed.
