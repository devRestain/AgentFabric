"""ProductForge's bounded Manager build method v1: compile and interpret BUILD graphs."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict
from itertools import combinations
from pathlib import Path, PurePosixPath
import re

from operationkit import core, models, work
from operationkit.canonical import canonical, sha256

from productforge import admission, config, registry, schemas, work_records as records
from productforge.acceptance import select_requirements
from productforge.models import ComposeGraphInput
from productforge.work_method import DirectorStop, Disposition, Evaluation, NodeHandler, TechnicalStop, effect_id

_START = "pf.start"
_JOIN = "pf.join"
_AGGREGATE = "pf.slice-check"
_MAX_REWORK = 2
_INTEGRATE_ROLE = "build_integrate"
_SELECTABLE = ("implement", "review")
_VERSION = "1.0.0"

# The handler adapter can render these versioned task directives with the
# compiled task and separately supply its admitted REQ/AC and runtime context.
CAPABILITIES = {
    handler: registry.Capability(_VERSION, template, schemas.NODE_SCHEMAS[schema])
    for handler, template, schema in (
        ("implement", "Implement {goal} within {scope} for {criterion_ids}. Verify with {check}.", "worker"),
        ("review", "Review the exact diff of {reviews} against {goal}, {scope}, {criterion_ids} and {check}.", "build_review"),
        ("integrate", "Resolve only the conflicts in the merge already started by the integration handler.", "integrate"),
    )
}


class BuildMethodError(ValueError):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("\n".join(errors))


def max_tasks(spec: dict) -> int:
    return admission.constraints(spec.get("constraints")).get("max_tasks", admission.MAX_BUILD_TASKS)


def _candidates(definition: dict, handler: str) -> dict[str, dict]:
    return {row["executor_id"]: row for row in definition["candidate_executors"]
            if row["capability_id"] == f"productforge.{handler}"}


def _integrator(definition: dict) -> str:
    fixed = [key for key, row in _candidates(definition, "integrate").items() if row["role_id"] == _INTEGRATE_ROLE]
    if len(fixed) != 1:
        raise ValueError(f"build v1 requires exactly one {_INTEGRATE_ROLE} executor")
    return fixed[0]


def rules_text(spec: dict, definition: dict, *, slice_build: bool = False) -> str:
    """Render the same build v1 limits and topology checked by validate_build_graph."""
    slice_rule = ("- Slice scopes must name exact admitted target paths, not directories. We insert the reserved "
                  f"`{_AGGREGATE}` mechanical check between integrate and your check.\n" if slice_build else "")
    return f"""## Build method v1
