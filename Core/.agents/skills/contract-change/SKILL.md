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

3. `compat` uses Git to compare with the latest commit that changed the frozen
   manifest, or an explicit baseline (`compat --base <git-rev>`). It reports the
   minimum bump per profile and why; `FAIL` and exit 1 are expected when a bump
   is still owed. Apply the highest level needed per profile:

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
profile minor or major. The display version does not decide adoption. Check
`compat` before `freeze`: freezing rejects a changed profile digest without a
version increase, but it does not check that the bump level is sufficient.
Running `release.py` with no subcommand verifies generated files and the frozen
manifest. Check affected records and consumers too; review test expectations
that assume the previous versions. Record the profiles, reasons for each bump,
release identity, check results and any unrun checks.

## Transition a profile major

1. **Widen:** prepare owners to accept both versions while the new interface is
   introduced. Keep the previous major supported throughout the transition;
   define how old records are recognized and handled at receiving boundaries.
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
3. **Narrow:** retire the old contract only after affected producers and
   consumers have migrated and any retained old data has an explicit handling
   policy. Verify that retirement separately.

The compatibility window is a rollout responsibility, not a dual-version mode
in these tools. The checkout has one current version per profile; `adopt`
validates the whole declaration against it, and does not migrate runtime State
or records. Keep other declared ranges satisfiable when migrating a profile.

Never hand-edit generated files or the manifest, manually change profile
versions in place of `bump`, delete a manifest to bypass a refusal, or freeze
changed contract bytes without the required profile bump.
