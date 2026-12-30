"""One project's furnace: the Temporal Worker process (`python -m productforge.worker --project <id>`)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import Any

from temporalio.client import Client
from temporalio.langgraph import LangGraphPlugin
from temporalio.worker import Worker

from productforge import build_plan_method, provider_slots
from productforge.activities import compute_spec_snapshot_activity
from productforge.config import RuntimeBinding, load_runtime_binding, project_task_queue, state_root, validate_project_id
from productforge.models import SPEC_FEATURE_GRAPH_NAME
from productforge.notify import notify_activity
from productforge.spec_feature_graph import build_spec_feature_graph
from productforge.spec_feature_nodes import (
    close_feature_panes_activity,
    commit_feature_spec_activity,
    update_feature_source_map_activity,
)
from productforge.spec_manager import compose_spec_cycle_activity
from productforge.spec_shared import repair_shared_spec_activity
from productforge.spec_v2_activities import (
    commit_v2_records_activity,
    commit_v2_spec_activity,
    ensure_feature_worktree_activity,
    feature_reference_tree_activity,
    integrated_review_activity,
    mark_directions_applied_activity,
    merge_passed_features_activity,
    outline_activity,
    outline_check_activity,
    prepare_cycle_worktrees_activity,
    prepare_spec_cycle_activity,
    readiness_gate_v2_activity,
    render_status_activity,
    write_cycle_record_activity,
    write_spec_questions_activity,
)
from productforge.spec_v2_workflows import (
    SpecFeatureWorkflow,
)
from productforge.usage_policy import observe_usage
from productforge.work_activities import (
    compose_graph, evaluate, execute_work_node, load_work_admission,
    work_branch_lock, work_failed_admission, work_integration_head, work_predecessors, write_work_state, write_work_usage,
)
from productforge.work_workflow import WorkRunWorkflow


def parse_args(
    argv: list[str] | None = None,
    *,
    binding: RuntimeBinding | None = None,
) -> argparse.Namespace:
    """Parse optional CLI overrides defaulting to config/runtime-binding.json."""
    resolved = binding or load_runtime_binding()
    parser = argparse.ArgumentParser(
        description="Run the ProductForge Temporal Worker for spec and build workflows."
    )
    parser.add_argument(
        "--address",
        default=resolved.address,
        help="Temporal frontend address (default from config/runtime-binding.json)",
    )
    parser.add_argument(
        "--namespace",
        default=resolved.namespace,
        help="Temporal namespace (default from config/runtime-binding.json)",
    )
    parser.add_argument("--project", required=True, type=validate_project_id,
                        help="The Specs project this furnace serves; it names the task queue, log and slots")
    parser.add_argument(
        "--log-file",
        default=None,
        help="Optional log file path (default: States/Operations/productforge/furnace/<project>.log)",
    )
    return parser.parse_args(argv)


def _configure_logging(log_file: Path) -> logging.Logger:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter(
        f"%(asctime)s [pid={os.getpid()}] %(levelname)s %(name)s: %(message)s"
    )
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.handlers.clear()

    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    root_logger.addHandler(sh)

    fh = logging.FileHandler(log_file, mode="a", encoding="utf-8")
    fh.setFormatter(fmt)
    root_logger.addHandler(fh)
    return logging.getLogger("productforge.worker")


def create_worker(
    client: Client,
    *,
    task_queue: str,
    spec_feature_graph: Any | None = None,
) -> Worker:
    """Construct the configured ProductForge Temporal Worker."""
    feature_builder = spec_feature_graph or build_spec_feature_graph()
    # Register the static child graph and give runtime-built Work segments
    # LangGraph sandbox pass-through using the same plugin instance.
    plugin = LangGraphPlugin(graphs={SPEC_FEATURE_GRAPH_NAME: feature_builder})
    activities: list[Any] = [
        notify_activity,
        compute_spec_snapshot_activity,
        load_work_admission,
        work_predecessors,
        work_branch_lock,
        work_failed_admission,
        work_integration_head,
        observe_usage,
        write_work_usage,
        compose_graph,
        build_plan_method.turn,
        build_plan_method.store,
        compose_spec_cycle_activity,
        write_work_state,
        execute_work_node,
        evaluate,
        outline_activity,
        outline_check_activity,
        commit_v2_spec_activity,
        commit_feature_spec_activity,
        mark_directions_applied_activity,
        render_status_activity,
        commit_v2_records_activity,
        prepare_spec_cycle_activity,
        prepare_cycle_worktrees_activity,
        repair_shared_spec_activity,
        update_feature_source_map_activity,
        close_feature_panes_activity,
        ensure_feature_worktree_activity,
        feature_reference_tree_activity,
        merge_passed_features_activity,
        write_spec_questions_activity,
        integrated_review_activity,
        readiness_gate_v2_activity,
        write_cycle_record_activity,
    ]
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[
            WorkRunWorkflow,
            SpecFeatureWorkflow,
        ],
        activities=activities,
        plugins=[plugin],
    )


async def main(argv: list[str] | None = None) -> None:
    binding = load_runtime_binding()
    args = parse_args(argv, binding=binding)
    log_path = (
        Path(args.log_file)
        if args.log_file
        else state_root() / "furnace" / f"{args.project}.log"
    )
    log = _configure_logging(log_path)
    provider_slots.use_project(args.project)
    task_queue = project_task_queue(binding, args.project)
    log.info(
        "Connecting to Temporal at %s namespace=%s task_queue=%s compile_rules=%s feature_checkpointer=%s",
        args.address,
        args.namespace,
        task_queue,
        binding.compile_rules_version,
        binding.checkpointer,
    )
    client = await Client.connect(args.address, namespace=args.namespace)
    worker = create_worker(client, task_queue=task_queue)
    log.info(
        "ProductForge Worker ready on address=%s namespace=%s task_queue=%s",
        args.address,
        args.namespace,
        task_queue,
    )
    try:
        await worker.run()
    except Exception:
        log.exception("ProductForge Worker exited with exception")
        raise


if __name__ == "__main__":
    asyncio.run(main())