- Use 1–{max_tasks(spec)} implement nodes, each with one independent review node whose `reviews` names that implement node.
- Connect each implement to its own review with `success`. Set `max_attempts: 1` on each review. Rework requires a `failure` edge from that review back to its implement with `max_traversals` from 1 to {_MAX_REWORK}. No other bounded edges.
- Serialize prerequisites with a `success` edge from a review to a dependent implement. Each implement has at most one prerequisite review. A review with no dependent implements must reach integrate directly via `success`. We insert an all-join before integrate: all parallel branches must converge there and must stay disjoint until then (series-parallel). Integration requires every implementation to have passed review.
- Use one integrate node, executor `{_integrator(definition)}`, followed by one check node via `success`. Check is mechanical: use `executor_id: null`. Check has no outgoing edges.
- `start_node_id` names an implement with no forward prerequisites. With multiple independent entries, we add a shared start. The Team cap is {definition['max_parallel_branches']}; a cap of 1 requires a single chain. `{_START}` and `{_JOIN}` are reserved.
- Start each implement `node_id` with the feature it serves, then what it adds, in at most 24 characters (`mailbox-intake-api`). It names the worker's terminal.
- Give implements non-empty edit scopes relative to the target checkout (trailing `/` for directories). Keep overlapping scopes in dependency order. Use only segment criterion ids; the implement tasks must collectively cover all of them.
- Every implement `check` runs again on the integrated tree before the final check. Make it valid both in the task checkout and after all merges, including planned moves. Put assertions specific to the final layout in the final check.
- When a scope includes pages under `Sites/`, name the API paths, page states and phone and desktop widths to verify in the goals. The final check also runs `make -C Sites check`.
{slice_rule}- Use a Team candidate for the node's handler. Pick from those whose usage is `allow` if any; otherwise leave limit handling to the interpreter. Never choose an evaluator.
- If the admitted work is blocked, return `summary` and `questions` with at least one blocking question, instead of a graph.
"""


def _scope_path(target: Path, raw: str, target_prefixes: tuple[str, ...]) -> Path | None:
    path = PurePosixPath(raw)
    if (not raw.strip() or path.is_absolute() or not path.parts or ".." in path.parts or ".git" in path.parts
            or "\\" in raw or re.match(r"^[A-Za-z]:", raw) or any(ord(char) < 32 or ord(char) == 127 for char in raw)):
        return None
    prefix = next((prefix for prefix in target_prefixes if path.is_relative_to(prefix)), None)
    if target_prefixes and prefix is None:
        return None
    boundary = target / prefix if prefix else target
    try:
        resolved = (target / path).resolve()
    except (OSError, RuntimeError):  # dangling or recursive local symlink
        return None
    if not resolved.is_relative_to(boundary) or ".git" in resolved.relative_to(boundary).parts:
        return None
    return resolved


def _reachable(start: str, forward: dict[str, list[str]]) -> set[str]:
    queued, seen = [start], set()
    while queued:
        node = queued.pop()
        if node not in seen:
            seen.add(node)
            queued.extend(forward.get(node, ()))
    return seen


def validate_build_graph(output: dict, *, spec: dict, criterion_ids: list[str], definition: dict,
                         guide: models.Guide, decisions: dict[str, str], target: Path,
                         target_prefixes: tuple[str, ...] = (), target_paths: frozenset[str] | None = None,
                         protect_authority: bool = False) -> list[str]:
    """Return deterministic, verbatim correction messages for schema-checked data."""
    errors = []
    nodes: dict[str, dict] = {}
    grouped = defaultdict(list)
    covered = set()
    scopes: dict[str, list[Path]] = {}
    target = target.resolve()
    criteria = set(criterion_ids)
    candidates = {handler: _candidates(definition, handler) for handler in _SELECTABLE}
    refs = definition["executor_refs"]
    integrator = _integrator(definition)
    available = {}
    for handler, pool in candidates.items():
        if pool:
            available[handler] = models.select(
                guide, candidates=[refs[key] for key in pool], traits=(),
                decisions={refs[key]: decisions.get(key, "unknown") for key in pool},
            ).action == "use"

    for node in output["nodes"]:
        nid, handler, executor, task = (node[key] for key in ("node_id", "handler", "executor_id", "task"))
        if nid in nodes:
            errors.append(f"{nid}: duplicate node_id")
            continue
        if nid in (_START, _JOIN) or ((protect_authority or target_paths is not None) and nid == _AGGREGATE):
            errors.append(f"{nid}: reserved node_id")
        nodes[nid] = node
        grouped[handler].append(nid)
        if handler == "review" and node["max_attempts"] != 1:
            errors.append(f"{nid}: review requires max_attempts == 1; rework uses the bounded failure edge")
        if handler != "review" and "reviews" in node:
            errors.append(f"{nid}: only a review node may declare reviews")
        if handler in _SELECTABLE:
            if executor not in candidates[handler]:
                errors.append(f"{nid}: executor_id {executor!r} is not a Team candidate for {handler}")
            elif decisions.get(executor) != "allow" and available[handler]:
                errors.append(f"{nid}: executor_id {executor!r} is not allowed by usage while an allow candidate exists for {handler}")
        elif handler == "integrate" and executor != integrator:
            errors.append(f"{nid}: integrate must use executor_id {integrator!r}")
        elif handler == "check" and executor is not None:
            errors.append(f"{nid}: check must use executor_id null")
        if not task["goal"].strip() or not task["check"].strip() or "\x00" in task["check"]:
            errors.append(f"{nid}: task requires a non-blank goal and check")
        paths = []
        for raw in task["scope"]:
            path = _scope_path(target, raw, target_prefixes)
            if path is None:
                errors.append(f"{nid}: scope {raw!r} must be a relative path inside the target")
            elif target_paths is not None and (raw not in target_paths or path != target / raw):
                errors.append(f"{nid}: scope {raw!r} must name an exact admitted slice path without symlinks")
            else:
                paths.append(path)
        outside = set(task["criterion_ids"]) - criteria
        if outside:
            errors.append(f"{nid}: criterion_ids outside segment: {', '.join(sorted(outside))}")
        if handler == "implement":
            if not task["scope"] or not task["criterion_ids"]:
                errors.append(f"{nid}: implement requires a scope and at least one criterion_id")
            scopes[nid] = paths
            covered.update(task["criterion_ids"])

    impls, reviews, integrates, checks = (grouped[key] for key in ("implement", "review", "integrate", "check"))
    cap = max_tasks(spec)
    if not 1 <= len(impls) <= cap:
        errors.append(f"build v1 requires 1 to {cap} implement nodes (found {len(impls)})")
    if len(integrates) != 1:
        errors.append(f"build v1 requires exactly one integrate node (found {len(integrates)})")
    if len(checks) != 1:
        errors.append(f"build v1 requires exactly one check node (found {len(checks)})")
    if missing := criteria - covered:
        errors.append("segment criteria without implement coverage: " + ", ".join(sorted(missing)))

    reviewed = Counter()
    for rid in reviews:
        iid = nodes[rid].get("reviews")
        if iid not in impls:
            errors.append(f"{rid}: reviews must name an implement node")
        else:
            reviewed[iid] += 1
    for iid in impls:
        if reviewed[iid] != 1:
            errors.append(f"{iid}: requires exactly one review (found {reviewed[iid]})")

    forward, incoming = defaultdict(list), Counter()
    pairs = set()
    for edge in output["edges"]:
        src, dst, condition = (edge[key] for key in ("source", "target", "condition"))
        label = f"{src} -> {dst}"
        if (src, dst) in pairs:
            errors.append(f"{label}: duplicate edge")
            continue
        pairs.add((src, dst))
        if src not in nodes or dst not in nodes:
            errors.append(f"{label}: edge endpoints must name defined nodes")
            continue
        if "max_traversals" in edge:
            if not (src in reviews and dst in impls and nodes[src].get("reviews") == dst
                    and condition == "failure" and 1 <= edge["max_traversals"] <= _MAX_REWORK):
                errors.append(f"{label}: only a review-to-own-implement failure edge may be bounded (1–{_MAX_REWORK})")
            continue
        if condition != "success" or not (
            (src in impls and dst in reviews and nodes[dst].get("reviews") == src)
            or (src in reviews and (dst in impls or dst in integrates))
            or (src in integrates and dst in checks)
        ):
            errors.append(f"{label}: invalid forward edge for build v1; expected a success edge between method stages")
            continue
        forward[src].append(dst)
        incoming[dst] += 1
    for iid in impls:
        if incoming[iid] > 1:
            errors.append(f"{iid}: each implement has at most one prerequisite review (series-parallel)")
    for rid in reviews:
        iid = nodes[rid].get("reviews")
        if iid in impls and rid not in forward[iid]:
            errors.append(f"{iid} -> {rid}: missing implement-to-review success edge")
        if len(integrates) == 1 and integrates[0] not in _reachable(rid, forward):
            errors.append(f"{rid}: review must lead to integrate on success")
    if len(integrates) == len(checks) == 1 and checks[0] not in forward[integrates[0]]:
        errors.append(f"{integrates[0]} -> {checks[0]}: missing integrate-to-check success edge")
    roots = [iid for iid in impls if not incoming[iid]]
    if output["start_node_id"] not in roots:
        errors.append("start_node_id must name an implement node with no forward prerequisites")
    if definition["max_parallel_branches"] == 1 and len(roots) > 1:
        errors.append("build v1 with max_parallel_branches=1 requires a single entry implement node")
    for lhs, rhs in combinations(impls, 2):
        if rhs not in _reachable(lhs, forward) and lhs not in _reachable(rhs, forward) and any(
            a.is_relative_to(b) or b.is_relative_to(a) for a in scopes[lhs] for b in scopes[rhs]
        ):
            errors.append(f"{lhs}, {rhs}: overlapping implement scopes require a forward dependency")
    return errors


def compile_graph(output: dict, *, spec: dict, criterion_ids: list[str], work_run_id: str, segment_index: int,
                  definition: dict, guide: models.Guide, decisions: dict[str, str], target: Path,
                  contract: core.AdoptedCore, selection_evidence_reference: dict | None = None,
                  target_prefixes: tuple[str, ...] = (), target_paths: frozenset[str] | None = None,
                  protect_authority: bool = False) -> dict:
    """Compile schema-checked Manager data, with no writes before both validations pass."""
    errors = validate_build_graph(output, spec=spec, criterion_ids=criterion_ids, definition=definition,
                                  guide=guide, decisions=decisions, target=target, target_prefixes=target_prefixes,
                                  target_paths=target_paths, protect_authority=protect_authority)
    aggregate = protect_authority or target_paths is not None
    if errors:
        raise BuildMethodError(errors)
    pins = records.live_pins(contract)
    graph_id = core.core_id(f"{work_run_id}.s{segment_index}.graph", "pf-graph")
    graph_key = {"graph_id": graph_id, "graph_revision": 1}
    tasks, nodes, assignments = {}, [], []
    by_id = {node["node_id"]: node for node in output["nodes"]}
    integrator = next(nid for nid, node in by_id.items() if node["handler"] == "integrate")
    for nid, node in sorted(by_id.items()):
        handler = node["handler"]
        task = dict(node["task"])
        if "reviews" in node:
            task["reviews"] = node["reviews"]
        data = canonical(task)
        ref = records.artifact_reference(core.core_id(f"{graph_id}.{nid}.task", "pf-task"), "r1", data)
        tasks[ref["content_digest"]] = task
        # Mechanical check has no Profile/assignment. The all-join itself
        # also has none; the distinct integration task runs after the join.
        nodes.append(records.graph_node(**graph_key, node_id=nid, node_kind="decision" if handler == "check" else "task",
                                        handler_id=f"productforge.{handler}", handler_version=_VERSION,
                                        max_attempts=node["max_attempts"], task_reference=ref,
                                        criterion_ids=task["criterion_ids"]))
        if handler != "check":
            selection = "bounded_manager" if handler in _SELECTABLE else "operation_fixed"
            assignments.append(records.graph_assignment(
                pins, spec, _candidates(definition, handler)[node["executor_id"]], **graph_key,
                node_id=nid, work_run_id=work_run_id, selection_authority=selection,
                selection_evidence_reference=selection_evidence_reference if selection == "bounded_manager" else None,
            ))

    forward = [edge for edge in output["edges"] if "max_traversals" not in edge]
    roots = {nid for nid, node in by_id.items() if node["handler"] == "implement"} - {edge["target"] for edge in forward}
    dependent_reviews = {e["source"] for e in forward if by_id[e["target"]]["handler"] == "implement"}
    start = output["start_node_id"]
    arcs = []
    for edge in output["edges"]:
        src, dst = edge["source"], edge["target"]
        if dst == integrator and src in dependent_reviews:
            # Already a prerequisite of the barrier through a dependent implement.
            continue
        if src == integrator and aggregate:
            src = _AGGREGATE
        arcs.append((src, _JOIN if dst == integrator else dst, edge["condition"], edge.get("max_traversals")))
    nodes.append(records.graph_node(**graph_key, node_id=_JOIN, node_kind="join", join_policy="all"))
    arcs.append((_JOIN, integrator, "success", None))
    if aggregate:
        nodes.append(records.graph_node(**graph_key, node_id=_AGGREGATE, node_kind="decision",
                                        handler_id="productforge.slice_check", handler_version=_VERSION, max_attempts=1))
        arcs.append((integrator, _AGGREGATE, "success", None))
    if len(roots) > 1:
        nodes.append(records.graph_node(**graph_key, node_id=_START, node_kind="start"))
        arcs.extend((_START, nid, "success", None) for nid in sorted(roots))
        start = _START
    edges = [records.graph_edge(**graph_key, edge_id=f"e{i:03d}", source_node_id=src, target_node_id=dst,
                                condition=cond, max_traversals=bound)
             for i, (src, dst, cond, bound) in enumerate(sorted(arcs), start=1)]
    limits = contract.limits
    budget = sum(node["max_attempts"] for node in nodes) + sum(
        bound * (by_id[src]["max_attempts"] + by_id[dst]["max_attempts"]) for src, dst, _, bound in arcs if bound is not None
    )
    graph = records.graph_spec(pins, **graph_key, start_node_id=start, max_steps=min(budget, limits["max_graph_steps"]),
                               nodes=nodes, edges=edges)
    for kind, rows in (("GraphSpec", [graph]), ("GraphNode", nodes), ("GraphEdge", edges), ("GraphAssignment", assignments)):
        for row in rows:
            records.validate_record(kind, row, contract)
    errors, _ = work.validate_graph_v3(spec, definition, graph, nodes, edges, assignments, limits)
    if errors:
        raise BuildMethodError(errors)
    return {"graph_spec": graph, "nodes": nodes, "edges": edges, "assignments": assignments, "tasks": tasks}


def segment_dir(work_id: str, revision: int, segment: int, root: Path | None = None) -> Path:
    if type(segment) is not int or not 1 <= segment <= 2147483647:
        raise ValueError("segment must be a positive Core segment index")
    return config.work_revision_dir(work_id, revision, root) / f"s{segment}"


def write_tasks(compiled: dict, directory: Path) -> None:
    """Publish compiled task artifacts under the segment's digest-addressed tasks directory."""
    for digest, task in sorted(compiled["tasks"].items()):
        data = canonical(task)
        name = sha256(data)
        if digest != core.prefixed(name):
            raise ValueError("compiled task digest does not match task data")
        records.publish_json(directory / "tasks" / f"{name}.json", data)


