"""Observe ProductForge provider usage and gate already-admitted executors."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from typing import Any, TypedDict

from operationkit import limits, usage
from operationkit.canonical import canonical, sha256
from temporalio import activity
from temporalio.common import RetryPolicy

from productforge import executors as registry

# Estimated share of the Antigravity five-hour window one feature draft uses
# (12 finished and 2 unfinished drafts used up one window on 2026-12-28).
DRAFT_SHARE = 10
_ANTHROPIC_CEILING = 95  # exclusive; leaves a 5% reserve
POLICY = limits.Policy(
    # The five-hour reading is required; weekly and other windows are gated if present.
    max_used_percent={"anthropic": {"five_hour": _ANTHROPIC_CEILING}, "antigravity": {"five_hour": 100 - DRAFT_SHARE}},
    default_ceiling=_ANTHROPIC_CEILING,
    unmetered=frozenset({"openai-codex"}),
)
OBSERVE_USAGE_OPTIONS = {
    "start_to_close_timeout": timedelta(seconds=60),
    "retry_policy": RetryPolicy(maximum_attempts=3),  # initial attempt plus two retries
}
_HARNESS_PROVIDERS = {"claude": "anthropic", "antigravity": "antigravity"}
_Executors = Iterable[str] | Mapping[str, str]


class UsageEvidence(TypedDict):
    policy: dict[str, Any]
    decisions: dict[str, dict[str, Any]]


def _provider(ref: str, configured: registry.Registry) -> str:
    harness, model, _ = ref.split(":")
    if harness == "pi":
        provider, sep, _ = configured.harnesses[harness].models.get(model, "").partition("/")
        return provider if sep else "unknown"
    return _HARNESS_PROVIDERS.get(harness, "unknown")


def _observe(provider: str, *, auth_path: Path | None, now: datetime, runner, opener) -> list[limits.Observation]:
    try:
        account_id = None
        if provider == "openai-codex":
            path = auth_path if auth_path is not None else Path.home() / ".pi/agent/auth.json"
            account_id = usage.pi_auth_credentials(path).get(provider, {}).get("account_id")
            if not account_id:
                return []
        result = runner(
            ["pi", "auth", "print-bearer-token", "--provider", provider, "--min-expiry", "10m"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True, timeout=15,
        )
        return usage.observe(provider, access_token=result.stdout.strip(), account_id=account_id, now=now, opener=opener)
    except Exception:
        # The credential and transport boundary can fail with exceptions containing secrets.
        # Neither command output nor upstream exceptions are included in decisions or evidence.
        return []


def _observe_antigravity(*, now: datetime, runner) -> list[limits.Observation]:
    """Read the account's Gemini windows from the CLI; an unreadable answer gives no observation."""
    try:
        result = runner(["agy", "usage", "--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                        check=True, timeout=20)
        [group] = [row for row in json.loads(result.stdout)["command"]["data"]["groups"] if row["name"] == "Gemini Models"]
        rows = {{"5h": "five_hour"}.get(row["window"], row["window"]): row for row in group["buckets"]}
        if not {"five_hour", "weekly"} <= rows.keys():
            return []
        return [limits.Observation("antigravity", window, round(100 * (1 - float(row["remaining_fraction"])), 2),
                                   datetime.fromisoformat(row["reset_time"]) if row.get("reset_time") else None,
                                   now, "ok", "agy-usage") for window, row in rows.items()]
    except Exception:
        return []


def _read(provider: str, *, auth_path: Path | None, now: datetime, runner, opener) -> list[limits.Observation]:
    if provider == "antigravity":
        return _observe_antigravity(now=now, runner=runner)
    return _observe(provider, auth_path=auth_path, now=now, runner=runner, opener=opener)


def _assess(executors: _Executors, *, auth_path: Path | None = None, now: datetime | None = None,
            runner=None, opener=None, configured: registry.Registry | None = None, drafts_ahead: int = 0,
            ) -> tuple[limits.Policy, dict[str, limits.Decision]]:
    if configured is None:
        configured = registry.load_definitions()
    refs = executors if isinstance(executors, Mapping) else {ref: ref for ref in executors}
    providers = {key: _provider(ref, configured) for key, ref in refs.items()}
    observed_at = datetime.now(UTC) if now is None else now
    metered = (POLICY.max_used_percent.keys() & providers.values()) - POLICY.unmetered
    observations = [
        observation
        for provider in sorted(metered)
        for observation in _read(provider, auth_path=auth_path, now=observed_at,
                                 runner=subprocess.run if runner is None else runner, opener=opener)
    ]
    policy = POLICY
    if drafts_ahead:
        room = max(1, 100 - DRAFT_SHARE * (drafts_ahead + 1))  # a zero ceiling reads as unknown
        policy = replace(policy, max_used_percent={**policy.max_used_percent, "antigravity": {"five_hour": room}})
    if "antigravity" in metered and not any(row.provider == "antigravity" for row in observations):
        # Without a reading, start as before: a limit during the turn is still detected and waited out.
        policy = replace(policy, unmetered=policy.unmetered | {"antigravity"})
    decided_at = datetime.now(UTC) if now is None else now
    return policy, {key: limits.decide(policy, observations, [(key, provider)], decided_at)
                    for key, provider in providers.items()}


def decide_for(executors: _Executors, *, auth_path: Path | None = None, now: datetime | None = None,
               runner=None, opener=None) -> dict[str, str]:
    """Return action strings for local executor refs, or for caller keys mapped to refs."""
    return {key: decision.kind for key, decision in
            _assess(executors, auth_path=auth_path, now=now, runner=runner, opener=opener)[1].items()}


async def decide_turn(ref: str, ahead: int) -> limits.Decision:
    """Decide one provider turn just before its launch, leaving room for the turns already `ahead` of it."""
    return (await asyncio.to_thread(_assess, [ref], drafts_ahead=ahead))[1][ref]


def readings(*, auth_path: Path | None = None) -> dict[str, dict[str, dict[str, Any]]]:
    """Current usage per provider for the owner; an empty provider could not be read."""
    now = datetime.now(UTC)
    return {provider: {row.window: {"used_percent": row.used_percent,
                                    "resets_at": row.resets_at.isoformat() if row.resets_at else None}
                       for row in _read(provider, auth_path=auth_path, now=now, runner=subprocess.run, opener=None)}
            for provider in ("anthropic", "openai-codex", "antigravity")}


@activity.defn(name="observe_usage")
async def observe_usage(executors: dict[str, str], auth_path: str | None = None) -> UsageEvidence:
    """Read usage off the worker event loop; the caller owns evidence numbering and storage."""
    policy, decisions = await asyncio.to_thread(_assess, executors, auth_path=Path(auth_path) if auth_path else None)
    return {"policy": policy.to_record(), "decisions": {key: value.to_record() for key, value in decisions.items()}}


def write_evidence(path: Path, evidence: UsageEvidence) -> str:
    """Publish a snapshot at the supplied path; return the selection reference's content_digest."""
    data = canonical(evidence)
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as tmp:
        draft = Path(tmp) / path.name
        draft.write_bytes(data)
        try:
            os.link(draft, path)
        except FileExistsError:
            if path.read_bytes() != data:
                raise
    return "sha256:" + sha256(data)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    show = commands.add_parser("show", help="Print provider usage and decisions for the registered executors")
    show.add_argument("--auth-path", type=Path, help="Explicit pi auth.json path for Codex account metadata")
    args = parser.parse_args(argv)
    configured = registry.load_registry()
    refs = {executor.ref for role in configured.roles.values() for executor in role.executors}
    _, decisions = _assess(sorted(refs), auth_path=args.auth_path, configured=configured)
    print(json.dumps({"usage": readings(auth_path=args.auth_path), "antigravity_percent_per_draft": DRAFT_SHARE,
                      "decisions": {key: decision.kind for key, decision in decisions.items()}}, indent=2))


if __name__ == "__main__":
    main()
