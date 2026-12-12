"""Pure WorkSpec and GraphSpec helpers; the Operation owns admission and effects.

Callers must still validate the admitted WorkSpec against the live Core schema
and size limit.
"""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import cache
from itertools import combinations
import re
from types import MappingProxyType
from typing import Any, Literal

from .canonical import canonical, digest

__all__ = ["validate_draft", "admit_draft", "admission_receipt", "verify_admission", "after_state",
           "validate_graph", "graph_digest", "Progress", "start", "dispatch", "advance", "restore",
           "validate_graph_v3", "COMPILE_RULES_VERSION", "RunBook", "GenerationBook"]

COMPILE_RULES_VERSION = "1.0.0"
_GRAPHRUN_ENGINE = "agentfabric.operation.temporal_langgraph"
_REFERENCE_ENGINE = "agentfabric.core.deterministic_graph"

_Record = Mapping[str, Any]
_Scope = tuple[tuple[str, frozenset[str]], ...]  # (split node ID, branch edges reaching this node)
_Outcome = Literal["success", "failure", "approved", "rejected"]
_Status = Literal["running", "draining", "completed", "failed"]
_KINDS = ("start", "task", "decision", "human_gate", "join", "terminal")
_OUTCOMES = ("success", "failure", "approved", "rejected")
_PROGRESS_VERSION = 2
_FORK = ("always", "success")
_PROFILE_PIN = ("role_id", "role_version", "role_digest", "capability_id", "capability_version", "capability_digest")
_SELECTION = {
    "team": ("bounded_manager", "operation_fixed", "limit_reroute"),
    "officer": ("owner_officer", "operation_fixed", "limit_reroute"),
}
_DRAFT_REQUIRED = frozenset(("objective", "acceptance_criteria", "target_kind", "target_name"))
_DRAFT_FIELDS = _DRAFT_REQUIRED | {
    "constraints", "input_references", "method_contract_ref", "after_work_ids", "continuation_policy",
}
_VERSION_PINS = ("core_version", "schema_version", "semantic_version")
_DIGEST_PINS = ("core_digest", "semantic_digest")
_IDENTIFIER = re.compile(r"[a-z][a-z0-9_-]*(\.[a-z0-9][a-z0-9_-]*)*")
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
_SHA256 = re.compile(r"sha256:[0-9a-f]{64}")


def _identifier(value: object) -> bool:
    return isinstance(value, str) and len(value) <= 96 and _IDENTIFIER.fullmatch(value) is not None


def _version(value: object) -> bool:
    return isinstance(value, str) and len(value) <= 32 and _VERSION.fullmatch(value) is not None


def _text(value: object) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 512


def _integer(value: object, maximum: int) -> bool:
    return type(value) is int and 1 <= value <= maximum


def validate_draft(draft: _Record, *, work_id: str | None = None) -> list[str]:
    """Check the WorkSpec content envelope before owner admission.

    Pass the assigned work_id, if known, to check for self-ordering. The
    Operation validates ArtifactReference records, resolves the target and
    method, verifies predecessor ownership/admission and absence of cycles,
    and decides authorization.
    """
    if not isinstance(draft, Mapping):
        return ["draft must be an object"]
    errors = [f"missing draft field: {key}" for key in sorted(_DRAFT_REQUIRED - draft.keys())]
    errors.extend(f"unexpected draft field: {key!r}" for key in sorted(draft.keys() - _DRAFT_FIELDS, key=repr))
    for key in ("objective", "constraints"):
        if key in draft and not _text(draft[key]):
            errors.append(f"{key} must contain 1 to 512 characters")
    if "target_kind" in draft and draft["target_kind"] not in ("team", "officer"):
        errors.append("target_kind must be team or officer")
    if "target_name" in draft and not _identifier(draft["target_name"]):
        errors.append("target_name must be an identifier")
    if "acceptance_criteria" in draft:
        criteria = draft["acceptance_criteria"]
        if not isinstance(criteria, list) or not 1 <= len(criteria) <= 64 or any(
            not isinstance(item, dict) or item.keys() != {"criterion_id", "description"}
            or not _identifier(item["criterion_id"]) or not _text(item["description"]) for item in criteria
        ):
            errors.append("acceptance_criteria must contain 1 to 64 criterion_id/description objects")
        elif len({(item["criterion_id"], item["description"]) for item in criteria}) != len(criteria):
            errors.append("acceptance_criteria must not contain duplicate records")
    if "input_references" in draft:
        refs = draft["input_references"]
        if not isinstance(refs, list) or len(refs) > 32 or any(not isinstance(ref, dict) for ref in refs):
            errors.append("input_references must be an array of up to 32 ArtifactReference objects")
        else:
            try:
                unique_refs = {canonical(ref) for ref in refs}
            except (TypeError, ValueError, RecursionError):
                errors.append("input_references must be canonicalizable JSON objects")
            else:
                if len(unique_refs) != len(refs):
                    errors.append("input_references must not contain duplicates")
    if "method_contract_ref" in draft:
        method = draft["method_contract_ref"]
        if not isinstance(method, dict) or method.keys() != {"owner_operation_id", "method_id", "method_version"} or not (
            _identifier(method["owner_operation_id"]) and _identifier(method["method_id"]) and _version(method["method_version"])
        ):
            errors.append("method_contract_ref must contain only owner_operation_id, method_id and method_version")
    if "after_work_ids" in draft:
        after = draft["after_work_ids"]
        if not isinstance(after, list) or len(after) > 32 or not all(map(_identifier, after)):
            errors.append("after_work_ids must be an array of up to 32 identifiers")
        else:
            if len(set(after)) != len(after):
                errors.append("after_work_ids must not contain duplicates")
            if work_id is not None and work_id in after:
                errors.append("after_work_ids must not contain the Work's own work_id")
    if "continuation_policy" in draft:
        policy = draft["continuation_policy"]
        bounds = {"max_segments": 256, "max_repeated_gap_assessments": 256, "max_profile_invocations": 4096}
        if not isinstance(policy, dict) or policy.keys() != bounds.keys() or any(
            not _integer(policy[key], bound) for key, bound in bounds.items()
        ):
            errors.append("continuation_policy must contain the three bounded positive continuation budgets")
    return errors


def admit_draft(draft: _Record, *, work_id: str, work_spec_revision: int, owner_operation_id: str,
                admission_receipt_id: str, pins: _Record) -> dict[str, Any]:
    """Build a detached admitted WorkSpec from an Operation's admission decision.

    Raises ValueError on invalid draft fields, identity or release-pin shape.
    The Operation supplies the five adopted Core pins and records the resolution
    separately. An absent continuation_policy grants no continuation.
    """
    errors = validate_draft(draft, work_id=work_id)
    identities = dict(work_id=work_id, owner_operation_id=owner_operation_id, admission_receipt_id=admission_receipt_id)
    errors.extend(f"{key} must be an identifier" for key, value in identities.items() if not _identifier(value))
    if not _integer(work_spec_revision, 2147483647):
        errors.append("work_spec_revision must be a positive Core revision")
    if not isinstance(pins, Mapping) or pins.keys() != set((*_VERSION_PINS, *_DIGEST_PINS)):
        errors.append("pins must contain only core_version, core_digest, schema_version, semantic_version and semantic_digest")
    else:
        for key in _VERSION_PINS:
            if not _version(pins[key]):
                errors.append(f"{key} must be a version pin")
        for key in _DIGEST_PINS:
            if not isinstance(pins[key], str) or _SHA256.fullmatch(pins[key]) is None:
                errors.append(f"{key} must be a SHA-256 pin")
    if errors:
        raise ValueError("invalid WorkSpec admission: " + "; ".join(errors))
    spec = dict(deepcopy(dict(draft)), **identities, work_spec_revision=work_spec_revision, **pins)
    spec["spec_digest"] = _spec_digest(spec)
    return spec


def _spec_digest(work_spec: _Record) -> str:
    return "sha256:" + digest({key: value for key, value in work_spec.items() if key != "spec_digest"})


