"""SQL implementations of the runtime's storage protocols."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from operatorx.agent.instructions import Instruction
from operatorx.agent.state import AgentState, ExecutionStatus
from operatorx.events import EventEnvelope
from operatorx.runtime.coordinator import TaskRecord
from operatorx.storage.database import Database
from operatorx.storage.schema import (
    ActionClaimRow,
    AuditRow,
    EventRow,
    InstructionRow,
    SessionRow,
    TaskRow,
)

Remember = Callable[[AgentState], Awaitable[None]]
_TERMINAL = [s.value for s in ExecutionStatus if s.terminal]


class SqlEventStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def append(self, event: EventEnvelope) -> None:
        async with self._db.begin() as session:
            session.add(EventRow(**event.model_dump(mode="python")))

    async def last_seq(self, session_id: str) -> int:
        async with self._db.read() as session:
            query = select(func.max(EventRow.seq)).where(EventRow.session_id == session_id)
            return await session.scalar(query) or 0

    async def read(
        self, session_id: str, after_seq: int = 0, task_id: str | None = None, limit: int = 1000
    ) -> list[EventEnvelope]:
        query = (
            select(EventRow)
            .where(EventRow.session_id == session_id, EventRow.seq > after_seq)
            .order_by(EventRow.seq)
            .limit(limit)
        )
        if task_id:
            query = query.where(EventRow.task_id == task_id)
        async with self._db.read() as session:
            rows = (await session.scalars(query)).all()
        fields = EventEnvelope.model_fields
        return [EventEnvelope(**{name: getattr(row, name) for name in fields}) for row in rows]


def _record(row: TaskRow) -> TaskRecord:
    return TaskRecord(**{name: getattr(row, name) for name in TaskRecord.model_fields})


class SqlTaskStore:
    """Tasks, instructions, sessions, and the audit log."""

    def __init__(self, database: Database, remember: Remember) -> None:
        self._db = database
        self._remember = remember

    # -- sessions ----------------------------------------------------------------------------

    async def create_session(self, session_id: str, profile: str | None) -> None:
        async with self._db.begin() as session:
            session.add(SessionRow(id=session_id, profile=profile))

    async def get_session(self, session_id: str) -> SessionRow | None:
        async with self._db.read() as session:
            return await session.get(SessionRow, session_id)

    async def delete_session(self, session_id: str) -> list[str]:
        """Delete a session with its trace and return the ids of its tasks."""
        async with self._db.begin() as session:
            tasks = await session.scalars(
                select(TaskRow.id).where(TaskRow.session_id == session_id)
            )
            ids = list(tasks)
            await session.execute(delete(SessionRow).where(SessionRow.id == session_id))
        return ids

    # -- tasks -------------------------------------------------------------------------------

    async def save_task(self, record: TaskRecord) -> None:
        async with self._db.begin() as session:
            await session.merge(TaskRow(**record.model_dump(mode="python")))

    async def get_task(self, task_id: str) -> TaskRecord | None:
        async with self._db.read() as session:
            row = await session.get(TaskRow, task_id)
            return _record(row) if row else None

    async def list_tasks(self, session_id: str) -> list[TaskRecord]:
        query = select(TaskRow).where(TaskRow.session_id == session_id)
        return await self._tasks(query)

    async def unfinished(self) -> list[TaskRecord]:
        return await self._tasks(select(TaskRow).where(TaskRow.status.not_in(_TERMINAL)))

    async def _tasks(self, query: Any) -> list[TaskRecord]:
        async with self._db.read() as session:
            rows = await session.scalars(query.order_by(TaskRow.created_at))
            return [_record(row) for row in rows]

    # -- instructions ------------------------------------------------------------------------

    async def save_instruction(self, task_id: str, instruction: Instruction) -> None:
        async with self._db.begin() as session:
            body = instruction.model_dump(mode="json")
            session.add(InstructionRow(task_id=task_id, seq=instruction.seq, body=body))

    async def instructions(self, task_id: str) -> list[Instruction]:
        query = (
            select(InstructionRow.body)
            .where(InstructionRow.task_id == task_id)
            .order_by(InstructionRow.seq)
        )
        async with self._db.read() as session:
            return [Instruction.model_validate(b) for b in await session.scalars(query)]

    async def record_outcome(self, state: AgentState) -> None:
        await self._remember(state)

    # -- audit -------------------------------------------------------------------------------

    async def audit(self, operation: str, subject: str, **detail: Any) -> None:
        async with self._db.begin() as session:
            session.add(AuditRow(operation=operation, subject=subject, detail=detail))


class SqlLedger:
    """Claims actions with a primary key, so the claim is atomic across processes."""

    def __init__(self, database: Database) -> None:
        self._db = database

    async def begin(self, task_id: str, action_id: str) -> bool:
        try:
            async with self._db.begin() as session:
                session.add(ActionClaimRow(task_id=task_id, action_id=action_id))
        except IntegrityError:
            return False
        return True
