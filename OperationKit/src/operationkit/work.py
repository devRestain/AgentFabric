"""Pure work-v2 GraphSpec checks and scheduling; the Operation owns admission and effects."""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, Literal

from .canonical import digest

__all__ = ["validate_graph", "graph_digest", "Progress", "start", "advance"]

_Record = Mapping[str, Any]
_Scope = tuple[tuple[str, frozenset[str]], ...]  # (split node ID, branch edge IDs merged so far)
_Outcome = Literal["success", "failure", "approved", "rejected"]
_Status = Literal["running", "draining", "completed", "failed"]
_KINDS = ("start", "task", "decision", "human_gate", "join", "terminal")
_OUTCOMES = ("success", "failure", "approved", "rejected")
_FORK = ("always", "success")
_PROFILE_PIN = ("role_id", "role_version", "role_digest", "capability_id", "capability_version", "capability_digest")
_SELECTION = {
    "manager_bounded": ("bounded_manager", "explicit_user", "operation_fixed", "limit_reroute"),
    "officer_direct": ("owner_officer", "explicit_user", "operation_fixed", "limit_reroute"),
    "explicit_assignments": ("explicit_user", "limit_reroute"),
}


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


def _integer(value: object, maximum: int) -> bool:
    return type(value) is int and 1 <= value <= maximum


def _assignments(work: _Record, graph: _Record, nodes: Mapping[str, _Record],
                 assignments: Sequence[_Record], errors: list[str]) -> None:
    # The input inventory contains only current assignments, not history.
    allowed = tuple(work.get("allowed_profiles", ()))
    criteria = {item["criterion_id"] for item in work.get("acceptance_criteria", ())}
    pins: dict[str, _Record] = {}
    for pin in work.get("explicit_assignments", ()):
        node_id = pin["node_id"]
        if node_id in pins:
            errors.append(f"{node_id}: duplicate explicit pin")
        pins[node_id] = pin
        node = nodes.get(node_id)
        if node is None or node["node_kind"] != "task" or not set(pin["criterion_ids"]) <= set(node.get("criterion_ids", ())):
            errors.append(f"{node_id}: explicit pin requires its declared task and criteria")
    for node_id, node in nodes.items():
        if not set(node.get("criterion_ids", ())) <= criteria:
            errors.append(f"{node_id}: unknown criterion reference")

    mode = work.get("delegation_mode")
    counts: Counter[str] = Counter()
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
        if executor not in work.get("allowed_executor_ids", ()):
            errors.append(f"{node_id}: executor is not in allowed_executor_ids")
        if not any(all(assignment.get(key) == profile[key] for key in _PROFILE_PIN) for profile in allowed):
            errors.append(f"{node_id}: assignment Profile pins are not in allowed_profiles")
        authority = assignment.get("selection_authority")
        if authority not in _SELECTION.get(mode, ()):
            errors.append(f"{node_id}: selection_authority is incompatible with delegation_mode")
        generation = assignment.get("assignment_generation")
        if not _integer(generation, 2147483647):
            errors.append(f"{node_id}: invalid assignment_generation")
        evidence = assignment.get("selection_evidence_reference")
        if authority == "limit_reroute" and (
            not _integer(generation, 2147483647) or generation == 1 or not isinstance(evidence, Mapping) or not evidence
        ):
            errors.append(f"{node_id}: limit_reroute requires a newer generation and selection evidence")
        pin = pins.get(node_id)
        if pin is not None:
            if authority != "explicit_user" or any(assignment.get(key) != pin[key] for key in ("executor_id", *_PROFILE_PIN)):
                errors.append(f"{node_id}: assignment cannot override its explicit user pin")
        elif authority == "explicit_user":
            errors.append(f"{node_id}: explicit_user requires a WorkSpec pin")
        if work.get("target_kind") == "officer" and authority != "limit_reroute" and executor != work.get("officer_executor_id"):
            errors.append(f"{node_id}: assignment must match the bound Officer executor")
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
    barrier: tuple[_Edge, ...]  # incoming forward edges of a concurrent join
    scope: _Scope


@dataclass(frozen=True)
class _Plan:
    nodes: Mapping[str, _Node]
    joins: Mapping[str, str]  # split node -> its all-join
    max_steps: int
    cap: int
    generations: tuple[tuple[str, int], ...]
    explicitly_pinned: frozenset[str]
    officer: bool


