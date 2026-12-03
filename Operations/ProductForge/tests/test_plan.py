"""DispatchPlan validation, scheduling, and CLI contract tests."""

from copy import deepcopy
import json
import os
import re
import subprocess
import sys

import pytest

from productforge import executors as pf_executors
from productforge.plan import PlanError, ready_tasks, spec_sha, validate_plan


def task(task_id="T1", deps=None):
    return {"id": task_id, "goal": "Build the requested behavior", "req": ["REQ-3"],
            "ac": ["AC-3-1"], "scope": ["src/x/", "tests/test_x.py"],
            "executor": "build_complex", "depends_on": [] if deps is None else deps,
            "check": "make test"}


def plan():
    return {"spec": "Specs@" + "a" * 40, "project": "example", "change_level": "none",
            "segment": 1, "max_parallel": 2, "tasks": [task()]}


def test_valid_plan_normalizes_an_independent_copy():
    raw = plan()
    raw["spec"] = "Specs@" + "AB" * 20
    raw["path"] = ["./bin//", "."]
    raw["tasks"][0]["scope"] = ["./src//x/", "tests/test_x.py"]
    before = deepcopy(raw)
    result = validate_plan(raw)
    assert raw == before
    assert result["spec"] == "Specs@" + "ab" * 20
    assert result["path"] == ["bin", "."]
    assert result["tasks"][0]["scope"] == ["src/x/", "tests/test_x.py"]
    assert result["tasks"][0]["harness"] == "antigravity"
    result["tasks"][0]["req"].append("REQ-4")
    assert raw == before
    assert validate_plan(plan())["path"] == []
    assert "check" not in validate_plan(plan())


@pytest.mark.parametrize("field,value,fragment", [
    ("spec", "Specs@abc", "spec:"), ("spec", "x" * 40, "spec:"),
    ("spec", "Specs@" + "g" * 40, "spec:"), ("spec", None, "spec:"),
    ("spec", "Specs@" + "a" * 40 + "\n", "spec:"),
    ("project", "../example", "project:"), ("project", "main", "project:"),
    ("project", "wt", "project:"), ("project", "Bad", "project:"),
    ("project", None, "project:"), ("change_level", -1, "change_level:"),
    ("change_level", "major", "change_level:"), ("change_level", True, "change_level:"), ("change_level", "0", "change_level:"),
    ("segment", 0, "segment:"), ("segment", 1.0, "segment:"),
    ("segment", True, "segment:"), ("max_parallel", 0, "max_parallel:"),
    ("max_parallel", 5, "max_parallel:"), ("max_parallel", False, "max_parallel:"),
    ("path", "bin", "path:"), ("path", ["/bin"], "path[0]"),
    ("path", ["../bin"], "path[0]"), ("path", ["bin/../x"], "path[0]"),
    ("path", [""], "path[0]"), ("path", [3], "path[0]"),
    ("path", ["C:/bin"], "path[0]"), ("path", ["bin\\..\\x"], "path[0]"),
    ("path", ["bin\x00"], "path[0]"), ("check", " ", "check:"),
    ("check", None, "check:"), ("tasks", [], "tasks:"),
    ("tasks", {}, "tasks:"), ("tasks", [None], "tasks[0]"),
])
def test_invalid_plan_fields(field, value, fragment):
    raw = plan()
    raw[field] = value
    with pytest.raises(PlanError, match=re.escape(fragment)):
        validate_plan(raw)


@pytest.mark.parametrize("field,value,fragment", [
    ("id", "T0", ".id:"), ("id", 1, ".id:"), ("id", "T1\n", ".id:"),
    ("goal", "", ".goal:"), ("goal", None, ".goal:"),
    ("req", "REQ-3", ".req:"), ("req", [], ".req:"),
    ("req", ["REQ-0"], ".req:"), ("req", [3], ".req:"),
    ("ac", [], ".ac:"), ("ac", "AC-3-1", ".ac:"),
    ("ac", ["AC-0-1"], ".ac:"), ("ac", [None], ".ac:"),
    ("ac", ["AC-4-1"], "not listed in req"),
    ("scope", [], ".scope:"), ("scope", "src/", ".scope:"),
    ("scope", ["../src/"], ".scope[0]"), ("scope", ["/src/"], ".scope[0]"),
    ("scope", ["src/../x"], ".scope[0]"), ("scope", [None], ".scope[0]"),
    ("scope", [" "], ".scope[0]"), ("executor", "pi-worker-unknown", ".executor:"),
    ("executor", "round_reviewer", ".executor:"), ("executor", [], ".executor:"),
    ("depends_on", None, ".depends_on:"), ("depends_on", [None], ".depends_on:"),
    ("depends_on", ["T0"], ".depends_on:"),
    ("depends_on", ["T99"], "unknown task T99"),
    ("check", " ", ".check:"), ("check", 3, ".check:"),
])
def test_invalid_task_fields(field, value, fragment):
    raw = plan()
    raw["tasks"][0][field] = value
    with pytest.raises(PlanError) as error:
        validate_plan(raw)
    assert fragment in str(error.value)


@pytest.mark.parametrize("field", ["spec", "project", "change_level", "segment", "max_parallel", "tasks"])
def test_missing_plan_fields(field):
    raw = plan()
    del raw[field]
    with pytest.raises(PlanError) as error:
        validate_plan(raw)
    assert field in str(error.value)


