import asyncio
from collections import deque
from datetime import timedelta
from heapq import heappop, heappush
from importlib.metadata import version
from pathlib import Path
import random
import shutil
import unittest

from temporalio import activity, workflow
from temporalio.api.enums.v1 import EventType
from temporalio.client import WorkflowHistory
from temporalio.exceptions import ApplicationError
from temporalio.langgraph import LangGraphPlugin
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

with workflow.unsafe.imports_passed_through():
    from operationkit.graphrun import NodeOutcome, compile_segment
    from operationkit.work import advance, dispatch, start
    from test_work import EVIDENCE, diamond, repair_loop, sequential
    from test_work_v3 import build_graph, fixture, make_plan


@activity.defn
async def sibling_effect(node_id: str) -> str:
    return node_id


@workflow.defn
class GraphRunTestWorkflow:
    def __init__(self):
        self.segment = None

    @workflow.signal
    def halt(self, reason: str) -> None:
        self.segment.halt(reason)

    @workflow.run
    async def run(self, plan: dict, scripts: dict, durations: dict, options: dict) -> dict:
        script = {key: deque(value) for key, value in scripts.items()}
        t0 = workflow.now()
        started, finished = [], []
        running = peak = 0
        effect_started = asyncio.Event()

        def elapsed():
            return (workflow.now() - t0).total_seconds()

        async def run_node(call):
            nonlocal running, peak
            nid = call.node_id
            mode = script[nid].popleft() if script.get(nid) else "success"
            started.append([nid, elapsed(), call.step, call.attempt, call.handler_id])
            running += 1
            peak = max(peak, running)
            try:
                generation = None
                if options.get("reroute") == nid:
                    call.reroute(call.generation + 1, EVIDENCE)
                    generation = call.generation
                if options.get("sibling") == nid:
                    call.mark_started()
                    handle = workflow.start_activity(sibling_effect, nid, start_to_close_timeout=timedelta(seconds=20))
                    effect_started.set()
                    assert await asyncio.shield(handle) == nid
                if options.get("wait_for_sibling") == nid:
                    await effect_started.wait()
                if durations.get(nid):
                    await workflow.sleep(durations[nid])
                if mode == "raise":
                    raise RuntimeError("receipt unavailable")
                if mode == "stop":
                    return NodeOutcome("failure", stop=RuntimeError("director stop"))
                if mode == "halt":
                    self.halt("first signal")
                    self.halt("second signal")
                    return NodeOutcome("not_started")
                return NodeOutcome(mode, generation=generation)
            finally:
                running -= 1
                finished.append([nid, elapsed(), call.quiescing()])

        self.segment = compile_segment(plan, run_node, cap=options.get("cap"))
        result = await self.segment.run()
        return {"record": result.to_record(), "start": started, "finish": finished, "peak": peak,
                "stop": str(result.stop) if result.stop is not None else None, "active": list(result.active_node_ids),
                "mermaid": self.segment.mermaid() if options.get("mermaid") else None}


def attach_handlers(f):
    for node in f.nodes:
        node.update(handler_id=f"test.{node['node_id']}", handler_version="1.0.0")
    return f


def fork_chains(*, recover=False, cap=3):
    return fixture(dict(begin="start", alpha="task", alpha2="task", beta="task", beta2="task", join="join", end="terminal",
                        **({"recovery": "terminal"} if recover else {})),
                   [("begin", "alpha", "success"), ("begin", "beta", "success"), ("alpha", "alpha2", "success"),
                    ("beta", "beta2", "success"), ("alpha2", "join", "success"), ("beta2", "join", "success"),
                    ("join", "end", "success"), *([("join", "recovery", "failure")] if recover else [])], cap=cap)


def oracle(f, scripts, durations):
    scripts = {key: deque(value) for key, value in scripts.items()}
    pending, serial, time = [], 0, 0
    p = start(*f.args())
    while p.ready_node_ids or pending:
        for node_id in p.ready_node_ids:
            p = dispatch(p, node_id)
            heappush(pending, (time + durations.get(node_id, 0), serial, node_id))
            serial += 1
        time, _, node_id = heappop(pending)
        outcome = scripts[node_id].popleft() if scripts.get(node_id) else "success"
        p = advance(p, node_id, outcome)
    return p.to_record()


