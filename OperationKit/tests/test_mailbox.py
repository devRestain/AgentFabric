import json
import shutil
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from operationkit import _mailbox_cli as cli
from operationkit import mailbox as m
from operationkit.canonical import canonical, sha256
from operationkit.versions import UnsupportedContract

GOLDEN = (Path(__file__).parent / "fixtures" / "mailbox_golden.jsonl").read_bytes().splitlines()
SHARED = (Path(__file__).parent / "fixtures" / "mailbox_shared_golden.jsonl").read_bytes().splitlines()
CANDIDATE = "instances/wsl/candidates/2026/06/candidate.95f20005d964c595ce6286c32d87a7e0/r1.json"
RECEIPT = "receipts/productforge/wsl/6efb11a011e593b695cd7006b39466ed3b42da9ec1101057dbef1a0b09ba6f48.json"
RELEASE = "releases/productforge/build-check/1.0.0/release/build-check.json"
PRODUCER = m.Origin("mailbox.productforge", "productforge", "principal.productforge.wsl", "wsl")
SIBLING = m.Origin("mailbox.productforge", "productforge", "principal.productforge.mac", "mac")
HUB = m.Origin("mailbox.lemnosisland", "lemnosisland", "principal.lemnosisland.wsl", "wsl")
NOW = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)
LIMITS = {"max_payload_bytes": 65536, "max_frame_bytes": 69632, "max_ttl_seconds": 2592000,
          "max_future_clock_skew_seconds": 300, "max_commit_items": 64, "max_commit_bytes": 4456448}
TUPLES = tuple(dict(zip(("message_kind", "purpose", "payload_type", "action", "sender", "resource_kind", "scope", "resource_id"),
                        (message_kind, purpose, "experience." + payload, action, sender, "exchange", scope,
                         "exchange.lemnosisland." + scope), strict=True))
               for message_kind, purpose, payload, action, sender, scope in (
                   ("standard_submission", "experience_submission", "candidate", "submit", "producer", "experience"),
                   ("mailbox_publication", "experience_delivery_result", "mailbox-result", "export", "lemnosisland", "experience"),
                   *(("mailbox_publication", "capability_distribution", payload, "export", "lemnosisland", "capability")
                     for payload in ("semantic-assertion", "semantic-assertion-review", "capability-release", "capability-promotion-receipt")),
               ))
CODEC_ARGS = {"tuples": TUPLES, "limits": LIMITS}


def codecs(profile, name, version, record):
    if version != "1.2.0":
        raise UnsupportedContract(profile, name, version, frozenset({"1.2.0"}))
    if record["schema_version"] != version:
        raise AssertionError("not selecting the exact marker")


def shared_codecs(profile, name, version, record):
    expected = "1.3.0" if profile == "interop" else "1.2.1"
    if version != expected:
        raise UnsupportedContract(profile, name, version, frozenset({expected}))
    if record.get("schema_version") != version:
        raise AssertionError("not selecting the exact shared marker")


def clean(_):
    return True


def d(binary):
    return "sha256:" + sha256(binary)


def wrap(env, payload):
    encoded = canonical(payload)
    env.update(payload_digest=d(encoded), payload_size_bytes=len(encoded))
    return canonical({"envelope": env, "payload": payload})


def for_path(env, repo, path):
    token = m.path_token(repo, path)
    env.update(message_id="msg." + token, request_id="req." + token)
    if env["message_kind"] == "mailbox_publication":
        env["idempotency_key"] = "publication." + token


def candidate(*, origin=PRODUCER, revision=1, evt="event.1", source=None, **envelope_changes):
    data = json.loads(source or GOLDEN[0])
    p, e = data["payload"], data["envelope"]
    p.update(source_instance_id=origin.instance, source_event_id=evt)
    p["source_record"]["record_id"] = evt
    candidate_id = "candidate." + sha256(canonical([origin.operation_id, origin.instance, evt, p["source_revision"]]))[:32]
    p.update(candidate_id=candidate_id, idempotency_key="submission." + candidate_id)
    p["candidate_fingerprint"] = d(canonical({k: v for k, v in p.items() if k not in {
        "candidate_id", "idempotency_key", "candidate_fingerprint"}}))
    path = m.candidate_path(origin.instance, p["occurred_at"], candidate_id, revision)
    for_path(e, origin.repo_id, path)
    e.update(payload_reference_id=candidate_id, idempotency_key=p["idempotency_key"], revision=revision,
             sender_principal_id=origin.principal, **envelope_changes)
    return path, wrap(e, p)


def result(*, source_path=CANDIDATE, source=GOLDEN[0], rejection=None, receipt_changes=None):
    frame = json.loads(GOLDEN[1])
    e, p = frame["envelope"], frame["payload"]
    candidate_payload = json.loads(source)["payload"]
    origin = candidate_payload["source_instance_id"]
    path = m.result_path("productforge", origin, source_path)
    token = m.path_token(PRODUCER.repo_id, source_path)
    for_path(e, HUB.repo_id, path)
    e["payload_reference_id"] = "result." + token
    p.update(result_id=e["payload_reference_id"], candidate_path_digest=d(source_path.encode()),
             submission_digest=d(source), source_instance_id=origin)
    if rejection:
        p.update(disposition="rejected", code=rejection)
        del p["receipt"]
    else:
        p["receipt"].update(receipt_id="receipt." + token, candidate_id=candidate_payload["candidate_id"],
                            idempotency_key=candidate_payload["idempotency_key"], payload_digest=d(canonical(candidate_payload)))
        p["receipt"].update(receipt_changes or {})
    return path, wrap(e, p)


