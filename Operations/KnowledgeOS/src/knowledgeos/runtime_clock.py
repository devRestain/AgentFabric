"""Shared suspend-inclusive deadlines and distinguishable runtime boundary failures (stdlib only)."""

from __future__ import annotations

import sys
import time


def awake_clock() -> float:
    """Elapsed seconds including suspend where the OS exposes that clock."""
    if sys.platform.startswith("linux"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    if sys.platform == "darwin":
        # Python's monotonic() uses mach_absolute_time on Darwin; CLOCK_MONOTONIC includes sleep.
        return time.clock_gettime(time.CLOCK_MONOTONIC)
    return time.monotonic()


def suspended_seconds() -> float:
    """Total seconds this host has spent suspended since boot; 0.0 where the OS cannot tell."""
    if sys.platform.startswith("linux"):
        return time.clock_gettime(time.CLOCK_BOOTTIME) - time.clock_gettime(time.CLOCK_MONOTONIC)
    if sys.platform == "darwin":
        return time.clock_gettime(time.CLOCK_MONOTONIC) - time.monotonic()
    return 0.0


class Cancelled(Exception):
    """The Owner observed a cancellation for this Work."""


class DispatchFenced(RuntimeError):
    """The current generation's Activity may no longer dispatch or commit."""


class PhaseStillRunning(RuntimeError):
    """Recovery has not acquired the original dispatch's lock; no recovery intent was written."""
