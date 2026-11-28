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

- Change release version pins only with `tools/release.py bump`, never by hand; preserve prior frozen artifacts unchanged.
- Exclude `manifest.json` itself, hidden files and `__pycache__` from the payload according to the catalog digest policy.
- `release_digest` hashes compact canonical JSON; `manifest.json` is stored indented with sorted keys and a trailing newline, and an Operation's `core_manifest_sha256` hashes those stored bytes.
- Freeze all child instruction files with the payload so adoption guidance has the same immutable identity.

## Skills

- `Core/.agents/skills/core-release/SKILL.md` (`core-release`): read before freezing, verifying or changing a release identity, and before re-adopting a release in an Operation.
