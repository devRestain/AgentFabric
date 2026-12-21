"""Compose the common Experience sender for ProductForge Work."""
from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from time import monotonic
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker, ValidationError
from operationkit.experience import Alert, Notify, Sender, Settings

from productforge import config, work_records
from productforge.experience_sources import ProductForgeAdapter, WorkCollected
from productforge.models import OPERATION_ID, NotifyInput

_RFC3339 = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                      r"(?:\.[0-9]+)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])")
_FORMATS = FormatChecker()


@_FORMATS.checks("date-time", raises=ValueError)
def _valid_date_time(value: Any) -> bool:
    # jsonschema's built-in date-time checker needs an optional dependency not in our lock.
    if not isinstance(value, str):
        return True
    value = value.upper()
    if not _RFC3339.fullmatch(value):
        return False
    datetime.fromisoformat(value)
    return True


def _validate(schema: dict, record: Any) -> None:
    try:
        Draft202012Validator(schema, format_checker=_FORMATS).validate(record)
    except ValidationError:
        raise ValueError("mailbox schema rejected record") from None


def _notify(alert: Alert, *, root: Path, deadline: float) -> bool:
    if monotonic() >= deadline:
        return False
    from productforge import notify

    kind = alert.incident_id.removeprefix("experience.").partition(".")[0]
    notice = NotifyInput(notice_id=alert.incident_id, workflow_id="experience", node="experience",
                         round=alert.consecutive_failures, phase="end",
                         status=kind if kind in {"config", "capture"} else "delivery", task=alert.code)
    outcome = asyncio.run(notify.deliver_notice(notice, root=root, deadline=deadline))
    return outcome["outcome"] == "delivered"


def _notice_callback(root: Path) -> Notify:
    # Kit passes one final deadline for all callbacks in a trigger, potentially
    # while most of the transport window is still unused. Share a conservative
    # notice budget no larger than the reserve at Kit's minimum 10 s trigger.
    trigger_deadline = notice_deadline = 0.0

    def deliver(alert: Alert, *, deadline: float) -> bool:
        nonlocal trigger_deadline, notice_deadline
        if trigger_deadline != deadline:
            trigger_deadline = deadline
            notice_deadline = min(deadline, monotonic() + 10 / 3)
        return _notify(alert, root=root, deadline=notice_deadline)

    return deliver


def sender(root: Path | None = None) -> Sender[WorkCollected]:
    """Compose without opening a binding, State, Core records or transport."""
    root = config.repo_root() if root is None else root
    settings = Settings(
        operation_id=OPERATION_ID, state_dir=config.state_root(root) / "experience",
        policy_path=root / "Operations/ProductForge/config/experience-redaction.json",
        load_core=partial(work_records.load_core, root), validate=_validate, clock=lambda: datetime.now(UTC),
    )
    return Sender(settings, ProductForgeAdapter(root), _notice_callback(root))
