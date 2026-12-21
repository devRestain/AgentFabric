"""Portable ports of PR #84 sender delivery tests; effects use disposable Git only."""
import json
import shutil
import sys
import unittest
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import Mock, patch

from operationkit import _experience_journal as jn
from operationkit import _mailbox_cli as cli
from operationkit import experience as e
from operationkit import mailbox as m
from operationkit.canonical import canonical, sha256
from operationkit.core import load_adopted_core
from operationkit.versions import SchemaRegistryBuilder, UnsupportedContract
from test_mailbox import (
    HUB, NOW, SHARED, SIBLING, SignedRepos, candidate, d, for_path, wrap,
)

CORE = Path(__file__).resolve().parents[2] / "Core"
SAMPLE = json.loads(SHARED[0])["payload"]
FENCE = NOW - timedelta(days=1)


def fixture_core(root):
    adoption = root / "core-adoption.json"
    adoption.write_bytes(canonical({"format": 2, "kernel": "^1.0", "profiles": {
        "interop": {"range": "^1.3", "roles": ["git-mailbox.sender"]},
        "experience": {"range": "^1.2", "roles": ["producer"]},
    }}))
    return load_adopted_core(CORE, adoption)


def validate(_schema, _record):
    return None


def ref(key="event.1", *, at=NOW, digest="a"):
    return e.EventRef(key, "sha256:" + digest * 64, at, "retained locator " + key)


def account(event="event.1", text="HTTP_AUTHORIZATION=Bearer secret-fixture"):
    return e.Account(event, SAMPLE["source_record"], "sha256:" + "d" * 64, NOW, "failure", "failed",
                     "not_evaluated", "internal", tuple(SAMPLE["semantic_term_ids"]), "Verified account", "Observed failure.",
                     (e.Evidence("settlement", "Exact designated fields:", ((('stderr_tail', text), ('exit_code', None),
                                                                             ('stdout_tail', "")),)),))