@pytest.mark.parametrize("field", list(task()))
def test_missing_task_fields(field):
    raw = plan()
    del raw["tasks"][0][field]
    with pytest.raises(PlanError) as error:
        validate_plan(raw)
    assert field in str(error.value)


def test_non_object_and_multiple_problems():
    with pytest.raises(PlanError, match="object"):
        validate_plan([])
    raw = plan()
    raw.update(spec="bad", change_level=5, path=["../bin"])
    raw["tasks"][0].update(executor="bad", ac=["AC-2-1"], check="", depends_on=["T9"])
    with pytest.raises(PlanError) as error:
        validate_plan(raw)
    assert len(error.value.problems) == 7
    for fragment in ("spec:", "change_level:", "path[0]", ".executor:", ".ac:", ".check:", "unknown task"):
        assert fragment in str(error.value)


def test_dispatch_roles_and_harness_alternation():
    raw = plan()
    raw["tasks"] = [task("T1"), task("T2"), task("T3"), task("T4")]
    raw["tasks"][2]["executor"] = "build_light"
    raw["tasks"][3]["harness"] = "antigravity"
    value = validate_plan(raw)
    assert [(t["executor"], t["harness"]) for t in value["tasks"]] == [
        ("build_complex", "antigravity"), ("build_complex", "pi"),
        ("build_light", "antigravity"), ("build_complex", "antigravity")]
    raw["tasks"][3]["harness"] = "claude"
    with pytest.raises(PlanError, match="build_complex runs on antigravity, pi"):
        validate_plan(raw)
    for role in ("spec_issue_review", "spec_draft_full", "system1", "pi-worker-high"):
        raw["tasks"][3] = task("T4") | {"executor": role}
        with pytest.raises(PlanError, match="expected a build dispatch role"):
            validate_plan(raw)


def test_registry_failure_is_reported_with_input_errors(monkeypatch):
    def broken():
        raise ValueError("bad registry")
    monkeypatch.setattr(pf_executors, "load_registry", broken)
    raw = plan()
    raw["change_level"] = -1
    with pytest.raises(PlanError) as error:
        validate_plan(raw)
    assert "bad registry" in str(error.value)
    assert "change_level:" in str(error.value)


def test_duplicate_ids_and_cycles():
    raw = plan()
    raw["tasks"] = [task(), task()]
    with pytest.raises(PlanError, match="duplicate task T1"):
        validate_plan(raw)
    raw["tasks"][1]["depends_on"] = ["T99"]
    with pytest.raises(PlanError) as error:
        validate_plan(raw)
    assert "duplicate task T1" in str(error.value)
    assert "unknown task T99" in str(error.value)
    for tasks in ([task("T1", ["T1"])],
                  [task("T1", ["T2"]), task("T2", ["T3"]), task("T3", ["T1"])],
                  [task("T1"), task("T2", ["T3"]), task("T3", ["T2"])]):
        raw["tasks"] = tasks
        with pytest.raises(PlanError, match="cycle"):
            validate_plan(raw)


def test_scheduler_order_dependencies_and_capacity():
    raw = plan()
    raw["tasks"] = [task("T3", ["T1"]), task("T2"), task("T1"), task("T4", ["T1", "T2"])]
    value = validate_plan(raw)
    assert ready_tasks(value, set(), set()) == ["T2", "T1"]
    assert ready_tasks(value, set(), {"T2"}) == ["T1"]
    assert ready_tasks(value, {"T1"}, set()) == ["T3", "T2"]
    assert ready_tasks(value, {"T1"}, {"T2"}) == ["T3"]
    assert ready_tasks(value, {"T1", "T2"}, {"T3"}) == ["T4"]
    assert ready_tasks(value, set(), {"T1", "T2"}) == []
    assert ready_tasks(value, set(), {"T1", "T2", "T3"}) == []
    assert ready_tasks(value, {"T1", "T2", "T3", "T4"}, set()) == []


def test_all_change_levels_parallelism_bounds_and_executor_tiers():
    for level in ("none", "detail", "outline", "new"):
        for parallel in range(1, 5):
            raw = plan()
            raw.update(change_level=level, segment=12, max_parallel=parallel, check="make all", path=[])
            for role in ("build_light", "build_standard", "build_complex"):
                raw["tasks"][0]["executor"] = role
                assert validate_plan(raw)["change_level"] == level


def test_spec_sha():
    assert spec_sha(plan()) == "a" * 40
    with pytest.raises(PlanError, match="40-hex"):
        spec_sha({"spec": "main"})


def test_cli_check_success_and_failures(tmp_path):
    path = tmp_path / "plan.json"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    def run():
        return subprocess.run([sys.executable, "-m", "productforge.plan", "check", str(path)],
                              capture_output=True, text=True, env=env)
    path.write_text(json.dumps(plan()))
    result = run()
    assert result.returncode == 0
    assert result.stdout.splitlines() == [
        "example: segment 1, change_level=none, 1 task(s), max_parallel=2", "  T1: build_complex on antigravity"]
    path.write_text('{"change_level": 5}')
    result = run()
    assert result.returncode == 1
    assert all(field in result.stderr for field in ("spec:", "change_level:", "tasks:"))
    path.write_text("{")
    assert run().returncode == 1
    path.unlink()
    assert run().returncode == 1
