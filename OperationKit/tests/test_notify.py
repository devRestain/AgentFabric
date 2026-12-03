import copy
import json
import sys
import unittest
from pathlib import Path

from operationkit.notify import (
    MAX_MESSAGE_CHARS,
    THREAD_RECEIPT_KEYS,
    TRUNCATION_MARKER,
    classify,
    classify_thread,
    notice_argv,
    render_notice,
    thread_argv,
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


def _thread_receipt_bytes(**overrides) -> bytes:
    base = {
        "success": True,
        "error": None,
        "status": 201,
        "thread_id": "1345678901234567899",
        "existing": False,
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

    def test_thread_receipt_keys_matches_contract(self):
        self.assertEqual(
            THREAD_RECEIPT_KEYS,
            frozenset({"success", "error", "status", "thread_id", "existing", "retry_after"}),
        )

    def test_thread_argv_builds_expected_command_with_and_without_auto_archive(self):
        runtime = Path("/srv/AgentFabric/Runtimes/Notify-runtime")
        self.assertEqual(
            thread_argv(runtime, "product-forge", "987654321098765432", "1345678901234567890", "feat/auth-flow"),
            [
                sys.executable,
                "-B",
                str(runtime / "notify.py"),
                "thread",
                "--operation",
                "product-forge",
                "--channel",
                "987654321098765432",
                "--message",
                "1345678901234567890",
                "--name",
                "feat/auth-flow",
            ],
        )
        for duration in (60, 1440, 4320, 10080):
            with self.subTest(auto_archive=duration):
                self.assertEqual(
                    thread_argv(
                        str(runtime),
                        "knowledgeos",
                        "12345",
                        "67890",
                        "가" * 100,
                        duration,
                        python="/usr/bin/python3",
                    ),
                    [
                        "/usr/bin/python3",
                        "-B",
                        str(runtime / "notify.py"),
                        "thread",
                        "--operation",
                        "knowledgeos",
                        "--channel",
                        "12345",
                        "--message",
                        "67890",
                        "--name",
                        "가" * 100,
                        "--auto-archive",
                        str(duration),
                    ],
                )
        # Single-character and whitespace-padded names within 100 chars are preserved.
        self.assertEqual(
            thread_argv(runtime, "product-forge", "123", "456", " a ")[-2:],
            ["--name", " a "],
        )

    def test_thread_argv_validates_all_arguments(self):
        runtime = Path("/srv/Runtimes/Notify-runtime")
        invalid_calls = [
            # runtime_dir
            ("", "knowledgeos", "12345", "67890", "thread-1", None),
            ("   ", "knowledgeos", "12345", "67890", "thread-1", None),
            ("/srv/bad\npath", "knowledgeos", "12345", "67890", "thread-1", None),
            (b"/srv/bytes", "knowledgeos", "12345", "67890", "thread-1", None),
            (123, "knowledgeos", "12345", "67890", "thread-1", None),
            # operation
            (runtime, "KnowledgeOS", "12345", "67890", "thread-1", None),
            (runtime, "bad_op", "12345", "67890", "thread-1", None),
            (runtime, "../escape", "12345", "67890", "thread-1", None),
            (runtime, "op\n", "12345", "67890", "thread-1", None),
            (runtime, 123, "12345", "67890", "thread-1", None),
            # channel
            (runtime, "knowledgeos", "", "67890", "thread-1", None),
            (runtime, "knowledgeos", "abc", "67890", "thread-1", None),
            (runtime, "knowledgeos", "123:456", "67890", "thread-1", None),
            (runtime, "knowledgeos", "١٢٣", "67890", "thread-1", None),
            (runtime, "knowledgeos", 12345, "67890", "thread-1", None),
            # message
            (runtime, "knowledgeos", "12345", "", "thread-1", None),
            (runtime, "knowledgeos", "12345", "   ", "thread-1", None),
            (runtime, "knowledgeos", "12345", "abc", "thread-1", None),
            (runtime, "knowledgeos", "12345", "123:456", "thread-1", None),
            (runtime, "knowledgeos", "12345", "١٢٣", "thread-1", None),
            (runtime, "knowledgeos", "12345", 67890, "thread-1", None),
            (runtime, "knowledgeos", "12345", None, "thread-1", None),
            # name
            (runtime, "knowledgeos", "12345", "67890", "", None),
            (runtime, "knowledgeos", "12345", "67890", "   ", None),
            (runtime, "knowledgeos", "12345", "67890", "a" * 101, None),
            (runtime, "knowledgeos", "12345", "67890", "가" * 101, None),
            (runtime, "knowledgeos", "12345", "67890", "line1\nline2", None),
            (runtime, "knowledgeos", "12345", "67890", "line1\rline2", None),
            (runtime, "knowledgeos", "12345", "67890", "bad\x00name", None),
            (runtime, "knowledgeos", "12345", "67890", "bad\tname", None),
            (runtime, "knowledgeos", "12345", "67890", "bad\x1bname", None),
            (runtime, "knowledgeos", "12345", "67890", "bad\x7fname", None),
            (runtime, "knowledgeos", "12345", "67890", "bad\x85name", None),
            (runtime, "knowledgeos", "12345", "67890", b"thread-1", None),
            (runtime, "knowledgeos", "12345", "67890", None, None),
            (runtime, "knowledgeos", "12345", "67890", 99, None),
            # auto_archive
            (runtime, "knowledgeos", "12345", "67890", "thread-1", 0),
            (runtime, "knowledgeos", "12345", "67890", "thread-1", 30),
            (runtime, "knowledgeos", "12345", "67890", "thread-1", 120),
            (runtime, "knowledgeos", "12345", "67890", "thread-1", 60.0),
            (runtime, "knowledgeos", "12345", "67890", "thread-1", "60"),
            (runtime, "knowledgeos", "12345", "67890", "thread-1", True),
            (runtime, "knowledgeos", "12345", "67890", "thread-1", False),
        ]
        for args in invalid_calls:
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    thread_argv(*args)  # type: ignore[arg-type]
        for bad_python in ("", "   ", "/usr/bin/python3\n", 123):
            with self.subTest(python=bad_python):
                with self.assertRaises(ValueError):
                    thread_argv(runtime, "knowledgeos", "12345", "67890", "thread-1", python=bad_python)  # type: ignore[arg-type]

    def test_classify_thread_matches_all_outcomes(self):
        self.assertEqual(
            classify_thread(0, _thread_receipt_bytes()),
            ("created", "1345678901234567899"),
        )
        self.assertEqual(
            classify_thread(0, _thread_receipt_bytes(status=200).decode("utf-8")),
            ("created", "1345678901234567899"),
        )
        self.assertEqual(
            classify_thread(0, _thread_receipt_bytes(status=200, existing=True)),
            ("existing", "1345678901234567899"),
        )
        self.assertEqual(
            classify_thread(0, _thread_receipt_bytes(status=201, existing=True, thread_id="999")),
            ("existing", "999"),
        )

        self.assertEqual(
            classify_thread(
                1,
                _thread_receipt_bytes(
                    success=False,
                    error="HTTP 403: Missing Permissions",
                    status=403,
                    thread_id=None,
                    existing=False,
                ),
            ),
            ("not_created", None),
        )
        self.assertEqual(
            classify_thread(
                1,
                _thread_receipt_bytes(
                    success=False,
                    error="HTTP 429: rate limited",
                    status=429,
                    thread_id=None,
                    existing=False,
                    retry_after=1.5,
                ),
            ),
            ("not_created", None),
        )
        self.assertEqual(
            classify_thread(
                1,
                _thread_receipt_bytes(
                    success=False,
                    error="missing bot token",
                    status=None,
                    thread_id=None,
                    existing=False,
                    retry_after=0,
                ),
            ),
            ("not_created", None),
        )

        # Exit 2 (usage/ownership), Exit 3 (unknown/reconciliation failure), and signals are unknown.
        self.assertEqual(classify_thread(2, b""), ("unknown", None))
        self.assertEqual(classify_thread(2, _thread_receipt_bytes()), ("unknown", None))
        self.assertEqual(
            classify_thread(
                3,
                _thread_receipt_bytes(
                    success=False,
                    error="timeout",
                    status=None,
                    thread_id=None,
                    existing=False,
                ),
            ),
            ("unknown", None),
        )
        self.assertEqual(
            classify_thread(
                3,
                _thread_receipt_bytes(
                    success=False,
                    error="HTTP 503",
                    status=503,
                    thread_id=None,
                    existing=False,
                ),
            ),
            ("unknown", None),
        )
        self.assertEqual(classify_thread(3, _thread_receipt_bytes()), ("unknown", None))
        self.assertEqual(classify_thread(-9, _thread_receipt_bytes()), ("unknown", None))

    def test_classify_thread_treats_malformed_and_contradictory_receipts_as_unknown(self):
        cases = [
            # Malformed stdout / scalar types
            ("empty_stdout_0", 0, b""),
            ("empty_stdout_1", 1, b""),
            ("invalid_json", 0, b"not json"),
            ("invalid_utf8", 0, b"\xff\xfe"),
            ("non_object_json", 0, b"[true]"),
            ("extra_leading_text", 0, b"banner\n" + _thread_receipt_bytes()),
            ("non_string_non_bytes_stdout", 0, 123),
            ("missing_keys", 0, b'{"success": true}\n'),
            ("bool_returncode_false", False, _thread_receipt_bytes()),
            ("bool_returncode_true", True, _thread_receipt_bytes(success=False, error="err", status=400, thread_id=None)),
            ("bool_status", 0, _thread_receipt_bytes(status=True)),
            ("float_status", 0, _thread_receipt_bytes(status=200.0)),
            ("non_bool_existing_none", 0, _thread_receipt_bytes(existing=None)),
            ("non_bool_existing_int", 0, _thread_receipt_bytes(existing=1)),
            ("non_str_thread_id", 0, _thread_receipt_bytes(thread_id=123456)),
            ("negative_retry_after", 1, _thread_receipt_bytes(success=False, error="429", status=429, thread_id=None, retry_after=-1.0)),
            ("nan_retry_after", 1, b'{"success": false, "error": "429", "status": 429, "thread_id": null, "existing": false, "retry_after": NaN}'),
            ("bool_retry_after", 1, _thread_receipt_bytes(success=False, error="429", status=429, thread_id=None, retry_after=True)),
            # Contradictory exit 0
            ("exit0_success_false", 0, _thread_receipt_bytes(success=False, error="err", status=400, thread_id=None)),
            ("exit0_with_error", 0, _thread_receipt_bytes(error="unexpected")),
            ("exit0_missing_thread_id", 0, _thread_receipt_bytes(thread_id=None)),
            ("exit0_empty_thread_id", 0, _thread_receipt_bytes(thread_id="")),
            ("exit0_blank_thread_id", 0, _thread_receipt_bytes(thread_id="   ")),
            ("exit0_non_numeric_thread_id", 0, _thread_receipt_bytes(thread_id="abc")),
            ("exit0_padded_thread_id", 0, _thread_receipt_bytes(thread_id=" 123 ")),
            ("exit0_unicode_digit_thread_id", 0, _thread_receipt_bytes(thread_id="١٢٣")),
            ("exit0_status_400", 0, _thread_receipt_bytes(status=400)),
            ("exit0_status_300", 0, _thread_receipt_bytes(status=300)),
            ("exit0_status_none", 0, _thread_receipt_bytes(status=None)),
            ("exit0_with_retry_after", 0, _thread_receipt_bytes(retry_after=1.0)),
            # Contradictory exit 1
            ("exit1_success_true", 1, _thread_receipt_bytes()),
            ("exit1_missing_error", 1, _thread_receipt_bytes(success=False, error=None, status=400, thread_id=None)),
            ("exit1_blank_error", 1, _thread_receipt_bytes(success=False, error="   ", status=400, thread_id=None)),
            ("exit1_with_thread_id", 1, _thread_receipt_bytes(success=False, error="err", status=400, thread_id="123")),
            ("exit1_existing_true", 1, _thread_receipt_bytes(success=False, error="err", status=400, thread_id=None, existing=True)),
            ("exit1_status_200", 1, _thread_receipt_bytes(success=False, error="err", status=200, thread_id=None)),
            ("exit1_status_502", 1, _thread_receipt_bytes(success=False, error="HTTP 502", status=502, thread_id=None)),
        ]
        for label, code, stdout in cases:
            with self.subTest(case=label):
                self.assertEqual(classify_thread(code, stdout), ("unknown", None))


if __name__ == "__main__":
    unittest.main()
