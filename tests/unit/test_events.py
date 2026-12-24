from __future__ import annotations

import asyncio

from operatorx.events import EventBus, EventType, MemoryEventStore, Subscription
from operatorx.events.schema import EventEnvelope


async def test_concurrent_publishers_get_gap_free_ordered_sequences() -> None:
    bus = EventBus()
    feed = bus.subscribe("s")
    await asyncio.gather(*(bus.publish(EventType.PLAN_UPDATED, "s", {"n": n}) for n in range(200)))
    bus.unsubscribe("s", feed)
    assert [e.seq async for e in feed] == list(range(1, 201))


async def test_sessions_are_numbered_and_delivered_separately() -> None:
    bus = EventBus()
    feed = bus.subscribe("a")
    await bus.publish(EventType.PLAN_UPDATED, "b")
    event = await bus.publish(EventType.PLAN_UPDATED, "a")
    bus.unsubscribe("a", feed)
    assert event.seq == 1
    assert [e.session_id async for e in feed] == ["a"]


async def test_numbering_continues_after_a_restart() -> None:
    store = MemoryEventStore()
    await EventBus(store).publish(EventType.TASK_CREATED, "s")
    assert (await EventBus(store).publish(EventType.TASK_STARTED, "s")).seq == 2


async def test_ephemeral_events_are_live_only() -> None:
    bus = EventBus()
    feed = bus.subscribe("s")
    await bus.publish(EventType.BROWSER_SCREENSHOT, "s", {"jpeg": "x"})
    bus.unsubscribe("s", feed)
    assert [e.seq async for e in feed] == [None]
    assert await bus.store.read("s") == []


async def test_slow_consumer_is_cut_off_instead_of_missing_events_silently() -> None:
    feed = Subscription(capacity=4)
    for n in range(10):
        feed.offer(EventEnvelope(type=EventType.PLAN_UPDATED, session_id="s", seq=n))
    assert feed.lagged
    assert [e.seq async for e in feed] == [1, 2, 3]


async def test_failing_transport_does_not_lose_or_block_events() -> None:
    class Broken:
        async def broadcast(self, event: EventEnvelope) -> None:
            raise ConnectionError

    bus = EventBus(sink=Broken())
    await bus.publish(EventType.TASK_CREATED, "s")
    assert len(await bus.store.read("s")) == 1
