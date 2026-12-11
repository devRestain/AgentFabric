"""ProductForge's Team registry and owner-local Core graph resolution."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any, Mapping

from operationkit import models
from operationkit.canonical import digest, sha256
from productforge import executors as ex
from productforge.config import operation_root

_IDENTIFIER = re.compile(r"[a-z][a-z0-9_-]*(\.[a-z0-9][a-z0-9_-]*)*")
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
_BUILD_HANDLERS = {
    "build_implement": "implement",
    "build_integrate": "integrate",
    "build_review": "review",
}


class RegistryError(ValueError):
    """A Team cannot be loaded or resolved from its registered definitions."""


@dataclass(frozen=True)
class Registry:
    version: int
    teams: dict[str, dict[str, Any]]
    executors: ex.Registry
    model_guide: models.Guide


@dataclass(frozen=True)
class Capability:
    """A handler's version, actual prompt template (before rendering) and JSON schema."""

    version: str
    prompt_template: str
    schema: dict[str, Any]


def _identifier(value: str) -> bool:
    return len(value) <= 96 and _IDENTIFIER.fullmatch(value) is not None


def executor_id(ref: str) -> str:
    """Map a local harness:model:effort reference to a Core identifier."""
    if not re.fullmatch(r"[a-z][a-z0-9-]*:[A-Za-z0-9][A-Za-z0-9._-]*:[a-z]+", ref):
        raise RegistryError(f"invalid executor reference {ref!r}")
    harness, model, effort = ref.split(":")
    result = f"{harness}.{model.replace('.', '-')}.{effort}"
    if not _identifier(result):
        raise RegistryError(f"executor reference {ref!r} does not map to a Core identifier")
    return result


def _object(value: Any, where: str, fields: str) -> dict[str, Any]:
    if not isinstance(value, dict) or value.keys() != set(fields.split()):
        raise RegistryError(f"{where}: expected fields {fields}")
    return value


def _validate_team(name: str, team: Any, executors: ex.Registry) -> None:
    where = f"teams.{name}"
    team = _object(team, where, "manager_role candidate_roles evaluator_role max_parallel_branches method continuation")
    candidates = team["candidate_roles"]
    if (not isinstance(candidates, list) or not candidates or any(not isinstance(role, str) for role in candidates)
            or len(set(candidates)) != len(candidates)):
        raise RegistryError(f"{where}.candidate_roles: expected a non-empty list of distinct role names")
    manager, evaluator = team["manager_role"], team["evaluator_role"]
    for role in (manager, evaluator, *candidates):
        if not isinstance(role, str) or role not in executors.roles:
            raise RegistryError(f"{where}: unknown interactive executor role {role!r}")

    roles = {role: {executor_id(e.ref) for e in executors.roles[role].executors}
             for role in (manager, evaluator, *candidates)}
    overlap = roles[evaluator] & set().union(*(roles[role] for role in (manager, *candidates)))
    if overlap:
        raise RegistryError(f"{where}: evaluator executors must be disjoint from manager and candidates: {sorted(overlap)}")
    if len(roles[manager]) != 1 or len(roles[evaluator]) != 1:
        raise RegistryError(f"{where}: manager and evaluator must each have exactly one executor")
    _executor_refs(executors, (manager, evaluator, *candidates))

    cap = team["max_parallel_branches"]
    if type(cap) is not int or not 1 <= cap <= 4:
        raise RegistryError(f"{where}.max_parallel_branches: expected an integer from 1 to 4")
    method = _object(team["method"], f"{where}.method", "method_id method_version")
    if method["method_id"] != "build" or type(method["method_version"]) is not int or method["method_version"] != 1:
        raise RegistryError(f"{where}.method: only build v1 is supported")
    for role in candidates:
        if role not in _BUILD_HANDLERS:
            raise RegistryError(f"{where}.candidate_roles: no build v1 handler for {role!r}")
    continuation = _object(team["continuation"], f"{where}.continuation", "max_segments max_repeated_gaps")
    for key, value in continuation.items():
        if type(value) is not int or value < 1:
            raise RegistryError(f"{where}.continuation.{key}: expected a positive integer")


def _executor_refs(executors: ex.Registry, roles: tuple[str, ...]) -> dict[str, str]:
    refs: dict[str, str] = {}
    for role in roles:
        for executor in executors.roles[role].executors:
            key = executor_id(executor.ref)
            if refs.setdefault(key, executor.ref) != executor.ref:
                raise RegistryError(f"executor references {refs[key]!r} and {executor.ref!r} both map to {key!r}")
    return refs


