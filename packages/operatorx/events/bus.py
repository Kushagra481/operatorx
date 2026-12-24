"""Ordered, replayable, per-session publish/subscribe."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import AsyncIterator
from typing import Any, Protocol

from operatorx.events.schema import EPHEMERAL, EventEnvelope, EventType
from operatorx.shared.redaction import Redactor

log = logging.getLogger(__name__)


class EventStore(Protocol):
    """Durable event log."""

    async def append(self, event: EventEnvelope) -> None: ...

    async def last_seq(self, session_id: str) -> int: ...

    async def read(
        self, session_id: str, after_seq: int = 0, task_id: str | None = None, limit: int = 1000
    ) -> list[EventEnvelope]: ...


class EventSink(Protocol):
    """Cross-process transport for already-sequenced events (Redis in production)."""

    async def broadcast(self, event: EventEnvelope) -> None: ...


class MemoryEventStore:
    """In-process store for tests and benchmarks."""

    def __init__(self) -> None:
        self.events: list[EventEnvelope] = []

    async def append(self, event: EventEnvelope) -> None:
        self.events.append(event)

    async def last_seq(self, session_id: str) -> int:
        return max((e.seq or 0 for e in self.events if e.session_id == session_id), default=0)

    async def read(
        self, session_id: str, after_seq: int = 0, task_id: str | None = None, limit: int = 1000
    ) -> list[EventEnvelope]:
        return [
            e
            for e in self.events
            if e.session_id == session_id
            and (e.seq or 0) > after_seq
            and (task_id is None or e.task_id == task_id)
        ][:limit]


class Subscription:
    """A bounded live feed.

    Slow consumers lose ephemeral frames first. If durable events overflow, the feed is marked
    ``lagged`` and ends, so the client reconnects and replays instead of silently missing events.
    """

    def __init__(self, capacity: int = 512) -> None:
        self._queue: asyncio.Queue[EventEnvelope | None] = asyncio.Queue(capacity)
        self._capacity = capacity
        self.lagged = False

    def offer(self, event: EventEnvelope) -> None:
        if self.lagged:
            return
        if event.type in EPHEMERAL and self._queue.qsize() > self._capacity // 2:
            return
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            self.lagged = True
            self._queue.get_nowait()
            self._queue.put_nowait(None)

    def close(self) -> None:
        if not self._queue.full():
            self._queue.put_nowait(None)

    async def __aiter__(self) -> AsyncIterator[EventEnvelope]:
        while (event := await self._queue.get()) is not None:
            yield event


class EventBus:
    """Assigns sequence numbers, redacts, persists, then fans out, in that order."""

    def __init__(
        self,
        store: EventStore | None = None,
        redactor: Redactor | None = None,
        sink: EventSink | None = None,
    ) -> None:
        self.store: EventStore = store or MemoryEventStore()
        self.redactor = redactor or Redactor()
        self._sink = sink
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._seq: dict[str, int] = {}
        self._subscribers: dict[str, set[Subscription]] = defaultdict(set)

    async def publish(
        self,
        type: EventType,
        session_id: str,
        payload: dict[str, Any] | None = None,
        *,
        task_id: str | None = None,
        correlation_id: str | None = None,
    ) -> EventEnvelope:
        event = EventEnvelope(
            type=type,
            session_id=session_id,
            task_id=task_id,
            correlation_id=correlation_id,
            payload=self.redactor.value(payload or {}),
        )
        if type in EPHEMERAL:
            await self._deliver(event)
            return event
        async with self._locks[session_id]:
            if session_id not in self._seq:
                self._seq[session_id] = await self.store.last_seq(session_id)
            event.seq = self._seq[session_id] + 1
            await self.store.append(event)
            self._seq[session_id] = event.seq
            await self._deliver(event)
        return event

    async def _deliver(self, event: EventEnvelope) -> None:
        self.deliver_local(event)
        if self._sink:
            try:
                await self._sink.broadcast(event)
            except Exception:
                # The durable log already has the event; remote readers recover by replay.
                log.exception("event broadcast failed", extra={"event_type": event.type})

    def deliver_local(self, event: EventEnvelope) -> None:
        for subscription in tuple(self._subscribers.get(event.session_id, ())):
            subscription.offer(event)

    def subscribe(self, session_id: str) -> Subscription:
        subscription = Subscription()
        self._subscribers[session_id].add(subscription)
        return subscription

    def unsubscribe(self, session_id: str, subscription: Subscription) -> None:
        self._subscribers[session_id].discard(subscription)
        subscription.close()
        if not self._subscribers[session_id]:
            del self._subscribers[session_id]