def _matching(edges: Sequence[_Edge], outcome: _Outcome) -> tuple[_Edge, ...]:
    return tuple(edge for edge in edges if edge.condition in ("always", outcome))


def _topology(nodes: Mapping[str, _Record], outgoing: dict[str, list[_Edge]], start_id: str,
              parallel: bool, errors: list[str]) -> tuple[dict[str, _Node], dict[str, str]]:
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
        return {}, {}

    reachable = {start_id}
    queue.append(start_id)
    while queue:
        for edge in outgoing[queue.popleft()]:
            if edge.target not in reachable:
                reachable.add(edge.target)
                queue.append(edge.target)
    for node_id in sorted(nodes.keys() - reachable):
        errors.append(f"{node_id}: unreachable from start")

    plan: dict[str, _Node] = {}
    joins: dict[str, str] = {}
    for node_id in order:
        node = nodes[node_id]
        kind = node["node_kind"]
        parents = incoming[node_id]
        paths: dict[_Scope, None] = {}
        for edge in sorted(parents, key=lambda edge: edge.id):
            path = plan[edge.source].scope
            if edge.id in forks.get(edge.source, ()):
                path += ((edge.source, frozenset({edge.id})),)
            paths[path] = None
        scope = next(iter(paths), ())
        barrier = ()
        if len(paths) > 1:
            if kind != "join" or node.get("join_policy") != "all":
                errors.append(f"{node_id}: concurrently active incoming branches require an all-join")
            elif scope and all(path and path[:-1] == scope[:-1] and path[-1][0] == scope[-1][0] for path in paths):
                split = scope[-1][0]
                groups = [path[-1][1] for path in paths]
                branches = frozenset().union(*groups)
                if sum(map(len, groups)) != len(branches):
                    errors.append(f"{node_id}: all-join cannot merge overlapping parallel branch groups")
                elif branches == forks[split]:
                    if split in joins:
                        errors.append(f"{node_id}: fan-out requires one closing all-join")
                    joins[split] = node_id
                    scope = scope[:-1]
                else:
                    scope = (*scope[:-1], (split, branches))
                barrier = tuple(parents)
            else:
                errors.append(f"{node_id}: all-join cannot cross parallel regions")
        if scope and kind not in ("task", "join"):
            errors.append(f"{node_id}: parallel region may contain only task/join nodes")
        plan[node_id] = _Node(kind, node["max_attempts"], tuple(outgoing[node_id]), barrier, scope)
    for split in sorted(forks.keys() - joins.keys()):
        errors.append(f"{split}: fan-out has no closing all-join")

    descendants: dict[str, set[str]] = {}
    for node_id in reversed(order):
        descendants[node_id] = {node_id}.union(*(descendants[edge.target] for edge in forward[node_id]))
    for node_id, edges in outgoing.items():
        for edge in edges:
            if edge.max_traversals is None:
                continue
            # A declared bound, not a topological index, identifies a back edge.
            # Test the region between its endpoints along any connecting DAG path.
            path_nodes = {key for key in descendants[edge.target] if node_id in descendants[key]}
            path_nodes |= {key for key in descendants[node_id] if edge.target in descendants[key]}
            if plan[edge.target].scope != plan[node_id].scope or plan[edge.target].barrier or any(
                plan[key].scope != plan[node_id].scope for key in path_nodes
            ):
                errors.append(f"{edge.id}: back edge must loop within one branch or sequential part")
    return plan, joins


