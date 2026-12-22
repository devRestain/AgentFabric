"""Tests for shared workflow-side helpers."""

from datetime import timedelta

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("elapsed_seconds,expected", [(0, 0), (59, 0), (60, 1), (179, 2)])
async def test_notice_elapsed_minutes_use_temporal_clock(monkeypatch, elapsed_seconds, expected):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from productforge import graph as graph_module

    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(graph_module.workflow, "now", lambda: start + timedelta(seconds=elapsed_seconds))
    monkeypatch.setattr(graph_module.workflow, "info", lambda: SimpleNamespace(start_time=start))
    captured = []

    async def execute(name, notice, **kwargs):
        captured.append(notice)

    monkeypatch.setattr(graph_module.workflow, "execute_activity", execute)
    await graph_module.emit_notify(
        workflow_id="test", node="checks", round_num=2, budget=3, phase="end", step=3, steps=5,
    )
    assert captured[0].facts == {"round": 2, "budget": 3, "step": 3, "steps": 5, "elapsed_min": expected}


def test_worker_registers_workflows_activities_and_one_langgraph_plugin(monkeypatch):
    from productforge import worker

    registered = {}
    monkeypatch.setattr(worker, "Worker", lambda client, **kwargs: registered.update(kwargs))
    plugins = []

    def plugin_factory(**kwargs):
        plugins.append(kwargs)
        return kwargs

    graph = object()
    monkeypatch.setattr(worker, "LangGraphPlugin", plugin_factory)
    worker.create_worker(object(), task_queue="q", spec_feature_graph=graph)
    assert plugins == registered["plugins"] == [{"graphs": {worker.SPEC_FEATURE_GRAPH_NAME: graph}}]
    assert {worker.migrate_outline_layout_activity, worker.compose_spec_cycle_activity,
            worker.feature_reference_tree_activity} <= set(registered["activities"])
    assert set(registered["workflows"]) == {worker.WorkRunWorkflow, worker.SpecFeatureWorkflow}
    assert {worker.observe_usage, worker.compose_graph, worker.evaluate, worker.execute_work_node,
            worker.write_work_state, worker.load_work_admission} <= set(registered["activities"])
