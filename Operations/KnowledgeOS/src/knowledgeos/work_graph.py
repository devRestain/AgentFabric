"""Admission and immutable graph records for KnowledgeOS Work 3 (Owner side)."""

from copy import deepcopy
from itertools import pairwise

from operationkit import work as contract
from operationkit.canonical import canonical

from . import bindings
from . import core_records as records
from .core_records import OPERATION_ID, core_digest, core_id, core_name, semver

ENGINE = "agentfabric.operation.temporal_langgraph"
HANDLER_VERSION = "1.0.0"
STRUCTURAL = {"start", "terminal"}


def handler(role):
    return f"knowledgeos.produce.{core_name(role)}"


def admit(owner, work, team, capability, runtime_binding):
    spec = work["workspec"]
    role_declarations = owner.catalog.roles() if team else {}
    budget = team["budget"] if team else {"segments": 1, "producer_invocations": 1, "same_gap_repeats": 1}
    if any(type(value) is not int or value < 1 for value in budget.values()):
        raise ValueError("Work budgets must be positive integers")
    primary = team["manager"] if team else spec["target"]
    pool = team["pool"] if team else {primary: {"runtime": "static"}}
    evaluation = spec["evaluation"]
    evaluator = evaluation.get("role") or evaluation["officer"]
    names = set(pool) | {primary, evaluator}
    if (len(set(map(core_name, names))) != len(names) or core_name(evaluator) == core_name(primary)
            or core_name(evaluator) in STRUCTURAL or evaluator in pool
            or STRUCTURAL.intersection(map(core_name, pool))):
        raise ValueError("Work role and structural identities must be distinct from the evaluator")
    model_roles = ({name for name, entry in pool.items() if entry["runtime"] == "model"} | {primary}) if team else set()
    if evaluation.get("runtime") == "model":
        model_roles.add(evaluator)
    if model_roles and not model_roles <= role_declarations.keys():
        raise ValueError("Work model roles do not match the role declarations")
    snapshot = bindings.load(owner.catalog) if model_roles else None
    routes = {name: bindings.pin(snapshot, name) for name in sorted(model_roles)}
    brief_pin = getattr(owner.runner, "brief_pin", None)
    briefs = {name: brief_pin(name) for name in sorted(model_roles)} if brief_pin else {}
    version = semver(spec["capability_version"])
    cap_pin = {"capability_id": core_id(f"{OPERATION_ID}.{spec['capability'].lower()}", "capability"),
               "capability_version": version, "capability_digest": core_digest(capability)}
    role_pins = {}
    for name in sorted(names):
        role = core_name(name)
        entry = {"declaration": role_declarations[name] if name in model_roles else pool.get(name, evaluation),
                 "scope": pool.get(name), "brief_digest": briefs.get(name),
                 "release": runtime_binding["implementation_source_digest"]}
        pin = {**cap_pin, "role_id": role, "role_version": version, "role_digest": core_digest(entry)}
        keys = routes.get(name, {}).get("eligible")
        executors = [bindings.CORE_EXECUTORS[key] for key in keys] if keys else [f"knowledgeos.static.{role}.v1"]
        role_pins[name] = {"selected": executors[0], "profile": pin, "eligible": executors}
    target = "manager" if team else "officer"
    definition = {
        "target_kind": spec["target_kind"], "target_name": core_name(spec["target"]),
        f"{target}_role": core_name(primary), f"{target}_executor_id": role_pins[primary]["selected"],
        "evaluator_role": core_name(evaluator), "evaluator_executor_id": role_pins[evaluator]["selected"],
        "evaluator_independence": "role", "max_parallel_branches": 1,
        "candidate_executors": [{"executor_id": executor, **role_pins[name]["profile"]}
                                for name in sorted(pool) for executor in role_pins[name]["eligible"]],
    }
    core = records.adopted_core(owner.config.root)
    pins = core.pins("work")
    if pins["schema_version"].split(".")[0] != "3":
        raise ValueError("KnowledgeOS graph execution requires Core work 3")
    wid = core_id(work["work_id"], "work")
    inputs = records.artifact(work, f"{wid}.inputs", canonical(spec["inputs"]), policy=spec["policy"])
    draft = {
        "target_kind": definition["target_kind"], "target_name": definition["target_name"],
        "objective": f"{spec['capability']} {spec['command']} (mode {spec['mode']})",
        "acceptance_criteria": [{"criterion_id": core_id(c["id"], "criterion"), "description": c.get("text") or c["id"]}
                                for c in spec["criteria"]],
        "constraints": (f"origin={spec['origin']}; strictest input ai_policy={spec['policy']}; "
                        f"{len(spec['inputs'])} admitted input snapshot(s); Vault effects only by the Owner with exact preimage"),
    }
    if spec["inputs"]:
        draft["input_references"] = [inputs]
    if team:
        draft["continuation_policy"] = {"max_profile_invocations": budget["producer_invocations"],
                                        "max_repeated_gap_assessments": budget["same_gap_repeats"],
                                        "max_segments": budget["segments"]}
    resolution = {
        "definition": definition, "team": team, "budget": budget,
        "invocations": {"compose": budget["segments"] if team else 0,
                        "evaluate_model": budget["segments"] if evaluation.get("runtime") == "model" else 0,
                        "review": int(bool(team))},
        "domain_digest": core_digest(spec), "capability": capability, "input_manifest": inputs,
        "role_declarations": {name: role_declarations[name] for name in sorted(model_roles)},
        "bindings_digest": snapshot.digest if snapshot else None, "model_bindings": routes, "brief_digests": briefs,
        "profiles": role_pins, "handlers": {name: [handler(name), HANDLER_VERSION] for name in sorted(pool)},
        "runtime_binding_digest": core_digest(runtime_binding), "policy_revision": core_digest(spec["policy"]),
        "limits": {key: core.catalog["limits"][key] for key in ("max_graph_nodes", "max_graph_edges", "max_graph_steps",
                   "max_graph_attempts", "max_graph_parallel_branches")},
    }
    admitted = contract.admit_draft(draft, work_id=wid, work_spec_revision=1, owner_operation_id=OPERATION_ID,
                                    admission_receipt_id=core_id(work["request_id"], "request"), pins=pins)
    receipt = contract.admission_receipt(admitted, draft=draft, resolution=resolution, admitted_at=owner.clock.now(),
                                          actor=work["actor"])
    records.validate(core, "WorkSpec", admitted)
    records.validate(core, "ArtifactReference", inputs)
    owner.store.put_json_blob(spec["inputs"])
    admission = {"spec": admitted, "draft": draft, "receipt": receipt, "verification": contract.verify_admission(admitted, receipt)}
    verify({**work, "admission": admission}, core_digest(runtime_binding))
    return admission