def _compile(work: _Record, graph: _Record, nodes: Sequence[_Record], edges: Sequence[_Record],
             assignments: Sequence[_Record], limits: Mapping[str, int]) -> tuple[list[str], _Plan | None]:
    errors: list[str] = []
    keys = ("max_graph_nodes", "max_graph_edges", "max_graph_steps", "max_graph_attempts", "max_graph_parallel_branches")
    if any(type(limits.get(key)) is not int or limits[key] < 1 for key in keys):
        return ["limits must provide positive integers for " + ", ".join(keys)], None
    profile = work.get("execution_profile")
    parallel = profile == "bounded_parallel_graph"
    target = work.get("target_kind")
    mode = work.get("delegation_mode")
    if profile not in ("bounded_parallel_graph", "sequential_graph"):
        errors.append("invalid execution_profile")
    if target == "officer":
        if profile != "sequential_graph" or mode != "officer_direct" or not work.get("officer_executor_id") or any(
            key in work for key in ("team_id", "manager_executor_id")
        ):
            errors.append("officer requires sequential_graph, officer_direct and an exact Officer target")
    elif target != "team" or mode not in ("manager_bounded", "explicit_assignments") or not (
        work.get("team_id") and work.get("manager_executor_id")
    ) or "officer_executor_id" in work:
        errors.append("team requires a bound Manager and team delegation_mode")
    cap = limits["max_graph_parallel_branches"] if parallel else 1
    if "max_parallel_branches" in work:
        if not parallel or not _integer(work["max_parallel_branches"], cap):
            errors.append("max_parallel_branches must be within the parallel branch limit on a bounded_parallel_graph")
        else:
            cap = work["max_parallel_branches"]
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
            if any(item.get(pin) != graph.get(pin) for pin in ("graph_id", "graph_revision")):
                errors.append(f"{record_id}: {key} graph identity or revision does not match GraphSpec")
        listed = graph.get(key + "s", ())
        if len(listed) != len(index) or set(listed) != set(index) or key + "s" not in graph:
            errors.append(f"GraphSpec {key}s must match the record inventory exactly")
        inventories.append(index)
    node_map, edge_map = inventories
    start_id = graph.get("start_node_id")
    if {key for key, node in node_map.items() if node.get("node_kind") == "start"} != {start_id}:
        errors.append("start_node_id must name the unique start node")
    for node_id, node in node_map.items():
        kind = node.get("node_kind")
        if kind not in _KINDS:
            errors.append(f"{node_id}: invalid node_kind")
        if (node.get("join_policy") != "all" if kind == "join" else "join_policy" in node):
            errors.append(f"{node_id}: join_policy=all is required exactly on join nodes")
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
        if target == start_id or node_map[source].get("node_kind") == "terminal":
            errors.append(f"{edge_id}: no edges into start or out of terminal")
        if condition not in (*_FORK, "failure", "approved", "rejected"):
            errors.append(f"{edge_id}: invalid condition")
        if "max_traversals" in edge and not _integer(bound, 256):
            errors.append(f"{edge_id}: back edge max_traversals must be between 1 and 256")
        outgoing[source].append(_Edge(edge_id, source, target, condition, bound))
    if errors:
        return errors, None
    if graph.get("graph_digest") != graph_digest(graph, nodes, edges):
        errors.append("GraphSpec graph_digest does not match its graph payload")
    _assignments(work, graph, node_map, assignments, errors)
    plan, joins = _topology(node_map, outgoing, start_id, parallel, errors)
    if errors:
        return errors, None
    return [], _Plan(MappingProxyType(plan), MappingProxyType(joins), graph["max_steps"], cap,
                     tuple(sorted((item["node_id"], item["assignment_generation"]) for item in assignments)),
                     frozenset(pin["node_id"] for pin in work.get("explicit_assignments", ())),
                     work.get("target_kind") == "officer")


def validate_graph(work_spec: _Record, graph_spec: _Record, nodes: Sequence[_Record],
                   edges: Sequence[_Record], assignments: Sequence[_Record], limits: Mapping[str, int]) -> list[str]:
    """Check graph semantics over Core-shaped records, not the full Core schemas.

    A Manager may select within bounds; an Officer uses the exact bound executor.
    Both accept Operation-fixed selection and honor explicit user pins. Explicit
    delegation allows user-pinned selection, not discretionary initial selection.
    Any unpinned assignment may record a limit reroute. The caller verifies the
    prior assignment, role/capability continuity, not-started status, evidence
    bytes and admission. Only pass the *current* inventory, not generations of history.

    Parallel regions must be well nested with one closing all-join per split;
    partial all-joins are allowed, but crossing or overlapping regions are not.
    A bounded edge cannot bypass a concurrent join or compete with another edge
    for the same outcome.
    """
    errors, _ = _compile(work_spec, graph_spec, nodes, edges, assignments, limits)
    return errors


