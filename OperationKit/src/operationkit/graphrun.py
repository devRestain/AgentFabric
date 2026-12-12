"""Optional LangGraph interpreter for a validated work v3 plan.

Use the consumer's pinned Temporal/LangGraph environment and LangGraphPlugin
on both Worker and Replayer. The plugin supplies sandbox pass-through and
inline routers; runtime-built nodes execute in the Workflow, not Activities.
The Operation owns effects and their receipts, including uncertain effects.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass, field
from operator import or_
from typing import Annotated, Literal, TypedDict

from langgraph.errors import NodeCancelledError
from langgraph.graph import END, START, StateGraph
from temporalio.exceptions import ApplicationError

from .work import COMPILE_RULES_VERSION, RunBook, _GRAPHRUN_ENGINE

__all__ = ["compile_segment", "Segment", "NodeCall", "NodeOutcome", "Result"]


@dataclass(frozen=True)
class NodeCall:
    node_id: str
    handler_id: str
    handler_version: str | None
    attempt: int
    step: int
    _book: RunBook = field(repr=False, compare=False)

    @property
    def generation(self) -> int | None:
        return self._book.generations.get(self.node_id)

    def quiescing(self) -> bool:
        """True once this node must not begin or resume an effect."""
        return self._book.quiescing(self.node_id)

    def reroute(self, generation: int, evidence: dict) -> None:
        """Apply an Operation-admitted generation before dispatch."""
        self._book.generations.reroute(self.node_id, generation, evidence)

    def mark_started(self) -> None:
        """Fence assignment changes at dispatch, after preflight and stop checks.

        Call before launching effects if using reroutes; settlement otherwise
        infers dispatch for all outcomes except not_started.
        """
        self._book.mark_started(self.node_id)


@dataclass(frozen=True)
class NodeOutcome:
    outcome: Literal["success", "failure", "approved", "rejected", "unknown", "not_started"]
    generation: int | None = None
    stop: Exception | str | None = None


@dataclass(frozen=True)
class Result:
    _record: dict = field(repr=False)
    stop: Exception | str | None

    @property
    def active_node_ids(self) -> tuple[str, ...]:
        return tuple(self._record["active_node_ids"])

    def to_record(self) -> dict:
        return deepcopy(self._record)


class _State(TypedDict):
    nxt: Annotated[dict[str, list[str]], or_]


class Segment:
    def __init__(self, plan: dict, run_node: Callable[[NodeCall], Awaitable[NodeOutcome]], cap: int):
        self._book = RunBook(plan)
        self._run_node = run_node
        self._cap = asyncio.Semaphore(cap)
        self._started = False
        self._graph = self._build(plan["tree"])

    def halt(self, reason: Exception | str) -> None:
        """Stop new effects without cancelling siblings; the first stop wins."""
        self._book.halt(reason)

    async def run(self) -> Result:
        if self._started:
            raise ApplicationError("a GraphRun segment can run only once", non_retryable=True)
        self._started = True
        try:
            await self._graph.ainvoke({"nxt": {}}, config={"recursion_limit": self._book.plan["max_steps"] + 4})
        except NodeCancelledError as exc:
            # LangGraph translates a node's cancellation into an Exception.
            raise asyncio.CancelledError from exc
        except Exception as exc:
            raise ApplicationError(f"GraphRun interpreter error: {exc}", non_retryable=True) from exc
        self._book.finish()
        return Result(self._book.to_record(), self._book.stop)

    def mermaid(self) -> str:
        return self._graph.get_graph(xray=True).draw_mermaid()

    def _wrapper(self, node_id: str):
        book = self._book
        node = book.plan["nodes"][node_id]
        handler_id = node["handler_id"]

        async def invoke(_state: _State) -> dict:
            if node_id in book.stopped_joins:
                return {"nxt": {node_id: book.failed_barrier(node_id)}}
            if book.quiescing(node_id):
                return {"nxt": {node_id: []}}
            async with self._cap:
                new_visit = True
                # Retry inside this reservation of the semaphore, not at the
                # back of a ready queue. reserve() rechecks stop and budget.
                while (reservation := book.reserve(node_id, new_visit=new_visit)) is not None:
                    step, attempt = reservation
                    if handler_id is None:
                        targets = book.settle(node_id, "success")
                    else:
                        call = NodeCall(node_id, handler_id, node["handler_version"], attempt, step, book)
                        try:
                            outcome = await self._run_node(call)
                            targets = book.settle(node_id, outcome.outcome, generation=outcome.generation, stop=outcome.stop)
                        except Exception as exc:  # CancelledError must propagate
                            # A bare exception cannot prove no effect started.
                            # Do not let it cancel siblings or lose their receipts.
                            targets = book.settle(node_id, "unknown", stop=exc)
                    if targets is not None:
                        return {"nxt": {node_id: targets}}
                    new_visit = False
            return {"nxt": {node_id: []}}

        return invoke

    def _build(self, layer: dict):
        graph = StateGraph(_State)
        names = {node_id: f"n_{node_id}" for node_id in layer["nodes"]}
        exit_id = layer["exit"]
        if exit_id is not None:
            names[exit_id] = END
        graph.add_edge(START, names[layer["entry"]])
        nodes = self._book.plan["nodes"]
        for node_id in layer["nodes"]:
            name = names[node_id]
            graph.add_node(name, self._wrapper(node_id))
            fork = layer["forks"].get(node_id)
            branches = {}
            direct_join = None
            if fork:
                for branch in fork["branches"]:
                    if branch["entry"] == branch["exit"]:
                        # An empty branch has already arrived. Don't spend a
                        # LangGraph superstep on it without a GraphRun step.
                        direct_join = fork["join"]
                        continue
                    branch_name = f"br_{branch['edge_id']}"
                    branches[branch["entry"]] = branch_name
                    graph.add_node(branch_name, self._build(branch))
                    # Selected branches start in one superstep. Each subgraph
                    # drains independently; the parent advances once they all
                    # return. An unselected branch is not an AND-edge prerequisite.
                    graph.add_edge(branch_name, names[fork["join"]])
            routes = {target: branches[target] if target in branches else names[target]
                      for target in (edge["target"] for edge in nodes[node_id]["edges"])}

            def route(state: _State, node_id=node_id, routes=routes, direct_join=direct_join):
                targets = state["nxt"][node_id]
                return [routes[target] for target in targets if len(targets) == 1 or target != direct_join] or END

            graph.add_conditional_edges(name, route, sorted({END, *routes.values()}))
        return graph.compile(checkpointer=False)


def compile_segment(plan: dict, run_node: Callable[[NodeCall], Awaitable[NodeOutcome]], *, cap: int | None) -> Segment:
    """Build a fresh segment from validate_graph_v3's executable plan.

    run_node starts Activity/child handles outside its own coroutine and shields
    the await. It journals receipts and checks call.quiescing() before each new
    or resumed effect, including after usage waits. Return not_started only if
    the invocation did not dispatch; a bare Exception is conservatively unknown.
    cap=None uses the admitted cap; a consumer can lower but never raise it.
    """
    try:
        if (plan["engine_id"], plan["engine_version"]) != (_GRAPHRUN_ENGINE, COMPILE_RULES_VERSION):
            raise ValueError("requires an executable work v3 plan with matching compile rules")
        if cap is None:
            cap = plan["cap"]
        if type(cap) is not int or not 1 <= cap <= plan["cap"]:
            raise ValueError("cap must be within the admitted parallel cap")
        return Segment(deepcopy(plan), run_node, cap)
    except Exception as exc:
        raise ApplicationError(f"cannot compile GraphRun segment: {exc}", non_retryable=True) from exc
