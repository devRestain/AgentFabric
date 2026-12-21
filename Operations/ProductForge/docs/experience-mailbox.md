# ProductForge Experience mailbox runbook

ProductForge uses the common [OperationKit sender](../../../OperationKit/docs/MAILBOX.md#event-triggered-sender)
from the existing Work commands. [SPEC §13](../SPEC.md#13-experience-export) owns
trigger and disclosure policy. This procedure is for the owner on the primary
checkout and runtime, not for development worktrees. No sender CLI, timer or
background process is needed.

## Prepare the private binding

1. Use one private GitHub repository. Review the disclosure audience against
   **everyone with repository access**; branch or path names do not limit reads.
   The owner creates `refs/heads/mailbox/productforge/<instance_id>` and
   `refs/heads/hub` from the same data-free, owner-signed genesis. Only this
   ProductForge instance appends to its producer ref; only LemnosIsland appends
   to hub. Protect the registered `hub` and `mailbox/*/*` branch patterns with
   one active ruleset: owner-only creation, signed commits, linear history, no
   non-fast-forward updates or deletions. Independently pin the remote, refs and
   signers; GitHub's Verified badge does not authorize a writer or candidate.
2. **Key model:** register one SSH authentication key per machine on the machine
   GitHub account. Share that transport identity across local instances on that
   machine. Each instance has a separate local-only signing key; do not register
   it on GitHub. Pin its public fingerprint and principal in the receiver's
   stream registry. ProductForge pins the owner and its producer signer on home,
   and the owner and LemnosIsland signer on hub. No hub signing key on senders;
   isolate the hub credentials and State from unsandboxed producer commands.
3. Prepare `States/Operations/productforge/experience/` (`0700`) and its
   `binding.json` (regular owner-local `0600` file, no symlinks). Follow the
   [format 2 field table](../../../OperationKit/docs/MAILBOX.md#event-triggered-sender)
   for the physical repository ID, SSH URL, host-key file and genesis; distinct
   logical IDs, exact refs and signer registries for home and hub; signing,
   tools and time bounds; and exact adopted InterOp and Experience codecs.
   Match the logical stream IDs with LemnosIsland out of band. Use the pinned
   Gitleaks release from the same Kit guide. Do not reuse the old sender State.
4. Use adopted `PrincipalBinding` records for the producer and hub, and pin
   `productforge → lemnosisland / submit / experience_submission` and
   `lemnosisland → productforge / export / experience_delivery_result`. Check
   the independent ProductForge main-channel notice route in SPEC §10. Set
   `policy_digest` to the lowercase SHA-256 hex of the exact
   [redaction file](../config/experience-redaction.json); the empty default
   project allowlist exports nothing. Each owner-approved policy edit requires
   a re-pin. Set the immutable UTC `eligible_from` to the owner-approved
   admission fence; never move it back to recover missed Work.

**Activation blocker:** the current Kit format-2 implementation requires
`signing.key` to equal `repository.identity`. The disposable GitHub smoke also
observed the signed-commit ruleset rejecting a commit signed with a key not
registered on GitHub. Those constraints do not support the approved separate-key
model. Keep the binding absent or disabled until the owner has a verified
configuration that meets both trust and hosting requirements. Do not substitute
shared signing keys, register instance signing keys, or relax rules as an
operator workaround.

## Activate in order

1. **Disposable smoke — done for the earlier key setup.** Synthetic local
   signature/ref checks and GitHub delivery/refusals, lost acknowledgement,
   disclosure holds and quarantine recovery were exercised. This is not proof
   of the approved key model, live ProductForge/LemnosIsland correlation or
   activation. Verify the approved key setup on disposable infrastructure
   after resolving the blocker above.
2. **Owner-authorized round trip.** Once the binding is viable and LemnosIsland
   admission is ready, restrict the test to the approved canary project and
   one eligible Work admission at or after the fence. Enable only for that
   authorized test; stop unrelated Work triggers during it. Compare the local
   snapshot before and after collection and subsequent Work triggers. Require a
   verified publication and the intended correlated admission, not just a push
   acknowledgement. Unknown/stale status or a coded rejection is not success;
   reconcile the same canary rather than creating another.
3. **Enable routine use** only after the owner accepts that proof and approves
   the project allowlist. Ensure any old scheduled writer is off and preserve
   its evidence. Do not sweep historical Work or re-enable the old writer.

## Observe and recover

From the authorized runtime, this reads the last local snapshot without writing
State, reaching GitHub or retrying an intent:

```sh
Runtimes/productforge/.venv/bin/python -c 'from productforge.experience import sender; r = sender().status(); print(r.state, r.observed_at, r.home_observation, r.awaiting_result, dict(r.reasons))'
```

Use `observed_at` to judge freshness. An absent or stale snapshot is unknown,
not zero deliveries. `published` concerns the producer ref only;
`admitted`/`rejected(CODE)` count verified hub dispositions independently.
For an unconfirmed capture, repair the cause and re-run the existing `work
collect <work_id> --revision <revision>` on the **same known retained Work**.
This is an explicit recovery, not substitute Work or a historical scan.

For a wrong signer, compare the observed tip, last trusted OID and first-parent
chain; coordinate with the owner to pin only the exact offending commit in
`quarantined_commits` on every affected verifier (including hub writer and hub
readers for hub). Re-verify on the next trigger; preserve occupied slots and
original blobs. Structural faults or quarantine behind a verified checkpoint
require owner restore or rebuild, not a rewind, slot reuse or auto-reset.
Back up the journal (including inbox), trust and both bare stores together while
quiescent. Follow the [Kit recovery and upgrade guidance](../../../OperationKit/docs/MAILBOX.md#event-triggered-sender)
for restore and codec changes. ProductForge supplies no historical codec
registry: drain and account for outstanding frames before upgrading Core.
