"""Closed dispatch table for the Work interpreter."""

from productforge import build_method, build_plan_method, spec_cycle_method, spec_outline_method
from productforge.work_method import Method

METHODS: dict[tuple[str, int], Method] = {
    ("build", 1): build_method.BuildMethod(),
    ("build_plan", 1): build_plan_method.METHOD,
    ("spec_outline", 1): spec_outline_method.METHOD,
    ("spec_cycle", 1): spec_cycle_method.METHOD,
}
SPEC_CAPABILITIES = {**spec_outline_method.CAPABILITIES, **spec_cycle_method.CAPABILITIES}
