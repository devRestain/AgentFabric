# Exact Core Artifact Identity

## Definition and contents

- Treat `manifest.json` as the exact file inventory and digest for the current Core release, including its seed templates and tools.
- Keep earlier manifests in Git history; keep the release tool in `../tools/release.py` and verification reports outside Core.
- Keep this directory flat; it contains artifact identity rather than distribution or runtime machinery.

## Adopt an artifact

- Bind an Operation to the manifest's exact Core version and digest alongside the selected schema and semantic versions.
- Compare payload file bytes with the manifest when artifact integrity needs verification.
- Distinguish byte equality from publisher trust, installation, activation, and domain acceptance.
- Treat sharing or pulling these files as reference adoption preparation; require separate authorization for publication and operational effects.

## Freeze an identity

- Bump the Core release version before freezing changed payload bytes.
- From the repository root, freeze with `python3 Core/tools/release.py --write` and verify with `python3 Core/tools/release.py`; preserve prior frozen artifacts unchanged.
- Exclude `manifest.json` itself from its payload digest according to the catalog digest policy.
- Freeze all child instruction files with the payload so adoption guidance has the same immutable identity.
