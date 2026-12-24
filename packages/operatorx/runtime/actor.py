"""The single writer for one task.

LangGraph does not serialise concurrent invocations of one thread: two overlapping runs would fork
the checkpoint history. So each task has exactly one actor, and only its loop invokes the graph.
All other code calls :meth:`TaskActor.submit`, which never touches state directly.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from operatorx.agent.deps import AgentDeps
from operatorx.agent.graph.builder import RECURSION_LIMIT
from operatorx.agent.instructions import Instruction, Intent
from operatorx.agent.state import AgentState, ExecutionStatus, initial_state
from operatorx.browser import BrowserSession
from operatorx.events import EventType
from operatorx.runtime.browser_host import LazyBrowser
from operatorx.shared.errors import Conflict

log = logging.getLogger(__name__)
_OUTCOME = {
    ExecutionStatus.COMPLETED: EventType.TASK_COMPLETED,
    ExecutionStatus.FAILED: EventType.TASK_FAILED,
    ExecutionStatus.CANCELLED: EventType.TASK_CANCELLED,
}


class TaskActor:
    def __init__(
        self,
        task_id: str,
        session_id: str,
        goal: str,
        graph: CompiledStateGraph[Any, Any, Any, Any],
        deps: AgentDeps,
        browser: LazyBrowser,
    ) -> None:
        self.task_id = task_id
        self.session_id = session_id
        self.goal = goal
        self.deps = deps
        self._graph = graph
        self._browser = browser
        self._runner: asyncio.Task[AgentState] | None = None
        self._snapshot = initial_state(task_id, session_id, goal)
        self._stopping = False

    # -- reading -----------------------------------------------------------------------------

    @property
    def state(self) -> AgentState:
        """Latest committed state, for reading only."""
        return self._snapshot

    @property
    def status(self) -> ExecutionStatus:
        return self._snapshot["execution_status"]

    @property
    def awaiting(self) -> str:
        if self.status is ExecutionStatus.AWAITING_APPROVAL:
            return "approval"
        return "information" if self.status is ExecutionStatus.AWAITING_USER else ""

    def user_browser(self) -> BrowserSession:
        """The open page, for the user to operate while the agent is not touching it."""
        session = self._browser.current
        idle = self.status in (ExecutionStatus.PAUSED, ExecutionStatus.AWAITING_USER)
        if not idle or session is None or session.closed:
            raise Conflict("Pause the agent first, then you can use the page yourself.")
        return session

    # -- control -----------------------------------------------------------------------------

    def start(self, *, resume: bool = False) -> None:
        if self._runner is not None:
            raise RuntimeError("task already started")
        self._runner = asyncio.create_task(self._run(resume), name=f"task:{self.task_id}")

    def submit(self, instruction: Instruction) -> Instruction:
        """Accept an instruction. When this returns, no new browser mutation can begin.

        Returns the instruction with its sequence number, which must be persisted: recovery uses
        it to tell handled instructions from lost ones.
        """
        started = time.perf_counter()
        numbered = self.deps.mailbox.put(instruction)
        self.deps.metrics.observe("interrupt_gate", (time.perf_counter() - started) * 1000)
        return numbered

    async def emergency_stop(self, instruction: Instruction) -> Instruction:
        """Kill the browser context first, then settle the state."""
        numbered = self.submit(instruction)
        self._stopping = True
        with self.deps.metrics.timed("emergency_stop"):
            await self._browser.kill()
        if self._runner:
            self._runner.cancel()
            await asyncio.gather(self._runner, return_exceptions=True)
        if not self.status.terminal:
            await self._finish(ExecutionStatus.CANCELLED, "stopped by the user")
        return numbered

    async def wait(self) -> AgentState:
        """Wait for the task to reach a terminal state."""
        if self._runner is None:
            raise RuntimeError("task not started")
        await asyncio.wait({self._runner})
        return self._snapshot

    async def suspend(self) -> None:
        """Stop without finishing, leaving the checkpoint resumable (process shutdown)."""
        if self._runner:
            self._runner.cancel()
            await asyncio.gather(self._runner, return_exceptions=True)
        await self._browser.close()

    # -- the single writer -------------------------------------------------------------------

    @property
    def _config(self) -> RunnableConfig:
        return {"configurable": {"thread_id": self.task_id}, "recursion_limit": RECURSION_LIMIT}

    async def _run(self, resume: bool) -> AgentState:
        try:
            await self._loop(resume)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not self._stopping:
                log.exception("task crashed", extra={"task_id": self.task_id})
                await self._finish(ExecutionStatus.FAILED, f"internal error: {type(exc).__name__}")
        finally:
            if self.status.terminal:
                await self._browser.close()
        return self._snapshot

    async def _loop(self, resume: bool) -> None:
        work: Any = initial_state(self.task_id, self.session_id, self.goal)
        if resume:
            work = await self._recover()
        while True:
            if not self.status.terminal:
                await self._drive(work)
            if self.status.terminal:
                await self._announce()
                return
            # The graph is parked at interrupt(); only a new instruction can move it.
            await self.deps.mailbox.wait()
            work = Command(resume=True)

    async def _recover(self) -> Any:
        """Load the last checkpoint and work out how to continue from it."""
        saved = await self._graph.aget_state(self._config)
        if not saved.values:
            return initial_state(self.task_id, self.session_id, self.goal)
        self._snapshot = AgentState(**saved.values)
        for seq in self._snapshot["handled_instructions"]:
            self.deps.mailbox.acknowledge(seq)
        interrupted = any(task.interrupts for task in saved.tasks)
        if interrupted:
            await self.deps.mailbox.wait()
            return Command(resume=True)
        return None  # Re-run the node that was in flight; the action ledger guards mutations.

    async def _drive(self, work: Any) -> None:
        """Run the graph until it finishes or parks, tracking committed state as it goes."""
        async for snapshot in self._graph.astream(
            work,
            self._config,
            context=self.deps,
            stream_mode="values",
            durability="sync",
        ):
            previous = self._snapshot
            self._snapshot = AgentState(
                **{k: v for k, v in snapshot.items() if k != "__interrupt__"}
            )
            await self._announce_pause(previous)

    async def _announce_pause(self, previous: AgentState) -> None:
        """Report a handled pause or resume once the new status is readable."""
        handled = previous["pending_user_instruction"]
        if handled is None or self._snapshot["pending_user_instruction"] is not None:
            return
        event = {Intent.PAUSE: EventType.TASK_PAUSED, Intent.RESUME: EventType.TASK_RESUMED}
        if kind := event.get(handled.intent):
            await self.deps.emit(kind, {"reason": handled.text}, correlation_id=handled.id)

    async def _finish(self, status: ExecutionStatus, reason: str) -> None:
        """Terminal update for paths where the graph itself cannot run."""
        update = AgentState(
            execution_status=status,
            stop_reason=reason,
            pending_action=None,
            pending_approval=None,
            waiting_for=None,
            final_result=f"Task {status}: {reason}.",
        )
        self._snapshot = self._snapshot | update
        await self._graph.aupdate_state(self._config, update, as_node="finalize_task")
        await self._announce()

    async def _announce(self) -> None:
        """Publish the outcome after it is stored, so a client that sees it can also read it."""
        state = self._snapshot
        unfinished = [s.description for s in state["plan"] if s.status == "pending"]
        await self.deps.emit(
            _OUTCOME[self.status],
            {
                "result": state["final_result"],
                "reason": state["stop_reason"],
                "unfinished": unfinished,
            },
        )