_RECEIPT_IDENTITIES = (("receipt_id", "admission_receipt_id"), ("work_id", "work_id"),
                       ("work_spec_revision", "work_spec_revision"), ("owner_operation_id", "owner_operation_id"))


def admission_receipt(work_spec: _Record, *, draft: _Record, resolution: _Record,
                      admitted_at: datetime, actor: str) -> dict[str, Any]:
    """Record an Operation's admission and snapshot its resolution; do not grant admission."""
    if not isinstance(draft, Mapping) or not isinstance(resolution, Mapping):
        raise ValueError("draft and resolution must be JSON objects")
    if not isinstance(admitted_at, datetime) or admitted_at.utcoffset() is None:
        raise ValueError("admitted_at must be a timezone-aware datetime")
    if not isinstance(actor, str) or not actor.strip():
        raise ValueError("actor must be a nonempty string")
    resolved = deepcopy(dict(resolution))
    return {
        **{field: work_spec[key] for field, key in _RECEIPT_IDENTITIES},
        "spec_digest": work_spec["spec_digest"],
        "draft_digest": "sha256:" + digest(dict(draft)),
        "resolution": resolved,
        "resolution_digest": "sha256:" + digest(resolved),
        "actor": actor,
        "admitted_at": admitted_at.astimezone(UTC).isoformat(),
    }


def verify_admission(work_spec: _Record, receipt: _Record) -> list[str]:
    """Check local identity and digest consistency, not authorization or authenticity.

    The draft digest's format can be checked here; verifying it against the
    original submission requires the Operation's draft.
    """
    if not isinstance(work_spec, Mapping) or not isinstance(receipt, Mapping):
        return ["WorkSpec and receipt must be objects"]
    errors = []
    for field, key in _RECEIPT_IDENTITIES:
        expected, actual = work_spec.get(key), receipt.get(field)
        valid = _integer(expected, 2147483647) if key == "work_spec_revision" else _identifier(expected)
        if not valid or type(expected) is not type(actual) or actual != expected:
            errors.append(f"receipt {field} does not match WorkSpec {key}")
    try:
        spec_digest = _spec_digest(work_spec)
    except (TypeError, ValueError, RecursionError):
        errors.append("WorkSpec must be canonicalizable JSON")
    else:
        if work_spec.get("spec_digest") != spec_digest:
            errors.append("WorkSpec spec_digest does not match its payload")
        if receipt.get("spec_digest") != spec_digest:
            errors.append("receipt spec_digest does not match WorkSpec payload")
    draft_digest = receipt.get("draft_digest")
    if not isinstance(draft_digest, str) or _SHA256.fullmatch(draft_digest) is None:
        errors.append("receipt draft_digest must be a SHA-256 pin")
    resolution = receipt.get("resolution")
    try:
        if not isinstance(resolution, Mapping):
            raise TypeError
        resolution_digest = "sha256:" + digest(dict(resolution))
    except (TypeError, ValueError, RecursionError):
        errors.append("receipt resolution must be a canonicalizable JSON object")
    else:
        if receipt.get("resolution_digest") != resolution_digest:
            errors.append("receipt resolution_digest does not match its resolution")
    return errors


def after_state(work_spec: _Record, predecessor_states: Mapping[str, str]) -> Literal["wait", "ready", "return_to_director"]:
    """Fold owner-supplied WorkRun states by predecessor Work ID.

    Return to the Director for failed, cancelled, blocked, missing, or
    unrecognized states. Wait only for known, unfinished predecessors.
    """
    pending = ("admitted", "running", "awaiting_human", "paused", "cutting_over", "cancelling")
    result = "ready"
    for work_id in work_spec.get("after_work_ids", ()):
        state = predecessor_states.get(work_id)
        if state == "completed":
            continue
        if state not in pending:
            return "return_to_director"
        result = "wait"
    return result


def graph_digest(graph_spec: _Record, nodes: Sequence[_Record], edges: Sequence[_Record]) -> str:
    """Hash the canonical {graph, nodes, edges} envelope as a Core SHA-256 pin.

    Sort the node and edge records by ID; the GraphSpec and its arrays are
    otherwise covered verbatim, excluding only its graph_digest field.
    """
    return "sha256:" + digest({
        "graph": {key: value for key, value in graph_spec.items() if key != "graph_digest"},
        "nodes": sorted((dict(node) for node in nodes), key=lambda node: node["node_id"]),
        "edges": sorted((dict(edge) for edge in edges), key=lambda edge: edge["edge_id"]),
    })


def _assignments(work: _Record, definition: _Record, graph: _Record, nodes: Mapping[str, _Record],
                 assignments: Sequence[_Record], errors: list[str], *, evaluator_role: str | None = None) -> None:
    # The input inventory contains only current assignments, not history.
    candidates: dict[str, set[tuple[str, ...]]] = {}
    for candidate in definition["candidate_executors"]:
        executor = candidate["executor_id"]
        pins = tuple(candidate[key] for key in _PROFILE_PIN)
        if not _identifier(executor) or any(not isinstance(pin, str) or not pin for pin in pins):
            errors.append("candidate executors require an executor_id and exact Role/Capability pins")
        else:
            candidates.setdefault(executor, set()).add(pins)
    criteria = {item["criterion_id"] for item in work.get("acceptance_criteria", ())}
    for node_id, node in nodes.items():
        if not set(node.get("criterion_ids", ())) <= criteria:
            errors.append(f"{node_id}: unknown criterion reference")

    target = definition["target_kind"]
    counts: Counter[str] = Counter()
    officer_profiles = set()
    for assignment in assignments:
        node_id = assignment["node_id"]
        counts[node_id] += 1
        if node_id not in nodes or nodes[node_id]["node_kind"] != "task":
            errors.append(f"{node_id}: only a known task may have an assignment")
        for key, expected in (
            ("graph_id", graph.get("graph_id")), ("graph_revision", graph.get("graph_revision")),
            ("owner_operation_id", graph.get("owner_operation_id")),
            ("work_spec_revision", work.get("work_spec_revision")), ("work_spec_digest", work.get("spec_digest")),
        ):
            if expected is None or assignment.get(key) != expected:
                errors.append(f"{node_id}: assignment {key} does not match its graph or WorkSpec")
        if not assignment.get("work_run_id"):
            errors.append(f"{node_id}: assignment must identify its WorkRun")
        executor = assignment.get("executor_id")
        profile = tuple(assignment.get(key) for key in _PROFILE_PIN)
        if evaluator_role is not None:
            if assignment.get("role_id") == evaluator_role:
                errors.append(f"{node_id}: evaluator role cannot execute a graph task")
        elif executor == definition["evaluator_executor_id"]:
            errors.append(f"{node_id}: evaluator cannot execute a graph task")
        if executor not in candidates:
            errors.append(f"{node_id}: executor is not a resolved candidate")
        elif profile not in candidates[executor]:
            errors.append(f"{node_id}: assignment Profile pins do not match this candidate executor")
        authority = assignment.get("selection_authority")
        if authority not in _SELECTION[target]:
            errors.append(f"{node_id}: selection_authority is incompatible with target_kind")
        generation = assignment.get("assignment_generation")
        if not _integer(generation, 2147483647):
            errors.append(f"{node_id}: invalid assignment_generation")
        evidence = assignment.get("selection_evidence_reference")
        if authority == "limit_reroute" and (
            not _integer(generation, 2147483647) or generation == 1 or not isinstance(evidence, Mapping) or not evidence
        ):
            errors.append(f"{node_id}: limit_reroute requires a newer generation and selection evidence")
        if target == "officer":
            officer_profiles.add(profile)
            if authority != "limit_reroute" and executor != definition["officer_executor_id"]:
                errors.append(f"{node_id}: assignment must match the bound Officer executor")
    if len(officer_profiles) > 1:
        errors.append("Officer graph tasks must use one exact Profile")
    if len({assignment.get("work_run_id") for assignment in assignments}) > 1:
        errors.append("assignments must reference the same WorkRun")
    for node_id, node in nodes.items():
        if node["node_kind"] == "task" and counts[node_id] != 1:
            errors.append(f"{node_id}: task must have exactly one current assignment")


