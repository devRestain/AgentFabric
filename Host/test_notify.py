"""Offline unit tests for Host/notify/notify.py; no network calls."""
from __future__ import annotations

import contextlib
import email.message
import http.client
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

HOST_DIR = Path(__file__).resolve().parent


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeResponse:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body

    def read(self, size: int = -1) -> bytes:
        return self._body if size < 0 else self._body[:size]

    def getcode(self) -> int:
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _http_error(status: int, body: bytes, *, headers: dict[str, str] | None = None, reason: str = "Error"):
    msg = email.message.Message()
    for key, value in (headers or {}).items():
        msg[key] = value
    return urllib.error.HTTPError(
        "https://discord.com/api/v10/channels/123456789/messages",
        status,
        reason,
        msg,
        io.BytesIO(body),
    )


class HostNotifyTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory(prefix="af-host-notify-")
        self.root = Path(self._temp.name).resolve()
        shutil.copytree(HOST_DIR, self.root / "Host")
        result = subprocess.run(
            [sys.executable, "-B", str(self.root / "Host/provision.py"), "--component", "notify"],
            cwd=self.root,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.runtime = self.root / "Runtimes/Notify-runtime"
        self.state = self.root / "States/System/Notify"
        self.bots = self.state / "bots"
        self.script = self.runtime / "notify.py"
        self.notify = _load_module(f"materialized_notify_{id(self)}", self.script)

    def tearDown(self):
        self._temp.cleanup()

    def _write_token(self, operation: str, content: str, mode: int = 0o600) -> Path:
        path = self.bots / f"{operation}.json"
        path.write_text(content, encoding="utf-8")
        os.chmod(path, mode)
        return path

    def _run_cli(
        self,
        argv: list[str],
        *,
        stdin_bytes: bytes = b"hello",
        urlopen_side_effect=None,
    ) -> tuple[int, str, str, mock.Mock]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        fake_stdin = mock.Mock()
        fake_stdin.buffer = io.BytesIO(stdin_bytes)
        with (
            mock.patch.object(self.notify.urllib.request, "urlopen", side_effect=urlopen_side_effect) as urlopen,
            mock.patch.object(self.notify.sys, "stdin", fake_stdin),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            try:
                code = self.notify.main(argv)
            except self.notify.OwnershipError as error:
                print(f"notify: {error}", file=stderr)
                code = self.notify.EXIT_USAGE_OR_OWNERSHIP
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 1
        return code, stdout.getvalue(), stderr.getvalue(), urlopen

    def test_send_delivered_posts_expected_discord_v10_request_and_receipt(self):
        secret = "bot-token-super-secret-value"
        self._write_token("product-forge", json.dumps({"token": secret}))
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["url"] = request.full_url
            captured["method"] = request.get_method()
            captured["headers"] = {k.lower(): v for k, v in request.header_items()}
            captured["body"] = json.loads(request.data.decode("utf-8"))
            captured["timeout"] = timeout
            return _FakeResponse(200, json.dumps({"id": "1345678901234567890", "content": "hi"}).encode("utf-8"))

        code, out, err, urlopen = self._run_cli(
            ["send", "--operation", "product-forge", "--channel", "987654321098765432"],
            stdin_bytes="Hello @everyone\nLine 2".encode("utf-8"),
            urlopen_side_effect=fake_urlopen,
        )
        self.assertEqual(code, 0, msg=err)
        self.assertEqual(err, "")
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(captured["url"], "https://discord.com/api/v10/channels/987654321098765432/messages")
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["headers"]["authorization"], f"Bot {secret}")
        self.assertTrue(captured["headers"]["user-agent"].startswith("DiscordBot ("))
        self.assertEqual(captured["headers"]["content-type"], "application/json")
        self.assertEqual(
            captured["body"],
            {"content": "Hello @everyone\nLine 2", "allowed_mentions": {"parse": []}},
        )
        self.assertNotIn("nonce", captured["body"])
        self.assertNotIn("enforce_nonce", captured["body"])
        self.assertNotIn(secret, out)
        self.assertNotIn(secret, err)

        lines = out.strip().splitlines()
        self.assertEqual(len(lines), 1)
        receipt = json.loads(lines[0])
        self.assertEqual(
            receipt,
            {
                "success": True,
                "error": None,
                "status": 200,
                "message_id": "1345678901234567890",
                "retry_after": None,
            },
        )

    def test_send_with_idempotency_key_derives_deterministic_nonce_and_enforces_it(self):
        self._write_token("knowledgeos", json.dumps({"token": "tok-123"}))
        bodies = []

        def fake_urlopen(request, timeout=None):
            bodies.append(json.loads(request.data.decode("utf-8")))
            return _FakeResponse(200, b'{"id": "555"}')

        key = "digest/2026-11-30/very-long-idempotency-key-that-exceeds-twenty-five-characters-한글"
        for _ in range(2):
            code, out, _, _ = self._run_cli(
                ["send", "--operation", "knowledgeos", "--channel", "111222333", "--idempotency-key", key],
                stdin_bytes=b"hello",
                urlopen_side_effect=fake_urlopen,
            )
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(out)["success"])

        self.assertEqual(len(bodies), 2)
        self.assertEqual(bodies[0]["nonce"], bodies[1]["nonce"])
        self.assertLessEqual(len(bodies[0]["nonce"]), 25)
        self.assertTrue(bodies[0]["nonce"].isascii())
        self.assertIs(bodies[0]["enforce_nonce"], True)
        self.assertEqual(bodies[0]["nonce"], self.notify.derive_nonce(key))
        self.assertNotEqual(self.notify.derive_nonce("key-a"), self.notify.derive_nonce("key-b"))

    def test_http_4xx_and_429_return_exit_1_not_delivered_with_retry_after(self):
        secret = "secret-token-xyz"
        self._write_token("knowledgeos", json.dumps({"token": secret}))

        # 429 with JSON retry_after
        err_429 = _http_error(
            429,
            json.dumps({"message": "You are being rate limited.", "retry_after": 1.75, "global": False}).encode(),
            headers={"Retry-After": "2"},
            reason="Too Many Requests",
        )
        code, out, _, urlopen = self._run_cli(
            ["send", "--operation", "knowledgeos", "--channel", "12345"],
            urlopen_side_effect=err_429,
        )
        self.assertEqual(code, 1)
        self.assertEqual(urlopen.call_count, 1)
        receipt = json.loads(out)
        self.assertEqual(receipt["success"], False)
        self.assertEqual(receipt["status"], 429)
        self.assertEqual(receipt["retry_after"], 1.75)
        self.assertIsNone(receipt["message_id"])
        self.assertIn("429", receipt["error"])

        # 429 with non-JSON body falls back to Retry-After header
        err_429_hdr = _http_error(429, b"rate limited", headers={"Retry-After": "12.5"}, reason="Too Many Requests")
        code, out, _, _ = self._run_cli(
            ["send", "--operation", "knowledgeos", "--channel", "12345"],
            urlopen_side_effect=err_429_hdr,
        )
        self.assertEqual(code, 1)
        receipt = json.loads(out)
        self.assertEqual(receipt["status"], 429)
        self.assertEqual(receipt["retry_after"], 12.5)

        # 403 error message containing token gets scrubbed
        err_403 = _http_error(
            403,
            json.dumps({"message": f"Missing Access for {secret}", "code": 50001}).encode(),
            reason="Forbidden",
        )
        code, out, err, _ = self._run_cli(
            ["send", "--operation", "knowledgeos", "--channel", "12345"],
            urlopen_side_effect=err_403,
        )
        self.assertEqual(code, 1)
        self.assertNotIn(secret, out)
        self.assertNotIn(secret, err)
        receipt = json.loads(out)
        self.assertFalse(receipt["success"])
        self.assertEqual(receipt["status"], 403)
        self.assertIsNone(receipt["retry_after"])
        self.assertIn("[REDACTED]", receipt["error"])

    def test_http_5xx_network_errors_and_unparsable_response_return_exit_3_unknown(self):
        secret = "secret-5xx-token"
        self._write_token("knowledgeos", json.dumps({"token": secret}))

        cases = [
            ("500", _http_error(500, b'{"message": "Internal Server Error"}', reason="Internal Server Error"), 500),
            ("503", _http_error(503, b"Service Unavailable", reason="Service Unavailable"), 503),
            ("timeout", TimeoutError("timed out"), None),
            ("urlerror", urllib.error.URLError(f"connection reset {secret}"), None),
            ("remote_disconnected", http.client.RemoteDisconnected("closed"), None),
            ("bad_json_200", _FakeResponse(200, b"not json"), 200),
            ("missing_id_200", _FakeResponse(200, b'{"content": "ok"}'), 200),
            ("non_dict_200", _FakeResponse(200, b"[1, 2, 3]"), 200),
        ]
        for label, side_effect, expected_status in cases:
            with self.subTest(case=label):
                effect = side_effect if isinstance(side_effect, Exception) else (lambda req, timeout=None, r=side_effect: r)
                code, out, err, urlopen = self._run_cli(
                    ["send", "--operation", "knowledgeos", "--channel", "12345"],
                    urlopen_side_effect=effect,
                )
                self.assertEqual(code, 3)
                self.assertEqual(urlopen.call_count, 1)  # never retries
                self.assertNotIn(secret, out)
                self.assertNotIn(secret, err)
                receipt = json.loads(out)
                self.assertFalse(receipt["success"])
                self.assertEqual(receipt["status"], expected_status)
                self.assertIsNone(receipt["message_id"])
                self.assertTrue(receipt["error"])

    def test_invalid_stdin_and_missing_or_malformed_token_return_exit_1_without_network(self):
        # Missing token
        code, out, _, urlopen = self._run_cli(
            ["send", "--operation", "missing-op", "--channel", "12345"],
            stdin_bytes=b"hello",
        )
        self.assertEqual(code, 1)
        urlopen.assert_not_called()
        receipt = json.loads(out)
        self.assertEqual(receipt["success"], False)
        self.assertIsNone(receipt["status"])
        self.assertIn("missing bot token", receipt["error"])

        # Malformed token JSON (never prints contents)
        self._write_token("bad-json", "not-json-secret-value")
        code, out, err, urlopen = self._run_cli(
            ["send", "--operation", "bad-json", "--channel", "12345"],
        )
        self.assertEqual(code, 1)
        urlopen.assert_not_called()
        self.assertNotIn("not-json-secret-value", out)
        self.assertNotIn("not-json-secret-value", err)

        # Empty token value
        self._write_token("empty-tok", '{"token": "   "}')
        code, out, _, urlopen = self._run_cli(
            ["send", "--operation", "empty-tok", "--channel", "12345"],
        )
        self.assertEqual(code, 1)
        urlopen.assert_not_called()

        # Valid token, invalid stdin inputs
        self._write_token("knowledgeos", '{"token": "good-tok"}')
        for label, payload in [
            ("empty", b""),
            ("whitespace", b"   \n\t  "),
            ("too_long", ("x" * 2001).encode("utf-8")),
            ("huge", b"a" * 70000),
            ("invalid_utf8", b"\xff\xfe"),
        ]:
            with self.subTest(payload=label):
                code, out, _, urlopen = self._run_cli(
                    ["send", "--operation", "knowledgeos", "--channel", "12345"],
                    stdin_bytes=payload,
                )
                self.assertEqual(code, 1)
                urlopen.assert_not_called()
                receipt = json.loads(out)
                self.assertFalse(receipt["success"])
                self.assertIsNone(receipt["status"])
                self.assertTrue(receipt["error"])

        # Exactly 2000 Unicode characters succeeds
        code, out, _, urlopen = self._run_cli(
            ["send", "--operation", "knowledgeos", "--channel", "12345"],
            stdin_bytes=("가" * 2000).encode("utf-8"),
            urlopen_side_effect=lambda req, timeout=None: _FakeResponse(200, b'{"id": "2000"}'),
        )
        self.assertEqual(code, 0)
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(json.loads(out)["message_id"], "2000")

    def test_usage_and_validation_errors_return_exit_2(self):
        self._write_token("knowledgeos", '{"token": "tok"}')
        bad_argvs = [
            ["send", "--operation", "KnowledgeOS", "--channel", "12345"],
            ["send", "--operation", "bad_op", "--channel", "12345"],
            ["send", "--operation", "-leading", "--channel", "12345"],
            ["send", "--operation", "trailing-", "--channel", "12345"],
            ["send", "--operation", "double--dash", "--channel", "12345"],
            ["send", "--operation", "1numeric", "--channel", "12345"],
            ["send", "--operation", "op\n", "--channel", "12345"],
            ["send", "--operation", "../escape", "--channel", "12345"],
            ["send", "--operation", "knowledgeos", "--channel", "abc"],
            ["send", "--operation", "knowledgeos", "--channel", "123:456"],
            ["send", "--operation", "knowledgeos", "--channel", "١٢٣"],
            ["send", "--operation", "knowledgeos", "--channel", "123\n"],
            ["send", "--operation", "knowledgeos", "--channel", ""],
            ["send", "--operation", "knowledgeos", "--channel", "12345", "--idempotency-key", ""],
            ["send", "--operation", "knowledgeos", "--channel", "12345", "--idempotency-key", "   "],
            ["send", "--operation", "knowledgeos", "--channel", "12345", "--idempotency-key", "a\nb"],
        ]
        for argv in bad_argvs:
            with self.subTest(argv=argv):
                code, out, err, urlopen = self._run_cli(argv)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertTrue(err)
                urlopen.assert_not_called()

    def test_permission_and_ownership_refusals_return_exit_2_without_printing_token(self):
        secret = "never-print-this-secret"

        # Non-0600 token file (0644, 0640, 0700)
        for bad_mode in (0o644, 0o640, 0o700):
            with self.subTest(token_mode=oct(bad_mode)):
                self._write_token("loose-op", json.dumps({"token": secret}), mode=bad_mode)
                code, out, err, urlopen = self._run_cli(
                    ["send", "--operation", "loose-op", "--channel", "12345"],
                )
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertIn("chmod 600", err)
                self.assertNotIn(secret, out)
                self.assertNotIn(secret, err)
                urlopen.assert_not_called()

        # Symlink token file
        target = self.root / "external-token.json"
        target.write_text(json.dumps({"token": secret}), encoding="utf-8")
        os.chmod(target, 0o600)
        link = self.bots / "linked-op.json"
        os.symlink(target, link)
        code, out, err, urlopen = self._run_cli(
            ["send", "--operation", "linked-op", "--channel", "12345"],
        )
        self.assertEqual(code, 2)
        self.assertIn("symlink", err.lower())
        self.assertNotIn(secret, out)
        self.assertNotIn(secret, err)
        urlopen.assert_not_called()
        link.unlink()

        # Loose bots directory (0755)
        self._write_token("good-op", json.dumps({"token": secret}), mode=0o600)
        os.chmod(self.bots, 0o755)
        try:
            code, out, err, urlopen = self._run_cli(
                ["send", "--operation", "good-op", "--channel", "12345"],
            )
            self.assertEqual(code, 2)
            self.assertIn("chmod 700", err)
            urlopen.assert_not_called()
        finally:
            os.chmod(self.bots, 0o700)

        # Mismatched state ownership marker
        state_marker = self.state / ".host-provision.json"
        original_marker = state_marker.read_text(encoding="utf-8")
        try:
            tampered = json.loads(original_marker)
            tampered["root"] = "/some/other/root"
            state_marker.write_text(json.dumps(tampered), encoding="utf-8")
            code, out, err, urlopen = self._run_cli(["status"])
            self.assertEqual(code, 2)
            self.assertEqual(out, "")
            self.assertIn("ownership differ", err)
            urlopen.assert_not_called()
        finally:
            state_marker.write_text(original_marker, encoding="utf-8")

    def test_status_lists_only_valid_0600_operations_and_never_prints_tokens(self):
        tok_a = "secret-alpha-token"
        tok_b = "secret-beta-token"
        tok_bad = "secret-loose-token"
        self._write_token("alpha", json.dumps({"token": tok_a}), mode=0o600)
        self._write_token("beta-2", json.dumps({"token": tok_b}), mode=0o600)
        self._write_token("loose-op", json.dumps({"token": tok_bad}), mode=0o644)
        self._write_token("broken-json", "{invalid", mode=0o600)
        self._write_token("BadName", json.dumps({"token": "secret-badname"}), mode=0o600)
        os.symlink(self.bots / "alpha.json", self.bots / "symlink-op.json")

        result = subprocess.run(
            [sys.executable, "-B", str(self.script), "status"],
            cwd=self.root,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("- alpha", result.stdout)
        self.assertIn("- beta-2", result.stdout)
        for excluded in ("loose-op", "broken-json", "BadName", "symlink-op"):
            self.assertNotIn(excluded, result.stdout)
            self.assertIn(excluded, result.stderr)
        for secret in (tok_a, tok_b, tok_bad, "secret-badname"):
            self.assertNotIn(secret, result.stdout)
            self.assertNotIn(secret, result.stderr)

    def test_cli_subprocess_exit_codes_for_missing_token_and_ownership_refusal(self):
        missing = subprocess.run(
            [sys.executable, "-B", str(self.script), "send", "--operation", "no-bot", "--channel", "12345"],
            input="hello",
            cwd=self.root,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(missing.returncode, 1)
        self.assertEqual(missing.stderr, "")
        receipt = json.loads(missing.stdout)
        self.assertFalse(receipt["success"])
        self.assertIsNone(receipt["status"])

        self._write_token("loose-sub", '{"token": "sub-secret"}', mode=0o644)
        refused = subprocess.run(
            [sys.executable, "-B", str(self.script), "send", "--operation", "loose-sub", "--channel", "12345"],
            input="hello",
            cwd=self.root,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(refused.returncode, 2)
        self.assertEqual(refused.stdout, "")
        self.assertIn("chmod 600", refused.stderr)
        self.assertNotIn("sub-secret", refused.stderr)


if __name__ == "__main__":
    unittest.main()