def load_registry(path: Path | None = None, op_root: Path | None = None) -> Registry:
    """Load the Team registry, executor bindings and validated model guide."""
    op = operation_root() if op_root is None else Path(op_root)
    file = op / "config/registry.json" if path is None else Path(path)
    raw = _object(json.loads(file.read_text(encoding="utf-8")), str(file), "version teams")
    version = raw["version"]
    if type(version) is not int or version != 1:
        raise RegistryError(f"{file}: unsupported registry version {version!r}")
    teams = raw["teams"]
    if not isinstance(teams, dict) or not teams:
        raise RegistryError(f"{file}: expected a non-empty teams object")
    executors = ex.load_registry(op_root=op)
    for name, team in teams.items():
        if not _identifier(name):
            raise RegistryError(f"{file}: invalid Team identifier {name!r}")
        _validate_team(name, team, executors)

    guide_path = op / "config/model-guide.md"
    try:
        guide = models.load(guide_path)
    except (OSError, ValueError) as error:
        raise RegistryError(f"{guide_path}: {error}") from error
    for name, team in teams.items():
        selectable = {
            executor.ref
            for role in team["candidate_roles"]
            if _BUILD_HANDLERS[role] in ("implement", "review")
            for executor in executors.roles[role].executors
        }
        if problems := models.check_against(guide, selectable):
            raise RegistryError(f"{guide_path} (teams.{name}): " + "; ".join(problems))
    return Registry(version, teams, executors, guide)


def _role_digest(registry: Registry, role_id: str) -> str:
    executors = registry.executors
    role = executors.roles[role_id]
    return "sha256:" + digest({
        "role": executors.role_entries[role_id],
        "souls": [sha256((executors.op_root / path).read_bytes()) for path in role.souls],
        "skills": [sha256((executors.skills_root / name / "SKILL.md").read_bytes()) for name in role.use],
    })


def profile_pins(registry: Registry, role_id: str, handler: str, capability: Capability) -> dict[str, str]:
    """Pin a role and the handler contract independently of rendered task data."""
    capability_id = f"productforge.{handler}"
    if not _identifier(capability_id) or len(capability.version) > 32 or not _VERSION.fullmatch(capability.version):
        raise RegistryError(f"invalid capability identity {capability_id}@{capability.version}")
    return {
        "role_id": role_id,
        "role_version": f"{registry.version}.0.0",
        "role_digest": _role_digest(registry, role_id),
        "capability_id": capability_id,
        "capability_version": capability.version,
        "capability_digest": "sha256:" + digest({"prompt_template": capability.prompt_template, "schema": capability.schema}),
    }


def resolve_team(name: str, capabilities: Mapping[str, Capability], *, registry: Registry | None = None) -> dict[str, Any]:
    """Resolve a Team for Core work and pin the local definition for Admission.

    Handler owners supply their exact `implement`, `integrate` and `review`
    capability definitions. Candidate records contain only the seven Core
    assignment fields; the surrounding record also keeps local launch bindings
    and policy. `definition_digest` covers the record excluding itself.
    """
    reg = load_registry() if registry is None else registry
    if name not in reg.teams:
        raise RegistryError(f"unknown Team {name!r}")
    team = reg.teams[name]
    manager, evaluator = team["manager_role"], team["evaluator_role"]
    roles = reg.executors.roles
    candidates = []
    for role in team["candidate_roles"]:
        handler = _BUILD_HANDLERS[role]
        if handler not in capabilities:
            raise RegistryError(f"Team {name!r}: missing capability for handler {handler!r}")
        pins = profile_pins(reg, role, handler, capabilities[handler])
        candidates.extend(dict(pins, executor_id=executor_id(e.ref)) for e in roles[role].executors)
    definition = {
        "target_kind": "team",
        "target_name": name,
        "manager_executor_id": executor_id(roles[manager].executors[0].ref),
        "candidate_executors": candidates,
        "evaluator_executor_id": executor_id(roles[evaluator].executors[0].ref),
        "max_parallel_branches": team["max_parallel_branches"],
        "registry_version": reg.version,
        "model_guide_digest": reg.model_guide.digest,
        "method": dict(team["method"]),
        "continuation": dict(team["continuation"]),
        "manager_role": manager,
        "manager_role_digest": _role_digest(reg, manager),
        "evaluator_role": evaluator,
        "evaluator_role_digest": _role_digest(reg, evaluator),
        "executor_refs": _executor_refs(reg.executors, (manager, evaluator, *team["candidate_roles"])),
    }
    return dict(definition, definition_digest="sha256:" + digest(definition))
