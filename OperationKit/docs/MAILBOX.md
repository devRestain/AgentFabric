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
  the repo ID, `main` genesis, signer fingerprints, exact principals, instances
  and roles. For SSH, provide an explicit `ssh://user@host/repo`, pinned `known_hosts`,
  dedicated transport identity and the installed `operationkit-mailbox-ssh`
  launcher. The `known_hosts` path cannot contain spaces, including macOS
  `~/Library/Application Support`. Use trusted tool paths and disjoint host-key,
  signer and key files outside the mailbox store. Filesystem remotes are for
  disposable trusted fixtures. Serialize each store's use and give it caller-owned
  staging quotas.
- **Ingest:** `fetch_verified` verifies a single-parent chain and returns original
  blob bytes and the next checkpoint. `HistoryError` stops before the failed
  commit; tool failure is not absence. A pass budget can leave valid commits
  pending. Persist the checkpoint and occupied-path index only when all included
  commits are accounted for. Preserve the original index, including quarantined
  slots; a quarantine change behind the cursor requires a rebuild. `read_addition`
  reads a previously accepted blob even if a quarantined tree removed that path.
  Check attributed route via `inspect_submission` and consult the exact path and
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
  The Operation owns selection, expiry resolution, backpressure, daily fences
  and persistence. Protect remote `main` against rewinds/deletion; verification
  does not replace the remote's ref rules during the observe/push interval.
- **Results and remediation:** Pass additions only from the configured verified
  source and verified hub. `read_results` correlates an exact source repo, path,
  frame digest and, for admission, the nested receipt. Missing or mismatched
  results leave intents unresolved. A sender revision needs explicit owner
  action, a correlated signed `EXPIRED`/`UNSUPPORTED_CONTRACT` result or a pinned
  quarantine, and original candidate bytes. Receivers use `verify_remediation`
  with their own verified journal and quarantine list; the admission callback
  returns `False` only when neither uniqueness scope has admitted the candidate.
  `read_hub` validates individual signed release frames, not closure, adoption,
  or revocation policy.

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
