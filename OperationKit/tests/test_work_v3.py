import json
import unittest
from itertools import product

from operationkit.work import COMPILE_RULES_VERSION, RunBook, validate_graph_v3
from test_work import ENGINE, EVIDENCE, Fixture, diamond, n_shape, parallel_repair, sequential


def fixture(kinds, links, *, start="begin", handlers=None, **options):
    f = Fixture(kinds, links, **options)
    f.graph.update(start_node_id=start)
    if handlers is not None:
        for node in f.nodes:
            if handler := handlers.get(node["node_id"]):
                node.update(handler_id=handler, handler_version="1.0.0")
    return f


def make_plan(f):
    errors, plan = validate_graph_v3(*f.args())
    if errors:
        raise AssertionError(errors)
    return plan


def build_graph(parents, rework):
    # ProductForge build_method.compile_graph: an implement/review pair per
    # task, optional local rework, one synthetic join and (for a forest) start.
    count = len(parents)
    kinds = {nid: "task" for i in range(count) for nid in (f"impl{i}", f"review{i}")}
    kinds.update({"pf.join": "join", "integrate": "task", "check": "decision"})
    handlers = {nid: f"productforge.{nid.rstrip('0123456789').replace('impl', 'implement')}"
                for nid in kinds if nid != "pf.join"}
    roots = [i for i, parent in enumerate(parents) if parent == -1]
    split = len(roots) > 1
    links = []
    if split:
        kinds["pf.start"] = "start"
        links += [("pf.start", f"impl{i}", "success") for i in roots]
    for i, parent in enumerate(parents):
        links.append((f"impl{i}", f"review{i}", "success"))
        if parent != -1:
            links.append((f"review{parent}", f"impl{i}", "success"))
        if i not in parents:
            links.append((f"review{i}", "pf.join", "success"))
        if rework[i]:
            links.append((f"review{i}", f"impl{i}", "failure", rework[i]))
    links += [("pf.join", "integrate", "success"), ("integrate", "check", "success")]
    return fixture(kinds, links, start="pf.start" if split else "impl0", handlers=handlers,
                   parallel=split or any(parents.count(i) > 1 for i in range(count)))


