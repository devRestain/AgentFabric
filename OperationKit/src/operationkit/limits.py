"""Parse supplied usage data and gate already-admitted executors. No provider calls."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Literal

__all__ = ["Observation", "Policy", "Decision", "parse_anthropic_oauth_usage",
           "parse_openai_codex_usage", "decide"]


def _utc(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(UTC)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _percent(value: object) -> float | None:
    if type(value) in (int, float) and 0 <= value <= 100:
        return float(value)
    return None


@dataclass(frozen=True)
class Observation:
    provider: str
    window: str
    used_percent: float | None
    resets_at: datetime | None
    observed_at: datetime
    status: Literal["ok", "unknown"]
    source: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "observed_at", _utc(self.observed_at))
        if self.resets_at is not None:
            object.__setattr__(self, "resets_at", _utc(self.resets_at))
        if self.used_percent is not None:
            used = _percent(self.used_percent)
            if used is None:
                raise ValueError("used_percent must be between 0 and 100")
            object.__setattr__(self, "used_percent", used)

    def to_record(self) -> dict[str, str | float | None]:
        return {
            "provider": self.provider, "window": self.window, "used_percent": self.used_percent,
            "resets_at": _iso(self.resets_at), "observed_at": self.observed_at.isoformat(),
            "status": self.status, "source": self.source,
        }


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
    read_reset: Callable[[Mapping[str, object], datetime], datetime | None],
) -> list[Observation]:
    observed_at = _utc(observed_at)
    observations = []
    for name in windows:
        value = payload.get(name) if isinstance(payload, Mapping) else None
        window = value if isinstance(value, Mapping) else {}
        used = _percent(window.get(percent_key))
        reset = read_reset(window, observed_at)
        status = "ok" if used is not None and reset is not None else "unknown"
        observations.append(Observation(provider, name, used, reset, observed_at, status, source))
    return observations


def parse_anthropic_oauth_usage(payload: object, observed_at: datetime) -> list[Observation]:
    """Read both oauth/usage windows; absent or malformed windows are unknown."""
    return _parse_windows(payload, observed_at, "anthropic", "oauth/usage", ("five_hour", "seven_day"),
                          "utilization", _anthropic_reset)


def parse_openai_codex_usage(payload: object, observed_at: datetime) -> list[Observation]:
    """Read wham/usage windows, either extracted or inside the rate_limit object."""
    if isinstance(payload, Mapping) and "rate_limit" in payload:
        payload = payload["rate_limit"]
    return _parse_windows(payload, observed_at, "openai-codex", "wham/usage",
                          ("primary_window", "secondary_window"), "used_percent", _codex_reset)


@dataclass(frozen=True)
class Policy:
    """Provider → window → exclusive ceilings (100% fallback).

    By default, avoid unknown windows and use observations for up to five minutes.
    """

    max_used_percent: Mapping[str, Mapping[str, float]] = field(default_factory=dict)
    default_ceiling: float = 100.0
    unknown: Literal["avoid", "allow"] = "avoid"
    max_age: timedelta = timedelta(minutes=5)

    def __post_init__(self) -> None:
        if self.unknown not in ("avoid", "allow"):
            raise ValueError("unknown must be 'avoid' or 'allow'")
        if self.max_age < timedelta(0):
            raise ValueError("max_age must be nonnegative")
        ceilings = {provider: MappingProxyType(dict(windows)) for provider, windows in self.max_used_percent.items()}
        if _percent(self.default_ceiling) is None or any(
            _percent(ceiling) is None for windows in ceilings.values() for ceiling in windows.values()
        ):
            raise ValueError("percentage ceilings must be between 0 and 100")
        object.__setattr__(self, "max_used_percent", MappingProxyType(ceilings))


@dataclass(frozen=True)
class Decision:
    kind: Literal["allow", "reroute", "wait", "unknown"]
    executor_id: str | None
    wait_until: datetime | None
    reasons: tuple[str, ...]

    def to_record(self) -> dict[str, str | list[str] | None]:
        return {"kind": self.kind, "executor_id": self.executor_id,
                "wait_until": _iso(self.wait_until), "reasons": list(self.reasons)}


def decide(
    policy: Policy,
    observations: Iterable[Observation],
    candidates: Sequence[tuple[str, str]],
    now: datetime,
) -> Decision:
    """Select in candidate order; the caller supplies only already-admitted executors.

    Use the newest reading per provider/window; conflicting newest readings
    and configured but unobserved windows are unknown. A wait predicts the
    earliest recheck that could clear all blockers for a candidate, not
    permission to run. Only allow and reroute select an executor.
    """
    now = _utc(now)
    latest: dict[str, dict[str, Observation]] = {}
    conflicts: set[tuple[str, str]] = set()
    for obs in observations:
        windows = latest.setdefault(obs.provider, {})
        previous = windows.get(obs.window)
        key = (obs.provider, obs.window)
        if previous is None or obs.observed_at > previous.observed_at:
            windows[obs.window] = obs
            conflicts.discard(key)
        elif obs.observed_at == previous.observed_at and (
            (obs.used_percent, obs.resets_at, obs.status) !=
            (previous.used_percent, previous.resets_at, previous.status)
        ):
            conflicts.add(key)

    reasons: list[str] = []
    candidate_resets: list[datetime] = []
    for index, (executor, provider) in enumerate(candidates):
        readings = latest.get(provider, {})
        ceilings = policy.max_used_percent.get(provider, {})
        windows = sorted(readings.keys() | ceilings.keys())
        resets: list[datetime | None] = []
        if not windows:
            reasons.append(f"{executor}/{provider}: no observations ({policy.unknown})")
            if policy.unknown == "avoid":
                resets.append(None)
        for window in windows:
            obs = readings.get(window)
            label = f"{executor}/{provider}/{window}"
            if obs is None or obs.status != "ok" or obs.used_percent is None or (provider, window) in conflicts:
                unknown = "unknown observation"
            elif obs.observed_at > now or now - obs.observed_at > policy.max_age:
                unknown = "future or stale observation"
            else:
                ceiling = ceilings.get(window, policy.default_ceiling)
                if obs.used_percent >= ceiling:
                    reset = obs.resets_at
                    if ceiling == 0 or reset is None or reset <= now:
                        reset = None
                    reason = f"{label}: {obs.used_percent:g}% reached ceiling {ceiling:g}%"
                    reasons.append(reason if reset is not None else f"{reason}; no usable reset")
                    resets.append(reset)
                continue
            reasons.append(f"{label}: {unknown} ({policy.unknown})")
            if policy.unknown == "avoid":
                resets.append(None)
        if not resets:
            return Decision("allow" if index == 0 else "reroute", executor, None, tuple(reasons))
        if None not in resets:
            candidate_resets.append(max(reset for reset in resets if reset is not None))

    if candidate_resets and len(candidate_resets) == len(candidates):
        return Decision("wait", None, min(candidate_resets), tuple(reasons))
    if not candidates:
        reasons.append("no candidates")
    return Decision("unknown", None, None, tuple(reasons))