def verify(work, binding_digest):
    admission = work["admission"]
    spec, receipt = admission["spec"], admission["receipt"]
    resolution = receipt["resolution"]
    if (admission["verification"] or contract.verify_admission(spec, receipt)
            or receipt["draft_digest"] != core_digest(admission["draft"])
            or resolution["domain_digest"] != core_digest(work["workspec"])
            or resolution["team"] != work.get("team")
            or resolution["runtime_binding_digest"] != binding_digest
            or spec["work_id"] != core_id(work["work_id"], "work")
            or receipt["actor"] != work["actor"]):
        raise ValueError("Work admission does not match the retained revision or runtime binding")
    return resolution


def graph_identity(work, index):
    wid = work["admission"]["spec"]["work_id"]
    return {"graph_id": f"{wid}.graph", "graph_revision": index + 1}


def build(owner, work, roles):
    """Build and validate the exact records to be executed, without persistence."""
    resolution = verify(work, records.prefixed(work["runtime"]["binding_digest"]))
    spec = work["admission"]["spec"]
    identity = graph_identity(work, len(work["segments"]))
    team = resolution["team"]
    names = ["start", *map(core_name, roles), "terminal"]
    criteria = [c["criterion_id"] for c in spec["acceptance_criteria"]]
    targets = (work.get("remaining_work") or {}).get("criteria")
    target_ids = [core_id(cid, "criterion") for cid in targets] if targets else criteria
    nodes, assignments, edges = [], [], []
    for name in names:
        nodes.append({**identity, "node_id": name, "node_kind": name if name in STRUCTURAL else "task",
                      "max_attempts": 1, "input_semantic_term_ids": [], "output_semantic_term_ids": []})
    for node, role in zip(nodes[1:-1], roles, strict=True):
        hid, version = resolution["handlers"][role]
        if (hid, version) != (handler(role), HANDLER_VERSION):
            raise ValueError("handler is not registered for the admitted role")
        addressed = (core_id(cid, "criterion") for cid in team["pool"][role].get("addresses", [])) if team else target_ids
        node.update(handler_id=hid, handler_version=version, criterion_ids=[cid for cid in addressed if cid in target_ids])
        role_pin = resolution["profiles"][role]
        assignments.append({**identity, **records.run_binding(work), **role_pin["profile"],
                            "admission_receipt_id": spec["admission_receipt_id"], "node_id": node["node_id"],
                            "executor_id": role_pin["selected"], "assignment_generation": 1,
                            "owner_operation_id": OPERATION_ID, "semantic_version": spec["semantic_version"],
                            "semantic_digest": spec["semantic_digest"],
                            "selection_authority": "bounded_manager" if team else "owner_officer"})
    for src, dest in pairwise(names):
        for condition in ("success", "failure") if team and src != "start" else ("success",):
            edges.append({**identity, "edge_id": f"edge.{len(edges) + 1}", "source_node_id": src,
                          "target_node_id": dest, "condition": condition})
    graph = {**identity, **records.work_pins(work), "owner_operation_id": OPERATION_ID, "profile": "graph_enabled",
             "engine_id": ENGINE, "engine_version": contract.COMPILE_RULES_VERSION,
             "node_ids": names, "edge_ids": [edge["edge_id"] for edge in edges], "start_node_id": "start",
             "max_steps": len(names), "input_semantic_term_ids": [], "output_semantic_term_ids": []}
    graph["graph_digest"] = contract.graph_digest(graph, nodes, edges)
    inventory = {"GraphSpec": [graph], "GraphNode": nodes, "GraphEdge": edges, "GraphAssignment": assignments}
    core = records.adopted_core(owner.config.root)
    if core.pins("work") != records.work_pins(work):
        raise ValueError("Core changed since Work admission")
    for kind, rows in inventory.items():
        for row in rows:
            records.validate(core, kind, row)
    problems, plan = contract.validate_graph_v3(spec, resolution["definition"], graph, nodes, edges, assignments,
                                                resolution["limits"])
    if problems or plan is None:
        raise ValueError("Graph validation failed: " + "; ".join(problems))
    return inventory, plan


