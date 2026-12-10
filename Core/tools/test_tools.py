"""Consumer-visible behavior of the Core tools, run against temporary repositories.

Run from the repository root:
  python3 -B -m unittest discover -s Core/tools -v
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from release import encode
from schema import generate
from validator import validate

CORE = Path(__file__).resolve().parents[1]
ADOPTION = "Operations/Demo/config/core-adoption.json"
LEDGER = "Operations/Demo/PROJECT_STATE.md"
DIGEST = "sha256:" + "a" * 64
RESOURCE = dict(availability="unknown", classification="internal", logical_id="demo.artifact",
                owner_operation_id="demo", resource_kind="artifact")
SEEDED = {
    "Operations/Demo/README.md",
    "Operations/Demo/AGENTS.md",
    LEDGER,
    ADOPTION,
    "Sites/demo/site.json",
    "Sites/demo/_source/index.md",
    "Sites/demo/_source/status.md",
}


class ToolsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        shutil.copytree(CORE, self.root / "Core", ignore=shutil.ignore_patterns("__pycache__"))
        (self.root / "Operations").mkdir()
        (self.root / "Sites").mkdir()
        (self.root / "Sites/sites.json").write_text(
            '{\n  "schema_version": 1,\n  "operations": []\n}\n', encoding="utf-8")
        # Regenerate and freeze the copy independently of the checkout's release.
        self.assert_passes(self.tool("release.py", "generate"))
        (self.root / "Core/release/manifest.json").unlink()
        self.assert_passes(self.tool("release.py", "--write"))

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

    def seed_demo(self):
        self.assert_passes(self.tool("seed.py", "new", "Demo", "--id", "demo"))

    def files(self) -> dict[str, bytes]:
        return {path.relative_to(self.root).as_posix(): path.read_bytes()
                for path in self.root.rglob("*") if path.is_file()}

    def tree(self) -> dict[str, bytes | None]:
        """Every file and directory, so leaked empty directories show up too."""
        return {path.relative_to(self.root).as_posix(): path.read_bytes() if path.is_file() else None
                for path in self.root.rglob("*")}

    def register(self, *ids: str):
        (self.root / "Sites/sites.json").write_text(
            json.dumps({"schema_version": 1, "operations": list(ids)}), encoding="utf-8")

    def check_source(self, source: str) -> subprocess.CompletedProcess:
        """Validate the seeded ledger with one extra evidence record citing source."""
        ledger = self.root / LEDGER
        lines = ledger.read_text("utf-8").splitlines()
        evidence = (f"/evidence id=E_SOURCE class=static result=pass source={source} "
                    'observed="Observe the cited file"')
        ledger.write_text("\n".join([*lines[:-1], evidence, lines[-1]]) + "\n", encoding="utf-8")
        result = self.tool("project_state.py", str(ledger))
        ledger.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return result

    def test_new_creates_the_seeded_structure_and_registration(self):
        before = set(self.files())
        self.seed_demo()
        self.assertEqual(set(self.files()) - before, SEEDED)
        registry = json.loads((self.root / "Sites/sites.json").read_text("utf-8"))
        self.assertEqual(registry["operations"], ["demo"])
        self.assert_passes(self.tool("seed.py", "check"))

    def test_new_refuses_duplicates_without_writing(self):
        self.seed_demo()
        before = self.tree()
        self.assert_fails(self.tool("seed.py", "new", "Demo", "--id", "other"), "already exists")
        self.assert_fails(self.tool("seed.py", "new", "Other", "--id", "demo"), "already belongs")
        self.assertEqual(self.tree(), before)

    def test_new_refuses_invalid_names_and_ids_without_writing(self):
        before = self.tree()
        for name in ("demo", "Two Words", "../Demo", ""):
            with self.subTest(name=name):
                self.assert_fails(self.tool("seed.py", "new", name), "OperationName")
        for operation_id in ("", "Demo", "demo-", "de--mo", "1demo", "de_mo"):
            with self.subTest(operation_id=operation_id):
                self.assert_fails(self.tool("seed.py", "new", "Demo", f"--id={operation_id}"),
                                  "operation id")
        self.assertEqual(self.tree(), before)

    @unittest.skipIf(os.name != "posix" or os.geteuid() == 0, "needs an enforced read-only directory")
    def test_new_leaves_nothing_behind_when_a_write_fails(self):
        # The Operation files are written before the unwritable Sites directory is reached.
        sites = self.root / "Sites"
        before = self.tree()
        sites.chmod(0o500)
        self.addCleanup(sites.chmod, 0o755)
        self.assert_fails(self.tool("seed.py", "new", "Demo"), "PermissionError")
        self.assertEqual(self.tree(), before)

    def test_new_keeps_the_registry_file_mode(self):
        registry = self.root / "Sites/sites.json"
        registry.chmod(0o644)
        self.seed_demo()
        self.assertEqual(registry.stat().st_mode & 0o777, 0o644)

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

    def test_check_reports_a_stale_pin_and_pin_repairs_it(self):
        self.seed_demo()
        path = self.root / ADOPTION
        current = path.read_bytes()
        adoption = json.loads(current)
        adoption["core_digest"] = "sha256:" + "0" * 64
        path.write_text(json.dumps(adoption), encoding="utf-8")
        self.assert_fails(self.tool("seed.py", "check", "Demo"), "core_digest differ")
        self.assert_passes(self.tool("seed.py", "pin", "Demo"))
        self.assertEqual(path.read_bytes(), current)
        self.assert_passes(self.tool("seed.py", "check", "Demo"))

    def test_check_reports_a_missing_required_file(self):
        self.seed_demo()
        (self.root / "Operations/Demo/README.md").unlink()
        self.assert_fails(self.tool("seed.py", "check", "Demo"), "Demo: missing README.md")

    def test_check_reports_a_registration_without_source(self):
        self.seed_demo()
        shutil.rmtree(self.root / "Operations/Demo")
        self.assert_fails(self.tool("seed.py", "check"),
                          "Sites demo: registered without its source")

    def test_check_ties_each_registration_to_its_owning_operation(self):
        self.seed_demo()
        self.register("demo", "demo")
        self.assert_fails(self.tool("seed.py", "check"), "id demo is registered 2 times")
        # A second Site borrowing Demo's source has no Operation of its own.
        shutil.copytree(self.root / "Sites/demo", self.root / "Sites/other")
        site = self.root / "Sites/other/site.json"
        entry = json.loads(site.read_text("utf-8"))
        site.write_text(json.dumps(dict(entry, id="other", owner="other")), encoding="utf-8")
        self.register("demo", "other")
        self.assert_fails(self.tool("seed.py", "check"),
                          "Sites other: registered without its source")
        # Demo's own Site must name Demo as its source.
        self.register("demo")
        site = self.root / "Sites/demo/site.json"
        entry = json.loads(site.read_text("utf-8"))
        site.write_text(json.dumps(dict(entry, source_root="Operations/Other")), encoding="utf-8")
        self.assert_fails(self.tool("seed.py", "check"), "source_root must be 'Operations/Demo'")

    def test_unseeded_directories_are_violations_and_cannot_be_pinned(self):
        self.seed_demo()
        (self.root / "Operations/Stray").mkdir()
        self.assert_fails(self.tool("seed.py", "check"), "Stray: not a seeded Operation")
        self.assert_fails(self.tool("seed.py", "pin", "Stray"), "not a seeded Operation")
        self.assert_fails(self.tool("seed.py", "pin", "../Sites"), "OperationName")
        self.assertEqual(list((self.root / "Operations/Stray").iterdir()), [])

    def test_broken_repository_files_fail_without_a_traceback(self):
        registry = self.root / "Sites/sites.json"
        manifest = self.root / "Core/release/manifest.json"
        frozen = manifest.read_bytes()
        cases = [(registry, content, "sites.json") for content in
                 (b"{", b"[]", b'{"operations": "demo"}', b'{"operations": null}')]
        cases += [(manifest, content, "not a release manifest") for content in (b"", b"[]")]
        for path, content, message in cases:
            with self.subTest(path=path.name, content=content):
                original = path.read_bytes()
                path.write_bytes(content)
                result = self.tool("seed.py", "check")
                path.write_bytes(original)
                self.assert_fails(result, message)
                self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(manifest.read_bytes(), frozen)
        (self.root / "Operations").rmdir()
        result = self.tool("seed.py", "check")
        self.assert_fails(result, "Operations/ is missing")
        self.assertNotIn("Traceback", result.stderr)

    def test_generator_matches_committed_outputs(self):
        catalog = json.loads((CORE / "contracts/catalog.json").read_bytes())
        outputs = generate(catalog)
        paths = {path.relative_to(CORE).as_posix() for path in (CORE / "schemas").glob("*.schema.json")}
        paths.update(("ontology/common.generated.json", "contracts/source_ownership.json"))
        self.assertEqual(set(outputs), paths)
        for name, content in outputs.items():
            with self.subTest(path=name):
                committed = (CORE / name).read_bytes()
                # The legacy SemanticTerm rules are not declared in the catalog.
                if (name == "schemas/SemanticTerm.schema.json"
                        and "constraints" not in catalog["types"]["SemanticTerm"]):
                    schema = json.loads(committed)
                    self.assertEqual(committed, encode(schema))
                    schema.pop("allOf", None)
                    committed = encode(schema)
                self.assertEqual(content, committed)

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
        self.assert_passes(self.tool("release.py", "--write"))
        result = self.tool("release.py")
        self.assert_fails(result, diagnosis)
        self.assertNotIn("manifest mismatch", result.stderr)

    def test_generate_only_rewrites_different_outputs(self):
        core = self.root / "Core"
        before = self.files()
        changed = core / "ontology/common.generated.json"
        changed.write_bytes(changed.read_bytes() + b"\n")
        (core / "contracts/source_ownership.json").unlink()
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
        for name in ("docs/.DS_Store", "docs/.cache/note.md", "tools/__pycache__/seed.pyc"):
            (core / name).parent.mkdir(exist_ok=True)
            (core / name).write_bytes(b"local")
        self.assert_passes(self.tool("release.py"))
        (core / "docs/extra.md").write_text("payload\n", encoding="utf-8")
        self.assert_fails(self.tool("release.py"), "docs/extra.md")
        self.assert_fails(self.tool("release.py", "--write"), "already frozen")

    def test_bump_then_write_produces_a_verifiable_release(self):
        self.seed_demo()
        catalog = self.root / "Core/contracts/catalog.json"
        current = json.loads(catalog.read_text("utf-8"))["core_release_version"]
        for version in (current, "0.0.1", "99.0"):
            with self.subTest(version=version):
                self.assert_fails(self.tool("release.py", "bump", version), "version")
        self.assert_passes(self.tool("release.py", "bump", "99.0.0"))
        stale = [path.name for path in (self.root / "Core").rglob("*")
                 if path.suffix in {".json", ".md"} and path.name != "manifest.json"
                 and any(pin in path.read_text("utf-8")
                         for pin in (f'"{current}"', f':{current}"', f"`{current}`"))]
        self.assertEqual(stale, [])
        self.assert_passes(self.tool("release.py", "--write"))
        self.assert_passes(self.tool("release.py"))
        self.assert_fails(self.tool("seed.py", "check"), "core_release_version")
        self.assert_passes(self.tool("seed.py", "pin", "Demo"))
        self.assert_passes(self.tool("seed.py", "check"))

    def test_ledger_sources_must_be_durable(self):
        self.seed_demo()
        # The scratch file exists, so it is rejected for its area and not for absence.
        (self.root / "Tmp").mkdir()
        (self.root / "Tmp/proof.log").write_text("proof\n", encoding="utf-8")
        (self.root / "Operations/Demo/scratch").symlink_to("../../Tmp")
        cases = [
            ("../../Tmp/proof.log", "is scratch space"),
            ("../../tmp/proof.log", "is scratch space"),
            ("scratch/proof.log", "is scratch space"),
            ("docs/missing.md", "does not exist"),
            ("../../Vaults/Notes/Home.md", None),
        ]
        for source, failure in cases:
            with self.subTest(source=source):
                result = self.check_source(source)
                if failure is None:
                    self.assert_passes(result)
                else:
                    self.assert_fails(result, failure)


class ValidatorTest(unittest.TestCase):
    def schema(self, name):
        return json.loads((CORE / "schemas" / f"{name}.schema.json").read_text("utf-8"))

    def check_cases(self, name, record, *cases):
        schema = self.schema(name)
        pins = {key: field["const"] for key, field in schema["properties"].items() if "const" in field}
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
        self.check_cases(
            "WorkSpec",
            dict(acceptance_criteria=[criterion], admission_receipt_id="admission",
                 allowed_executor_ids=["worker"], allowed_profiles=[dict(
                     capability_digest=DIGEST, capability_id="cap", capability_version="1.0.0",
                     role_digest=DIGEST, role_id="role", role_version="1.0.0")],
                 constraints="Read-only", continuation_policy=dict(max_profile_invocations=1,
                     max_repeated_gap_assessments=1, max_segments=1), core_digest=DIGEST,
                 criteria_revision=1, delegation_mode="officer_direct", eval_officer_executor_id="eval",
                 execution_profile="sequential_graph", explicit_assignments=[], objective="Observe",
                 officer_executor_id="worker", owner_operation_id="demo", spec_digest=DIGEST,
                 steerable_parameter_ids=[], target_kind="officer", work_id="work", work_spec_revision=1),
            ({"team_id": "team"}, ": must not match"),
            ({"officer_executor_id": None}, ": missing required property 'officer_executor_id'"),
            ({"acceptance_criteria": [criterion | {"description": ""}]},
             "/acceptance_criteria/0/description: string length must be at least"),
            ({"allowed_executor_ids": [f"worker-{i}" for i in range(65)]},
             "/allowed_executor_ids: item count must be at most"))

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
