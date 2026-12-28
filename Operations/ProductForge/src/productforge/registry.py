"""ProductForge's Team registry and owner-local Core graph resolution."""

from __future__ import annotations

from collections.abc import Collection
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
_GUIDE_ROLES = frozenset({"build_implement", "build_review"})
_SPEC_HANDLERS = {"spec_draft_full": "spec_outline_write", "spec_feature_loop": "spec_feature_loop",
                  "spec_feature_fixer": "spec_cycle_shared"}
_SPEC_METHODS = {"spec_outline", "spec_cycle"}


class RegistryError(ValueError):
    """A Team cannot be loaded or resolved from its registered definitions."""


@dataclass(frozen=True)
class Registry:
    version: int
    teams: dict[str, dict[str, Any]]
    executors: ex.Registry
    model_guide: models.Guide
    bindings: models.Bindings
    guide_text: str


@dataclass(frozen=True)
class Capability:
    """A handler's version, actual prompt template (before rendering) and JSON schema."""

    version: str
    prompt_template: str
    schema: dict[str, Any]


def _identifier(value: str) -> bool:
    return len(value) <= 96 and _IDENTIFIER.fullmatch(value) is not None


def executor_id(ref: str) -> str:
    """Map a local executor reference to a Core identifier."""
    if not ex.LOCAL_REF.fullmatch(ref) and not re.fullmatch(r"[a-z][a-z0-9-]*:[A-Za-z0-9][A-Za-z0-9._-]*:[a-z]+", ref):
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


def _role_refs(executors: ex.Registry, role: str) -> tuple[str, ...]:
    if role in executors.composite_roles:
        return (executors.composite_roles[role].ref,)
    if role in executors.deterministic_roles:
        return (executors.deterministic_roles[role],)
    return tuple(e.ref for e in executors.roles[role].executors)


