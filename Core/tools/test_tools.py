"""Consumer-visible behavior of the Core tools, run against temporary repositories.

Run from the repository root:
  python3 -B -m unittest discover -s Core/tools -v
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from release import canonical, digest, load_catalog
from schema import generate, version_parts
from validator import validate

CORE = Path(__file__).resolve().parents[1]
DIGEST = "sha256:" + "a" * 64
RESOURCE = dict(availability="unknown", classification="internal", logical_id="demo.artifact",
                owner_operation_id="demo", resource_kind="artifact")
ENVELOPE = dict(action="read", classification="internal", contract_version="1.0.0",
                core_digest=DIGEST, core_version="1.6.0", hop_count=0.0, idempotency_key="msg-1",
                issued_at="2024-02-29T10:11:12.123+09:30", message_id="msg",
                message_kind="information_request", payload_digest=DIGEST, payload_reference_id="query",
                payload_size_bytes=42, payload_type="information.query", purpose="status",
                recipient_operation_id="target", request_id="req", resource_id="snapshot",
                resource_kind="operation", resource_owner_operation_id="target", revision=1,
                schema_version="1.0.0", scope="status", semantic_digest=DIGEST, semantic_term_ids=[],
                semantic_version="1.1.0", sender_operation_id="demo", sender_principal_id="demo.agent",
                ttl_seconds=60)
EXPERIENCE_OBSERVATION = dict(
    category="failure", classification="internal", evaluation_state="fail", evidence_references=[],
    occurred_at="2024-02-29T10:11:12Z", outcome_state="failed", owner_operation_id="demo",
    semantic_term_ids=["agentfabric.core.experience_candidate"],
    source_record=dict(content_digest=DIGEST, owner_operation_id="demo", record_id="record",
                       record_kind="graph_checkpoint", source_revision="rev"))
CANDIDATE = EXPERIENCE_OBSERVATION | dict(
    candidate_fingerprint=DIGEST, candidate_id="candidate", core_digest=DIGEST, core_version="1.6.0",
    extractor_version="1.0.0", idempotency_key="exp-1", observation_summary="Observed failure",
    redaction_policy_version="policy", semantic_digest=DIGEST, semantic_version="1.1.0",
    source_event_id="event", source_revision="rev")
EXPERIENCE_ENVELOPE = ENVELOPE | dict(
    action="submit", hop_count=0, idempotency_key=CANDIDATE["idempotency_key"],
    message_kind="standard_submission", payload_digest=digest(CANDIDATE),
    payload_reference_id=CANDIDATE["candidate_id"], payload_size_bytes=len(canonical(CANDIDATE)),
    payload_type="experience.candidate", purpose="experience_submission", resource_kind="exchange",
    resource_id="exchange.target.experience", scope="experience", semantic_term_ids=CANDIDATE["semantic_term_ids"])


# The fixture's Core pin is synthetic; each JSONL line is the exact blob without its delimiter.
MAILBOX_GOLDENS = (
    ("ExperienceCandidate", "mailbox.productforge",
     "instances/wsl/candidates/2026/06/candidate.95f20005d964c595ce6286c32d87a7e0/r1.json"),
    ("ExperienceMailboxResult", "mailbox.lemnosisland",
     "receipts/productforge/wsl/6efb11a011e593b695cd7006b39466ed3b42da9ec1101057dbef1a0b09ba6f48.json"),
    ("CapabilityRelease", "mailbox.lemnosisland", "releases/productforge/build-check/1.0.0/release/build-check.json"),
)


SHARED_SOURCE = "shared.productforge.wsl"
# An independently pinned stream (a different repository or epoch) with the same candidate path.
OTHER_SHARED_SOURCE = "shared-alt.productforge.wsl"
SHARED_HUB = "shared.lemnosisland"
SHARED_MAILBOX_GOLDENS = (
    ("ExperienceCandidate", SHARED_SOURCE, MAILBOX_GOLDENS[0][2]),
    ("ExperienceMailboxResult", SHARED_HUB,
     "receipts/productforge/wsl/b21c4ba752d9a252edd13c51814b161aac045e46065f48b2014d1da32e723f50.json"),
    ("ExperienceMailboxResult", SHARED_HUB,
     "receipts/productforge/wsl/b4ff8c017931a6468baadfd5c04ccd19a2609ffbe08a1782526c7ded80442fa2.json"),
    ("CapabilityRelease", SHARED_HUB, MAILBOX_GOLDENS[2][2]),
)


def golden_blobs(version="1.2"):
    return (CORE / f"tools/fixtures/git-mailbox-{version}.jsonl").read_bytes().splitlines()


def sha256_bytes(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def stream_path_digest(repo, path):
    return sha256_bytes(repo.encode("utf-8") + b"\n" + path.encode("utf-8"))


def path_suffix(repo, path):
    return stream_path_digest(repo, path)[7:39]


def mailbox_tuples(binding, envelope, producer):
    return [route for route in binding["tuples"] if all(
        (envelope["sender_operation_id"] == (producer if value == "producer" else value))
        if field == "sender" else envelope[field] == value for field, value in route.items()
    )]


class ToolsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        shutil.copytree(CORE, self.root / "Core", ignore=shutil.ignore_patterns("__pycache__"))
        # Regenerate and freeze the copy independently of the checkout's release.
        self.assert_passes(self.tool("release.py", "generate"))
        (self.root / "Core/release/manifest.json").unlink()
        self.assert_passes(self.tool("release.py", "freeze"))

    def tool(self, name: str, *arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(self.root / "Core/tools" / name), *arguments],
            cwd=self.root,
            env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", GIT_CEILING_DIRECTORIES=str(self.root.parent)),
            capture_output=True, text=True, timeout=60)

    def assert_passes(self, result: subprocess.CompletedProcess):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def assert_fails(self, result: subprocess.CompletedProcess, message: str):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(message, result.stderr)

    def files(self) -> dict[str, bytes]:
        return {path.relative_to(self.root).as_posix(): path.read_bytes()
                for path in self.root.rglob("*") if path.is_file()}

    def test_validate_accepts_valid_files_and_reports_each_failure(self):
        (self.root / "valid.json").write_text(json.dumps(RESOURCE), "utf-8")
        (self.root / "invalid.json").write_text('{"logical_id":"../demo"}', "utf-8")
        (self.root / "duplicate.json").write_text('{"nested":{"key":1,"key":2}}', "utf-8")
        self.assert_passes(self.tool("seed.py", "validate", "ResourceReference", "valid.json"))
        result = self.tool("seed.py", "validate", "ResourceReference",
                           "invalid.json", "duplicate.json", "valid.json")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "OK valid.json\n")
        self.assertIn("invalid.json: /logical_id: does not match pattern", result.stderr)
        self.assertIn("duplicate.json: duplicate object key 'key'", result.stderr)
        for type_name in ("Unknown", "../schemas/ResourceReference"):
            with self.subTest(type_name=type_name):
                result = self.tool("seed.py", "validate", type_name, "valid.json")
                self.assertEqual(result.returncode, 2)
                self.assertIn("unknown Type", result.stderr)

    def test_validate_rejects_non_finite_numbers_without_rounding_finite_values(self):
        path = self.root / "number.json"
        for token in ("NaN", "Infinity", "-Infinity", "1e400", "-1e400"):
            with self.subTest(token=token):
                path.write_text(f'{{"unconstrained":{token}}}', "utf-8")
                result = self.tool("seed.py", "validate", "ResourceReference", path.name)
                self.assertEqual(result.returncode, 1)
                self.assertIn("non-finite JSON number", result.stderr)
        path.write_text('{"hop_count":1.00000000000000000001}', "utf-8")
        result = self.tool("seed.py", "validate", "InterOpsEnvelope", path.name)
        self.assertEqual(result.returncode, 1)
        self.assertIn("/hop_count: expected type integer", result.stderr)

    def test_generator_matches_committed_outputs(self):
        catalog = json.loads((CORE / "contracts/catalog.json").read_bytes())
        outputs = generate(catalog)
        paths = {path.relative_to(CORE).as_posix() for path in (CORE / "schemas").glob("*.schema.json")}
        paths.update(("ontology/common.generated.json", "contracts/source_ownership.json"))
        self.assertEqual(set(outputs), paths)
        for name, content in outputs.items():
            with self.subTest(path=name):
                self.assertEqual(content, (CORE / name).read_bytes())

    def test_verify_prints_the_semantic_bundle_digest_records_carry(self):
        core = self.root / "Core"
        bundle = json.loads((core / "ontology/common.generated.json").read_bytes())
        bundle.pop("digest", None)
        canonical = json.dumps(bundle, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        result = self.tool("release.py")
        self.assert_passes(result)
        self.assertEqual(result.stdout.splitlines()[-1],
                         "semantic_bundle_digest sha256:" + hashlib.sha256(canonical).hexdigest())

    def test_verify_rejects_cross_profile_record_type_even_in_inline_fields(self):
        path = self.root / "Core/contracts/catalog.json"
        catalog = json.loads(path.read_bytes())
        fields = catalog["types"]["RunEvaluation"]["fields"]
        inline = dict(fields[-1], record_type="ExperienceCandidate")
        parent = dict(fields[-1], name="nested", fields=[inline])
        del parent["record_type"]
        fields.append(parent)
        path.write_text(json.dumps(catalog), "utf-8")
        self.assert_fails(self.tool("release.py"),
                          "RunEvaluation.nested[].evidence_references: record_type ExperienceCandidate belongs to profile experience")
        inline["record_type"] = "NotAType"
        path.write_text(json.dumps(catalog), "utf-8")
        self.assert_fails(self.tool("release.py"), "record_type NotAType is not a known type")

    def test_verify_reports_generated_drift_and_stale_schemas(self):
        core = self.root / "Core"
        changed = "schemas/ResourceReference.schema.json"
        stale = "schemas/Retired.schema.json"
        original = (core / changed).read_bytes()
        (core / changed).write_bytes(original + b"\n")
        (core / stale).write_bytes(original)
        diagnosis = f"generated files differ: {changed}, {stale}"
        result = self.tool("release.py")
        self.assert_fails(result, "manifest mismatch")
        self.assert_fails(result, diagnosis)

        # Catalog drift must still be detected when the manifest matches the files.
        (core / "release/manifest.json").unlink()
        self.assert_passes(self.tool("release.py", "freeze"))
        result = self.tool("release.py")
        self.assert_fails(result, diagnosis)
        self.assertNotIn("manifest mismatch", result.stderr)

    def test_generate_only_rewrites_different_outputs(self):
        core = self.root / "Core"
        before = self.files()
        changed = core / "ontology/common.generated.json"
        changed.write_bytes(changed.read_bytes() + b"\n")
        (core / "contracts/source_ownership.json").unlink()
        (core / "schemas/Retired.schema.json").write_bytes(b"{}")
        untouched = core / "schemas/ResourceReference.schema.json"
        os.utime(untouched, (1, 1))
        mtime = untouched.stat().st_mtime_ns
        result = self.tool("release.py", "generate")
        self.assert_passes(result)
        self.assertIn("rewrote 2 generated files", result.stdout)
        self.assertEqual(untouched.stat().st_mtime_ns, mtime)
        self.assertEqual(self.files(), before)
        self.assert_passes(self.tool("release.py"))

    def test_hidden_files_and_caches_do_not_change_the_release(self):
        core = self.root / "Core"
        for name in ("schemas/.DS_Store", "schemas/extra.md", "schemas/extra.json",
                     "schemas/__pycache__/Local.schema.json", "schemas/nested/Local.schema.json",
                     "docs/extra.md", "templates/extra.md", "tools/extra.py"):
            (core / name).parent.mkdir(exist_ok=True)
            (core / name).write_bytes(b"local")
        self.assert_passes(self.tool("release.py"))
        (core / "schemas/Extra.schema.json").write_text("{}\n", encoding="utf-8")
        self.assert_fails(self.tool("release.py"), "schemas/Extra.schema.json")


class ValidatorTest(unittest.TestCase):
    def schema(self, name):
        return json.loads((CORE / "schemas" / f"{name}.schema.json").read_text("utf-8"))

    def check_cases(self, name, record, *cases):
        schema = self.schema(name)
        pins = {key: DIGEST if field["x-agentfabric-pin"] == "semantic_bundle.digest" else "9.8.7"
                for key, field in schema["properties"].items()
                if key in schema["required"] and "x-agentfabric-pin" in field}
        valid = pins | record
        self.assertEqual(validate(schema, valid), [])
        for changes, prefix in cases:
            with self.subTest(name=name, changes=changes):
                invalid = valid | changes
                # None denotes a missing required field in these cases.
                errors = validate(schema, {k: v for k, v in invalid.items() if v is not None})
                self.assertTrue(any(error.startswith(prefix) for error in errors), errors)

    def test_resource_reference(self):
        self.check_cases("ResourceReference", RESOURCE,
                         ({"logical_id": None}, ": missing required property 'logical_id'"),
                         ({"extra/~": "value"}, "/extra~1~0: additional property"),
                         ({"logical_id": "demo\n"}, "/logical_id: does not match pattern"),
                         ({"resource_kind": "file"}, "/resource_kind: must be one of"),
                         ({"availability": "available_by_owner_export"},
                          ": missing required property 'source_revision'"))

    def test_interops_envelope(self):
        self.check_cases(
            "InterOpsEnvelope",
            ENVELOPE,
            ({"hop_count": True}, "/hop_count: expected type integer"),
            ({"hop_count": 2}, "/hop_count: number must be at most"),
            ({"issued_at": "2025-02-29T10:11:12Z"}, "/issued_at: expected RFC 3339"),
            ({"action": "submit"}, "/action: must be one of"),
            ({"correlation_id": "req"}, ": must not match"))

    def test_error_record(self):
        self.check_cases("ErrorRecord", dict(code="UNAVAILABLE", message="Try again later",
                                             retry_disposition="same_key_after_recheck"),
                         ({"message": "🚲" * 513}, "/message: string length must be at most"),
                         ({"code": "OTHER"}, "/code: must be one of"),
                         ({"retry_disposition": "never"}, "/retry_disposition: must equal"))

    def test_experience_candidate(self):
        self.check_cases(
            "ExperienceCandidate", CANDIDATE,
            ({"source_record": CANDIDATE["source_record"] | {"record_kind": "other"}},
             "/source_record/record_kind:"),
            ({"semantic_term_ids": CANDIDATE["semantic_term_ids"] * 2}, "/semantic_term_ids/1: duplicates item 0"),
            ({"semantic_term_ids": []}, "/semantic_term_ids: item count must be at least"),
            ({"category": "cancellation"}, ": missing required property 'source_run_id'"))

    def test_experience_delivery_markers_are_optional_and_bounded(self):
        at = CANDIDATE["occurred_at"]
        correlation = dict(candidate_id="candidate", owner_operation_id="demo",
                           recipient_operation_id="target", idempotency_key="exp-1",
                           payload_digest=EXPERIENCE_ENVELOPE["payload_digest"])
        records = {
            "InterOpsEnvelope": EXPERIENCE_ENVELOPE,
            "ExperienceCandidate": CANDIDATE,
            "ExperienceSourceEvent": EXPERIENCE_OBSERVATION | dict(event_id="event"),
            "ExperienceOutboxEntry": correlation | dict(
                outbox_id="outbox", delivery_state="pending", priority=1, attempt_count=0,
                created_at=at, next_attempt_at=at, expires_at=at, retention_until=at),
            "ExperienceDeliveryReceipt": correlation | dict(
                receipt_id="receipt", disposition="admitted", admission_level="owner_durable",
                received_at=at, source_revision="rev"),
        }
        reference = self.schema("InterOpsEnvelope")["properties"]["schema_version"]
        pin = reference | {"x-agentfabric-field": reference["x-agentfabric-field"] | {"requiredness": "optional"}}
        for name, record in records.items():
            with self.subTest(name=name):
                schema = self.schema(name)
                field = "schema_version"
                expected = pin
                if name == "InterOpsEnvelope":
                    field = "payload_schema_version"
                    expected = {k: v for k, v in pin.items() if k not in ("x-agentfabric-pin", "x-agentfabric-error")}
                self.assertEqual(schema["properties"][field], expected)
                self.assertNotIn(field, schema["required"])
                self.assertEqual(validate(schema, record), [])
                self.assertEqual(validate(schema, record | {field: "1.1.0"}), [])
                for bad, reason in (("1.1", "does not match pattern"), ("1.1.0\n", "does not match pattern"),
                                    (1, "expected type string"), ("1." + "1" * 30 + ".0", "string length must be at most")):
                    self.assertTrue(any(error.startswith(f"/{field}: {reason}")
                                        for error in validate(schema, record | {field: bad})), (field, bad))

    def test_experience_delivery_policies_are_available_in_the_catalog(self):
        catalog = load_catalog()
        policies = (
            ("interop_policy", "experience_delivery", ("payload_schema_version", "validation", "refusal", "requiredness")),
            ("experience_policy", "delivery_versioning", ("receipt", "delivering_or_unknown", "settled_or_duplicate")),
        )
        for section, policy, required_keys in policies:
            for key in required_keys:
                with self.subTest(section=section, policy=policy, key=key):
                    text = catalog[section][policy][key]
                    self.assertIsInstance(text, str)
                    self.assertTrue(text.strip())

    def test_experience_effective_request_digest_projection_is_unchanged(self):
        fields = load_catalog()["digest_policy"]["effective_request_fields"]
        self.assertNotIn("payload_schema_version", fields)
        # Golden digest computed with the frozen InterOps 1.0 projection.
        self.assertEqual(digest({name: EXPERIENCE_ENVELOPE[name] for name in fields}),
                         "sha256:be3747fd1af582461c049ab915d1ffa6eb33d151579d9ca125681e739dde3fe1")

    def test_git_mailbox_golden_frames(self):
        self.check_mailbox_golden_frames(MAILBOX_GOLDENS, golden_blobs(), "1.2.0", "1.2.0")

    def test_git_mailbox_shared_golden_frames(self):
        binding = load_catalog()["interop_policy"]["bindings"]["git-mailbox"]
        self.assertEqual(binding["history"]["ref"], "refs/heads/main")
        self.assertEqual(binding["streams"]["producer_ref"], "refs/heads/mailbox/<operation_id>/<instance_id>")
        self.assertEqual(binding["streams"]["hub_ref"], "refs/heads/hub")
        self.check_mailbox_golden_frames(SHARED_MAILBOX_GOLDENS, golden_blobs("1.3"), "1.3.0", "1.2.1")

    def check_mailbox_golden_frames(self, goldens, blobs, interop_version, experience_version):
        catalog = load_catalog()
        binding = catalog["interop_policy"]["bindings"]["git-mailbox"]
        limits = binding["limits"]
        self.assertEqual(limits, dict(max_payload_bytes=65536, max_frame_bytes=69632,
                                      max_ttl_seconds=2592000, max_future_clock_skew_seconds=300,
                                      max_commit_items=64, max_commit_bytes=4456448))
        common = binding["tuple_requirements"]
        for (record, repo, path), raw in zip(goldens, blobs, strict=True):
            with self.subTest(record=record, path=path):
                frame = json.loads(raw)
                self.assertEqual(set(frame), {"envelope", "payload"})
                self.assertEqual(raw, canonical(frame))
                envelope, payload = frame["envelope"], frame["payload"]
                envelope_schema = self.schema("InterOpsEnvelope")
                self.assertEqual(validate(envelope_schema, envelope), [])
                self.assertEqual(validate(self.schema(record), payload), [])
                self.assertEqual(envelope["contract_version"], interop_version)
                self.assertEqual(envelope["schema_version"], interop_version)
                self.assertEqual(envelope["payload_schema_version"], experience_version)
                self.assertEqual(payload["schema_version"], experience_version)
                self.assertEqual(envelope["payload_digest"], sha256_bytes(canonical(payload)))
                self.assertEqual(envelope["payload_size_bytes"], len(canonical(payload)))
                self.assertLessEqual(len(raw), limits["max_frame_bytes"])
                self.assertLessEqual(envelope["payload_size_bytes"], limits["max_payload_bytes"])
                self.assertEqual(envelope["ttl_seconds"], limits["max_ttl_seconds"])
                self.assertEqual(envelope["resource_owner_operation_id"], common["resource_owner_operation_id"])
                self.assertEqual(envelope["hop_count"], common["hop_count"])
                self.assertIn(envelope["classification"], common["classifications"])
                self.assertTrue(set(common["omit_fields"]).isdisjoint(envelope))
                self.assertEqual(len(mailbox_tuples(binding, envelope, "productforge")), 1)
                # A schema-valid scope substitution does not match any mailbox tuple.
                wrong_scope = envelope | {"scope": "unrelated"}
                self.assertEqual(validate(envelope_schema, wrong_scope), [])
                self.assertEqual(mailbox_tuples(binding, wrong_scope, "productforge"), [])
                suffix = path_suffix(repo, path)
                self.assertEqual(envelope["message_id"], "msg." + suffix)
                self.assertEqual(envelope["request_id"], "req." + suffix)
                ids = binding["id_derivation"]
                payload_type = envelope["payload_type"]
                self.assertEqual(envelope["payload_reference_id"], payload[ids["payload_reference_id"][payload_type]])
                if record == "ExperienceCandidate":
                    self.assertEqual(envelope["recipient_operation_id"], "lemnosisland")
                    self.assertEqual(envelope["semantic_term_ids"], sorted(payload["semantic_term_ids"]))
                else:
                    self.assertEqual(envelope["revision"], 1)
                    self.assertEqual(envelope["idempotency_key"], "publication." + suffix)
                    self.assertEqual(envelope["recipient_operation_id"], path.split("/")[1])
                    self.assertEqual(envelope["semantic_term_ids"], ids["semantic_term_ids"][payload_type])
                bundle = catalog["semantic_bundle"]
                self.assertEqual(envelope["semantic_version"], bundle["version"])
                self.assertEqual(envelope["semantic_digest"], digest({k: v for k, v in bundle.items() if k != "digest"}))

    def test_git_mailbox_golden_correlation(self):
        raw_candidate, raw_result, raw_release = golden_blobs()
        submission, reply, publication = map(json.loads, (raw_candidate, raw_result, raw_release))
        candidate, result, release = (frame["payload"] for frame in (submission, reply, publication))
        candidate_id = "candidate." + digest([candidate[key] for key in (
            "owner_operation_id", "source_instance_id", "source_event_id", "source_revision"
        )])[7:39]
        self.assertEqual(candidate["candidate_id"], candidate_id)
        self.assertEqual(candidate["candidate_fingerprint"], digest({k: v for k, v in candidate.items()
                         if k not in {"candidate_id", "idempotency_key", "candidate_fingerprint"}}))
        envelope = submission["envelope"]
        self.assertEqual(envelope["idempotency_key"], "submission." + candidate_id)
        self.assertEqual(envelope["classification"], candidate["classification"])
        _, repo, candidate_path = MAILBOX_GOLDENS[0]
        self.assertEqual(candidate_path, f"instances/{candidate['source_instance_id']}/candidates/2026/06/"
                         f"{candidate_id}/r{envelope['revision']}.json")
        self.assertEqual(result["submission_digest"], sha256_bytes(raw_candidate))
        self.assertEqual(result["candidate_path_digest"], sha256_bytes(candidate_path.encode("utf-8")))
        self.assertEqual(MAILBOX_GOLDENS[1][2], f"receipts/{result['producer_operation_id']}/"
                         f"{result['source_instance_id']}/{result['candidate_path_digest'][7:]}.json")
        suffix = path_suffix(repo, candidate_path)
        self.assertEqual(result["result_id"], "result." + suffix)
        receipt = result["receipt"]
        self.assertEqual(receipt["receipt_id"], "receipt." + suffix)
        self.assertEqual(receipt["payload_digest"], envelope["payload_digest"])
        for field in ("candidate_id", "idempotency_key", "source_revision", "owner_operation_id"):
            self.assertEqual(receipt[field], candidate[field])
        self.assertEqual(receipt["recipient_operation_id"], envelope["recipient_operation_id"])
        evidence, = candidate["content"]["evidence"]
        reference, = candidate["evidence_references"]
        evidence_bytes = evidence["text"].encode("utf-8")
        self.assertEqual(reference["artifact_id"], evidence["artifact_id"])
        self.assertEqual(reference["owner_operation_id"], candidate["owner_operation_id"])
        self.assertEqual(reference["content_digest"], sha256_bytes(evidence_bytes))
        self.assertEqual(reference["size_bytes"], len(evidence_bytes))
        self.assertEqual(reference["availability"], "unavailable")
        self.assertEqual(reference["media_type"], "text/plain")
        self.assertNotIn("export_capability_id", reference)
        self.assertEqual(release["target_operation_id"], publication["envelope"]["recipient_operation_id"])
        self.assertEqual(release["payload_digest"], sha256_bytes(release["release_content"].encode("utf-8")))
        self.assertEqual(release["capability_digest"], digest({k: v for k, v in release.items() if k != "capability_digest"}))

    def test_git_mailbox_shared_golden_correlation(self):
        raw_candidate, raw_admitted, raw_rejected, raw_release = golden_blobs("1.3")
        submission, admitted, rejected, publication = map(json.loads, (raw_candidate, raw_admitted, raw_rejected, raw_release))
        candidate = submission["payload"]
        envelope = submission["envelope"]
        _, repo, path = SHARED_MAILBOX_GOLDENS[0]
        provenance = [candidate[field] for field in (
            "owner_operation_id", "source_instance_id", "source_event_id", "source_revision")]
        candidate_id = "candidate." + digest(provenance)[7:39]
        self.assertEqual(candidate["candidate_id"], candidate_id)
        self.assertEqual(candidate["candidate_id"], json.loads(golden_blobs()[0])["payload"]["candidate_id"])
        self.assertEqual(candidate["idempotency_key"], "submission." + candidate_id)
        self.assertEqual(candidate["idempotency_key"], envelope["idempotency_key"])
        self.assertEqual(candidate["classification"], envelope["classification"])
        self.assertEqual(candidate["candidate_fingerprint"], digest({k: v for k, v in candidate.items()
                         if k not in {"candidate_id", "idempotency_key", "candidate_fingerprint"}}))
        self.assertEqual(path, f"instances/{candidate['source_instance_id']}/candidates/{candidate['occurred_at'][:4]}/"
                         f"{candidate['occurred_at'][5:7]}/{candidate['candidate_id']}/r{envelope['revision']}.json")

        # A second pin for the same path uses the same candidate bytes and identity,
        # but different transfer and result IDs. Correlate the rejection to that blob.
        other_suffix = path_suffix(OTHER_SHARED_SOURCE, path)
        other_envelope = envelope | {"message_id": "msg." + other_suffix, "request_id": "req." + other_suffix}
        for field in ("message_id", "request_id"):
            self.assertNotEqual(envelope[field], other_envelope[field])
        other_blob = canonical({"envelope": other_envelope, "payload": candidate})
        result, refusal = admitted["payload"], rejected["payload"]
        self.assertNotEqual(result["result_id"], refusal["result_id"])

        def matches_slot(payload, slot, source_repo):
            expected = stream_path_digest(source_repo, path)
            return (payload["candidate_path_digest"] == expected
                    and slot == f"receipts/{candidate['owner_operation_id']}/{candidate['source_instance_id']}/"
                                f"{expected[7:]}.json")

        admitted_slot, rejected_slot = (golden[2] for golden in SHARED_MAILBOX_GOLDENS[1:3])
        for payload, slot, source_repo, blob in ((result, admitted_slot, repo, raw_candidate),
                                                 (refusal, rejected_slot, OTHER_SHARED_SOURCE, other_blob)):
            with self.subTest(slot=slot):
                self.assertTrue(matches_slot(payload, slot, source_repo))
                self.assertEqual(payload["result_id"], "result." + path_suffix(source_repo, path))
                self.assertEqual(payload["submission_digest"], sha256_bytes(blob))
                self.assertEqual(payload["producer_operation_id"], candidate["owner_operation_id"])
                self.assertEqual(payload["source_instance_id"], candidate["source_instance_id"])
        self.assertNotEqual(admitted_slot, rejected_slot)
        self.assertFalse(matches_slot(result, admitted_slot, OTHER_SHARED_SOURCE))
        self.assertFalse(matches_slot(result, rejected_slot, repo))
        legacy_slot = MAILBOX_GOLDENS[1][2]
        legacy_result = result | {"candidate_path_digest": sha256_bytes(path.encode("utf-8"))}
        self.assertEqual(validate(self.schema("ExperienceMailboxResult"), legacy_result), [])
        self.assertFalse(matches_slot(legacy_result, legacy_slot, repo))

        self.assertEqual(result["disposition"], "admitted")
        receipt = result["receipt"]
        self.assertEqual(validate(self.schema("ExperienceDeliveryReceipt"), receipt), [])
        self.assertEqual(receipt["schema_version"], "1.2.1")
        self.assertEqual(receipt["admission_level"], "owner_durable")
        self.assertEqual(receipt["receipt_id"], "receipt." + path_suffix(repo, path))
        self.assertNotEqual(receipt["receipt_id"], "receipt." + other_suffix)
        self.assertEqual(receipt["payload_digest"], envelope["payload_digest"])
        for field in ("candidate_id", "idempotency_key", "source_revision", "owner_operation_id"):
            self.assertEqual(receipt[field], candidate[field])
        self.assertEqual(receipt["recipient_operation_id"], envelope["recipient_operation_id"])
        self.assertEqual(refusal["disposition"], "rejected")
        self.assertEqual(refusal["code"], "EXPIRED")
        self.assertNotIn("receipt", refusal)

        release = publication["payload"]
        self.assertEqual(release["source_candidate_id"], candidate["candidate_id"])
        self.assertEqual(release["target_operation_id"], publication["envelope"]["recipient_operation_id"])
        self.assertEqual(release["payload_digest"], sha256_bytes(release["release_content"].encode("utf-8")))
        self.assertEqual(release["capability_digest"], digest({k: v for k, v in release.items() if k != "capability_digest"}))

    def test_git_mailbox_keeps_direct_routes_and_bounds(self):
        catalog = load_catalog()
        policy = catalog["interop_policy"]
        direct = policy["direct_binding_rules"]
        self.assertEqual(direct["bindings"], ["envelope", "compact-http"])
        bounds = {}
        for field, pointer in direct["limit_sources"].items():
            _, section, key = pointer.split("/")
            bounds[field] = catalog[section][key]
        self.assertEqual(bounds, dict(payload_size_bytes=16384, ttl_seconds=43200))
        self.assertEqual(policy["max_future_clock_skew_seconds"], 0)
        for key in ("unprocessed_request_lifetime_seconds", "deduplication_seconds"):
            self.assertEqual(catalog["retention_policy"][key], 43200)

        def allows_direct(record):
            kind = record["message_kind"]
            profile = policy["payload_profiles"].get(kind, {})
            routes = policy["purpose_payload_types"].get(kind, {})
            return (record["action"] in profile.get("actions", ())
                    and record["payload_type"] in routes.get(record["purpose"], ())
                    and all(record[field] <= limit for field, limit in bounds.items()))

        legacy = EXPERIENCE_ENVELOPE | bounds
        schema = self.schema("InterOpsEnvelope")
        self.assertEqual(validate(schema, legacy), [])
        self.assertTrue(allows_direct(legacy))
        for field, cap in bounds.items():
            above = legacy | {field: cap + 1}
            self.assertEqual(validate(schema, above), [])
            self.assertFalse(allows_direct(above))
        for raw in (*golden_blobs()[1:], *golden_blobs("1.3")[1:]):
            publication = json.loads(raw)["envelope"] | {"ttl_seconds": bounds["ttl_seconds"]}
            self.assertEqual(validate(schema, publication), [])
            self.assertFalse(allows_direct(publication))

    def test_git_mailbox_payload_shapes(self):
        candidate, admitted, release = [json.loads(raw)["payload"] for raw in golden_blobs()]
        content = candidate["content"]
        schema = self.schema("ExperienceCandidate")
        evidence, = content["evidence"]
        for invalid in (content | {"extra": "no"}, content | {"observation": ""},
                        content | {"evidence": [evidence | {"extra": "no"}]},
                        content | {"evidence": [evidence] * 9}):
            self.assertTrue(validate(schema, candidate | {"content": invalid}))
        self.assertEqual(validate(schema, CANDIDATE), [])

        schema = self.schema("ExperienceMailboxResult")
        base = {k: v for k, v in admitted.items() if k != "receipt"}
        rejected = base | {"disposition": "rejected", "code": "SECRET_DETECTED"}
        self.assertEqual(validate(schema, rejected), [])
        receipt = admitted["receipt"]
        for invalid in (base, admitted | {"code": "EXPIRED"}, rejected | {"receipt": receipt},
                        rejected | {"code": "UNAVAILABLE"}, rejected | {"diagnostic": "no"},
                        admitted | {"receipt": receipt | {"disposition": "rejected"}},
                        admitted | {"receipt": {k: v for k, v in receipt.items() if k != "schema_version"}}):
            self.assertTrue(validate(schema, invalid))

        schema = self.schema("CapabilityRelease")
        untargeted = {k: v for k, v in release.items() if k != "target_operation_id"}
        self.assertTrue(validate(schema, untargeted))
        self.assertTrue(validate(schema, release | {"promotion_scope": "global"}))
        self.assertEqual(validate(schema, untargeted | {"promotion_scope": "global"}), [])
        self.assertEqual(validate(schema, {k: v for k, v in untargeted.items()
                                          if k not in {"promotion_scope", "release_content"}}), [])

    def test_exact_schema_selection_with_a_changed_shape(self):
        # Treat today's generated candidate schema as the previous major in this fixture.
        previous = self.schema("ExperienceCandidate")
        profile = "experience"
        kind = "ExperienceCandidate"
        version = previous["x-agentfabric-contract"]["profile_version"]
        current_version = f"{version_parts(version)[0] + 1}.0.0"
        current = previous | {
            "$id": f"urn:agentfabric:core:schema:{profile}:{kind}:{current_version}",
            "x-agentfabric-contract": previous["x-agentfabric-contract"] | {"profile_version": current_version},
            "properties": previous["properties"] | {"delivery_context": {"type": "string"}},
            "required": [*previous["required"], "delivery_context"],
        }
        schemas = {(profile, version, kind): previous, (profile, current_version, kind): current}
        old_record = CANDIDATE | {"schema_version": version}
        new_record = CANDIDATE | {"schema_version": current_version, "delivery_context": "test"}
        for record in (old_record, new_record):
            self.assertEqual(validate(schemas[profile, record["schema_version"], kind], record), [])
        self.assertEqual(validate(schemas[profile, current_version, kind], old_record),
                         [": missing required property 'delivery_context'"])
        self.assertEqual(validate(schemas[profile, version, kind], new_record),
                         ["/delivery_context: additional property is not allowed"])

    def test_work_spec(self):
        criterion = dict(criterion_id="criterion", description="Record a result")
        admitted = dict(acceptance_criteria=[criterion], admission_receipt_id="admission",
                        core_digest=DIGEST, objective="Observe", owner_operation_id="demo",
                        spec_digest=DIGEST, target_kind="officer", target_name="observe",
                        work_id="work", work_spec_revision=1)
        self.check_cases(
            "WorkSpec", admitted,
            ({"admission_receipt_id": None}, ": missing required property 'admission_receipt_id'"),
            ({"target_name": None}, ": missing required property 'target_name'"),
            ({"target_name": "../observe"}, "/target_name: does not match pattern"),
            ({"criteria_revision": 1}, "/criteria_revision: additional property"),
            ({"officer_executor_id": "worker"}, "/officer_executor_id: additional property"),
            ({"acceptance_criteria": [criterion | {"description": ""}]},
             "/acceptance_criteria/0/description: string length must be at least"))

        method = dict(owner_operation_id="demo", method_id="observe", method_version="1.0.0")
        team = admitted | dict(target_kind="team", target_name="team.observe", constraints="Read-only",
                               method_contract_ref=method, continuation_policy=dict(
                                   max_profile_invocations=2, max_repeated_gap_assessments=1, max_segments=2))
        for after in ([], [f"work-{i}" for i in range(32)]):
            self.check_cases("WorkSpec", team | {"after_work_ids": after})
        self.check_cases(
            "WorkSpec", team,
            ({"after_work_ids": [f"work-{i}" for i in range(33)]},
             "/after_work_ids: item count must be at most"),
            ({"after_work_ids": ["../work"]}, "/after_work_ids/0: does not match pattern"),
            ({"method_contract_ref": method | {"content_digest": DIGEST}},
             "/method_contract_ref/content_digest: additional property"),
            ({"continuation_policy": {"max_segments": 2}},
             "/continuation_policy: missing required property 'max_profile_invocations'"))

    def test_work_graph_spec_engine_version(self):
        graph = dict(graph_id="graph", graph_revision=1, graph_digest=DIGEST, owner_operation_id="demo",
                     profile="graph_enabled", start_node_id="start", node_ids=["start", "task"],
                     edge_ids=["start-to-task"], input_semantic_term_ids=[], output_semantic_term_ids=[],
                     max_steps=2, core_digest=DIGEST, engine_version="1.0.0")
        for engine in ("agentfabric.operation.temporal_langgraph", "agentfabric.core.deterministic_graph"):
            with self.subTest(engine=engine):
                self.check_cases("GraphSpec", graph | {"engine_id": engine},
                                 ({"engine_version": "1.0.1"}, "/engine_version: must equal '1.0.0'"))

    def test_work_graph_assignment_selection_authority(self):
        assignment = dict(graph_id="graph", graph_revision=1, assignment_generation=1, node_id="task",
                          owner_operation_id="demo", executor_id="worker", role_id="role",
                          role_version="1.0.0", role_digest=DIGEST, capability_id="cap",
                          capability_version="1.0.0", capability_digest=DIGEST,
                          admission_receipt_id="admission", work_run_id="run", work_spec_revision=1,
                          work_spec_digest=DIGEST)
        for authority in ("bounded_manager", "owner_officer", "operation_fixed"):
            self.check_cases("GraphAssignment", assignment | {"selection_authority": authority})
        self.check_cases(
            "GraphAssignment", assignment | {"selection_authority": "operation_fixed"},
            ({"selection_authority": "explicit_user"}, "/selection_authority: must be one of"),
            ({"selection_authority": "limit_reroute"},
             ": missing required property 'selection_evidence_reference'"))
        evidence = dict(owner_operation_id="demo", artifact_id="limit", source_revision="rev",
                        content_digest=DIGEST, media_type="application/json", size_bytes=42,
                        classification="internal", availability="unknown")
        self.check_cases("GraphAssignment", assignment | dict(selection_authority="limit_reroute",
                                                              selection_evidence_reference=evidence))

    def test_all_core_schemas_support_a_minimal_walk(self):
        paths = sorted((CORE / "schemas").glob("*.schema.json"))
        self.assertGreaterEqual(len(paths), 48)
        for path in paths:
            with self.subTest(schema=path.name):
                schema = json.loads(path.read_text("utf-8"))
                # A valid empty record still checks every keyword and compiles every pattern.
                self.assertEqual(validate({"properties": {"record": schema}}, {}), [])

    def test_unsupported_keywords_fail_even_in_unused_subschemas(self):
        for schema in ({"$ref": "#"}, {"properties": {"optional": {"oneOf": [{}]}}},
                       {"if": False, "then": {"minProperties": 1}},
                       {"anyOf": [{}, {"additionalProperties": {"multipleOf": 2}}]}):
            with self.subTest(schema=schema), self.assertRaisesRegex(ValueError, "unsupported schema keyword"):
                validate(schema, {})
        self.assertEqual(validate({"x-agentfabric-note": {"oneOf": []}}, {}), [])

    def test_patterns_search_and_json_equality_is_recursive(self):
        self.assertEqual(validate({"pattern": "abc"}, "xabcx"), [])
        self.assertEqual(validate({"pattern": "abc"}, 1), [])  # applies only to strings
        self.assertEqual(validate({"uniqueItems": True}, [1, True, {"x": [False]}, {"x": [0]}]), [])
        self.assertEqual(validate({"const": 1}, 1.0), [])
        self.assertTrue(validate({"enum": [[False]]}, [0]))
        self.assertTrue(validate({"type": "number"}, False))
        self.assertEqual(validate({"uniqueItems": True}, [{"x": [1], "y": 0}, {"y": 0, "x": [1.0]}]),
                         ["/1: duplicates item 0 (uniqueItems)"])

    def test_date_time_assertion(self):
        schema = {"format": "date-time"}
        for value in ("2024-02-29T01:02:03Z", "2024-02-29T01:02:03.123456789-00:00",
                      "2024-02-29T01:02:03+23:59"):
            with self.subTest(value=value):
                self.assertEqual(validate(schema, value), [])
        for value in ("2024-02-29T01:02:03", "2024-02-29t01:02:03Z", "2024-02-29T01:02:03z",
                      "2024-02-29T01:02:60Z", "2024-02-29T01:02:03+00:60", "2024-02-29T01:02:03+24:00"):
            with self.subTest(value=value):
                self.assertTrue(validate(schema, value))


if __name__ == "__main__":
    unittest.main()
