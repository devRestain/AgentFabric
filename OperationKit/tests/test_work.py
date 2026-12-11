from dataclasses import FrozenInstanceError
import unittest

from operationkit.canonical import digest
from operationkit.work import Progress, advance, graph_digest, start, validate_graph


LIMITS = dict(max_graph_nodes=64, max_graph_edges=128, max_graph_steps=256,
              max_graph_attempts=5, max_graph_parallel_branches=8)
PIN = "sha256:" + "1" * 64
PROFILE = dict(role_id="builder", role_version="1.0.0", role_digest=PIN,
               capability_id="build", capability_version="1.0.0", capability_digest=PIN)
IDENTITY = dict(graph_id="example", graph_revision=1)


class Fixture:
    def __init__(self, kinds, links, *, parallel=False, cap=None):
        self.limits = LIMITS.copy()
        self.work = dict(owner_operation_id="owner", target_kind="team", team_id="team",
                         manager_executor_id="manager", allowed_executor_ids=["worker", "backup"],
                         allowed_profiles=[PROFILE], delegation_mode="manager_bounded", explicit_assignments=[],
                         work_spec_revision=1, spec_digest=PIN, acceptance_criteria=[{"criterion_id": "done"}],
                         execution_profile="bounded_parallel_graph" if parallel else "sequential_graph")
        if cap is not None:
            self.work["max_parallel_branches"] = cap
        self.nodes = [dict(IDENTITY, node_id=name, node_kind=kind, max_attempts=1,
                           **({"join_policy": "all"} if kind == "join" else {})) for name, kind in kinds.items()]
        self.edges = [dict(IDENTITY, edge_id=f"e{i:02}", source_node_id=src, target_node_id=dst, condition=condition,
                           **({"max_traversals": bound[0]} if bound else {}))
                      for i, (src, dst, condition, *bound) in enumerate(links)]
        self.graph = dict(IDENTITY, owner_operation_id="owner", start_node_id="begin", max_steps=30,
                          node_ids=list(kinds), edge_ids=[edge["edge_id"] for edge in self.edges])
        self.assignments = [dict(IDENTITY, **PROFILE, node_id=name, owner_operation_id="owner", work_run_id="run",
                                 work_spec_revision=1, work_spec_digest=PIN, assignment_generation=1,
                                 executor_id="worker", selection_authority="bounded_manager")
                            for name, kind in kinds.items() if kind == "task"]

    def args(self):
        self.graph["graph_digest"] = graph_digest(self.graph, self.nodes, self.edges)
        return self.work, self.graph, self.nodes, self.edges, self.assignments, self.limits

    def errors(self):
        return validate_graph(*self.args())

    def officer(self):
        del self.work["team_id"], self.work["manager_executor_id"]
        self.work.update(target_kind="officer", officer_executor_id="worker", delegation_mode="officer_direct")
        for item in self.assignments:
            item["selection_authority"] = "owner_officer"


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


