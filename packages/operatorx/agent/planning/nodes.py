"""Nodes that turn a goal, and later its corrections, into verifiable steps."""

from __future__ import annotations

from langgraph.runtime import Runtime

from operatorx.agent.deps import AgentDeps
from operatorx.agent.reasoning.contracts import PlanInput, PlanOutput
from operatorx.agent.state import (
    AgentState,
    ErrorRecord,
    ExecutionStatus,
    PlanStep,
    UserWait,
    user_named,
)
from operatorx.events import EventType
from operatorx.models import ModelError
from operatorx.shared.errors import TaskInterrupted


async def interpret_request(state: AgentState, runtime: Runtime[AgentDeps]) -> AgentState:
    """Normalise the request and announce the task."""
    goal = state["original_goal"].strip()
    await runtime.context.emit(EventType.TASK_STARTED, {"goal": goal})
    return AgentState(current_goal=goal, execution_status=ExecutionStatus.PLANNING)


async def retrieve_context(state: AgentState, runtime: Runtime[AgentDeps]) -> AgentState:
    """Fetch approved preferences and similar past tasks; most tasks retrieve nothing."""
    with runtime.context.metrics.timed("memory"):
        return AgentState(
            memory_references=await runtime.context.memory.recall(state["current_goal"])
        )


async def create_plan(state: AgentState, runtime: Runtime[AgentDeps]) -> AgentState:
    """Produce the initial plan."""
    return await _plan(state, runtime.context, failure="")


async def replan(state: AgentState, runtime: Runtime[AgentDeps]) -> AgentState:
    """Rebuild only the unfinished part of the plan. Completed steps are kept."""
    deps = runtime.context
    failure = state["failure"].message if state["failure"] else ""
    if failure:
        if state["replan_count"] >= deps.budgets.max_replans:
            return AgentState(
                execution_status=ExecutionStatus.AWAITING_USER,
                waiting_for=UserWait(kind="blocked", message=f"I'm stuck: {failure}"),
                failure=None,
            )
        deps.metrics.count("replans")
    update = await _plan(state, deps, failure=failure)
    if "plan" in update:
        update["replan_count"] = state["replan_count"] + bool(failure)
        update["failure"] = None
    return update


async def _plan(state: AgentState, deps: AgentDeps, failure: str) -> AgentState:
    done = [s for s in state["plan"] if s.status == "done"]
    remaining = [s for s in state["plan"] if s.status == "pending"]
    request = PlanInput(
        goal=state["original_goal"],
        corrections=state["corrections"],
        new_corrections=state["new_corrections"],
        completed=[s.description for s in done],
        remaining=[s.description for s in remaining],
        blocked_step=state["blocked_step"],
        failure=failure,
        user_information=state["user_information"],
        memory=state["memory_references"],
        secrets=deps.vault.describe(),
        files=[f"{f.file_id} {f.name}" for f in deps.vault.files()],
        observation=state["browser_observation"],
    )
    try:
        output = await deps.mailbox.interruptible(deps.reasoner.plan(request))
    except TaskInterrupted:
        # new_corrections stay queued, so the next planning pass still sees them.
        return AgentState()
    except ModelError as exc:
        return AgentState(
            execution_status=ExecutionStatus.AWAITING_USER,
            waiting_for=UserWait(kind="blocked", message=f"Planning failed: {exc}"),
            error_history=[
                *state["error_history"],
                ErrorRecord(step_id="", kind="model", message=str(exc)),
            ][-50:],
        )
    if not output.steps and (output.missing_information or not done):
        question = " ".join(output.missing_information) or "I couldn't turn that into a plan."
        return AgentState(
            execution_status=ExecutionStatus.AWAITING_USER,
            waiting_for=UserWait(kind="information", message=question),
        )
    return await _adopt(state, deps, done, remaining, output)


async def _adopt(
    state: AgentState,
    deps: AgentDeps,
    done: list[PlanStep],
    remaining: list[PlanStep],
    output: PlanOutput,
) -> AgentState:
    known = {s.description: s for s in remaining}
    steps = [
        known.get(planned.description)
        or PlanStep(
            description=planned.description,
            # Text nobody mentioned is a guess, and a wrong guess would fail a finished step.
            success_text=planned.success_text if user_named(state, planned.success_text) else None,
            irreversible=planned.irreversible,
        )
        for planned in output.steps
    ]
    plan = [*done, *steps]
    # Keep the record of failed strategies if replanning led straight back to the same step.
    same_step = bool(steps and remaining and steps[0].id == remaining[0].id)
    await emit_plan(deps, plan)
    paused = state["execution_status"] is ExecutionStatus.PAUSED
    return AgentState(
        plan=plan,
        new_corrections=[],
        blocked_step="",
        pending_action=None,
        observation_fresh=False,
        current_step=steps[0].description if steps else "",
        recovery_note="",
        tried=state["tried"] if same_step else [],
        execution_status=ExecutionStatus.PAUSED if paused else ExecutionStatus.RUNNING,
        waiting_for=None,
    )


async def emit_plan(deps: AgentDeps, plan: list[PlanStep]) -> None:
    await deps.emit(
        EventType.PLAN_UPDATED,
        {
            "steps": [
                s.model_dump(include={"id", "description", "status", "evidence", "irreversible"})
                for s in plan
            ]
        },
    )
