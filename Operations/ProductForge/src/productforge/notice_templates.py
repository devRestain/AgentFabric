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
FACT_FIELDS = frozenset({"open_high_issues", "questions", "commit", "findings", "digest", "gate_failures",
                         "budget", "step", "steps", "elapsed_min"})
ALLOWED_FIELDS = BASIC_FIELDS | FACT_FIELDS | {"bar", "summary"}
EMERGENCY_DEFAULT = "📌 ${project}/${task} 라운드 ${round} · ${status}"
logger = logging.getLogger(__name__)


def load_templates(path: Path | None = None) -> dict[str, Any]:
    """Load and strictly validate template shape and string.Template placeholders."""
    data = json.loads((path if path is not None else TEMPLATE_PATH).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) != {"version", "labels", "templates", "progress"}:
        raise ValueError("notice templates must contain version, labels, templates and progress")
    if type(data["version"]) is not int or data["version"] != 1:
        raise ValueError("unsupported notice template version")
    progress = data["progress"]
    if not isinstance(progress, dict) or set(progress) != {"done", "todo"} or any(
        not isinstance(value, str) or len(value) != 1 or value.isspace()
        for value in progress.values()
    ) or progress["done"] == progress["todo"]:
        raise ValueError("progress must contain distinct single-character done and todo markers")
    labels = data["labels"]
    if not isinstance(labels, dict) or set(labels) != {"status", "verdict"}:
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
    return data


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
        if "bar" in Template(template).get_identifiers():
            step, steps = facts["step"], facts["steps"]
            if type(step) is not int or type(steps) is not int or not 1 <= step <= steps <= 4:
                raise ValueError("progress requires 1 <= step <= steps <= 4")
            done = step - 1 if notice.phase == "start" else step
            values["bar"] = data["progress"]["done"] * done + data["progress"]["todo"] * (steps - done)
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