def random_graph(rng, index):
    # Generate both shared and distinct closing joins and back edges in branches.
    kinds = {"begin": "start", "end": "terminal"}
    links = []
    delays = {}

    def node(kind):
        nid = f"{kind}{len(kinds):02}"
        kinds[nid] = kind
        return nid

    def chain(entry, exit_id, depth):
        first = previous = node("task")
        links.append((entry, first, "success"))
        for _ in range(rng.randrange(1, 4)):
            current = node("task")
            links.append((previous, current, "success"))
            previous = current
        if rng.randrange(2):
            links.append((previous, first, "failure", rng.randrange(1, 4)))
        if depth and rng.randrange(2):
            join = exit_id if rng.randrange(2) else node("join")
            for _ in range(2):
                chain(previous, join, depth - 1)
            if join != exit_id:
                links.append((join, exit_id, "success"))
        else:
            links.append((previous, exit_id, "success"))
        delays[first] = (index + len(kinds)) % 13 + 1

    join = node("join")
    for _ in range(2):
        chain("begin", join, 2)
    links.append((join, "end", "success"))
    f = fixture(kinds, links, parallel=True)
    f.graph["max_steps"] = 256
    script = {}
    # Repairs remain within budget; controlled unhandled failures below use
    # separated finish times so FIFO vs immediate retries do not affect parity.
    for src, _, condition, *bound in links:
        if condition == "failure" and rng.randrange(2):
            script[src] = ["failure"] * rng.randint(1, bound[0]) + ["success"]
    return f, script, delays


class CompileTests(unittest.IsolatedAsyncioTestCase):
    async def test_compile_rejections_are_non_retryable(self):
        plan = make_plan(sequential())
        for candidate, cap in (({}, None), (plan, 0), (plan, 2), (dict(plan, tree={}), None),
                               (dict(plan, engine_version="2.0.0"), None)):
            with self.subTest(plan=candidate, cap=cap), self.assertRaises(ApplicationError) as ctx:
                compile_segment(candidate, None, cap=cap)
            self.assertTrue(ctx.exception.non_retryable)

    async def test_cancellation_is_not_a_node_outcome(self):
        async def cancel(_call):
            raise asyncio.CancelledError

        runner = compile_segment(make_plan(attach_handlers(sequential())), cancel, cap=None)
        with self.assertRaises(asyncio.CancelledError):
            await runner.run()


class ReplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_pinned_pair_golden_history(self):
        filename = f"history-lg-{version('langgraph')}-plugin-{version('temporalio-langgraph')}.json"
        history = WorkflowHistory.from_json("graphrun-golden", Path(__file__).with_name(filename).read_text())
        await Replayer(workflows=[GraphRunTestWorkflow], plugins=[LangGraphPlugin(graphs={})]).replay_workflow(history)


class TemporalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        binary = shutil.which("temporal-test-server")
        options = {"test_server_existing_path": binary} if binary else {}
        self.env = await self.enterAsyncContext(await WorkflowEnvironment.start_time_skipping(**options))
        self.plugin = LangGraphPlugin(graphs={})
        await self.enterAsyncContext(Worker(self.env.client, task_queue="graph-test", plugins=[self.plugin],
                                            workflows=[GraphRunTestWorkflow], activities=[sibling_effect]))
        self.index = 0

    async def scenario(self, f, scripts=None, durations=None, *, replay=True, **options):
        self.index += 1
        handle = await self.env.client.start_workflow(GraphRunTestWorkflow.run,
            args=[make_plan(attach_handlers(f)), scripts or {}, durations or {}, options],
            id=f"graphrun-{self.index}", task_queue="graph-test")
        result = await asyncio.wait_for(handle.result(), 25)
        history = await handle.fetch_history()
        if replay:
            await Replayer(workflows=[GraphRunTestWorkflow], plugins=[self.plugin]).replay_workflow(history)
        return result, history

    async def test_differential_v2_progress(self):
        sequential_retry = sequential()
        sequential_retry.nodes[1]["max_attempts"] = 3
        exhausted = repair_loop()
        exhausted.graph["max_steps"] = 6
        scenarios = [(sequential_retry, {"build": ["failure", "failure", "success"]}, {}),
                     (repair_loop(), {"check": ["failure"] * 5 + ["success"]}, {}),
                     (exhausted, {"check": ["failure"] * 40}, {}),
                     (repair_loop(), {"check": ["failure"] * 40}, {})]
        for recover in (False, True):
            scenarios.append((fork_chains(recover=recover), {"alpha": ["failure"]}, {"alpha": 2, "beta": 10}))
        rng = random.Random(143)
        scenarios += [random_graph(rng, index) for index in range(16)]
        keys = ("completed_node_ids", "failed_node_ids", "unrepaired_failed_node_ids", "active_node_ids", "started_tasks",
                "attempts", "traversals", "steps", "status", "terminal_node_id", "failure_reason", "assignment_generations")
        for i, (f, script, durations) in enumerate(scenarios):
            with self.subTest(index=i):
                actual, _ = await self.scenario(f, script, durations)
                expected = oracle(f, script, durations)
                self.assertEqual({key: actual["record"][key] for key in keys}, {key: expected[key] for key in keys})

    async def test_branch_successor_does_not_wait_for_slow_sibling(self):
        actual, _ = await self.scenario(fork_chains(), durations={"alpha": 20, "beta": 2}, mermaid=True)
        starts = {row[0]: row[1] for row in actual["start"]}
        finishes = {row[0]: row[1] for row in actual["finish"]}
        self.assertLess(starts["beta2"], finishes["alpha"])
        self.assertGreaterEqual(starts["join"], finishes["alpha2"])
        self.assertGreaterEqual(starts["join"], finishes["beta2"])
        self.assertIn("br_e00", actual["mermaid"])
        self.assertIn("n_join", actual["mermaid"])

    async def test_shared_join_stops_every_feeding_branch_and_cap_is_global(self):
        f = build_graph((-1, -1, 0, 0), (0, 0, 0, 0))
        actual, _ = await self.scenario(f, {"impl2": ["failure"]}, {"impl1": 20, "impl2": 2, "impl3": 10}, cap=3)
        started = {row[0] for row in actual["start"]}
        self.assertEqual(actual["peak"], 3)
        self.assertNotIn("review1", started)
        self.assertNotIn("review3", started)
        self.assertEqual(actual["record"]["failed_node_ids"], ["impl2"])
        self.assertNotIn("pf.join", actual["record"]["attempts"])
        # A sibling already waiting on cap also must not dispatch.
        actual, _ = await self.scenario(diamond(three=True), {"alpha": ["failure"]}, {"alpha": 1}, cap=1)
        self.assertEqual([row[0] for row in actual["start"]], ["begin", "alpha"])

    async def test_differential_v2_nested_join_without_failure_route(self):
        f = fixture(dict(begin="start", split="task", other="task", successor="task", a="task", b="task",
                         inner="join", outer="join", recover="terminal"),
                    [("begin", "split", "success"), ("begin", "other", "success"), ("split", "a", "success"),
                     ("split", "b", "success"), ("a", "inner", "success"), ("b", "inner", "success"),
                     ("inner", "outer", "success"), ("other", "successor", "success"), ("successor", "outer", "success"),
                     ("outer", "recover", "failure")], parallel=True)
        script, durations = {"a": ["failure"]}, {"a": 2, "b": 5, "other": 20}
        actual, _ = await self.scenario(f, script, durations)
        record = actual["record"]
        v2 = oracle(f, script, durations)
        self.assertEqual((v2["status"], v2["failure_reason"], v2["unrepaired_failed_node_ids"]),
                         ("failed", "a: node failed after max_attempts; join inner has no failure edge", ["a"]))

        # Expected divergence: v2 fails the GraphRun; v3 escalates to the outer
        # barrier and takes its failure edge, without repairing the branch failure.
        expected = {key: v2[key] for key in record}
        expected.update(status="completed", failure_reason=None, terminal_node_id="recover",
                        steps=v2["steps"] + 2,  # failed outer barrier and recovery node
                        completed_node_ids=sorted([*v2["completed_node_ids"], "recover"]),
                        failed_node_ids=["a", "outer"], unrepaired_failed_node_ids=["a", "outer"],
                        attempts=dict(v2["attempts"], recover=1))
        self.assertEqual(record, expected)
        for node_id in ("successor", "inner", "outer"):
            self.assertNotIn(node_id, record["attempts"])

    async def test_stop_modes_drain_sibling_effect_and_keep_first_stop(self):
        for mode, steps, active, reason in (
            ("unknown", 3, ["alpha"], "alpha: unknown"), ("not_started", 2, ["alpha"], "alpha: not_started"),
            ("raise", 3, ["alpha"], "receipt unavailable"), ("stop", 3, [], "director stop"),
            ("halt", 2, ["alpha"], "first signal"),
        ):
            with self.subTest(mode=mode):
                actual, history = await self.scenario(fork_chains(), {"alpha": [mode]}, sibling="beta", wait_for_sibling="alpha")
                self.assertEqual((actual["record"]["steps"], actual["active"], actual["stop"]), (steps, active, reason))
                self.assertEqual(actual["record"]["completed_node_ids"], ["begin", "beta"])
                self.assertEqual([row[2] for row in actual["finish"] if row[0] == "beta"], [True])
                events = [EventType.Name(event.event_type) for event in history.events if
                          EventType.Name(event.event_type).startswith("EVENT_TYPE_ACTIVITY_TASK_")]
                self.assertEqual(events, ["EVENT_TYPE_ACTIVITY_TASK_SCHEDULED", "EVENT_TYPE_ACTIVITY_TASK_STARTED",
                                          "EVENT_TYPE_ACTIVITY_TASK_COMPLETED"])

    async def test_bounded_branch_loop_runs_past_default_recursion_limit(self):
        f = fixture(dict(begin="start", fix="task", slow="task", check="task", join="join", end="terminal"),
                    [("begin", "fix", "success"), ("begin", "slow", "success"), ("fix", "check", "success"),
                     ("check", "fix", "failure", 40), ("check", "join", "success"), ("slow", "join", "success"),
                     ("join", "end", "success")], parallel=True)
        f.graph["max_steps"] = 120
        actual, _ = await self.scenario(f, {"check": ["failure"] * 40})
        self.assertEqual(actual["record"]["traversals"], {"e03": 40})
        self.assertEqual(actual["record"]["steps"], 86)
        self.assertEqual(actual["record"]["status"], "completed")
        self.assertEqual(actual["record"]["unrepaired_failed_node_ids"], [])

    async def test_retry_keeps_its_cap_slot(self):
        f = diamond()
        f.nodes[1]["max_attempts"] = 2
        actual, _ = await self.scenario(f, {"alpha": ["failure", "success"]}, {"alpha": 2}, cap=1)
        self.assertEqual([row[0] for row in actual["start"]], ["begin", "alpha", "alpha", "beta", "join", "end"])
        self.assertEqual(actual["record"]["failed_node_ids"], [])

    async def test_direct_branches_do_not_spend_extra_supersteps_or_bypass_the_barrier(self):
        kinds, links, scripts = {"begin": "start", "end": "terminal"}, [], {}
        previous = "begin"
        for i in range(8):
            fork, branch, join = f"fork{i}", f"branch{i}", f"join{i}"
            kinds.update({fork: "task", branch: "task", join: "join"})
            links += [(previous, fork, "success"), (fork, join, "always"),
                      (fork, branch, "success"), (branch, join, "success")]
            scripts[fork] = ["failure"] if i != 0 else ["success"]
            previous = join
        f = fixture(kinds, [*links, (previous, "end", "success")], parallel=True)
        f.graph["max_steps"] = 19
        actual, _ = await self.scenario(f, scripts, {"branch0": 5})
        starts = {row[0]: row[1] for row in actual["start"]}
        finishes = {row[0]: row[1] for row in actual["finish"]}
        self.assertGreaterEqual(starts["join0"], finishes["branch0"])
        self.assertEqual(starts.keys() & {f"branch{i}" for i in range(8)}, {"branch0"})
        self.assertEqual(actual["record"]["steps"], 19)
        self.assertEqual(actual["record"]["terminal_node_id"], "end")

    async def test_unselected_branches_do_not_block_the_join(self):
        f = diamond()
        actual, _ = await self.scenario(f, {"begin": ["failure"]})
        self.assertEqual([row[0] for row in actual["start"]], ["begin", "alpha", "join", "end"])
        self.assertEqual(actual["record"]["failed_node_ids"], ["begin"])

    async def test_handler_bearing_structural_nodes_and_reroute(self):
        f = fixture(dict(begin="start", task="task", join="join", gate="human_gate", end="terminal"),
                    [("begin", "task", "success"), ("task", "join", "success"),
                     ("join", "gate", "success"), ("gate", "end", "approved")], handlers={"gate": "owner.gate"})
        actual, _ = await self.scenario(f, {"gate": ["approved"]}, reroute="task")
        self.assertEqual([row[0] for row in actual["start"]], ["begin", "task", "join", "gate", "end"])
        self.assertEqual([row[2] for row in actual["start"]], [1, 2, 3, 4, 5])
        self.assertEqual(actual["record"]["assignment_generations"], {"task": 2})