@dataclass(frozen=True)
class _Edge:
    id: str
    source: str
    target: str
    condition: str
    max_traversals: int | None


@dataclass(frozen=True)
class _Node:
    kind: str
    max_attempts: int
    outgoing: tuple[_Edge, ...]
    scope: _Scope


@dataclass(frozen=True)
class _Plan:
    nodes: Mapping[str, _Node]
    joins: Mapping[str, str]  # split node -> its closing all-join
    upstream: Mapping[str, frozenset[str]]  # inclusive, through any edge
    binding_digest: str
    max_steps: int
    cap: int
    generations: tuple[tuple[str, int], ...]
    officer: bool


def _matching(edges: Sequence[_Edge], outcome: _Outcome) -> tuple[_Edge, ...]:
    return tuple(edge for edge in edges if edge.condition in ("always", outcome))


def _walk(start_id: str, adjacent: Mapping[str, Sequence[str]], stop: str | None = None) -> frozenset[str]:
    seen: set[str] = set()
    todo = [start_id]
    while todo:
        node_id = todo.pop()
        if node_id != stop and node_id not in seen:
            seen.add(node_id)
            todo.extend(adjacent[node_id])
    return frozenset(seen)


def _forward_topology(nodes: Mapping[str, _Record], outgoing: dict[str, list[_Edge]], parallel: bool, errors: list[str]):
    incoming: dict[str, list[_Edge]] = {node_id: [] for node_id in nodes}
    forward = {key: tuple(edge for edge in edges if edge.max_traversals is None) for key, edges in outgoing.items()}
    forks: dict[str, frozenset[str]] = {}
    for node_id, edges in outgoing.items():
        for edge in forward[node_id]:
            incoming[edge.target].append(edge)
        for outcome in _OUTCOMES:
            matches = _matching(edges, outcome)
            if len(matches) < 2:
                continue
            if any(edge.max_traversals is not None for edge in matches):
                errors.append(f"{node_id}: ambiguous {outcome} edges include a back edge")
            elif not parallel or nodes[node_id]["node_kind"] not in ("start", "task") or any(
                edge.condition not in _FORK for edge in matches
            ):
                errors.append(f"{node_id}: ambiguous {outcome} edges; fan-out requires always/success on a bounded-parallel start or task")
            elif len({edge.target for edge in matches}) != len(matches):
                errors.append(f"{node_id}: fan-out requires distinct branch targets")
            else:
                forks[node_id] = forks.get(node_id, frozenset()) | {edge.id for edge in matches}

    pending = {key: len(edges) for key, edges in incoming.items()}
    queue = deque(sorted(key for key, count in pending.items() if count == 0))
    order = []
    while queue:
        node_id = queue.popleft()
        order.append(node_id)
        for edge in forward[node_id]:
            pending[edge.target] -= 1
            if pending[edge.target] == 0:
                queue.append(edge.target)
    if len(order) != len(nodes):
        errors.append("forward edges must be acyclic; back edges require max_traversals")
        order.clear()
    return forward, incoming, forks, order


def _reverse_edges(outgoing: dict[str, list[_Edge]]) -> dict[str, list[str]]:
    reverse: dict[str, list[str]] = {node_id: [] for node_id in outgoing}
    for node_id, edges in outgoing.items():
        for edge in edges:
            reverse[edge.target].append(node_id)
    return reverse


def _topology(nodes: Mapping[str, _Record], outgoing: dict[str, list[_Edge]], start_id: str,
              parallel: bool, errors: list[str]) -> tuple[dict[str, _Node], dict[str, str], dict[str, frozenset[str]]]:
    forward, incoming, forks, order = _forward_topology(nodes, outgoing, parallel, errors)
    if not order:
        return {}, {}, {}
    reverse = _reverse_edges(outgoing)
    upstream = {key: _walk(key, reverse) for key in order}
    for node_id in sorted(key for key in nodes if start_id not in upstream[key]):
        errors.append(f"{node_id}: unreachable from start")

    rank = {key: index for index, key in enumerate(order)}

    @cache
    def can_merge(left: _Edge, right: _Edge) -> bool:
        # Trace two paths back to a co-firing fork without using a shared
        # intermediate node (there the paths would already have merged).
        if left.source == right.source:
            fork = forks.get(left.source, ())
            return left.id != right.id and left.id in fork and right.id in fork
        if rank[left.source] > rank[right.source]:
            left, right = right, left
        return left.target != right.source and any(can_merge(left, edge) for edge in incoming[right.source])

    concurrent = {key for key, parents in incoming.items() if any(can_merge(a, b) for a, b in combinations(parents, 2))}
    for key in sorted(concurrent):
        if nodes[key]["node_kind"] != "join":
            errors.append(f"{key}: concurrently active incoming branches require an all-join")

    adjacent = {key: tuple(edge.target for edge in edges) for key, edges in forward.items()}
    descendants = {key: _walk(key, adjacent) for key in order}
    scopes: dict[str, list[tuple[str, frozenset[str]]]] = {key: [] for key in nodes}
    joins: dict[str, str] = {}
    for split in order:
        if split not in forks:
            continue
        branches = [edge for edge in forward[split] if edge.id in forks[split]]
        common = frozenset.intersection(*(descendants[edge.target] for edge in branches))
        candidates = [key for key in order if key in common and nodes[key]["node_kind"] == "join"]
        # The earliest join covering every branch is not necessarily the first
        # common descendant: a partial merge may have a sibling that bypasses it.
        for join in candidates:
            regions = {edge.id: _walk(edge.target, adjacent, stop=join) for edge in branches}
            exposed = frozenset.union(*regions.values()) - upstream[join]
            if not exposed:
                joins[split] = join
                break
        else:
            errors.append(f"{split}: fan-out has no closing all-join covering every region node")
            join = candidates[-1] if candidates else None
            regions = {edge.id: _walk(edge.target, adjacent, stop=join) for edge in branches}
            if join is not None:
                for key in sorted(frozenset.union(*regions.values()) - upstream[join]):
                    errors.append(f"{key}: no path to closing all-join {join}")
        if split in joins and joins[split] in upstream[split]:
            errors.append(f"{split}: back edges must loop within one branch or sequential part, not over a fan-out")
        for key in order:
            group = frozenset(edge_id for edge_id, region in regions.items() if key in region)
            if group:
                scopes[key].append((split, group))

    plan = {}
    for key in order:
        node = nodes[key]
        if scopes[key] and node["node_kind"] not in ("task", "join"):
            errors.append(f"{key}: parallel region may contain only task/join nodes")
        plan[key] = _Node(node["node_kind"], node["max_attempts"], tuple(outgoing[key]), tuple(scopes[key]))
    for node_id, edges in outgoing.items():
        for edge in edges:
            if edge.max_traversals is None:
                continue
            # A declared bound, not a topological index, identifies a back edge.
            # Test the region between its endpoints along any connecting DAG path.
            path_nodes = {key for key in descendants[edge.target] if node_id in descendants[key]}
            path_nodes |= {key for key in descendants[node_id] if edge.target in descendants[key]}
            if plan[edge.target].scope != plan[node_id].scope or edge.target in concurrent or any(
                plan[key].scope != plan[node_id].scope for key in path_nodes
            ):
                errors.append(f"{edge.id}: back edge must loop within one branch or sequential part")
    return plan, joins, upstream


