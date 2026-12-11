"""Closed dispatch table for the Work interpreter."""

from productforge import build_method, spec_cycle_method, spec_outline_method
from productforge.work_method import Method

METHODS: dict[tuple[str, int], Method] = {
    ("build", 1): build_method.BuildMethod(),
    ("spec_outline", 1): spec_outline_method.METHOD,
    ("spec_cycle", 1): spec_cycle_method.METHOD,
}
SPEC_CAPABILITIES = {**spec_outline_method.CAPABILITIES, **spec_cycle_method.CAPABILITIES}


def core_graph_definition(definition: dict) -> dict:
    """Adapt managerless fixed graphs to the current OperationKit validator.

    Core allows fixed Team methods, but OperationKit work 2 still requires a
    manager_executor_id on every Team. This local validation-only id is not a
    role, candidate, assignment, launch binding or saved Team field.
    """
    if "manager_executor_id" in definition:
        return definition
    return {**definition, "manager_executor_id": "productforge.interpreter"}
