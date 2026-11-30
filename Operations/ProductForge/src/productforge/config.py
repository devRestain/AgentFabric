"""Runtime binding, repository paths, and executor registry for ProductForge."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ID_RE = re.compile(r"\A[a-z][a-z0-9]*(-[a-z0-9]+)*\Z")
RESERVED_PROJECT_IDS = frozenset({"main", "wt"})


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


def run_dir(workflow_id: str, root: Path | None = None) -> Path:
    """Return States/Operations/productforge/runs/<workflow_id>/."""
    wf = validate_workflow_id(workflow_id)
    return state_root(root) / "runs" / wf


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
    engine_version: str
    python: str
    address: str
    namespace: str
    task_queue: str
    checkpointer: str
    packages: dict[str, str]


@dataclass(frozen=True)
class ExecutorSpec:
    """Typed view of one role entry in config/executors.json."""

    role: str
    provider: str
    command: tuple[str, ...] | None
    mode: str = "interactive"
    state: str = "configured"
    model: str | None = None
    credential: str | None = None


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

    return RuntimeBinding(
        engine_id=str(raw.get("engine_id") or ""),
        engine_version=str(raw.get("engine_version") or ""),
        python=str(raw.get("python") or ""),
        address=address,
        namespace=namespace,
        task_queue=task_queue,
        checkpointer=checkpointer,
        packages=dict(packages_raw),
    )


def load_executors(path: Path | None = None) -> dict[str, ExecutorSpec]:
    """Load and validate config/executors.json."""
    exec_file = executors_path() if path is None else Path(path)
    raw = json.loads(exec_file.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("roles"), dict):
        raise ValueError(f"Executors registry must contain a 'roles' object: {exec_file}")

    specs: dict[str, ExecutorSpec] = {}
    for role, entry in raw["roles"].items():
        if not isinstance(role, str) or not isinstance(entry, dict):
            raise ValueError(f"Invalid executor entry for role {role!r} in {exec_file}")
        provider = str(entry.get("provider") or "").strip()
        state = str(entry.get("state") or "configured").strip()
        mode = str(entry.get("mode") or "interactive").strip()
        if mode not in {"interactive", "api"}:
            raise ValueError(f"Executor mode for role {role!r} must be interactive or api")
        model = entry.get("model")
        credential = entry.get("credential")
        for name, value in (("model", model), ("credential", credential)):
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"Executor {name} for role {role!r} must be a non-empty string")
        if mode == "api":
            if entry.get("command") is not None:
                raise ValueError(f"API executor role {role!r} must have no command")
            if model is None or credential is None:
                raise ValueError(f"API executor role {role!r} requires model and credential")
            credential_path = Path(credential)
            if credential_path.is_absolute() or ".." in credential_path.parts:
                raise ValueError(f"API executor credential for role {role!r} must be repository-relative")
        cmd_raw = entry.get("command")
        command: tuple[str, ...] | None
        if cmd_raw is None:
            command = None
        else:
            if (
                not isinstance(cmd_raw, list)
                or not cmd_raw
                or not all(isinstance(part, str) and part for part in cmd_raw)
            ):
                raise ValueError(
                    f"Executor command for role {role!r} must be a non-empty list of strings"
                )
            command = tuple(cmd_raw)
        specs[role] = ExecutorSpec(
            role=role,
            provider=provider,
            command=command,
            mode=mode,
            state=state,
            model=model,
            credential=credential,
        )
    return specs


def get_executor_command(role: str, path: Path | None = None) -> list[str]:
    """Return the exact interactive command argv for a configured role."""
    specs = load_executors(path)
    if role not in specs:
        raise KeyError(f"Unknown executor role: {role!r}")
    spec = specs[role]
    if spec.mode == "api":
        raise RuntimeError(f"Executor role {role!r} uses an API and has no interactive command")
    if spec.state == "unconfigured" or spec.command is None:
        raise RuntimeError(
            f"Executor role {role!r} (provider={spec.provider!r}) is unconfigured"
        )
    return list(spec.command)
