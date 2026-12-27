"""Runtime binding and repository paths for ProductForge (executors: productforge.executors)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from operationkit.work import COMPILE_RULES_VERSION

WORK_ENGINE_ID = "agentfabric.operation.temporal_langgraph"
PROJECT_ID_RE = re.compile(r"\A[a-z][a-z0-9]*(-[a-z0-9]+)*\Z")
RESERVED_PROJECT_IDS = frozenset({"main", "wt"})
WORK_ID_RE = re.compile(r"pf\.([a-z][a-z0-9]*(?:-[a-z0-9]+)*)\.b[1-9][0-9]*")


def operation_root() -> Path:
    """Return Operations/ProductForge resolved from this package's location."""
    return Path(__file__).resolve().parents[2]


def repo_root() -> Path:
    """Return the AgentFabric repository root derived from the package location.

    Per repository contract, no root-override environment variable is consulted.
    """
    return Path(__file__).resolve().parents[4]


def validate_project_id(project: str) -> str:
    """Validate a Specs project identifier."""
    if not isinstance(project, str) or not PROJECT_ID_RE.fullmatch(project):
        raise ValueError(
            f"Invalid project id {project!r}: must match {PROJECT_ID_RE.pattern}"
        )
    if project in RESERVED_PROJECT_IDS:
        raise ValueError(f"Invalid project id {project!r}: reserved name")
    return project


def validate_workflow_id(workflow_id: str) -> str:
    """Validate that a workflow_id is safe as a single directory name under runs/."""
    if (
        not isinstance(workflow_id, str)
        or not workflow_id.strip()
        or workflow_id in (".", "..")
        or any(ch in workflow_id for ch in ("/", "\\", "\x00"))
    ):
        raise ValueError(f"Invalid workflow_id for state directory: {workflow_id!r}")
    return workflow_id


def state_root(root: Path | None = None) -> Path:
    """Return States/Operations/productforge/."""
    base = repo_root() if root is None else Path(root)
    return base / "States" / "Operations" / "productforge"


def work_root(root: Path | None = None) -> Path:
    """Return the Operation's Work State directory."""
    return state_root(root) / "work"


def work_dir(work_id: str, root: Path | None = None) -> Path:
    """Return the State directory of a ProductForge BUILD Work."""
    match = WORK_ID_RE.fullmatch(work_id) if isinstance(work_id, str) and len(work_id) <= 96 else None
    if not match:
        raise ValueError(f"Invalid work_id {work_id!r}: expected pf.<project>.b<n>")
    validate_project_id(match[1])
    return work_root(root) / work_id


def work_revision_dir(work_id: str, revision: int, root: Path | None = None) -> Path:
    """Return an admitted Work revision's State directory."""
    if type(revision) is not int or not 1 <= revision <= 2147483647:
        raise ValueError("revision must be a positive Core revision")
    return work_dir(work_id, root) / f"r{revision}"


def run_dir(workflow_id: str, root: Path | None = None) -> Path:
    """Return States/Operations/productforge/runs/<workflow_id>/."""
    wf = validate_workflow_id(workflow_id)
    return state_root(root) / "runs" / wf


def final_run_id(workflow_id: str) -> str:
    """Name the separate run directory of a workflow's final reviews."""
    return f"{workflow_id}.final"


def prompts_dir(workflow_id: str, root: Path | None = None) -> Path:
    """Return States/Operations/productforge/runs/<workflow_id>/prompts/."""
    return run_dir(workflow_id, root=root) / "prompts"


def results_dir(workflow_id: str, root: Path | None = None) -> Path:
    """Return States/Operations/productforge/runs/<workflow_id>/results/."""
    return run_dir(workflow_id, root=root) / "results"


def outbox_path(root: Path | None = None) -> Path:
    """Return States/Operations/productforge/outbox.jsonl."""
    return state_root(root) / "outbox.jsonl"


def notify_route_path(root: Path | None = None) -> Path:
    """Return States/Operations/productforge/notify.json."""
    return state_root(root) / "notify.json"


def notify_threads_path(root: Path | None = None) -> Path:
    """Return States/Operations/productforge/notify-threads.json."""
    return state_root(root) / "notify-threads.json"


def notify_runtime_dir(root: Path | None = None) -> Path:
    """Return Runtimes/Notify-runtime/."""
    base = repo_root() if root is None else Path(root)
    return base / "Runtimes" / "Notify-runtime"


def runtime_binding_path(op_root: Path | None = None) -> Path:
    """Return Operations/ProductForge/config/runtime-binding.json."""
    base = operation_root() if op_root is None else Path(op_root)
    return base / "config" / "runtime-binding.json"


def executors_path(op_root: Path | None = None) -> Path:
    """Return Operations/ProductForge/config/executors.json."""
    base = operation_root() if op_root is None else Path(op_root)
    return base / "config" / "executors.json"


@dataclass(frozen=True)
class RuntimeBinding:
    """Typed view of Operations/ProductForge/config/runtime-binding.json."""

    engine_id: str
    compile_rules_version: str
    python: str
    address: str
    namespace: str
    task_queue: str
    checkpointer: str
    packages: dict[str, str]


def project_task_queue(binding: RuntimeBinding, project: str) -> str:
    """Return the queue that only this project's furnace serves."""
    return f"{binding.task_queue}.{validate_project_id(project)}"


def load_runtime_binding(path: Path | None = None) -> RuntimeBinding:
    """Load and validate config/runtime-binding.json."""
    binding_file = runtime_binding_path() if path is None else Path(path)
    raw = json.loads(binding_file.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Runtime binding must be a JSON object: {binding_file}")

    temporal = raw.get("temporal")
    if not isinstance(temporal, dict):
        raise ValueError(f"Runtime binding missing 'temporal' object: {binding_file}")

    address = str(temporal.get("address") or "").strip()
    namespace = str(temporal.get("namespace") or "").strip()
    task_queue = str(raw.get("task_queue") or "").strip()
    checkpointer = str(raw.get("checkpointer") or "").strip()
    if not address or not namespace or not task_queue:
        raise ValueError(
            f"Runtime binding missing address, namespace, or task_queue: {binding_file}"
        )
    if checkpointer != "in_memory":
        raise ValueError(
            f"Unsupported checkpointer {checkpointer!r}; ProductForge requires 'in_memory'"
        )

    packages_raw = raw.get("packages")
    if not isinstance(packages_raw, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in packages_raw.items()
    ):
        raise ValueError(f"Runtime binding missing valid 'packages' map: {binding_file}")

    if raw.get("engine_id") != WORK_ENGINE_ID:
        raise ValueError(f"Runtime binding requires engine_id {WORK_ENGINE_ID!r}: {binding_file}")
    if raw.get("compile_rules_version") != COMPILE_RULES_VERSION:
        raise ValueError(f"Runtime binding requires compile_rules_version {COMPILE_RULES_VERSION!r}: {binding_file}")

    return RuntimeBinding(
        engine_id=raw["engine_id"],
        compile_rules_version=raw["compile_rules_version"],
        python=str(raw.get("python") or ""),
        address=address,
        namespace=namespace,
        task_queue=task_queue,
        checkpointer=checkpointer,
        packages=dict(packages_raw),
    )
