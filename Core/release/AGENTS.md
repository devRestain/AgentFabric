# Frozen Contract Identity

- `manifest.json` freezes profile versions, file digests and contract identity. `catalog.json:digest_policy` defines the inputs: catalog, generated ownership index, schema files and generated semantic bundle; documentation, tools, templates and the manifest itself are outside the payload.
- `NOTES.md` owns release notes, including intentional compatibility differences.
- Hash exact file bytes and use canonical JSON for the release and profile digest inputs. Artifact integrity is not publisher trust, runtime adoption or acceptance. `core_release_version` is display-only; adoption is by profile ranges.
- Verify with `release.py` (default `verify`). After catalog edits, run `generate` and use `compat [--base <git-rev>]` to compare with the last freeze or an explicit Git baseline.
- Use `bump <profile> <patch|minor|major>` then `freeze` for contract changes; verify again afterwards. Do not hand-edit the manifest or rewrite prior frozen identities. Reject changes to a profile digest without a version increase.

Read `Core/.agents/skills/contract-change/SKILL.md` before changing contract identity or adopting a new profile major.