def _compile_records(work: _Record, definition: _Record, graph: _Record, nodes: Sequence[_Record],
                     edges: Sequence[_Record], assignments: Sequence[_Record],
                     limits: Mapping[str, int], *, v3: bool = False,
                     executing: bool = True) -> tuple[list[str], _Plan | dict | None]:
    errors: list[str] = []
    if v3:
        allowed = (_GRAPHRUN_ENGINE,) if executing else (_GRAPHRUN_ENGINE, _REFERENCE_ENGINE)
        if graph.get("engine_id") not in allowed:
            errors.append(f"work v3 engine_id must be {' or '.join(allowed)}")
        if graph.get("engine_version") != COMPILE_RULES_VERSION:
            errors.append(f"work v3 engine_version must be {COMPILE_RULES_VERSION}")
    keys = ("max_graph_nodes", "max_graph_edges", "max_graph_steps", "max_graph_attempts", "max_graph_parallel_branches")
    if any(type(limits.get(key)) is not int or limits[key] < 1 for key in keys):
        return ["limits must provide positive integers for " + ", ".join(keys)], None
    target_kind = definition.get("target_kind")
    name = definition.get("target_name")
    if target_kind not in ("team", "officer") or not _identifier(name) or (target_kind, name) != (
        work.get("target_kind"), work.get("target_name")
    ):
        errors.append("resolved definition target_kind and target_name must match the WorkSpec target")
    bound_key, other_key = ("officer_executor_id", "manager_executor_id") if target_kind == "officer" else (
        "manager_executor_id", "officer_executor_id"
    )
    bound = definition.get(bound_key)
    evaluator = definition.get("evaluator_executor_id")
    if not _identifier(bound) or other_key in definition:
        errors.append(f"resolved definition requires {bound_key} and no {other_key}")
    independence = definition.get("evaluator_independence", "executor") if v3 else "executor"
    evaluator_role = None
    if independence == "role":
        role_key = "officer_role" if target_kind == "officer" else "manager_role"
        bound_role = definition.get(role_key)
        evaluator_role = definition.get("evaluator_role")
        if not _identifier(evaluator):
            errors.append("resolved definition requires evaluator_executor_id to be an identifier")
        if not _identifier(bound_role):
            errors.append(f"resolved definition requires {role_key} to be an identifier")
        if not _identifier(evaluator_role):
            errors.append("resolved definition requires evaluator_role to be an identifier")
        elif evaluator_role == bound_role:
            errors.append("resolved definition requires an independent evaluator_role")
    elif independence != "executor":
        errors.append("evaluator_independence must be executor or role")
    elif not _identifier(evaluator) or evaluator == bound:
        errors.append("resolved definition requires an independent evaluator_executor_id")
    if not isinstance(definition.get("candidate_executors"), (list, tuple)):
        errors.append("resolved definition requires a candidate_executors array")
    cap = definition.get("max_parallel_branches", 1)
    if not _integer(cap, limits["max_graph_parallel_branches"]):
        errors.append("max_parallel_branches must be within the parallel branch limit")
    elif target_kind == "officer" and cap != 1:
        errors.append("Officer graphs require a sequential resolved definition")
    if not _integer(graph.get("max_steps"), limits["max_graph_steps"]):
        errors.append("max_steps exceeds limits or is not positive")
    if not 2 <= len(nodes) <= limits["max_graph_nodes"] or len(edges) > limits["max_graph_edges"]:
        return errors + ["node or edge count exceeds graph limits (minimum two nodes)"], None
    if not graph.get("owner_operation_id") or graph["owner_operation_id"] != work.get("owner_operation_id"):
        errors.append("GraphSpec and WorkSpec owner_operation_id must match")
    if not graph.get("graph_id") or not _integer(graph.get("graph_revision"), 2147483647):
        errors.append("GraphSpec requires graph_id and a positive graph_revision")
    inventories = []
    for items, key in ((nodes, "node_id"), (edges, "edge_id")):
        index: dict[str, _Record] = {}
        for item in items:
            record_id = item.get(key)
            if not isinstance(record_id, str) or not record_id or record_id in index:
                errors.append(f"missing or duplicate {key}: {record_id!r}")
                continue
            index[record_id] = item
            if v3 and not _identifier(record_id):
                errors.append(f"{key} must be an identifier: {record_id!r}")
            if any(item.get(pin) != graph.get(pin) for pin in ("graph_id", "graph_revision")):
                errors.append(f"{record_id}: {key} graph identity or revision does not match GraphSpec")
        listed = graph.get(key + "s", ())
        if not isinstance(listed, (list, tuple)) or len(listed) != len(index) or set(listed) != set(index) or key + "s" not in graph:
            errors.append(f"GraphSpec {key}s must match the record inventory exactly")
        inventories.append(index)
    node_map, edge_map = inventories
    start_id = graph.get("start_node_id")
    if start_id not in node_map or {key for key, node in node_map.items() if node.get("node_kind") == "start"} - {start_id}:
        errors.append("start_node_id must reference a node and name the unique start-kind node if present")
    for node_id, node in node_map.items():
        kind = node.get("node_kind")
        if kind not in _KINDS:
            errors.append(f"{node_id}: invalid node_kind")
        if (node.get("join_policy") != "all" if kind == "join" else "join_policy" in node):
            errors.append(f"{node_id}: join_policy=all is required exactly on join nodes")
        if v3:
            if "handler_id" in node and not _identifier(node["handler_id"]):
                errors.append(f"{node_id}: handler_id must be an identifier")
            if executing and kind == "human_gate" and "handler_id" not in node:
                errors.append(f"{node_id}: human_gate requires an Operation handler")
        if not _integer(node.get("max_attempts"), limits["max_graph_attempts"]):
            errors.append(f"{node_id}: max_attempts exceeds limits or is not positive")
    outgoing: dict[str, list[_Edge]] = {key: [] for key in node_map}
    for edge_id, edge in sorted(edge_map.items()):
        source, target = edge.get("source_node_id"), edge.get("target_node_id")
        condition = edge.get("condition")
        bound = edge.get("max_traversals")
        if source not in node_map or target not in node_map:
            errors.append(f"{edge_id}: missing source or target node reference")
            continue
        if (target == start_id and (bound is None or node_map[target].get("node_kind") == "start")) or (
            node_map[source].get("node_kind") == "terminal"
        ):
            errors.append(f"{edge_id}: no forward edges into start, back edges into start-kind or edges out of terminal")
        if condition not in (*_FORK, "failure", "approved", "rejected"):
            errors.append(f"{edge_id}: invalid condition")
        if "max_traversals" in edge and not _integer(bound, 256):
            errors.append(f"{edge_id}: back edge max_traversals must be between 1 and 256")
        outgoing[source].append(_Edge(edge_id, source, target, condition, bound))
    if errors:
        return errors, None
    if graph.get("graph_digest") != graph_digest(graph, nodes, edges):
        errors.append("GraphSpec graph_digest does not match its graph payload")
    _assignments(work, definition, graph, node_map, assignments, errors, evaluator_role=evaluator_role)
    if v3:
        return _compile_v3(graph, node_map, outgoing, assignments, start_id, cap, target_kind == "officer", errors)
    plan, joins, upstream = _topology(node_map, outgoing, start_id, cap > 1, errors)
    if errors:
        return errors, None
    binding_digest = digest({"work_spec_digest": work.get("spec_digest"), "graph_digest": graph["graph_digest"],
                             "work_run_id": assignments[0]["work_run_id"] if assignments else None, "cap": cap})
    return [], _Plan(MappingProxyType(plan), MappingProxyType(joins), MappingProxyType(upstream), binding_digest,
                     graph["max_steps"], cap,
                     tuple(sorted((item["node_id"], item["assignment_generation"]) for item in assignments)),
                     target_kind == "officer")


def _compile(work: _Record, definition: _Record, graph: _Record, nodes: Sequence[_Record],
             edges: Sequence[_Record], assignments: Sequence[_Record],
             limits: Mapping[str, int]) -> tuple[list[str], _Plan | None]:
    try:
        return _compile_records(work, definition, graph, nodes, edges, assignments, limits)
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError) as exc:
        return [f"malformed graph records: {exc}"], None


