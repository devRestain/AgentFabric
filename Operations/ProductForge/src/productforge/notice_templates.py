"""Validate and render owner-editable Korean notice templates without delivery effects."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from string import Template
from typing import Any

from operationkit.notify import render_notice

from productforge.models import NotifyInput

TEMPLATE_PATH = Path(__file__).resolve().parents[2] / "config" / "notice-templates.ko.json"
BASIC_FIELDS = frozenset({"project", "task", "round", "status", "verdict", "workflow_id"})
FACT_FIELDS = frozenset({
    "open_high_issues", "questions", "commit", "findings", "digest", "gate_failures",
    "budget", "step", "steps", "elapsed_min", "level",
    "segment", "tasks_done", "tasks_total", "checks_passed", "checks_total",
    "ac_met", "ac_total", "conflicts",
})
ALLOWED_FIELDS = BASIC_FIELDS | FACT_FIELDS | {"bar", "summary", "elapsed", "level_label"}
ELAPSED_FORMS = {"under_minute": frozenset(), "minutes": frozenset({"minutes"}),
                 "hours": frozenset({"hours", "minutes"})}
EMERGENCY_DEFAULT = "📌 ${project}/${task} 라운드 ${round} · ${status}"
logger = logging.getLogger(__name__)


def load_templates(path: Path | None = None) -> dict[str, Any]:
    """Load and strictly validate template shape and string.Template placeholders."""
    data = json.loads((path if path is not None else TEMPLATE_PATH).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) != {"version", "labels", "templates", "progress", "elapsed", "muted"}:
        raise ValueError("notice templates must contain version, labels, templates, progress, elapsed and muted")
    if type(data["version"]) is not int or data["version"] != 1:
        raise ValueError("unsupported notice template version")
    progress = data["progress"]
    if not isinstance(progress, dict) or set(progress) != {"done", "todo"} or any(
        not isinstance(value, str) or len(value) != 1 or value.isspace()
        for value in progress.values()
    ) or progress["done"] == progress["todo"]:
        raise ValueError("progress must contain distinct single-character done and todo markers")
    elapsed = data["elapsed"]
    if not isinstance(elapsed, dict) or set(elapsed) != set(ELAPSED_FORMS):
        raise ValueError("elapsed must contain under_minute, minutes and hours forms")
    for name, fields in ELAPSED_FORMS.items():
        form = elapsed[name]
        if not isinstance(form, str) or not form.strip():
            raise ValueError("elapsed forms must be non-empty strings")
        template = Template(form)
        if not template.is_valid() or set(template.get_identifiers()) != fields:
            raise ValueError(f"elapsed {name} must use exactly {sorted(fields)}")
    labels = data["labels"]
    if not isinstance(labels, dict) or set(labels) not in ({"status", "verdict"}, {"status", "verdict", "level"}):
        raise ValueError("labels must contain status and verdict maps")
    for mapping in labels.values():
        if not isinstance(mapping, dict) or any(
            not isinstance(key, str) or not isinstance(value, str) or not value.strip()
            for key, value in mapping.items()
        ):
            raise ValueError("labels must map strings to non-empty strings")
    templates = data["templates"]
    if not isinstance(templates, dict) or "default" not in templates:
        raise ValueError("templates must include default")
    for key, value in templates.items():
        if not isinstance(key, str) or not key.strip() or not isinstance(value, str) or not value.strip():
            raise ValueError("template keys and text must be non-empty strings")
        template = Template(value)
        if not template.is_valid() or not set(template.get_identifiers()) <= ALLOWED_FIELDS:
            raise ValueError(f"invalid or unsupported placeholder in {key}")
        if key == "default" and not set(template.get_identifiers()) <= BASIC_FIELDS:
            raise ValueError("default template may use only basic fields")
    muted = data["muted"]
    if not isinstance(muted, list) or any(
        not isinstance(key, str) or not key.strip() or key == "default" for key in muted
    ) or len(set(muted)) != len(muted):
        raise ValueError("muted must list distinct event keys other than default")
    return data


def is_muted(notice: NotifyInput) -> bool:
    """True when the owner listed this event (`<node>.<phase>[.<status>]`) under muted.

    A configuration error never mutes: the notice is sent through render's fallback.
    """
    try:
        muted = set(load_templates()["muted"])
    except Exception as exc:
        logger.warning("Notice mute check skipped notice_id=%s: %s", notice.notice_id, exc)
        return False
    event = f"{notice.node}.{notice.phase}"
    return event in muted or f"{event}.{notice.status}" in muted


def render(notice: NotifyInput) -> str:
    """Render known event facts; malformed configuration or missing facts use default.

    Detail stays in the outbox; only the explicit summary is displayed at end.
    Facts cannot override basic fields or add
    arbitrary placeholders. Configuration is reloaded so owner edits take effect.
    """
    basic = {
        "project": notice.project,
        "task": notice.task,
        "round": notice.round,
        "status": notice.status,
        "verdict": notice.verdict,
        "workflow_id": notice.workflow_id,
    }
    fallback = EMERGENCY_DEFAULT
    try:
        data = load_templates()
        for name in ("status", "verdict"):
            basic[name] = data["labels"][name].get(basic[name], basic[name])
        templates = data["templates"]
        fallback = templates["default"]
        event = f"{notice.node}.{notice.phase}"
        key = next((key for key in (f"{event}.{notice.status}", event) if key in templates), None)
        if key is None:
            raise KeyError(f"no template for {event}.{notice.status}")
        facts = {name: notice.facts[name] for name in FACT_FIELDS if name in notice.facts}
        template = templates[key]
        summary = " ".join(notice.summary.split()) if notice.phase == "end" else ""
        if len(summary) > 200:
            summary = summary[:199] + "…"
        values = {**facts, **basic, "summary": summary}
        values["level_label"] = data["labels"].get("level", {}).get(str(facts.get("level")), "")
        if "bar" in Template(template).get_identifiers():
            step, steps = facts["step"], facts["steps"]
            if type(step) is not int or type(steps) is not int or not 1 <= step <= steps <= 6:
                raise ValueError("progress requires 1 <= step <= steps <= 6")
            done = step - 1 if notice.phase == "start" else step
            values["bar"] = data["progress"]["done"] * done + data["progress"]["todo"] * (steps - done)
        if "elapsed" in Template(template).get_identifiers():
            minutes = facts["elapsed_min"]
            if type(minutes) is not int or minutes < 0:
                raise ValueError("elapsed requires a non-negative integer elapsed_min")
            forms = data["elapsed"]
            if minutes == 0:
                values["elapsed"] = forms["under_minute"]
            elif minutes < 60:
                values["elapsed"] = Template(forms["minutes"]).substitute(minutes=minutes)
            else:
                values["elapsed"] = Template(forms["hours"]).substitute(hours=minutes // 60, minutes=minutes % 60)
        # A summary occupies an optional line, including any owner-configured prefix.
        lines = []
        for line in template.splitlines():
            if not summary and "summary" in Template(line).get_identifiers():
                continue
            rendered = Template(line).substitute(values).strip()
            if rendered:
                lines.append(rendered)
        text = "\n".join(lines)
    except Exception as exc:
        logger.warning("Notice template fallback notice_id=%s: %s", notice.notice_id, exc)
        text = Template(fallback).substitute(basic)
    return render_notice({"title": text, "links": notice.links})
