"""Readiness gate contract tests; runnable with pytest or stdlib unittest."""

import hashlib
from pathlib import Path
from shutil import copytree, rmtree
import tempfile
import unittest

from productforge.gate import check_v2, spec_digest
from spec_tree import req_doc, spec_tree, write_spec
from test_specs import (
    SAVE_REQ_200_PATH,
    SEARCH_DOC_PATH,
    SEARCH_REQ_100_PATH,
    SEARCH_REQ_101_PATH,
    SEARCH_RULE_2_PATH,
    make_project,
    question,
    replace,
    write,
)


VALID_REQ_BODY = (
    "근거: Outline 1장\n"
    "- AC-1-1: The document is saved.\n"
    "  - Verify: `save document` exits 0 and the document appears in the list.\n"
)
VALID_SPEC = req_doc("REQ-1", "Save work", VALID_REQ_BODY)
VALID_REQ_PATH = "spec/features/1-behavior/REQ-1-Save-work.md"


class GateGrammarTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.project = self.root / "example"
        write_spec(self.project, spec_tree({"behavior": (1, 9, "# REQ-1: Save work\n" + VALID_REQ_BODY)}))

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

    def test_one_failure_is_reported_alone(self):
        self.assertEqual(self.run_gate(high=1)["failures"], ["1 open high-severity issue(s)"])
        path = self.project / "spec/Outline.md"
        self.write("spec/Outline.md", path.read_text(encoding="utf-8").replace("- [용어](용어.md): 문서에 나오는 말의 뜻을 확인합니다.\n", ""))
        self.assert_failure("spec/Outline.md: must link to 용어.md")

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
        path = self.write(VALID_REQ_PATH, VALID_SPEC + "\n")
        changed = spec_digest(self.project)
        self.assertNotEqual(initial, changed)
        renamed = path.with_name("REQ-1-renamed.md")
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
        self.write(VALID_REQ_PATH, VALID_SPEC.replace("\n", "\r\n"))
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
        self.write(VALID_REQ_PATH, req_doc("REQ-1", "Save work", "근거: Outline 1장\n"))
        self.assert_failure("REQ-1: no acceptance criteria")

    def test_ac_without_verify(self):
        self.write(VALID_REQ_PATH, VALID_SPEC.split("  - Verify:")[0])
        self.assert_failure("AC-1-1: missing non-empty Verify")

    def test_each_ac_requires_its_own_verify(self):
        self.write(VALID_REQ_PATH, VALID_SPEC + "- AC-1-2: Saved files are listed.\n")
        self.assert_failure("AC-1-2: missing non-empty Verify")

    def test_empty_verify_and_empty_code_are_rejected(self):
        for value in ("", "   ", "``", "` `"):
            with self.subTest(value=value):
                self.write(VALID_REQ_PATH, VALID_SPEC.split("  - Verify:")[0] + "  - Verify: " + value + "\n")
                self.assert_failure("Verify")

    def test_observable_verification_is_sufficient(self):
        self.write(VALID_REQ_PATH, VALID_SPEC.split("  - Verify:")[0] + "  - Verify: The saved title appears in the document list.\n")
        self.assertTrue(self.run_gate()["ready"])

    def test_criteria_across_multiple_requirements_and_files(self):
        second = ("# REQ-10: Save work\n" + VALID_REQ_BODY).replace("AC-1-1", "AC-10-1")
        write_spec(self.project, spec_tree({"behavior": (1, 9, "# REQ-1: Save work\n" + VALID_REQ_BODY),
                                            "second": (10, 19, second)}))
        self.assertTrue(self.run_gate()["ready"])

    def test_duplicate_requirement_and_ac_are_rejected(self):
        self.write("spec/features/1-behavior/REQ-1-duplicate.md", VALID_SPEC)
        result = self.assert_failure("duplicate REQ-1")
        self.assertTrue(any("duplicate AC-1-1" in failure for failure in result["failures"]))

    def test_wrong_parent_and_orphan_criteria_are_rejected(self):
        self.write(VALID_REQ_PATH, VALID_SPEC.replace("AC-1-1", "AC-2-1"))
        self.assert_failure("no matching parent REQ")
        self.write(VALID_REQ_PATH, "---\ntags: [층/요구사항]\n---\n- AC-1-1: Save it.\n  - Verify: File exists.\n")
        self.assert_failure("no matching parent REQ")

    def test_malformed_markdown_records_are_rejected(self):
        for old, new, expected in [
            ("# REQ-1", "## REQ-1", "malformed REQ"),
            ("# REQ-1", "# REQ-0", "malformed REQ"),
            ("- AC-1-1", "  - AC-1-1", "malformed AC"),
            ("  - Verify:", "- Verify:", "malformed Verify"),
        ]:
            with self.subTest(new=new):
                self.write(VALID_REQ_PATH, VALID_SPEC.replace(old, new))
                self.assert_failure(expected)

    def test_duplicate_verify_is_rejected(self):
        self.write(VALID_REQ_PATH, VALID_SPEC + "  - Verify: Also shown on screen.\n")
        self.assert_failure("duplicate Verify")

    def test_code_examples_cannot_satisfy_gate(self):
        for fence in ("```", "~~~~"):
            with self.subTest(fence=fence):
                self.write(VALID_REQ_PATH, f"---\ntags: [층/요구사항]\n---\n{fence}markdown\n{VALID_SPEC}{fence}\n")
                self.assert_failure("no requirements found")

    def test_unclosed_code_fence_is_ambiguous(self):
        self.write(VALID_REQ_PATH, VALID_SPEC + "```\n")
        self.assert_failure("unclosed code fence")

    def test_verify_in_code_example_does_not_verify_ac(self):
        self.write(VALID_REQ_PATH, VALID_SPEC.split("  - Verify:")[0] + "```\n  - Verify: example only\n```\n")
        self.assert_failure("missing non-empty Verify")

    def test_empty_spec_directory_and_missing_directory(self):
        rmtree(self.project / "spec")
        (self.project / "spec").mkdir()
        self.assertEqual(spec_digest(self.project), "sha256:" + hashlib.sha256(b"").hexdigest())
        self.assert_failure("no requirements found")
        (self.project / "spec").rmdir()
        with self.assertRaises(ValueError):
            spec_digest(self.project)
        self.assert_failure("missing directory", integrated=None)

    def test_invalid_utf8_spec_is_rejected(self):
        self.write(VALID_REQ_PATH, b"\xff")
        self.assert_failure("Markdown must be UTF-8")

    def test_symlink_file_and_directory_are_rejected(self):
        for name, target in (("link.md", "Outline.md"), ("linked-dir", ".")):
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
        self.write(VALID_REQ_PATH, VALID_SPEC + "\nDetails added after review.\n")
        self.assert_failure("digest does not match", integrated=integrated)

    def test_multiple_failures_are_reported_together(self):
        self.question()
        self.write(VALID_REQ_PATH, req_doc("REQ-1", "Save work", "근거: Outline 1장\n- AC-1-1: Save it.\n"))
        self.write("spec/features/1-behavior/REQ-2-List-work.md", req_doc("REQ-2", "List work", "근거: Outline 1장\n"))
        fdoc = self.project / "spec/features/1-behavior/1-behavior.md"
        fdoc.write_text(fdoc.read_text(encoding="utf-8") + "- [REQ-2: List work](REQ-2-List-work.md)\n", encoding="utf-8")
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

    def test_feature_without_a_requirement_is_rejected_by_gate(self):
        (self.project / f"spec/{SAVE_REQ_200_PATH}").unlink()
        replace(self.project, "spec/features/2-메모-저장/2-메모-저장.md",
                "- [REQ-200: 저장](REQ-200-저장.md)", "요구사항: 아직 없음")
        self.assert_failure("needs at least one REQ file")

    def test_criteria_and_verify(self):
        replace(self.project, f"spec/{SEARCH_REQ_101_PATH}", "  - Verify: 목록 길이가 0입니다.", "")
        self.assert_failure("AC-101-1: missing non-empty Verify")
        replace(self.project, f"spec/{SEARCH_REQ_101_PATH}", "- AC-101-1: 없으면 빈 목록이 나옵니다.", "")
        self.assert_failure("REQ-101: no acceptance criteria")

    def test_digest_covers_every_spec_file_and_grammar_applies_to_rules(self):
        before = spec_digest(self.project)
        write(self.project, f"spec/{SEARCH_RULE_2_PATH}",
              "---\ntags: [층/기준]\n---\n# 기준-1-02: 순서\n\n- AC-100-9: 숨은 기준\n")
        self.assertNotEqual(spec_digest(self.project), before)
        self.assert_failure("기준-1-02-순서.md:6: AC-100-9 has no matching parent REQ")

    def test_every_feature_must_pass(self):
        self.assert_failure("feature save-note: not passed (no result)", feature_results={"search": "pass"})
        result = self.run_gate(feature_results={"search": "conflict", "save-note": "pass"})
        self.assertEqual(result["failures"], ["feature search: not passed (conflict)"])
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
        write(self.project, f"spec/{SEARCH_REQ_100_PATH}",
              (self.project / f"spec/{SEARCH_REQ_100_PATH}").read_text(encoding="utf-8") + "\n추가 설명\n")
        self.assert_failure("digest does not match", integrated={"verdict": "pass", "digest": digest})

    def test_structure_and_outline_approval(self):
        for value in (False, None, "yes"):
            self.assert_failure("not the approved one", outline_approved=value)
        replace(self.project, f"spec/{SEARCH_REQ_100_PATH}", "../2-메모-저장/2-메모-저장.md", "../2-메모-저장/gone.md")
        self.assert_failure("broken link")
        write(self.project, "spec/features/1-검색/REQ-250-범위-밖.md",
              req_doc("REQ-250", "범위 밖", "근거: Outline 1장\n- AC-250-1: 확인.\n  - Verify: 확인.\n"))
        replace(self.project, f"spec/{SEARCH_DOC_PATH}", "REQ-101-빈-결과.md)", "REQ-101-빈-결과.md)\n- [REQ-250](REQ-250-범위-밖.md)")
        self.assert_failure("outside")
        write(self.project, "spec/features/1-검색/기준/기준-1-09-고아.md",
              "---\ntags: [층/기준]\n---\n# 기준-1-09: 고아\n\n연결 없음.\n")
        self.assert_failure("not reachable")

    def test_missing_inputs_fail_closed(self):
        (self.project / "spec/Outline.md").unlink()
        self.assert_failure("spec/Outline.md: missing")
        self.assert_failure("valid Outline feature table")
        result = check_v2(self.root / "absent", integrated={"verdict": "pass", "digest": ""},
                          feature_results={}, open_high_issues=0, outline_approved=True)
        self.assertFalse(result["ready"])
        self.assertEqual(result["digest"], "")
        (self.root / "linked").symlink_to(self.project)
        result = check_v2(self.root / "linked", integrated=None, feature_results={},
                          open_high_issues=0, outline_approved=True)
        self.assertTrue(any("symbolic link" in failure for failure in result["failures"]))


if __name__ == "__main__":
    unittest.main()
