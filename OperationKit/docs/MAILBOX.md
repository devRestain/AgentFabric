# Git mailbox integration

Use `operationkit.mailbox` with the **adopted** `interop_policy.bindings.git-mailbox`
`tuples` and `limits`. The library does not load Core or keep a second policy.
`codecs(profile, record_type, version, record)` must validate the exact installed
schema and return `None` on success; it must raise on rejection (including if a
schema validator returns a nonempty error list). Do not fall back to another
version. Enforce installed semantic pins and verify Operation grants in the
owning Operation. A verified Git signer and route are not admission authority.

- **Pin:** Initialize each caller-owned, private bare object store with
  `init_store`. Use absolute trusted tool and `allowed_signers` paths; configure
  a failing executable (such as `/usr/bin/false`) for non-SSH verification. Pin
  physical repository, full ref, distinct opaque logical `repo_id`, genesis,
  signer fingerprints, exact principals, instances and roles. Each store, trust
  registry, checkpoint and quarantine list belongs to one stream. For SSH,
  provide an explicit `ssh://user@host/repo`, pinned `known_hosts`, the machine's
  transport identity and the installed `operationkit-mailbox-ssh` launcher.
  The `known_hosts` path cannot contain spaces, including macOS
  `~/Library/Application Support`. Use trusted tool paths and separate host-trust,
  signer-trust, transport-key and signing-key files outside the mailbox stores
  and scratch directory. Filesystem remotes are for
  disposable trusted fixtures. Serialize each store's use and give it caller-owned
  staging quotas; a fetch's verification budget does not bound its Git pack.
- **Layout:** The default `refs/heads/main` retains its existing logical ID,
  checkpoint/intent bytes in legacy callers, and path-only result slots. Shared
  refs use `refs/heads/mailbox/<operation_id>/<instance_id>` for producers and
  `refs/heads/hub` for LemnosIsland. The owner creates them at the same pinned
  signed genesis; no later owner maintenance is trusted on shared refs. Install
  and pin exact shared-layout codecs (InterOp ≥1.3.0 and Experience ≥1.2.1).
- **Ingest:** `fetch_verified` verifies a single-parent chain and returns original
  blob bytes and the next checkpoint. `HistoryError` stops before the failed
  commit; tool failure is not absence. A pass budget can leave valid commits
  pending. Persist the checkpoint and occupied-path index only when all included
  commits are accounted for. Preserve the original index, including quarantined
  slots; a quarantine change behind the cursor requires a rebuild. `read_addition`
  reads a previously accepted blob even if a quarantined tree removed that path.
  Persist `Checkpoint.ref` for shared streams; never treat a missing field as
  shared. `Origin` and `Prepared` are unchanged; pin the full stream separately
  beside a persisted intent, and check it on observation, retry and reparent.
  `inspect_submission` is routing, not exact codec verification: use a
  shared-layout codec for receiver-side frame decoding. Consult the exact path and
  blob replay index before invoking `decode_frame` with first-admission time.
  Use `scan_files` before admitting new candidates. Keep the audit request digest
  via `interops.request_digest` with the adopted projection. The Operation owns
  decisions and reads the verified hub before making or recovering one.
- **Prepare and publish:** Use a complete verified base, exact frame bytes,
  `SigningKey`, and a fail-closed scanner. Persist the returned prepared OID,
  base and immutable intent before `publish`; retain their Git objects until
  accounted for. Reconcile on restart with `observe_publication`. Only `absent`
  allows another push; conflict, unreachable
  history, scan failure and expiry hold. Persist publishing status only after
  `published` evidence, not from a Git exit code. The optional `Reparent` callback
  must durably save the replacement OID before the single bounded second push.
  Verification does not replace the remote's ref rules during the observe/push
  interval.
- **Results and remediation:** Pass additions only from the configured verified
  source and verified hub. For a shared producer supply its `Binding` as
  `source=` to `candidate_path_digest`, `result_path` and `read_results`. The
  slot digest includes the logical stream ID and a LF before the exact path;
  never try both slot algorithms. `read_results` checks the source stream,
  exact path, frame digest, result ID and, for admission, the independent exact
  nested receipt pins and the source's exact codec. A refusal does not require its
  source to decode, because that can be why it was refused. Missing or mismatched
  results leave intents unresolved. A sender revision needs explicit owner
  action, a correlated signed `EXPIRED`/`UNSUPPORTED_CONTRACT` result or a pinned
  quarantine, and original candidate bytes. Receivers use `verify_remediation`
  with their own verified journal and quarantine list; the admission callback
  returns `False` only when neither uniqueness scope has admitted the candidate.
  `read_hub` validates individual signed release frames, not closure, adoption,
  or revocation policy.

