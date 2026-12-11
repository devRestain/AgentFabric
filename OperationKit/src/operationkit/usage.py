"""Read provider usage with caller-supplied credentials, without retrying or refreshing.

Both endpoints are undocumented and may change. Callers can obtain a fresh
bearer token with `pi auth print-bearer-token --provider <p>` instead of reading
an explicit pi auth file. Treat UsageUnavailable as unknown, not available.
"""

from __future__ import annotations

import json
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import limits

__all__ = ["UsageUnavailable", "fetch_anthropic_oauth_usage", "fetch_openai_codex_usage",
           "observe", "pi_auth_credentials"]


class UsageUnavailable(Exception):
    """No usable provider usage could be obtained."""


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward a bearer token to a redirect target.


def _header_value(value: object) -> bool:
    return isinstance(value, str) and bool(value) and all("!" <= char <= "~" for char in value)


def _reject_constant(_value: str) -> None:
    raise ValueError("non-JSON number")


def _fetch(url: str, access_token: str, headers: dict[str, str], *, timeout: float, opener) -> dict:
    if not _header_value(access_token):
        raise UsageUnavailable("A valid access token is required")
    try:
        request = Request(url, headers={"Authorization": f"Bearer {access_token}", **headers}, method="GET")
        open_request = build_opener(_NoRedirects()).open if opener is None else opener
        with open_request(request, timeout=timeout) as response:
            if not 200 <= getattr(response, "status", 200) < 300:
                raise ValueError("unsuccessful HTTP status")
            payload = json.load(response, parse_constant=_reject_constant)
        if isinstance(payload, dict):
            return payload
    except HTTPError as error:
        # Finish closing the error response rather than leave it to finalization.
        with suppress(Exception):
            error.close()
    except Exception:
        pass
    # Transport and decoder exceptions may contain request headers or body.
    raise UsageUnavailable("Provider usage request failed or returned an invalid response")


def fetch_anthropic_oauth_usage(access_token: str, *, timeout: float = 15, opener=None) -> dict:
    """GET Anthropic usage JSON. An injected opener is a urlopen-like callable."""
    return _fetch("https://api.anthropic.com/api/oauth/usage", access_token,
                  {"anthropic-beta": "oauth-2025-04-20", "User-Agent": "claude-cli"},
                  timeout=timeout, opener=opener)


def fetch_openai_codex_usage(access_token: str, account_id: str, *, timeout: float = 15, opener=None) -> dict:
    """GET Codex usage JSON. An injected opener is a urlopen-like callable."""
    if not _header_value(account_id):
        raise UsageUnavailable("A valid Codex account ID is required")
    return _fetch("https://chatgpt.com/backend-api/wham/usage", access_token,
                  {"ChatGPT-Account-Id": account_id, "User-Agent": "codex-cli"},
                  timeout=timeout, opener=opener)


def _usage_flags_valid(record: dict) -> bool:
    return all(key not in record or type(record[key]) is bool for key in ("allowed", "limit_reached"))


def observe(provider: str, *, access_token: str, account_id: str | None = None,
            now: datetime | None = None, opener=None) -> list[limits.Observation]:
    """Fetch and parse usage; raise UsageUnavailable for missing or malformed readings."""
    if provider == "anthropic":
        payload = fetch_anthropic_oauth_usage(access_token, opener=opener)
        data = payload
        parse = limits.parse_anthropic_oauth_usage
    elif provider == "openai-codex":
        payload = fetch_openai_codex_usage(access_token, account_id or "", opener=opener)
        data = payload.get("rate_limit", payload)
        parse = limits.parse_openai_codex_usage
    else:
        raise UsageUnavailable("Unsupported usage provider")

    if not isinstance(data, dict) or not all(
        _usage_flags_valid(record) for record in (payload, data, *data.values()) if isinstance(record, dict)
    ):
        raise UsageUnavailable("Invalid provider usage response shape")
    try:
        observations = parse(payload, datetime.now(UTC) if now is None else now)
        if observations and all(obs.status == "ok" for obs in observations):
            return observations
    except (TypeError, ValueError, OverflowError, AttributeError):
        pass
    raise UsageUnavailable("No usable provider usage observations")


def pi_auth_credentials(path: str | Path) -> dict[str, dict]:
    """Read access credentials from an explicit pi auth.json without returning refresh tokens.

    Omit missing providers and do not refresh or check token expiry. The caller
    decides whether and how to obtain fresh credentials.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise UsageUnavailable("Could not read pi auth credentials")
    credentials = {}
    for provider in ("anthropic", "openai-codex"):
        record = data.get(provider)
        if not isinstance(record, dict) or not _header_value(record.get("access")):
            continue
        fields = {"access_token": record["access"]}
        if _header_value(record.get("accountId")):
            fields["account_id"] = record["accountId"]
        if type(record.get("expires")) is int:
            fields["expires"] = record["expires"]
        credentials[provider] = fields
    return credentials