def validate_graph(work_spec: _Record, resolved_definition: _Record, graph_spec: _Record, nodes: Sequence[_Record],
                   edges: Sequence[_Record], assignments: Sequence[_Record], limits: Mapping[str, int]) -> list[str]:
    """Check graph semantics against an admitted WorkSpec and its owner resolution.

    Pass an Operation-owned dict with matching target_kind and target_name,
    manager_executor_id for a Team or officer_executor_id for an Officer,
    and an independent evaluator_executor_id. candidate_executors is an array
    of records with executor_id, role_id/version/digest and capability_id/version/digest
    (six separate pin fields); repeat an executor to admit more than one Profile.
    max_parallel_branches is optional: absent or 1 is sequential, and only Teams
    may set it above 1, within the Core branch limit. The evaluator cannot be
    assigned to any task. Officer tasks share one exact Profile and use the
    bound executor except for recorded limit reroutes.

    Pass current assignments, not history. The Operation verifies evidence,
    executor admission and Profile continuity with the previous assignment.
    Splits require closing all-joins. Bounded edges stay within a branch or
    sequential part. Malformed records produce errors; this is not a schema
    validator or an admission decision.
    """
    errors, _ = _compile(work_spec, resolved_definition, graph_spec, nodes, edges, assignments, limits)
    return errors


@dataclass(frozen=True)
class Progress:
    """Immutable snapshot: ready nodes are reserved; active nodes are dispatched.

    Dispatch after limit checks, then advance only on a settled outcome. An
    unresolved invocation stays active. Completed and failed IDs are historical:
    a node can occur in both sets across visits. For the run outcome, a binding
    reads status for graph termination and unrepaired_failed_node_ids for recorded
    failures not followed by success or approval of the same node. Handling a
    failure elsewhere can complete the graph without clearing that node's failure.
    The adapter owns effect identity, checkpoints, checkpoint integrity and the
    PAUSE/CUTOVER/CANCEL barriers.
    """

    _plan: _Plan = field(repr=False)
    status: _Status = "running"
    ready_node_ids: tuple[str, ...] = ()
    active_node_ids: tuple[str, ...] = ()
    queued_node_ids: tuple[str, ...] = ()
    reconcile_node_ids: tuple[str, ...] = ()
    completed_node_ids: frozenset[str] = frozenset()
    failed_node_ids: frozenset[str] = frozenset()
    unrepaired_failed_node_ids: frozenset[str] = frozenset()
    steps: int = 0
    attempts: tuple[tuple[str, int], ...] = ()
    traversals: tuple[tuple[str, int], ...] = ()
    terminal_node_id: str | None = None
    failure_reason: str | None = None
    _arrivals: tuple[tuple[str, frozenset[str]], ...] = field(default=(), repr=False)
    _drains: tuple[str, ...] = field(default=(), repr=False)  # closing join IDs
    _started_tasks: frozenset[str] = field(default=frozenset(), repr=False)

    @property
    def waiting_node_ids(self) -> tuple[str, ...]:
        """Joins waiting on dependencies or on sibling reconciliation."""
        return tuple(key for key, _ in self._arrivals) + self._drains

    def to_record(self) -> dict[str, Any]:
        """Return a detached, versioned JSON record for a checkpoint or history rollover."""
        return {
            "version": _PROGRESS_VERSION, "binding_digest": self._plan.binding_digest,
            "status": self.status, "steps": self.steps, "terminal_node_id": self.terminal_node_id,
            "failure_reason": self.failure_reason,
            "ready_node_ids": list(self.ready_node_ids), "active_node_ids": list(self.active_node_ids),
            "queued_node_ids": list(self.queued_node_ids), "reconcile_node_ids": list(self.reconcile_node_ids),
            "completed_node_ids": sorted(self.completed_node_ids), "failed_node_ids": sorted(self.failed_node_ids),
            "unrepaired_failed_node_ids": sorted(self.unrepaired_failed_node_ids),
            "attempts": dict(self.attempts), "traversals": dict(self.traversals),
            "assignment_generations": dict(self.assignment_generations),
            "arrivals": {key: sorted(edges) for key, edges in self._arrivals},
            "drains": list(self._drains), "started_tasks": sorted(self._started_tasks),
        }

    @property
    def assignment_generations(self) -> tuple[tuple[str, int], ...]:
        """The current generation of each task's assignment."""
        return self._plan.generations

    def with_assignment_generation(self, node_id: str, generation: int, *,
                                   selection_evidence_reference: _Record | None = None) -> Progress:
        """Fence to a new Operation-admitted assignment without losing reservations.

        The Operation persists the replacement assignment and its evidence, and
        verifies its executor and Profile pins. Team tasks cannot reroute after
        their first dispatch; Officers can reroute their next invocation.
        """
        generations = dict(self.assignment_generations)
        if node_id not in generations or not _integer(generation, 2147483647) or generation <= generations[node_id]:
            raise ValueError(f"{node_id}: reroute requires a newer task assignment generation")
        if self.status != "running" or node_id in self.active_node_ids or (
            node_id in self._started_tasks and (not self._plan.officer or node_id not in self.ready_node_ids)
        ):
            raise ValueError(f"{node_id}: assignment is not eligible for a reroute")
        if not isinstance(selection_evidence_reference, Mapping) or not selection_evidence_reference:
            raise ValueError(f"{node_id}: reroute requires selection evidence")
        generations[node_id] = generation
        plan = replace(self._plan, generations=tuple(sorted(generations.items())))
        return replace(self, _plan=plan)