def segment_record(owner, work, graph):
    index = len(work["segments"])
    spec = work["admission"]["spec"]
    record = {**graph_identity(work, index), **records.work_pins(work), **records.run_binding(work),
              "graph_digest": graph["graph_digest"], "graph_run_id": records.graph_run_id(work, index),
              "segment_index": index + 1, "owner_operation_id": OPERATION_ID, "work_id": spec["work_id"],
              "target_criterion_ids": [c["criterion_id"] for c in spec["acceptance_criteria"]],
              "input_references": [deepcopy(work["admission"]["receipt"]["resolution"]["input_manifest"])],
              "trigger_kind": "initial"}
    if index:
        previous = work["segments"][index - 1]
        remaining = previous["records"]["RemainingWork"][0]
        if not previous["checkpoint"]:
            raise ValueError("previous segment has not closed")
        record.update(predecessor_graph_run_id=previous["segment"]["graph_run_id"], trigger_kind="remaining_work",
                      trigger_reference_id=remaining["remaining_work_id"], trigger_digest=core_digest(remaining),
                      target_criterion_ids=remaining["unmet_criterion_ids"] + remaining["not_run_criterion_ids"],
                      input_references=previous["records"]["RunEvaluation"][0]["evidence_references"])
    record["segment_digest"] = core_digest(record)
    records.validate(records.adopted_core(owner.config.root), "GraphSegment", record)
    return record
