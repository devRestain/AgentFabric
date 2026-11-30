"""Temporal Workflow definitions for ProductForge SPEC_LOOP and BUILD_LOOP."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

with workflow.unsafe.imports_passed_through():
    from langgraph.checkpoint.memory import InMemorySaver
    from temporalio.langgraph import graph

from productforge.graph import NODE_ACTIVITY_METADATA, emit_notify
from productforge.models import (
    BUILD_SEGMENT_GRAPH_NAME,
    SPEC_ROUND_GRAPH_NAME,
    BuildSegmentInput,
    BuildSegmentState,
    ChangeActivityInput,
    CommitSpecInput,
    MacroReviewActivityInput,
    ReadinessGateInput,
    SpecMacroReviewInput,
    SpecChangeInput,
    SpecRoundInput,
    SpecRoundState,
    SpecSnapshotInput,
)

SHORT_ACTIVITY_TIMEOUT = timedelta(seconds=30)
SHORT_ACTIVITY_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=10),
    maximum_attempts=3,
)


@workflow.defn
class SpecRoundWorkflow:
    """Runs the registered LangGraph `spec_round` graph durably on Temporal."""

    @workflow.run
    async def run(self, params: SpecRoundInput) -> dict[str, Any]:
        wf_id = workflow.info().workflow_id
        budget = params.budget if params.budget > 0 else 2
        if type(params.level) is not int or params.level not in (0, 1, 2):
            raise ApplicationError("level must be 0, 1 or 2", non_retryable=True)

        initial_state: SpecRoundState = {
            "workflow_id": wf_id,
            "project": params.project,
            "task": params.task,
            "worktree": params.worktree,
            "brief": params.brief,
            "requirements": list(params.requirements),
            "level": params.level,
            "budget": budget,
            "round": 1,
            "status": "running",
            "commit": "",
            "files": [],
            "issues": [],
            "addressed": [],
            "findings": [],
            "open_high_issues": 0,
            "verdict": "",
            "needs_human": False,
            "questions": [],
            "summary": "",
            "results_dir": "",
            "node_log": [],
        }

        await emit_notify(
            workflow_id=wf_id,
            project=params.project,
            task=params.task,
            budget=budget,
            level=params.level,
            node="draft",
            round_num=1,
            phase="start",
        )

        # LangGraph in-memory checkpointer only; Temporal owns durability.
        compiled = graph(SPEC_ROUND_GRAPH_NAME).compile(checkpointer=InMemorySaver())
        final_state = await compiled.ainvoke(
            initial_state,
            config={"configurable": {"thread_id": wf_id}},
        )

        status = str(final_state["status"])
        final_round = int(final_state["round"])
        summary = str(final_state.get("summary", ""))
        # Completed pre-level histories have no extra commit command.
        if workflow.patched("spec-flow-level-record-v1"):
            level_commit = await workflow.execute_activity(
                "commit_spec",
                CommitSpecInput(
                    worktree=params.worktree, project=params.project,
                    node=f"level_{params.level}", round=final_round,
                    level_record={
                        "level": params.level, "result": status, "workflow_id": wf_id,
                        "date": workflow.now().isoformat(),
                    },
                ),
                start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
                retry_policy=SHORT_ACTIVITY_RETRY,
            )
            final_state["commit"] = str(level_commit["commit"])
        await emit_notify(
            workflow_id=wf_id,
            project=params.project,
            task=params.task,
            budget=budget,
            level=params.level,
            node="workflow",
            round_num=final_round,
            phase="end",
            status=status,
            verdict=str(final_state.get("verdict", "")),
            detail=summary,
            summary=summary,
            facts={
                "open_high_issues": int(final_state.get("open_high_issues", 0)),
                "questions": len(final_state.get("questions", [])),
                "commit": str(final_state.get("commit", ""))[:7],
            },
        )

        return {
            "status": status,
            "round": final_round,
            "commit": str(final_state.get("commit", "")),
            "open_high_issues": int(final_state.get("open_high_issues", 0)),
            "questions": list(final_state.get("questions", [])),
            "summary": summary,
            "results_dir": str(final_state.get("results_dir", "")),
        }


@workflow.defn
class SpecMacroReviewWorkflow:
    """Computes spec_digest, runs macro_reviewer (Opus), and evaluates the readiness gate."""

    @workflow.run
    async def run(self, params: SpecMacroReviewInput) -> dict[str, Any]:
        wf_id = workflow.info().workflow_id

        snapshot = await workflow.execute_activity(
            "compute_spec_snapshot",
            SpecSnapshotInput(worktree=params.worktree, project=params.project),
            start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
            retry_policy=SHORT_ACTIVITY_RETRY,
        )
        digest = str(snapshot["digest"])
        commit = str(snapshot["commit"])

        await emit_notify(
            workflow_id=wf_id,
            project=params.project,
            task="",
            node="macro_review",
            round_num=1,
            phase="start",
            detail=f"digest={digest}",
        )

        macro_result = await workflow.execute_activity(
            "macro_review",
            MacroReviewActivityInput(
                workflow_id=wf_id,
                project=params.project,
                worktree=params.worktree,
                digest=digest,
                commit=commit,
                open_high_issues=params.open_high_issues,
                focus=list(params.focus),
            ),
            start_to_close_timeout=NODE_ACTIVITY_METADATA["start_to_close_timeout"],
            heartbeat_timeout=NODE_ACTIVITY_METADATA["heartbeat_timeout"],
            retry_policy=NODE_ACTIVITY_METADATA["retry_policy"],
        )

        verdict = str(macro_result["verdict"])
        summary = str(macro_result.get("summary", ""))
        findings = list(macro_result.get("findings", []))

        await emit_notify(
            workflow_id=wf_id,
            project=params.project,
            task="",
            node="macro_review",
            round_num=1,
            phase="end",
            status="running",
            verdict=verdict,
            detail=summary,
            summary=summary,
            facts={"findings": len(findings)},
        )

        await emit_notify(
            workflow_id=wf_id,
            project=params.project,
            node="readiness_gate",
            round_num=1,
            phase="start",
        )

        gate_result = await workflow.execute_activity(
            "run_readiness_gate",
            ReadinessGateInput(
                worktree=params.worktree,
                project=params.project,
                open_high_issues=params.open_high_issues,
                macro={
                    "verdict": verdict,
                    "digest": str(macro_result.get("digest", "")),
                },
            ),
            start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT,
            retry_policy=SHORT_ACTIVITY_RETRY,
        )

        ready_for_pr = (
            bool(gate_result.get("ready"))
            and verdict == "pass"
            and str(macro_result.get("digest", "")) == digest
        )

        await emit_notify(
            workflow_id=wf_id,
            project=params.project,
            node="readiness_gate",
            round_num=1,
            phase="end",
            verdict="pass" if ready_for_pr else "fail",
            facts={"gate_failures": len(gate_result.get("failures", []))},
        )

        await emit_notify(
            workflow_id=wf_id,
            project=params.project,
            task="",
            node="workflow",
            round_num=1,
            phase="end",
            status="ready_for_pr" if ready_for_pr else "not_ready",
            verdict=verdict,
            detail=summary,
            summary=summary,
            facts={
                "digest": digest.removeprefix("sha256:")[:12],
                "gate_failures": len(gate_result.get("failures", [])),
            },
        )

        return {
            "verdict": verdict,
            "digest": digest,
            "commit": commit,
            "findings": findings,
            "gate": {
                "ready": bool(gate_result.get("ready")),
                "failures": list(gate_result.get("failures", [])),
            },
            "ready_for_pr": ready_for_pr,
        }


@workflow.defn
class SpecChangeWorkflow:
    """One lane-1 write, commit, exact-digest atomic review and submission gate."""

    @workflow.run
    async def run(self, params: SpecChangeInput) -> dict[str, Any]:
        if params.budget != 1:
            raise ApplicationError("lane 1 has exactly one write/review (budget=1)", non_retryable=True)
        wf_id = workflow.info().workflow_id
        pane_input = ChangeActivityInput(
            workflow_id=wf_id, project=params.project,
            change=params.change, worktree=params.worktree,
        )
        questions: list[dict[str, Any]] = []

        async def notice(node: str, phase: str, **kwargs: Any) -> None:
            await emit_notify(
                workflow_id=wf_id, project=params.project, task=params.change,
                node=node, round_num=1, phase=phase, **kwargs,
            )

        await notice("apply_change", "start")
        applied = await workflow.execute_activity(
            "apply_change", pane_input, **NODE_ACTIVITY_METADATA_ARGS,
        )
        questions.extend(applied.get("questions", []))
        committed = await workflow.execute_activity(
            "commit_spec",
            CommitSpecInput(
                worktree=params.worktree, project=params.project,
                node="apply_change", round=1, change=params.change,
            ),
            start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT, retry_policy=SHORT_ACTIVITY_RETRY,
        )
        snapshot = await workflow.execute_activity(
            "compute_spec_snapshot",
            SpecSnapshotInput(worktree=params.worktree, project=params.project),
            start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT, retry_policy=SHORT_ACTIVITY_RETRY,
        )
        digest = str(snapshot["digest"])
        summary = str(applied.get("summary", ""))
        needs_human = bool(applied.get("needs_human")) or any(q.get("blocking") for q in questions)
        await notice("apply_change", "end", status="needs_human" if needs_human else "running", summary=summary)
        review: dict[str, Any] = {}
        gate: dict[str, Any] = {"ready": False, "failures": ["human input is required"]}
        if not needs_human:
            pane_input.digest = digest
            pane_input.commit = str(committed["commit"])
            await notice("change_review", "start")
            review = await workflow.execute_activity(
                "change_review", pane_input, **NODE_ACTIVITY_METADATA_ARGS,
            )
            questions.extend(review.get("questions", []))
            needs_human = bool(review.get("needs_human")) or any(q.get("blocking") for q in questions)
            summary = str(review.get("summary", ""))
            await notice("change_review", "end", verdict=str(review.get("verdict", "")),
                         status="needs_human" if needs_human else "running", summary=summary)
            if not needs_human:
                await notice("readiness_gate", "start")
                gate = await workflow.execute_activity(
                    "run_readiness_gate",
                    ReadinessGateInput(
                        worktree=params.worktree, project=params.project,
                        open_high_issues=sum(f.get("severity") == "high" for f in review.get("findings", [])),
                        macro={"verdict": review.get("verdict"), "digest": review.get("digest")},
                    ),
                    start_to_close_timeout=SHORT_ACTIVITY_TIMEOUT, retry_policy=SHORT_ACTIVITY_RETRY,
                )
                await notice("readiness_gate", "end", verdict="pass" if gate.get("ready") else "fail",
                             facts={"gate_failures": len(gate.get("failures", []))})
        ready = (not needs_human and bool(gate.get("ready"))
                 and review.get("verdict") == "pass" and review.get("digest") == digest)
        status = "needs_human" if needs_human else "ready_for_pr" if ready else "not_ready"
        await notice("workflow", "end", status=status, verdict=str(review.get("verdict", "")), summary=summary,
                     facts={"questions": len(questions), "digest": digest.removeprefix("sha256:")[:12],
                            "gate_failures": len(gate.get("failures", []))})
        return {"status": status, "digest": digest, "gate": gate, "summary": summary,
                "questions": questions}


# Only the Activity execution options, without LangGraph's execute_in metadata.
NODE_ACTIVITY_METADATA_ARGS = {
    key: NODE_ACTIVITY_METADATA[key]
    for key in ("start_to_close_timeout", "heartbeat_timeout", "retry_policy")
}


@workflow.defn
class BuildSegmentWorkflow:
    """Runs the registered LangGraph `build_segment` graph durably on Temporal."""

    @workflow.run
    async def run(self, params: BuildSegmentInput) -> dict[str, Any]:
        wf_id = workflow.info().workflow_id
        raw_plan = dict(params.plan) if isinstance(params.plan, dict) else {}
        raw_seg = raw_plan.get("segment")
        initial_segment = raw_seg if type(raw_seg) is int and raw_seg >= 1 else 1
        raw_tasks = raw_plan.get("tasks")
        initial_steps = 6 if isinstance(raw_tasks, list) and len(raw_tasks) > 1 else 5

        initial_state: BuildSegmentState = {
            "workflow_id": wf_id,
            "project": params.project,
            "plan": raw_plan,
            "specs_repo": params.specs_repo,
            "target": dict(params.target) if isinstance(params.target, dict) else {},
            "segment": initial_segment,
            "spec_sha": "",
            "criteria": {},
            "criteria_order": [],
            "base_commit": "",
            "integration_head": "",
            "total_steps": initial_steps,
            "tasks": {},
            "integrate_ok": False,
            "integrate_summary": "",
            "integrate_conflicts": 0,
            "merged_tasks": [],
            "checks": [],
            "checks_passed": False,
            "task_reviews": {},
            "macro_review": None,
            "eval_raw": None,
            "eval_review": None,
            "acceptance": {},
            "findings": [],
            "questions": [],
            "needs_spec": False,
            "status": "running",
            "summary": "",
        }

        # LangGraph in-memory checkpointer only; Temporal owns durability.
        compiled = graph(BUILD_SEGMENT_GRAPH_NAME).compile(checkpointer=InMemorySaver())
        final_state = await compiled.ainvoke(
            initial_state,
            config={"configurable": {"thread_id": wf_id}},
        )

        status = str(final_state["status"])
        segment = int(final_state["segment"])
        integration_head = str(final_state.get("integration_head", ""))
        checks = list(final_state.get("checks", []))
        checks_total = len(checks)
        checks_passed = sum(1 for c in checks if c.get("exit_code") == 0)
        criteria_order = list(final_state.get("criteria_order", []))
        acceptance = dict(final_state.get("acceptance", {}))
        ac_total = len(criteria_order)
        ac_met = sum(1 for ac_id in criteria_order if acceptance.get(ac_id) == "met")
        findings = list(final_state.get("findings", []))
        questions = list(final_state.get("questions", []))
        summary = str(final_state.get("summary", ""))

        await emit_notify(
            workflow_id=wf_id,
            project=params.project,
            task="",
            node="workflow",
            round_num=segment,
            phase="end",
            status=status,
            verdict="pass" if status == "pass" else "fail",
            detail=summary,
            summary=summary,
            facts={
                "segment": segment,
                "commit": integration_head[:7],
                "checks_passed": checks_passed,
                "checks_total": checks_total,
                "ac_met": ac_met,
                "ac_total": ac_total,
                "findings": len(findings),
                "questions": len(questions),
            },
        )

        return {
            "status": status,
            "segment": segment,
            "integration_head": integration_head,
            "tasks": dict(final_state.get("tasks", {})),
            "checks": checks,
            "acceptance": acceptance,
            "findings": findings,
            "questions": questions,
            "summary": summary,
        }
