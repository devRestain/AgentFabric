import io
import json
import tempfile
import traceback
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

from operationkit.limits import Observation
from operationkit.usage import (
    UsageUnavailable,
    fetch_anthropic_oauth_usage,
    fetch_openai_codex_usage,
    observe,
    pi_auth_credentials,
)


TOKEN = "fake-secret-bearer"
NOW = datetime(2026, 12, 11, 8, tzinfo=UTC)


def opener_for(payload, *, status=200):
    body = io.BytesIO(payload if isinstance(payload, bytes) else json.dumps(payload).encode())
    body.status = status
    return Mock(return_value=body)


class UsageTests(unittest.TestCase):
    def test_anthropic_request(self):
        payload = {"five_hour": {"utilization": 63}}
        opener = opener_for(payload)
        self.assertEqual(fetch_anthropic_oauth_usage(TOKEN, timeout=7, opener=opener), payload)
        self.assert_request(opener, "https://api.anthropic.com/api/oauth/usage", 7, {
            "authorization": f"Bearer {TOKEN}", "anthropic-beta": "oauth-2025-04-20", "user-agent": "claude-cli",
        })

    def test_codex_request(self):
        payload = {"rate_limit": {"primary_window": {"used_percent": 21}}}
        opener = opener_for(payload)
        self.assertEqual(fetch_openai_codex_usage(TOKEN, "account", opener=opener), payload)
        self.assert_request(opener, "https://chatgpt.com/backend-api/wham/usage", 15, {
            "authorization": f"Bearer {TOKEN}", "chatgpt-account-id": "account", "user-agent": "codex-cli",
        })

    def assert_request(self, opener, url, timeout, headers):
        opener.assert_called_once()
        request, = opener.call_args.args
        self.assertEqual(opener.call_args.kwargs, {"timeout": timeout})
        self.assertEqual((request.full_url, request.get_method(), request.data), (url, "GET", None))
        self.assertEqual({key.lower(): value for key, value in request.header_items()}, headers)
        self.assertTrue(opener.return_value.closed)

    def test_observe_anthropic_windows(self):
        opener = opener_for({"five_hour": {"utilization": 63, "resets_at": "2026-12-11T09:00:00Z"},
                             "seven_day": None})
        self.assertEqual(observe("anthropic", access_token=TOKEN, now=NOW, opener=opener), [
            Observation("anthropic", "five_hour", 63, NOW + timedelta(hours=1), NOW, "ok", "oauth/usage"),
        ])

    def test_observe_codex_flat_and_wrapped_windows_and_denial(self):
        window = {"primary_window": {"used_percent": 21, "reset_after_seconds": 60}}
        for payload in (window, {"rate_limit": window}, {"rate_limit": window, "allowed": False}):
            with self.subTest(payload=payload):
                expected = [Observation("openai-codex", "primary_window", 21, NOW + timedelta(minutes=1),
                                        NOW, "ok", "wham/usage")]
                if payload.get("allowed") is False:
                    expected.append(Observation("openai-codex", "rate_limit", None, NOW + timedelta(minutes=1),
                                                NOW, "ok", "wham/usage", limit_reached=True))
                self.assertEqual(observe("openai-codex", access_token=TOKEN, account_id="account", now=NOW,
                                         opener=opener_for(payload)), expected)

    def test_transport_and_http_failures_are_sanitized_and_not_retried(self):
        error_body = io.BytesIO(TOKEN.encode())
        for failure in (TimeoutError(TOKEN), URLError(TOKEN), HTTPError("https://example.test", 401, TOKEN, {}, error_body)):
            with self.subTest(kind=type(failure).__name__):
                opener = Mock(side_effect=failure)
                self.assert_unavailable(lambda: observe("anthropic", access_token=TOKEN, opener=opener))
                opener.assert_called_once()
        self.assertTrue(error_body.closed)
        for status in (302, 503):
            self.assert_unavailable(lambda: fetch_anthropic_oauth_usage(
                TOKEN, opener=opener_for({"five_hour": {"utilization": 0}}, status=status)))

    def test_invalid_json_and_shapes_fail_closed(self):
        for payload in (TOKEN.encode(), [], {}, {"error": TOKEN}, {"five_hour": {"utilization": TOKEN}},
                        {"five_hour": [], "seven_day": {"utilization": 0}},
                        {"five_hour": {"utilization": 0}, "allowed": TOKEN},
                        b'{"five_hour": {"utilization": 0}, "extra": NaN}'):
            with self.subTest(payload=payload):
                self.assert_unavailable(lambda: observe("anthropic", access_token=TOKEN, opener=opener_for(payload)))
        self.assert_unavailable(lambda: observe("openai-codex", access_token=TOKEN, account_id="account",
                                                opener=opener_for({"rate_limit": [], "allowed": False})))

    def test_invalid_request_does_not_call_opener(self):
        opener = Mock()
        self.assert_unavailable(lambda: observe(TOKEN, access_token=TOKEN, opener=opener))
        self.assert_unavailable(lambda: observe("openai-codex", access_token=TOKEN, opener=opener))
        self.assert_unavailable(lambda: fetch_anthropic_oauth_usage(TOKEN + "\n", opener=opener))
        opener.assert_not_called()

    def assert_unavailable(self, call):
        with self.assertRaises(UsageUnavailable) as caught:
            call()
        self.assertNotIn(TOKEN, str(caught.exception))
        self.assertNotIn(TOKEN, "".join(traceback.format_exception(caught.exception)))

    def test_explicit_pi_auth_file_only_returns_access_fields(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "auth.json"
            path.write_text(json.dumps({
                "anthropic": {"type": "oauth", "access": TOKEN, "refresh": "unused", "expires": 1234},
                "openai-codex": {"type": "oauth", "access": "codex-token", "refresh": "unused", "accountId": "account"},
                "other": {"access": "other-token"},
            }), encoding="utf-8")
            self.assertEqual(pi_auth_credentials(path), {
                "anthropic": {"access_token": TOKEN, "expires": 1234},
                "openai-codex": {"access_token": "codex-token", "account_id": "account"},
            })
            path.write_text('{"anthropic": {"type": "api_key", "key": "unused"}}', encoding="utf-8")
            self.assertEqual(pi_auth_credentials(path), {})
            path.write_text(TOKEN, encoding="utf-8")
            self.assert_unavailable(lambda: pi_auth_credentials(path))
