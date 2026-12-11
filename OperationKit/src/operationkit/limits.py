"""Parse supplied usage data and gate already-admitted executors. No provider calls."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from math import isfinite
from types import MappingProxyType
from typing import Any, Literal

from .canonical import canonical

__all__ = ["Observation", "Policy", "Decision", "parse_anthropic_oauth_usage",
           "parse_openai_codex_usage", "decide"]


def _utc(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(UTC)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _percent(value: object) -> float | None:
    if type(value) in (int, float) and value >= 0:
        try:
            if isfinite(value):
                return float(value) or 0.0
        except OverflowError:
            pass
    return None


def _limit_reached(payload: Mapping[str, object]) -> bool:
    return payload.get("allowed") is False or payload.get("limit_reached") is True


@dataclass(frozen=True)
class Observation:
    provider: str
    window: str
    used_percent: float | None
    resets_at: datetime | None
    observed_at: datetime
    status: Literal["ok", "unknown"]
    source: str
    limit_reached: bool = False

    def __post_init__(self) -> None:
        if type(self.limit_reached) is not bool:
            raise ValueError("limit_reached must be a boolean")
        object.__setattr__(self, "observed_at", _utc(self.observed_at))
        if self.resets_at is not None:
            object.__setattr__(self, "resets_at", _utc(self.resets_at))
        if self.used_percent is not None:
            used = _percent(self.used_percent)
            if used is None:
                raise ValueError("used_percent must be finite and nonnegative")
            object.__setattr__(self, "used_percent", used)

    def to_record(self) -> dict[str, str | float | bool | None]:
        return {
            "provider": self.provider, "window": self.window, "used_percent": self.used_percent,
            "resets_at": _iso(self.resets_at), "observed_at": self.observed_at.isoformat(),
            "status": self.status, "source": self.source, "limit_reached": self.limit_reached,
        }

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> Observation:
        reset = record["resets_at"]
        return cls(record["provider"], record["window"], record["used_percent"],
                   datetime.fromisoformat(reset) if reset is not None else None,
                   datetime.fromisoformat(record["observed_at"]), record["status"],
                   record["source"], record.get("limit_reached", False))


def _anthropic_reset(window: Mapping[str, object], _observed_at: datetime) -> datetime | None:
    value = window.get("resets_at")
    if isinstance(value, str):
        try:
            return _utc(datetime.fromisoformat(value))
        except (ValueError, OverflowError):
            return None
    return None


def _codex_reset(window: Mapping[str, object], observed_at: datetime) -> datetime | None:
    epoch = window.get("reset_at")
    try:
        if epoch is not None:
            if type(epoch) in (int, float) and epoch >= 0:
                # Use epoch arithmetic without relying on a platform time conversion.
                return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=epoch)
        else:
            delay = window.get("reset_after_seconds")
            if type(delay) in (int, float) and delay >= 0:
                return observed_at + timedelta(seconds=delay)
    except (ValueError, OverflowError):
        return None
    return None


def _parse_windows(
    payload: object,
    observed_at: datetime,
    provider: str,
    source: str,
    windows: tuple[str, ...],
    percent_key: str,
    reset_keys: tuple[str, ...],
    read_reset: Callable[[Mapping[str, object], datetime], datetime | None],
    *,
    envelope: Mapping[str, object] | None = None,
) -> list[Observation]:
    observed_at = _utc(observed_at)
    data = payload if isinstance(payload, Mapping) else {}
    extra = sorted(name for name, value in data.items() if isinstance(name, str) and name not in windows
                   and isinstance(value, Mapping) and value.get(percent_key) is not None
                   and any(key in value for key in reset_keys))
    observations = []
    for name in (*windows, *extra):
        value = data.get(name)
        if value is None:
            continue
        window = value if isinstance(value, Mapping) else {}
        used = _percent(window.get(percent_key))
        reset = read_reset(window, observed_at)
        reached = _limit_reached(window)
        status = "ok" if used is not None or reached else "unknown"
        observations.append(Observation(provider, name, used, reset, observed_at, status, source, reached))
    if _limit_reached(data) or (envelope is not None and _limit_reached(envelope)):
        # A provider-wide denial doesn't identify a window. Preserve the raw
        # window readings and use their resets only to schedule a recheck.
        reset = read_reset(data, observed_at)
        if reset is None and envelope is not None:
            reset = read_reset(envelope, observed_at)
        if reset is None:
            reset = min((obs.resets_at for obs in observations if obs.status == "ok"
                         and obs.resets_at is not None and obs.resets_at > observed_at), default=None)
        observations.append(Observation(provider, "rate_limit", None, reset, observed_at, "ok", source, True))
    return observations or [Observation(provider, name, None, None, observed_at, "unknown", source)
                            for name in windows]


def parse_anthropic_oauth_usage(payload: object, observed_at: datetime) -> list[Observation]:
    """Read oauth/usage windows; null or omitted windows are absent."""
    return _parse_windows(payload, observed_at, "anthropic", "oauth/usage", ("five_hour", "seven_day"),
                          "utilization", ("resets_at",), _anthropic_reset)


def parse_openai_codex_usage(payload: object, observed_at: datetime) -> list[Observation]:
    """Read wham/usage windows, either extracted or inside the rate_limit object."""
    envelope = payload if isinstance(payload, Mapping) and "rate_limit" in payload else None
    return _parse_windows(envelope["rate_limit"] if envelope is not None else payload, observed_at,
                          "openai-codex", "wham/usage", ("primary_window", "secondary_window"),
                          "used_percent", ("reset_at", "reset_after_seconds"), _codex_reset, envelope=envelope)


@dataclass(frozen=True)
class Policy:
    """Provider → window → exclusive ceilings (100% fallback).

    Readings expire after five minutes by default. Explicitly unmetered
    providers need no observation; the caller handles limit errors from
    them reactively by waiting or rerouting.
    """

    max_used_percent: Mapping[str, Mapping[str, float]] = field(default_factory=dict)
    default_ceiling: float = 100.0
    max_age: timedelta = timedelta(minutes=5)
    unmetered: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if self.max_age < timedelta(0):
            raise ValueError("max_age must be nonnegative")
        if isinstance(self.unmetered, str):
            raise ValueError("unmetered must be a collection of provider names")
        providers = frozenset(self.unmetered)
        if not all(isinstance(provider, str) and provider for provider in providers):
            raise ValueError("unmetered providers must have nonempty names")
        object.__setattr__(self, "unmetered", providers)

        def ceiling(value: float) -> float:
            percent = _percent(value)
            if percent is None or percent > 100:
                raise ValueError("percentage ceilings must be between 0 and 100")
            return percent

        object.__setattr__(self, "default_ceiling", ceiling(self.default_ceiling))
        ceilings = {provider: MappingProxyType({name: ceiling(value) for name, value in windows.items()})
                    for provider, windows in self.max_used_percent.items()}
        object.__setattr__(self, "max_used_percent", MappingProxyType(ceilings))

    def to_record(self) -> dict[str, object]:
        return {
            "max_used_percent": {provider: dict(sorted(windows.items()))
                                 for provider, windows in sorted(self.max_used_percent.items())},
            "default_ceiling": self.default_ceiling,
            "max_age_microseconds": self.max_age // timedelta(microseconds=1),
            "unmetered": sorted(self.unmetered),
        }

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> Policy:
        return cls(max_used_percent=record["max_used_percent"], default_ceiling=record["default_ceiling"],
                   max_age=timedelta(microseconds=record["max_age_microseconds"]),
                   unmetered=record["unmetered"])


@dataclass(frozen=True)
class Decision:
    kind: Literal["allow", "reroute", "wait", "unknown"]
    executor_id: str | None
    wait_until: datetime | None
    reasons: tuple[str, ...]
    decided_at: datetime
    observations: tuple[Observation, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "decided_at", _utc(self.decided_at))
        if self.wait_until is not None:
            object.__setattr__(self, "wait_until", _utc(self.wait_until))
        object.__setattr__(self, "observations", tuple(sorted(set(self.observations),
                                                             key=lambda obs: canonical(obs.to_record()))))

    def to_record(self) -> dict[str, object]:
        return {"kind": self.kind, "executor_id": self.executor_id,
                "wait_until": _iso(self.wait_until), "reasons": list(self.reasons),
                "decided_at": self.decided_at.isoformat(),
                "observations": [obs.to_record() for obs in self.observations]}

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> Decision:
        wait = record["wait_until"]
        return cls(record["kind"], record["executor_id"], datetime.fromisoformat(wait) if wait is not None else None,
                   tuple(record["reasons"]), datetime.fromisoformat(record["decided_at"]),
                   tuple(Observation.from_record(obs) for obs in record["observations"]))


def decide(
    policy: Policy,
    observations: Iterable[Observation],
    candidates: Sequence[tuple[str, str]],
    now: datetime,
) -> Decision:
    """Select in candidate order; the caller supplies only already-admitted executors.

    Use only windows at each provider's newest observed_at; conflicting readings
    for a window and configured windows missing from that read are unknown. A
    wait gives the earliest recheck after all known resets for any candidate,
    even if other blockers are unknown. Only allow and reroute select an executor.
    """
    now = _utc(now)
    latest: dict[str, tuple[datetime, dict[str, list[Observation]]]] = {}
    for obs in observations:
        read = latest.get(obs.provider)
        if read is None or obs.observed_at > read[0]:
            read = latest[obs.provider] = (obs.observed_at, {})
        if obs.observed_at == read[0]:
            read[1].setdefault(obs.window, []).append(obs)

    reasons: list[str] = []
    used: set[Observation] = set()
    candidate_resets: list[datetime] = []

    def result(kind: Literal["allow", "reroute", "wait", "unknown"], executor: str | None = None,
               wait_until: datetime | None = None) -> Decision:
        return Decision(kind, executor, wait_until, tuple(reasons), now, tuple(used))

    for index, (executor, provider) in enumerate(candidates):
        selection = "allow" if index == 0 else "reroute"
        if provider in policy.unmetered:
            reasons.append(f"{executor}/{provider}: declared unmetered")
            return result(selection, executor)
        readings = latest[provider][1] if provider in latest else {}
        ceilings = policy.max_used_percent.get(provider, {})
        windows = sorted(readings.keys() | ceilings.keys())
        if not windows:
            reasons.append(f"{executor}/{provider}: no observations")
            continue
        blocked = False
        resets: list[datetime] = []
        for window in windows:
            newest = readings.get(window, [])
            used.update(newest)
            obs = newest[0] if newest else None
            label = f"{executor}/{provider}/{window}"
            if obs is None or obs.status != "ok" or (obs.used_percent is None and not obs.limit_reached) or any(
                (other.used_percent, other.resets_at, other.status, other.limit_reached) !=
                (obs.used_percent, obs.resets_at, obs.status, obs.limit_reached) for other in newest[1:]
            ):
                reasons.append(f"{label}: unknown observation")
            elif obs.observed_at > now or now - obs.observed_at > policy.max_age:
                reasons.append(f"{label}: future or stale observation")
            else:
                ceiling = ceilings.get(window, policy.default_ceiling)
                if obs.limit_reached:
                    reason = f"{label}: provider reported limit reached"
                elif obs.used_percent is not None and obs.used_percent >= ceiling:
                    reason = f"{label}: {obs.used_percent:g}% reached ceiling {ceiling:g}%"
                else:
                    continue
                if ceiling != 0 and obs.resets_at is not None and obs.resets_at > now:
                    resets.append(obs.resets_at)
                    reasons.append(reason)
                else:
                    reasons.append(f"{reason}; no usable reset")
            blocked = True
        if not blocked:
            return result(selection, executor)
        if resets:
            candidate_resets.append(max(resets))

    if candidate_resets:
        return result("wait", wait_until=min(candidate_resets))
    if not candidates:
        reasons.append("no candidates")
    return result("unknown")
