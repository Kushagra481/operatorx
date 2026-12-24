"""Nodes where the user meets the task: safe points, instructions, waiting, and finishing."""

from __future__ import annotations

import time

from langgraph.runtime import Runtime
from langgraph.types import interrupt

from operatorx.agent.deps import AgentDeps
from operatorx.agent.instructions import Instruction, Intent
from operatorx.agent.reasoning.contracts import FinalInput
from operatorx.agent.state import AgentState, ExecutionStatus, UserWait, active_step
from operatorx.events import EventType
from operatorx.models import ModelError
from operatorx.shared.errors import BudgetExceeded
from operatorx.shared.ids import utcnow

_Status = ExecutionStatus


async def safe_point(state: AgentState, runtime: Runtime[AgentDeps]) -> AgentState:
    """The hub between steps: enforce budgets and pick up waiting instructions."""
    deps = runtime.context
    now = time.monotonic()
    running = not state["execution_status"].waiting
    elapsed = now - deps.last_tick if deps.last_tick is not None and running else 0.0
    deps.last_tick = now
    active = state["active_seconds"] + elapsed
    await deps.emit(EventType.METRICS_UPDATED, deps.metrics.snapshot().model_dump())
    await deps.mailbox.hold_released()
    update = AgentState(active_seconds=active, pending_user_instruction=deps.mailbox.peek())
    if active > deps.budgets.max_task_seconds:
        update |= _exhausted(f"the {deps.budgets.max_task_seconds}s time limit was reached")
    elif state["actions_taken"] >= deps.budgets.max_actions:
        update |= _exhausted(f"the limit of {deps.budgets.max_actions} actions was reached")
    return update


def _exhausted(reason: str) -> AgentState:
    return AgentState(execution_status=_Status.FAILED, stop_reason=reason)


async def handle_voice_instruction(state: AgentState, runtime: Runtime[AgentDeps]) -> AgentState:
    """Apply one instruction, whichever channel it came from. Every branch is deterministic."""
    deps, instruction = runtime.context, state["pending_user_instruction"]
    if instruction is None:
        return AgentState()
    deps.mailbox.acknowledge(instruction.seq)
    handled = [*state["handled_instructions"], instruction.seq][-200:]
    base = AgentState(pending_user_instruction=None, handled_instructions=handled)
    match instruction.intent:
        case Intent.CANCEL | Intent.EMERGENCY_STOP:
            reason = (
                "stopped by the user"
                if instruction.intent is Intent.EMERGENCY_STOP
                else "cancelled by the user"
            )
            return base | AgentState(
                execution_status=_Status.CANCELLED,
                stop_reason=reason,
                pending_action=None,
                pending_approval=None,
            )
        case Intent.PAUSE:
            return base | _pause(state, instruction)
        case Intent.RESUME:
            return base | await _resume(state, deps)
        case Intent.APPROVE | Intent.REJECT:
            return base | await _decide(state, instruction, deps)
        case Intent.MODIFY_GOAL:
            return base | await _modify(state, instruction, deps)
        case Intent.PROVIDE_INFORMATION:
            return base | await _inform(state, instruction, deps)
    return base  # Questions and new tasks are answered by the coordinator, not the graph.


def _pause(state: AgentState, instruction: Instruction) -> AgentState:
    update = AgentState(execution_status=_Status.PAUSED, observation_fresh=False)
    if state["pending_approval"] is None:
        update["pending_action"] = None
    if instruction.text:
        update["user_information"] = [*state["user_information"], instruction.text]
    return update


async def _resume(state: AgentState, deps: AgentDeps) -> AgentState:
    # "Yes" outranks "resume", so the approval may have been granted a moment ago.
    approval = state["pending_approval"]
    waiting_on_approval = approval is not None and not approval.granted
    if waiting_on_approval and state["execution_status"] is _Status.PAUSED:
        # The user may have changed the page while paused. Ask again with what it shows now.
        await _void_approval(state, deps)
        waiting_on_approval = False
        approval = None
    return AgentState(
        pending_approval=approval,
        pending_action=state["pending_action"] if approval else None,
        execution_status=_Status.AWAITING_APPROVAL if waiting_on_approval else _Status.RUNNING,
        waiting_for=None,
        observation_fresh=False,
        retry_count=0,
        tried=[],
    )


async def _decide(state: AgentState, instruction: Instruction, deps: AgentDeps) -> AgentState:
    """Apply an approval or rejection to the exact pending request, or ignore it."""
    approval = state["pending_approval"]
    matches = approval is not None and instruction.approval_id in (None, approval.id)
    if approval is None or not matches or approval.granted:
        return AgentState()
    approved = instruction.intent is Intent.APPROVE
    expired = approval.expires_at <= utcnow()
    await deps.emit(
        EventType.APPROVAL_RECEIVED,
        {
            "approval_id": approval.id,
            "decision": "approved" if approved else "rejected",
            "expired": expired,
            "source": instruction.source,
        },
        correlation_id=approval.id,
    )
    if approved:
        # An expired grant fails the later digest check and produces a fresh request.
        return AgentState(
            pending_approval=approval.model_copy(update={"granted": True}),
            execution_status=_Status.RUNNING,
            observation_fresh=False,
        )
    return AgentState(
        pending_approval=None,
        pending_action=None,
        execution_status=_Status.AWAITING_USER,
        waiting_for=UserWait(
            kind="declined",
            message="Okay, I won't do that. Tell me what to change, or cancel the task.",
        ),
    )


