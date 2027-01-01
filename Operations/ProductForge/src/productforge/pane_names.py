"""Terminal names that say which feature or project a worker serves and what it does.

`<target>.<step>.r<round>.<tag>`, for example `mailbox-intake.review.r2.k3f92a`. The tag separates runs
and nodes that would otherwise read the same. Names are deterministic: reconciliation, workspaces and
lock reclaim derive them again from the same identity.
"""

from __future__ import annotations

import hashlib
import re

from productforge.schemas import resolve_schema_name

MAX_LENGTH = 32  # hc's limit
_TAG_CHARS = "0123456789abcdefghijklmnopqrstuvwxyz"
_FEATURE = re.compile(r"\.feature\.([a-z0-9_-]+)\.n[0-9]+$")
_PROJECT = re.compile(r"^(?:pf-)?pf\.([a-z0-9_-]+)\.b[0-9]+")
_WORK = re.compile(r"^pf-pf\.([a-z0-9_-]+\.b[0-9]+)-r[0-9]+$")
_TASK = re.compile(r"^(?:worker|task_review|build_review)-(.+)$")
_STEPS = {
    "outline": "outline",
    "slice_outline": "outline",
    "slice_investigation": "investigate",
    "detail": "write",
    "find_fix": "find-fix",
    "fix": "fix",
    "feature_review": "review",
    "spec_cycle_plan": "plan",
    "shared_repair": "shared-fix",
    "scoped_integrated_review": "all-review",
    "integrated_review": "all-review",
    "final_review": "final",
    "build_graph_v1": "plan",
    "build_plan_draft": "plan",
    "build_plan_detail": "plan-detail",
    "build_plan_review": "plan-review",
    "worker": "build",
    "build_review": "review",
    "integrate": "merge",
    "eval_review": "evaluate",
}


def _clean(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _name(target: str, tail: str, *identity: object) -> str:
    number = int.from_bytes(hashlib.sha256(":".join(map(str, identity)).encode()).digest()[:8], "big")
    tag = ""
    for _ in range(6):
        number, digit = divmod(number, len(_TAG_CHARS))
        tag += _TAG_CHARS[digit]
    end = f".{tail}.{tag}" if tail else f".{tag}"
    return target[: MAX_LENGTH - len(end)].rstrip("-_.") + end


def _step(node: str) -> str:
    try:
        step = _STEPS[resolve_schema_name(node)]
    except (KeyError, ValueError):
        return _clean(node)[:12].rstrip("-") or "node"
    if node == "outline-fix":
        return node
    part = re.search(r"-part-([0-9]+)", node)
    return f"{step}-p{part[1]}" if part else step


def make_pane_name(workflow_id: str, node: str, round_num: int) -> str:
    """Name a provider terminal after its feature, else its BUILD task, else its project."""
    match = _FEATURE.search(workflow_id) or _TASK.match(node) or _PROJECT.match(workflow_id)
    target = _clean(match[1] if match else workflow_id) or "work"
    tail = f"{_step(node)}.r{round_num}"
    # Preserve the graph ID, including its distinguishing suffix, inside hc's limit.
    if node.startswith("worker-"):
        target = re.sub(r"[^a-z0-9_.-]", "-", node.removeprefix("worker-").lower())
        if len(target) + len(tail) + 8 > MAX_LENGTH:
            tail = ""
    return _name(target, tail, workflow_id, node, round_num)


def _work_pane(workflow_id: str, purpose: str) -> str:
    match = _WORK.match(workflow_id)
    return _name(match[1] if match else _clean(workflow_id) or "work", purpose, workflow_id)


def wait_pane_name(workflow_id: str) -> str:
    """Name the terminal that waits for a top-level Work, for example `lemnosisland.b30.wait.k3f92a`."""
    return _work_pane(workflow_id, "wait")


def order_pane_name(workflow_id: str) -> str:
    """Name the terminal that waits for a Spec Cycle's feature order."""
    return _work_pane(workflow_id, "order")
