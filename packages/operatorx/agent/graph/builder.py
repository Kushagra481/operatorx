"""Wires nodes into a supervisor graph with planning and execution subgraphs.

Routing functions read state only, so every transition can be tested without a browser or a model.
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from operatorx.agent import instructions, state
from operatorx.agent.deps import AgentDeps
from operatorx.agent.nodes import browser, interaction, recovery
from operatorx.agent.planning import create_plan, interpret_request, replan, retrieve_context
from operatorx.agent.state import AgentState, ExecutionStatus
from operatorx.browser import actions, observation
from operatorx.shared.errors import BudgetExceeded

Node = Callable[[AgentState, Runtime[AgentDeps]], Awaitable[AgentState]]
_Status = ExecutionStatus

#: Superstep ceiling per graph run, a backstop behind the action and time budgets.
RECURSION_LIMIT = 2000


def checkpoint_serializer() -> JsonPlusSerializer:
    """Serializer that revives only this project's state types from a checkpoint."""
    allowed = [
        (item.__module__, item.__name__)
        for module in (state, instructions, actions, observation)
        for item in vars(module).values()
        if isinstance(item, type) and item.__module__ == module.__name__
    ]
    return JsonPlusSerializer(allowed_msgpack_modules=allowed)


def bounded(node: Node) -> Node:
    """Turn an exhausted budget into an orderly failure from any node."""

    @functools.wraps(node)
    async def run(state: AgentState, runtime: Runtime[AgentDeps]) -> AgentState:
        try:
            return await node(state, runtime)
        except BudgetExceeded as exc:
            return AgentState(execution_status=_Status.FAILED, stop_reason=str(exc))

    return run


# -- routing ---------------------------------------------------------------------------------------


def route_safe_point(state: AgentState) -> str:
    status = state["execution_status"]
    if status.terminal:
        return "finalize_task"
    if state["pending_user_instruction"] is not None:
        return "handle_voice_instruction"
    if status.waiting:
        return "await_user"
    if state["new_corrections"] or not state["plan"]:
        return "replan"
    return "finalize_task" if interaction.is_complete(state) else "observe_browser"


def route_instruction(state: AgentState) -> str:
    if state["execution_status"].terminal:
        return "finalize_task"
    if state["execution_status"] is _Status.AWAITING_USER:
        return "request_user_input"  # Declining an approval leaves a question to announce.
    return "replan" if state["new_corrections"] else "safe_point"


def _route_exceptional(state: AgentState) -> str | None:
    """Outcomes every browser node can produce."""
    if state["execution_status"].terminal:
        return "finalize_task"
    if state["execution_status"] is _Status.AWAITING_USER:
        return "request_user_input"
    return "recover_from_failure" if state["failure"] else None


def route_observation(state: AgentState) -> str:
    return _route_exceptional(state) or "select_action"


def route_selection(state: AgentState) -> str:
    return _route_exceptional(state) or (
        "evaluate_policy" if state["pending_action"] else "safe_point"
    )


def route_policy(state: AgentState) -> str:
    return _route_exceptional(state) or (
        "request_user_approval"
        if state["pending_approval"]
        else "execution"
        if state["pending_action"]
        else "safe_point"
    )


def route_execution(state: AgentState) -> str:
    return _route_exceptional(state) or "safe_point"


def route_recovery(state: AgentState) -> str:
    if state["execution_status"].terminal:
        return "finalize_task"
    if state["execution_status"] is _Status.AWAITING_USER:
        return "request_user_input"
    return "replan" if state["failure"] else "safe_point"


def route_plan(state: AgentState) -> str:
    waiting = state["execution_status"] is _Status.AWAITING_USER
    return "request_user_input" if waiting else "safe_point"


# -- construction ----------------------------------------------------------------------------------


def _add(graph: StateGraph[Any, Any, Any, Any], *nodes: Node) -> None:
    for node in nodes:
        graph.add_node(node.__name__, bounded(node))  # type: ignore[arg-type]


def _planning() -> CompiledStateGraph[Any, Any, Any, Any]:
    graph = StateGraph(AgentState, context_schema=AgentDeps)
    _add(graph, interpret_request, retrieve_context, create_plan)
    graph.add_edge(START, "interpret_request")
    graph.add_edge("interpret_request", "retrieve_context")
    graph.add_edge("retrieve_context", "create_plan")
    graph.add_edge("create_plan", END)
    return graph.compile()


def _execution() -> CompiledStateGraph[Any, Any, Any, Any]:
    graph = StateGraph(AgentState, context_schema=AgentDeps)
    _add(graph, browser.execute_action, browser.detect_state_change, browser.verify_outcome)
    graph.add_edge(START, "execute_action")
    graph.add_edge("execute_action", "detect_state_change")
    graph.add_edge("detect_state_change", "verify_outcome")
    graph.add_edge("verify_outcome", END)
    return graph.compile()


def build_graph(
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Compile the supervisor graph."""
    graph = StateGraph(AgentState, context_schema=AgentDeps)
    graph.add_node("planning", _planning())
    graph.add_node("execution", _execution())
    _add(
        graph,
        interaction.safe_point,
        interaction.handle_voice_instruction,
        browser.observe_browser,
        browser.select_action,
        browser.evaluate_policy,
        browser.request_user_approval,
        recovery.recover_from_failure,
        replan,
        interaction.request_user_input,
        interaction.await_user,
        interaction.finalize_task,
    )
    exceptional = ["finalize_task", "request_user_input", "recover_from_failure"]
    graph.add_edge(START, "planning")
    graph.add_conditional_edges("planning", route_plan, ["request_user_input", "safe_point"])
    graph.add_conditional_edges(
        "safe_point",
        route_safe_point,
        ["finalize_task", "handle_voice_instruction", "await_user", "replan", "observe_browser"],
    )
    graph.add_conditional_edges(
        "handle_voice_instruction",
        route_instruction,
        ["finalize_task", "request_user_input", "replan", "safe_point"],
    )
    graph.add_conditional_edges(
        "observe_browser", route_observation, [*exceptional, "select_action"]
    )
    graph.add_conditional_edges(
        "select_action", route_selection, [*exceptional, "evaluate_policy", "safe_point"]
    )
    graph.add_conditional_edges(
        "evaluate_policy",
        route_policy,
        [*exceptional, "request_user_approval", "execution", "safe_point"],
    )
    graph.add_conditional_edges("execution", route_execution, [*exceptional, "safe_point"])
    graph.add_conditional_edges(
        "recover_from_failure",
        route_recovery,
        ["finalize_task", "request_user_input", "replan", "safe_point"],
    )
    graph.add_conditional_edges("replan", route_plan, ["request_user_input", "safe_point"])
    graph.add_edge("request_user_approval", "await_user")
    graph.add_edge("request_user_input", "await_user")
    graph.add_edge("await_user", "safe_point")
    graph.add_edge("finalize_task", END)
    return graph.compile(checkpointer=checkpointer)