class _Turn:
    """Scratch state for one pure transition; never shared between snapshots."""

    def __init__(self, progress: Progress):
        self.previous = progress
        self.plan = progress._plan
        self.active = list(progress.active_node_ids)
        self.ready = list(progress.ready_node_ids)
        self.queue = deque(progress.queued_node_ids)
        self.arrivals = dict(progress._arrivals)
        self.drains = list(progress._drains)
        self.completed = set(progress.completed_node_ids)
        self.failed = set(progress.failed_node_ids)
        self.unrepaired_failed = set(progress.unrepaired_failed_node_ids)
        self.attempts = Counter(dict(progress.attempts))
        self.traversals = Counter(dict(progress.traversals))
        self.steps = progress.steps
        self.terminal = progress.terminal_node_id
        self.failure = progress.failure_reason

    def _quiescing(self, node_id: str) -> bool:
        return self.failure is not None or any(node_id in self.plan.upstream[join] for join in self.drains)

    def _fail(self, reason: str) -> None:
        self.ready.clear()
        self.failure = reason
        self.queue.clear()
        self.arrivals.clear()
        self.drains.clear()

    def _branch_failure(self, node_id: str, reason: str) -> None:
        scope = self.plan.nodes[node_id].scope
        if not scope:
            self._fail(f"{node_id}: {reason}")
            return
        split = scope[-1][0]
        join = self.plan.joins[split]
        if not _matching(self.plan.nodes[join].outgoing, "failure"):
            self._fail(f"{node_id}: {reason}; join {join} has no failure edge")
            return
        # In an overlapping DAG region, every prerequisite of the failed join
        # is a sibling for reconciliation purposes, even across split boundaries.
        upstream = self.plan.upstream[join]
        self.ready = [key for key in self.ready if key not in upstream]
        self.queue = deque(key for key in self.queue if key not in upstream)
        self.arrivals = {key: value for key, value in self.arrivals.items() if key not in upstream}
        self.drains = [key for key in self.drains if key not in upstream]
        self.drains.append(join)

    def _enqueue(self, node_id: str) -> None:
        self.attempts.pop(node_id, None)  # A new visit, unlike retry.
        self.queue.append(node_id)

    def _take(self, edge: _Edge) -> bool:
        if edge.max_traversals is not None:
            if self.traversals[edge.id] >= edge.max_traversals:
                return False
            self.traversals[edge.id] += 1
        if self._quiescing(edge.target):
            return True
        if self.plan.nodes[edge.target].kind == "join":
            self.arrivals[edge.target] = self.arrivals.get(edge.target, frozenset()) | {edge.id}
        else:
            self._enqueue(edge.target)
        return True

    def _has_live_predecessor(self, join: str) -> bool:
        upstream = self.plan.upstream[join]
        return any(key in upstream for key in (*self.active, *self.ready, *self.queue)) or any(
            key != join and key in upstream for key in (*self.arrivals, *self.drains)
        )

    def _release_joins(self) -> None:
        # Once no other live node can reach this barrier, every untaken incoming
        # edge is dead. Include arcs whose traversal budgets have been exhausted:
        # a still-live predecessor must settle (and may fail) before release.
        for join in tuple(self.arrivals):
            if not self._has_live_predecessor(join):
                del self.arrivals[join]
                self._enqueue(join)

    def _mark_failed(self, node_id: str) -> None:
        self.failed.add(node_id)
        self.unrepaired_failed.add(node_id)

    def _mark_completed(self, node_id: str, outcome: _Outcome) -> None:
        self.completed.add(node_id)
        if outcome in ("success", "approved"):
            self.unrepaired_failed.discard(node_id)

    def _route_failure(self, node_id: str, reason: str) -> None:
        self._mark_failed(node_id)
        handlers = _matching(self.plan.nodes[node_id].outgoing, "failure")
        if not handlers:
            self._branch_failure(node_id, reason)
        for edge in handlers:
            if not self._take(edge):
                self._branch_failure(node_id, f"{edge.id} exceeded max_traversals")
                break

    def resolve(self, node_id: str, outcome: _Outcome) -> None:
        self.active.remove(node_id)
        if self._quiescing(node_id):
            if outcome == "failure":
                self._mark_failed(node_id)
            else:
                self._mark_completed(node_id, outcome)
            return  # Reconciled sibling; never follow its outgoing edges.
        node = self.plan.nodes[node_id]
        if outcome == "failure":
            if self.attempts[node_id] < node.max_attempts:
                self.queue.append(node_id)
            else:
                self._route_failure(node_id, "node failed after max_attempts")
            return
        for edge in _matching(node.outgoing, outcome):
            if not self._take(edge):
                self._route_failure(node_id, f"{edge.id} exceeded max_traversals")
                break
        else:
            self._mark_completed(node_id, outcome)
            if node.kind == "terminal":
                self.terminal = node_id

    def finish(self) -> Progress:
        while self.failure is None:
            join = next((key for key in self.drains if not self._has_live_predecessor(key)), None)
            if join is not None and self.steps + len(self.ready) < self.plan.max_steps:
                self.drains.remove(join)
                self.steps += 1  # A failed barrier consumes a step but invokes no handler.
                self._route_failure(join, "branch failed")
                continue
            self._release_joins()
            if self.steps >= self.plan.max_steps and (join is not None or self.queue):
                node_id = join if join is not None else self.queue[0]
                self._mark_failed(node_id)
                self._fail(f"{node_id}: exceeded max_steps")
                break
            if not self.queue or len(self.active) + len(self.ready) >= self.plan.cap or (
                self.steps + len(self.ready) >= self.plan.max_steps
            ):
                break
            self.ready.append(self.queue.popleft())
        if self.failure is None and not (self.active or self.ready or self.queue) and (self.arrivals or self.drains):
            self._fail("join dependencies stalled")
        reconcile = tuple(key for key in self.active if self._quiescing(key))
        status: _Status = "running"
        if self.failure is not None:
            status = "draining" if self.active else "failed"
        elif not (self.active or self.ready or self.queue):
            status = "completed"
        return replace(self.previous, status=status, ready_node_ids=tuple(self.ready),
                       active_node_ids=tuple(self.active), queued_node_ids=tuple(self.queue), reconcile_node_ids=reconcile,
                       completed_node_ids=frozenset(self.completed), failed_node_ids=frozenset(self.failed),
                       unrepaired_failed_node_ids=frozenset(self.unrepaired_failed),
                       steps=self.steps, attempts=tuple(sorted(self.attempts.items())),
                       traversals=tuple(sorted(self.traversals.items())), terminal_node_id=self.terminal,
                       failure_reason=self.failure, _arrivals=tuple(sorted(self.arrivals.items())), _drains=tuple(self.drains))


def start(work_spec: _Record, resolved_definition: _Record, graph_spec: _Record, nodes: Sequence[_Record],
          edges: Sequence[_Record], assignments: Sequence[_Record], limits: Mapping[str, int]) -> Progress:
    """Validate as in validate_graph and reserve the start node, or raise ValueError."""
    errors, plan = _compile(work_spec, resolved_definition, graph_spec, nodes, edges, assignments, limits)
    if plan is None:
        raise ValueError("invalid graph: " + "; ".join(errors))
    return _Turn(Progress(plan, queued_node_ids=(graph_spec["start_node_id"],))).finish()


def dispatch(progress: Progress, node_id: str) -> Progress:
    """Mark a reserved node started, consuming one attempt and one step."""
    if node_id not in progress.ready_node_ids:
        raise ValueError(f"node is not reserved: {node_id!r}")
    attempts = dict(progress.attempts)
    attempts[node_id] = attempts.get(node_id, 0) + 1
    started_tasks = progress._started_tasks
    if progress._plan.nodes[node_id].kind == "task":
        started_tasks = started_tasks | {node_id}
    return replace(progress, ready_node_ids=tuple(key for key in progress.ready_node_ids if key != node_id),
                   active_node_ids=(*progress.active_node_ids, node_id), attempts=tuple(sorted(attempts.items())),
                   steps=progress.steps + 1, _started_tasks=started_tasks)


def advance(progress: Progress, node_id: str, outcome: _Outcome, *, assignment_generation: int | None = None) -> Progress:
    """Settle a dispatched node and return the next snapshot and reservations.

    A failed outcome retries before following a failure or always edge. Attempts
    reset on a new visit, including loop reentry; steps and traversals are run-wide.
    Ready order is FIFO by arrival, with fan-out ties ordered by edge ID. A failed
    region drains before its closing join handles failure or the GraphRun fails.

    Pass assignment_generation to compare against this task's pin rather than
    a graph-wide generation. The adapter owns reroute admission, attempt identity
    and stale-result fencing if it supplies only an already-fenced outcome.
    """
    if outcome not in _OUTCOMES:
        raise ValueError(f"unknown outcome: {outcome!r}")
    if node_id not in progress.active_node_ids:
        raise ValueError(f"node is not active: {node_id!r}")
    if assignment_generation is not None and (type(assignment_generation) is not int or
            dict(progress.assignment_generations).get(node_id) != assignment_generation):
        raise ValueError(f"stale or unexpected assignment_generation for {node_id!r}")
    turn = _Turn(progress)
    turn.resolve(node_id, outcome)
    return turn.finish()


