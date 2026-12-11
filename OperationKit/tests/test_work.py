from copy import deepcopy
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta, timezone
import json
import random
import unittest

from operationkit.canonical import digest
from operationkit.work import (
    Progress, admission_receipt, admit_draft, advance, after_state, dispatch, graph_digest, restore, start,
    validate_draft, validate_graph, verify_admission,
)


LIMITS = dict(max_graph_nodes=64, max_graph_edges=128, max_graph_steps=256,
              max_graph_attempts=5, max_graph_parallel_branches=8)
PIN = "sha256:" + "1" * 64
PROFILE = dict(role_id="builder", role_version="1.0.0", role_digest=PIN,
               capability_id="build", capability_version="1.0.0", capability_digest=PIN)
IDENTITY = dict(graph_id="example", graph_revision=1)
EVIDENCE = {"artifact_id": "observation"}
PINS = dict(core_version="1.0.0", core_digest=PIN, schema_version="2.0.0", semantic_version="1.0.0", semantic_digest=PIN)


def draft(**fields):
    return dict(dict(objective="Build the example", acceptance_criteria=[{"criterion_id": "done", "description": "It works"}],
                     target_kind="team", target_name="build.team"), **fields)


def admit(content, **fields):
    return admit_draft(content, **dict(dict(work_id="work", owner_operation_id="owner", work_spec_revision=1,
                                           admission_receipt_id="admission", pins=PINS), **fields))


def settle(progress, node, outcome="success", **kwargs):
    if node in progress.ready_node_ids:
        progress = dispatch(progress, node)
    return advance(progress, node, outcome, **kwargs)


class Fixture:
    def __init__(self, kinds, links, *, parallel=False, cap=None):
        self.limits = LIMITS.copy()
        self.work = admit(draft())
        self.definition = dict(target_kind=self.work["target_kind"], target_name=self.work["target_name"],
                               manager_executor_id="manager", evaluator_executor_id="evaluator",
                               candidate_executors=[dict(PROFILE, executor_id=key) for key in ("worker", "backup")])
        if parallel or cap is not None:
            self.definition["max_parallel_branches"] = LIMITS["max_graph_parallel_branches"] if cap is None else cap
        self.nodes = [dict(IDENTITY, node_id=name, node_kind=kind, max_attempts=1,
                           **({"join_policy": "all"} if kind == "join" else {})) for name, kind in kinds.items()]
        self.edges = [dict(IDENTITY, edge_id=f"e{i:02}", source_node_id=src, target_node_id=dst, condition=condition,
                           **({"max_traversals": bound[0]} if bound else {}))
                      for i, (src, dst, condition, *bound) in enumerate(links)]
        self.graph = dict(IDENTITY, owner_operation_id="owner", start_node_id="begin", max_steps=30,
                          node_ids=list(kinds), edge_ids=[edge["edge_id"] for edge in self.edges])
        self.assignments = [dict(IDENTITY, **PROFILE, node_id=name, owner_operation_id="owner", work_run_id="run",
                                 work_spec_revision=1, work_spec_digest=self.work["spec_digest"], assignment_generation=1,
                                 executor_id="worker", selection_authority="bounded_manager")
                            for name, kind in kinds.items() if kind == "task"]

    def args(self):
        self.graph["graph_digest"] = graph_digest(self.graph, self.nodes, self.edges)
        return self.work, self.definition, self.graph, self.nodes, self.edges, self.assignments, self.limits

    def errors(self):
        return validate_graph(*self.args())

    def officer(self):
        self.work = admit(draft(target_kind="officer", target_name="build.officer"))
        del self.definition["manager_executor_id"]
        self.definition.update(target_kind="officer", target_name="build.officer", officer_executor_id="worker")
        for item in self.assignments:
            item.update(selection_authority="owner_officer", work_spec_digest=self.work["spec_digest"])


def sequential():
    return Fixture(dict(begin="start", build="task", end="terminal"),
                   [("begin", "build", "always"), ("build", "end", "success")])


def diamond(*, cap=None, three=False, recover=False):
    kinds = dict(begin="start", alpha="task", beta="task", join="join", end="terminal")
    links = [("begin", "alpha", "always"), ("begin", "beta", "success"),
             ("alpha", "join", "success"), ("beta", "join", "success"), ("join", "end", "success")]
    if three:
        kinds["gamma"] = "task"
        links += [("begin", "gamma", "success"), ("gamma", "join", "success")]
    if recover:
        kinds["recovery"] = "terminal"
        links.append(("join", "recovery", "failure"))
    return Fixture(kinds, links, parallel=True, cap=cap)


def repair_loop():
    f = Fixture(dict(begin="start", fix="task", check="task", end="terminal"),
                [("begin", "fix", "always"), ("fix", "check", "success"),
                 ("check", "end", "success"), ("check", "fix", "failure", 2)])
    for node in f.nodes[1:3]:
        node["max_attempts"] = 5
    return f


def parallel_repair(*, bound=1, cap=None, recover=False, dead_end=False):
    f = Fixture(dict(begin="start", impl="task", other="task", ver="task", fix="task", join="join", gate="human_gate"),
                [("begin", "impl", "success"), ("begin", "other", "success"), ("impl", "ver", "success"),
                 ("ver", "join", "success"), ("other", "join", "success"), ("ver", "fix", "failure"),
                 ("join", "gate", "success"), *([] if dead_end else [("fix", "ver", "success", bound)]),
                 *([("join", "gate", "failure")] if recover else [])], parallel=True, cap=cap)
    return f


def n_shape():
    return Fixture(dict(begin="start", a="task", b="task", c="join", d="task", join="join", end="terminal"),
                   [("begin", "a", "success"), ("begin", "b", "success"), ("a", "c", "success"),
                    ("b", "c", "success"), ("b", "d", "success"), ("c", "join", "success"),
                    ("d", "join", "success"), ("join", "end", "success")], parallel=True)