_STAGE = {"implement": ("worker", 1), "review": ("task_review", 2), "integrate": ("integrate", 3),
          "check": ("checks", 4), "slice_check": ("checks", 4)}


def _build_state(segment):
    if not segment.data:
        segment.data.update(
            implement_nodes=[row for row in segment.nodes.values() if row.get("handler_id") == "productforge.implement"],
            reviewed={edge["target_node_id"]: edge["source_node_id"] for edge in segment.edges
                      if segment.nodes[edge["target_node_id"]].get("handler_id") == "productforge.review"
                      and edge["condition"] == "success"},
            implementations={}, reviews={}, approved={},
        )
    return segment.data


def _dependencies(segment, node_id: str, approved: dict) -> dict[str, str]:
    ancestors: set[str] = set()
    todo = [node_id]
    while todo:
        target = todo.pop()
        for edge in segment.edges:
            src = edge["source_node_id"]
            if edge["target_node_id"] == target and "max_traversals" not in edge and src not in ancestors:
                ancestors.add(src)
                todo.append(src)
    return {row["implementation"]["branch"]: row["implementation"]["branch_head"]
            for nid, row in approved.items() if nid in ancestors}


def _inputs(segment, nid: str, assignment: dict | None, eid: str) -> dict:
    state, run, node = _build_state(segment), segment.run, segment.nodes[nid]
    handler = node["handler_id"].removeprefix("productforge.")
    inputs = dict(work_id=run.params.work_id, work_spec_revision=run.params.work_spec_revision, segment=run.segment,
                  project=run.admitted["project"], target=run.admitted["target"], context=run.admitted["context"],
                  node=node, assignment=assignment, effect_id=eid, base_commit=segment.base, integration_head=run.head)
    if assignment:
        inputs["executor_ref"] = run.definition["executor_refs"][assignment["executor_id"]]
    if handler == "implement":
        inputs.update(dependencies=_dependencies(segment, nid, state["approved"]), rework=state["implementations"].get(nid),
                      rework_findings=state["reviews"].get(nid, {}).get("findings", []))
    elif handler == "review":
        iid = state["reviewed"][nid]
        inputs.update(reviewed_node=segment.nodes[iid], implementation=state["implementations"][iid])
    elif handler == "integrate":
        if len(state["approved"]) != len(state["implement_nodes"]):
            raise TechnicalStop("Integration barrier has unreviewed implementations")
        # A known partial merge may be followed by a graph retry using the new exact head.
        inputs.update(approved=list(state["approved"].values()), base_commit=run.head, lock_owner=run.lock_owner)
    elif handler == "check":
        inputs["implement_nodes"] = state["implement_nodes"]
    return inputs


