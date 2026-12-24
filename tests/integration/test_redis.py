"""Cross-process coordination, against a real Redis when OPERATORX_TEST_REDIS_URL is set."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from operatorx.events import EventBus, EventType, MemoryEventStore
from operatorx_api.transport import LocalTransport, RedisTransport

URL = os.environ.get("OPERATORX_TEST_REDIS_URL", "")


@pytest.fixture
async def pair() -> AsyncIterator[tuple[RedisTransport, RedisTransport]]:
    if not URL:
        pytest.skip("OPERATORX_TEST_REDIS_URL is not set")
    first, second = RedisTransport(URL), RedisTransport(URL)
    yield first, second
    await first.close()
    await second.close()


@pytest.mark.redis
async def test_events_reach_subscribers_in_another_process(
    pair: tuple[RedisTransport, RedisTransport],
) -> None:
    store = MemoryEventStore()
    here, there = (EventBus(store, sink=t) for t in pair)
    await pair[0].start(here)
    await pair[1].start(there)
    session = uuid4().hex
    local, remote = here.subscribe(session), there.subscribe(session)
    sent = await here.publish(EventType.TASK_CREATED, session, {"goal": "g"})
    async with asyncio.timeout(5):
        assert await anext(aiter(remote)) == sent
    here.unsubscribe(session, local)
    assert [e async for e in local] == [sent], "the origin must not receive its own echo"


@pytest.mark.redis
async def test_only_one_process_owns_a_session(
    pair: tuple[RedisTransport, RedisTransport],
) -> None:
    session = uuid4().hex
    owners = await asyncio.gather(*(t.acquire(session) for t in pair))
    assert sorted(owners) == [False, True]
    owner, other = pair if owners[0] else reversed(pair)
    assert await owner.acquire(session), "the owner can renew"
    await other.release(session)
    assert not await other.acquire(session), "only the owner can release"
    await owner.release(session)
    assert await other.acquire(session)


@pytest.mark.redis
async def test_rate_limit_is_shared(pair: tuple[RedisTransport, RedisTransport]) -> None:
    client = uuid4().hex
    allowed = [await pair[n % 2].allow(client, 3) for n in range(5)]
    assert allowed.count(True) in (3, 5)  # 5 only if a minute boundary passed in between.


async def test_local_rate_limit() -> None:
    transport = LocalTransport()
    assert [await transport.allow("c", 2) for _ in range(3)] == [True, True, False]
