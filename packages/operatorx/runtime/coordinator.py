"""Session-level traffic control between the user (voice or text) and task actors."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from operatorx.agent.instructions import Classification, Instruction, Intent, classify
from operatorx.agent.reasoning.contracts import AnswerInput, IntentInput
from operatorx.agent.state import AgentState, ExecutionStatus, active_step
from operatorx.events import EventBus, EventType
from operatorx.models import ModelError
from operatorx.runtime.actor import TaskActor
from operatorx.shared.errors import BudgetExceeded, Conflict
from operatorx.shared.ids import new_id, utcnow

log = logging.getLogger(__name__)
Source = Literal["voice", "text", "api"]


class TaskRecord(BaseModel):
    """Durable summary of a task, separate from its checkpoint."""

    id: str
    session_id: str
    goal: str
    status: ExecutionStatus = ExecutionStatus.PENDING
    result: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class TaskStore(Protocol):
    async def save_task(self, record: TaskRecord) -> None: ...

    async def get_task(self, task_id: str) -> TaskRecord | None: ...

    async def save_instruction(self, task_id: str, instruction: Instruction) -> None: ...

    async def instructions(self, task_id: str) -> list[Instruction]: ...

    async def record_outcome(self, state: AgentState) -> None: ...


class MemoryTaskStore:
    """In-process store for tests and benchmarks."""

    def __init__(self) -> None:
        self.tasks: dict[str, TaskRecord] = {}
        self._instructions: dict[str, list[Instruction]] = {}

    async def save_task(self, record: TaskRecord) -> None:
        self.tasks[record.id] = record.model_copy()

    async def get_task(self, task_id: str) -> TaskRecord | None:
        return self.tasks.get(task_id)

    async def save_instruction(self, task_id: str, instruction: Instruction) -> None:
        self._instructions.setdefault(task_id, []).append(instruction)

    async def instructions(self, task_id: str) -> list[Instruction]:
        return self._instructions.get(task_id, [])

    async def record_outcome(self, state: AgentState) -> None:
        return None


TaskFactory = Callable[[str, str, str], Awaitable[TaskActor]]
Speaker = Callable[[str], None]

_ACKS = {
    Intent.MODIFY_GOAL: "Got it, changing course.",
    Intent.PAUSE: "Paused.",
    Intent.RESUME: "Carrying on.",
    Intent.CANCEL: "Okay, cancelling.",
    Intent.EMERGENCY_STOP: "Stopped.",
    Intent.APPROVE: "Going ahead.",
    Intent.REJECT: "Okay, I won't.",
    Intent.PROVIDE_INFORMATION: "Thanks.",
}


class SessionCoordinator:
    """Routes utterances. One task runs at a time per session; further tasks queue."""

    def __init__(
        self,
        session_id: str,
        bus: EventBus,
        store: TaskStore,
        factory: TaskFactory,
        speak: Speaker = lambda text: None,
    ) -> None:
        self.session_id = session_id
        self.bus = bus
        self.speak = speak
        self._store = store
        self._factory = factory
        self._actor: TaskActor | None = None
        self._queue: deque[TaskRecord] = deque()
        self._supervisor: asyncio.Task[None] | None = None
        #: Short-lived conversation, kept apart from the execution trace.
        self._conversation: deque[str] = deque(maxlen=20)
        self._lock = asyncio.Lock()

    # -- tasks -------------------------------------------------------------------------------

    @property
    def active(self) -> TaskActor | None:
        actor = self._actor
        return actor if actor and not actor.status.terminal else None

    def actor(self, task_id: str) -> TaskActor:
        actor = self.find(task_id)
        if actor is None:
            raise Conflict(f"task {task_id} is not the session's current task")
        return actor

    def find(self, task_id: str) -> TaskActor | None:
        """The session's current or most recent task, if it is the one asked for."""
        return self._actor if self._actor and self._actor.task_id == task_id else None

    async def create_task(self, goal: str, task_id: str | None = None) -> TaskRecord:
        record = TaskRecord(id=task_id or new_id("task"), session_id=self.session_id, goal=goal)
        async with self._lock:
            await self._store.save_task(record)
            queued = self.active is not None
            await self._emit(EventType.TASK_CREATED, record.id, {"goal": goal, "queued": queued})
            if queued:
                self._queue.append(record)
            else:
                await self._launch(record)
        return record

    async def restore(self, record: TaskRecord) -> bool:
        """Continue a task after a process restart. False when this session already has it."""
        async with self._lock:
            running = self._actor is not None and self._actor.task_id == record.id
            if running or any(queued.id == record.id for queued in self._queue):
                return False
            if self.active is not None:
                self._queue.append(record)
            else:
                await self._launch(record, resume=True)
            return True

    async def _launch(self, record: TaskRecord, *, resume: bool = False) -> TaskActor:
        actor = await self._factory(record.id, self.session_id, record.goal)
        for instruction in await self._store.instructions(record.id) if resume else []:
            actor.deps.mailbox.put(instruction)
        self._actor = actor
        record.status = ExecutionStatus.RUNNING
        await self._store.save_task(record)
        actor.start(resume=resume)
        self._supervisor = asyncio.create_task(self._supervise(actor, record))
        return actor

    async def _supervise(self, actor: TaskActor, record: TaskRecord) -> None:
        state = await actor.wait()
        if not state["execution_status"].terminal:
            return  # Suspended for shutdown; the checkpoint stays resumable.
        record.status, record.result = state["execution_status"], state["final_result"]
        record.updated_at = utcnow()
        await self._store.save_task(record)
        await self._store.record_outcome(state)
        async with self._lock:
            if self._queue and self._actor is actor:
                # Resuming a task without a checkpoint simply starts it.
                await self._launch(self._queue.popleft(), resume=True)

    # -- instructions ------------------------------------------------------------------------

    async def say(self, text: str, source: Source = "text") -> Intent:
        """Handle anything the user says or types. Never waits for the browser."""
        started = time.perf_counter()
        await self._message("user", text, source)
        actor = self.active
        awaiting = actor.awaiting if actor else ""
        guess = classify(text, active=actor is not None, awaiting=awaiting)
        if guess is None and actor is not None:
            guess = await self._classify_with_model(actor, text, awaiting)
        if guess is None:
            guess = Classification(intent=Intent.NEW_TASK, text=text)
        intent = guess.intent
        if actor is None and intent is not Intent.NEW_TASK:
            await self.reply("Nothing is running right now. What would you like me to do?")
        elif intent is Intent.NEW_TASK:
            busy = actor is not None
            await self.create_task(text)
            await self.reply("I'll do that next." if busy else "On it.")
        elif intent is Intent.QUESTION and actor is not None:
            await self.reply(await self._answer(actor, text))
        elif actor is not None:
            # Bind a bare "yes" to the request the user was looking at, not to a later one.
            pending = actor.state["pending_approval"]
            await self.instruct(
                actor.task_id,
                Instruction(
                    intent=intent,
                    text=guess.text,
                    source=source,
                    approval_id=pending.id if pending else None,
                ),
            )
            waiting = intent is Intent.PAUSE and bool(guess.text)
            await self.reply("Paused. What should I use instead?" if waiting else _ACKS[intent])
            actor.deps.metrics.observe("instruction_ack", (time.perf_counter() - started) * 1000)
        return intent

    async def instruct(self, task_id: str, instruction: Instruction) -> Instruction:
        """Deliver a classified instruction to a task."""
        if instruction.intent in (Intent.CANCEL, Intent.EMERGENCY_STOP) and (
            await self._cancel_queued(task_id)
        ):
            return instruction
        actor = self.actor(task_id)
        if actor.status.terminal:
            raise Conflict(f"task is already {actor.status}")
        if instruction.intent is Intent.EMERGENCY_STOP:
            stored = await actor.emergency_stop(instruction)
        else:
            # Gate first, persist second: stopping must not wait for the database.
            stored = actor.submit(instruction)
        await self._store.save_instruction(task_id, stored)
        await self._emit(
            EventType.INSTRUCTION_RECEIVED,
            task_id,
            {
                "intent": instruction.intent,
                "text": instruction.text,
                "source": instruction.source,
            },
            instruction.id,
        )
        return stored

    async def _cancel_queued(self, task_id: str) -> bool:
        """Drop a task that has not started yet."""
        async with self._lock:
            record = next((r for r in self._queue if r.id == task_id), None)
            if record is None:
                return False
            self._queue.remove(record)
            record.status, record.result = ExecutionStatus.CANCELLED, "Cancelled before it started."
            record.updated_at = utcnow()
            await self._store.save_task(record)
        await self._emit(
            EventType.TASK_CANCELLED,
            task_id,
            {"result": record.result, "reason": "cancelled by the user", "unfinished": []},
        )
        return True

    def hold(self) -> None:
        """Provisionally block mutations while the user is still speaking a stop phrase."""
        if actor := self.active:
            actor.deps.mailbox.hold()

    def release_hold(self) -> None:
        if actor := self.active:
            actor.deps.mailbox.release()

    async def _classify_with_model(
        self, actor: TaskActor, text: str, awaiting: str
    ) -> Classification | None:
        try:
            intent = await actor.deps.reasoner.classify(
                IntentInput(
                    utterance=text, current_goal=actor.state["current_goal"], awaiting=awaiting
                )
            )
        except (ModelError, BudgetExceeded):
            return Classification(intent=Intent.QUESTION, text=text, certain=False)
        if intent is Intent.APPROVE and awaiting != "approval":
            intent = Intent.QUESTION
        return Classification(intent=intent, text=text, certain=False)

    async def _answer(self, actor: TaskActor, question: str) -> str:
        state, step = actor.state, active_step(actor.state)
        remaining = [s.description for s in state["plan"] if s.status == "pending"]
        try:
            return await actor.deps.reasoner.answer(
                AnswerInput(
                    question=question,
                    goal=state["current_goal"],
                    status=state["execution_status"].value,
                    current_step=step.description if step else "",
                    completed=state["completed_steps"],
                    remaining=remaining,
                    conversation=list(self._conversation),
                    findings=state["findings"][-3:],
                )
            )
        except (ModelError, BudgetExceeded):
            where = f"I'm on: {step.description}." if step else f"The task is {actor.status}."
            return f"{where} I can't give more detail right now."

    # -- conversation ------------------------------------------------------------------------

    async def reply(self, text: str) -> None:
        """Say something to the user. Speech is queued, never awaited."""
        await self._message("agent", text, "text")
        self.speak(text)

    async def _message(self, role: str, text: str, source: Source) -> None:
        self._conversation.append(f"{role}: {text}")
        await self._emit(
            EventType.CONVERSATION_MESSAGE,
            self._actor.task_id if self._actor else None,
            {"role": role, "text": text, "source": source},
        )

    async def _emit(
        self,
        type_: EventType,
        task_id: str | None,
        payload: dict[str, object],
        correlation_id: str | None = None,
    ) -> None:
        await self.bus.publish(
            type_, self.session_id, payload, task_id=task_id, correlation_id=correlation_id
        )

    async def close(self) -> None:
        """Suspend the active task and stop supervising."""
        self._queue.clear()
        if self._actor and not self._actor.status.terminal:
            await self._actor.suspend()
        if self._supervisor:
            await asyncio.gather(self._supervisor, return_exceptions=True)
