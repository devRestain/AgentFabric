"""Shared specification snapshot Activity."""

from pathlib import Path
from typing import Any

from temporalio import activity

from productforge.config import validate_project_id
from productforge.git_ops import head_commit
from productforge.models import SpecSnapshotInput


@activity.defn(name="compute_spec_snapshot")
async def compute_spec_snapshot_activity(params: SpecSnapshotInput) -> dict[str, Any]:
    """Compute productforge.gate.spec_digest and current HEAD commit SHA."""
    import productforge.gate as gate

    project = validate_project_id(params.project)
    wt = Path(params.worktree)
    digest = gate.spec_digest(wt / project)
    commit = await head_commit(wt)
    return {"digest": digest, "commit": commit}
