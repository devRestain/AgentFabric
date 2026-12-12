"""Observe ProductForge provider usage and gate already-admitted executors."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Iterable, Mapping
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

_ANTHROPIC_CEILING = 95  # exclusive; leaves a 5% reserve
POLICY = limits.Policy(
    # The five-hour reading is required; weekly and other windows are gated if present.
    max_used_percent={"anthropic": {"five_hour": _ANTHROPIC_CEILING}},
    default_ceiling=_ANTHROPIC_CEILING,
    unmetered=frozenset({"openai-codex", "antigravity"}),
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


def _assess(executors: _Executors, *, auth_path: Path | None = None, now: datetime | None = None,
            runner=None, opener=None, configured: registry.Registry | None = None) -> dict[str, limits.Decision]:
    if configured is None:
        configured = registry.load_definitions()
    refs = executors if isinstance(executors, Mapping) else {ref: ref for ref in executors}
    providers = {key: _provider(ref, configured) for key, ref in refs.items()}
    observed_at = datetime.now(UTC) if now is None else now
    metered = (POLICY.max_used_percent.keys() & providers.values()) - POLICY.unmetered
    observations = [
        observation
        for provider in sorted(metered)
        for observation in _observe(provider, auth_path=auth_path, now=observed_at,
                                    runner=subprocess.run if runner is None else runner, opener=opener)
    ]
    decided_at = datetime.now(UTC) if now is None else now
    return {key: limits.decide(POLICY, observations, [(key, provider)], decided_at)
            for key, provider in providers.items()}


def decide_for(executors: _Executors, *, auth_path: Path | None = None, now: datetime | None = None,
               runner=None, opener=None) -> dict[str, str]:
    """Return action strings for local executor refs, or for caller keys mapped to refs."""
    return {key: decision.kind for key, decision in
            _assess(executors, auth_path=auth_path, now=now, runner=runner, opener=opener).items()}


@activity.defn(name="observe_usage")
async def observe_usage(executors: dict[str, str], auth_path: str | None = None) -> UsageEvidence:
    """Read usage off the worker event loop; the caller owns evidence numbering and storage."""
    decisions = await asyncio.to_thread(_assess, executors, auth_path=Path(auth_path) if auth_path else None)
    return {"policy": POLICY.to_record(), "decisions": {key: value.to_record() for key, value in decisions.items()}}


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
    show = commands.add_parser("show", help="Print decisions for the registered executors")
    show.add_argument("--auth-path", type=Path, help="Explicit pi auth.json path for Codex account metadata")
    args = parser.parse_args(argv)
    configured = registry.load_registry()
    refs = {executor.ref for role in configured.roles.values() for executor in role.executors}
    decisions = _assess(sorted(refs), auth_path=args.auth_path, configured=configured)
    print(json.dumps({key: decision.kind for key, decision in decisions.items()}, indent=2))


if __name__ == "__main__":
    main()