def _success(handler: str, result: dict) -> bool:
    if result.get("needs_spec") or result.get("failed"):
        return False
    if handler == "implement":
        return not (result["scope_violations"] or result["commit_violations"])
    if handler == "review":
        return result["verdict"] == "pass"
    if handler == "integrate":
        return result["integrate_ok"]
    return result["checks_passed"]


async def _settled(segment, nid: str, eid: str, result: dict, success: bool) -> None:
    state, run = _build_state(segment), segment.run
    handler = segment.nodes[nid]["handler_id"].removeprefix("productforge.")
    if handler == "implement" and success:
        state["implementations"][nid] = result
    elif handler == "review":
        iid = state["reviewed"][nid]
        state["reviews"][iid] = result
        if success:
            state["approved"][iid] = {"implementation": state["implementations"][iid], "review": result}
    elif handler == "integrate":
        run.head = result.get("integration_head", "")
    elif handler == "slice_check":
        run.checks = result["checks"]
        if not success:
            # Do not run Manager shell checks or evaluation Verify on a rejected candidate.
            segment.halt(DirectorStop(result["summary"]))
    elif handler == "check":
        run.checks = [*run.checks, *result.get("checks", [])] if "slice" in run.admitted["context"] else result.get("checks", [])
    findings = result.get("findings", [])
    if findings:
        run.findings.extend(findings)
    needs_spec = result.get("needs_spec", False)
    if needs_spec:
        run.questions.extend(result["questions"])
        segment.halt(DirectorStop(result["summary"]))
    elif handler == "integrate" and result.get("cleanup_blocked"):
        segment.halt(TechnicalStop("Integration cleanup blocked; the branch lock is retained"))
    node, step = _STAGE[handler]
    await run.notice(node, key=f"{node}:{eid}", step=step, steps=5, task=nid,
                     status="needs_spec" if needs_spec else "pass" if success else "fail",
                     summary=result.get("summary", ""), tasks_done=len(state["implementations"]),
                     tasks_total=len(state["implement_nodes"]), findings=len(findings),
                     checks_passed=sum(row["exit_code"] == 0 for row in run.checks),
                     checks_total=len(run.checks), conflicts=result.get("integrate_conflicts", 0))


