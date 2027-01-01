"""Validate and render owner-editable Korean notice templates without delivery effects."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from string import Template
from typing import Any

from operationkit import notify as ok_notify
from operationkit.notify import render_notice

from productforge.models import NotifyInput

TEMPLATE_PATH = Path(__file__).resolve().parents[2] / "config" / "notice-templates.ko.json"
BASIC_FIELDS = frozenset({"project", "task", "round", "status", "verdict", "workflow_id"})
FACT_FIELDS = frozenset({
    "open_high_issues", "questions", "commit", "findings", "digest", "gate_failures",
    "budget", "step", "steps", "elapsed_min",
    "segment", "tasks_done", "tasks_total", "checks_passed", "checks_total",
    "ac_met", "ac_total", "conflicts",
    "cycle", "features_total", "features_run", "features_passed", "features_exhausted",
    "merged", "review", "review_budget", "decision", "stop_reason", "failures", "feature",
})
ALLOWED_FIELDS = BASIC_FIELDS | FACT_FIELDS | {
    "bar", "summary", "elapsed", "stop_reason_label", "link", "open_directions", "remaining_cycles", "goals",
    "deferrals", "compose_errors", "obsolete_directions", "order",
}
THREAD_FIELDS = frozenset({"project", "cycle", "feature"})
OPTIONAL_LABELS = frozenset({"stop_reason"})
# A template line with this prefix is dropped when one of its values is absent or invalid.
OPTIONAL_PREFIX = "? "
ELAPSED_FORMS = {"under_minute": frozenset(), "minutes": frozenset({"minutes"}),
                 "hours": frozenset({"hours", "minutes"})}
EMERGENCY_DEFAULT = "📌 ${project}/${task} 라운드 ${round} · ${status}"
EMERGENCY_THREAD = {
    "starter": "📌 ${project}/${feature} 사이클 ${cycle}",
    "name": "${project} · 사이클 ${cycle} · ${feature}",
}
logger = logging.getLogger(__name__)


def load_templates(path: Path | None = None) -> dict[str, Any]:
    """Load and strictly validate template shape and string.Template placeholders."""
    data = json.loads((path if path is not None else TEMPLATE_PATH).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) != {
        "version", "labels", "templates", "thread", "progress", "elapsed", "muted",
    }:
        raise ValueError("notice templates must contain version, labels, templates, thread, progress, elapsed and muted")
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
    if not isinstance(labels, dict) or not {"status", "verdict"} <= set(labels) <= {"status", "verdict"} | OPTIONAL_LABELS:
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
        if all(line.startswith(OPTIONAL_PREFIX) for line in value.splitlines() if line.strip()):
            raise ValueError(f"template {key} needs at least one required line")
        if key == "default" and not set(template.get_identifiers()) <= BASIC_FIELDS:
            raise ValueError("default template may use only basic fields")
    thread = data["thread"]
    if not isinstance(thread, dict) or set(thread) != set(EMERGENCY_THREAD):
        raise ValueError("thread must contain starter and name")
    for key, value in thread.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError("thread texts must be non-empty strings")
        template = Template(value)
        if not template.is_valid() or not set(template.get_identifiers()) <= THREAD_FIELDS:
            raise ValueError(f"thread {key} may use only project, cycle and feature")
    if len(thread["name"].splitlines()) != 1:
        raise ValueError("thread name must be a single line")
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


def template_keys(notice: NotifyInput) -> list[str]:
    """Candidate template keys, most specific first.

    Feature-thread notices use the `feature.` prefix. Notices with cycle facts
    prefer the `cycle.` prefix. Each scope falls back to the unscoped keys.
    """
    event = f"{notice.node}.{notice.phase}"
    keys = [f"{event}.{notice.status}", event]
    if notice.thread:
        return [f"feature.{key}" for key in keys] + keys
    if "cycle" in notice.facts or "failures" in notice.facts:
        return [f"cycle.{key}" for key in keys] + keys
    return keys


def _progress_bar(progress: dict[str, str], facts: dict[str, Any], phase: str) -> str:
    step, steps = facts["step"], facts["steps"]
    if type(step) is not int or type(steps) is not int or not 1 <= step <= steps <= 6:
        raise ValueError("progress requires 1 <= step <= steps <= 6")
    done = step - 1 if phase == "start" else step
    return progress["done"] * done + progress["todo"] * (steps - done)


def _elapsed(forms: dict[str, str], facts: dict[str, Any]) -> str:
    minutes = facts["elapsed_min"]
    if type(minutes) is not int or minutes < 0:
        raise ValueError("elapsed requires a non-negative integer elapsed_min")
    if minutes == 0:
        return forms["under_minute"]
    if minutes < 60:
        return Template(forms["minutes"]).substitute(minutes=minutes)
    return Template(forms["hours"]).substitute(hours=minutes // 60, minutes=minutes % 60)


def _short(value: str, limit: int) -> str:
    text = " ".join("".join(ch for ch in part if ch.isprintable()) for part in value.split()).strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _plan_lines(rows: object, key: str, text: str) -> str:
    if not isinstance(rows, list):
        return ""
    return "\n- ".join(f"{_short(row[key], 64)}: {_short(row[text], 80)}" for row in rows
                     if isinstance(row, dict) and all(isinstance(row.get(name), str) for name in (key, text)))


def _cycle_details(notice: NotifyInput) -> dict[str, str | int]:
    if notice.phase != "end" or notice.node not in {"cycle_done", "compose"} or not notice.detail:
        return {}
    try:
        detail = json.loads(notice.detail)
    except (TypeError, ValueError):
        return {}
    if not isinstance(detail, dict):
        return {}
    if notice.node == "compose":
        errors = detail.get("errors")
        if isinstance(errors, list):
            if lines := "\n".join(f"- {_short(error, 180)}" for error in errors if isinstance(error, str)):
                return {"compose_errors": lines}
        waves = detail.get("waves")
        if isinstance(waves, list) and all(isinstance(wave, list) and all(isinstance(name, str) for name in wave) for wave in waves):
            return {"order": "\n".join(f"{number}단계: " + ", ".join(_short(name, 64) for name in wave)
                                       for number, wave in enumerate(waves, 1))}
        return {}
    values: dict[str, str | int] = {
        key: detail[key] for key in ("open_directions", "remaining_cycles")
        if type(detail.get(key)) is int and detail[key] >= 0
    }
    if isinstance(plan := detail.get("plan"), dict):
        for key, rows, item, text in (("goals", "assignments", "feature", "goal"),
                                      ("deferrals", "deferred", "item", "reason")):
            if lines := _plan_lines(plan.get(rows), item, text):
                values[key] = lines
    if isinstance(obsolete := detail.get("obsolete_directions"), list):
        if labels := ", ".join(_short(item, 64) for item in obsolete if isinstance(item, str)):
            values["obsolete_directions"] = labels
    return values


def render(notice: NotifyInput) -> str:
    """Render known event facts; malformed configuration or missing facts use default.

    Detail stays in the outbox except for the allowlisted Cycle allocation facts.
    Facts cannot override basic fields or add
    arbitrary placeholders. A line marked optional is left out when its facts are
    unavailable. Links follow the text; a first link the template places itself is
    not repeated. Configuration is reloaded so owner edits take effect.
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
    links = notice.links
    try:
        data = load_templates()
        for name in ("status", "verdict"):
            basic[name] = data["labels"][name].get(basic[name], basic[name])
        templates = data["templates"]
        fallback = templates["default"]
        key = next((key for key in template_keys(notice) if key in templates), None)
        if key is None:
            raise KeyError(f"no template for {notice.node}.{notice.phase}.{notice.status}")
        facts = {
            name: notice.facts[name]
            for name in FACT_FIELDS
            if notice.facts.get(name) is not None
        }
        summary = " ".join(notice.summary.split()) if notice.phase == "end" else ""
        if len(summary) > 200:
            summary = summary[:199] + "…"
        values = {**facts, **basic, "summary": summary, **_cycle_details(notice)}
        stop_label = data["labels"].get("stop_reason", {}).get(str(facts.get("stop_reason")))
        if stop_label:
            values["stop_reason_label"] = stop_label
        feature = facts.get("feature") or notice.thread or notice.task
        if feature:
            values["feature"] = feature
        if links:
            values["link"] = links[0]
        link_placed = False
        lines = []
        for line in templates[key].splitlines():
            optional = line.startswith(OPTIONAL_PREFIX)
            template = Template(line.removeprefix(OPTIONAL_PREFIX))
            names = set(template.get_identifiers())
            # A summary occupies an optional line, including any owner-configured prefix.
            if not summary and "summary" in names:
                continue
            try:
                if "bar" in names:
                    values["bar"] = _progress_bar(data["progress"], facts, notice.phase)
                if "elapsed" in names:
                    values["elapsed"] = _elapsed(data["elapsed"], facts)
                rendered = template.substitute(values).strip()
            except (KeyError, ValueError):
                if optional:
                    continue
                raise
            if rendered:
                lines.append(rendered)
                link_placed = link_placed or "link" in names
        text = "\n".join(lines)
        if link_placed:
            links = links[1:]
    except Exception as exc:
        logger.warning("Notice template fallback notice_id=%s: %s", notice.notice_id, exc)
        text = Template(fallback).substitute(basic)
    return render_notice({"title": text, "links": links})


def _thread_text(kind: str, project: str, cycle: int, feature: str) -> str:
    if type(cycle) is not int or cycle < 1:
        raise ValueError(f"thread {kind} requires a positive integer cycle, got {cycle!r}")
    values = {"project": project, "cycle": cycle, "feature": feature}
    try:
        return Template(load_templates()["thread"][kind]).substitute(values).strip()
    except Exception as exc:
        logger.warning("Thread %s template fallback %s/%s/%s: %s", kind, project, cycle, feature, exc)
        return Template(EMERGENCY_THREAD[kind]).substitute(values)


def render_thread_starter(project: str, cycle: int, feature: str) -> str:
    """Render the main-channel message a per-cycle feature thread is created from."""
    return render_notice({"title": _thread_text("starter", project, cycle, feature)})


def render_thread_name(project: str, cycle: int, feature: str) -> str:
    """Render a per-cycle feature thread name within the Discord thread name limit."""
    name = " ".join(_thread_text("name", project, cycle, feature).split())
    return name[:ok_notify.MAX_THREAD_NAME_CHARS].rstrip()
