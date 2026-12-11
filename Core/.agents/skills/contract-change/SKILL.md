---
name: contract-change
description: Use when changing a frozen Core contract profile or adopting a new profile major. Edit the catalog, regenerate contract files, choose a compatible version bump, freeze and verify the release, and migrate Operations without dropping support for the previous major early.
---

# Contract Change

## Decide whether this is a contract change

Use `Core/contracts/catalog.json:digest_policy` to identify the frozen payload:
the catalog, generated source-ownership index, generated schemas and generated
common ontology. Put a rule in the contract only if it crosses an Operation
boundary or is needed for portability. Keep domain rules with their Operation.

Tools and templates are unversioned; test changes to them, but do not cut a
release or re-adopt for those changes alone. Guidance needs ordinary review,
not a release. If a change to tools or templates also changes the catalog or
frozen output, follow the contract procedure for that part.

## Edit the catalog and assess compatibility

1. Edit `Core/contracts/catalog.json` first. Use `profiles` and `profile_policy`
   to identify ownership and the stability of each type. Cross-profile references
   may embed kernel types only; name other profiles' payload types instead.
   When the first Operation implements a draft type, cite the implementation
   and its evidence, change the status in the owning profile's `types` map to
   `stable` and use at least a minor bump. A plan or schema is not implementation.
2. From the environment root, generate the schemas, ontology and ownership index,
   then inspect the output, including any removed stale schema:

   ```sh
   python3 Core/tools/release.py generate
   python3 Core/tools/release.py compat
   ```

3. `compat` compares owned catalog values, profile metadata and schemas with
   the last manifest-changing commit reachable from `origin/main` (or `main`
   if there is no `origin/main`). If that history has no freeze, it uses the
   last manifest-changing commit in the repository. Use `--base <git-rev>` to
   override. `FAIL` and exit 1 mean a bump is still owed. Apply the highest
   level needed per profile:

   | Level | Use for |
   |---|---|
   | Patch | Draft-type changes or description/clarification changes with no effect on valid records or their meaning. |
   | Minor | Compatible additions (such as an optional field), relaxed bounds, or draft-to-stable promotion. |
   | Major | Removing or tightening stable content, or changing its meaning. Examples include removing a stable field, adding a required field, and changing a stable constraint. |

   The author must call out meaning changes in the change description and choose
   the corresponding bump even if `compat` asks for less. The tool cannot detect
   semantic breaks. Keep legacy content for existing users only.

## Bump, freeze, verify

Run `release.py bump <profile> <patch|minor|major>` once per affected profile.
For example, after clarifying a kernel type's description without changing its
meaning:

```sh
python3 Core/tools/release.py bump kernel patch
python3 Core/tools/release.py compat
python3 Core/tools/release.py freeze
python3 Core/tools/release.py
```

`bump` rewrites the catalog and regenerates contract views. It advances the
Core display version by a patch for a profile patch or by a minor for a
profile minor or major. The display version does not decide adoption. In a
Git work tree, `freeze` runs `compat` with the same base rule (or `--base`) and
refuses on failure. Outside Git or in a repository with no commits it prints a
skip notice. It still rejects a changed profile digest without a version
increase over the local manifest.
`release.py` with no subcommand verifies the generated files and manifest and
prints release and semantic bundle digests. Check affected records, consumers
and test expectations too. Record the profiles, reasons for each bump,
release identity, check results and any unrun checks.

## Transition a profile major

1. **Widen:** `bump <profile> major` adds the old major to `previous_majors`,
   keeping its adoption ranges satisfied. Define how receiving boundaries
   handle old records; retrieve that major's schemas from Git history for
   local validation. The checkout generates only current schemas. If the new
   major drops a role, keep it in the profile's `roles` list until narrow:
   declarations for previous majors are validated against the current role list.
2. **Migrate:** after the new major is frozen, each affected Operation migrates
   its implementation and fixtures on its own integration stream, verifies the
   contracts it consumes and produces, then records the new range with
   `seed.py adopt <OperationName> <profile> <range>`, e.g. for a kernel major:

   ```sh
   python3 Core/tools/seed.py adopt Demo kernel '^2.0'
   python3 Core/tools/seed.py check Demo
   ```

   For an optional profile, pass every implemented role with repeated `--role`
   flags. Run the Operation's own checks as well. See `operation-seed` for details.
   Compatible patch or minor releases do not require re-adoption when the
   existing range is still satisfied.
3. **Narrow:** only after confirming that every affected Operation has migrated
   and retained old data has a handling policy, run
   `release.py narrow <profile> <major>`. It removes that major from
   `previous_majors` and applies a minor bump. `narrow` refuses if a checked-out
   Operation still declares the retiring major; confirm migration outside the
   checkout separately. Freeze and verify the retirement.

Never hand-edit generated files or the manifest, manually change profile
versions in place of `bump`, delete a manifest to bypass a refusal, or freeze
changed contract bytes without the required profile bump.