class Frames(unittest.TestCase):
    def decode(self, raw=GOLDEN[0], *, origin=PRODUCER, path=CANDIDATE, **kwargs):
        return m.decode_frame(raw, origin=origin, path=path, **({"codecs": codecs, **CODEC_ARGS} | kwargs))

    def test_golden_wire_and_nested_exact_codec(self):
        calls = []
        for raw, origin, path in zip(GOLDEN, (PRODUCER, HUB, HUB), (CANDIDATE, RECEIPT, RELEASE), strict=True):
            frame = self.decode(raw, origin=origin, path=path, codecs=lambda *args: calls.append(args[:3]))
            exact = m.encode_frame(frame.envelope, frame.payload, origin=origin, path=path, codecs=codecs, **CODEC_ARGS)
            self.assertEqual(raw, exact)
        self.assertEqual(calls, [("interop", "InterOpsEnvelope", "1.2.0"), ("experience", "ExperienceCandidate", "1.2.0"),
                                 ("interop", "InterOpsEnvelope", "1.2.0"), ("experience", "ExperienceMailboxResult", "1.2.0"),
                                 ("experience", "ExperienceDeliveryReceipt", "1.2.0"),
                                 ("interop", "InterOpsEnvelope", "1.2.0"), ("experience", "CapabilityRelease", "1.2.0")])
        self.assertEqual(m.result_path("productforge", "wsl", CANDIDATE), RECEIPT)
        self.assertEqual(candidate(), (CANDIDATE, GOLDEN[0]))
        self.assertEqual(result(), (RECEIPT, GOLDEN[1]))

    def test_strict_json_and_limits_even_with_permissive_codec(self):
        raw = GOLDEN[0]
        for malformed in (raw + b"\n", b"\xef\xbb\xbf" + raw, b" " + raw, raw[:-1] + b',"payload":{}}',
                          raw.replace(b'"hop_count":0', b'"hop_count":0,"hop_count":0'),
                          raw.replace(b'"hop_count":0', b'"hop_count":NaN'),
                          raw.replace(b'"hop_count":0', b'"hop_count":1e9999'),
                          raw.replace(b'"hop_count":0', b'"hop_count":Infinity'),
                          raw.replace(b'"hop_count":0', b'"hop_count":-Infinity'), b'\xff'):
            with self.subTest(malformed=malformed[:30]), self.assertRaises(m.MailboxError):
                self.decode(malformed)
        for bad in (float("nan"), -float("inf"), float("inf"), {1: 2}, (1, 2), "\udfff"):
            frame = json.loads(raw)
            frame["payload"]["bad"] = bad
            with self.subTest(bad=bad), self.assertRaises(m.MailboxError):
                m.encode_frame(**frame, origin=PRODUCER, path=CANDIDATE, codecs=codecs, **CODEC_ARGS)
        for limits in (LIMITS | {"max_frame_bytes": len(raw) - 1}, LIMITS | {"max_payload_bytes": 1742},
                       LIMITS | {"max_ttl_seconds": 2591999}):
            with self.assertRaises(m.MailboxError):
                self.decode(limits=limits)
        self.decode(limits=LIMITS | {"max_frame_bytes": len(raw), "max_payload_bytes": 1743})
        self.assertEqual(canonical(float("nan")), b"NaN")  # Legacy helper unchanged.

    def test_exact_markers_tuple_route_digest_and_clock(self):
        for updates, code in (({"schema_version": None}, "UNSUPPORTED_CONTRACT"),
                              ({"schema_version": "1.1.0", "contract_version": "1.1.0"}, "UNSUPPORTED_CONTRACT"),
                              ({"payload_schema_version": "1.1.0"}, "UNSUPPORTED_CONTRACT"),
                              ({"payload_size_bytes": 1}, "DIGEST_MISMATCH"),
                              ({"recipient_operation_id": "another"}, "FORBIDDEN"),
                              ({"scope": "capability"}, "FORBIDDEN"),
                              ({"classification": "restricted"}, "FORBIDDEN"),
                              ({"message_kind": "notification"}, "FORBIDDEN"),
                              ({"hop_count": 1}, "HOP_LIMIT"),
                              ({"idempotency_key": "submission.other"}, "FORBIDDEN")):
            frame = json.loads(GOLDEN[0])
            frame["envelope"].update(updates)
            with self.subTest(updates=updates), self.assertRaises(m.MailboxError) as err:
                self.decode(canonical(frame))
            self.assertEqual(err.exception.code, code)
        with self.assertRaises(m.MailboxError):
            self.decode(tuples=())  # No hard-coded tuple fallback.
        with self.assertRaises(m.MailboxError):
            self.decode(path=CANDIDATE.replace("r1", "r01"))
        with self.assertRaises(m.MailboxError):
            self.decode(origin=SIBLING)
        with self.assertRaises(m.MailboxError):
            self.decode(codecs=lambda *_: ["schema refused"])
        parsed = self.decode()
        issued = datetime.fromisoformat(parsed.envelope["issued_at"])
        self.decode(now=issued - timedelta(seconds=300))
        with self.assertRaises(m.MailboxError):
            self.decode(now=issued - timedelta(seconds=301))
        with self.assertRaises(m.MailboxError) as err:
            self.decode(now=issued + timedelta(seconds=2592000))
        self.assertEqual(err.exception.code, "EXPIRED")
        self.decode(GOLDEN[1], origin=HUB, path=RECEIPT, now=NOW + timedelta(days=365))
        hub = json.loads(GOLDEN[1])
        del hub["payload"]["receipt"]["schema_version"]
        with self.assertRaises(m.MailboxError) as err:
            self.decode(wrap(hub["envelope"], hub["payload"]), origin=HUB, path=RECEIPT)
        self.assertEqual(err.exception.code, "UNSUPPORTED_CONTRACT")
        self.assertEqual(m.candidate_path("wsl", "2026-07-01T00:30:00+01:00", CANDIDATE.split("/")[-2]), CANDIDATE)

    def test_scan_raw_and_individual_text_and_fail_closed(self):
        calls = []
        m.scan_files({CANDIDATE: GOLDEN[0], RELEASE: GOLDEN[2]}, scanner=lambda data: not calls.append(data), limits=LIMITS)
        self.assertIn(GOLDEN[0], calls[0])
        self.assertIn(b"Test returned exit 1.\nBuild was not published.", calls[0])
        self.assertIn(b"The build stopped after a test failed.", calls[0])
        self.assertIn(b"Build test failed.", calls[0])
        self.assertIn(b"ProductForge builds", calls[0])
        self.assertIn(b"Proposal: report the failing test before stopping the build.", calls[0])
        with self.assertRaises(m.ScanFinding):
            m.scan_files({CANDIDATE: GOLDEN[0]}, scanner=lambda _: False, limits=LIMITS)
        with self.assertRaises(m.ToolError):
            m.scan_files({CANDIDATE: GOLDEN[0]}, scanner=lambda _: None, limits=LIMITS)
        def unavailable(_):
            raise RuntimeError("should not escape the scan boundary")
        with self.assertRaisesRegex(m.ToolError, "^mailbox scanner failed$"):
            m.scan_files({CANDIDATE: GOLDEN[0]}, scanner=unavailable, limits=LIMITS)

    def test_pinned_gitleaks_ignores_inline_allow(self):
        exe = shutil.which("gitleaks")
        if not exe:
            self.skipTest(f"pinned gitleaks {cli.GITLEAKS_VERSION} not on PATH")
        with TemporaryDirectory() as tmp:
            scanner = m.Gitleaks(Path(exe).absolute(), Path(tmp), timeout=20)
            if not scanner.available():
                self.skipTest(f"gitleaks on PATH is not the pinned {cli.GITLEAKS_VERSION}")
            m.scan_files({CANDIDATE: GOLDEN[0]}, scanner=scanner, limits=LIMITS)
            frame = json.loads(GOLDEN[0])
            # Intentionally synthetic GitHub token shape, not a live credential.
            frame["payload"]["content"]["observation"] = "ghp_" + "aB3dE9FgH0jK2LmN5pQ6rS8tU1vW4xYzC7iO" + " # gitleaks:allow"
            raw = wrap(frame["envelope"], frame["payload"])
            nested = Path(tmp) / "node_modules" / "scratch"
            nested.mkdir(parents=True)
            for scratch in (Path(tmp), nested):
                with self.subTest(scratch=scratch), self.assertRaises(m.ScanFinding):
                    m.scan_files({CANDIDATE: raw}, scanner=replace(scanner, scratch=scratch), limits=LIMITS)

    def test_workflow_asset_is_read_only_and_pins_scanner(self):
        workflow = m.workflow_asset()
        for marker in (b"contents: read", b"persist-credentials: false", b"--ignore-gitleaks-allow", b"--redact=100",
                       b"--gitleaks-ignore-path", b"$RUNNER_TEMP", cli.GITLEAKS_VERSION.encode(),
                       cli.GITLEAKS_CONFIG_DIGEST.encode(), b"--name-status", b"git cat-file blob"):
            self.assertIn(marker, workflow)
        self.assertNotIn(b"contents: write", workflow)

    def test_ssh_launcher_uses_explicit_pins_and_no_ambient_config(self):
        remote = m.SSHRemote("ssh://git@host.example/mailbox.git", Path("/tools/ssh"), Path("/tools/launcher"),
                             Path("/pins/known_hosts"), Path("/keys/identity"))
        with patch.dict("os.environ", remote.environment() | {"SSH_AUTH_SOCK": "/ambient-agent"}, clear=True), \
                patch("sys.argv", ["launcher", "git@host.example", "git-upload-pack '/mailbox.git'"]), \
                patch.object(cli.os, "execve") as execute:
            cli._ssh_main()
        executable, argv, env = execute.call_args.args
        self.assertEqual(executable, "/tools/ssh")
        self.assertEqual(argv[:5], ["/tools/ssh", "-F", "/dev/null", "-i", "/keys/identity"])
        self.assertIn("UserKnownHostsFile=/pins/known_hosts", argv)
        self.assertIn("StrictHostKeyChecking=yes", argv)
        self.assertNotIn("SSH_AUTH_SOCK", env)
        with self.assertRaises(ValueError):
            replace(remote, url="ssh://git@host.example/path with spaces")