## Owner checklist: GitHub access and new writers

1. **Once per machine:** Register one SSH public key under the `IridiumScape`
   machine account as an **Authentication** key. All instances on that machine
   use its private key as their transport identity. For a new instance on an
   existing machine, reuse that handle; do not register another key.
2. **Once per repository:** Use one active ruleset for `mailbox/*/*` and `hub`:
   require linear history, block force pushes and deletions, and keep branch
   creation owner-only. Leave **Require signed commits** off. Verify the pinned
   owner-signed genesis locally; registering the owner's signing key on GitHub
   is optional. A GitHub “Verified” badge or repository write access grants no
   stream authority. Repository access also determines who can read the data.
3. **For each new writer:** Generate a separate SSH signing key locally (for
   example, Ed25519 with `ssh-keygen -t ed25519 -f "$signing_key"`, using a
   private absolute path and a key usable without prompts for unattended runs).
   Every instance and the LemnosIsland hub writer has its own signing key. Do
   not register these keys on GitHub. Give the owner only the signing public key.
4. **Before enabling the writer:** The owner creates the exact ref at the pinned
   signed genesis and pins the signer in the receiver's local trust for that
   stream. In `allowed_signers` add `<principal> <key type> <base64 public key>`;
   in the `Binding` registry pin the `SHA256:…` fingerprint from
   `ssh-keygen -l -E sha256 -f "$signing_key.pub"` with the same principal,
   instance, logical stream ID and `data` role. Do not reuse a data signer on
   another stream. Pin the same stream and signer locally wherever it is
   verified. Configure the writer's transport and signing handles separately.

## Event-triggered sender

Use `operationkit.experience.Sender` in the owning Operation after committing a
source event, and `flush(deadline=…)` at natural retry points. There is no CLI,
background worker, timer or Work scan. The `Adapter` supplies proof from the
known locator and a digest-checked closed disclosure policy. Capture supplies
only an opaque key (≤512 UTF-8 bytes), `sha256:` source digest, UTC fence basis
and opaque locator (≤4096 UTF-8 bytes). Extraction returns `Defer` only for
locator-specific incomplete proof; raise on global outages. The locator is held
and removed from the inbox after three actual extraction deferrals. Do not
expose raw facts through keys, diagnostics or notices. The scanner is defense
in depth, not permission to disclose an Operation's content.

The caller supplies its absolute private `experience/` directory (0700) and an
owner-local `binding.json` (0600, no symlinks, ≤128 KiB). Format 2 fields:

| Field | Value |
|---|---|
| `format`, `enabled`, `eligible_from` | `2`, boolean, immutable UTC activation fence from owner approval; no backfill. |
| `instance_id`, `policy_digest` | Core instance ID, lowercase SHA-256 hex of the exact policy file at `Settings.policy_path`. |
| `repository` | `repo_id` (physical identity), `url` (SSH), `genesis`, `known_hosts`, `identity` (absolute machine authentication key handle, shareable across sender bindings). |
| `home`, `hub` | Distinct logical `repo_id`, exact `ref`, absolute `allowed_signers`, `signers`, `quarantined_commits`. Each signer pins `fingerprint`, `principal`, `instance`, `role`, and optionally `last_trusted_commit`. Same owner pins at genesis, distinct stream signer trust files. |
| `signing` | `principal`, `key` (absolute local signing key handle for this instance, separate from `repository.identity`), `committer_email`. No hub private signing key on the sender. |
| `codecs` | Explicit `[profile, record_type, exact_version]` triples for `InterOpsEnvelope`, `ExperienceCandidate`, `ExperienceMailboxResult`, and `ExperienceDeliveryReceipt`. Include adopted exact pins, plus any explicitly installed historical pins needed for replay. |
| `tools` | Absolute `git`, `ssh`, `ssh_keygen`, `fail_program`, `launcher`, `gitleaks` paths, and positive finite `git_timeout`, `scan_timeout` seconds. |
| `principals`, `grants` | Adopted `PrincipalBinding` records and exact candidate/result grants (`sender_operation_id`, `recipient_operation_id`, `action`, `purpose`). |
| `trigger_seconds` | Optional 10–60 s, default 30 s; clamped to the caller deadline. |