def _uncertain_integration(segment) -> None:
    segment.run.head = ""  # earlier merges in this invocation may have completed


def _handler(name: str) -> NodeHandler:
    return NodeHandler("execute_work_node", _inputs, lambda row: _success(name, row), _settled,
                       _uncertain_integration if name == "integrate" else None)


class BuildMethod:
    handlers = {f"productforge.{name}": _handler(name) for name in _STAGE}

    async def instantiate(self, run) -> dict:
        if "slice" in run.admitted["context"] and run.initial_head != run.admitted["target_base"]:
            raise DirectorStop("Slice BUILD must start at its exact admitted base after taking the lock")
        run.require_profile_budget()
        executor, gate = run.definition["manager_executor_id"], run.usage_gate()
        usage = await run.gate_fixed(executor, gate, all_candidates=True)
        inputs = asdict(ComposeGraphInput(run.params.work_id, run.params.work_spec_revision, run.run_id, run.segment,
                                         usage, run.remaining, run.findings, run.usage_index, run.head))
        eid = effect_id(f"{run.run_id}.s{run.segment}.compose")
        effect = await run.start_effect("compose_graph", inputs, eid, profile=True)
        result, _, _ = await run.resume_limited(effect, "compose_graph", inputs, eid, gate, executor,
                                                lambda row: row["outcome"] == "composed", refresh_candidates=True)
        if result is None or result.get("failed"):
            raise TechnicalStop("Manager composition did not settle")
        if result["outcome"] != "composed":
            run.questions.extend(result.get("questions", []))
            raise DirectorStop(result["summary"])
        if result["resolved_definition"] != run.definition:
            raise DirectorStop("승인된 팀 정의와 일치하지 않는 그래프를 반환합니다.")
        return result

    async def evaluate(self, run, segment, checkpoint: dict) -> Evaluation:
        if "slice" in run.admitted["context"]:
            gate_result = segment.results.get(_AGGREGATE, {})
            proof = gate_result.get("slice_evidence") or {}
            if not gate_result.get("checks_passed") or proof.get("integration_head") != run.head:
                raise DirectorStop("Slice BUILD did not pass the aggregate check on the exact integration head")
        run.require_profile_budget()
        executor, gate = run.definition["evaluator_executor_id"], run.usage_gate()
        await run.gate_fixed(executor, gate)
        admitted = run.spec["acceptance_criteria"]
        ids = [row["criterion_id"] for row in admitted]
        context = run.admitted["context"]
        criteria = [context["criteria"][cid] for cid in ids]
        graph_id = segment.graph_id
        eid = effect_id(f"{graph_id}.eval")
        sections, files = select_requirements(context["requirements"], [row["req"] for row in criteria])
        params = dict(effect_id=eid, project=run.admitted["project"], target=run.admitted["target"],
                      work_id=run.params.work_id, work_spec_revision=run.params.work_spec_revision,
                      integration_head=run.head, initial_head=run.initial_head,
                      checkpoint_digest=checkpoint["checkpoint_digest"], graph_state=checkpoint["state"],
                      graph_evidence=segment.evidence, criteria=criteria, admitted_criteria=admitted,
                      previously_satisfied=[], segment=run.segment, evaluator_role=run.definition["evaluator_role"],
                      evaluator_role_digest=run.definition["evaluator_role_digest"],
                      executor_ref=run.definition["executor_refs"][executor],
                      requirement_sections=sections, reference_files=files,
                      spec_sha=context["pin"].removeprefix("Specs@"))
        effect = await run.start_effect("evaluate", params, eid, graph_id=graph_id, profile=True)
        outcome, _, ref = await run.resume_limited(effect, "evaluate", params, eid, gate, executor, lambda _: True,
                                                  graph_id=graph_id)
        if outcome is None or outcome.get("failed"):
            raise TechnicalStop("EvalOfficer did not settle")
        judgments = {row["ac"].lower(): row for row in outcome["judgments"]}
        if sorted(judgments) != sorted(ids) or len(judgments) != len(outcome["judgments"]):
            raise TechnicalStop("Evaluation did not judge exactly the admitted criteria")
        for row in criteria:
            ac = row["id"]
            if (row["command"] is not None and judgments[ac.lower()]["status"] == "met"
                    and ac not in outcome.get("passed_verifies", [])):
                raise TechnicalStop(f"{ac} cannot be met without a successful Verify command")
        terms = {"met": "satisfied", "unmet": "unmet", "not_run": "not_run"}
        return Evaluation(eid, executor, {cid: terms[row["status"]] for cid, row in judgments.items()},
                          [ref, *outcome["evidence_references"]], outcome["summary"], outcome,
                          director_stop=bool(run.questions or (outcome.get("needs_spec") and outcome.get("questions"))))

    async def post_step(self, run, segment, checkpoint: dict, evaluation: Evaluation, disposition: Disposition) -> None:
        outcome, outcomes = evaluation.domain, evaluation.outcomes
        run.findings.extend(outcome["findings"])
        run.questions.extend(outcome.get("questions", []) if outcome.get("needs_spec") else [])
        await run.notice("eval", step=5, steps=5, status="needs_spec" if run.questions else
                         ("pass" if all(value == "satisfied" for value in outcomes.values()) else "fail"),
                         summary=evaluation.summary, ac_met=sum(o == "satisfied" for o in outcomes.values()), ac_total=len(outcomes))
        if not run.questions and run.assessment["completion_state"] == "complete" and checkpoint["state"] != "completed":
            raise DirectorStop("인수 기준은 충족했지만 빌드 그래프의 실행 조건을 충족하지 못했습니다.")

    def continuation_gaps(self, evaluation: Evaluation) -> dict[str, str]:
        return {row["ac"].lower(): records.build_gap_summary(row["reason"])
                for row in evaluation.domain["judgments"] if row["status"] != "met"}