def restore(work_spec: _Record, resolved_definition: _Record, graph_spec: _Record, nodes: Sequence[_Record],
            edges: Sequence[_Record], assignments: Sequence[_Record], limits: Mapping[str, int], record: _Record) -> Progress:
    """Restore a trusted checkpoint without dispatching or settling anything.

    Supply the same admitted graph, WorkSpec, owner resolution and limits, but
    the *current* assignment inventory, including any reroutes. Checkpoint
    authentication and the owner journal of attempts and effects belong to the
    Operation. Version 1 cannot distinguish repaired from unrepaired failures.
    """
    errors, plan = _compile(work_spec, resolved_definition, graph_spec, nodes, edges, assignments, limits)
    if plan is None:
        raise ValueError("invalid graph: " + "; ".join(errors))
    try:
        if type(record["version"]) is not int or record["version"] != _PROGRESS_VERSION:
            raise ValueError("checkpoint version mismatch")
        if record["binding_digest"] != plan.binding_digest:
            raise ValueError("graph binding mismatch")
        generations = record["assignment_generations"]
        if generations != dict(plan.generations) or any(type(value) is not int for value in generations.values()):
            raise ValueError("checkpoint assignment generations do not match current assignments")
        progress = Progress(
            plan, status=record["status"], steps=record["steps"], terminal_node_id=record["terminal_node_id"],
            failure_reason=record["failure_reason"], ready_node_ids=tuple(record["ready_node_ids"]),
            active_node_ids=tuple(record["active_node_ids"]), queued_node_ids=tuple(record["queued_node_ids"]),
            reconcile_node_ids=tuple(record["reconcile_node_ids"]), completed_node_ids=frozenset(record["completed_node_ids"]),
            failed_node_ids=frozenset(record["failed_node_ids"]),
            unrepaired_failed_node_ids=frozenset(record["unrepaired_failed_node_ids"]),
            attempts=tuple(sorted(record["attempts"].items())),
            traversals=tuple(sorted(record["traversals"].items())), _started_tasks=frozenset(record["started_tasks"]),
            _arrivals=tuple(sorted((key, frozenset(value)) for key, value in record["arrivals"].items())),
            _drains=tuple(record["drains"]),
        )
        live = (*progress.ready_node_ids, *progress.active_node_ids, *progress.queued_node_ids, *progress.waiting_node_ids)
        bounds = {edge.id: edge.max_traversals for node in plan.nodes.values() for edge in node.outgoing
                  if edge.max_traversals is not None}
        incoming = {key: set() for key, _ in progress._arrivals}
        for node in plan.nodes.values():
            for edge in node.outgoing:
                if edge.target in incoming:
                    incoming[edge.target].add(edge.id)
        live_set = set(live)
        known = live_set | progress.completed_node_ids | progress.failed_node_ids
        if (
            progress.to_record() != record or progress.status not in ("running", "completed", "draining", "failed")
            or len(live_set) != len(live) or not known <= plan.nodes.keys()
            or not progress.unrepaired_failed_node_ids <= progress.failed_node_ids
            or not (progress.failed_node_ids - progress.unrepaired_failed_node_ids) <= progress.completed_node_ids
            or not progress._started_tasks <= dict(plan.generations).keys()
            or not set(progress.reconcile_node_ids) <= set(progress.active_node_ids)
            or not all(plan.nodes[key].kind == "join" for key in progress.waiting_node_ids)
            or (progress.terminal_node_id is not None and plan.nodes[progress.terminal_node_id].kind != "terminal")
            or (progress.failure_reason is not None and not isinstance(progress.failure_reason, str))
            or any(not edges or not edges <= incoming[key] for key, edges in progress._arrivals)
            or type(progress.steps) is not int or not 0 <= progress.steps <= plan.max_steps - len(progress.ready_node_ids)
            or len(progress.active_node_ids) + len(progress.ready_node_ids) > plan.cap
            or not set(progress.active_node_ids) <= dict(progress.attempts).keys()
            or any(not _integer(value, plan.nodes[key].max_attempts) for key, value in progress.attempts)
            or any(not _integer(value, bounds[key]) for key, value in progress.traversals)
        ):
            raise ValueError("malformed progress state")
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"invalid progress record: {exc}") from exc
    return progress


def validate_graph_v3(work_spec: _Record, resolved_definition: _Record, graph_spec: _Record, nodes: Sequence[_Record],
                      edges: Sequence[_Record], assignments: Sequence[_Record], limits: Mapping[str, int], *,
                      executing: bool = True) -> tuple[list[str], dict[str, Any] | None]:
    """Return (correction messages, None) or ([], detached JSON plan).

    Like validate_graph, this checks semantics over Core-schema-checked records.
    evaluator_independence defaults to "executor". In "role" mode, the
    resolution must also supply evaluator_role and manager_role (Team) or
    officer_role (Officer) as Core identifiers. The evaluator role must differ
    from the bound role and every task's role_id; executor IDs may be shared.
    executing=False admits the deterministic engine only for reference plans;
    only the Temporal/LangGraph engine can be compiled for execution. The
    Operation checks that all referenced handlers (including gates) are registered.
    """
    try:
        return _compile_records(work_spec, resolved_definition, graph_spec, nodes, edges, assignments, limits,
                                v3=True, executing=executing)
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError) as exc:
        return [f"malformed graph records: {exc}"], None


def _compile_v3(graph, nodes, outgoing, assignments, start_id, cap, officer, errors):
    forward, _, forks, order = _forward_topology(nodes, outgoing, cap > 1, errors)
    if errors:
        return errors, None
    adjacent = {key: tuple(edge.target for edge in edges) for key, edges in forward.items()}
    reverse = _reverse_edges(outgoing)
    descendants = {key: _walk(key, adjacent) for key in order}
    scopes = {key: () for key in order}  # ordered branch edge IDs, outermost first
    closing = {}
    branches = {}
    for key in sorted(nodes):
        if start_id not in _walk(key, reverse):
            errors.append(f"{key}: unreachable from start")
    for split in order:
        if split not in forks:
            continue
        entries = [edge for edge in forward[split] if edge.id in forks[split]]
        common = frozenset.intersection(*(descendants[edge.target] for edge in entries))
        candidates = [key for key in order if key in common and nodes[key]["node_kind"] == "join"]
        for join in candidates:
            regions = [_walk(edge.target, adjacent, stop=join) for edge in entries]
            # A bounded repair arc can be the way back to a path to the join,
            # but it may not be used to rescue an escape into another region.
            def can_exit(region):
                return _walk(join, {key: tuple(n for n in reverse[key] if n in region)
                                    for key in (*region, join)})

            exposed = set().union(*(region - can_exit(region) for region in regions))
            if not exposed:
                break
        else:
            errors.append(f"{split}: fan-out has no closing all-join covering every region node")
            if candidates:
                errors.extend(f"{key}: no path to closing all-join {join}" for key in sorted(exposed))
            continue
        counts = Counter(key for region in regions for key in region)
        if overlap := sorted(key for key, count in counts.items() if count > 1):
            errors.append(f"{split}: branches overlap before closing all-join {join}: {', '.join(overlap)}")
            continue
        closing[split] = join
        branches[split] = entries
        for edge, region in zip(entries, regions):
            for key in region:
                scopes[key] += (edge.id,)
    if errors:
        return errors, None

    branch_join = {edge.id: closing[split] for split, entries in branches.items() for edge in entries}
    for split, join in closing.items():
        scope = scopes[split]
        # A nested split may close here or at the current branch's own exit.
        if scopes[join] != scope and (not scope or branch_join[scope[-1]] != join):
            errors.append(f"{split}: closing all-join {join} crosses a branch boundary")
    for source in sorted(outgoing):
        scope = scopes[source]
        for edge in outgoing[source]:
            target, dest = edge.target, scopes[edge.target]
            if edge.max_traversals is not None:
                # Equal endpoint scopes alone miss a loop around an entire fork.
                across = any(scopes[key] != scope for a, b in ((source, target), (target, source))
                             for key in descendants[a] if b in descendants[key])
                if scope != dest or target in closing.values() or across:
                    errors.append(f"{edge.id}: back edge must loop within one branch or sequential part")
            elif scope != dest and not (
                edge.id in branch_join and dest == (*scope, edge.id)
                or scope and target == branch_join[scope[-1]]
            ):
                errors.append(f"{edge.id}: edge crosses a branch boundary ({source} -> {target})")
    if errors:
        return errors, None

    def layer(entry, scope=(), exit_id=None):
        local = [key for key in order if scopes[key] == scope]
        return {"entry": entry, "exit": exit_id, "nodes": local, "forks": {
            key: {"join": closing[key], "branches": [
                {"edge_id": edge.id, **layer(edge.target, (*scope, edge.id), closing[key])}
                for edge in branches[key]
            ]} for key in local if key in closing
        }}

    return [], {
        "engine_id": graph["engine_id"], "engine_version": graph["engine_version"],
        "start": start_id, "max_steps": graph["max_steps"], "cap": cap, "officer": officer,
        "generations": {item["node_id"]: item["assignment_generation"]
                        for item in sorted(assignments, key=lambda item: item["node_id"])},
        "tree": layer(start_id),
        "nodes": {key: {"kind": nodes[key]["node_kind"], "max_attempts": nodes[key]["max_attempts"],
                        "handler_id": nodes[key].get("handler_id"), "handler_version": nodes[key].get("handler_version"),
                        "edges": [{"id": edge.id, "target": edge.target, "condition": edge.condition,
                                   "max_traversals": edge.max_traversals} for edge in outgoing[key]],
                        "joins": list(dict.fromkeys(branch_join[bid] for bid in scopes[key]))} for key in order},
    }


