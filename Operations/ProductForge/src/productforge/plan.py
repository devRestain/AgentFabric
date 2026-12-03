"""DispatchPlan validation and deterministic build-task scheduling (stdlib only)."""

from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path, PurePosixPath
import re
import sys

from productforge import config, executors as pf_executors

_SPEC = re.compile(r"Specs@([0-9a-fA-F]{40})")
_ID = r"[1-9][0-9]*"
_TASK = re.compile(rf"T{_ID}")
_REQ = re.compile(rf"REQ-({_ID})")
_AC = re.compile(rf"AC-({_ID})-({_ID})")


class PlanError(ValueError):
    """All problems found in a dispatch plan, in input order."""

    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__("\n".join(self.problems))


def spec_sha(plan: dict) -> str:
    """Extract the full commit SHA from a Specs@ reference."""
    value = plan.get("spec")
    match = _SPEC.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise PlanError(["spec: expected Specs@<40-hex sha>"])
    return match[1].lower()


def _relative(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and "\x00" not in value
        and "\\" not in value
        and not PurePosixPath(value).is_absolute()
        and ".." not in PurePosixPath(value).parts
        and not re.match(r"^[A-Za-z]:", value)
    )


def validate_plan(raw: dict) -> dict:
    """Return an independent normalized copy, or raise every validation problem.

    Optional PATH entries default to an empty list. Paths use POSIX spelling;
    redundant separators and dot components are collapsed, preserving scope
    directory suffixes. A task without `harness` gets one of its dispatch
    role's harnesses, alternating in plan order among that role's tasks. No
    input data or executor configuration is changed.
    """
    if not isinstance(raw, dict):
        raise PlanError(["plan: expected an object"])
    plan = deepcopy(raw)
    problems: list[str] = []
    try:
        plan["spec"] = "Specs@" + spec_sha(plan)
    except PlanError as error:
        problems.extend(error.problems)
    try:
        config.validate_project_id(plan.get("project"))
    except ValueError as error:
        problems.append(f"project: {error}")
    if plan.get("change_level") not in ("none", "detail", "outline", "new"):
        problems.append("change_level: expected none, detail, outline or new")
    for field, minimum, maximum in (("segment", 1, None), ("max_parallel", 1, 4)):
        value = plan.get(field)
        if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
            bounds = f"{minimum}–{maximum}" if maximum is not None else f">= {minimum}"
            problems.append(f"{field}: expected integer {bounds}")

    def paths(owner: dict, field: str, location: str, *, required: bool) -> None:
        values = owner.get(field) if required else owner.setdefault(field, [])
        if not isinstance(values, list) or (required and not values):
            problems.append(f"{location}: expected {'non-empty ' if required else ''}list of relative paths")
            return
        for index, value in enumerate(values):
            if not _relative(value):
                problems.append(f"{location}[{index}]: expected non-empty relative path without '..'")
            else:
                suffix = "/" if field == "scope" and value.endswith("/") else ""
                values[index] = PurePosixPath(value).as_posix() + suffix

    def command(owner: dict, location: str) -> None:
        value = owner.get("check")
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            problems.append(f"{location}: expected non-empty check command")

    paths(plan, "path", "path", required=False)
    if "check" in plan:
        command(plan, "check")
    try:
        roles = pf_executors.load_registry().roles
    except (OSError, ValueError) as error:
        problems.append(f"executors: {error}")
        roles = {}
    role_counts: dict[str, int] = {}
    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        problems.append("tasks: expected a non-empty list")
        tasks = []
    ids: set[str] = set()
    dependencies: dict[str, set[str]] = {}
    dependency_entries: list[tuple[str, list[str]]] = []
    for index, task in enumerate(tasks):
        location = f"tasks[{index}]"
        if not isinstance(task, dict):
            problems.append(f"{location}: expected an object")
            continue
        task_id = task.get("id")
        valid_id = isinstance(task_id, str) and _TASK.fullmatch(task_id) is not None
        if not valid_id:
            problems.append(f"{location}.id: expected T<n> (n >= 1)")
        elif task_id in ids:
            problems.append(f"{location}.id: duplicate task {task_id}")
        else:
            ids.add(task_id)
        if not isinstance(task.get("goal"), str) or not task["goal"].strip():
            problems.append(f"{location}.goal: expected non-empty prose")
        reqs = task.get("req")
        if not isinstance(reqs, list) or not reqs:
            problems.append(f"{location}.req: expected non-empty list of REQ IDs")
            reqs = []
        valid_reqs: set[str] = set()
        for req in reqs:
            if not isinstance(req, str) or _REQ.fullmatch(req) is None:
                problems.append(f"{location}.req: invalid REQ ID {req!r}")
            else:
                valid_reqs.add(req)
        acs = task.get("ac")
        if not isinstance(acs, list) or not acs:
            problems.append(f"{location}.ac: expected non-empty list of AC IDs")
            acs = []
        for ac in acs:
            match = _AC.fullmatch(ac) if isinstance(ac, str) else None
            if match is None:
                problems.append(f"{location}.ac: invalid AC ID {ac!r}")
            elif f"REQ-{match[1]}" not in valid_reqs:
                problems.append(f"{location}.ac: {ac} belongs to REQ-{match[1]}, which is not listed in req")
        paths(task, "scope", f"{location}.scope", required=True)
        role = roles.get(task.get("executor")) if isinstance(task.get("executor"), str) else None
        if role is None or not role.dispatch:
            dispatch = ", ".join(name for name, entry in roles.items() if entry.dispatch)
            problems.append(f"{location}.executor: expected a build dispatch role ({dispatch})")
        elif "harness" in task:
            if task["harness"] not in role.harnesses:
                problems.append(f"{location}.harness: {role.name} runs on {', '.join(role.harnesses)}")
        else:
            ordinal = role_counts.get(role.name, 0)
            task["harness"] = role.harnesses[ordinal % len(role.harnesses)]
        if role is not None:
            role_counts[role.name] = role_counts.get(role.name, 0) + 1
        command(task, f"{location}.check")
        deps = task.get("depends_on")
        if not isinstance(deps, list):
            problems.append(f"{location}.depends_on: expected list of task IDs")
            deps = []
        valid_deps = []
        for dep in deps:
            if not isinstance(dep, str) or _TASK.fullmatch(dep) is None:
                problems.append(f"{location}.depends_on: invalid task ID {dep!r}")
            else:
                valid_deps.append(dep)
        dependency_entries.append((str(task_id), valid_deps))
        if valid_id:
            dependencies.setdefault(task_id, set()).update(valid_deps)
    for task_id, deps in dependency_entries:
        for dep in deps:
            if dep not in ids:
                problems.append(f"{task_id}.depends_on: unknown task {dep}")
    # Kahn's algorithm avoids recursion limits for large valid plans.
    remaining = {task_id: deps & ids for task_id, deps in dependencies.items()}
    while remaining:
        ready = {task_id for task_id, deps in remaining.items() if not deps}
        if not ready:
            problems.append("depends_on: dependency cycle detected (remaining tasks: " + ", ".join(remaining) + ")")
            break
        remaining = {task_id: deps - ready for task_id, deps in remaining.items() if task_id not in ready}
    if problems:
        raise PlanError(problems)
    return plan


def ready_tasks(plan: dict, done: set[str], running: set[str]) -> list[str]:
    """Select eligible tasks from a validated plan in plan order, within capacity."""
    capacity = max(0, plan["max_parallel"] - len(running))
    return [
        task["id"] for task in plan["tasks"]
        if task["id"] not in done and task["id"] not in running
        and set(task["depends_on"]) <= done
    ][:capacity]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    check = subcommands.add_parser("check", help="validate a DispatchPlan JSON file")
    check.add_argument("file", type=Path)
    args = parser.parse_args(argv)
    try:
        plan = validate_plan(json.loads(args.file.read_text(encoding="utf-8")))
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    print(f"{plan['project']}: segment {plan['segment']}, change_level={plan['change_level']}, "
          f"{len(plan['tasks'])} task(s), max_parallel={plan['max_parallel']}")
    for task in plan["tasks"]:
        print(f"  {task['id']}: {task['executor']} on {task['harness']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