class ValidationTests(unittest.TestCase):
    def test_valid_graphs_and_officer(self):
        officer = sequential()
        officer.officer()
        for f in (sequential(), officer, diamond(cap=2), diamond(cap=1, three=True), repair_loop()):
            self.assertEqual(f.errors(), [])

    def test_record_inventory_and_references(self):
        cases = (
            ("start_node_id", lambda f: f.graph.update(start_node_id="build")),
            ("unique start", lambda f: f.nodes[1].update(node_kind="start")),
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
        args[1]["graph_digest"] = PIN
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
        f = sequential()
        f.work["max_parallel_branches"] = 1
        self.assertIn("branch limit", "; ".join(f.errors()))
        f = diamond()
        f.officer()
        self.assertIn("officer requires sequential_graph", "; ".join(f.errors()))

    def test_fan_out_and_joins(self):
        cases = (
            ("fan-out", lambda f: f.work.update(execution_profile="sequential_graph")),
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
            ("allowed_executor_ids", lambda f: f.assignments[0].update(executor_id="stranger")),
            ("allowed_profiles", lambda f: f.assignments[0].update(role_version="2.0.0")),
            ("assignment graph_revision", lambda f: f.assignments[0].update(graph_revision=2)),
            ("assignment work_spec_digest", lambda f: f.assignments[0].update(work_spec_digest="other")),
            ("delegation_mode", lambda f: f.assignments[0].update(selection_authority="owner_officer")),
            ("delegation_mode", lambda f: f.work.update(delegation_mode="explicit_assignments")),
            ("WorkSpec pin", lambda f: f.assignments[0].update(selection_authority="explicit_user")),
            ("selection evidence", lambda f: f.assignments[0].update(selection_authority="limit_reroute")),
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
                                selection_evidence_reference={"artifact_id": "observation"})
        self.assertEqual(f.errors(), [])
        f.nodes[1]["criterion_ids"] = ["done"]
        f.work["explicit_assignments"] = [dict(PROFILE, node_id="build", executor_id="worker", criterion_ids=["done"])]
        self.assertIn("override", "; ".join(f.errors()))
        f.assignments[0].update(selection_authority="explicit_user", executor_id="worker")
        self.assertEqual(f.errors(), [])
        f.work.update(target_kind="team", team_id="team", manager_executor_id="manager", delegation_mode="explicit_assignments")
        del f.work["officer_executor_id"]
        self.assertEqual(f.errors(), [])
        f.nodes[1]["criterion_ids"] = []
        self.assertIn("declared task and criteria", "; ".join(f.errors()))
        f.work["explicit_assignments"][0]["node_id"] = "renamed"
        self.assertIn("renamed: explicit pin", "; ".join(f.errors()))

    def test_digest_stability_and_coverage(self):
        _, graph, nodes, edges, _, _ = diamond().args()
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
        build = advance(p, "begin", "success")
        self.assertEqual(advance(build, "build", "failure").status, "failed")
        end = advance(build, "build", "success")
        done = advance(end, "end", "success")
        self.assertEqual((done.status, done.terminal_node_id, done.steps), ("completed", "end", 3))
        self.assertEqual(done.completed_node_ids, {"begin", "build", "end"})
        self.assertEqual(done.ready_node_ids, ())
        self.assertEqual(p.active_node_ids, ("begin",))

    def test_fan_out_queue_all_join_and_global_cap(self):
        for use_work_cap in (True, False):
            f = diamond(cap=2 if use_work_cap else None, three=True)
            if not use_work_cap:
                f.limits["max_graph_parallel_branches"] = 2
            p = advance(start(*f.args()), "begin", "success")
            self.assertEqual(p.ready_node_ids, ("alpha", "beta"))
            self.assertEqual(p.queued_node_ids, ("gamma",))
            p = advance(p, "beta", "success")
            self.assertEqual(p.active_node_ids, ("alpha", "gamma"))
            self.assertEqual(p.ready_node_ids, ("gamma",))
            p = advance(p, "gamma", "success")
            self.assertEqual(p.ready_node_ids, ())
            p = advance(p, "alpha", "success")
            self.assertEqual(p.ready_node_ids, ("join",))
            self.assertEqual(advance(p, "join", "success").ready_node_ids, ("end",))

    def test_branch_failure_quiesces_siblings_then_follows_join_failure(self):
        for recover in (False, True):
            f = diamond(cap=2, three=True, recover=recover)
            f.nodes[1]["max_attempts"] = 2
            p = advance(start(*f.args()), "begin", "success")
            p = advance(p, "alpha", "failure")
            self.assertEqual(p.ready_node_ids, ("gamma",))  # FIFO: a first failure can retry.
            p = advance(p, "gamma", "success")
            self.assertEqual(p.ready_node_ids, ("alpha",))
            p = advance(p, "alpha", "failure")
            self.assertEqual(p.reconcile_node_ids, ("beta",))
            self.assertEqual(p.ready_node_ids, ())
            p = advance(p, "beta", "success")
            self.assertEqual(p.reconcile_node_ids, ())
            self.assertIn("beta", p.completed_node_ids)
            if recover:
                self.assertEqual(p.ready_node_ids, ("recovery",))
                self.assertEqual(advance(p, "recovery", "success").status, "completed")
            else:
                self.assertEqual(p.status, "failed")
                self.assertIn("join has no failure edge", p.failure_reason)
        f = diamond(cap=2, three=True, recover=True)
        p = advance(advance(start(*f.args()), "begin", "success"), "alpha", "failure")
        self.assertEqual(p.queued_node_ids, ())  # gamma never starts
        self.assertEqual(advance(p, "beta", "failure").ready_node_ids, ("recovery",))

    def test_repair_traversal_attempt_and_step_budgets(self):
        for bound in ("max_traversals", "max_attempts", "max_steps"):
            with self.subTest(bound=bound):
                f = repair_loop()
                if bound == "max_attempts":
                    f.nodes[1]["max_attempts"] = 2
                if bound == "max_steps":
                    f.graph["max_steps"] = 5
                p = advance(start(*f.args()), "begin", "success")
                while p.ready_node_ids:
                    node, = p.ready_node_ids
                    p = advance(p, node, "failure" if node == "check" else "success")
                self.assertEqual(p.status, "failed")
                self.assertIn(bound, p.failure_reason)
                self.assertEqual(dict(p.traversals), {"e03": 2})
                self.assertEqual(p.steps, 7 if bound == "max_traversals" else 5)
        p = advance(advance(start(*repair_loop().args()), "begin", "success"), "fix", "success")
        self.assertEqual(advance(p, "check", "success").ready_node_ids, ("end",))

    def test_nested_fan_out_and_branch_local_back_edge(self):
        f = Fixture(dict(begin="start", outer="task", split="task", inner="task", other="task",
                         inner_join="join", outer_join="join", end="terminal"),
                    [("begin", "outer", "success"), ("begin", "split", "success"), ("split", "inner", "always"),
                     ("split", "other", "always"), ("inner", "inner", "failure", 1), ("inner", "inner_join", "success"),
                     ("other", "inner_join", "success"), ("inner_join", "outer_join", "success"),
                     ("outer", "outer_join", "success"), ("outer_join", "end", "success")], parallel=True, cap=2)
        p = advance(start(*f.args()), "begin", "success")
        p = advance(p, "split", "success")
        self.assertEqual(p.queued_node_ids, ("other",))
        p = advance(p, "inner", "failure")
        self.assertEqual(p.queued_node_ids, ("inner",))
        p = advance(p, "other", "success")
        self.assertEqual(p.ready_node_ids, ())
        # The loop can be taken once, but max_attempts must also allow revisiting.
        self.assertEqual(p.status, "draining")
        self.assertEqual(p.reconcile_node_ids, ("outer",))
        self.assertEqual(advance(p, "outer", "success").status, "failed")
        f.nodes[3]["max_attempts"] = 2
        p = start(*f.args())
        for node, outcome in (("begin", "success"), ("split", "success"), ("inner", "failure"),
                              ("other", "success"), ("inner", "success"), ("inner_join", "success")):
            p = advance(p, node, outcome)
        self.assertEqual(p.active_node_ids, ("outer",))
        self.assertEqual(advance(p, "outer", "success").ready_node_ids, ("outer_join",))

    def test_exclusive_paths_merge_and_terminal_is_optional(self):
        f = Fixture(dict(begin="start", gate="human_gate", yes="task", no="task", tail="task"),
                    [("begin", "gate", "always"), ("gate", "yes", "approved"), ("gate", "no", "rejected"),
                     ("yes", "tail", "success"), ("no", "tail", "success")])
        gate = advance(start(*f.args()), "begin", "success")
        for outcome, chosen in (("approved", "yes"), ("rejected", "no")):
            p = advance(gate, "gate", outcome)
            self.assertEqual(p.ready_node_ids, (chosen,))
            p = advance(p, chosen, "success")
            self.assertEqual(p.ready_node_ids, ("tail",))
            p = advance(p, "tail", "success")
            self.assertEqual((p.status, p.terminal_node_id), ("completed", None))
        f.edges[1]["condition"] = "always"
        self.assertIn("ambiguous rejected", "; ".join(f.errors()))

    def test_always_matches_failure_and_dead_fan_out_edges_do_not_block_join(self):
        p = advance(start(*diamond().args()), "begin", "failure")
        self.assertEqual(p.ready_node_ids, ("alpha",))
        self.assertEqual(advance(p, "alpha", "success").ready_node_ids, ("join",))

    def test_join_waits_for_live_predecessors_and_ignores_dead_alternatives(self):
        f = Fixture(dict(begin="start", left="task", right="task", fix="task", exit="task", join="join"),
                    [("begin", "left", "success"), ("begin", "right", "success"), ("left", "join", "success"),
                     ("right", "fix", "failure"), ("right", "exit", "success"),
                     ("fix", "join", "success"), ("exit", "join", "success")], parallel=True)
        fork = advance(start(*f.args()), "begin", "success")
        p = advance(fork, "left", "success")
        self.assertEqual(p.ready_node_ids, ())
        self.assertEqual(advance(p, "right", "approved").ready_node_ids, ("join",))
        for outcome, chosen in (("success", "exit"), ("failure", "fix")):
            q = advance(p, "right", outcome)
            self.assertEqual(q.ready_node_ids, (chosen,))
            q = advance(q, chosen, "success")
            self.assertEqual(q.ready_node_ids, ("join",))
            self.assertEqual(advance(q, "join", "success").status, "completed")

    def test_partial_join_keeps_remaining_branches_active(self):
        f = Fixture(dict(begin="start", a="task", b="task", c="task", partial="join", all="join"),
                    [("begin", "a", "success"), ("begin", "b", "success"), ("begin", "c", "success"),
                     ("a", "partial", "success"), ("b", "partial", "success"),
                     ("partial", "all", "success"), ("c", "all", "success")], parallel=True)
        p = start(*f.args())
        for node in ("begin", "a", "b"):
            p = advance(p, node, "success")
        self.assertEqual(p.ready_node_ids, ("partial",))
        p = advance(p, "partial", "success")
        self.assertEqual(p.active_node_ids, ("c",))
        self.assertEqual(advance(p, "c", "success").ready_node_ids, ("all",))

    def test_assignment_generation_is_per_node(self):
        p = advance(start(*diamond(cap=1).args()), "begin", "success")
        with self.assertRaisesRegex(ValueError, "not eligible"):
            p.with_assignment_generation("alpha", 2)
        with self.assertRaisesRegex(ValueError, "newer"):
            p.with_assignment_generation("beta", 1)
        changed = p.with_assignment_generation("beta", 2)
        self.assertEqual(dict(p.assignment_generations), {"alpha": 1, "beta": 1})
        self.assertEqual(dict(changed.assignment_generations), {"alpha": 1, "beta": 2})
        self.assertEqual(changed.ready_node_ids, ())  # no second dispatch of alpha
        p = advance(changed, "alpha", "success", assignment_generation=1)
        self.assertEqual(p.ready_node_ids, ("beta",))
        with self.assertRaisesRegex(ValueError, "stale .*assignment_generation"):
            advance(p, "beta", "success", assignment_generation=1)
        self.assertEqual(advance(p, "beta", "success", assignment_generation=2).ready_node_ids, ("join",))

    def test_no_reroute_for_started_team_tasks_or_user_pins(self):
        f = diamond(cap=2)
        f.nodes[1]["criterion_ids"] = ["done"]
        f.work["explicit_assignments"] = [dict(PROFILE, node_id="alpha", executor_id="worker", criterion_ids=["done"])]
        f.assignments[0]["selection_authority"] = "explicit_user"
        p = start(*f.args())
        with self.assertRaisesRegex(ValueError, "not eligible"):
            p.with_assignment_generation("alpha", 2)
        p = advance(p, "begin", "success")
        p = advance(p, "beta", "success")
        with self.assertRaisesRegex(ValueError, "not eligible"):
            p.with_assignment_generation("beta", 2)


if __name__ == "__main__":
    unittest.main()
