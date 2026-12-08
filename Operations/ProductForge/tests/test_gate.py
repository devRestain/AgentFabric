"""Readiness gate contract tests; runnable with pytest or stdlib unittest."""

import hashlib
from pathlib import Path
from shutil import copytree
import tempfile
import unittest

from productforge.gate import check_v2, spec_digest
from test_specs import CONTRACT_LINK, CONTRACTS, ONTOLOGY, make_project, question, replace, write
from test_specs_layered import make_layered


VALID_SPEC = """# Example

## REQ-1: Save work
- AC-1-1: The document is saved.
  - Verify: `save document` exits 0 and the document appears in the list.
"""


INDEX = """# 예시

[용어와 관계](ontology.md)

## 기능 지도

| 기능 | 파일 | REQ 대역 | 설명 |
|---|---|---|---|
| `behavior` | [features/behavior.md](features/behavior.md) | REQ-1..REQ-9 | 문서를 저장합니다. |

## 공유 계약

문서는 같은 식별자 형식을 씁니다.
"""


class GateGrammarTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.project = self.root / "example"
        self.write("spec/features/behavior.md", VALID_SPEC)
        self.write("spec/index.md", INDEX)
        self.write("spec/ontology.md", ONTOLOGY)

    def write(self, name, text):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
        return path

    def question(self, *, blocking="true", status="open", answer="null", name="Q-1.md"):
        return self.write(f"questions/{name}", f"""---
blocking: {blocking}
requirement: REQ-1
raised_by: issue_finder
status: {status}
answer: {answer}
---
Where should documents be saved?
""")

    def run_gate(self, *, high=0, integrated="current"):
        if integrated == "current":
            integrated = {"verdict": "pass", "digest": spec_digest(self.project)}
        return check_v2(self.project, open_high_issues=high, integrated=integrated,
                        feature_results={"behavior": "pass", "second": "pass"}, outline_approved=True)

    def assert_failure(self, fragment, **kwargs):
        result = self.run_gate(**kwargs)
        self.assertIs(result["ready"], False, result)
        self.assertTrue(any(fragment in message for message in result["failures"]), result)
        return result

    def test_ready_without_questions_directory(self):
        self.assertEqual(self.run_gate(), {"ready": True, "failures": [], "digest": spec_digest(self.project)})

    def test_split_layout_uses_same_gate_conditions_as_legacy(self):
        legacy = self.run_gate()
        self.assertEqual(legacy, {"ready": True, "failures": [], "digest": spec_digest(self.project)})
        legacy_failure = self.run_gate(high=1)
        self.assertEqual(legacy_failure["failures"], ["1 open high-severity issue(s)"])

        index = INDEX.split("## 공유 계약", 1)[0].replace("[용어와 관계](ontology.md)",
                                                       f"[용어와 관계](ontology.md)\n{CONTRACT_LINK}")
        self.write("spec/index.md", index)
        self.write("spec/contracts.md", CONTRACTS)
        split = self.run_gate()
        self.assertEqual(split, {"ready": True, "failures": [], "digest": spec_digest(self.project)})
        self.assertNotEqual(split["digest"], legacy["digest"])
        self.assertEqual(self.run_gate(high=1)["failures"], legacy_failure["failures"])
        self.write("spec/index.md", index.replace(CONTRACT_LINK, ""))
        self.assert_failure("spec/index.md: must link to contracts.md")

    def test_digest_format_and_repeatability(self):
        digest = spec_digest(self.project)
        self.assertRegex(digest, r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(digest, spec_digest(self.project))

    def test_digest_order_and_absolute_location_independent(self):
        self.write("spec/z.md", b"z")
        self.write("spec/nested/a.bin", b"\x00\xff")
        second = self.root / "second"
        copytree(self.project / "spec", second / "spec")
        self.assertEqual(spec_digest(self.project), spec_digest(second))

    def test_digest_uses_explicit_length_framing(self):
        isolated = self.root / "isolated"
        write(isolated, "spec/behavior.md", VALID_SPEC)
        name = b"behavior.md"
        content = VALID_SPEC.encode()
        framed = len(name).to_bytes(8, "big") + name + len(content).to_bytes(8, "big") + content
        self.assertEqual(spec_digest(isolated), "sha256:" + hashlib.sha256(framed).hexdigest())

    def test_digest_changes_for_content_path_addition_and_deletion(self):
        initial = spec_digest(self.project)
        path = self.write("spec/features/behavior.md", VALID_SPEC + "\n")
        changed = spec_digest(self.project)
        self.assertNotEqual(initial, changed)
        renamed = path.with_name("renamed.md")
        path.rename(renamed)
        self.assertNotEqual(changed, spec_digest(self.project))
        before_add = spec_digest(self.project)
        extra = self.write("spec/nested/extra.dat", b"\x00\x01")
        self.assertNotEqual(before_add, spec_digest(self.project))
        extra.unlink()
        self.assertEqual(before_add, spec_digest(self.project))

    def test_digest_ignores_questions_decisions_and_status(self):
        before = spec_digest(self.project)
        self.question()
        self.write("decisions/ADR-1.md", "a decision")
        self.write("STATUS.md", "derived")
        self.assertEqual(before, spec_digest(self.project))

    def test_digest_preserves_line_endings_while_parser_accepts_crlf(self):
        before = spec_digest(self.project)
        self.write("spec/features/behavior.md", VALID_SPEC.replace("\n", "\r\n"))
        self.assertNotEqual(before, spec_digest(self.project))
        path = self.question(blocking="false")
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        self.assertTrue(self.run_gate()["ready"])

    def test_open_blocking_question(self):
        self.question()
        self.assert_failure("open blocking question")

    def test_open_nonblocking_question(self):
        self.question(blocking="false")
        self.assertTrue(self.run_gate()["ready"])

    def test_answered_blocking_and_nonblocking_questions(self):
        self.question(status="answered", answer='"Use the project directory."')
        self.question(status="answered", blocking="false", answer="Use local files.", name="Q-2.md")
        self.assertTrue(self.run_gate()["ready"])

    def test_single_quoted_answer_with_escaped_quote(self):
        self.question(status="answered", answer="'Use the user''s directory.'")
        self.assertTrue(self.run_gate()["ready"])

    def test_duplicate_question_fields_are_ambiguous(self):
        path = self.question(blocking="false")
        path.write_text(path.read_text().replace("blocking: false", "blocking: true\nblocking: false"))
        self.assert_failure("duplicate front matter field blocking")

    def test_malformed_question_metadata_fails_closed(self):
        for old, new, expected in [
            ("blocking: true", "blocking: yes", "blocking must"),
            ("status: open", "status: closed", "status must"),
            ("answer: null", "answer: already answered", "answer must be null"),
            ("requirement: REQ-1", "requirement: REQ-0", "requirement must"),
            ("raised_by: issue_finder", "raised_by: ''", "raised_by must"),
            ("raised_by: issue_finder\n", "", "missing front matter fields"),
            ("raised_by: issue_finder", "raised_by: issue_finder\nextra: x", "unknown front matter field"),
            ("answer: null", "answer: |\n  hidden", "flat 'key: value'"),
            ("---\nblocking", "blocking", "missing front matter opening"),
            ("\n---\nWhere", "\nWhere", "missing front matter closing"),
            ("Where should documents be saved?", "", "missing question text"),
        ]:
            with self.subTest(expected=expected):
                path = self.question()
                path.write_text(path.read_text().replace(old, new))
                self.assert_failure(expected)

    def test_answered_question_requires_answer(self):
        for answer in ("null", '""', "' '", "|", '"unterminated', "'bad'quote'"):
            with self.subTest(answer=answer):
                self.question(status="answered", answer=answer)
                self.assert_failure("questions/Q-1.md")

    def test_unexpected_question_filename_is_rejected(self):
        self.question(name="hidden.md")
        self.assert_failure("expected filename Q-<n>.md")

    def test_invalid_utf8_question_is_rejected(self):
        self.write("questions/Q-1.md", b"\xff")
        self.assert_failure("questions/Q-1.md")

    def test_requirement_without_ac(self):
        self.write("spec/features/behavior.md", "## REQ-1: Save work\n")
        self.assert_failure("REQ-1: no acceptance criteria")

    def test_ac_without_verify(self):
        self.write("spec/features/behavior.md", VALID_SPEC.split("  - Verify:")[0])
        self.assert_failure("AC-1-1: missing non-empty Verify")

    def test_each_ac_requires_its_own_verify(self):
        self.write("spec/features/behavior.md", VALID_SPEC + "- AC-1-2: Saved files are listed.\n")
        self.assert_failure("AC-1-2: missing non-empty Verify")

    def test_empty_verify_and_empty_code_are_rejected(self):
        for value in ("", "   ", "``", "` `"):
            with self.subTest(value=value):
                self.write("spec/features/behavior.md", VALID_SPEC.split("  - Verify:")[0] + "  - Verify: " + value + "\n")
                self.assert_failure("Verify")

    def test_observable_verification_is_sufficient(self):
        self.write("spec/features/behavior.md", VALID_SPEC.split("  - Verify:")[0] + "  - Verify: The saved title appears in the document list.\n")
        self.assertTrue(self.run_gate()["ready"])

    def test_criteria_across_multiple_requirements_and_files(self):
        row = "| `second` | [features/second.md](features/second.md) | REQ-10..REQ-19 | 문서를 나열합니다. |"
        self.write("spec/index.md", INDEX.replace("\n\n## 공유 계약", f"\n{row}\n\n## 공유 계약"))
        self.write("spec/features/second.md", VALID_SPEC.replace("REQ-1", "REQ-10").replace("AC-1-1", "AC-10-1"))
        self.assertTrue(self.run_gate()["ready"])

    def test_duplicate_requirement_and_ac_are_rejected(self):
        self.write("spec/duplicate.md", VALID_SPEC)
        result = self.assert_failure("duplicate REQ-1")
        self.assertTrue(any("duplicate AC-1-1" in failure for failure in result["failures"]))

    def test_wrong_parent_and_orphan_criteria_are_rejected(self):
        self.write("spec/features/behavior.md", VALID_SPEC.replace("AC-1-1", "AC-2-1"))
        self.assert_failure("no matching parent REQ")
        self.write("spec/features/behavior.md", "- AC-1-1: Save it.\n  - Verify: File exists.\n")
        self.assert_failure("no matching parent REQ")

    def test_malformed_markdown_records_are_rejected(self):
        for old, new, expected in [
            ("## REQ-1", "### REQ-1", "malformed REQ"),
            ("## REQ-1", "## REQ-0", "malformed REQ"),
            ("- AC-1-1", "  - AC-1-1", "malformed AC"),
            ("  - Verify:", "- Verify:", "malformed Verify"),
        ]:
            with self.subTest(new=new):
                self.write("spec/features/behavior.md", VALID_SPEC.replace(old, new))
                self.assert_failure(expected)

    def test_duplicate_verify_is_rejected(self):
        self.write("spec/features/behavior.md", VALID_SPEC + "  - Verify: Also shown on screen.\n")
        self.assert_failure("duplicate Verify")

    def test_code_examples_cannot_satisfy_gate(self):
        for fence in ("```", "~~~~"):
            with self.subTest(fence=fence):
                self.write("spec/features/behavior.md", f"{fence}markdown\n{VALID_SPEC}{fence}\n")
                self.assert_failure("no requirements found")

    def test_unclosed_code_fence_is_ambiguous(self):
        self.write("spec/features/behavior.md", VALID_SPEC + "```\n")
        self.assert_failure("unclosed code fence")

    def test_verify_in_code_example_does_not_verify_ac(self):
        self.write("spec/features/behavior.md", VALID_SPEC.split("  - Verify:")[0] + "```\n  - Verify: example only\n```\n")
        self.assert_failure("missing non-empty Verify")

    def test_empty_spec_directory_and_missing_directory(self):
        for path in ("spec/features/behavior.md", "spec/index.md", "spec/ontology.md"):
            (self.project / path).unlink()
        (self.project / "spec/features").rmdir()
        self.assertEqual(spec_digest(self.project), "sha256:" + hashlib.sha256(b"").hexdigest())
        self.assert_failure("no requirements found")
        (self.project / "spec").rmdir()
        with self.assertRaises(ValueError):
            spec_digest(self.project)
        self.assert_failure("missing directory", integrated=None)

    def test_invalid_utf8_spec_is_rejected(self):
        self.write("spec/features/behavior.md", b"\xff")
        self.assert_failure("Markdown must be UTF-8")

    def test_symlink_file_and_directory_are_rejected(self):
        for name, target in (("link.md", "features/behavior.md"), ("linked-dir", ".")):
            with self.subTest(name=name):
                link = self.project / "spec" / name
                link.symlink_to(target)
                with self.assertRaises(ValueError):
                    spec_digest(self.project)
                self.assert_failure("link or special file", integrated=None)
                link.unlink()

    def test_broken_questions_symlink_is_rejected(self):
        (self.project / "questions").symlink_to("missing")
        self.assert_failure("questions/")

    def test_high_issues(self):
        self.assert_failure("3 open high-severity", high=3)

    def test_invalid_high_issue_counts(self):
        for value in (-1, True, 0.0, "0", None):
            with self.subTest(value=value):
                self.assert_failure("non-negative integer", high=value)

    def test_missing_and_malformed_integrated_review(self):
        for integrated in (None, [], "pass", 1):
            with self.subTest(integrated=integrated):
                self.assert_failure("integrated review is missing or invalid", integrated=integrated)

    def test_failed_integrated_review_even_when_digest_matches(self):
        self.assert_failure("verdict must be pass", integrated={"verdict": "fail", "digest": spec_digest(self.project)})

    def test_stale_or_absent_integrated_digest(self):
        for digest in (None, "sha256:" + "0" * 64, "a prose summary"):
            with self.subTest(digest=digest):
                self.assert_failure("digest does not match", integrated={"verdict": "pass", "digest": digest})

    def test_spec_change_invalidates_integrated_review(self):
        integrated = {"verdict": "pass", "digest": spec_digest(self.project)}
        self.write("spec/features/behavior.md", VALID_SPEC + "\nDetails added after review.\n")
        self.assert_failure("digest does not match", integrated=integrated)

    def test_multiple_failures_are_reported_together(self):
        self.question()
        self.write("spec/features/behavior.md", "# Example\n\n## REQ-1: Save work\n"
                   "- AC-1-1: Save it.\n\n## REQ-2: List work\n")
        result = self.run_gate(high=2, integrated={"verdict": "fail", "digest": "stale"})
        for expected in ("open blocking question", "REQ-2: no acceptance", "AC-1-1: missing", "2 open high-severity", "verdict must be pass", "digest does not match"):
            self.assertTrue(any(expected in failure for failure in result["failures"]), result)
        self.assertEqual(len(result["failures"]), 6)

    def test_check_is_read_only_and_failures_are_deterministic(self):
        self.question()
        before = {path.relative_to(self.project): path.read_bytes() for path in self.project.rglob("*") if path.is_file()}
        first = self.run_gate(integrated=None)
        self.assertEqual(first, self.run_gate(integrated=None))
        after = {path.relative_to(self.project): path.read_bytes() for path in self.project.rglob("*") if path.is_file()}
        self.assertEqual(before, after)


class GateV2Tests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = make_project(self.root)

    def run_gate(self, **changes):
        arguments = {
            "integrated": {"verdict": "pass", "digest": spec_digest(self.project), "findings": []},
            "feature_results": {"search": "pass", "save-note": "pass"},
            "open_high_issues": 0, "outline_approved": True, **changes,
        }
        return check_v2(self.project, **arguments)

    def assert_failure(self, fragment, **changes):
        result = self.run_gate(**changes)
        self.assertIs(result["ready"], False, result)
        self.assertTrue(any(fragment in failure for failure in result["failures"]), result)
        return result

    def test_ready(self):
        self.assertEqual(self.run_gate(), {"ready": True, "failures": [], "digest": spec_digest(self.project)})

    def test_open_blocking_and_malformed_questions(self):
        question(self.project)
        self.assert_failure("open blocking question")
        question(self.project, blocking="false")
        self.assertTrue(self.run_gate()["ready"])
        question(self.project, status="closed")
        self.assert_failure("status must be")

    def test_question_without_a_requirement(self):
        path = question(self.project)
        path.write_text(path.read_text().replace("requirement: REQ-100", "requirement: none"))
        self.assert_failure("open blocking question (none)")

    def test_feature_without_a_requirement(self):
        write(self.project, "spec/features/save-note.md", "# 메모 저장\n")
        self.assert_failure("spec/features/save-note.md: needs at least one")

    def test_criteria_and_verify(self):
        replace(self.project, "spec/features/search.md", "  - Verify: 목록 길이가 0입니다.", "")
        self.assert_failure("AC-101-1: missing non-empty Verify")
        replace(self.project, "spec/features/search.md", "- AC-101-1: 없으면 빈 목록이 나옵니다.", "")
        self.assert_failure("REQ-101: no acceptance criteria")

    def test_every_feature_must_pass(self):
        self.assert_failure("feature save-note: not passed (no result)", feature_results={"search": "pass"})
        self.assert_failure("feature search: not passed (conflict)",
                            feature_results={"search": "conflict", "save-note": "pass"})
        self.assert_failure("feature results", feature_results=None)
        self.assertTrue(self.run_gate(feature_results={"search": "pass", "save-note": "pass",
                                                       "retired": "conflict"})["ready"])

    def test_open_high_issues(self):
        self.assert_failure("2 open high-severity", open_high_issues=2)
        for value in (-1, True, None):
            self.assert_failure("non-negative integer", open_high_issues=value)

    def test_integrated_review_pins_current_digest(self):
        digest = spec_digest(self.project)
        self.assert_failure("integrated review is missing", integrated=None)
        self.assert_failure("verdict must be pass", integrated={"verdict": "skipped", "digest": digest})
        self.assert_failure("digest does not match", integrated={"verdict": "pass", "digest": ""})
        write(self.project, "spec/features/search.md",
              (self.project / "spec/features/search.md").read_text() + "\n추가 설명\n")
        self.assert_failure("digest does not match", integrated={"verdict": "pass", "digest": digest})

    def test_structure_and_outline_approval(self):
        for value in (False, None, "yes"):
            self.assert_failure("outline_approve", outline_approved=value)
        replace(self.project, "spec/features/search.md", "save-note.md", "gone.md")
        self.assert_failure("broken link")
        replace(self.project, "spec/features/search.md", "## REQ-101:", "## REQ-250:")
        self.assert_failure("outside the band")
        write(self.project, "spec/orphan.md", "# 고아\n")
        self.assert_failure("not reachable")

    def test_missing_inputs_fail_closed(self):
        (self.project / "spec/index.md").unlink()
        self.assert_failure("spec/index.md: missing")
        self.assert_failure("valid feature map")
        result = check_v2(self.root / "absent", integrated={"verdict": "pass", "digest": ""},
                          feature_results={}, open_high_issues=0, outline_approved=True)
        self.assertFalse(result["ready"])
        self.assertEqual(result["digest"], "")
        (self.root / "linked").symlink_to(self.project)
        result = check_v2(self.root / "linked", integrated=None, feature_results={},
                          open_high_issues=0, outline_approved=True)
        self.assertTrue(any("symbolic link" in failure for failure in result["failures"]))


class GateLayeredTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.project = make_layered(Path(self.temporary.name))

    def run_gate(self, **results):
        return check_v2(self.project, open_high_issues=0, outline_approved=True,
                        integrated={"verdict": "pass", "digest": spec_digest(self.project)},
                        feature_results={"search": "pass", "save-note": "pass", **results})

    def test_features_come_from_the_map(self):
        self.assertEqual(self.run_gate(), {"ready": True, "failures": [], "digest": spec_digest(self.project)})
        self.assertEqual(self.run_gate(search="conflict")["failures"], ["feature search: not passed (conflict)"])

    def test_digest_covers_every_spec_file_and_grammar_applies_to_details(self):
        before = spec_digest(self.project)
        write(self.project, "spec/features/search/details/order.md", "# 순서\n\n- AC-100-9: 숨은 기준\n")
        self.assertNotEqual(spec_digest(self.project), before)
        failures = self.run_gate()["failures"]
        self.assertTrue(any("details/order.md:3: AC-100-9 has no matching parent REQ" in item
                            for item in failures), failures)


if __name__ == "__main__":
    unittest.main()