class Helpers(unittest.TestCase):
    def test_mask_goldens_and_complete_authorization_suffix(self):
        roots = ((Path("/home/local"), "<HOME>"), (Path("/home/local/tree"), "<WORKTREE>"))
        examples = (
            ('export Token=sample; next', 'export Token=<SECRET>; next'),
            ('{"API_KEY":"x y"}', '{"API_KEY":"<SECRET>"}'),
            ('Authorization: Bearer sample', 'Authorization: <SECRET>'),
            ('HTTP_AUTHORIZATION=Bearer x', 'HTTP_AUTHORIZATION=<SECRET>'),
            ('my-Authorization=Basic x, DB_PASSWORD=sample', 'my-Authorization=<SECRET>, DB_PASSWORD=<SECRET>'),
            ('my_token=sample PRIVATE_KEY=sample', 'my_token=<SECRET> PRIVATE_KEY=<SECRET>'),
            ("NPM_TOKEN='a\\\' b'", "NPM_TOKEN='<SECRET>'"),
            ('DB_PASSWORD=""', 'DB_PASSWORD="<SECRET>"'),
            ('echo "password=sample"', 'echo "password=<SECRET>"'),
            ("env 'DB_PASSWORD=sample' run", "env 'DB_PASSWORD=<SECRET>' run"),
            ('-H "Authorization: Bearer sample" url', '-H "Authorization: <SECRET>" url'),
            ('["--client_secret=sample"]', '["--client_secret=<SECRET>"]'),
            ('''echo "password='sample with spaces'"''', '''echo "password='<SECRET>'"'''),
            ('file:///home/local/a -I/home/local/include -L/home/local/tree/lib /home/local/tree.',
             'file://<HOME>/a -I<HOME>/include -L<WORKTREE>/lib <WORKTREE>.'),
            ('/home/local/tree/a /home/local/treehouse /home/localized /other/home/local p@domain.test',
             '<WORKTREE>/a <HOME>/treehouse /home/localized /other/home/local <EMAIL>'),
        )
        for raw, expected in examples:
            with self.subTest(raw=raw):
                self.assertEqual(e.mask_text(raw, roots=roots), expected)
        for raw in ('password="unterminated', 'secret=', 'token="x"continued', 'pwd=x\\\ncontinued',
                    'token=x \\\ncontinued', "client_secret=ab'c", 'Authorization:',
                    'password == "x"', 'password => "x"', '{\\"token\\": \\"x\\"}', '"password=x',
                    '"password=x"continued', '''"password='x'"continued''', '"password=x\\\ncontinued"'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                e.mask_text(raw)

    def test_long_unbroken_text_is_not_masked(self):
        text = 'a' * 65536
        self.assertEqual(e.mask_text(text), text)

    def test_shared_golden_is_copied_from_core(self):
        golden = Path(__file__).parent / "fixtures/mailbox_shared_golden.jsonl"
        self.assertEqual(golden.read_bytes(), (CORE / "tools/fixtures/git-mailbox-1.3.jsonl").read_bytes())

    def test_codec_selects_only_explicit_current_and_historical(self):
        core = fixture_core(Path(self.enterContext(TemporaryDirectory())))
        current = Mock(return_value=None)
        history = Mock(return_value=None)
        registry = SchemaRegistryBuilder()
        adopted = core.profile_version("interop")
        registry.register("interop", "1.3.0", "InterOpsEnvelope", {"old": True}, history)
        registry.register("interop", "1.3.1", "InterOpsEnvelope", {"not-pinned": True}, history)
        pins = (("interop", "InterOpsEnvelope", adopted), ("interop", "InterOpsEnvelope", "1.3.0"))
        codecs = e.build_codec(core, exact=pins, validator=current, historical=registry)
        for v in (adopted, "1.3.0"):
            codecs("interop", "InterOpsEnvelope", v, {})
        current.assert_called_once_with(core.schema("InterOpsEnvelope"), {})
        history.assert_called_once_with({"old": True}, {})
        for v in (None, "1.3", "1.3.1", "1.2.2"):
            with self.assertRaises(UnsupportedContract):
                codecs("interop", "InterOpsEnvelope", v, {})
        with self.assertRaises(UnsupportedContract):
            e.build_codec(core, exact=pins, validator=current)

    def test_deadline_split_preserves_capture_and_notice_budgets(self):
        # A generous caller deadline still uses the 30 s binding default.
        self.assertEqual(e._deadlines({}, 100.0, 160.0), (125.0, 6.0, 130.0))
        # A short caller deadline shrinks both reserves without moving the final deadline.
        self.assertEqual(e._deadlines({}, 100.0, 103.0), (102.0, 1.0, 103.0))
        self.assertEqual(e._deadlines({}, 100.0, 99.0), (99.0, 0.0, 99.0))

    def test_tool_deadline_and_interrupt_reap_child(self):
        with TemporaryDirectory() as root:
            cwd = Path(root)
            with cli.bounded(monotonic() - 1), patch.object(cli.subprocess, "Popen") as popen:
                with self.assertRaises(m.ToolError):
                    cli._run([sys.executable], cwd=cwd, timeout=10)
                popen.assert_not_called()
            start = monotonic()
            with cli.bounded(start + 0.15), self.assertRaisesRegex(m.ToolError, "timed out"):
                cli._run([sys.executable, "-c", "import time;time.sleep(30)"], cwd=cwd, timeout=10)
            self.assertLess(monotonic() - start, 2)
            popen = cli.subprocess.Popen
            created = []

            def start_child(*args, **kwargs):
                child = popen(*args, **kwargs)
                created.append(child)
                return child

            with patch.object(cli.subprocess, "Popen", side_effect=start_child), \
                    patch.object(cli.selectors.DefaultSelector, "select", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    cli._run([sys.executable, "-c", "import time;time.sleep(30)"], cwd=cwd, timeout=10)
            self.assertEqual(created[0].returncode, -9)


class Gating(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.state = self.root / "experience"
        self.binding = self.state / "binding.json"
        self.now = NOW
        self.settings = e.Settings("productforge", self.state, self.root / "policy.json", Mock(side_effect=AssertionError),
                                   Mock(side_effect=AssertionError), lambda: self.now)
        self.adapter = Mock(spec=e.Adapter)
        self.notice = Mock(return_value=True)
        self.sender = e.Sender(self.settings, self.adapter, self.notice)

    def write(self, **changes):
        self.state.mkdir(mode=0o700, exist_ok=True)
        self.binding.write_bytes(canonical({"enabled": True, "format": 2, "eligible_from": jn._time(FENCE)} | changes))
        self.binding.chmod(0o600)

    def test_absent_disabled_bad_header_no_side_effects_but_bad_header_notifies(self):
        self.assertEqual(self.sender.record(None).state, e.CaptureState.DISABLED)
        self.assertEqual(self.sender.flush(deadline=monotonic() + 30).state, e.State.DISABLED)
        self.assertEqual(self.sender.status().state, e.State.DISABLED)
        self.assertFalse(self.state.exists())
        self.write(enabled=False)
        self.assertEqual(self.sender.record(None).state, e.CaptureState.DISABLED)
        self.assertEqual(list(self.state.iterdir()), [self.binding])
        self.notice.assert_not_called()
        for changes in ({"format": 1}, {"eligible_from": "2026-05-01"}):
            self.write(**changes)
            self.assertEqual(self.sender.record(None).state, e.CaptureState.CONFIG_ERROR)
        self.write()
        self.binding.chmod(0o644)
        self.assertEqual(self.sender.record(None).state, e.CaptureState.CONFIG_ERROR)
        self.assertEqual(list(self.state.iterdir()), [self.binding])
        self.assertEqual(self.adapter.mock_calls, [])
        self.settings.load_core.assert_not_called()
        self.assertEqual(self.notice.call_count, 3)

    def test_capture_then_configuration_failure_and_daily_notice_key(self):
        self.write()
        self.adapter.capture.return_value = ref()
        for i in range(3):
            outcome = self.sender.record(None)
            self.assertEqual(outcome.state, e.CaptureState.CAPTURED)
            self.assertEqual(outcome.delivery.state, e.State.CONFIG_ERROR)
            if i == 1:
                self.now += timedelta(days=1)
        with jn.open_db(self.state, deadline=monotonic() + 1, write=False) as j:
            self.assertEqual(j.count("inbox"), 1)
        alerts = [call.args[0] for call in self.notice.call_args_list]
        self.assertEqual(alerts[0].incident_id, alerts[1].incident_id)
        self.assertNotEqual(alerts[0].incident_id, alerts[2].incident_id)
        self.assertTrue(alerts[0].incident_id.startswith("experience.config.invalid_binding."))
        self.adapter.extract.assert_not_called()
        self.assertFalse((self.state / "stores").exists())
        self.assertEqual(self.sender.status().state, e.State.NO_SNAPSHOT)

    def test_fence_and_failed_capture_still_service_valid_header(self):
        self.write()
        self.adapter.capture.return_value = ref(at=FENCE - timedelta(microseconds=1))
        skipped = self.sender.record(None)
        self.assertEqual((skipped.state, skipped.reason), (e.CaptureState.SKIPPED, "before_fence"))
        self.adapter.capture.side_effect = RuntimeError("private path")
        failed = self.sender.record(None)
        self.assertEqual(failed.state, e.CaptureState.DEFERRED)
        self.assertEqual(failed.delivery.state, e.State.CONFIG_ERROR)
        self.assertIn("experience.capture.capture_unavailable.", self.notice.call_args_list[-2].args[0].incident_id)
        self.assertFalse((self.state / jn._DB).exists())


class Delivery(SignedRepos):
    def setUp(self):
        super().setUp()
        self.home, self.hub = self.shared()
        self.state = self.root / "experience"
        self.state.mkdir(mode=0o700)
        self.policy = self.root / "policy.json"
        self.policy.write_bytes(b"{}")
        self.binding = self.state / "binding.json"
        self.now = NOW
        self.core = fixture_core(self.root)
        self.settings = e.Settings("productforge", self.state, self.policy, lambda: self.core, validate, lambda: self.now)
        self.adapter = Mock(spec=e.Adapter)
        self.adapter.load_policy.return_value = e.Policy("2.0.0", "redaction.v2", {})
        self.adapter.capture.side_effect = lambda value, **_: value
        self.adapter.extract.side_effect = lambda r, **_: account(r.key)
        self.adapter.check.return_value = None
        self.notice = Mock(return_value=True)
        self.sender = e.Sender(self.settings, self.adapter, self.notice)
        self.scanner = Mock(return_value=True)
        self.settings_data = self.make_binding()
        self.write_binding()
        self.assemble = e._assemble

        def local(*args):
            s = self.assemble(*args)
            return replace(s, home=replace(s.home, remote=self.remote.directory), hub=replace(s.hub, remote=self.remote.directory),
                           scanner=self.scanner)

        self.enterContext(patch.object(e, "_assemble", side_effect=local))

    def make_binding(self):
        def stream(binding):
            return {"repo_id": binding.repo_id, "ref": binding.ref, "allowed_signers": str(binding.allowed_signers),
                    "signers": [{"fingerprint": s.fingerprint, "instance": s.instance, "principal": s.principal, "role": s.role}
                                for s in binding.signers], "quarantined_commits": []}

        def principal(pin, kind, recipients):
            return {"principal_id": pin.principal, "operation_id": pin.operation_id, "active": True,
                    "principal_kind": kind, "allowed_submission_recipients": recipients, "allowed_request_kinds": []}

        hub_trust = self.root / "hub-signers"
        hub_trust.write_bytes(self.allowed.read_bytes())
        home, hub = stream(self.home), stream(replace(self.hub, allowed_signers=hub_trust))
        # The parser sees only SSH pins. The test swaps in a disposable local bare remote after validation.
        return {"format": 2, "enabled": True, "eligible_from": jn._time(FENCE), "policy_digest": sha256(b"{}"),
                "instance_id": "wsl", "repository": {"repo_id": "test-private-mailbox", "url": "ssh://git@host.example/repo.git",
                                                     "genesis": self.home.genesis, "known_hosts": str(self.root / "hosts"),
                                                     "identity": str(self.root / "machine-auth")},
                "home": home, "hub": hub, "signing": {"principal": self.signing.principal, "key": str(self.signing.key),
                                                    "committer_email": self.signing.committer_email},
                "codecs": [[p, k, self.core.profile_version(p)] for p, k in e._CODECS],
                "tools": {"git": str(self.tools.git), "ssh": str(self.tools.ssh_keygen), "ssh_keygen": str(self.tools.ssh_keygen),
                          "fail_program": str(self.tools.fail_program), "launcher": str(self.tools.fail_program),
                          "gitleaks": str(self.tools.fail_program), "git_timeout": 10, "scan_timeout": 5},
                "principals": [principal(self.home.origin(self.home.signers[1]), "ordinary_operation", [HUB.operation_id]),
                               principal(HUB, "foundation_operation", [])],
                "grants": [{"sender_operation_id": "productforge", "recipient_operation_id": HUB.operation_id,
                            "action": "submit", "purpose": "experience_submission"},
                           {"sender_operation_id": HUB.operation_id, "recipient_operation_id": "productforge",
                            "action": "export", "purpose": "experience_delivery_result"}]}

    def write_binding(self):
        self.binding.write_bytes(canonical(self.settings_data))
        self.binding.chmod(0o600)

    def flush(self):
        return self.sender.flush(deadline=monotonic() + 30)

    def journal(self):
        return jn.open_db(self.state, deadline=monotonic() + 1, write=False)

    def verify_hub_result(self, source, *, rejection=None):
        body = json.loads(SHARED[2 if rejection else 1])
        p, env = body["payload"], body["envelope"]
        p.update(self.core.pins("experience"))
        env.update(self.core.pins("interop"), contract_version=self.core.profile_version("interop"),
                   payload_schema_version=p["schema_version"])
        record = json.loads(source.raw)["payload"]
        token = m.path_token(self.home.repo_id, source.path)
        p.update(result_id="result." + token, submission_digest=d(source.raw),
                 candidate_path_digest=m.candidate_path_digest(source.path, source=self.home))
        if rejection:
            p["code"] = rejection
        else:
            p["receipt"].update(self.core.pins("experience"), receipt_id="receipt." + token, candidate_id=record["candidate_id"],
                                idempotency_key=record["idempotency_key"], payload_digest=d(canonical(record)))
        slot = m.result_path("productforge", "wsl", source.path, source=self.home)
        env["payload_reference_id"] = p["result_id"]
        for_path(env, self.hub.repo_id, slot)
        raw = wrap(env, p)
        exact = [(p, k, self.core.profile_version(p)) for p, k in e._CODECS]
        codecs = e.build_codec(self.core, exact=exact, validator=validate)
        intent = self.prepare({slot: raw}, binding=self.hub, signing=self.hub_signing, codecs=codecs)
        self.assertEqual(self.publish(intent, binding=self.hub).observation.status, "published")
        return slot, raw

    def test_two_sender_bindings_share_transport_but_not_signing_keys(self):
        first = self.assemble(self.settings, self.adapter, self.settings_data)
        other = json.loads(self.binding.read_bytes())
        other["instance_id"] = SIBLING.instance
        other["home"].update(repo_id="shared.productforge.mac", ref="refs/heads/mailbox/productforge/mac",
                             allowed_signers=str(self.root / "mac-signers"))
        other["home"]["signers"][1].update(fingerprint=self.fingerprints["mac"],
                                           principal=SIBLING.principal, instance=SIBLING.instance)
        other["signing"].update(principal=self.sibling.principal, key=str(self.sibling.key),
                                committer_email=self.sibling.committer_email)
        other["principals"][0]["principal_id"] = SIBLING.principal
        other_settings = replace(self.settings, state_dir=self.root / "experience-mac")
        second = self.assemble(other_settings, self.adapter, other)

        self.assertEqual(first.home.remote, second.home.remote)
        self.assertNotEqual(first.home.ref, second.home.ref)
        self.assertNotEqual(first.home.signers[1].fingerprint, second.home.signers[1].fingerprint)
        self.assertEqual((first.signing, second.signing), (self.signing, self.sibling))
        for path in (other["repository"]["identity"], other["home"]["allowed_signers"],
                     str(other_settings.state_dir / "scratch" / "key")):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "unsafe trust/identity path"):
                self.assemble(other_settings, self.adapter, other | {"signing": other["signing"] | {"key": path}})

    def test_record_persists_before_push_and_status_is_snapshot(self):
        original = m._push

        def check(binding, prepared):
            with self.journal() as j:
                intent = j.active(binding)
                self.assertEqual(intent.prepared, prepared)
                self.assertEqual(intent.lineage[0][0].ref, self.home.ref)
                self.assertEqual(j.count("inbox"), 0)
                self.assertEqual(j.meta("observation"), "unobserved")
            self.assertLessEqual(cli._deadline.get(), monotonic() + 28)
            return original(binding, prepared)

        self.adapter.extract.side_effect = lambda r, **_: account(r.key, 'echo "password=sample" && HTTP_AUTHORIZATION=Bearer sample')
        with patch.object(m, "_push", side_effect=check):
            result = self.sender.record(ref())
        self.assertEqual(result.state, e.CaptureState.CAPTURED)
        self.assertEqual(result.delivery.home_observation, "published", result)
        self.assertEqual(result.delivery.awaiting_result, 1)
        addition, = self.fetch(self.home).additions
        payload = json.loads(addition.raw)["payload"]
        self.assertEqual({k: payload[k] for k in self.core.pins("experience")}, self.core.pins("experience"))
        evidence, = payload["content"]["evidence"]
        masked = 'echo "password=<SECRET>" && HTTP_AUTHORIZATION=<SECRET>'
        self.assertEqual(json.loads(evidence["text"].splitlines()[-1]),
                         [{"exit_code": None, "stderr_tail": masked, "stdout_tail": ""}])
        self.assertTrue(any(masked.encode() in c.args[0] for c in self.scanner.call_args_list))
        slot, raw = self.verify_hub_result(addition)
        before = self.sender.status()
        self.assertEqual(before, result.delivery)
        admitted = self.flush()
        self.assertEqual(dict(admitted.reasons).get("admitted"), 1)
        self.assertEqual((admitted.awaiting_result, admitted.unresolved), (0, 0))
        with self.journal() as j:
            _, row = next(j.rows("proof", "admitted"))
            self.assertEqual((row["result"]["path"], jn._bytes(row["result"]["bytes"])), (slot, raw))
        self.assertEqual(dict(self.sender.record(ref()).delivery.reasons).get("admitted"), 1)

    def test_capture_can_commit_during_hub_correlation(self):
        for key in ("event.1", "event.2"):
            self.assertEqual(self.sender.record(ref(key)).delivery.home_observation, "published")
        first, _ = self.fetch(self.home).additions
        self.verify_hub_result(first)
        read_results = m.read_results
        captures = []

        def correlate(*args, **kwargs):
            captures.append(self.sender.record(ref("event.during-correlation")))
            return read_results(*args, **kwargs)

        with patch.object(m, "read_results", side_effect=correlate):
            self.assertEqual(dict(self.flush().reasons).get("admitted"), 1)
        captured, = captures
        self.assertEqual((captured.state, captured.delivery.state), (e.CaptureState.CAPTURED, e.State.BUSY))
        with self.journal() as j:
            _, pins = next(j.rows("inbox"))
            self.assertEqual(pins["key"], "event.during-correlation")

    def test_result_integrity_notice_resets_only_after_completed_clean_correlation(self):
        def publish_result(key):
            self.assertEqual(self.sender.record(ref(key)).delivery.home_observation, "published")
            source, = (a for a in self.fetch(self.home).additions if json.loads(a.raw)["payload"]["source_event_id"] == key)
            self.verify_hub_result(source)

        publish_result("event.1")
        failure = m.MailboxError("synthetic invalid correlation", code="FORBIDDEN")
        with patch.object(m, "read_results", side_effect=failure):
            for _ in range(2):
                self.assertEqual(dict(self.flush().reasons).get("FORBIDDEN"), 1)
        self.notice.assert_called_once()
        first = self.notice.call_args.args[0]
        with patch.object(m, "read_results", side_effect=m.ToolError("temporarily unavailable")):
            self.assertIn("result_unavailable", dict(self.flush().reasons))
        with self.journal() as j:
            self.assertEqual(j.get("incident", "result_integrity")["id"], first.incident_id)
        self.assertEqual(dict(self.flush().reasons).get("admitted"), 1)
        with self.journal() as j:
            self.assertIsNone(j.get("incident", "result_integrity"))
        publish_result("event.2")
        with patch.object(m, "read_results", side_effect=failure):
            self.assertEqual(dict(self.flush().reasons).get("FORBIDDEN"), 1)
        self.assertEqual(self.notice.call_count, 2)
        self.assertNotEqual(self.notice.call_args.args[0].incident_id, first.incident_id)

    def test_second_mismatched_result_notifies_while_first_stays_bad(self):
        def publish_result(key):
            self.assertEqual(self.sender.record(ref(key)).delivery.home_observation, "published")
            source, = (a for a in self.fetch(self.home).additions if json.loads(a.raw)["payload"]["source_event_id"] == key)
            self.verify_hub_result(source)

        failure = m.MailboxError("synthetic invalid correlation", code="FORBIDDEN")
        publish_result("event.1")
        with patch.object(m, "read_results", side_effect=failure):
            self.flush()
        self.notice.assert_called_once()
        first = self.notice.call_args.args[0]
        publish_result("event.2")
        with patch.object(m, "read_results", side_effect=failure):
            self.flush()
            self.flush()
        self.assertEqual(self.notice.call_count, 2)
        self.assertNotEqual(self.notice.call_args.args[0].incident_id, first.incident_id)

    def test_lost_ack_indexes_hub_before_home_and_no_duplicate(self):
        real_fetch = m.fetch_verified
        real_push = m._push
        pushes = []

        def push(binding, prepared):
            pushes.append(prepared.commit)
            real_push(binding, prepared)
            return False  # Git's reply was lost.

        def fetch(binding, **kw):
            if binding.ref == self.home.ref and pushes:
                raise m.ToolError("unobserved home")
            return real_fetch(binding, **kw)

        with patch.object(m, "_push", side_effect=push), patch.object(m, "fetch_verified", side_effect=fetch):
            lost = self.sender.record(ref())
        self.assertEqual((lost.delivery.state, lost.delivery.home_observation), (e.State.DEFERRED, "unobserved"))
        source, = self.fetch(self.home).additions
        self.verify_hub_result(source, rejection="EXPIRED")
        with patch.object(m, "fetch_verified", side_effect=fetch):
            early = self.flush()
        self.assertNotIn("rejected(EXPIRED)", dict(early.reasons))
        self.assertEqual(early.hub_checkpoint, self.fetch(self.hub).tip)
        self.now += timedelta(days=90)
        with patch.object(m, "_push", side_effect=AssertionError("must not republish consumed OID")) as unexpected:
            settled = self.flush()
            unexpected.assert_not_called()
        self.assertEqual(dict(settled.reasons).get("rejected(EXPIRED)"), 1)
        self.assertEqual(len(pushes), 1)
        self.assertEqual(self.fetch(self.home).tip, pushes[0])

    def test_frozen_codec_survives_upgrade_only_with_explicit_history(self):
        real = m.fetch_verified

        def unavailable(binding, **kw):
            if binding.ref == self.home.ref:
                raise m.ToolError("home not yet available")
            return real(binding, **kw)

        with patch.object(m, "fetch_verified", side_effect=unavailable):
            queued = self.sender.record(ref())
        self.assertEqual(queued.delivery.ready, 1)

        # Stub only the hypothetical next InterOp codec; history uses the real frozen schema.
        adopted = self.core.profile_version("interop")
        prefix, patch_version = adopted.rsplit(".", 1)
        upgraded = f"{prefix}.{int(patch_version) + 1}"
        new_core = Mock(wraps=self.core)
        new_core.profile_version.side_effect = lambda p: upgraded if p == "interop" else self.core.profile_version(p)

        def schema(kind):
            value = self.core.schema(kind)
            if kind == "InterOpsEnvelope":
                value["$id"] = value["$id"].removesuffix(adopted) + upgraded
            return value

        new_core.schema.side_effect = schema
        registry = SchemaRegistryBuilder.from_adopted_core(self.core, ("InterOpsEnvelope",), validate)
        self.sender = e.Sender(replace(self.settings, load_core=lambda: new_core, historical_codecs=lambda: registry), self.adapter)
        self.settings_data["codecs"].append(["interop", "InterOpsEnvelope", upgraded])
        self.write_binding()
        report = self.flush()
        self.assertEqual(report.home_observation, "published", report)
        addition, = self.fetch(self.home).additions
        self.assertEqual(json.loads(addition.raw)["envelope"]["schema_version"], adopted)

    def test_no_push_settlement_leaves_room_for_one_ready_batch(self):
        real = m.fetch_verified
        push = m._push
        wrote = False

        def lost(binding, **kw):
            if binding.ref == self.home.ref and wrote:
                raise m.ToolError("lost acknowledgement")
            return real(binding, **kw)

        def publish(binding, prepared):
            nonlocal wrote
            wrote = True
            return push(binding, prepared)

        with patch.object(m, "fetch_verified", side_effect=lost), patch.object(m, "_push", side_effect=publish):
            self.assertEqual(self.sender.record(ref()).delivery.home_observation, "unobserved")
        with patch.object(m, "_push", side_effect=push) as observed:
            result = self.sender.record(ref("event.next"))
        observed.assert_called_once()
        self.assertEqual(result.delivery.awaiting_result, 2)
        self.assertEqual(len(self.fetch(self.home).additions), 2)

    def test_persistent_actual_failure_notice_is_retried_and_reset(self):
        real = m.fetch_verified

        def fail_home(binding, **kw):
            if binding.ref == self.home.ref:
                raise m.ToolError("synthetic transport outage")
            return real(binding, **kw)

        self.notice.return_value = False
        with patch.object(m, "fetch_verified", side_effect=fail_home):
            for _ in range(2):
                self.sender.record(e.Skip("ineligible"))
            self.notice.assert_not_called()
            self.sender.record(e.Skip("ineligible"))
            third = self.notice.call_args.args[0]
            self.assertEqual((third.code, third.consecutive_failures), ("home_unobserved", 3))
            self.notice.return_value = True
            self.sender.record(e.Skip("ineligible"))
            self.assertEqual(self.notice.call_args.args[0].incident_id, third.incident_id)
            self.sender.record(e.Skip("ineligible"))
            self.assertEqual(self.notice.call_count, 2)
        self.assertEqual(self.flush().state, e.State.OK)
        with patch.object(m, "fetch_verified", side_effect=fail_home):
            failed = self.sender.record(e.Defer("retained_read_unavailable"))
        self.assertEqual(failed.state, e.CaptureState.DEFERRED)
        self.assertIn("home_unobserved", dict(failed.delivery.reasons))
        self.assertEqual(self.notice.call_count, 3)
        self.assertTrue(self.notice.call_args.args[0].incident_id.startswith("experience.capture."))

    def test_unexpected_adapter_check_failure_notifies_without_blocking_results(self):
        self.assertEqual(self.sender.record(ref()).delivery.home_observation, "published")
        source, = self.fetch(self.home).additions
        self.verify_hub_result(source)
        self.adapter.check.side_effect = RuntimeError("private diagnostic")
        first = self.sender.record(ref("event.pending"))
        self.assertEqual(first.state, e.CaptureState.CAPTURED)
        self.assertIn("account_unavailable", dict(first.delivery.reasons))
        self.assertEqual(dict(first.delivery.reasons).get("admitted"), 1)
        self.flush()
        self.notice.assert_not_called()
        self.flush()
        self.notice.assert_called_once()
        alert = self.notice.call_args.args[0]
        self.assertEqual((alert.code, alert.consecutive_failures), ("account_unavailable", 3))
        with self.journal() as j:
            self.assertEqual(next(j.rows("inbox"))[1]["deferrals"], 0)
        self.adapter.check.side_effect = None
        self.assertEqual(self.flush().home_observation, "published")
        with self.journal() as j:
            self.assertIsNone(j.get("incident", "account"))
            self.assertEqual(j.count("inbox"), 0)

    def test_definite_nff_reparents_exact_bytes_after_durable_update(self):
        real = m._push
        pushed = []

        def push(binding, prepared):
            with self.journal() as j:
                durable = j.active(binding)
                self.assertEqual(durable.prepared, prepared)
                self.assertEqual(len(durable.lineage), len(pushed) + 1)
            if not pushed:
                other = dict([candidate(origin=self.home.origin(self.home.signers[1]), evt="event.concurrent")])
                competitor = self.raw_commit(self.remote, other, parent=self.home.genesis)
                self.remote.require("update-ref", self.home.ref, competitor)
            pushed.append(prepared)
            return real(binding, prepared)

        with patch.object(m, "_push", side_effect=push):
            result = self.sender.record(ref())
        self.assertEqual(result.delivery.home_observation, "published", result)
        first, second = pushed
        self.assertNotEqual(first.commit, second.commit)
        self.assertNotEqual(first.base, second.base)
        self.assertEqual(first.files, second.files)
        with self.journal() as j:
            self.assertEqual(j.intent(first.commit, self.home).prepared, second)
            self.assertIsNone(j.active(self.home))

    def test_capture_lock_race_and_changed_digest_fail_closed(self):
        with jn.writer_lock(self.state):
            initial = self.sender.record(ref())
            self.assertEqual((initial.state, initial.delivery.state), (e.CaptureState.CAPTURED, e.State.BUSY))
            self.adapter.extract.assert_not_called()

        def disputed(r, **_):
            duplicate = self.sender.record(replace(r, source_digest=d(b"changed")))
            self.assertEqual((duplicate.state, duplicate.reason, duplicate.delivery.state),
                             (e.CaptureState.DEFERRED, "capture_conflict", e.State.BUSY))
            return account(r.key)

        self.adapter.extract.side_effect = disputed
        with patch.object(m, "_push", side_effect=AssertionError("changed locator cannot publish")) as push:
            report = self.flush()
            push.assert_not_called()
        self.assertEqual((report.state, report.ready), (e.State.HELD, 0))
        with self.journal() as j:
            self.assertEqual(j.count("inbox"), 0)
            self.assertEqual(j.get("event", sha256(b"event.1"))["identity"]["source_digest"], ref().source_digest)

    def test_only_three_actual_locator_deferrals_hold(self):
        self.adapter.extract.side_effect = OSError("global failure")
        result = self.sender.record(ref())
        self.assertEqual(result.state, e.CaptureState.CAPTURED)
        with self.journal() as j:
            self.assertEqual(next(j.rows("inbox"))[1]["deferrals"], 0)
        self.adapter.extract.side_effect = None
        self.adapter.extract.return_value = e.Defer("incomplete_proof")
        for i in range(1, 4):
            report = self.flush()
            if i < 3:
                self.assertEqual(report.state, e.State.DEFERRED)
                with self.journal() as j:
                    self.assertEqual(next(j.rows("inbox"))[1]["deferrals"], i)
        self.assertEqual((report.state, report.held), (e.State.HELD, 1))
        with self.journal() as j:
            self.assertEqual(j.count("inbox"), 0)
        self.assertEqual(self.notice.call_args.args[0].code, "proof_deferrals_exhausted")

    def test_each_confirmed_disclosure_hold_notifies_again_for_a_new_event(self):
        self.adapter.extract.side_effect = lambda r, **_: account(r.key, '"password=unterminated')
        self.notice.return_value = False
        first = self.sender.record(ref())
        self.assertEqual((first.delivery.state, first.delivery.held), (e.State.HELD, 1))
        alert = self.notice.call_args.args[0]
        self.assertEqual(alert.code, "mask_hold")
        self.notice.return_value = True
        self.flush()
        self.assertEqual(self.notice.call_args.args[0], alert)
        second = self.sender.record(ref("event.next"))
        self.assertEqual((second.delivery.state, second.delivery.held), (e.State.HELD, 2))
        next_alert = self.notice.call_args.args[0]
        self.assertEqual((next_alert.code, next_alert.consecutive_failures), ("mask_hold", 1))
        self.assertNotEqual(next_alert.incident_id, alert.incident_id)
        self.flush()
        self.assertEqual(self.notice.call_count, 3)
        self.assertEqual(self.fetch(self.home).tip, self.home.genesis)

    def test_scanner_findings_and_oversize_are_whole_event_holds(self):
        self.scanner.return_value = False
        found = self.sender.record(ref())
        self.assertEqual(dict(found.delivery.reasons).get("SECRET_DETECTED"), 1)
        self.scanner.return_value = True
        self.adapter.extract.side_effect = lambda r, **_: account(r.key, "x" * 65536)
        large = self.sender.record(ref("event.large"))
        self.assertEqual(dict(large.delivery.reasons).get("account_too_large"), 1)
        self.assertEqual(self.fetch(self.home).tip, self.home.genesis)

    def test_history_alert_recheck_without_active_and_indexed_result(self):
        result = self.sender.record(ref())
        self.assertEqual(result.delivery.home_observation, "published", result)
        source, = self.fetch(self.home).additions
        bad = self.raw_commit(self.remote, {"README.md": b"unauthorized maintenance"}, parent=source.entry.commit, signer="owner")
        self.remote.require("update-ref", self.home.ref, bad)
        self.verify_hub_result(source)
        blocked = self.flush()
        self.assertIn("home_history", dict(blocked.reasons))
        self.assertNotIn("admitted", dict(blocked.reasons))
        self.assertEqual(self.notice.call_args.args[0].code, "home_history")
        self.settings_data["home"]["quarantined_commits"] = [bad]
        self.write_binding()
        another = dict([candidate(origin=self.home.origin(self.home.signers[1]), evt="event.continued")])
        descendant = self.raw_commit(self.remote, another, parent=bad)
        self.remote.require("update-ref", self.home.ref, descendant)
        with patch.object(e, "_BUDGET", m.PassBudget(1, 256, 17 * 1024 * 1024)):
            prefix = self.flush()
        self.assertEqual(prefix.home_checkpoint, bad)
        self.assertIn("home_history", dict(prefix.reasons))
        self.assertNotIn("admitted", dict(prefix.reasons))
        recovered = self.flush()
        self.assertEqual(dict(recovered.reasons).get("admitted"), 1)
        self.assertNotIn("home_history", dict(recovered.reasons))

    def test_interrupted_init_and_proven_stale_locks_only(self):
        directory = self.state / "stores/home.git"
        real = m.init_store

        def interrupted(path, *, tools):
            if path == directory:
                path.mkdir(mode=0o700)
                (path / "config.lock").touch()
                raise m.ToolError("interrupted Git init")
            real(path, tools=tools)

        with patch.object(m, "init_store", side_effect=interrupted):
            self.flush()
        self.assertTrue((directory / "config.lock").is_file())
        self.assertEqual(self.flush().state, e.State.OK)
        staging = self.state / "stores/home.git/refs/mailbox/incoming"
        staging.mkdir(parents=True, exist_ok=True)
        lock = staging / ("a" * 32 + ".lock")
        lock.touch()
        (staging / ("b" * 32)).write_text(self.home.genesis + "\n")
        self.assertEqual(self.flush().state, e.State.OK)
        self.assertEqual(list(staging.glob("*")), [])
        shutil.rmtree(directory)
        self.assertEqual(dict(self.flush().reasons).get("home_missing_store"), 1)
        self.assertFalse(directory.exists())
