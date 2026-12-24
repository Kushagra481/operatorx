"""How the outside world reaches a running task: a prioritised mailbox and a mutation gate."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any

from operatorx.agent.instructions import PRIORITY, Instruction
from operatorx.shared.errors import TaskInterrupted

HOLD_TIMEOUT_S = 4.0


class Mailbox:
    """Instructions awaiting the graph.

    The graph records handled sequence numbers in its checkpoint. After a restart, every stored
    instruction whose number is missing from the checkpoint is put back here, so an instruction
    that arrives just before a crash is not lost.
    Instructions are taken highest priority first, and ``seq`` breaks ties.
    """

    def __init__(self) -> None:
        self._items: dict[int, Instruction] = {}
        self._changed = asyncio.Event()
        self._next = 1
        self._held = False
        self._released = asyncio.Event()

    def put(self, instruction: Instruction) -> Instruction:
        """Add an instruction. Takes effect immediately: the mutation gate closes at once."""
        if not instruction.seq:
            instruction = instruction.model_copy(update={"seq": self._next})
        self._next = max(self._next, instruction.seq + 1)
        self._items[instruction.seq] = instruction
        self.release()
        self._changed.set()
        return instruction

    def peek(self) -> Instruction | None:
        return min(self._items.values(), key=lambda i: (PRIORITY[i.intent], i.seq), default=None)

    def acknowledge(self, seq: int) -> None:
        self._items.pop(seq, None)
        if not self._items:
            self._changed.clear()

    async def wait(self, timeout: float | None = None) -> bool:
        """Wait for any pending instruction; False on timeout."""
        try:
            await asyncio.wait_for(self._changed.wait(), timeout)
        except TimeoutError:
            return False
        return True

    # -- provisional hold --------------------------------------------------------------------

    def hold(self) -> None:
        """Block mutations while an utterance that begins like "stop" is still being spoken."""
        self._held = True
        self._released.clear()

    def release(self) -> None:
        self._held = False
        self._released.set()

    async def hold_released(self) -> None:
        """Wait for the utterance to resolve; an abandoned hold expires."""
        if self._held:
            try:
                await asyncio.wait_for(self._released.wait(), HOLD_TIMEOUT_S)
            except TimeoutError:
                self.release()

    # -- interruption ------------------------------------------------------------------------

    def check(self) -> None:
        """The safe point before every browser mutation."""
        if self._held:
            raise TaskInterrupted("held")
        if self._items:
            raise TaskInterrupted("instruction pending")

    async def interruptible[T](self, work: Coroutine[Any, Any, T]) -> T:
        """Await work, abandoning it as soon as an instruction arrives."""
        if self._items:
            work.close()
            raise TaskInterrupted("instruction pending")
        task = asyncio.ensure_future(work)
        waiter = asyncio.ensure_future(self._changed.wait())
        try:
            await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
            if task.done():
                return task.result()
            raise TaskInterrupted("instruction pending")
        finally:
            for pending in (task, waiter):
                if not pending.done():
                    pending.cancel()
            await asyncio.gather(task, waiter, return_exceptions=True)