@unittest.skipUnless(all(shutil.which(t) for t in ("git", "ssh-keygen", "false")), "Git and OpenSSH required")
class SignedRepos(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        git, ssh, fail = (Path(shutil.which(t)).absolute() for t in ("git", "ssh-keygen", "false"))
        self.tools = m.GitTools(git, ssh, fail, timeout=15)
        self.allowed = self.root / "allowed_signers"
        self.keys = {}
        self.fingerprints = {}
        self.pubkeys = {}
        for name in ("owner", "wsl", "mac", "unknown", "hub"):
            self.keys[name] = self.root / name
            status, _ = cli._run([str(ssh), "-q", "-t", "ed25519", "-N", "", "-f", str(self.keys[name])],
                                 cwd=self.root, timeout=10)
            self.assertEqual(status, 0)
            pub = self.keys[name].with_suffix(".pub")
            status, output = cli._run([str(ssh), "-lf", str(pub)], cwd=self.root, timeout=10)
            self.assertEqual(status, 0)
            self.fingerprints[name] = output.decode("ascii").split()[1]
            self.pubkeys[name] = b" ".join(pub.read_bytes().split()[:2])
        principals = {"owner": "principal.owner", "wsl": PRODUCER.principal, "mac": SIBLING.principal, "hub": HUB.principal}
        self.allowed.write_bytes(b"".join(principal.encode() + b" " + self.pubkeys[key] + b"\n" for key, principal in principals.items()))
        self.remote, self.first, self.second = self.make_repo(PRODUCER, "home", ("wsl", "mac"))
        self.signing = m.SigningKey(PRODUCER.principal, self.keys["wsl"], "wsl@example.test")
        self.sibling = m.SigningKey(SIBLING.principal, self.keys["mac"], "mac@example.test")
        self.hub_signing = m.SigningKey(HUB.principal, self.keys["hub"], "hub@example.test")

    def make_repo(self, origin, prefix, data_signers):
        remote = self.root / f"{prefix}.git"
        dirs = (remote, self.root / f"{prefix}-a.git", self.root / f"{prefix}-b.git")
        for directory in dirs:
            m.init_store(directory, tools=self.tools)
        git = cli.Git(remote, self.tools, self.allowed)
        genesis = self.raw_commit(git, {"README.md": b"mailbox", ".github/workflows/mailbox.yml": m.workflow_asset()}, signer="owner")
        def signer(key, principal, instance, role="data"):
            return m.Signer(self.fingerprints[key], principal, instance, origin.repo_id, role)
        authorities = [signer("owner", "principal.owner", "owner", "owner")]
        for key in data_signers:
            p = SIBLING if key == "mac" else origin
            authorities.append(signer(key, p.principal, p.instance))
        return (git, *(m.Binding(origin.repo_id, origin.operation_id, directory, remote, genesis, self.tools,
                                 self.allowed, tuple(authorities), TUPLES, LIMITS, m.PassBudget(100, 128, 2 * LIMITS["max_commit_bytes"]))
                       for directory in dirs[1:]))

    def raw_commit(self, git, changes, *, parent=None, signer="wsl", merge=None, message="fixture"):
        with TemporaryDirectory(dir=self.root) as tmp:
            env = {"GIT_INDEX_FILE": str(Path(tmp) / "index"), "GIT_AUTHOR_NAME": "Misleading Author",
                   "GIT_COMMITTER_NAME": "Misleading Committer", "GIT_COMMITTER_EMAIL": "wrong@example.test",
                   "GIT_AUTHOR_EMAIL": "wrong@example.test"}
            if parent:
                git.require("read-tree", parent, extra_env=env)
            metadata = bytearray()
            for path, contents in changes.items():
                if contents is None:
                    mode, oid = "0", "0" * 40
                else:
                    mode, raw = contents if isinstance(contents, tuple) else ("100644", contents)
                    oid = (parent if mode == "160000" else git.require("hash-object", "-w", "--stdin", data=raw).decode().strip())
                metadata.extend(f"{mode} {oid}\t{path}\0".encode())
            git.require("update-index", "-z", "--index-info", data=metadata, extra_env=env)
            tree = git.require("write-tree", extra_env=env).decode().strip()
            args = ("commit-tree", tree, "-m", message) + (("-p", parent) if parent else ()) + (("-p", merge) if merge else ())
            extra = ()
            if signer is not None:
                args += ("-S",)
                extra = (f"user.signingKey={self.keys[signer]}",)
            oid = git.require(*args, extra_env=env, extra_config=extra).decode().strip()
        git.require("update-ref", "refs/heads/main", oid)
        return oid

    def fetch(self, binding=None, *, checkpoint=None, **kwargs):
        return m.fetch_verified(binding or self.first, checkpoint=checkpoint, **kwargs)

    def prepare(self, files=None, *, binding=None, signing=None, base=None, **kwargs):
        return m.prepare_commit(binding or self.first, base or self.fetch(binding), files or {CANDIDATE: GOLDEN[0]},
                                signing=signing or self.signing, **({"codecs": codecs, "scanner": clean, "now": NOW} | kwargs))

    def publish(self, prepared, *, binding=None, checkpoint=None, **kwargs):
        return m.publish(binding or self.first, prepared, checkpoint=checkpoint, clock=lambda: NOW, **kwargs)

    def shared(self):
        genesis = self.first.genesis
        home = replace(self.first, repo_id="shared.productforge.wsl", ref="refs/heads/mailbox/productforge/wsl",
                       signers=tuple(replace(s, repo="shared.productforge.wsl") for s in self.first.signers if s.instance != "mac"))
        hub = replace(self.second, repo_id="shared.lemnosisland", ref="refs/heads/hub", operation_id=HUB.operation_id,
                      signers=(replace(self.first.signers[0], repo="shared.lemnosisland"),
                               m.Signer(self.fingerprints["hub"], HUB.principal, HUB.instance, "shared.lemnosisland")))
        for ref in (home.ref, hub.ref, "refs/heads/mailbox/productforge/mac"):
            self.remote.require("update-ref", ref, genesis)
        return home, hub


class GitHistory(SignedRepos):
    def test_shared_signed_streams_and_exact_result_slots(self):
        home, hub = self.shared()
        initial = self.fetch(home)
        self.assertEqual(initial.checkpoint.ref, home.ref)
        self.assertEqual(self.fetch(hub).tip, initial.tip)
        self.assertNotIn("ref", m.Origin.__dataclass_fields__)
        for invalid in ("main", "refs/heads/feature", "refs/heads/mailbox/productforge/mac", "refs/heads/hub",
                        "refs/heads/mailbox/lemnosisland/wsl", "refs/heads/mailbox/productforge/wsl.lock"):
            with self.subTest(ref=invalid), self.assertRaises(ValueError):
                replace(home, ref=invalid)
        with self.assertRaises(m.MailboxError):
            self.fetch(home, checkpoint=replace(initial.checkpoint, ref="refs/heads/main"))
        with self.assertRaisesRegex(m.MailboxError, "predates the shared layout"):
            self.prepare(binding=home, base=initial, files={CANDIDATE: candidate(origin=home.origin(home.signers[1]))[1]},
                         codecs=lambda *_: None)
        intent = self.prepare(binding=home, base=initial, files={CANDIDATE: SHARED[0]}, codecs=shared_codecs)
        sent = self.publish(intent, binding=home, checkpoint=initial.checkpoint)
        self.assertEqual(sent.observation.status, "published")
        self.assertEqual(self.fetch(hub).tip, home.genesis)
        source, = sent.observation.verified.additions
        slot = "receipts/productforge/wsl/b21c4ba752d9a252edd13c51814b161aac045e46065f48b2014d1da32e723f50.json"
        self.assertEqual(m.result_path("productforge", "wsl", CANDIDATE, source=home), slot)
        self.assertEqual(m.result_path("productforge", "wsl", CANDIDATE), RECEIPT)
        self.assertEqual(m.candidate_path_digest(CANDIDATE, source=home), "sha256:" + slot.split("/")[-1][:-5])
        wrong_id = replace(home, repo_id="other.logical.id", signers=tuple(replace(s, repo="other.logical.id") for s in home.signers))
        self.assertNotEqual(m.result_path("productforge", "wsl", CANDIDATE, source=wrong_id), slot)
        initial_hub = self.fetch(hub)
        result = self.prepare(binding=hub, base=initial_hub, signing=self.hub_signing,
                              files={slot: SHARED[1], RELEASE: SHARED[3]}, codecs=shared_codecs)
        arrived = self.publish(result, binding=hub, checkpoint=initial_hub.checkpoint)
        args = dict(codecs=shared_codecs, scanner=clean, **CODEC_ARGS)
        matched, = m.read_results(arrived.observation.verified.additions, (source,), source=home, **args)
        self.assertEqual(matched.frame.raw, SHARED[1])
        alt = replace(home, repo_id="shared-alt.productforge.wsl",
                      signers=tuple(replace(s, repo="shared-alt.productforge.wsl") for s in home.signers))
        body = json.loads(SHARED[0])
        for_path(body["envelope"], alt.repo_id, CANDIDATE)
        other = m.Addition(CANDIDATE, replace(source.entry, origin=alt.origin(alt.signers[1])), canonical(body))
        refused = m.result_path("productforge", "wsl", CANDIDATE, source=alt)
        refusal, = m.read_results((replace(matched.publication, path=refused, raw=SHARED[2]),), (other,), source=alt, **args)
        self.assertEqual(refusal.frame.payload["code"], "EXPIRED")
        with self.assertRaisesRegex(m.MailboxError, "pinned producer stream"):
            m.read_results(arrived.observation.verified.additions, (source,), source=wrong_id, **args)
        self.assertEqual(m.read_results(arrived.observation.verified.additions, (source,), **args), ())
        self.assertEqual(m.read_results((replace(matched.publication, path=RECEIPT),), (source,), source=home, **args), ())

    def test_shared_refusal_of_an_undecodable_source_permits_remediation(self):
        home, hub = self.shared()
        body = json.loads(SHARED[0])
        del body["envelope"]["schema_version"]
        broken = canonical(body)
        # The writer API cannot encode this frame, so commit it as a faulty signed sender would.
        self.remote.require("update-ref", home.ref, self.raw_commit(self.remote, {CANDIDATE: broken}, parent=home.genesis))
        sent = self.fetch(home)
        source, = sent.additions
        args = dict(codecs=shared_codecs, scanner=clean, **CODEC_ARGS)
        with self.assertRaises(m.MailboxError) as refused:
            m.decode_frame(broken, origin=source.entry.origin, path=CANDIDATE, codecs=shared_codecs, **CODEC_ARGS)
        self.assertEqual(refused.exception.code, "UNSUPPORTED_CONTRACT")

        slot = m.result_path("productforge", "wsl", CANDIDATE, source=home)
        def signed(submission, *, rejected=True):
            frame = json.loads(SHARED[1])
            frame["payload"]["submission_digest"] = d(submission)
            if rejected:
                frame["payload"].update(disposition="rejected", code="UNSUPPORTED_CONTRACT")
                del frame["payload"]["receipt"]
            return wrap(frame["envelope"], frame["payload"])

        base = self.fetch(hub)
        arrived = self.publish(self.prepare(binding=hub, base=base, signing=self.hub_signing, codecs=shared_codecs,
                                            files={slot: signed(broken)}), binding=hub, checkpoint=base.checkpoint)
        refusal, = arrived.observation.verified.additions
        matched, = m.read_results((refusal,), (source,), source=home, **args)
        self.assertEqual(matched.frame.payload["code"], "UNSUPPORTED_CONTRACT")
        with self.assertRaisesRegex(m.MailboxError, "does not correlate"):
            m.read_results((replace(refusal, raw=signed(SHARED[0])),), (source,), source=home, **args)
        with self.assertRaises(m.MailboxError) as admitted:
            m.read_results((replace(refusal, raw=signed(broken, rejected=False)),), (source,), source=home, **args)
        self.assertEqual(admitted.exception.code, "UNSUPPORTED_CONTRACT")

        again = json.loads(SHARED[0])
        path = CANDIDATE.replace("/r1.json", "/r2.json")
        self.assertEqual(m.candidate_slot(path)[4], 2)
        for_path(again["envelope"], home.repo_id, path)
        again["envelope"].update(revision=2, issued_at="2026-06-01T11:00:00Z")
        author = m.Remediation(lambda *_: False, refusal, owner_approved=True)
        revised = self.prepare({path: canonical(again)}, binding=home, base=sent, codecs=shared_codecs, remediations={path: author})
        observed = self.publish(revised, binding=home, checkpoint=sent.checkpoint).observation
        self.assertEqual(observed.status, "published")
        second = m.read_addition(home, observed.verified.checkpoint, path)
        m.verify_remediation(home, observed.verified.checkpoint, second, remediation=author, codecs=shared_codecs, scanner=clean)

    def test_shared_does_not_trust_sibling_tip_or_post_root_owner(self):
        home, hub = self.shared()
        genesis = self.fetch(home).checkpoint
        bad = self.raw_commit(self.remote, {"README.md": b"owner maintenance"}, parent=home.genesis, signer="owner")
        # Legacy main may advance. Neither shared stream observes main as evidence.
        self.assertEqual(self.fetch(home, checkpoint=genesis).tip, home.genesis)
        self.assertEqual(self.fetch(self.first).tip, bad)
        self.remote.require("update-ref", home.ref, bad)
        with self.assertRaisesRegex(m.HistoryError, "root-only"):
            self.fetch(home, checkpoint=genesis)
        fixed = replace(home, quarantined_commits=frozenset({bad}))
        self.assertEqual(self.fetch(fixed, checkpoint=genesis).checkpoint.skipped, {bad})
        self.remote.require("update-ref", "-d", home.ref)
        self.assertEqual(self.fetch(hub).tip, hub.genesis)
        with self.assertRaises(m.ToolError):
            self.fetch(home, checkpoint=genesis)

    def test_two_independent_instances_signed_blobs_and_result_replay(self):
        genesis = self.fetch()
        prepared = self.prepare(base=genesis)
        self.assertEqual(m.observe_publication(self.first, prepared, checkpoint=genesis.checkpoint).status, "absent")
        first = self.publish(prepared, checkpoint=genesis.checkpoint)
        self.assertEqual((first.observation.status, first.observation.mode, first.attempts), ("published", "exact_commit", 1))
        found = self.fetch(self.second).additions[0]
        self.assertEqual(found.raw, GOLDEN[0])
        self.assertEqual(found.entry.origin, PRODUCER)
        checkpoint, additions = m.verify_commit(self.second, prepared.commit, checkpoint=genesis.checkpoint)
        self.assertEqual(checkpoint, first.observation.verified.checkpoint)
        self.assertEqual(additions, (found,))
        self.assertEqual(self.publish(prepared, checkpoint=checkpoint).attempts, 0)
        self.assertEqual(m.read_addition(self.second, checkpoint, CANDIDATE), found)
        matched = replace(prepared, commit="a" * 40)
        self.assertEqual(m.observe_publication(self.first, matched, checkpoint=checkpoint).mode, "matching_paths")
        _, hub, reader = self.make_repo(HUB, "hub", ("hub",))
        publication = self.prepare({RECEIPT: GOLDEN[1], RELEASE: GOLDEN[2]}, binding=hub, signing=self.hub_signing)
        self.assertEqual(self.publish(publication, binding=hub).observation.status, "published")
        additions = self.fetch(reader).additions
        release = next(a for a in additions if a.path == RELEASE)
        self.assertEqual(m.read_hub(release, codecs=codecs, scanner=clean, **CODEC_ARGS).raw, GOLDEN[2])
        records = m.read_results(additions * 2, (found,), codecs=codecs, scanner=clean, **CODEC_ARGS)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].frame.raw, GOLDEN[1])
        self.assertEqual(m.inspect_submission(found, **CODEC_ARGS).raw, GOLDEN[0])
        def retired_candidate_codec(profile, kind, version, record):
            self.assertNotEqual(kind, "ExperienceCandidate")
            codecs(profile, kind, version, record)
        replay = m.read_results(additions, (found,), codecs=retired_candidate_codec, scanner=clean, **CODEC_ARGS)
        self.assertEqual(replay, records)

    def test_signer_signature_and_path_guards(self):
        scenarios = (("unknown", {CANDIDATE: GOLDEN[0]}, "fixture"),
                     (None, {CANDIDATE: GOLDEN[0]}, "-----BEGIN SSH SIGNATURE-----"),
                     ("mac", {CANDIDATE: GOLDEN[0]}, "fixture"),
                     ("owner", {CANDIDATE: GOLDEN[0]}, "fixture"),
                     ("wsl", {"README.md": b"edit"}, "fixture"),
                     ("wsl", {CANDIDATE: ("100755", GOLDEN[0])}, "fixture"),
                     ("wsl", {CANDIDATE: ("120000", b"untrusted.txt")}, "fixture"),
                     ("wsl", {CANDIDATE: ("160000", b"")}, "fixture"),
                     ("wsl", {CANDIDATE.replace("r1", "r01"): GOLDEN[0]}, "fixture"))
        for signer, changes, message in scenarios:
            with self.subTest(signer=signer, changes=list(changes), message=message):
                commit = self.raw_commit(self.remote, changes, signer=signer, parent=self.first.genesis, message=message)
                with self.assertRaises(m.HistoryError) as error:
                    self.fetch()
                self.assertEqual(error.exception.commit, commit)
                self.assertEqual(error.exception.checkpoint.commit, self.first.genesis)
        commit = self.raw_commit(self.remote, {CANDIDATE: GOLDEN[0]}, parent=self.first.genesis)
        # Git's allowed_signers still accepts the key but %GS no longer matches the registry.
        original = self.allowed.read_bytes()
        self.allowed.write_bytes(original.replace(PRODUCER.principal.encode(), b"principal.alias"))
        with self.assertRaisesRegex(m.HistoryError, "principal and fingerprint"):
            self.fetch()
        self.allowed.write_bytes(original)
        cutoff = replace(self.second.signers[1], last_trusted_commit=commit)
        binding = replace(self.second, signers=(self.second.signers[0], cutoff, self.second.signers[2]))
        self.assertEqual(self.fetch(binding).tip, commit)
        path, raw = candidate(evt="event.2")
        self.raw_commit(self.remote, {path: raw}, parent=commit)
        with self.assertRaisesRegex(m.HistoryError, "principal and fingerprint"):
            self.fetch(binding)

    def test_quarantine_skips_authentication_failure_but_descendants_are_verified(self):
        unpinned = CANDIDATE.replace("/wsl/", "/unpinned/")
        path, raw = candidate(evt="event.after-quarantine")
        real = cli.Git.call
        for signature in ("unsigned", "gpg", "unknown"):
            with self.subTest(signature=signature):
                git = self.remote
                commit = self.raw_commit(git, {CANDIDATE: GOLDEN[0], unpinned: GOLDEN[0]}, parent=self.first.genesis,
                                         signer="unknown" if signature == "unknown" else None)
                if signature == "gpg":
                    header, sep, message = git.require("cat-file", "commit", commit).partition(b"\n\n")
                    gpg = b"\ngpgsig -----BEGIN PGP SIGNATURE-----\n invalid test signature\n -----END PGP SIGNATURE-----"
                    commit = git.require("hash-object", "-t", "commit", "-w", "--stdin",
                                         data=header + gpg + sep + message).decode().strip()
                    git.require("update-ref", "refs/heads/main", commit)

                def guard(git, *args, **kwargs):
                    if signature != "unknown" and args[:2] == ("verify-commit", commit):
                        self.fail("unexpected attempt to verify a non-SSH signature")
                    return real(git, *args, **kwargs)

                with patch.object(cli.Git, "call", guard):
                    reason = "not trusted" if signature == "unknown" else "SSH signature block"
                    with self.assertRaisesRegex(m.HistoryError, reason) as blocked:
                        self.fetch()
                    self.assertEqual(blocked.exception.commit, commit)
                    base = blocked.exception.checkpoint
                    self.assertEqual(base.commit, self.first.genesis)
                    child = self.raw_commit(git, {path: raw}, parent=commit)
                    binding = replace(self.first, quarantined_commits=frozenset({commit}))
                    verified = self.fetch(binding, checkpoint=base)
                self.assertTrue(verified.complete)
                self.assertEqual(verified.checkpoint.commit, child)
                self.assertEqual(verified.checkpoint.skipped, frozenset({commit}))
                self.assertEqual(tuple(a.path for a in verified.additions), (path,))
                slot = verified.checkpoint.occupied[CANDIDATE]
                self.assertTrue(slot.quarantined)
                self.assertEqual((slot.commit, slot.origin), (commit, PRODUCER))
                self.assertNotIn(unpinned, verified.checkpoint.occupied)
                self.assertIsNone(m.read_addition(binding, verified.checkpoint, CANDIDATE))

                descendant = self.raw_commit(git, dict([candidate(evt="event.unlisted")]), parent=child, signer=None)
                with self.assertRaisesRegex(m.HistoryError, "SSH signature block") as blocked:
                    self.fetch(binding, checkpoint=base)
                self.assertEqual(blocked.exception.commit, descendant)
                self.assertEqual(blocked.exception.checkpoint, verified.checkpoint)
                self.assertEqual(blocked.exception.additions, verified.additions)

    def test_unsigned_hub_quarantine_uses_hub_data_pin(self):
        git, _, reader = self.make_repo(HUB, "hub-quarantine", ("hub",))
        commit = self.raw_commit(git, {RECEIPT: GOLDEN[1], RELEASE: GOLDEN[2]}, parent=reader.genesis, signer=None)
        binding = replace(reader, quarantined_commits=frozenset({commit}))
        verified = self.fetch(binding)
        self.assertTrue(verified.complete)
        self.assertFalse(verified.additions)
        for path in (RECEIPT, RELEASE):
            slot = verified.checkpoint.occupied[path]
            self.assertTrue(slot.quarantined)
            self.assertEqual(slot.origin, HUB)
            self.assertIsNone(m.read_addition(binding, verified.checkpoint, path))

    def test_maintenance_quarantine_preserves_original_slots_and_rewind_fails(self):
        wsl = self.raw_commit(self.remote, {CANDIDATE: GOLDEN[0]}, parent=self.first.genesis)
        maintenance = self.raw_commit(self.remote, {"README.md": None, ".github/workflows/mailbox.yml": b"new"},
                                      parent=wsl, signer="owner")
        spot, raw = candidate(evt="event.quarantine")
        bad = self.raw_commit(self.remote, {CANDIDATE: None, spot: raw, "oops": b"not data"}, parent=maintenance)
        with self.assertRaises(m.HistoryError) as error:
            self.fetch()
        self.assertEqual(error.exception.checkpoint.commit, maintenance)
        self.assertEqual(error.exception.additions[0].raw, GOLDEN[0])
        sibling_path, sibling_raw = candidate(origin=SIBLING)
        last = self.raw_commit(self.remote, {sibling_path: sibling_raw}, parent=bad, signer="mac")
        binding = replace(self.first, quarantined_commits=frozenset({bad}))
        verified = self.fetch(binding, checkpoint=error.exception.checkpoint)
        self.assertEqual(verified.tip, last)
        self.assertEqual(tuple(a.path for a in verified.additions), (sibling_path,))
        self.assertIsNone(m.read_addition(binding, verified.checkpoint, spot))
        self.assertEqual(m.read_addition(binding, verified.checkpoint, CANDIDATE).raw, GOLDEN[0])
        readd = self.raw_commit(self.remote, {CANDIDATE: GOLDEN[0]}, parent=last)
        with self.assertRaisesRegex(m.HistoryError, "append-only"):
            self.fetch(binding, checkpoint=verified.checkpoint)
        self.raw_commit(self.remote, {spot: None}, parent=readd)
        # Rewind to an earlier verified OID cannot be justified by any quarantine.
        self.remote.require("update-ref", "refs/heads/main", wsl)
        with self.assertRaisesRegex(m.HistoryError, "rewound or diverged"):
            self.fetch(binding, checkpoint=verified.checkpoint)

    def test_merge_is_not_a_quarantine_bypass(self):
        first = self.raw_commit(self.remote, {CANDIDATE: GOLDEN[0]}, parent=self.first.genesis)
        path, raw = candidate(origin=SIBLING)
        sibling = self.raw_commit(self.remote, {path: raw}, parent=self.first.genesis, signer="mac")
        merge = self.raw_commit(self.remote, {path: raw}, parent=first, merge=sibling, signer=None)
        with self.assertRaisesRegex(m.HistoryError, "single-parent"):
            self.fetch(replace(self.first, quarantined_commits=frozenset({merge})))

    def test_second_fetch_does_not_redownload_existing_history(self):
        git = self.first.git()
        real = cli.Git.call

        def keep_packs(git, *args, **kwargs):
            if args[0] == "fetch":
                # Force even tiny fetches to keep packs, so repeated objects can be counted.
                kwargs["extra_config"] = ("fetch.unpackLimit=1",)
            return real(git, *args, **kwargs)

        def packed_objects():
            stats = dict(line.split(": ") for line in git.require("count-objects", "-v").decode().splitlines())
            return int(stats["in-pack"])

        self.raw_commit(self.remote, {CANDIDATE: GOLDEN[0]}, parent=self.first.genesis)
        with patch.object(cli.Git, "call", keep_packs):
            first = self.fetch()
            before = packed_objects()
            self.assertGreater(before, 3)
            last = self.raw_commit(self.remote, {"README.md": b"incremental"}, parent=first.tip, signer="owner")
            second = self.fetch(checkpoint=first.checkpoint)
        self.assertTrue(second.complete)
        self.assertEqual(second.tip, last)
        self.assertEqual(packed_objects() - before, 3)  # New commit, root tree and README blob only.

    def test_overlimit_halts_but_pass_budget_defers_whole_commits(self):
        path, raw = candidate(evt="event.2")
        commit = self.raw_commit(self.remote, {CANDIDATE: GOLDEN[0], path: raw}, parent=self.first.genesis)
        for limits in (LIMITS | {"max_commit_items": 1}, LIMITS | {"max_commit_bytes": 5000}, LIMITS | {"max_frame_bytes": 2500}):
            with self.assertRaisesRegex(m.HistoryError, "limit|size"):
                self.fetch(replace(self.first, limits=limits))
        for budget in (m.PassBudget(1, 128, 99999), m.PassBudget(100, 1, 99999), m.PassBudget(100, 100, 4999)):
            deferred = self.fetch(budget=budget)
            self.assertFalse(deferred.complete)
            self.assertEqual(deferred.checkpoint.commit, self.first.genesis)
            completed = self.fetch(checkpoint=deferred.checkpoint)
            self.assertEqual(completed.checkpoint.commit, commit)
            self.assertEqual(len(completed.additions), 2)
        latest = self.raw_commit(self.remote, {"README.md": b"update"}, parent=commit, signer="owner")
        genesis = self.fetch(budget=m.PassBudget(1, 100, 99999))
        prefix = self.fetch(checkpoint=genesis.checkpoint, budget=m.PassBudget(1, 100, 99999))
        self.assertEqual((prefix.checkpoint.commit, prefix.tip), (commit, latest))
        self.assertTrue(self.fetch(checkpoint=prefix.checkpoint).complete)

    def test_unknown_push_reconciles_without_duplication_and_conflict_is_not_absence(self):
        prepared = self.prepare()
        real = cli.Git.call
        def timeout_after_send(git, *args, **kwargs):
            value = real(git, *args, **kwargs)
            if args[0] == "push":
                raise m.ToolError("simulated unknown outcome")
            return value
        real_observe = m.observe_publication
        with patch.object(cli.Git, "call", timeout_after_send), patch.object(m, "observe_publication", side_effect=[
                real_observe(self.first, prepared, checkpoint=None), m.Observation("unobserved")]):
            first = self.publish(prepared)
            self.assertEqual((first.observation.status, first.attempts), ("unobserved", 1))
        reconciled = self.publish(prepared)
        self.assertEqual((reconciled.observation.status, reconciled.attempts), ("published", 0))
        conflict = replace(prepared, files=((CANDIDATE, GOLDEN[0] + b"\n"),))
        self.assertEqual(self.publish(conflict).observation.status, "conflict")
        unavailable = replace(self.first, remote=self.root / "missing.git")
        self.assertEqual(self.publish(prepared, binding=unavailable).observation.status, "unobserved")

    def test_single_bounded_reparent_persists_identical_intent_before_second_push(self):
        prepared = self.prepare()
        path, raw = candidate(origin=SIBLING)
        other = self.prepare({path: raw}, binding=self.second, signing=self.sibling)
        self.assertEqual(self.publish(other, binding=self.second).observation.status, "published")
        invoked = []
        real = cli.Git.call
        def watch(git, *args, **kwargs):
            if args[0] == "push":
                invoked.append(("push", args[-1].split(":")[0]))
            return real(git, *args, **kwargs)
        def persist(replacement):
            invoked.append(("persist", replacement.commit))
        reparent = m.Reparent(self.signing, codecs, clean, persist)
        with patch.object(cli.Git, "call", watch):
            published = self.publish(prepared, reparent=reparent)
        self.assertEqual(published.attempts, 2)
        self.assertEqual(published.prepared.base, other.commit)
        self.assertEqual(published.prepared.files, prepared.files)
        self.assertEqual(published.observation.status, "published")
        self.assertEqual(invoked, [("push", prepared.commit), ("persist", published.prepared.commit), ("push", published.prepared.commit)])

    def test_fail_closed_scans_and_store_config(self):
        with self.assertRaises(m.ScanFinding):
            self.prepare(scanner=lambda _: False)
        self.assertFalse(self.fetch().additions)
        prepared = self.prepare()
        with self.assertRaises(m.MailboxError) as error:
            m.publish(self.first, prepared, checkpoint=None, clock=lambda: NOW + timedelta(days=40))
        self.assertEqual(error.exception.code, "EXPIRED")
        self.assertFalse(self.fetch().additions)
        config = self.first.directory / "config"
        config.write_bytes(cli.BARE_CONFIG + b"[include]\npath = anything\n")
        with self.assertRaisesRegex(m.ToolError, "isolated bare object store"):
            self.fetch()

    def test_signed_refusal_remediation_and_receipt_mismatch(self):
        first = self.prepare()
        self.publish(first)
        source = self.fetch().additions[0]
        _, hub, reader = self.make_repo(HUB, "hub", ("hub",))
        refusal = result(rejection="EXPIRED")
        signed = self.prepare(dict([refusal]), binding=hub, signing=self.hub_signing)
        self.publish(signed, binding=hub)
        signed_refusal = self.fetch(reader).additions[0]
        forged_source = replace(source, raw=source.raw.replace(b"2026-06-01T10", b"2026-06-01T11"))
        with self.assertRaisesRegex(m.MailboxError, "does not correlate"):
            m.read_results((signed_refusal,), (forged_source,), codecs=codecs, scanner=clean, **CODEC_ARGS)
        mismatched = result(receipt_changes={"source_revision": "r999"})
        # A correctly signed but mismatched receipt is not evidence of admission.
        hub_bad_git, _, hub_bad_reader = self.make_repo(HUB, "hubbad", ("hub",))
        self.raw_commit(hub_bad_git, dict([mismatched]), parent=hub_bad_reader.genesis, signer="hub")
        with self.assertRaisesRegex(m.MailboxError, "receipt does not match"):
            m.read_results(self.fetch(hub_bad_reader).additions, (source,), codecs=codecs, scanner=clean, **CODEC_ARGS)
        path, raw = candidate(revision=2, issued_at="2026-06-01T11:00:00Z")
        author = m.Remediation(lambda *_: False, signed_refusal, owner_approved=True)
        for remediation in (None, replace(author, owner_approved=False), replace(author, admitted=lambda *_: True),
                            replace(author, admitted=lambda *_: None), replace(author, prior_result=None)):
            with self.subTest(remediation=remediation), self.assertRaises(m.MailboxError):
                self.prepare({path: raw}, remediations={path: remediation})
        changed = json.loads(GOLDEN[0])
        changed["payload"]["observation_summary"] = "Changed original bytes."
        _, modified = candidate(revision=2, source=canonical(changed))
        with self.assertRaisesRegex(m.MailboxError, "original candidate bytes"):
            self.prepare({path: modified}, remediations={path: author})
        revised = self.prepare({path: raw}, remediations={path: author})
        self.assertEqual(self.publish(revised).observation.status, "published")
        reread = self.fetch(self.second)
        second = next(a for a in reread.additions if a.path == path)
        m.verify_remediation(self.second, reread.checkpoint, second, remediation=replace(author, owner_approved=False),
                             codecs=codecs, scanner=clean)
        self.assertEqual(json.loads(second.raw)["payload"], json.loads(source.raw)["payload"])

    def test_quarantine_remediation_without_signed_result(self):
        quarantined = self.raw_commit(self.remote, {CANDIDATE: GOLDEN[0], "bad.txt": b"invalid"},
                                      parent=self.first.genesis, signer=None)
        binding = replace(self.first, quarantined_commits=frozenset({quarantined}))
        path, old_time = candidate(revision=2)
        approval = m.Remediation(lambda *_: False, owner_approved=True)
        with self.assertRaisesRegex(m.MailboxError, "new issue time"):
            self.prepare({path: old_time}, binding=binding, remediations={path: approval})
        _, raw = candidate(revision=2, issued_at="2026-06-01T11:00:00Z")
        revised = self.prepare({path: raw}, binding=binding, remediations={path: approval})
        observed = self.publish(revised, binding=binding).observation
        self.assertEqual(observed.status, "published")
        cp = observed.verified.checkpoint
        self.assertIsNone(m.read_addition(binding, cp, CANDIDATE))
        m.verify_remediation(binding, cp, m.read_addition(binding, cp, path), remediation=approval, codecs=codecs, scanner=clean)
