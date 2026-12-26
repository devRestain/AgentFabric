"""Stand-in for the feature child workflow.

Temporal's sandbox imports the module of a workflow again for every run, so this module stays
separate from the test files: defined there, each run also imported pytest and the whole test.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from temporalio import workflow

from productforge.models import SpecFeatureInput


@workflow.defn(name="SpecFeatureWorkflow")
class StubFeatureWorkflow:
    @workflow.run
    async def run(self, params: SpecFeatureInput) -> dict[str, Any]:
        return await workflow.execute_activity(
            "stub_feature_step", params, start_to_close_timeout=timedelta(seconds=20),
        )
