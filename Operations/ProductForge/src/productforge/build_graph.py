"""LangGraph StateGraph topology and workflow-side routing for `build_segment`."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any, Callable

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from langgraph.graph import END, START, StateGraph

from productforge.graph import NODE_ACTIVITY_METADATA, emit_notify
from productforge.models import (
    BuildSegmentState,
    EvalInput,
    EvalReviewInput,
    RunTaskReviewInput,
    RunWorkerTaskInput,
)

PREPARE_ACTIVITY_METADATA: dict[str, Any] = {
    "execute_in": "activity",
    "start_to_close_timeout": timedelta(seconds=60),
    "retry_policy": RetryPolicy(
        initial_interval=timedelta(seconds=1),
        backoff_coefficient=2.0,
        maximum_interval=timedelta(seconds=10),
        maximum_attempts=3,
        non_retryable_error_types=[
            "PlanError",
            "AcceptanceError",
            "ValueError",
            "KeyError",
            "FileNotFoundError",
        ],
    ),
}

CHECKS_ACTIVITY_METADATA: dict[str, Any] = {
    "execute_in": "activity",
    "start_to_close_timeout": timedelta(minutes=15),
    "retry_policy": RetryPolicy(
        initial_interval=timedelta(seconds=2),
        backoff_coefficient=2.0,
        maximum_interval=timedelta(seconds=30),
        maximum_attempts=3,
    ),
}

EVAL_ACTIVITY_TIMEOUT = timedelta(minutes=15)


def _default_ready_tasks(plan: dict[str, Any], done: set[str], running: set[str]) -> list[str]:
    with workflow.unsafe.imports_passed_through():
        from productforge.plan import ready_tasks

    return list(ready_tasks(plan, done, running))


def dependency_task_ids(plan: dict[str, Any], task_id: str) -> list[str]:
    """Return the transitive dependency closure in deterministic plan order."""
    tasks = {str(task["id"]): task for task in plan["tasks"]}
    dependencies: set[str] = set()
    pending = list(tasks[task_id].get("depends_on", []))
    while pending:
        tid = pending.pop()
        if tid not in dependencies:
            dependencies.add(tid)
            pending.extend(tasks[tid].get("depends_on", []))
    return [str(task["id"]) for task in plan["tasks"] if task["id"] in dependencies]


async def after_run_workers(state: BuildSegmentState) -> str:
    """Deterministic routing after `run_workers`."""
    if (
        state.get("needs_spec")
        or state.get("questions")
        or any(task.get("failed") for task in state.get("tasks", {}).values())
    ):
        return "route"
    segment = int(state["segment"])
    await emit_notify(
        workflow_id=state["workflow_id"],
        project=state["project"],
        node="integrate",
        round_num=segment,
        phase="start",
        step=2,
        steps=int(state["total_steps"]),
        facts={"segment": segment},
    )
    return "integrate"


async def after_integrate(state: BuildSegmentState) -> str:
    """Deterministic routing after `integrate`."""
    wf_id = state["workflow_id"]
    project = state["project"]
    segment = int(state["segment"])
    total_steps = int(state["total_steps"])
    integrate_ok = bool(state.get("integrate_ok"))
    needs_spec = bool(state.get("needs_spec")) or bool(state.get("questions"))
    integrate_summary = str(state.get("integrate_summary", ""))

    await emit_notify(
        workflow_id=wf_id,
        project=project,
        node="integrate",
        round_num=segment,
        phase="end",
        status="needs_spec" if needs_spec else "running",
        verdict="pass" if integrate_ok else "fail",
        summary=integrate_summary,
        detail=integrate_summary or f"ok={integrate_ok} conflicts={state.get('integrate_conflicts', 0)}",
        step=2,
        steps=total_steps,
        facts={
            "segment": segment,
            "conflicts": int(state.get("integrate_conflicts", 0)),
        },
    )
    if needs_spec or not integrate_ok:
        return "route"

    await emit_notify(
        workflow_id=wf_id,
        project=project,
        node="checks",
        round_num=segment,
        phase="start",
        step=3,
        steps=total_steps,
        facts={"segment": segment},
    )
    return "checks"


async def after_checks(state: BuildSegmentState) -> str:
    """Emit `checks.end` and route deterministically to `review`."""
    checks = list(state.get("checks", []))
    checks_total = len(checks)
    checks_passed = sum(1 for c in checks if c.get("exit_code") == 0)
    passed = bool(state.get("checks_passed"))
    segment = int(state["segment"])

    await emit_notify(
        workflow_id=state["workflow_id"],
        project=state["project"],
        node="checks",
        round_num=segment,
        phase="end",
        status="running",
        verdict="pass" if passed else "fail",
        detail=f"passed={checks_passed}/{checks_total}",
        step=3,
        steps=int(state["total_steps"]),
        facts={
            "segment": segment,
            "checks_passed": checks_passed,
            "checks_total": checks_total,
        },
    )
    return "review"


async def after_review(state: BuildSegmentState) -> str:
    """Route after per-task review: skip `macro_review` when plan has one task."""
    if state.get("needs_spec") or state.get("questions"):
        return "route"

    wf_id = state["workflow_id"]
    project = state["project"]
    segment = int(state["segment"])
    total_steps = int(state["total_steps"])

    if len(state["plan"]["tasks"]) <= 1:
        await emit_notify(
            workflow_id=wf_id,
            project=project,
            node="eval",
            round_num=segment,
            phase="start",
            step=total_steps,
            steps=total_steps,
            facts={"segment": segment},
        )
        return "eval"

    await emit_notify(
        workflow_id=wf_id,
        project=project,
        node="build_macro_review",
        round_num=segment,
        phase="start",
        step=5,
        steps=total_steps,
        facts={"segment": segment},
    )
    return "macro_review"


async def after_macro_review(state: BuildSegmentState) -> str:
    """Emit `build_macro_review.end` and route to `eval` or `route`."""
    wf_id = state["workflow_id"]
    project = state["project"]
    segment = int(state["segment"])
    total_steps = int(state["total_steps"])
    macro = state.get("macro_review") or {}
    verdict = str(macro.get("verdict", "fail"))
    macro_summary = str(macro.get("summary", ""))
    macro_findings = list(macro.get("findings", []))
    needs_spec = bool(state.get("needs_spec")) or bool(state.get("questions"))

    await emit_notify(
        workflow_id=wf_id,
        project=project,
        node="build_macro_review",
        round_num=segment,
        phase="end",
        status="needs_spec" if needs_spec else "running",
        verdict=verdict,
        summary=macro_summary,
        detail=macro_summary,
        step=5,
        steps=total_steps,
        facts={
            "segment": segment,
            "findings": len(macro_findings),
        },
    )
    if needs_spec:
        return "route"

    await emit_notify(
        workflow_id=wf_id,
        project=project,
        node="eval",
        round_num=segment,
        phase="start",
        step=total_steps,
        steps=total_steps,
        facts={"segment": segment},
    )
    return "eval"


async def route_build_segment(state: BuildSegmentState) -> dict[str, Any]:
    """Deterministic workflow-side terminal status assignment."""
    if state.get("needs_spec") or state.get("questions"):
        return {"status": "needs_spec"}

    plan_tasks = list(state["plan"]["tasks"])
    task_ids = [str(t["id"]) for t in plan_tasks]
    tasks = state.get("tasks", {})
    all_tasks_ok = all(
        tid in tasks and not tasks[tid].get("commit_violations") and not tasks[tid].get("failed")
        for tid in task_ids
    )
    checks = list(state.get("checks", []))
    checks_ok = (
        bool(state.get("checks_passed"))
        and len(checks) >= len(task_ids)
        and all(c.get("exit_code") == 0 for c in checks)
    )
    task_reviews = state.get("task_reviews", {})
    task_reviews_ok = all(
        tid in task_reviews and task_reviews[tid].get("verdict") == "pass"
        for tid in task_ids
    )
    macro_ok = (
        True
        if len(task_ids) <= 1
        else (
            state.get("macro_review") is not None
            and state["macro_review"].get("verdict") == "pass"
        )
    )
    criteria_order = list(state.get("criteria_order", []))
    acceptance = state.get("acceptance", {})
    ac_ok = all(acceptance.get(ac_id) == "met" for ac_id in criteria_order)

    if (
        bool(state.get("integrate_ok"))
        and all_tasks_ok
        and checks_ok
        and task_reviews_ok
        and macro_ok
        and ac_ok
    ):
        return {"status": "pass"}
    return {"status": "remaining_work"}


def build_build_segment_graph(
    *,
    prepare_fn: Callable[..., Any] | None = None,
    integrate_fn: Callable[..., Any] | None = None,
    checks_fn: Callable[..., Any] | None = None,
    macro_review_fn: Callable[..., Any] | None = None,
    ready_tasks_fn: Callable[[dict[str, Any], set[str], set[str]], list[str]] | None = None,
    activity_metadata: dict[str, Any] | None = None,
    prepare_metadata: dict[str, Any] | None = None,
    checks_metadata: dict[str, Any] | None = None,
) -> StateGraph[BuildSegmentState, Any, Any, Any]:
    """Build the `build_segment` LangGraph StateGraph.

    Effects run as Temporal Activities (`execute_in: "activity"` or via
    `workflow.execute_activity` inside workflow-side orchestrator nodes);
    scheduling, notices, and terminal routing run deterministically in the Workflow.
    """
    if (
        prepare_fn is None
        or integrate_fn is None
        or checks_fn is None
        or macro_review_fn is None
    ):
        from productforge.build_activities import (
            build_macro_review_node,
            checks_node,
            integrate_node,
            prepare_node,
        )

        prepare_fn = prepare_fn or prepare_node
        integrate_fn = integrate_fn or integrate_node
        checks_fn = checks_fn or checks_node
        macro_review_fn = macro_review_fn or build_macro_review_node

    node_meta = dict(activity_metadata or NODE_ACTIVITY_METADATA)
    node_meta["execute_in"] = "activity"
    prep_meta = dict(prepare_metadata or PREPARE_ACTIVITY_METADATA)
    prep_meta["execute_in"] = "activity"
    chk_meta = dict(checks_metadata or CHECKS_ACTIVITY_METADATA)
    chk_meta["execute_in"] = "activity"

    scheduler_fn = ready_tasks_fn or _default_ready_tasks
    node_timeout = node_meta["start_to_close_timeout"]
    node_heartbeat = node_meta["heartbeat_timeout"]
    node_retry = node_meta["retry_policy"]

    async def run_workers_node(state: BuildSegmentState) -> dict[str, Any]:
        wf_id = state["workflow_id"]
        project = state["project"]
        segment = int(state["segment"])
        total_steps = int(state["total_steps"])
        plan = state["plan"]
        tasks_list = list(plan["tasks"])
        tasks_by_id = {str(t["id"]): t for t in tasks_list}
        plan_order = [str(t["id"]) for t in tasks_list]
        tasks_total = len(plan_order)

        done: set[str] = set()
        running: dict[str, asyncio.Task[dict[str, Any]]] = {}
        task_results: dict[str, dict[str, Any]] = dict(state.get("tasks", {}))
        questions: list[dict[str, Any]] = list(state.get("questions", []))
        needs_spec = bool(state.get("needs_spec", False))
        worker_failed = any(task.get("failed") for task in task_results.values())
        last_summary = str(state.get("summary", ""))

        while len(done) < tasks_total or running:
            if not needs_spec and not worker_failed:
                ready = scheduler_fn(plan, set(done), set(running))
                for tid in ready:
                    task = tasks_by_id[tid]
                    await emit_notify(
                        workflow_id=wf_id,
                        project=project,
                        task=tid,
                        node="worker",
                        notice_node_key=f"worker-{tid}",
                        round_num=segment,
                        phase="start",
                        step=1,
                        steps=total_steps,
                        facts={
                            "segment": segment,
                            "tasks_done": len(done),
                            "tasks_total": tasks_total,
                        },
                    )
                    task_criteria = [
                        state["criteria"][ac_id]
                        for ac_id in task.get("ac", [])
                        if ac_id in state["criteria"]
                    ]
                    worker_input = RunWorkerTaskInput(
                        workflow_id=wf_id,
                        project=project,
                        segment=segment,
                        task=task,
                        criteria=task_criteria,
                        spec_sha=state["spec_sha"],
                        requirement_sections={
                            req: state["requirement_sections"][req] for req in task["req"]
                        },
                        target=state["target"],
                        base_commit=state["base_commit"],
                        path=list(plan.get("path", [])),
                        dependency_branches=[
                            str(task_results[dep]["branch"])
                            for dep in dependency_task_ids(plan, tid)
                        ],
                    )
                    running[tid] = asyncio.create_task(
                        workflow.execute_activity(
                            "run_worker_task",
                            worker_input,
                            start_to_close_timeout=node_timeout,
                            heartbeat_timeout=node_heartbeat,
                            retry_policy=node_retry,
                        )
                    )

            if not running:
                break

            completed_futs, _ = await asyncio.wait(
                list(running.values()),
                return_when=asyncio.FIRST_COMPLETED,
            )
            completed_ids = [
                tid for tid in plan_order if tid in running and running[tid] in completed_futs
            ]
            for tid in completed_ids:
                fut = running.pop(tid)
                res = fut.result()
                done.add(tid)
                task_results[tid] = res
                worker_failed = worker_failed or bool(res.get("failed"))
                task_summary = str(res.get("summary", ""))
                if task_summary:
                    last_summary = task_summary
                res_questions = list(res.get("questions", []))
                if res_questions:
                    questions.extend(res_questions)
                task_needs_spec = bool(res.get("needs_spec")) or bool(res_questions)
                if task_needs_spec:
                    needs_spec = True
                await emit_notify(
                    workflow_id=wf_id,
                    project=project,
                    task=tid,
                    node="worker",
                    notice_node_key=f"worker-{tid}",
                    round_num=segment,
                    phase="end",
                    status=(
                        "needs_spec" if task_needs_spec
                        else "remaining_work" if res.get("failed") else "running"
                    ),
                    summary=task_summary,
                    detail=task_summary,
                    step=1,
                    steps=total_steps,
                    facts={
                        "segment": segment,
                        "tasks_done": len(done),
                        "tasks_total": tasks_total,
                    },
                )

        return {
            "tasks": task_results,
            "questions": questions,
            "needs_spec": needs_spec,
            "summary": last_summary,
        }

    async def review_tasks_node(state: BuildSegmentState) -> dict[str, Any]:
        wf_id = state["workflow_id"]
        project = state["project"]
        segment = int(state["segment"])
        total_steps = int(state["total_steps"])
        plan = state["plan"]

        task_reviews: dict[str, dict[str, Any]] = dict(state.get("task_reviews", {}))
        findings: list[dict[str, Any]] = list(state.get("findings", []))
        questions: list[dict[str, Any]] = list(state.get("questions", []))
        needs_spec = bool(state.get("needs_spec", False))
        last_summary = str(state.get("summary", ""))

        for task in plan["tasks"]:
            tid = str(task["id"])
            await emit_notify(
                workflow_id=wf_id,
                project=project,
                task=tid,
                node="task_review",
                notice_node_key=f"task_review-{tid}",
                round_num=segment,
                phase="start",
                step=4,
                steps=total_steps,
                facts={"segment": segment},
            )
            task_criteria = [
                state["criteria"][ac_id]
                for ac_id in task.get("ac", [])
                if ac_id in state["criteria"]
            ]
            res = await workflow.execute_activity(
                "run_task_review",
                RunTaskReviewInput(
                    workflow_id=wf_id,
                    project=project,
                    segment=segment,
                    task=task,
                    task_result=state["tasks"][tid],
                    criteria=task_criteria,
                    checks=list(state.get("checks", [])),
                    spec_sha=state["spec_sha"],
                    requirement_sections={
                        req: state["requirement_sections"][req] for req in task["req"]
                    },
                    integration_worktree=state["target"]["integration_worktree"],
                    base_commit=str(state["tasks"][tid].get("start_commit") or state["base_commit"]),
                ),
                start_to_close_timeout=node_timeout,
                heartbeat_timeout=node_heartbeat,
                retry_policy=node_retry,
            )
            task_reviews[tid] = res
            res_findings = list(res.get("findings", []))
            findings.extend(res_findings)
            res_questions = list(res.get("questions", []))
            if res_questions:
                questions.extend(res_questions)
            res_needs_spec = bool(res.get("needs_spec")) or bool(res_questions)
            if res_needs_spec:
                needs_spec = True
            rev_summary = str(res.get("summary", ""))
            if rev_summary:
                last_summary = rev_summary

            await emit_notify(
                workflow_id=wf_id,
                project=project,
                task=tid,
                node="task_review",
                notice_node_key=f"task_review-{tid}",
                round_num=segment,
                phase="end",
                status="needs_spec" if res_needs_spec else "running",
                verdict=str(res.get("verdict", "fail")),
                summary=rev_summary,
                detail=rev_summary,
                step=4,
                steps=total_steps,
                facts={
                    "segment": segment,
                    "findings": len(res_findings),
                },
            )
            if needs_spec:
                break

        return {
            "task_reviews": task_reviews,
            "findings": findings,
            "questions": questions,
            "needs_spec": needs_spec,
            "summary": last_summary,
        }

    async def eval_node(state: BuildSegmentState) -> dict[str, Any]:
        wf_id = state["workflow_id"]
        project = state["project"]
        segment = int(state["segment"])
        total_steps = int(state["total_steps"])
        criteria = state["criteria"]
        criteria_order = list(state["criteria_order"])

        eval_out = await workflow.execute_activity(
            "evaluate_acceptance",
            EvalInput(
                workflow_id=wf_id,
                project=project,
                worktree=state["target"]["integration_worktree"],
                criteria=[criteria[ac_id] for ac_id in criteria_order],
                path=list(state["plan"].get("path", [])),
                segment=segment,
            ),
            start_to_close_timeout=EVAL_ACTIVITY_TIMEOUT,
            retry_policy=node_retry,
        )

        raw_results = list(eval_out.get("results", []))
        by_ac: dict[str, dict[str, Any]] = {}
        for item in raw_results:
            by_ac[str(item["ac"])] = item

        # Evidence collection never decides acceptance, including old activity
        # results that may carry a met/unmet status. Review every cited AC.
        acceptance: dict[str, str] = {}
        pending = [
            by_ac.get(ac_id, {
                "ac": ac_id,
                "status": "pending_review",
                "command": criteria[ac_id].get("command"),
                "exit_code": None,
                "stdout_tail": "",
                "stderr_tail": "Missing from evaluate_acceptance output",
                "evidence_file": None,
            })
            for ac_id in criteria_order
        ]

        findings = list(state.get("findings", []))
        questions = list(state.get("questions", []))
        needs_spec = bool(state.get("needs_spec", False))
        eval_review_res: dict[str, Any] | None = None
        eval_summary = ""

        if pending:
            eval_review_res = await workflow.execute_activity(
                "run_eval_review",
                EvalReviewInput(
                    workflow_id=wf_id,
                    project=project,
                    segment=segment,
                    worktree=state["target"]["integration_worktree"],
                    pending=pending,
                    path=list(state["plan"].get("path", [])),
                    spec_sha=state["spec_sha"],
                    requirement_sections={
                        str(criteria[str(item["ac"])]["req"]):
                            state["requirement_sections"][str(criteria[str(item["ac"])]["req"])]
                        for item in pending
                    },
                    criteria={
                        str(item["ac"]): criteria[str(item["ac"])]
                        for item in pending
                        if str(item["ac"]) in criteria
                    },
                ),
                start_to_close_timeout=node_timeout,
                heartbeat_timeout=node_heartbeat,
                retry_policy=node_retry,
            )
            eval_summary = str(eval_review_res.get("summary", ""))
            judgments: dict[str, list[dict[str, Any]]] = {}
            for judgment in eval_review_res.get("judgments", []):
                judgments.setdefault(str(judgment["ac"]), []).append(judgment)
            for ac_id in criteria_order:
                entries = judgments.get(ac_id, [])
                if len(entries) != 1:
                    j_status = "unmet"
                    reason = (
                        "Missing eval_review judgment"
                        if not entries else "Duplicate eval_review judgments"
                    )
                else:
                    judgment = entries[0]
                    j_status = str(judgment["status"])
                    reason = str(judgment["reason"])
                    if j_status not in ("met", "unmet"):
                        j_status = "unmet"
                        reason = "Invalid eval_review judgment status"
                acceptance[ac_id] = j_status
                if j_status == "unmet":
                    findings.append({
                        "severity": "high",
                        "requirement": str(criteria[ac_id]["req"]),
                        "text": f"{ac_id}: {reason}",
                    })
            new_questions = list(eval_review_res.get("questions", []))
            if new_questions:
                questions.extend(new_questions)
            if eval_review_res.get("needs_spec") or new_questions:
                needs_spec = True

        ac_total = len(criteria_order)
        ac_met = sum(1 for ac_id in criteria_order if acceptance.get(ac_id) == "met")
        all_met = ac_met == ac_total

        await emit_notify(
            workflow_id=wf_id,
            project=project,
            node="eval",
            round_num=segment,
            phase="end",
            status="needs_spec" if needs_spec else "running",
            verdict="pass" if all_met else "fail",
            summary=eval_summary,
            detail=eval_summary or f"met={ac_met}/{ac_total}",
            step=total_steps,
            steps=total_steps,
            facts={
                "segment": segment,
                "ac_met": ac_met,
                "ac_total": ac_total,
            },
        )

        out: dict[str, Any] = {
            "eval_raw": eval_out,
            "eval_review": eval_review_res,
            "acceptance": acceptance,
            "findings": findings,
            "questions": questions,
            "needs_spec": needs_spec,
        }
        # Evaluation's summary describes acceptance evidence. Preserve the
        # segment-wide review summary for the workflow result and end notice.
        return out

    g: StateGraph[BuildSegmentState, Any, Any, Any] = StateGraph(BuildSegmentState)
    g.add_node("prepare", prepare_fn, metadata=dict(prep_meta))
    g.add_node("run_workers", run_workers_node, metadata={"execute_in": "workflow"})
    g.add_node("integrate", integrate_fn, metadata=dict(node_meta))
    g.add_node("checks", checks_fn, metadata=dict(chk_meta))
    g.add_node("review", review_tasks_node, metadata={"execute_in": "workflow"})
    g.add_node("macro_review", macro_review_fn, metadata=dict(node_meta))
    g.add_node("eval", eval_node, metadata={"execute_in": "workflow"})
    g.add_node("route", route_build_segment, metadata={"execute_in": "workflow"})

    g.add_edge(START, "prepare")
    g.add_edge("prepare", "run_workers")
    g.add_conditional_edges(
        "run_workers",
        after_run_workers,
        {"integrate": "integrate", "route": "route"},
    )
    g.add_conditional_edges(
        "integrate",
        after_integrate,
        {"checks": "checks", "route": "route"},
    )
    g.add_conditional_edges(
        "checks",
        after_checks,
        {"review": "review"},
    )
    g.add_conditional_edges(
        "review",
        after_review,
        {"macro_review": "macro_review", "eval": "eval", "route": "route"},
    )
    g.add_conditional_edges(
        "macro_review",
        after_macro_review,
        {"eval": "eval", "route": "route"},
    )
    g.add_edge("eval", "route")
    g.add_edge("route", END)
    return g