@dataclass(frozen=True)
class Progress:
    """One immutable scheduling snapshot. Only ready_node_ids are new reservations.

    Active includes the new reservations: the adapter must account for each one
    before advancing it, including those never dispatched. Report only settled
    outcomes; unresolved effects stay active. The adapter owns effect identities,
    stale-event fencing, checkpoints and the PAUSE/CUTOVER/CANCEL barriers.
    """

    _plan: _Plan = field(repr=False)
    status: _Status = "running"
    ready_node_ids: tuple[str, ...] = ()
    active_node_ids: tuple[str, ...] = ()
    queued_node_ids: tuple[str, ...] = ()
    reconcile_node_ids: tuple[str, ...] = ()
    completed_node_ids: frozenset[str] = frozenset()
    steps: int = 0
    attempts: tuple[tuple[str, int], ...] = ()
    traversals: tuple[tuple[str, int], ...] = ()
    terminal_node_id: str | None = None
    failure_reason: str | None = None
    _arrivals: tuple[tuple[str, frozenset[str]], ...] = field(default=(), repr=False)
    _drains: tuple[str, ...] = field(default=(), repr=False)

    @property
    def assignment_generations(self) -> tuple[tuple[str, int], ...]:
        """The current generation of each task's assignment."""
        return self._plan.generations

    def with_assignment_generation(self, node_id: str, generation: int) -> Progress:
        """Record an Operation-admitted reroute without releasing new reservations.

        The Operation verifies the replacement assignment, evidence, executor and
        Profile pins first. Team tasks may be rerouted only before first dispatch;
        Officer invocations may be rerouted between attempts, never while active.
        Reservations count as in flight until the adapter settles them.
        """
        generations = dict(self.assignment_generations)
        if node_id not in generations or not _integer(generation, 2147483647) or generation <= generations[node_id]:
            raise ValueError(f"{node_id}: reroute requires a newer task assignment generation")
        if self.status != "running" or node_id in self.active_node_ids or node_id in self._plan.explicitly_pinned or (
            not self._plan.officer and node_id in dict(self.attempts)
        ):
            raise ValueError(f"{node_id}: assignment is not eligible for a reroute")
        generations[node_id] = generation
        plan = replace(self._plan, generations=tuple(sorted(generations.items())))
        return replace(self, _plan=plan, ready_node_ids=())


