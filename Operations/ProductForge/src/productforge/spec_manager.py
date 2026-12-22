"""Compose one full Spec Cycle from pinned rework, without opening the Specs worktree."""

from __future__ import annotations

import json
from pathlib import Path

from temporalio import activity
from temporalio.exceptions import ApplicationError

from productforge import config, integration_plan, schemas
from productforge.hc_client import HcClient, PaneOutputError, ProviderLimitError, run_interactive_node
from productforge.spec_feature_graph import SPEC_CYCLE_COMPOSE_ACTIVITY, ComposeSpecCycleInput, ComposeSpecCycleOutput
from productforge.work_method import DEFINITE_FAILURE, PROVIDER_LIMIT


def _prompt(params: ComposeSpecCycleInput) -> str:
    data = {
        "project": params.project, "cycle": params.cycle, "remaining_segments": params.remaining_segments,
        "features": params.feature_summaries, "relation_groups": params.relation_groups,
        "file_sizes_bytes": params.file_sizes, "answered_questions": params.answered_questions,
        "rework": params.rework,
    }
    return (
        "Allocate open rework for this one cycle. Use only the input JSON as data; do not open or review the spec.\n"
        "Assign each direction to exactly its code-derived `affected_features`, or defer it whole. Do not assign "
        "directions that change a shared file, have no affected features, or have an unanswered owner question. "
        "An answered direction can have affected features even when `changes` is empty. Deferring a direction "
        "does not prevent assigning a feature's other directions. Assign or defer each adjustment directive. "
        "A feature's own items attach automatically when it is assigned; to defer them use the feature ID.\n"
        "Group related interfaces, keep the cited definition owner, and give each feature one short outcome. "
        "A direction's owner answer takes precedence over its rule, and both override the goal. "
        "Optional after entries are ordering hints for related assignments; "
        "code derives dependencies and references. Defer work that does not fit, with a concrete reason.\n"
        "Never ask questions, add or change rules, or edit other files. Return only the plan JSON with a short "
        "Korean summary.\n\n"
        f"Result JSON schema:\n{schemas.schema_json(schemas.SPEC_CYCLE_PLAN_SCHEMA)}\n\n"
        f"Input data JSON:\n{json.dumps(data, ensure_ascii=False, indent=2)}\n"
    )


async def run_compose_spec_cycle(params: ComposeSpecCycleInput, *, root: Path | None = None,
                                 hc: HcClient | None = None) -> ComposeSpecCycleOutput:
    """Run the admitted Manager pane with the shared single corrective turn."""
    base = config.repo_root() if root is None else Path(root).resolve()
    if len(params.role_bindings) != 1:
        raise ValueError("Cycle composition requires exactly the admitted Manager role binding")
    role, refs = next(iter(params.role_bindings.items()))
    if refs != [params.executor_ref]:
        raise ValueError("Cycle composition executor must match the admitted Manager role binding")
    if type(params.cycle) is not int or params.cycle < 1:
        raise ValueError("Cycle composition requires a positive cycle number")
    run_dir = config.run_dir(params.workflow_id, base) / "compose" / f"C-{params.cycle}"
    result_path = run_dir / "manager.json"
    node = schemas.SPEC_CYCLE_PLAN_SCHEMA
    for path in (result_path, run_dir / "launches.jsonl", run_dir / "prompts" / f"{node}_r{params.cycle}.md"):
        if path.resolve() != path:
            raise ValueError("Cycle composition State must not traverse symlinks")
    features = [row["feature"] for row in params.feature_summaries]

    def validate(output: dict) -> None:
        errors = integration_plan.validate_plan(output, params.rework, features, answered_questions=params.answered_questions)
        if errors:
            raise ValueError("\n".join(errors))

    token = schemas.result_validator.set(validate)
    try:
        try:
            output = await run_interactive_node(
                role=role, node=node, prompt=_prompt(params), result_path=result_path,
                workflow_id=params.workflow_id, round_num=params.cycle, cwd=run_dir, run_dir=run_dir,
                hc=hc, check_files=False, slot=True, slot_root=base, role_bindings=params.role_bindings,
                executor_ref=params.executor_ref,
            )
        except PaneOutputError as error:
            return ComposeSpecCycleOutput(errors=error.validation_error.splitlines())
    finally:
        schemas.result_validator.reset(token)
    return ComposeSpecCycleOutput(plan=output)


@activity.defn(name=SPEC_CYCLE_COMPOSE_ACTIVITY)
async def compose_spec_cycle_activity(params: ComposeSpecCycleInput) -> ComposeSpecCycleOutput:
    try:
        return await run_compose_spec_cycle(params)
    except ProviderLimitError:
        raise ApplicationError("Provider reported a usage limit", type=PROVIDER_LIMIT, non_retryable=True) from None
    except ValueError as error:
        raise ApplicationError(str(error), type=DEFINITE_FAILURE, non_retryable=True) from None