class DraftTests(unittest.TestCase):
    def test_content_only_fields(self):
        self.assertEqual(validate_draft(draft()), [])
        full = draft(constraints="No effects", input_references=[], after_work_ids=["first.work"],
                     method_contract_ref=dict(owner_operation_id="owner", method_id="build", method_version="1.0.0"),
                     continuation_policy=dict(max_segments=2, max_repeated_gap_assessments=1, max_profile_invocations=9))
        self.assertEqual(validate_draft(full), [])
        self.assertEqual(validate_draft(draft(target_kind="officer", target_name="build.officer")), [])
        for field in draft():
            incomplete = draft()
            del incomplete[field]
            self.assertEqual(validate_draft(incomplete), [f"missing draft field: {field}"])
        for field in (*PINS, "work_id", "owner_operation_id", "work_spec_revision", "admission_receipt_id", "spec_digest",
                      "registry_digest", "criteria_revision", "team_id", "allowed_executor_ids", "manager_executor_id",
                      "officer_executor_id", "eval_officer_executor_id", "delegation_mode", "allowed_profiles",
                      "explicit_assignments", "execution_profile", "max_parallel_branches", "steerable_parameter_ids"):
            with self.subTest(field=field):
                self.assertEqual(validate_draft(dict(full, **{field: "injected"})), [f"unexpected draft field: {field!r}"])
        self.assertTrue(validate_draft(None))

    def test_invalid_content(self):
        for field, value in (
            ("target_kind", "manager"), ("target_name", "not an identifier"), ("target_name", "a" * 97),
            ("objective", ""), ("constraints", "a" * 513), ("acceptance_criteria", []),
            ("acceptance_criteria", [{"criterion_id": "done"}]), ("input_references", ["raw reference"]),
            ("method_contract_ref", dict(owner_operation_id="owner", method_id="build", method_version="1.0.0",
                                         content_digest=PIN)),
            ("after_work_ids", ["a"] * 33), ("after_work_ids", ["invalid/name"]),
            ("continuation_policy", dict(max_segments=True, max_repeated_gap_assessments=1, max_profile_invocations=9)),
        ):
            with self.subTest(field=field, value=value):
                invalid = draft(**{field: value})
                self.assertIn(field, "; ".join(validate_draft(invalid)))
                with self.assertRaisesRegex(ValueError, field):
                    admit(invalid)

    def test_duplicate_draft_items_are_rejected(self):
        for field, value in (
            ("after_work_ids", ["first", "second", "first"]),
            ("input_references", [{"artifact_id": "first", "size_bytes": 1}, {"artifact_id": "first", "size_bytes": 2},
                                  {"size_bytes": 1, "artifact_id": "first"}]),
        ):
            with self.subTest(field=field):
                content = draft(**{field: value})
                message = f"{field} must not contain duplicates"
                self.assertEqual(validate_draft(content), [message])
                with self.assertRaisesRegex(ValueError, message):
                    admit(content)
                self.assertEqual(admit(draft(**{field: value[:2]}))[field], value[:2])

    def test_noncanonical_input_reference_is_a_validation_error(self):
        content = draft(input_references=[{"artifact_id": object()}])
        message = "input_references must be canonicalizable JSON objects"
        self.assertEqual(validate_draft(content), [message])
        with self.assertRaisesRegex(ValueError, message):
            admit(content)

    def test_self_ordering_is_rejected_when_work_id_is_known(self):
        content = draft(after_work_ids=["first", "work"])
        self.assertEqual(validate_draft(content), [])
        message = "after_work_ids must not contain the Work's own work_id"
        self.assertEqual(validate_draft(content, work_id="work"), [message])
        with self.assertRaisesRegex(ValueError, message):
            admit(content)
        self.assertEqual(admit(content, work_id="other")["after_work_ids"], ["first", "work"])

    def test_admission_shape_and_identity_digest(self):
        content = draft(after_work_ids=["first"])
        admitted = admit(content)
        expected = dict(content, **PINS, work_id="work", work_spec_revision=1, owner_operation_id="owner",
                        admission_receipt_id="admission")
        self.assertEqual(admitted, dict(expected, spec_digest="sha256:" + digest(expected)))
        self.assertEqual(admitted, admit(dict(reversed(tuple(content.items()))), pins=dict(reversed(tuple(PINS.items())))))
        for change in (dict(work_spec_revision=2), dict(admission_receipt_id="new"), dict(pins=dict(PINS, core_digest="sha256:" + "2" * 64))):
            self.assertNotEqual(admitted["spec_digest"], admit(content, **change)["spec_digest"])
        content["after_work_ids"].append("other")
        content["acceptance_criteria"][0]["description"] = "Changed after admission"
        self.assertEqual(admitted["after_work_ids"], ["first"])
        self.assertEqual(admitted["acceptance_criteria"], draft()["acceptance_criteria"])
        self.assertNotEqual(admitted["spec_digest"], admit(content)["spec_digest"])
        for invalid in (dict(pins={}), dict(pins=dict(PINS, registry_digest=PIN)), dict(pins=dict(PINS, core_digest="bad")),
                        dict(work_id="not an id"), dict(work_spec_revision=True)):
            with self.assertRaisesRegex(ValueError, "invalid WorkSpec admission"):
                admit(content, **invalid)

    def test_after_state(self):
        self.assertEqual(after_state(admit(draft()), {"unrelated": "failed"}), "ready")
        self.assertEqual(after_state(admit(draft(after_work_ids=[])), {}), "ready")
        spec = admit(draft(after_work_ids=["first", "second"]))
        for state in ("admitted", "running", "awaiting_human", "paused", "cutting_over", "cancelling"):
            with self.subTest(state=state):
                self.assertEqual(after_state(spec, {"first": state, "second": "completed"}), "wait")
        for states, expected in (
            ({}, "return_to_director"), ({"first": "completed"}, "return_to_director"),
            ({"first": "running", "second": "blocked"}, "return_to_director"),
            ({"first": "unknown", "second": "completed"}, "return_to_director"),
            ({"first": "completed", "second": "unrecognized"}, "return_to_director"),
            ({"first": "completed", "second": "completed", "unrelated": "failed"}, "ready"),
            ({"first": "completed", "second": "failed"}, "return_to_director"),
            ({"first": "cancelled", "second": "running"}, "return_to_director"),
        ):
            with self.subTest(states=states):
                self.assertEqual(after_state(spec, states), expected)