class ValidationTests(unittest.TestCase):
    def test_productforge_executor_independence_is_still_the_default(self):
        for explicit in (False, True):
            with self.subTest(explicit=explicit):
                f = build_graph((-1,), (0,))
                f.definition.update(manager_role="build.manager", evaluator_role="eval.officer")
                if explicit:
                    f.definition["evaluator_independence"] = "executor"
                make_plan(f)
                f.definition["evaluator_executor_id"] = f.definition["manager_executor_id"]
                self.assertEqual(validate_graph_v3(*f.args()), (
                    ["resolved definition requires an independent evaluator_executor_id"], None))
                f.definition["evaluator_executor_id"] = "worker"
                self.assertEqual(validate_graph_v3(*f.args()), (
                    [f"{node}: evaluator cannot execute a graph task" for node in ("impl0", "review0", "integrate")], None))

    def test_role_independence_allows_shared_executor(self):
        for target in ("team", "officer"):
            with self.subTest(target=target):
                f = sequential()
                if target == "officer":
                    f.officer()
                bound = "officer" if target == "officer" else "manager"
                sol = "pi.gpt-6-1-sol.high"
                f.definition.update(evaluator_independence="role", evaluator_role="eval.officer",
                                    evaluator_executor_id=sol)
                f.definition[f"{bound}_role"] = "builder" if target == "officer" else "thinking.manager"
                f.definition[f"{bound}_executor_id"] = sol
                f.definition["candidate_executors"][0]["executor_id"] = sol
                f.assignments[0]["executor_id"] = sol
                make_plan(f)
                f.definition[f"{bound}_role"] = f.definition["evaluator_role"]
                self.assertEqual(validate_graph_v3(*f.args()), (
                    ["resolved definition requires an independent evaluator_role"], None))

    def test_role_independence_forbids_evaluator_task_on_any_executor(self):
        for evaluator in ("worker", "evaluator"):
            with self.subTest(evaluator=evaluator):
                f = sequential()
                f.definition.update(evaluator_independence="role", manager_role="manager",
                                    evaluator_role="builder", evaluator_executor_id=evaluator)
                self.assertEqual(validate_graph_v3(*f.args()), (
                    ["build: evaluator role cannot execute a graph task"], None))

    def test_role_independence_collects_missing_or_invalid_identifiers(self):
        for target in ("team", "officer"):
            with self.subTest(target=target):
                f = sequential()
                if target == "officer":
                    f.officer()
                role_key = "officer_role" if target == "officer" else "manager_role"
                f.definition.update(evaluator_independence="role")
                errors = [f"resolved definition requires {role_key} to be an identifier",
                          "resolved definition requires evaluator_role to be an identifier"]
                self.assertEqual(validate_graph_v3(*f.args()), (errors, None))
                f.definition.update({role_key: "Not a Core identifier", "evaluator_role": "a" * 97})
                self.assertEqual(validate_graph_v3(*f.args()), (errors, None))
                f.definition.update({role_key: "builder", "evaluator_role": "eval.officer", "evaluator_executor_id": None})
                self.assertEqual(validate_graph_v3(*f.args()), (
                    ["resolved definition requires evaluator_executor_id to be an identifier"], None))

    def test_unknown_independence_mode_is_rejected(self):
        f = sequential()
        for mode in ("profile", None, []):
            with self.subTest(mode=mode):
                f.definition["evaluator_independence"] = mode
                self.assertEqual(validate_graph_v3(*f.args()), (
                    ["evaluator_independence must be executor or role"], None))

    def test_productforge_shapes(self):
        # BUILD: enumerate small rooted forests (chain, direct and nested fans,
        # shared join, one/multiple roots) with absent and both legal rework bounds.
        for size in range(1, 6):
            for parents in product(*(range(-1, i) for i in range(size))):
                for rework in ((0,) * size, tuple(1 + i % 2 for i in range(size))):
                    with self.subTest(parents=parents, rework=rework):
                        make_plan(build_graph(parents, rework))
        for parents in ((-1,) * 12, tuple(range(-1, 11)), (-1,) + tuple(i // 2 for i in range(11))):
            make_plan(build_graph(parents, (2,) * 12))
        # Outline: initial layout migration inserts a handler-bearing start;
        # continuation and ordinary runs both start at the write task.
        for migrate in (False, True):
            kinds = {"migrate": "start"} if migrate else {}
            kinds.update(write="task", commit="decision")
            path = list(kinds)
            plan = make_plan(fixture(kinds, [(a, b, "success") for a, b in zip(path, path[1:])],
                                     start=path[0], handlers={key: f"productforge.spec_outline_{key}" for key in path}))
            self.assertEqual(plan["tree"]["nodes"], path)
        # Cycle: 0 (degenerate join), 1 (sequential), or all legal fan widths.
        for count in range(62):
            features = {f"feature.f{i}": "task" for i in range(count)}
            kinds = {"prepare": "start", **features, "merge": "join", "snapshot": "decision"}
            links = ([("prepare", key, "success") for key in features] + [(key, "merge", "success") for key in features]
                     if features else [("prepare", "merge", "success")])
            plan = make_plan(fixture(kinds, [*links, ("merge", "snapshot", "success")], start="prepare", parallel=count > 1,
                                     handlers={key: ("productforge.spec_feature_loop" if key in features
                                                     else f"productforge.spec_cycle_{key}") for key in kinds}))
            self.assertEqual(plan["tree"]["nodes"], ["prepare", "merge", "snapshot"] if count != 1 else list(kinds))
            self.assertEqual(plan["nodes"]["merge"]["handler_id"], "productforge.spec_cycle_merge")

    def test_plan_is_detached_order_stable_and_shared_joins_are_explicit(self):
        f = build_graph((-1, -1, 0, 0), (1, 0, 2, 0))
        plan = make_plan(f)
        self.assertEqual(json.loads(json.dumps(plan)), plan)
        outer = plan["tree"]["forks"]["pf.start"]
        self.assertEqual(outer["join"], "pf.join")
        self.assertEqual(outer["branches"][0]["forks"]["review0"]["join"], "pf.join")
        self.assertEqual(plan["nodes"]["impl2"]["joins"], ["pf.join"])
        f.nodes.reverse()
        f.edges.reverse()
        f.assignments.reverse()
        self.assertEqual(make_plan(f), plan)
        f.nodes[0]["handler_id"] = "changed"
        self.assertNotEqual(make_plan(f), plan)

    def test_branches_may_use_local_repair_decisions_and_distinct_joins(self):
        f = parallel_repair()
        f.nodes[-1].update(handler_id="owner.gate")
        make_plan(f)
        f = fixture(dict(begin="start", split="task", separate="task", decision="decision", inner="task",
                         j="join", outer="join", end="terminal"),
                    [("begin", "split", "success"), ("begin", "separate", "success"), ("split", "decision", "success"),
                     ("split", "inner", "success"), ("decision", "j", "approved"), ("decision", "j", "rejected"),
                     ("inner", "j", "success"), ("j", "outer", "success"), ("separate", "outer", "success"),
                     ("outer", "end", "success")], parallel=True)
        self.assertEqual(make_plan(f)["nodes"]["decision"]["joins"], ["outer", "j"])

    def test_non_sp_and_invalid_records_have_exact_corrections(self):
        def error(f, *expected):
            self.assertEqual(validate_graph_v3(*f.args()), (list(expected), None))

        error(n_shape(), "begin: branches overlap before closing all-join join: c")
        f = diamond()
        f.edges[3]["target_node_id"] = "end"
        error(f, "begin: fan-out has no closing all-join covering every region node")
        f = parallel_repair(dead_end=True)
        f.nodes[-1]["handler_id"] = "owner.gate"
        error(f, "begin: fan-out has no closing all-join covering every region node", "fix: no path to closing all-join join")
        f = diamond()
        f.edges[-1].update(condition="failure", max_traversals=1, target_node_id="alpha")
        # Keep end reachable by a success edge while adding an escaping bound.
        f.edges.append(dict(f.edges[-1], edge_id="end", target_node_id="end", condition="success"))
        f.edges[-1].pop("max_traversals")
        f.graph["edge_ids"].append("end")
        error(f, "e04: back edge must loop within one branch or sequential part")
        f = fixture(dict(begin="start", split="task", extra="task", left="task", right="task", join="join"),
                    [("begin", "split", "success"), ("begin", "extra", "failure"), ("split", "left", "success"),
                     ("split", "right", "success"), ("left", "join", "success"), ("right", "join", "success"),
                     ("extra", "left", "success")], parallel=True)
        error(f, "e06: edge crosses a branch boundary (extra -> left)")
        f = sequential()
        f.assignments.clear()
        error(f, "build: task must have exactly one current assignment")
        f = parallel_repair()
        error(f, "gate: human_gate requires an Operation handler")
        f = diamond(cap=1)
        error(f, "begin: ambiguous success edges; fan-out requires always/success on a bounded-parallel start or task")

    def test_engine_version_and_digest_fences(self):
        f = sequential()
        f.graph["engine_version"] = "2.0.0"
        self.assertEqual(validate_graph_v3(*f.args()), (["work v3 engine_version must be 1.0.0"], None))
        f.graph.update(engine_id="agentfabric.core.deterministic_graph", engine_version=COMPILE_RULES_VERSION)
        self.assertEqual(validate_graph_v3(*f.args()), ([f"work v3 engine_id must be {ENGINE}"], None))
        errors, plan = validate_graph_v3(*f.args(), executing=False)
        self.assertEqual(errors, [])
        self.assertEqual(plan["engine_id"], f.graph["engine_id"])
        f.graph["engine_id"] = ENGINE
        args = f.args()
        f.graph["graph_digest"] = "wrong"
        self.assertEqual(validate_graph_v3(*args), (["GraphSpec graph_digest does not match its graph payload"], None))


class BookTests(unittest.TestCase):
    def test_exhausted_rejection_back_edge_takes_failure_route(self):
        f = fixture(dict(begin="start", build="task", check="decision", recovery="terminal"),
                    [("begin", "build", "success"), ("build", "check", "success"),
                     ("check", "build", "rejected", 1), ("check", "recovery", "failure")])
        book = RunBook(make_plan(f))
        for node, outcome, target in (("begin", "success", "build"), ("build", "success", "check"),
                                      ("check", "rejected", "build"), ("build", "success", "check"),
                                      ("check", "rejected", "recovery")):
            book.reserve(node, new_visit=True)
            self.assertEqual(book.settle(node, outcome), [target])
        record = book.to_record()
        self.assertEqual(record["traversals"], {f.edges[2]["edge_id"]: 1})
        self.assertEqual(record["failed_node_ids"], ["check"])
        self.assertIsNone(record["failure_reason"])

    def test_reroute_eligibility_and_fencing(self):
        for officer in (False, True):
            with self.subTest(officer=officer):
                f = sequential()
                f.nodes[1]["max_attempts"] = 2
                if officer:
                    f.officer()
                book = RunBook(make_plan(f))
                book.generations.reroute("build", 2, EVIDENCE)
                with self.assertRaisesRegex(ValueError, "stale or unexpected assignment_generation"):
                    book.generations.fence("build", 1)
                with self.assertRaisesRegex(ValueError, "requires selection evidence"):
                    book.generations.reroute("build", 3, {})
                self.assertEqual(book.reserve("build", new_visit=True), (1, 1))
                book.mark_started("build")
                with self.assertRaisesRegex(ValueError, "not eligible"):
                    book.generations.reroute("build", 3, EVIDENCE)
                self.assertIsNone(book.settle("build", "failure", generation=2))
                with self.assertRaisesRegex(ValueError, "not eligible"):
                    book.generations.reroute("build", 3, EVIDENCE)
                self.assertEqual(book.reserve("build", new_visit=False), (2, 2))
                if officer:
                    book.generations.reroute("build", 3, EVIDENCE)
                else:
                    with self.assertRaisesRegex(ValueError, "not eligible"):
                        book.generations.reroute("build", 3, EVIDENCE)
                self.assertEqual(book.settle("build", "success", generation=3 if officer else 2), ["end"])
                self.assertEqual(book.to_record()["started_tasks"], ["build"])

    def test_not_started_refunds_step_but_does_not_erase_sibling_dispatch(self):
        book = RunBook(make_plan(diamond()))
        self.assertEqual(book.reserve("alpha", new_visit=True), (1, 1))
        self.assertEqual(book.reserve("beta", new_visit=True), (2, 1))
        book.mark_started("beta")
        book.settle("alpha", "not_started", stop="preflight failed")
        self.assertTrue(book.quiescing("beta"))
        self.assertEqual(book.settle("beta", "success"), [])
        book.halt("later")
        book.finish()
        record = book.to_record()
        self.assertEqual(book.stop, "preflight failed")
        self.assertEqual((record["steps"], record["attempts"], record["active_node_ids"]), (1, {"beta": 1}, ["alpha"]))
        self.assertEqual((record["started_tasks"], record["completed_node_ids"]), (["beta"], ["beta"]))
