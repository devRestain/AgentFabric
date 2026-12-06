"""Shared workflow notice emission and graph activity options."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy

from productforge.models import NotifyInput

NOTIFY_TIMEOUT = timedelta(seconds=30)
NOTIFY_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=10),
    maximum_attempts=3,
)

COMMIT_TIMEOUT = timedelta(seconds=30)
COMMIT_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=10),
    maximum_attempts=3,
)

NODE_ACTIVITY_METADATA: dict[str, Any] = {
    "execute_in": "activity",
    "start_to_close_timeout": timedelta(minutes=15),
    "heartbeat_timeout": timedelta(seconds=35),
    "retry_policy": RetryPolicy(
        initial_interval=timedelta(seconds=2),
        backoff_coefficient=2.0,
        maximum_interval=timedelta(seconds=30),
        maximum_attempts=3,
    ),
}

# Spec provider nodes (Outline, per-feature Detail/find_fix/fix/review, integrated review) wait
# for a per-harness provider slot inside the Activity, so their start-to-close bound is long;
# heartbeats still detect a lost Worker. Retries are spaced for provider rate limits
# (default; owner may change). BUILD keeps NODE_ACTIVITY_METADATA.
SPEC_NODE_ACTIVITY_METADATA: dict[str, Any] = {
    "execute_in": "activity",
    "start_to_close_timeout": timedelta(hours=3),
    "heartbeat_timeout": timedelta(seconds=35),
    "retry_policy": RetryPolicy(
        initial_interval=timedelta(seconds=30),
        backoff_coefficient=2.0,
        maximum_interval=timedelta(minutes=10),
        maximum_attempts=5,
    ),
}

# The same options for `workflow.execute_activity(...)` calls (no LangGraph `execute_in`).
SPEC_PROVIDER_ACTIVITY_ARGS: dict[str, Any] = {
    key: value for key, value in SPEC_NODE_ACTIVITY_METADATA.items() if key != "execute_in"
}


async def emit_notify(
    *,
    workflow_id: str,
    node: str,
    round_num: int,
    phase: str,
    status: str = "running",
    verdict: str = "",
    detail: str = "",
    project: str = "",
    links: list[str] | None = None,
    task: str = "",
    facts: dict[str, Any] | None = None,
    summary: str = "",
    budget: int = 1,
    step: int | None = None,
    steps: int | None = None,
    notice_node_key: str | None = None,
) -> None:
    """Invoke the standalone Temporal notify activity with deterministic notice_id."""
    # All time and node positions are workflow-side facts, safe to recompute on replay.
    progress: dict[str, Any] = {
        "round": round_num,
        "budget": budget,
        "elapsed_min": max(0, int((workflow.now() - workflow.info().start_time).total_seconds() // 60)),
    }
    if step is not None and steps is not None:
        progress.update(step=step, steps=steps)
    id_node = notice_node_key or node
    notice = NotifyInput(
        notice_id=f"{workflow_id}:{id_node}:{round_num}:{phase}",
        workflow_id=workflow_id,
        node=node,
        round=round_num,
        phase=phase,
        status=status,
        verdict=verdict,
        detail=detail,
        project=project,
        links=list(links or []),
        task=task,
        facts={**dict(facts or {}), **progress},
        summary=summary,
    )
    await workflow.execute_activity(
        "notify",
        notice,
        start_to_close_timeout=NOTIFY_TIMEOUT,
        retry_policy=NOTIFY_RETRY,
    )