class AdmissionReceiptTests(unittest.TestCase):
    def setUp(self):
        self.content = draft()
        self.spec = admit(self.content)
        self.resolution = {"target_name": "build.team", "definition": {"candidate_executors": ["worker"]}}
        self.at = datetime(2026, 12, 11, 10, tzinfo=timezone(timedelta(hours=2)))
        self.receipt = self.make_receipt()

    def make_receipt(self, **changes):
        return admission_receipt(self.spec, **dict(dict(draft=self.content, resolution=self.resolution,
                                                        admitted_at=self.at, actor="owner.director"), **changes))

    def test_builds_canonical_detached_receipt(self):
        self.assertEqual(self.receipt, {
            "receipt_id": "admission", "work_id": "work", "work_spec_revision": 1, "owner_operation_id": "owner",
            "spec_digest": self.spec["spec_digest"], "draft_digest": "sha256:" + digest(self.content),
            "resolution": self.resolution, "resolution_digest": "sha256:" + digest(self.resolution),
            "actor": "owner.director", "admitted_at": "2026-12-11T08:00:00+00:00",
        })
        self.assertEqual(self.receipt, self.make_receipt(draft=dict(reversed(tuple(self.content.items()))),
                                                        resolution=dict(reversed(tuple(self.resolution.items()))),
                                                        admitted_at=self.at.astimezone(UTC)))
        self.content["objective"] = "A different request"
        self.resolution["definition"]["candidate_executors"].append("backup")
        self.assertEqual(self.receipt["resolution"]["definition"]["candidate_executors"], ["worker"])
        self.assertNotEqual(self.receipt["draft_digest"], self.make_receipt()["draft_digest"])
        self.assertEqual(verify_admission(self.spec, json.loads(json.dumps(self.receipt))), [])

    def test_builder_rejects_invalid_record_shape(self):
        for change in (dict(admitted_at=self.at.replace(tzinfo=None)), dict(actor=" "), dict(resolution=[]), dict(draft=[])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.make_receipt(**change)

    def test_verify_rejects_receipt_identity_and_digest_tampering(self):
        for field, value in (("receipt_id", "different"), ("work_id", "different"), ("work_spec_revision", True),
                             ("owner_operation_id", "different"), ("spec_digest", PIN), ("draft_digest", "bad"),
                             ("resolution_digest", PIN), ("resolution", [])):
            with self.subTest(field=field):
                for receipt in (dict(self.receipt, **{field: value}),
                                {key: value for key, value in self.receipt.items() if key != field}):
                    self.assertIn(field, "; ".join(verify_admission(self.spec, receipt)))
        receipt = deepcopy(self.receipt)
        receipt["resolution"]["definition"]["candidate_executors"].append("unadmitted")
        self.assertIn("resolution_digest", "; ".join(verify_admission(self.spec, receipt)))

    def test_verify_recomputes_spec_digest_and_checks_both_copies(self):
        altered = dict(self.spec, objective="Altered objective")
        self.assertEqual(verify_admission(altered, self.receipt), [
            "WorkSpec spec_digest does not match its payload", "receipt spec_digest does not match WorkSpec payload",
        ])
        self.assertEqual(verify_admission(dict(self.spec, spec_digest=PIN), self.receipt), [
            "WorkSpec spec_digest does not match its payload",
        ])
        self.assertIn("WorkSpec must be canonicalizable JSON", verify_admission(dict(self.spec, objective=object()), self.receipt))


class ValidationTests(unittest.TestCase):
    def test_valid_graphs_and_officer(self):
        officer = sequential()
        officer.officer()
        no_start_kind = sequential()
        no_start_kind.graph["start_node_id"] = "build"
        no_start_kind.nodes.pop(0)
        no_start_kind.edges.pop(0)
        no_start_kind.graph.update(node_ids=["build", "end"], edge_ids=["e01"])
        for f in (sequential(), officer, diamond(cap=2), diamond(cap=2, three=True), repair_loop(),
                  no_start_kind, n_shape(), parallel_repair()):
            self.assertEqual(f.errors(), [])
        self.assertEqual(start(*no_start_kind.args()).ready_node_ids, ("build",))

    def test_record_inventory_and_references(self):
        cases = (
            ("start_node_id", lambda f: f.graph.update(start_node_id="build")),
            ("unique start-kind", lambda f: f.nodes[1].update(node_kind="start")),
            ("duplicate node_id", lambda f: f.nodes.append(f.nodes[1])),
            ("duplicate edge_id", lambda f: f.edges.append(f.edges[0])),
            ("node_ids", lambda f: f.graph["node_ids"].append("unlisted")),
            ("edge_ids", lambda f: f.graph["edge_ids"].append("e00")),
            ("owner_operation_id", lambda f: f.work.update(owner_operation_id="other")),
            ("identity or revision", lambda f: f.nodes[1].update(graph_revision=2)),
            ("identity or revision", lambda f: f.edges[0].update(graph_id="other")),
            ("node reference", lambda f: f.edges[0].update(target_node_id="missing")),
            ("node reference", lambda f: f.edges[0].update(source_node_id="missing")),
            ("into start", lambda f: f.edges[1].update(target_node_id="begin")),
            ("out of terminal", lambda f: f.edges[1].update(source_node_id="end")),
            ("unreachable", lambda f: f.edges[0].update(target_node_id="end")),
            ("unknown criterion", lambda f: f.nodes[1].update(criterion_ids=["unknown"])),
        )
        for expected, mutate in cases:
            with self.subTest(expected=expected, mutate=mutate):
                f = sequential()
                mutate(f)
                self.assertIn(expected, "; ".join(f.errors()))
        args = sequential().args()
        args[2]["graph_digest"] = PIN
        self.assertIn("graph_digest", "; ".join(validate_graph(*args)))
        with self.assertRaisesRegex(ValueError, "invalid graph"):
            start(*args)

    def test_limits(self):
        for limit, value, expected in (
            ("max_graph_nodes", 2, "count"), ("max_graph_edges", 1, "count"),
            ("max_graph_steps", 10, "max_steps"), ("max_graph_parallel_branches", 1, "branch limit"),
        ):
            f = diamond(cap=2)
            f.limits[limit] = value
            self.assertIn(expected, "; ".join(f.errors()))
        f = sequential()
        f.nodes[1]["max_attempts"] = True
        self.assertIn("max_attempts", "; ".join(f.errors()))
        f.nodes[1]["max_attempts"] = 6
        self.assertIn("max_attempts", "; ".join(f.errors()))
        for cap in (0, True, LIMITS["max_graph_parallel_branches"] + 1):
            f = sequential()
            f.definition["max_parallel_branches"] = cap
            self.assertIn("branch limit", "; ".join(f.errors()))

    def test_resolved_target_and_parallel_policy(self):
        for field, value in (("target_kind", "officer"), ("target_name", "another.team")):
            f = sequential()
            f.definition[field] = value
            self.assertIn("must match the WorkSpec target", "; ".join(f.errors()))
        f = sequential()
        f.definition["officer_executor_id"] = "worker"
        self.assertIn("no officer_executor_id", "; ".join(f.errors()))
        del f.definition["manager_executor_id"], f.definition["officer_executor_id"]
        self.assertIn("requires manager_executor_id", "; ".join(f.errors()))
        f = diamond(cap=2)
        self.assertEqual(f.errors(), [])
        f.definition["max_parallel_branches"] = 1
        self.assertIn("fan-out", "; ".join(f.errors()))
        del f.definition["max_parallel_branches"]
        self.assertIn("fan-out", "; ".join(f.errors()))
        f.officer()
        self.assertIn("fan-out", "; ".join(f.errors()))
        f.definition["max_parallel_branches"] = 2
        self.assertIn("Officer graphs require a sequential", "; ".join(f.errors()))
        f = sequential()
        f.officer()
        f.definition["max_parallel_branches"] = 1
        self.assertEqual(f.errors(), [])

    def test_fan_out_and_joins(self):
        cases = (
            ("fan-out", lambda f: (f.edges[2].update(source_node_id="join"), f.edges[4].update(condition="always"))),
            ("ambiguous failure", lambda f: [edge.update(condition="failure") for edge in f.edges[:2]]),
            ("concurrently active", lambda f: (f.nodes[3].pop("join_policy"), f.nodes[3].update(node_kind="task"))),
            ("join_policy", lambda f: f.nodes[3].pop("join_policy")),
            ("join_policy", lambda f: f.nodes[1].update(join_policy="all")),
            ("closing all-join", lambda f: f.edges[3].update(target_node_id="end")),
        )
        for expected, mutate in cases:
            with self.subTest(expected=expected):
                f = diamond()
                mutate(f)
                self.assertIn(expected, "; ".join(f.errors()))
        for kind in ("decision", "human_gate", "terminal"):
            f = diamond()
            f.nodes[1]["node_kind"] = kind
            # A terminal may not have an outgoing edge, either.
            if kind == "terminal":
                del f.edges[2]
                f.graph["edge_ids"].remove("e02")
            self.assertIn("parallel region", "; ".join(f.errors()))
        alternatives = Fixture(dict(begin="start", choice="decision", first="task", second="task", join="join", end="terminal"),
                               [("begin", "choice", "always"), ("choice", "first", "approved"), ("choice", "second", "rejected"),
                                ("first", "join", "success"), ("second", "join", "success"), ("join", "end", "success")])
        self.assertEqual(alternatives.errors(), [])
        alternatives.nodes[4]["node_kind"] = "decision"
        alternatives.nodes[4].pop("join_policy")
        self.assertEqual(alternatives.errors(), [])

    def test_back_edge_bounds_and_scope(self):
        for bound in (None, 0, True, 257):
            f = repair_loop()
            if bound is None:
                del f.edges[-1]["max_traversals"]
                expected = "acyclic"
            else:
                f.edges[-1]["max_traversals"] = bound
                expected = "max_traversals"
            self.assertIn(expected, "; ".join(f.errors()))
        for source, target in (("alpha", "beta"), ("join", "alpha"), ("alpha", "end"), ("begin", "end")):
            f = diamond()
            f.edges.append(dict(IDENTITY, edge_id="back", source_node_id=source, target_node_id=target,
                                condition="failure", max_traversals=1))
            if source == "begin":
                f.edges[-1]["condition"] = "rejected"
            f.graph["edge_ids"].append("back")
            self.assertIn("within one branch or sequential part", "; ".join(f.errors()))
        f = repair_loop()
        f.edges[-1].update(source_node_id="fix", target_node_id="end")
        self.assertEqual(f.errors(), [])  # The bound, not the DAG order, identifies a back edge.

    def test_assignment_inventory_and_authority(self):
        cases = (
            ("exactly one", lambda f: f.assignments.clear()),
            ("exactly one", lambda f: f.assignments.append(dict(f.assignments[0], assignment_generation=2))),
            ("only a known task", lambda f: f.assignments[0].update(node_id="end")),
            ("only a known task", lambda f: f.assignments[0].update(node_id="unknown")),
            ("resolved candidate", lambda f: f.assignments[0].update(executor_id="stranger")),
            ("candidate executor", lambda f: f.assignments[0].update(role_version="2.0.0")),
            ("assignment graph_revision", lambda f: f.assignments[0].update(graph_revision=2)),
            ("assignment work_spec_digest", lambda f: f.assignments[0].update(work_spec_digest="other")),
            ("target_kind", lambda f: f.assignments[0].update(selection_authority="owner_officer")),
            ("target_kind", lambda f: f.assignments[0].update(selection_authority="explicit_user")),
            ("selection evidence", lambda f: f.assignments[0].update(selection_authority="limit_reroute", assignment_generation=2)),
            ("newer generation", lambda f: f.assignments[0].update(selection_authority="limit_reroute", selection_evidence_reference=EVIDENCE)),
        )
        for expected, mutate in cases:
            with self.subTest(expected=expected):
                f = sequential()
                mutate(f)
                self.assertIn(expected, "; ".join(f.errors()))
        f = sequential()
        f.assignments[0]["selection_authority"] = "operation_fixed"
        self.assertEqual(f.errors(), [])
        f.officer()
        f.assignments[0]["executor_id"] = "backup"
        self.assertIn("bound Officer", "; ".join(f.errors()))
        f.assignments[0].update(selection_authority="limit_reroute", assignment_generation=2,
                                selection_evidence_reference=EVIDENCE)
        self.assertEqual(f.errors(), [])
        f.nodes[1]["criterion_ids"] = ["done"]
        self.assertEqual(f.errors(), [])

    def test_candidate_executor_pins_are_bound_to_executor(self):
        f = sequential()
        f.definition["candidate_executors"][1].update(capability_id="other")
        f.assignments[0]["executor_id"] = "backup"
        self.assertIn("candidate executor", "; ".join(f.errors()))
        f.assignments[0]["capability_id"] = "other"
        self.assertEqual(f.errors(), [])

    def test_evaluator_independence(self):
        for officer in (False, True):
            f = sequential()
            if officer:
                f.officer()
            f.definition["candidate_executors"].append(dict(PROFILE, executor_id="evaluator"))
            f.assignments[0].update(executor_id="evaluator", selection_authority="limit_reroute",
                                    assignment_generation=2, selection_evidence_reference=EVIDENCE)
            self.assertIn("evaluator cannot execute a graph task", "; ".join(f.errors()))
            f.assignments[0]["executor_id"] = "worker"
            f.definition["evaluator_executor_id"] = f.definition["officer_executor_id" if officer else "manager_executor_id"]
            self.assertIn("independent evaluator_executor_id", "; ".join(f.errors()))

    def test_officer_requires_one_exact_task_profile(self):
        f = repair_loop()
        f.officer()
        profile = dict(PROFILE, capability_id="evaluate")
        f.definition["candidate_executors"].append(dict(profile, executor_id="worker"))
        f.assignments[1].update(profile)
        self.assertIn("one exact Profile", "; ".join(f.errors()))
        f.assignments[1].update(PROFILE)
        self.assertEqual(f.errors(), [])

    def test_graph_errors_instead_of_exceptions_for_malformed_records(self):
        for mutate in (
            lambda args: args[5][0].pop("node_id"),
            lambda args: args[2].update(node_ids=None),
            lambda args: args[3].append(None),
            lambda args: args[4][0].update(source_node_id=[]),
            lambda args: args[1].update(candidate_executors=[{}]),
        ):
            args = sequential().args()
            mutate(args)
            self.assertTrue(validate_graph(*args))
            with self.assertRaisesRegex(ValueError, "invalid graph"):
                start(*args)
        self.assertTrue(validate_graph(None, None, None, None, None, None, None))

    def test_parallel_dead_end_cannot_evade_a_join(self):
        f = parallel_repair(dead_end=True)
        self.assertIn("fix: no path to closing all-join join", f.errors())
        f.edges[-1].update(source_node_id="other", target_node_id="fix", condition="failure")
        self.assertIn("fix: no path to closing all-join join", f.errors())

    def test_digest_stability_and_coverage(self):
        _, _, graph, nodes, edges, _, _ = diamond().args()
        expected = "sha256:" + digest({"graph": {k: v for k, v in graph.items() if k != "graph_digest"},
                                       "nodes": sorted(nodes, key=lambda n: n["node_id"]), "edges": edges})
        self.assertEqual(graph["graph_digest"], expected)
        reversed_keys = dict(reversed(tuple(graph.items())))
        reversed_keys["graph_digest"] = PIN
        self.assertEqual(graph_digest(reversed_keys, nodes[::-1], edges[::-1]), expected)
        for changed in (dict(graph, max_steps=31), dict(graph, node_ids=graph["node_ids"][::-1])):
            self.assertNotEqual(graph_digest(changed, nodes, edges), expected)
        self.assertNotEqual(graph_digest(graph, [dict(nodes[0], max_attempts=2), *nodes[1:]], edges), expected)
        self.assertNotEqual(graph_digest(graph, nodes, [dict(edges[0], condition="failure"), *edges[1:]]), expected)


class SchedulerTests(unittest.TestCase):
    def test_sequential_and_frozen_snapshot(self):
        f = sequential()
        p = start(*f.args())
        self.assertIsInstance(p, Progress)
        self.assertEqual(p.ready_node_ids, ("begin",))
        with self.assertRaises(FrozenInstanceError):
            p.steps = 0
        f.nodes[1]["max_attempts"] = 5   # The compiled admitted graph is immutable too.
        with self.assertRaisesRegex(ValueError, "not active"):
            advance(p, "build", "success")
        with self.assertRaisesRegex(ValueError, "unknown outcome"):
            advance(p, "begin", "unknown")
        self.assertEqual((p.steps, p.attempts, p.active_node_ids), (0, (), ()))
        with self.assertRaisesRegex(ValueError, "not active"):
            advance(p, "begin", "success")
        started = dispatch(p, "begin")
        self.assertEqual((started.steps, started.attempts, started.active_node_ids), (1, (("begin", 1),), ("begin",)))
        with self.assertRaisesRegex(ValueError, "not reserved"):
            dispatch(started, "begin")
        build = advance(started, "begin", "success")
        self.assertEqual(settle(build, "build", "failure").status, "failed")
        end = settle(build, "build")
        done = settle(end, "end")
        self.assertEqual((done.status, done.terminal_node_id, done.steps), ("completed", "end", 3))
        self.assertEqual(done.completed_node_ids, {"begin", "build", "end"})
        self.assertEqual(done.ready_node_ids, ())
        self.assertEqual(p.ready_node_ids, ("begin",))

    def test_fan_out_queue_all_join_and_global_cap(self):
        for global_cap in (2, LIMITS["max_graph_parallel_branches"]):
            f = diamond(cap=2, three=True)
            f.limits["max_graph_parallel_branches"] = global_cap
            p = settle(start(*f.args()), "begin")
            self.assertEqual(p.ready_node_ids, ("alpha", "beta"))
            self.assertEqual(p.queued_node_ids, ("gamma",))
            p = settle(dispatch(p, "alpha"), "beta")
            self.assertEqual(p.active_node_ids, ("alpha",))
            self.assertEqual(p.ready_node_ids, ("gamma",))
            p = settle(p, "gamma")
            self.assertEqual(p.ready_node_ids, ())
            p = advance(p, "alpha", "success")
            self.assertEqual(p.ready_node_ids, ("join",))
            self.assertEqual(settle(p, "join").ready_node_ids, ("end",))

    def test_branch_failure_quiesces_siblings_then_follows_join_failure(self):
        for recover in (False, True):
            f = diamond(cap=2, three=True, recover=recover)
            f.nodes[1]["max_attempts"] = 2
            p = dispatch(settle(start(*f.args()), "begin"), "beta")
            p = settle(p, "alpha", "failure")
            self.assertEqual(p.ready_node_ids, ("gamma",))  # FIFO: a first failure can retry.
            p = settle(p, "gamma")
            self.assertEqual(p.ready_node_ids, ("alpha",))
            p = settle(p, "alpha", "failure")
            self.assertEqual(p.reconcile_node_ids, ("beta",))
            self.assertEqual(p.ready_node_ids, ())
            p = advance(p, "beta", "success")
            self.assertEqual(p.reconcile_node_ids, ())
            self.assertIn("beta", p.completed_node_ids)
            if recover:
                self.assertEqual(p.ready_node_ids, ("recovery",))
                self.assertEqual(settle(p, "recovery").status, "completed")
            else:
                self.assertEqual(p.status, "failed")
                self.assertIn("join has no failure edge", p.failure_reason)
        f = diamond(cap=2, three=True, recover=True)
        p = settle(settle(start(*f.args()), "begin"), "alpha", "failure")
        self.assertEqual(p.queued_node_ids, ())  # gamma never starts
        self.assertEqual(p.ready_node_ids, ("recovery",))  # beta's undispatched reservation was cancelled
        self.assertEqual(p.reconcile_node_ids, ())
        with self.assertRaisesRegex(ValueError, "not reserved"):
            dispatch(p, "beta")

    def test_repair_traversal_step_budgets_and_attempt_reset_each_visit(self):
        for bound in ("max_traversals", "max_steps"):
            with self.subTest(bound=bound):
                f = repair_loop()
                f.nodes[1]["max_attempts"] = 1
                f.nodes[2]["max_attempts"] = 2
                f.graph["max_steps"] = 30 if bound == "max_traversals" else 7
                p = settle(start(*f.args()), "begin")
                while p.ready_node_ids:
                    node, = p.ready_node_ids
                    p = settle(p, node, "failure" if node == "check" else "success")
                self.assertEqual(p.status, "failed")
                self.assertIn(bound, p.failure_reason)
                self.assertEqual(dict(p.traversals), {"e03": 2})
                self.assertEqual(p.steps, 10 if bound == "max_traversals" else 7)
        p = settle(settle(start(*repair_loop().args()), "begin"), "fix")
        self.assertEqual(settle(p, "check").ready_node_ids, ("end",))

    def test_verification_succeeds_on_last_pass_without_an_exit_edge(self):
        f = Fixture(dict(begin="start", impl="task", ver="task"),
                    [("begin", "impl", "success"), ("impl", "ver", "success"),
                     ("ver", "impl", "failure", 1)])
        p = start(*f.args())
        for node, outcome in (("begin", "success"), ("impl", "success"), ("ver", "failure"), ("impl", "success")):
            p = settle(p, node, outcome)
        self.assertEqual(p.failed_node_ids, {"ver"})
        self.assertEqual(p.unrepaired_failed_node_ids, {"ver"})
        p = restore(*f.args(), p.to_record())
        done = settle(p, "ver", "success")
        self.assertEqual((done.status, done.failure_reason), ("completed", None))
        self.assertEqual(dict(done.traversals), {"e02": 1})
        self.assertEqual(done.failed_node_ids, {"ver"})
        self.assertEqual(done.unrepaired_failed_node_ids, set())
        self.assertEqual(restore(*f.args(), done.to_record()), done)

    def test_human_gate_approved_on_last_pass_without_an_exit_edge(self):
        f = Fixture(dict(begin="start", impl="task", gate="human_gate"),
                    [("begin", "impl", "success"), ("impl", "gate", "success"),
                     ("gate", "impl", "rejected", 1)])
        p = start(*f.args())
        for node, outcome in (("begin", "success"), ("impl", "success"), ("gate", "rejected"), ("impl", "success")):
            p = settle(p, node, outcome)
        done = settle(p, "gate", "approved")
        self.assertEqual((done.status, done.failure_reason), ("completed", None))
        self.assertEqual(dict(done.traversals), {"e02": 1})
        self.assertEqual(done.failed_node_ids, set())
        failed = settle(p, "gate", "rejected")
        self.assertEqual(failed.status, "failed")
        self.assertIn("max_traversals", failed.failure_reason)

    def test_nested_fan_out_and_branch_local_back_edge(self):
        f = Fixture(dict(begin="start", outer="task", split="task", inner="task", other="task",
                         inner_join="join", outer_join="join", end="terminal"),
                    [("begin", "outer", "success"), ("begin", "split", "success"), ("split", "inner", "always"),
                     ("split", "other", "always"), ("inner", "inner", "failure", 1), ("inner", "inner_join", "success"),
                     ("other", "inner_join", "success"), ("inner_join", "outer_join", "success"),
                     ("outer", "outer_join", "success"), ("outer_join", "end", "success")], parallel=True, cap=2)
        p = dispatch(settle(start(*f.args()), "begin"), "outer")
        p = settle(p, "split")
        self.assertEqual(p.queued_node_ids, ("other",))
        p = settle(p, "inner", "failure")
        self.assertEqual(p.queued_node_ids, ("inner",))
        p = settle(p, "other")
        self.assertEqual(p.ready_node_ids, ("inner",))
        self.assertEqual(p.waiting_node_ids, ("inner_join",))
        self.assertEqual(dict(p.attempts).get("inner", 0), 0)
        q = settle(p, "inner", "failure")
        self.assertEqual(q.status, "draining")
        self.assertEqual(q.reconcile_node_ids, ("outer",))
        self.assertEqual(advance(q, "outer", "success").status, "failed")
        p = settle(settle(p, "inner"), "inner_join")
        self.assertEqual(p.active_node_ids, ("outer",))
        self.assertEqual(advance(p, "outer", "success").ready_node_ids, ("outer_join",))

    def test_exclusive_paths_merge_and_terminal_is_optional(self):
        f = Fixture(dict(begin="start", gate="human_gate", yes="task", no="task", tail="task"),
                    [("begin", "gate", "always"), ("gate", "yes", "approved"), ("gate", "no", "rejected"),
                     ("yes", "tail", "success"), ("no", "tail", "success")])
        gate = settle(start(*f.args()), "begin")
        for outcome, chosen in (("approved", "yes"), ("rejected", "no")):
            p = settle(gate, "gate", outcome)
            self.assertEqual(p.ready_node_ids, (chosen,))
            p = settle(p, chosen)
            self.assertEqual(p.ready_node_ids, ("tail",))
            p = settle(p, "tail")
            self.assertEqual((p.status, p.terminal_node_id), ("completed", None))
        f.edges[1]["condition"] = "always"
        self.assertIn("ambiguous rejected", "; ".join(f.errors()))

    def test_always_matches_failure_and_dead_fan_out_edges_do_not_block_join(self):
        p = settle(start(*diamond().args()), "begin", "failure")
        self.assertEqual(p.ready_node_ids, ("alpha",))
        self.assertEqual(p.failed_node_ids, {"begin"})
        self.assertEqual(settle(p, "alpha").ready_node_ids, ("join",))

    def test_join_waits_for_live_predecessors_and_ignores_dead_alternatives(self):
        f = Fixture(dict(begin="start", left="task", right="task", fix="task", exit="task", join="join"),
                    [("begin", "left", "success"), ("begin", "right", "success"), ("left", "join", "success"),
                     ("right", "fix", "failure"), ("right", "exit", "success"),
                     ("fix", "join", "success"), ("exit", "join", "success")], parallel=True)
        fork = settle(start(*f.args()), "begin")
        p = settle(dispatch(fork, "right"), "left")
        self.assertEqual(p.ready_node_ids, ())
        self.assertEqual(advance(p, "right", "approved").ready_node_ids, ("join",))
        for outcome, chosen in (("success", "exit"), ("failure", "fix")):
            q = advance(p, "right", outcome)
            self.assertEqual(q.ready_node_ids, (chosen,))
            q = settle(q, chosen)
            self.assertEqual(q.ready_node_ids, ("join",))
            self.assertEqual(settle(q, "join").status, "completed")

    def test_partial_join_keeps_remaining_branches_active(self):
        f = Fixture(dict(begin="start", a="task", b="task", c="task", partial="join", all="join"),
                    [("begin", "a", "success"), ("begin", "b", "success"), ("begin", "c", "success"),
                     ("a", "partial", "success"), ("b", "partial", "success"),
                     ("partial", "all", "success"), ("c", "all", "success")], parallel=True)
        p = start(*f.args())
        p = dispatch(settle(p, "begin"), "c")
        for node in ("a", "b"):
            p = settle(p, node)
        self.assertEqual(p.ready_node_ids, ("partial",))
        p = settle(p, "partial")
        self.assertEqual(p.active_node_ids, ("c",))
        self.assertEqual(advance(p, "c", "success").ready_node_ids, ("all",))

    def test_join_waits_for_exhausted_repair_then_fails_or_handles_failure(self):
        for recover in (False, True):
            f = parallel_repair(recover=recover)
            p = start(*f.args())
            for node, outcome in (("begin", "success"), ("impl", "success"), ("other", "success"),
                                  ("ver", "failure"), ("fix", "success"), ("ver", "failure")):
                p = settle(p, node, outcome)
            self.assertEqual(dict(p.traversals), {"e07": 1})
            self.assertEqual(p.ready_node_ids, ("fix",))
            p = dispatch(p, "fix")
            self.assertEqual(p.active_node_ids, ("fix",))
            self.assertEqual(p.waiting_node_ids, ("join",))
            p = advance(p, "fix", "success")
            self.assertEqual(p.active_node_ids, ())
            self.assertIn("fix", p.failed_node_ids)
            if recover:
                self.assertEqual(p.ready_node_ids, ("gate",))
                done = settle(p, "gate")
                self.assertEqual(done.status, "completed")
                self.assertEqual(done.failed_node_ids, {"ver", "fix", "join"})
                self.assertEqual(done.unrepaired_failed_node_ids, {"ver", "fix", "join"})
            else:
                self.assertEqual(p.ready_node_ids, ())
                self.assertEqual(p.status, "failed")
                self.assertIn("max_traversals", p.failure_reason)
                self.assertIn("fix", p.completed_node_ids)  # Its earlier success did not repair its later failure.
                self.assertEqual(p.unrepaired_failed_node_ids, {"ver", "fix"})

    def test_failure_and_always_handlers_run_only_after_attempts_are_exhausted(self):
        for condition in ("always", "failure"):
            with self.subTest(condition=condition):
                f = sequential()
                f.edges[1]["condition"] = condition
                f.nodes[1]["max_attempts"] = 3
                p = settle(start(*f.args()), "begin")
                for attempt in range(1, 4):
                    p = settle(p, "build", "failure")
                    self.assertEqual(dict(p.attempts)["build"], attempt)
                    if attempt < 3:
                        self.assertEqual(p.ready_node_ids, ("build",))
                        self.assertEqual(p.failed_node_ids, set())
                self.assertEqual(p.ready_node_ids, ("end",))
                p = settle(p, "end")
                self.assertEqual((p.status, p.failure_reason, p.failed_node_ids), ("completed", None, {"build"}))

    def test_join_always_handles_branch_failure_without_hiding_it(self):
        f = diamond()
        f.edges[-1]["condition"] = "always"
        p = settle(settle(start(*f.args()), "begin"), "alpha", "failure")
        self.assertEqual(p.ready_node_ids, ("end",))
        self.assertNotIn("join", p.completed_node_ids)
        p = settle(p, "end")
        self.assertEqual((p.status, p.failure_reason, p.failed_node_ids), ("completed", None, {"alpha", "join"}))

    def test_overlapping_dag_join_and_failure_drain(self):
        f = n_shape()
        fork = settle(start(*f.args()), "begin")
        p = settle(dispatch(fork, "a"), "b")
        self.assertEqual(p.waiting_node_ids, ("c",))
        p = settle(p, "d")
        self.assertEqual(p.waiting_node_ids, ("c", "join"))
        p = settle(p, "a")
        self.assertEqual(p.ready_node_ids, ("c",))
        p = settle(p, "c")
        self.assertEqual(p.ready_node_ids, ("join",))
        self.assertEqual(settle(p, "join").ready_node_ids, ("end",))

        f.edges[-1]["condition"] = "always"
        p = settle(dispatch(settle(start(*f.args()), "begin"), "a"), "b")
        p = settle(p, "d", "failure")
        self.assertEqual(p.reconcile_node_ids, ("a",))
        self.assertEqual(p.waiting_node_ids, ("join",))
        self.assertEqual(advance(p, "a", "success").ready_node_ids, ("end",))

    def test_officer_reroutes_first_and_next_invocation_before_dispatch(self):
        f = sequential()
        f.officer()
        f.nodes[1]["max_attempts"] = 2
        p = settle(start(*f.args()), "begin")
        for generation in (2, 3):
            p = p.with_assignment_generation("build", generation, selection_evidence_reference=EVIDENCE)
            p = dispatch(p, "build")
            with self.assertRaisesRegex(ValueError, "not eligible"):
                p.with_assignment_generation("build", generation + 1, selection_evidence_reference=EVIDENCE)
            p = advance(p, "build", "failure" if generation == 2 else "success", assignment_generation=generation)
        self.assertEqual(p.ready_node_ids, ("end",))
        self.assertEqual(dict(p.attempts)["build"], 2)

    def test_randomized_join_barrier_invariant(self):
        rng = random.Random(20260628)
        for i in range(1200):
            if i % 3 == 0:
                f = parallel_repair(bound=rng.randint(1, 4), cap=rng.randint(2, 4), recover=bool(i % 2))
            elif i % 3 == 1:
                f = n_shape()
                f.definition["max_parallel_branches"] = rng.randint(2, 4)
            else:
                f = diamond(cap=rng.randint(2, 4), three=True, recover=bool(i % 2))
            for node in f.nodes:
                if node["node_kind"] == "task":
                    node["max_attempts"] = rng.randint(1, 3)
            reachable = {node["node_id"]: {node["node_id"]} for node in f.nodes}
            for edge in f.edges:
                reachable[edge["source_node_id"]].add(edge["target_node_id"])
            for via in reachable:
                for source in reachable:
                    if via in reachable[source]:
                        reachable[source].update(reachable[via])
            joins = [node["node_id"] for node in f.nodes if node["node_kind"] == "join"]
            p = start(*f.args())
            for _ in range(2 * f.graph["max_steps"] + 2):
                reserved_or_active = set(p.ready_node_ids + p.active_node_ids)
                live = reserved_or_active | set(p.queued_node_ids + p.waiting_node_ids)
                for join in joins:
                    if reachable[join] & reserved_or_active:
                        self.assertFalse({key for key in live - {join} if join in reachable[key]}, (i, join, p))
                if not reserved_or_active:
                    self.assertIn(p.status, ("completed", "failed"))
                    self.assertNotEqual(p.failure_reason, "join dependencies stalled")
                    break
                if p.ready_node_ids and (not p.active_node_ids or rng.choice((True, False))):
                    p = dispatch(p, rng.choice(p.ready_node_ids))
                else:
                    node = rng.choice(p.active_node_ids)
                    outcomes = ("success", "failure") if node in ("ver", "a", "b", "impl", "alpha") else ("success",)
                    p = advance(p, node, rng.choice(outcomes))
            else:
                self.fail(f"run {i} exceeded its step budget")

    def test_assignment_generation_is_per_node(self):
        p = settle(start(*diamond(cap=2).args()), "begin")
        p = dispatch(p, "alpha")
        with self.assertRaisesRegex(ValueError, "not eligible"):
            p.with_assignment_generation("alpha", 2, selection_evidence_reference=EVIDENCE)
        with self.assertRaisesRegex(ValueError, "newer"):
            p.with_assignment_generation("beta", 1, selection_evidence_reference=EVIDENCE)
        with self.assertRaisesRegex(ValueError, "selection evidence"):
            p.with_assignment_generation("beta", 2)
        changed = p.with_assignment_generation("beta", 2, selection_evidence_reference=EVIDENCE)
        self.assertEqual(dict(p.assignment_generations), {"alpha": 1, "beta": 1})
        self.assertEqual(dict(changed.assignment_generations), {"alpha": 1, "beta": 2})
        self.assertEqual(changed.ready_node_ids, ("beta",))
        self.assertEqual((changed.steps, changed.attempts), (p.steps, p.attempts))
        p = dispatch(advance(changed, "alpha", "success", assignment_generation=1), "beta")
        with self.assertRaisesRegex(ValueError, "stale .*assignment_generation"):
            advance(p, "beta", "success", assignment_generation=1)
        self.assertEqual(advance(p, "beta", "success", assignment_generation=2).ready_node_ids, ("join",))

    def test_no_reroute_for_started_team_tasks(self):
        f = diamond(cap=2)
        f.nodes[2]["max_attempts"] = 2
        p = settle(start(*f.args()), "begin")
        p = settle(p, "beta", "failure")
        self.assertIn("beta", p.ready_node_ids)
        with self.assertRaisesRegex(ValueError, "not eligible"):
            p.with_assignment_generation("beta", 2, selection_evidence_reference=EVIDENCE)


class PersistenceTests(unittest.TestCase):
    def round_trip(self, f, progress):
        record = progress.to_record()
        loaded = json.loads(json.dumps(record, sort_keys=True))
        work, definition, graph, nodes, edges, assignments, limits = f.args()
        restored = restore(work, definition, graph, nodes[::-1], edges[::-1], assignments[::-1], limits, loaded)
        self.assertEqual(restored, progress)
        self.assertEqual(restored.to_record(), record)
        self.assertEqual(digest(restored.to_record()), digest(record))
        loaded["ready_node_ids"].append("changed")
        self.assertEqual(restored.to_record(), record)
        return restored

    def test_continue_as_new_with_waiting_join_and_exhausted_back_edge(self):
        f = parallel_repair(bound=1, recover=True)
        p = start(*f.args())
        for node, outcome in (("begin", "success"), ("impl", "success"), ("other", "success"),
                              ("ver", "failure"), ("fix", "success"), ("ver", "failure")):
            p = settle(p, node, outcome)
        checkpoint = self.round_trip(f, dispatch(p, "fix"))
        self.assertEqual(checkpoint.waiting_node_ids, ("join",))
        self.assertEqual(checkpoint.active_node_ids, ("fix",))
        p = dispatch(p, "fix")
        for node, outcome in (("fix", "success"), ("gate", "success")):
            checkpoint = self.round_trip(f, settle(checkpoint, node, outcome))
            p = settle(p, node, outcome)
            self.assertEqual(checkpoint, p)
        self.assertEqual(checkpoint.status, "completed")

    def test_checkpoint_carries_current_generations_reservations_and_drains(self):
        f = diamond(cap=2, three=True, recover=True)
        p = settle(start(*f.args()), "begin")
        p = p.with_assignment_generation("alpha", 2, selection_evidence_reference=EVIDENCE)
        with self.assertRaisesRegex(ValueError, "generations"):
            restore(*f.args(), p.to_record())
        f.assignments[0].update(assignment_generation=2, executor_id="backup", selection_authority="limit_reroute",
                                selection_evidence_reference=EVIDENCE)
        p = self.round_trip(f, p)
        self.assertEqual(p.queued_node_ids, ("gamma",))
        p = settle(dispatch(p, "beta"), "alpha", "failure", assignment_generation=2)
        checkpoint = self.round_trip(f, p)
        self.assertEqual(checkpoint.reconcile_node_ids, ("beta",))
        self.assertEqual(checkpoint.waiting_node_ids, ("join",))
        self.assertEqual(advance(checkpoint, "beta", "success"), advance(p, "beta", "success"))
        for record in (dict(p.to_record(), version=1), dict(p.to_record(), active_node_ids=["unknown"]),
                       dict(p.to_record(), unrepaired_failed_node_ids=["begin"])):
            with self.assertRaisesRegex(ValueError, "invalid progress record"):
                restore(*f.args(), record)
        f.graph["max_steps"] += 1
        with self.assertRaisesRegex(ValueError, "graph binding mismatch"):
            restore(*f.args(), p.to_record())


if __name__ == "__main__":
    unittest.main()