class GenerationBook:
    """Fence current task assignments without granting admission or checking Profile continuity."""

    def __init__(self, run: RunBook):
        self._run = run
        self._current = dict(run.plan["generations"])

    def get(self, node_id: str) -> int | None:
        return self._current.get(node_id)

    def to_record(self) -> dict[str, int]:
        return dict(self._current)

    def reroute(self, node_id: str, gen: int, evidence: _Record) -> None:
        current = self.get(node_id)
        if current is None or not _integer(gen, 2147483647) or gen <= current:
            raise ValueError(f"{node_id}: reroute requires a newer task assignment generation")
        run = self._run
        if run.quiescing(node_id) or node_id in run.active or (node_id in run.started_tasks and (
            not run.plan["officer"] or node_id not in run.reserved
        )):
            raise ValueError(f"{node_id}: assignment is not eligible for a reroute")
        if not isinstance(evidence, Mapping) or not evidence:
            raise ValueError(f"{node_id}: reroute requires selection evidence")
        self._current[node_id] = gen

    def fence(self, node_id: str, gen: int) -> None:
        if type(gen) is not int or self.get(node_id) != gen:
            raise ValueError(f"stale or unexpected assignment_generation for {node_id!r}")


class RunBook:
    """Synchronous v3 counters and routing decisions, with no scheduling or I/O.

    The interpreter owns visitation, concurrency and barrier waits. A reservation
    owns a step ticket before dispatch; a not_started outcome releases its count
    but never reuses its ticket. There is no restore inside a Workflow run.
    """

    def __init__(self, plan: _Record):
        self.plan = plan
        self.generations = GenerationBook(self)
        self.steps = self._ticket = 0
        self.attempts: Counter[str] = Counter()
        self.traversals: Counter[str] = Counter()
        self.reserved: set[str] = set()
        self.active: set[str] = set()
        self.started_tasks: set[str] = set()
        self.completed: set[str] = set()
        self.failed: set[str] = set()
        self.unrepaired: set[str] = set()
        self.stopped_joins: set[str] = set()
        self.terminal: str | None = None
        self.failure_reason: str | None = None
        self.stop: Exception | str | None = None
        self._finished = False

    def halt(self, reason: Exception | str) -> None:
        if self.stop is None and not self._finished:
            self.stop = reason
            self.failure_reason = self.failure_reason or str(reason)

    def quiescing(self, node_id: str) -> bool:
        return self._finished or self.failure_reason is not None or any(
            join in self.stopped_joins for join in self.plan["nodes"][node_id]["joins"]
        )

    def _step(self, node_id: str) -> bool:
        if self.steps >= self.plan["max_steps"]:
            self._mark_failed(node_id)
            self.failure_reason = f"{node_id}: exceeded max_steps"
            return False
        self.steps += 1
        self._ticket += 1
        return True

    def reserve(self, node_id: str, *, new_visit: bool) -> tuple[int, int] | None:
        if self.quiescing(node_id):
            return None
        if new_visit:
            self.attempts.pop(node_id, None)
        if not self._step(node_id):
            return None
        self.attempts[node_id] += 1
        self.reserved.add(node_id)
        return self._ticket, self.attempts[node_id]

    def mark_started(self, node_id: str) -> None:
        """Mark the reservation dispatched; assignment changes are now fenced."""
        self.reserved.discard(node_id)
        self.active.add(node_id)
        if self.generations.get(node_id) is not None:
            self.started_tasks.add(node_id)

    def _mark_failed(self, node_id: str) -> None:
        self.failed.add(node_id)
        self.unrepaired.add(node_id)

    def _edges(self, node_id: str, outcome: str) -> list[dict]:
        return [edge for edge in self.plan["nodes"][node_id]["edges"] if edge["condition"] in ("always", outcome)]

    def _branch_failure(self, node_id: str, reason: str) -> None:
        # Escalate across handler-less failed barriers immediately, without
        # counting them as invocations. LangGraph still drains in-flight work.
        for join in reversed(self.plan["nodes"][node_id]["joins"]):
            self.stopped_joins.add(join)
            if self._edges(join, "failure"):
                return
            reason += f"; join {join} has no failure edge"
        self.failure_reason = f"{node_id}: {reason}"

    def _route(self, node_id: str, outcome: str, reason: str) -> list[str]:
        matches = self._edges(node_id, outcome)
        for edge in matches:
            key, bound = edge["id"], edge["max_traversals"]
            if bound is not None:
                if self.traversals[key] >= bound:
                    reason = f"{key} exceeded max_traversals"
                    if outcome != "failure":
                        return self._route(node_id, "failure", reason)
                    matches = []
                    break
                self.traversals[key] += 1
        if outcome == "failure":
            self._mark_failed(node_id)
            if not matches:
                self._branch_failure(node_id, reason)
        else:
            self._mark_completed(node_id, outcome)
            if self.plan["nodes"][node_id]["kind"] == "terminal":
                self.terminal = node_id
        return [edge["target"] for edge in matches]

    def failed_barrier(self, node_id: str) -> list[str]:
        """A drained join with a failure route consumes one step, but no attempt."""
        if self.quiescing(node_id) or not self._step(node_id):
            return []
        return self._route(node_id, "failure", "branch failed")

    def _mark_completed(self, node_id: str, outcome: str) -> None:
        self.completed.add(node_id)
        if outcome in ("success", "approved"):
            self.unrepaired.discard(node_id)

    def settle(self, node_id: str, outcome: str, *, generation: int | None = None,
               stop: Exception | str | None = None) -> list[str] | None:
        """Record an attempt; return targets, or None to retry the same visit."""
        if generation is not None:
            self.generations.fence(node_id, generation)
        if outcome == "not_started":
            if node_id not in self.reserved:
                raise ValueError(f"{node_id}: not_started after dispatch")
            self.reserved.remove(node_id)
            self.steps -= 1
            self.attempts[node_id] -= 1
            if not self.attempts[node_id]:
                del self.attempts[node_id]
            self.active.add(node_id)  # unresolved, not a started task
            self.halt(stop if stop is not None else f"{node_id}: not_started")
            return []
        if outcome not in (*_OUTCOMES, "unknown"):
            raise ValueError(f"{node_id}: invalid node outcome: {outcome!r}")
        self.mark_started(node_id)
        if outcome == "unknown":
            self.halt(stop if stop is not None else f"{node_id}: unknown")
            return []
        self.active.remove(node_id)
        if stop is not None:
            self.halt(stop)
        if self.quiescing(node_id):
            if outcome == "failure":
                self._mark_failed(node_id)
            else:
                self._mark_completed(node_id, outcome)
            return []
        if outcome == "failure" and self.attempts[node_id] < self.plan["nodes"][node_id]["max_attempts"]:
            return None
        return self._route(node_id, outcome, "node failed after max_attempts")

    def finish(self) -> None:
        self._finished = True

    def to_record(self) -> dict[str, Any]:
        return {
            "status": "failed" if self.failure_reason is not None else "completed" if self._finished else "running",
            "failure_reason": self.failure_reason, "terminal_node_id": self.terminal, "steps": self.steps,
            "attempts": dict(sorted(self.attempts.items())), "traversals": dict(sorted(self.traversals.items())),
            "assignment_generations": self.generations.to_record(), "started_tasks": sorted(self.started_tasks),
            "active_node_ids": sorted(self.active), "completed_node_ids": sorted(self.completed),
            "failed_node_ids": sorted(self.failed), "unrepaired_failed_node_ids": sorted(self.unrepaired),
        }