Missing/disabled binding does nothing. A valid enabled header permits durable
locator capture before full validation; a later `config_error` keeps that
locator. A bad header cannot capture it. On unconfirmed capture repair the
reported failure and replay **the same known retained locator**, not a scan or
an altered activation fence. Capture uses short SQLite transactions
(`synchronous=FULL`, busy wait ≤50 ms and remaining time); contention on the
nonblocking transport lock does not block inbox inserts. The one pass shares
verification work across both streams (128 commits, 256 items, 17 MiB), with
backpressure at 512 inbox locators and 512 unresolved candidates. One active
intent is reconciled before selecting one oldest-ready batch. A no-push
settlement may leave room for selection. Reserve `min(5 s, initial budget/3)`
for independent notice delivery. Within the transport budget, stop pushes
`min(6 s, initial budget/3)` before the tool deadline to leave time for
post-push observation, without shortening the durable capture deadline or
using the notice reserve. In a disposable GitHub smoke run, successful SSH
fetches took about 2 s, pushes about 2.8 s, and sender triggers about 15 s.
Git/SSH and scanner invocations use the remaining absolute monotonic budget,
with process-group termination and reaping on timeout. Callbacks must
cooperate with their deadlines. A push timeout is not absence.

`status()` reads the last timestamped local report without recovery or effects;
missing means unknown. `admitted`/`rejected(CODE)` count distinct correlated
results, not published pushes. Hold integrity or privacy violations; ordinary
persistent failures alert after three actual consecutive failures. Config and
capture failure use the independent notice path immediately, deduplicated per
code and UTC day. Honor the notice deadline and return true only for confirmed
(or retained duplicate) delivery.

Do not reuse legacy sender State or run old writers concurrently. Back up the
journal (including inbox), trust and both bare stores quiescent; retain exact
published and admitted evidence, not only the latest tip. Before upgrading
Core, drain publications and account for results or install and pin exact
historical codecs. Interrupted transport may leave known staging refs and Git
locks; Kit only discards those under the exclusive sender lock, after validating
the store. Only a marked, object-free partial initialization with no checkpoint
or intent can be rebuilt automatically. Missing retained objects, bad store
configuration and changed stream pins require owner restore, not a reset. For
wrong-signer history pin only the exact offending OID on each affected verifier
and re-verify; quarantine behind a checkpoint requires owner rebuild. Never
rewind a ref or reuse an occupied slot.

## Secret scanner and CI asset

Use the gitleaks **8.24.3** release archive binary, not the container image:
`Gitleaks` expects `8.24.3`, but the image reports `v8.24.3`. Verify the archive
before installing the binary or adding it to a tool-enabled test's `PATH`.
SHA-256 values from the
[release checksum file](https://github.com/gitleaks/gitleaks/releases/download/v8.24.3/gitleaks_8.24.3_checksums.txt):

| Archive suffix (`gitleaks_8.24.3_…`) | SHA-256 |
| --- | --- |
| `linux_x64.tar.gz` | `9991e0b2903da4c8f6122b5c3186448b927a5da4deef1fe45271c3793f4ee29c` |
| `linux_arm64.tar.gz` | `5f2edbe1f49f7b920f9e06e90759947d3c5dfc16f752fb93aaafc17e9d14cf07` |
| `darwin_x64.tar.gz` | `41c44ae8ad1d6eef57d4526ad0fd67d8129eee9a856f55c2b3b9395fd3d9ec0f` |
| `darwin_arm64.tar.gz` | `b90f13bb8c90ab72083d9b0c842e39dafb82c0e5c3f872f407366b7a58909013` |

`Gitleaks` uses the built-in rules of that version via pinned config bytes
`[extend]\nuseDefault = true\n`, SHA-256
`27630a96d6c55755cc37620f3933d5cab94b1eb78a726a32e11212972525d76e`.
Both the scanner and the workflow check exact blobs and individual decoded
string values, disable inline allow markers, use an empty ignore directory, and
redact/discard scanner output. No mailbox content supplies their configuration.
A finding is distinct from tool failure; neither permits publication.

`workflow_asset()` returns the packaged `mailbox_assets/mailbox.yml` for the
owner to copy into owner-signed genesis. Its static shape/size checks mirror the
initial wire limits; review the asset when updating policy or tools. Actions is
a read-only post-push check, not local signature verification or admission. It
must not receive deploy keys, other secrets, or a privileged runner. Run the
sender scan **before** pushing: a published secret remains in Git history.