def _blocked_step(state: AgentState) -> str:
    """The step a reply is about, when the task had stopped to ask about one."""
    wait, step = state["waiting_for"], active_step(state)
    asked = wait is not None and wait.kind != "authentication"
    return step.description if asked and step else ""


async def _void_approval(state: AgentState, deps: AgentDeps) -> None:
    if approval := state["pending_approval"]:
        await deps.emit(
            EventType.APPROVAL_RECEIVED,
            {"approval_id": approval.id, "decision": "void"},
            correlation_id=approval.id,
        )


async def _modify(state: AgentState, instruction: Instruction, deps: AgentDeps) -> AgentState:
    """Record a correction. It outranks earlier instructions and voids any pending approval."""
    await _void_approval(state, deps)
    corrections = [*state["corrections"], instruction.text]
    goal = f"{state['original_goal']} (updated: {'; '.join(corrections)})"
    await deps.emit(
        EventType.TASK_GOAL_UPDATED,
        {"goal": goal, "correction": instruction.text},
        correlation_id=instruction.id,
    )
    paused = state["execution_status"] is _Status.PAUSED
    return AgentState(
        blocked_step=_blocked_step(state),
        corrections=corrections,
        new_corrections=[*state["new_corrections"], instruction.text],
        current_goal=goal,
        pending_action=None,
        pending_approval=None,
        waiting_for=None,
        failure=None,
        observation_fresh=False,
        retry_count=0,
        tried=[],
        visits={},
        execution_status=_Status.PAUSED if paused else _Status.RUNNING,
    )


async def _inform(state: AgentState, instruction: Instruction, deps: AgentDeps) -> AgentState:
    await _void_approval(state, deps)
    answering = state["execution_status"] is _Status.AWAITING_USER
    pending = (
        [*state["new_corrections"], instruction.text] if answering else state["new_corrections"]
    )
    paused = state["execution_status"] is _Status.PAUSED
    return AgentState(
        blocked_step=_blocked_step(state),
        user_information=[*state["user_information"], instruction.text],
        new_corrections=pending,
        pending_action=None,
        pending_approval=None,
        waiting_for=None,
        failure=None,
        observation_fresh=False,
        retry_count=0,
        tried=[],
        execution_status=_Status.PAUSED if paused else _Status.RUNNING,
    )


async def request_user_input(state: AgentState, runtime: Runtime[AgentDeps]) -> AgentState:
    """Tell the user why the task needs them."""
    wait = state["waiting_for"]
    if wait is not None:
        await runtime.context.emit(EventType.TASK_WAITING, wait.model_dump())
    return AgentState()


async def await_user(state: AgentState, runtime: Runtime[AgentDeps]) -> AgentState:
    """Suspend the graph durably. The resume value is only a wake-up; the mailbox has the content.

    LangGraph re-runs this node from the top on resume, so nothing may happen before interrupt().
    """
    interrupt({"status": state["execution_status"].value})
    return AgentState()


async def finalize_task(state: AgentState, runtime: Runtime[AgentDeps]) -> AgentState:
    """Settle the outcome. Success requires every remaining step to be verified.

    The actor announces the result once this state is stored.
    """
    deps, status = runtime.context, state["execution_status"]
    done = [s for s in state["plan"] if s.status == "done"]
    unfinished = [s.description for s in state["plan"] if s.status == "pending"]
    if not status.terminal:
        status = _Status.COMPLETED if done and not unfinished else _Status.FAILED
    reason = state["stop_reason"] or ("" if status is _Status.COMPLETED else "no verified steps")
    evidence = [f"{s.description} ({s.evidence})" for s in done]
    summary = _plain_summary(status, reason, evidence, unfinished)
    if status is _Status.COMPLETED:
        try:
            summary = await deps.reasoner.finalize(
                FinalInput(
                    goal=state["original_goal"],
                    corrections=state["corrections"],
                    completed=evidence,
                    unfinished=unfinished,
                    findings=state["findings"],
                    blockers=[],
                )
            )
        except (ModelError, BudgetExceeded) as exc:
            findings = "\n\n".join(state["findings"])
            summary = f"{summary}\n(Summary unavailable: {exc})\n{findings}"
    await deps.emit(EventType.METRICS_UPDATED, deps.metrics.snapshot().model_dump())
    return AgentState(
        execution_status=status,
        final_result=summary,
        stop_reason=reason,
        pending_action=None,
        pending_approval=None,
        waiting_for=None,
    )


def _plain_summary(
    status: ExecutionStatus, reason: str, evidence: list[str], unfinished: list[str]
) -> str:
    lines = [f"Task {status}" + (f": {reason}." if reason else ".")]
    if evidence:
        lines.append("Verified: " + "; ".join(evidence))
    if unfinished:
        lines.append("Not finished: " + "; ".join(unfinished))
    return "\n".join(lines)


def is_complete(state: AgentState) -> bool:
    return bool(state["plan"]) and active_step(state) is None
