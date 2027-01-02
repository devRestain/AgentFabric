"""Compose one full Spec Cycle from pinned rework; the Manager itself never opens the Specs worktree."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from temporalio import activity
from temporalio.exceptions import ApplicationError

from productforge import config, integration_plan, schemas, spec_graph, terms as project_terms
from productforge.hc_client import HcClient, PaneOutputError, ProviderLimitError, run_interactive_node
from productforge.spec_feature_graph import SPEC_CYCLE_COMPOSE_ACTIVITY, ComposeSpecCycleInput, ComposeSpecCycleOutput
from productforge.work_method import DEFINITE_FAILURE, PROVIDER_LIMIT


def _prompt(params: ComposeSpecCycleInput) -> str:
    # The name table carries these findings once, with the text around each use.
    named = {f"{use['at']}: {spec_graph.undefined_name(name)}"
             for name, uses in params.shared_names.items() for use in uses.values()}
    own_items = {}
    for fid, items in params.rework["own_items"].items():
        rows = [item for item in items if item["text"] not in named]
        if count := len(items) - len(rows):
            rows.append({"feature": fid, "text": f"Define or link {count} names from shared_names."})
        own_items[fid] = rows
    data = {
        "project": params.project, "cycle": params.cycle, "remaining_segments": params.remaining_segments,
        "features": params.feature_summaries,
        "file_sizes_bytes": params.file_sizes, "answered_questions": params.answered_questions,
        "rework": {**{key: rows for key, rows in params.rework.items() if key != "notes"}, "own_items": own_items},
        "shared_names": params.shared_names, "feature_links": params.feature_links,
    }
    return (
        "Allocate open rework for this one cycle. Use only the input JSON as data; do not open or review the spec.\n"
        "Assign each direction's supplied feature edits to exactly its code-derived `affected_features`, or defer that part whole. "
        "Do not allocate edits to shared files. "
        "An answered direction can have affected features even when `changes` is empty. Deferring a direction "
        "does not prevent assigning a feature's other directions. Assign or defer each adjustment directive. "
        "A feature's own items attach automatically when it is assigned; to defer them use the feature ID.\n"
        "Assign every open item that can be done now, and an all-feature directive to every feature. Unrelated features run in "
        "parallel, so a large round alone is not a reason to defer. Defer only with a cause: `dependency` (needs a result this "
        "round cannot give), `owner_decision` or `limit` (a limit stated in the input).\n"
        "`shared_names` are identifiers used by several features that no 기준 defines yet. For each one that needs a definition, "
        "list it in `defines` of the one feature whose behaviour would have to change if its meaning changed, even one that is "
        "not listed as a user, and assign that feature in this round. An owner directive about who defines names comes first. Skip ordinary words and tool names.\n"
        "Give each feature one short outcome and keep the cited definition owner. "
        "A direction's owner answer takes precedence over its rule, and both override the goal. "
        "Code already lets the feature that edits a direction's authority file, or defines a shared name, go before the features that follow it; "
        "features that use a listed name nobody defines run one after another, and all others run at the same time. Use `after` with `after_reason` only for a feature that cannot be written "
        "without text that another one changes in this round and that no direction cites as its authority; every extra wait makes "
        "the round longer. `feature_links` shows who reads whom.\n"
        "When several directions describe one gap, for example the same missing step seen from two features, group them in "
        "`same_cause` and name the `feature` that writes the one rule; the others wait for it and link to it. Group by cause, "
        "not because directions touch the same file, and omit the field when there is no such group.\n"
        "`directive_features` lists the features that an adjustment directive names: assign it to all of them and no other, or defer it. "
        "`story_features` says whom a story concerns; you still decide where each of its other directives goes.\n"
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

    terms = await asyncio.to_thread(project_terms.read, params.worktree, params.project, params.base_commit)

    def validate(output: dict) -> None:
        errors = integration_plan.validate_plan(output, params.rework, features, answered_questions=params.answered_questions,
                                                shared_names=params.shared_names)
        if errors:
            raise ValueError("\n".join(errors))

    token = schemas.result_validator.set(validate)
    try:
        try:
            output = await run_interactive_node(
                role=role, node=node, prompt=_prompt(params), result_path=result_path,
                workflow_id=params.workflow_id, round_num=params.cycle, cwd=run_dir, run_dir=run_dir,
                hc=hc, check_files=False, slot=True, slot_root=base, role_bindings=params.role_bindings,
                executor_ref=params.executor_ref, terms=terms,
            )
        except PaneOutputError as error:
            return ComposeSpecCycleOutput(errors=error.validation_error.splitlines(), terms=terms.digest)
    finally:
        schemas.result_validator.reset(token)
    return ComposeSpecCycleOutput(plan=output, terms=terms.digest)


@activity.defn(name=SPEC_CYCLE_COMPOSE_ACTIVITY)
async def compose_spec_cycle_activity(params: ComposeSpecCycleInput) -> ComposeSpecCycleOutput:
    try:
        return await run_compose_spec_cycle(params)
    except ProviderLimitError:
        raise ApplicationError("Provider reported a usage limit", type=PROVIDER_LIMIT, non_retryable=True) from None
    except ValueError as error:
        raise ApplicationError(str(error), type=DEFINITE_FAILURE, non_retryable=True) from None
