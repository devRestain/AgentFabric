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

from schema import generate
from validator import validate

CORE = Path(__file__).resolve().parents[1]
DIGEST = "sha256:" + "a" * 64
RESOURCE = dict(availability="unknown", classification="internal", logical_id="demo.artifact",
                owner_operation_id="demo", resource_kind="artifact")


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
            cwd=self.root, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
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
                for key, field in schema["properties"].items() if "x-agentfabric-pin" in field}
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
            dict(action="read", classification="internal", core_digest=DIGEST, hop_count=0.0,
                 idempotency_key="msg-1", issued_at="2024-02-29T10:11:12.123+09:30",
                 message_id="msg", message_kind="information_request", payload_digest=DIGEST,
                 payload_reference_id="query", payload_size_bytes=42, payload_type="information.query",
                 purpose="status", recipient_operation_id="target", request_id="req",
                 resource_id="snapshot", resource_kind="operation", resource_owner_operation_id="target",
                 revision=1, scope="status", semantic_term_ids=[], sender_operation_id="demo",
                 sender_principal_id="demo.agent", ttl_seconds=60),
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
        source = dict(content_digest=DIGEST, owner_operation_id="demo", record_id="record",
                      record_kind="graph_checkpoint", source_revision="rev")
        term = "agentfabric.core.experience_candidate"
        self.check_cases(
            "ExperienceCandidate",
            dict(candidate_fingerprint=DIGEST, candidate_id="candidate", category="failure",
                 classification="internal", core_digest=DIGEST, evaluation_state="fail",
                 evidence_references=[], extractor_version="1.0.0", idempotency_key="exp-1",
                 observation_summary="Observed failure", occurred_at="2024-02-29T10:11:12Z",
                 outcome_state="failed", owner_operation_id="demo", redaction_policy_version="policy",
                 semantic_term_ids=[term], source_event_id="event", source_record=source,
                 source_revision="rev"),
            ({"source_record": source | {"record_kind": "other"}}, "/source_record/record_kind:"),
            ({"semantic_term_ids": [term, term]}, "/semantic_term_ids/1: duplicates item 0"),
            ({"semantic_term_ids": []}, "/semantic_term_ids: item count must be at least"),
            ({"category": "cancellation"}, ": missing required property 'source_run_id'"))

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
