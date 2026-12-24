"""Task lifecycle endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, status
from operatorx.agent.instructions import Instruction, Intent
from operatorx.runtime.coordinator import TaskRecord
from operatorx.shared.errors import Conflict

from operatorx_api.deps import ServicesDep
from operatorx_api.schemas import (
    Cancel,
    Decision,
    EventPage,
    Message,
    MessageResult,
    Reason,
    TaskCreate,
    TaskView,
)
from operatorx_api.services import Services

router = APIRouter(prefix="/tasks", tags=["tasks"])


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_task(body: TaskCreate, services: ServicesDep) -> TaskRecord:
    """Start a task, or queue it behind the session's current one."""
    live = await services.sessions.get(body.session_id)
    return await live.coordinator.create_task(body.goal)


@router.get("/{task_id}")
async def get_task(task_id: str, services: ServicesDep) -> TaskView:
    record = await services.sessions.record(task_id)
    view = TaskView(**record.model_dump())
    live = services.sessions.peek(record.session_id)
    actor = live.coordinator.find(task_id) if live else None
    if actor is None:
        return view
    state = actor.state
    return view.model_copy(
        update={
            "status": state["execution_status"],
            "result": state["final_result"],
            "plan": state["plan"],
            "pending_approval": state["pending_approval"],
            "waiting_for": state["waiting_for"],
            "metrics": actor.deps.metrics.snapshot(),
        }
    )


async def _instruct(services: Services, task_id: str, instruction: Instruction) -> None:
    live = await services.sessions.for_task(task_id)
    await live.coordinator.instruct(task_id, instruction)


@router.post("/{task_id}/pause", status_code=status.HTTP_202_ACCEPTED)
async def pause(task_id: str, body: Reason, services: ServicesDep) -> None:
    """Stop at the next safe point and wait. The browser and its page stay open."""
    await _instruct(services, task_id, Instruction(intent=Intent.PAUSE, text=body.reason))


@router.post("/{task_id}/resume", status_code=status.HTTP_202_ACCEPTED)
async def resume(task_id: str, services: ServicesDep) -> None:
    await _instruct(services, task_id, Instruction(intent=Intent.RESUME))


@router.post("/{task_id}/cancel", status_code=status.HTTP_202_ACCEPTED)
async def cancel(task_id: str, body: Cancel, services: ServicesDep) -> None:
    intent = Intent.EMERGENCY_STOP if body.immediate else Intent.CANCEL
    await _instruct(services, task_id, Instruction(intent=intent))
    if body.immediate:
        await services.tasks.audit("task.emergency_stop", task_id)


@router.post("/{task_id}/approve", status_code=status.HTTP_202_ACCEPTED)
async def approve(task_id: str, body: Decision, services: ServicesDep) -> None:
    """Decide one pending approval. A stale or replaced approval id is refused."""
    live = await services.sessions.for_task(task_id)
    pending = live.coordinator.actor(task_id).state["pending_approval"]
    if pending is None or pending.granted or pending.id != body.approval_id:
        raise Conflict("this approval is no longer pending; review the current request")
    intent = Intent.APPROVE if body.decision == "approve" else Intent.REJECT
    await services.tasks.audit(
        f"approval.{body.decision}",
        task_id,
        approval_id=pending.id,
        digest=pending.digest,
        summary=services.bus.redactor.text(pending.summary),
    )
    await live.coordinator.instruct(
        task_id, Instruction(intent=intent, approval_id=body.approval_id)
    )


@router.post("/{task_id}/instructions", status_code=status.HTTP_202_ACCEPTED)
async def instruct(task_id: str, body: Message, services: ServicesDep) -> MessageResult:
    """Say something about a running task. The intent is classified, as it is for speech."""
    live = await services.sessions.for_task(task_id)
    live.coordinator.actor(task_id)  # Raises when this is not the session's current task.
    return MessageResult(intent=await live.coordinator.say(body.text, "api"))


@router.get("/{task_id}/events")
async def events(
    task_id: str,
    services: ServicesDep,
    after_seq: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> EventPage:
    """Read the stored execution trace in order."""
    record = await services.sessions.record(task_id)
    found = await services.bus.store.read(
        record.session_id, after_seq=after_seq, task_id=task_id, limit=limit + 1
    )
    page = found[:limit]
    return EventPage(
        events=page,
        next_after=(page[-1].seq or after_seq) if page else after_seq,
        more=len(found) > limit,
    )
