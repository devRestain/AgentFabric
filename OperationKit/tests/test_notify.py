import copy
import json
import sys
import unittest
from pathlib import Path

from operationkit.notify import (
    MAX_MESSAGE_CHARS,
    TRUNCATION_MARKER,
    classify,
    notice_argv,
    render_notice,
)


def _receipt_bytes(**overrides) -> bytes:
    base = {
        "success": True,
        "error": None,
        "status": 200,
        "message_id": "1345678901234567890",
        "retry_after": None,
    }
    base.update(overrides)
    return (json.dumps(base) + "\n").encode("utf-8")


class NotifyHelperTest(unittest.TestCase):
    def test_render_notice_joins_title_lines_and_links_without_mutating_input(self):
        notice = {
            "title": "ProductForge Approval Needed",
            "lines": ["Run #42 awaits review", "", None, "Checks passed"],
            "links": ["https://host.tailnet.ts.net/productforge/#actions"],
        }
        before = copy.deepcopy(notice)
        self.assertEqual(
            render_notice(notice),
            "ProductForge Approval Needed\nRun #42 awaits review\nChecks passed\n"
            "https://host.tailnet.ts.net/productforge/#actions",
        )
        self.assertEqual(notice, before)
        self.assertEqual(render_notice({}), "")

    def test_render_notice_preserves_exact_limit_and_marks_truncation_above_2000(self):
        exact = {"title": "가" * MAX_MESSAGE_CHARS}
        rendered_exact = render_notice(exact)
        self.assertEqual(len(rendered_exact), MAX_MESSAGE_CHARS)
        self.assertNotIn("truncated", rendered_exact)

        long_notice = {
            "title": "Digest",
            "lines": ["x" * 2050],
            "links": ["https://example.invalid/review"],
        }
        truncated = render_notice(long_notice)
        self.assertLessEqual(len(truncated), MAX_MESSAGE_CHARS)
        self.assertTrue(truncated.endswith(TRUNCATION_MARKER))
        self.assertTrue(truncated.startswith("Digest\n"))

        # All-newline prefix before cutoff still yields a bounded truncation marker.
        newline_heavy = {"title": "\n" * 2005}
        self.assertEqual(render_notice(newline_heavy), TRUNCATION_MARKER.lstrip("\n"))

    def test_render_notice_rejects_malformed_inputs(self):
        for bad in ("not-a-mapping", ["title"], {"lines": "bare-string"}, {"links": b"bytes"}, {"lines": 123}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    render_notice(bad)  # type: ignore[arg-type]
        for bad_limit in (0, 5, True, 2000.0):
            with self.subTest(max_length=bad_limit):
                with self.assertRaises(ValueError):
                    render_notice({"title": "x"}, max_length=bad_limit)  # type: ignore[arg-type]

    def test_notice_argv_builds_expected_command_with_and_without_key(self):
        runtime = Path("/srv/AgentFabric/Runtimes/Notify-runtime")
        self.assertEqual(
            notice_argv(runtime, "product-forge", "987654321098765432", "notice/42"),
            [
                sys.executable,
                "-B",
                str(runtime / "notify.py"),
                "send",
                "--operation",
                "product-forge",
                "--channel",
                "987654321098765432",
                "--idempotency-key",
                "notice/42",
            ],
        )
        self.assertEqual(
            notice_argv(runtime, "knowledgeos", "12345", None, python="/usr/bin/python3"),
            [
                "/usr/bin/python3",
                "-B",
                str(runtime / "notify.py"),
                "send",
                "--operation",
                "knowledgeos",
                "--channel",
                "12345",
            ],
        )

    def test_notice_argv_validates_all_arguments(self):
        runtime = Path("/srv/Runtimes/Notify-runtime")
        invalid_calls = [
            ("", "knowledgeos", "12345", None),
            ("   ", "knowledgeos", "12345", None),
            ("/srv/bad\npath", "knowledgeos", "12345", None),
            (b"/srv/bytes", "knowledgeos", "12345", None),
            (runtime, "KnowledgeOS", "12345", None),
            (runtime, "bad_op", "12345", None),
            (runtime, "../escape", "12345", None),
            (runtime, "op\n", "12345", None),
            (runtime, "knowledgeos", "abc", None),
            (runtime, "knowledgeos", "123:456", None),
            (runtime, "knowledgeos", "١٢٣", None),
            (runtime, "knowledgeos", 12345, None),
            (runtime, "knowledgeos", "12345", ""),
            (runtime, "knowledgeos", "12345", "   "),
            (runtime, "knowledgeos", "12345", "line1\nline2"),
            (runtime, "knowledgeos", "12345", 99),
        ]
        for args in invalid_calls:
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    notice_argv(*args)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            notice_argv(runtime, "knowledgeos", "12345", None, python="")

    def test_classify_matches_host_exit_codes_and_receipts(self):
        self.assertEqual(classify(0, _receipt_bytes()), "delivered")
        self.assertEqual(classify(0, _receipt_bytes().decode("utf-8")), "delivered")
        self.assertEqual(classify(0, _receipt_bytes(status=201)), "delivered")

        self.assertEqual(
            classify(1, _receipt_bytes(success=False, error="HTTP 403: Forbidden", status=403, message_id=None)),
            "not_delivered",
        )
        self.assertEqual(
            classify(
                1,
                _receipt_bytes(
                    success=False,
                    error="HTTP 429: rate limited",
                    status=429,
                    message_id=None,
                    retry_after=1.5,
                ),
            ),
            "not_delivered",
        )
        self.assertEqual(
            classify(1, _receipt_bytes(success=False, error="missing bot token", status=None, message_id=None)),
            "not_delivered",
        )

        # Exit 2 (usage/ownership) and Exit 3 (unknown outcome) are always unknown.
        self.assertEqual(classify(2, b""), "unknown")
        self.assertEqual(classify(2, _receipt_bytes()), "unknown")
        self.assertEqual(
            classify(3, _receipt_bytes(success=False, error="timeout", status=None, message_id=None)),
            "unknown",
        )
        self.assertEqual(
            classify(3, _receipt_bytes(success=False, error="HTTP 503", status=503, message_id=None)),
            "unknown",
        )
        self.assertEqual(classify(3, _receipt_bytes()), "unknown")
        self.assertEqual(classify(-9, _receipt_bytes()), "unknown")

    def test_classify_treats_malformed_and_contradictory_receipts_as_unknown(self):
        cases = [
            # Malformed stdout / types
            ("empty_stdout_0", 0, b""),
            ("empty_stdout_1", 1, b""),
            ("invalid_json", 0, b"not json"),
            ("invalid_utf8", 0, b"\xff\xfe"),
            ("non_object_json", 0, b"[true]"),
            ("extra_leading_text", 0, b"banner\n" + _receipt_bytes()),
            ("missing_keys", 0, b'{"success": true}\n'),
            ("bool_returncode_false", False, _receipt_bytes()),
            ("bool_returncode_true", True, _receipt_bytes(success=False, error="err", status=400, message_id=None)),
            ("bool_status", 0, _receipt_bytes(status=True)),
            ("negative_retry_after", 1, _receipt_bytes(success=False, error="429", status=429, message_id=None, retry_after=-1.0)),
            ("bool_retry_after", 1, _receipt_bytes(success=False, error="429", status=429, message_id=None, retry_after=True)),
            # Contradictory exit 0
            ("exit0_success_false", 0, _receipt_bytes(success=False, error="err", status=400, message_id=None)),
            ("exit0_with_error", 0, _receipt_bytes(error="unexpected")),
            ("exit0_missing_message_id", 0, _receipt_bytes(message_id=None)),
            ("exit0_blank_message_id", 0, _receipt_bytes(message_id="   ")),
            ("exit0_status_400", 0, _receipt_bytes(status=400)),
            ("exit0_status_none", 0, _receipt_bytes(status=None)),
            ("exit0_with_retry_after", 0, _receipt_bytes(retry_after=1.0)),
            # Contradictory exit 1
            ("exit1_success_true", 1, _receipt_bytes()),
            ("exit1_missing_error", 1, _receipt_bytes(success=False, error=None, status=400, message_id=None)),
            ("exit1_blank_error", 1, _receipt_bytes(success=False, error="   ", status=400, message_id=None)),
            ("exit1_with_message_id", 1, _receipt_bytes(success=False, error="err", status=400, message_id="123")),
            ("exit1_status_200", 1, _receipt_bytes(success=False, error="err", status=200, message_id=None)),
            ("exit1_status_502", 1, _receipt_bytes(success=False, error="HTTP 502", status=502, message_id=None)),
        ]
        for label, code, stdout in cases:
            with self.subTest(case=label):
                self.assertEqual(classify(code, stdout), "unknown")


if __name__ == "__main__":
    unittest.main()
