"""Temporal Workflow definition for ProductForge build segments."""

from __future__ import annotations

from typing import Any

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from langgraph.checkpoint.memory import InMemorySaver
    from temporalio.langgraph import graph

from productforge.graph import emit_notify
from productforge.models import BUILD_SEGMENT_GRAPH_NAME, BuildSegmentInput, BuildSegmentState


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