def _internal_roles(executors: ex.Registry, candidates: list[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(internal for role in candidates if role in executors.composite_roles
                               for internal in executors.composite_roles[role].internal_roles))


def team_role_names(executors: ex.Registry, team: dict) -> tuple[str, ...]:
    candidates = team["candidate_roles"]
    return (team["manager_role"], team["evaluator_role"], *candidates, *_internal_roles(executors, candidates),
            *(method[key] for method in team.get("methods", [])
              for key in ("manager_role", "evaluator_role", "fallback_evaluator_role") if key in method))


def scope_bindings(bindings: models.Bindings, roles: Collection[str]) -> models.Bindings:
    """Keep only the Team's model selections and compute the scoped digest."""
    entries = {role: refs for role, refs in bindings.roles.items() if role in roles}
    return models.parse_bindings(json.dumps({"version": 1, "roles": entries}))


def _method_id(method: Any, where: str) -> str:
    fields = "method_id method_version"
    if where == "teams.spec.methods" and isinstance(method, dict):
        if method.get("method_id") == "spec_outline":
            fields += " evaluator_role"
        elif method.get("method_id") == "spec_cycle":
            fields += " manager_role fallback_evaluator_role"
    method = _object(method, where, fields)
    name = method["method_id"]
    version = 2 if name == "build_plan" else 1
    if not isinstance(name, str) or type(method["method_version"]) is not int or method["method_version"] != version:
        supported = "build_plan v2" if version == 2 else "build v1 and spec methods v1"
        raise RegistryError(f"{where}: only {supported} are supported")
    return method["method_id"]


def _validate_team(name: str, team: Any, executors: ex.Registry) -> None:
    where = f"teams.{name}"
    fixed = name == "spec"
    fields = "manager_role candidate_roles evaluator_role max_parallel_branches continuation"
    team = _object(team, where, fields + (" methods" if fixed else " method"))
    candidates = team["candidate_roles"]
    if (not isinstance(candidates, list) or not candidates or any(not isinstance(role, str) for role in candidates)
            or len(set(candidates)) != len(candidates)):
        raise RegistryError(f"{where}.candidate_roles: expected a non-empty list of distinct role names")
    manager, evaluator = team["manager_role"], team["evaluator_role"]
    interactive = (evaluator, *candidates) if fixed else (manager, evaluator, *candidates)
    for role in interactive:
        if not isinstance(role, str) or (role not in executors.roles and not (
            fixed and role in candidates and role in executors.composite_roles
        )):
            raise RegistryError(f"{where}: unknown interactive executor role {role!r}")
    if any(role not in executors.roles or len(_role_refs(executors, role)) != 1
           for role in ((evaluator,) if fixed else (manager, evaluator))):
        raise RegistryError(f"{where}: interactive manager and evaluator roles require exactly one executor")
    evaluators = [evaluator]
    managers = [manager]

    cap = team["max_parallel_branches"]
    if type(cap) is not int or not 1 <= cap <= 4:
        raise RegistryError(f"{where}.max_parallel_branches: expected an integer from 1 to 4")
    if fixed:
        methods = team["methods"]
        if (not isinstance(methods, list) or len(methods) != len(_SPEC_METHODS)
                or {_method_id(method, f"{where}.methods") for method in methods} != _SPEC_METHODS):
            raise RegistryError(f"{where}.methods: expected spec_outline v1 and spec_cycle v1")
        if manager != "spec_method" or executors.deterministic_roles.get(manager) != "productforge:spec-method:v1":
            raise RegistryError(f"{where}.manager_role: expected deterministic spec_method v1")
        outline_evaluator = next(method["evaluator_role"] for method in methods if method["method_id"] == "spec_outline")
        if (outline_evaluator != "spec_outline_check"
                or executors.deterministic_roles.get(outline_evaluator) != "productforge:outline-check:v1"):
            raise RegistryError(f"{where}.methods: spec_outline requires deterministic spec_outline_check v1")
        cycle = next(method for method in methods if method["method_id"] == "spec_cycle")
        method_manager = cycle["manager_role"]
        if (not isinstance(method_manager, str) or method_manager not in executors.roles
                or len(_role_refs(executors, method_manager)) != 1):
            raise RegistryError(f"{where}.methods: spec_cycle manager_role requires one interactive executor")
        managers.append(method_manager)
        fallback = cycle["fallback_evaluator_role"]
        if fallback != "spec_readiness_gate" or executors.deterministic_roles.get(fallback) != "productforge:readiness-gate:v1":
            raise RegistryError(f"{where}.methods: spec_cycle requires deterministic spec_readiness_gate v1")
        evaluators.extend((outline_evaluator, fallback))
        if (set(candidates) != _SPEC_HANDLERS.keys() or "spec_draft_full" not in executors.roles
                or "spec_feature_loop" not in executors.composite_roles or "spec_feature_fixer" not in executors.roles
                or len(_role_refs(executors, "spec_feature_fixer")) != 1):
            raise RegistryError(f"{where}.candidate_roles: expected spec_draft_full, composite spec_feature_loop and one spec_feature_fixer")
    elif name == "build_plan":
        if (_method_id(team["method"], f"{where}.method") != name or manager != "build_manager"
                or candidates != [manager] or evaluator != "build_eval" or cap != 1
                or team["continuation"] != {"max_segments": 3, "max_repeated_gaps": 2}):
            raise RegistryError(f"{where}: expected fixed planning with two corrections and independent evaluation")
    else:
        if _method_id(team["method"], f"{where}.method") != "build":
            raise RegistryError(f"{where}.method: only build v1 is supported")
        for role in candidates:
            if role not in _BUILD_HANDLERS:
                raise RegistryError(f"{where}.candidate_roles: no build v1 handler for {role!r}")
    graph_roles = (*managers, *candidates, *_internal_roles(executors, candidates))
    _executor_refs(executors, (*evaluators, *graph_roles))
    overlap = {executor_id(ref) for role in evaluators for ref in _role_refs(executors, role)} & {
        executor_id(ref) for role in graph_roles for ref in _role_refs(executors, role)
    }
    if overlap:
        raise RegistryError(f"{where}: evaluator executors must be disjoint from manager, candidates and internal roles: {sorted(overlap)}")
    continuation = _object(team["continuation"], f"{where}.continuation", "max_segments max_repeated_gaps")
    for key, value in continuation.items():
        if type(value) is not int or value < 1:
            raise RegistryError(f"{where}.continuation.{key}: expected a positive integer")


def _executor_refs(executors: ex.Registry, roles: tuple[str, ...]) -> dict[str, str]:
    refs: dict[str, str] = {}
    for role in roles:
        for ref in _role_refs(executors, role):
            key = executor_id(ref)
            if refs.setdefault(key, ref) != ref:
                raise RegistryError(f"executor references {refs[key]!r} and {ref!r} both map to {key!r}")
    return refs


def _load_teams(op: Path, path: Path | None) -> tuple[int, dict[str, dict[str, Any]]]:
    file = op / "config/registry.json" if path is None else Path(path)
    raw = _object(json.loads(file.read_text(encoding="utf-8")), str(file), "version teams")
    version = raw["version"]
    if type(version) is not int or version != 1:
        raise RegistryError(f"{file}: unsupported registry version {version!r}")
    teams = raw["teams"]
    if not isinstance(teams, dict) or not teams:
        raise RegistryError(f"{file}: expected a non-empty teams object")
    for name in teams:
        if not _identifier(name):
            raise RegistryError(f"{file}: invalid Team identifier {name!r}")
    return version, teams


def spec_cycle_allowance() -> int:
    _, teams = _load_teams(operation_root(), None)
    return teams["spec"]["continuation"]["max_segments"]


def _load_guide(op: Path, text: str | None = None) -> tuple[models.Guide, str]:
    path = op / "config/model-guide.md"
    try:
        if text is None:
            text = path.read_bytes().decode("utf-8")
        return models.parse(text), text
    except (OSError, ValueError) as error:
        raise RegistryError(f"{path}: {error}") from error


def _validate_teams(teams: dict, executors: ex.Registry, guide: models.Guide) -> None:
    for name, team in teams.items():
        _validate_team(name, team, executors)
        if "methods" not in team and name != "build_plan":
            selectable = {ref for role in _GUIDE_ROLES.intersection(team["candidate_roles"])
                          for ref in _role_refs(executors, role)}
            if problems := models.check_against(guide, selectable):
                raise RegistryError(f"config/model-guide.md (teams.{name}): " + "; ".join(problems))


def load_registry(path: Path | None = None, op_root: Path | None = None, *, bindings: models.Bindings | None = None,
                  guide_text: str | None = None, team: str | None = None) -> Registry:
    """Load live selections, or recheck an Admission snapshot for its Team alone."""
    op = operation_root() if op_root is None else Path(op_root)
    version, teams = _load_teams(op, path)
    definitions = ex.load_definitions(op_root=op)
    snapshot = ex.load_bindings(definitions) if bindings is None else bindings
    model_roles = None
    if team is not None:
        if team not in teams:
            raise RegistryError(f"unknown Team {team!r}")
        teams = {team: teams[team]}
        try:
            roles = team_role_names(definitions, teams[team])
        except (KeyError, TypeError) as error:
            raise RegistryError(f"teams.{team}: invalid role definitions") from error
        snapshot = scope_bindings(snapshot, roles)
        model_roles = definitions.roles.keys() & set(roles)
    guide, text = _load_guide(op, guide_text)
    guide_roles = _GUIDE_ROLES if model_roles is None else _GUIDE_ROLES.intersection(model_roles)
    try:
        executors = ex.with_bindings(definitions, snapshot, guide=guide, guide_roles=guide_roles, model_roles=model_roles)
    except ex.RegistryError as error:
        raise RegistryError(str(error)) from error
    _validate_teams(teams, executors, guide)
    return Registry(version, teams, executors, guide, snapshot, text)


def rebind_roles(op: Path, updates: Mapping[str, list[str]]) -> tuple[models.Bindings, models.Bindings]:
    """Apply a proposed model swap only if the complete Team registry would accept it."""
    _, teams = _load_teams(op, None)
    definitions = ex.load_definitions(op_root=op)
    guide, _ = _load_guide(op)

    def validate(bindings: models.Bindings) -> list[str]:
        try:
            _validate_teams(teams, ex.with_bindings(definitions, bindings), guide)
        except (RegistryError, ex.RegistryError) as error:
            return [str(error)]
        return []

    return models.rebind(op / ex.BINDINGS_FILE, updates, roles=definitions.roles,
                         admitted=ex.admitted_executors(definitions), guide=guide, guide_roles=_GUIDE_ROLES,
                         validate=validate)


def _role_digest(registry: Registry, role_id: str) -> str:
    executors = registry.executors
    if role_id in executors.composite_roles:
        return "sha256:" + digest({
            "role": executors.role_entries[role_id],
            "internal_role_digests": {name: _role_digest(registry, name)
                                      for name in executors.composite_roles[role_id].internal_roles},
        })
    if role_id in executors.deterministic_roles:
        return "sha256:" + digest(executors.role_entries[role_id])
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


def continuation_limits(team: dict, method_id: str) -> dict[str, int]:
    limits = dict(team["continuation"])
    if method_id == "spec_outline":
        # Outline keeps its deterministic repetition stop; the Team cap is for Cycles.
        limits["max_repeated_gaps"] = 1
    elif method_id == "spec_cycle":
        limits["max_segments"] += 2  # Free bootstrap and one first failed final review.
    return limits


def resolve_team(name: str, capabilities: Mapping[str, Capability], *, method_id: str | None = None,
                 registry: Registry | None = None) -> dict[str, Any]:
    """Pin candidate profiles, launch bindings and policy for the selected Team method."""
    reg = load_registry() if registry is None else registry
    if name not in reg.teams:
        raise RegistryError(f"unknown Team {name!r}")
    team = reg.teams[name]
    fixed = "methods" in team
    manager = team["manager_role"]
    methods = team["methods"] if fixed else [team["method"]]
    method = next((row for row in methods if row["method_id"] == method_id or (method_id is None and not fixed)), None)
    if method is None:
        raise RegistryError(f"Team {name!r}: select a registered method, got {method_id!r}")
    evaluator = method.get("evaluator_role", team["evaluator_role"])
    candidate_roles = team["candidate_roles"]
    candidates = []
    for role in candidate_roles:
        handler = "build_plan_draft" if name == "build_plan" else (_SPEC_HANDLERS if fixed else _BUILD_HANDLERS)[role]
        if handler not in capabilities:
            raise RegistryError(f"Team {name!r}: missing capability for handler {handler!r}")
        pins = profile_pins(reg, role, handler, capabilities[handler])
        candidates.extend(dict(pins, executor_id=executor_id(ref)) for ref in _role_refs(reg.executors, role))
    if fixed and method["method_id"] == "spec_cycle":
        handler = "spec_cycle_prepare"
        pins = profile_pins(reg, manager, handler, capabilities[handler])
        candidates.append(dict(pins, executor_id=executor_id(_role_refs(reg.executors, manager)[0])))
    roles = tuple(dict.fromkeys((manager, evaluator, *candidate_roles, *_internal_roles(reg.executors, candidate_roles))))
    definition = {
        "target_kind": "team",
        "target_name": name,
        "candidate_executors": candidates,
        "evaluator_executor_id": executor_id(_role_refs(reg.executors, evaluator)[0]),
        "max_parallel_branches": team["max_parallel_branches"],
        "registry_version": reg.version,
        "method": {key: method[key] for key in ("method_id", "method_version")},
        "continuation": continuation_limits(team, method["method_id"]),
        "evaluator_role": evaluator,
        "evaluator_role_digest": _role_digest(reg, evaluator),
    }
    definition.update(manager_role=manager, manager_role_digest=_role_digest(reg, manager),
                      manager_executor_id=executor_id(_role_refs(reg.executors, manager)[0]))
    if fixed and method["method_id"] == "spec_cycle":
        definition["ordinary_cycle_allowance"] = team["continuation"]["max_segments"]
    if not fixed:
        definition["model_guide_digest"] = reg.model_guide.digest
    else:
        definition["composite_executors"] = {
            executor_id(composite.ref): list(dict.fromkeys(executor_id(ref) for internal in composite.internal_roles
                                                           for ref in _role_refs(reg.executors, internal)))
            for role in candidate_roles if (composite := reg.executors.composite_roles.get(role)) is not None
        }
    if fallback := method.get("fallback_evaluator_role"):
        definition.update(fallback_evaluator_role=fallback, fallback_evaluator_role_digest=_role_digest(reg, fallback),
                          fallback_evaluator_executor_id=executor_id(_role_refs(reg.executors, fallback)[0]))
        roles = (*roles, fallback)
    if method_manager := method.get("manager_role"):
        definition.update(method_manager_role=method_manager,
                          method_manager_role_digest=_role_digest(reg, method_manager),
                          method_manager_executor_id=executor_id(_role_refs(reg.executors, method_manager)[0]))
        roles = (*roles, method_manager)
    definition["executor_refs"] = _executor_refs(reg.executors, roles)
    definition["role_bindings"] = {role: list(models.resolve(reg.bindings, role)) for role in roles
                                   if role in reg.bindings.roles}
    return dict(definition, definition_digest="sha256:" + digest(definition))
