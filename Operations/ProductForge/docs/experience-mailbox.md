# ProductForge Experience mailbox operations

The [specification](../SPEC.md#13-experience-export) owns what can leave ProductForge, when it
can be sent and what a result proves. This runbook is for the operator, not the Director or a
user-facing workflow. `python -m productforge.experience daily|status` is an operator/timer-only
entry point pending the owner's decision to refine the existing no-CLI decision. Do not activate
it until that decision, the exact redaction digest/private audience and the UTC activation fence
and cadence have been approved. It needs no Temporal or Worker.

## Prepare a binding

1. Verify offline first. Separately authorize any disposable GitHub check before touching a
   remote. Use private, append-only home and hub repositories at `refs/heads/main`, with signed,
   linear history and no force-push, deletion or bypass. Pin each owner-signed genesis. The owner
   can include [OperationKit's read-only workflow asset](../../../OperationKit/docs/MAILBOX.md#secret-scanner-and-ci-asset)
   in genesis; CI is not signature verification or admission. Only LemnosIsland writes the hub.
2. Use separate SSH transport identities for home write and hub read-only. Provision a distinct
   machine commit-signing key. Pin the exact host keys and allowed signer fingerprints, trust
   files and tools independently of the remote. Verify the installed Gitleaks archive and binary
   version **8.24.3** using the linked Kit instructions; its scan config is fixed in Kit. Stage
   the verification stores and scratch on a private filesystem with a quota and pass deadline;
   a bounded verification pass does not bound bytes fetched by Git.
3. In the primary checkout's `States/Operations/productforge/experience/` (private directory,
   mode `0700`), prepare a regular owner-local `binding.json` with mode `0600`. Start with
   `{"format":1,"enabled":false}`. Keep the file, credential paths and keys out of Git, logs and
   reports. Do not use environment variables or alternate roots to select production State.
   Before activation, fill these fields and review locally; replace the binding atomically rather
   than editing it while a pass can read it.

| JSON field | Value |
|---|---|
| `format`, `enabled` | Integer `1` and a Boolean. Absent binding or `false` does not start the sender. |
| `eligible_from`, `policy_digest`, `instance_id` | Approved UTC timestamp (`YYYY-MM-DDTHH:MM:SSZ`, optional fractional seconds or `+00:00`), raw lowercase SHA-256 hex of `config/experience-redaction.json` (no `sha256:` prefix), and the opaque home instance label. Do not move the fence to backfill. |
| `tools` | Absolute paths `git`, `ssh`, `ssh_keygen`, `fail_program` (e.g. `/usr/bin/false`), `launcher` (the installed `operationkit-mailbox-ssh`), `gitleaks`; positive numeric `git_timeout` and `scan_timeout` in seconds. |
| `home`, `hub` | Each: distinct opaque `repo_id`, explicit `url` of form `ssh://user@host/repo`, full 40-hex `genesis`, absolute `allowed_signers`, `known_hosts` (space-free) and `identity` paths outside the stores; `signers` array and `quarantined_commits` array of full 40-hex commit OIDs (empty if none). The ref is fixed, not a binding field. |
| `home.signers[]`, `hub.signers[]` | Each: SSH `fingerprint` (`SHA256:` form), exact opaque `principal` and `instance`, `role` (`owner` for genesis/maintenance, `data` for publication), and optional `last_trusted_commit` (full OID for a retired key). The enclosing mailbox supplies repo and Operation identity. |
| `signing` | `principal` matching a non-retired home data signer for `instance_id`, absolute `key` handle, and `committer_email`. Kit verifies the actual signed object against the trusted pins before a push. |
| `principals[]` | Core `PrincipalBinding` records: `principal_id`, `principal_kind` (`ordinary_operation` for ProductForge and `foundation_operation` for LemnosIsland), `operation_id`, `active`, `allowed_request_kinds`, `allowed_submission_recipients`. The active home data principal must allow submission to `lemnosisland`; the hub needs an active data principal. `allowed_request_kinds` is not a mailbox grant. |
| `grants[]` | Exact `sender_operation_id`, `recipient_operation_id`, `action`, `purpose` rows: `productforge` → `lemnosisland`, `submit`, `experience_submission`; and `lemnosisland` → `productforge`, `export`, `experience_delivery_result`. No wildcard. |

Use `sha256sum` on the policy file in the intended checkout and compare its digest to what the owner
approved. A whitespace-only edit changes the digest. Trust, codec and semantic checks use the
installed adopted Core; `seed.py check` verifies profile conformance, not this host binding or
live access. After approval, set `enabled: true` and run `status` from the intended checkout/venv
before considering `daily`. Status does not test remote access, keys or the scanner. If it reports
`config_error`, check the fence, exact policy bytes, adoption, and trust and grants against this
table before trying again. Before the first `daily`, use the pinned `ssh_keygen` tool (`-lf` on the
configured signing key) to compare its SHA-256 fingerprint with the pinned home data signer for the
configured principal and instance. Do not run `daily` if they differ. Never work around a codec or
policy hold by editing queued bytes.

## Inspect and run

Run with the absolute venv Python from the primary checkout and `umask 077`. `status` reads a
local journal snapshot without creating a lock or journal, opening an object store, reconciling
or contacting a remote. `observed_at` dates the snapshot; `null` means no snapshot, not verified
absence. An unresolved age is relative to the snapshot; inspect its timestamp for staleness.
`reasons` includes cumulative `admitted` and `rejected(CODE)` counts for correlated results;
`awaiting_result` means publication was verified but a result has not yet been correlated.

After separate owner authorization, run one `daily` for the live round trip. Check its local
report and later confirm exact signed result correlation. A successful push is not admission; a
missing or invalid result stays unresolved. Do not run a timer until the live check is accepted.

| Exit | Meaning |
|---:|---|
| `0` | Normal completion, including `awaiting_result` with no other pending reason, or `disabled`. Inspect the reported state and counts. |
| `2` | Usage: only `daily` and `status`. |
| `3` | Invalid or incomplete configuration; does not initialize the journal/stores, use keys or connect. |
| `4` | Operational deferral (e.g. unobserved publication, tool failure or sources pending). Do not infer absence or push manually. |
| `5` | Permanent hold or trusted-history alert; investigate using the safe reason code. Takes precedence over operational deferral. |

## Journal operations

Quiesce the sender and hold `experience/sender.lock` for a consistent private backup or restore
of `sender.sqlite3` and both bare stores.

- Preserve all objects and refs, including `refs/mailbox/retained/*`. Never prune unresolved objects or reset the journal.
- A trust rebuild must preserve the original occupancy, quarantine, dedup and result indexes and the exact retained bytes.
- For a restore or an instance handoff, fence the old writer first. Restore the matching DB and stores together, with the same instance and eligibility fence. Reconcile both pinned `main` refs before resuming writes.

## Example systemd user schedule (not installed)

After approval, adapt these examples to absolute paths in the owner checkout and venv. Confirm the
user manager works on the WSL host (if applicable), with the intended linger/login behavior and
private network reachability. Check `status` separately; the timer runs only `daily`. Waiting for
a result alone is a successful oneshot; investigate exit 4 rather than marking it as success.

`productforge-experience.service`:

```ini
[Unit]
Description=ProductForge Experience daily mailbox pass

[Service]
Type=oneshot
WorkingDirectory=/absolute/path/to/AgentFabric
ExecStart=/absolute/path/to/venv/bin/python -m productforge.experience daily
UMask=0077
TimeoutStartSec=10min
```

`productforge-experience.timer`:

```ini
[Unit]
Description=ProductForge Experience UTC schedule

[Timer]
OnCalendar=*-*-* 02:15:00 UTC
Persistent=true

[Install]
WantedBy=timers.target
```

Only after authorization, install these as user units, run `systemctl --user daemon-reload` and
`systemctl --user enable --now productforge-experience.timer`. `Persistent=true` can trigger a
missed invocation on startup; the sender still permits only the current UTC day's slot. Verify
the timer with `systemctl --user list-timers productforge-experience.timer`, and disable it with
`systemctl --user disable --now productforge-experience.timer` when suspending the schedule; stop
and check the one-shot separately before any journal maintenance. Neither timer deployment nor a
live hub round trip is verified by offline tests.
