"""Turns task milestones into short spoken updates. Individual clicks are never narrated."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from operatorx.events import EventBus, EventEnvelope, EventType, Subscription
from operatorx.runtime.coordinator import SessionCoordinator

MAX_CHARS = 220


def shorten(text: str, limit: int = MAX_CHARS) -> str:
    """First sentence or two that fit the limit."""
    flat = re.sub(r"\s+", " ", text).strip()
    if len(flat) <= limit:
        return flat
    cut = flat[:limit]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    return cut[: end + 1] if end > limit // 3 else cut.rsplit(" ", 1)[0] + "…"


def announcement(event: EventEnvelope) -> str | None:
    """What to say about an event, or None for everything routine."""
    data: dict[str, Any] = event.payload
    match event.type:
        case EventType.APPROVAL_REQUIRED:
            return f"I need your approval: {shorten(data['summary'], 160)}. Shall I go ahead?"
        case EventType.TASK_WAITING:
            return shorten(data["message"])
        case EventType.TASK_COMPLETED:
            return f"Done. {shorten(data['result'])}"
        case EventType.TASK_FAILED:
            return f"I couldn't finish. {shorten(data['reason'] or 'No step could be verified')}"
    return None


class Narrator:
    """Follows one session's events and speaks its milestones through the coordinator."""

    def __init__(self, bus: EventBus, coordinator: SessionCoordinator) -> None:
        self._bus = bus
        self._coordinator = coordinator
        self._feed: Subscription = bus.subscribe(coordinator.session_id)
        self._task = asyncio.create_task(self._follow())

    async def _follow(self) -> None:
        async for event in self._feed:
            if text := announcement(event):
                await self._coordinator.reply(text)

    async def close(self) -> None:
        self._bus.unsubscribe(self._coordinator.session_id, self._feed)
        await asyncio.gather(self._task, return_exceptions=True)
