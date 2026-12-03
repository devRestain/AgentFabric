"""Temporal Worker entrypoint for ProductForge (`python -m productforge.worker`)."""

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

from productforge.activities import (
    apply_change_activity,
    change_review_activity,
    commit_spec_activity,
    compute_spec_snapshot_activity,
    macro_review_activity,
    run_readiness_gate_activity,
)
from productforge.build_activities import (
    run_eval_review_activity,
    run_task_review_activity,
    run_worker_task_activity,
)
from productforge.build_graph import build_build_segment_graph
from productforge.config import RuntimeBinding, load_runtime_binding, state_root
from productforge.evaluation import evaluate_acceptance
from productforge.graph import build_spec_round_graph
from productforge.models import (
    BUILD_SEGMENT_GRAPH_NAME,
    SPEC_FEATURE_GRAPH_NAME,
    SPEC_ROUND_GRAPH_NAME,
)
from productforge.notify import notify_activity
from productforge.spec_feature_graph import build_spec_feature_graph
from productforge.spec_v2_activities import (
    commit_feature_spec_activity,
    commit_v2_records_activity,
    commit_v2_spec_activity,
    detail_activity,
    ensure_feature_worktree_activity,
    integrated_review_activity,
    mark_directions_applied_activity,
    merge_passed_features_activity,
    outline_activity,
    outline_check_activity,
    prepare_spec_cycle_activity,
    readiness_gate_v2_activity,
    render_status_activity,
    write_cycle_record_activity,
    write_spec_questions_activity,
)
from productforge.spec_v2_workflows import (
    SpecCycleWorkflow,
    SpecFeatureWorkflow,
    SpecOutlineWorkflow,
)
from productforge.workflows import (
    BuildSegmentWorkflow,
    SpecChangeWorkflow,
    SpecMacroReviewWorkflow,
    SpecRoundWorkflow,
)


def parse_args(
    argv: list[str] | None = None,
    *,
    binding: RuntimeBinding | None = None,
) -> argparse.Namespace:
    """Parse optional CLI overrides defaulting to config/runtime-binding.json."""
    resolved = binding or load_runtime_binding()
    parser = argparse.ArgumentParser(
        description="Run the ProductForge Temporal Worker (SPEC_LOOP and BUILD_LOOP)."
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
    parser.add_argument(
        "--task-queue",
        default=resolved.task_queue,
        help="Temporal task queue (default from config/runtime-binding.json)",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help="Optional log file path (default: States/Operations/productforge/worker.log)",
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
    spec_round_graph: Any | None = None,
    build_segment_graph: Any | None = None,
    spec_feature_graph: Any | None = None,
    evaluate_acceptance_fn: Any | None = None,
) -> Worker:
    """Construct the configured ProductForge Temporal Worker."""
    spec_builder = spec_round_graph or build_spec_round_graph()
    build_builder = build_segment_graph or build_build_segment_graph()
    feature_builder = spec_feature_graph or build_spec_feature_graph()
    plugin = LangGraphPlugin(
        graphs={
            SPEC_ROUND_GRAPH_NAME: spec_builder,
            BUILD_SEGMENT_GRAPH_NAME: build_builder,
            SPEC_FEATURE_GRAPH_NAME: feature_builder,
        }
    )
    activities: list[Any] = [
        notify_activity,
        commit_spec_activity,
        compute_spec_snapshot_activity,
        macro_review_activity,
        run_readiness_gate_activity,
        apply_change_activity,
        change_review_activity,
        run_worker_task_activity,
        run_task_review_activity,
        run_eval_review_activity,
        evaluate_acceptance_fn or evaluate_acceptance,
        outline_activity,
        outline_check_activity,
        commit_v2_spec_activity,
        commit_feature_spec_activity,
        mark_directions_applied_activity,
        render_status_activity,
        commit_v2_records_activity,
        prepare_spec_cycle_activity,
        detail_activity,
        ensure_feature_worktree_activity,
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
            SpecRoundWorkflow,
            SpecMacroReviewWorkflow,
            SpecChangeWorkflow,
            BuildSegmentWorkflow,
            SpecOutlineWorkflow,
            SpecCycleWorkflow,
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
        else state_root() / "worker.log"
    )
    log = _configure_logging(log_path)
    log.info(
        "Connecting to Temporal at %s namespace=%s task_queue=%s checkpointer=%s",
        args.address,
        args.namespace,
        args.task_queue,
        binding.checkpointer,
    )
    client = await Client.connect(args.address, namespace=args.namespace)
    worker = create_worker(client, task_queue=args.task_queue)
    log.info(
        "ProductForge Worker ready on address=%s namespace=%s task_queue=%s",
        args.address,
        args.namespace,
        args.task_queue,
    )
    try:
        await worker.run()
    except Exception:
        log.exception("ProductForge Worker exited with exception")
        raise


if __name__ == "__main__":
    asyncio.run(main())