class _Turn:
    """Scratch state for one pure transition; never shared between snapshots."""

    def __init__(self, progress: Progress):
        self.previous = progress
        self.plan = progress._plan
        self.active = list(progress.active_node_ids)
        self.ready: list[str] = []
        self.queue = deque(progress.queued_node_ids)
        self.arrivals = dict(progress._arrivals)
        self.drains = list(progress._drains)
        self.completed = set(progress.completed_node_ids)
        self.attempts = Counter(dict(progress.attempts))
        self.traversals = Counter(dict(progress.traversals))
        self.steps = progress.steps
        self.terminal = progress.terminal_node_id
        self.failure = progress.failure_reason

    def _inside(self, node_id: str, split_id: str) -> bool:
        return any(split == split_id for split, _ in self.plan.nodes[node_id].scope)

    def _discard_ready(self, split: str | None = None) -> None:
        # A reservation made in this turn has not been handed to the caller.
        for node_id in tuple(self.ready):
            if split is None or self._inside(node_id, split):
                self.ready.remove(node_id)
                self.attempts[node_id] -= 1
                self.steps -= 1

    def _fail(self, reason: str) -> None:
        self._discard_ready()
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
        self._discard_ready(split)
        self.queue = deque(key for key in self.queue if not self._inside(key, split))
        self.arrivals = {key: value for key, value in self.arrivals.items() if key != join and not self._inside(key, split)}
        self.drains = [key for key in self.drains if not self._inside(key, split)]
        self.drains.append(split)

    def _take(self, edge: _Edge) -> bool:
        if edge.max_traversals is not None:
            if self.traversals[edge.id] >= edge.max_traversals:
                return False
            self.traversals[edge.id] += 1
        if self.plan.nodes[edge.target].barrier:
            self.arrivals[edge.target] = self.arrivals.get(edge.target, frozenset()) | {edge.id}
        else:
            self.queue.append(edge.target)
        return True

    def _release_joins(self) -> None:
        # An unresolved incoming edge is dead once no live token can reach its
        # source without passing the barrier itself. Include bounded loops that
        # still have traversals left and other, upstream waiting barriers.
        for join, arrived in tuple(self.arrivals.items()):
            want = {edge.source for edge in self.plan.nodes[join].barrier if edge.id not in arrived}
            todo = [*self.active, *self.ready, *self.queue, *self.arrivals]
            seen = {join}
            while want and todo:
                node_id = todo.pop()
                if node_id in seen:
                    continue
                if node_id in want:
                    break
                seen.add(node_id)
                todo.extend(edge.target for edge in self.plan.nodes[node_id].outgoing
                            if edge.max_traversals is None or self.traversals[edge.id] < edge.max_traversals)
            else:
                del self.arrivals[join]
                self.queue.append(join)

    def _route_failure(self, node_id: str, reason: str, retry: bool = False) -> None:
        node = self.plan.nodes[node_id]
        handlers = _matching(node.outgoing, "failure")
        if handlers:
            for edge in handlers:
                if not self._take(edge):
                    self._branch_failure(node_id, f"{edge.id} exceeded max_traversals")
                    break
        elif retry and self.attempts[node_id] < node.max_attempts:
            self.queue.append(node_id)
        else:
            self._branch_failure(node_id, reason)

    def resolve(self, node_id: str, outcome: _Outcome) -> None:
        self.active.remove(node_id)
        if self.failure is not None or any(self._inside(node_id, split) for split in self.drains):
            if outcome != "failure":
                self.completed.add(node_id)
            return  # Reconciled sibling; never follow its outgoing edges.
        if outcome == "failure":
            self._route_failure(node_id, "node failed after max_attempts", retry=True)
            return
        node = self.plan.nodes[node_id]
        for edge in _matching(node.outgoing, outcome):
            if not self._take(edge):
                self._route_failure(node_id, f"{edge.id} exceeded max_traversals")
                break
        else:
            self.completed.add(node_id)
            if node.kind == "terminal":
                self.terminal = node_id

    def finish(self) -> Progress:
        while self.failure is None:
            if self.drains:
                split = next((key for key in self.drains if not any(self._inside(node, key) for node in self.active)), None)
                if split is None:
                    break
                join = self.plan.joins[split]
                if self.steps >= self.plan.max_steps:
                    self._fail(f"{join}: exceeded max_steps")
                    break
                self.drains.remove(split)
                self.steps += 1  # A failed barrier consumes a step but invokes no handler.
                self._route_failure(join, "branch failed")
                continue
            self._release_joins()
            if not self.queue or len(self.active) + len(self.ready) == self.plan.cap:
                break
            if self.steps >= self.plan.max_steps:
                if not self.ready:
                    self._fail(f"{self.queue[0]}: exceeded max_steps")
                break
            node_id = self.queue.popleft()
            if self.attempts[node_id] == self.plan.nodes[node_id].max_attempts:
                self._route_failure(node_id, "exceeded max_attempts")
                continue
            self.ready.append(node_id)
            self.steps += 1
            self.attempts[node_id] += 1
        if self.failure is None and not (self.active or self.ready or self.queue) and self.arrivals:
            self._fail("join dependencies stalled")
        reconcile = tuple(key for key in self.active if self.failure is not None or any(
            self._inside(key, split) for split in self.drains
        ))
        status: _Status = "running"
        if self.failure is not None:
            status = "draining" if self.active else "failed"
        elif not (self.active or self.ready or self.queue):
            status = "completed"
        return replace(self.previous, status=status, ready_node_ids=tuple(self.ready),
                       active_node_ids=tuple(self.active + self.ready),
                       queued_node_ids=tuple(self.queue), reconcile_node_ids=reconcile,
                       completed_node_ids=frozenset(self.completed), steps=self.steps,
                       attempts=tuple(sorted((key, value) for key, value in self.attempts.items() if value)),
                       traversals=tuple(sorted(self.traversals.items())), terminal_node_id=self.terminal,
                       failure_reason=self.failure, _arrivals=tuple(sorted(self.arrivals.items())), _drains=tuple(self.drains))


def start(work_spec: _Record, graph_spec: _Record, nodes: Sequence[_Record], edges: Sequence[_Record],
          assignments: Sequence[_Record], limits: Mapping[str, int]) -> Progress:
    """Validate the immutable graph and reserve its start node, or raise ValueError."""
    errors, plan = _compile(work_spec, graph_spec, nodes, edges, assignments, limits)
    if plan is None:
        raise ValueError("invalid graph: " + "; ".join(errors))
    return _Turn(Progress(plan, queued_node_ids=(graph_spec["start_node_id"],))).finish()


def advance(progress: Progress, node_id: str, outcome: _Outcome, *, assignment_generation: int | None = None) -> Progress:
    """Settle one active reservation and return the next snapshot and ready IDs.

    Always matches every outcome, including failure; a matching failure route
    takes precedence over retry. Attempts are cumulative per node across loops;
    step and traversal budgets are cumulative across the GraphRun. Ready order
    is FIFO by arrival, with fan-out ties ordered by edge ID. A failed region
    drains before its closing join handles failure or the run fails.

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
