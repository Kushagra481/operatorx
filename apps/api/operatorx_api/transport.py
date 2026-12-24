"""Coordination between API processes: event relay, session leases, and rate limits.

A single process needs none of this, so :class:`LocalTransport` is the default. Redis holds only
short-lived state. Losing it never loses a task, because PostgreSQL has the durable copy.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import defaultdict, deque
from typing import Any, Protocol, cast

from operatorx.events import EventEnvelope
from operatorx.shared.ids import new_id
from redis.asyncio import Redis
from redis.exceptions import RedisError

log = logging.getLogger(__name__)
LEASE_TTL_S = 30
_CHANNEL = "operatorx:events:"
_RENEW = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('expire', KEYS[1], ARGV[2]) else return 0 end"  # noqa: E501
_RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"  # noqa: E501


class LocalDelivery(Protocol):
    def deliver_local(self, event: EventEnvelope) -> None: ...


class Transport(Protocol):
    async def start(self, bus: LocalDelivery) -> None: ...

    async def broadcast(self, event: EventEnvelope) -> None: ...

    async def acquire(self, session_id: str) -> bool:
        """Claim or renew exclusive ownership of a session."""
        ...

    async def release(self, session_id: str) -> None: ...

    async def allow(self, client: str, limit: int) -> bool:
        """Count one request against a per-minute limit."""
        ...

    async def healthy(self) -> bool: ...

    async def close(self) -> None: ...


class LocalTransport:
    def __init__(self) -> None:
        self._requests: dict[str, deque[float]] = defaultdict(deque)

    async def start(self, bus: LocalDelivery) -> None:
        return None

    async def broadcast(self, event: EventEnvelope) -> None:
        return None

    async def acquire(self, session_id: str) -> bool:
        return True

    async def release(self, session_id: str) -> None:
        return None

    async def allow(self, client: str, limit: int) -> bool:
        now = time.monotonic()
        recent = self._requests[client]
        while recent and now - recent[0] > 60:
            recent.popleft()
        if len(recent) >= limit:
            return False
        recent.append(now)
        return True

    async def healthy(self) -> bool:
        return True

    async def close(self) -> None:
        return None


class RedisTransport:
    def __init__(self, url: str) -> None:
        self.instance = new_id("api")
        self._redis: Redis = Redis.from_url(url)
        self._listener: asyncio.Task[None] | None = None

    async def start(self, bus: LocalDelivery) -> None:
        await cast(Any, self._redis.ping())
        ready = asyncio.Event()
        self._listener = asyncio.create_task(self._listen(bus, ready))
        await asyncio.wait_for(ready.wait(), 10)

    async def _listen(self, bus: LocalDelivery, ready: asyncio.Event) -> None:
        """Deliver other processes' events here, reconnecting after an outage."""
        delay = 0.5
        while True:
            try:
                async with self._redis.pubsub() as feed:
                    await feed.psubscribe(f"{_CHANNEL}*")
                    ready.set()
                    delay = 0.5
                    async for message in feed.listen():
                        if message["type"] == "pmessage":
                            self._relay(bus, message["data"])
            except RedisError:
                log.warning("redis event relay disconnected; retrying")
                await asyncio.sleep(delay)
                delay = min(delay * 2, 10)

    def _relay(self, bus: LocalDelivery, data: bytes) -> None:
        body = json.loads(data)
        if body["origin"] != self.instance:
            bus.deliver_local(EventEnvelope.model_validate(body["event"]))

    async def broadcast(self, event: EventEnvelope) -> None:
        body = {"origin": self.instance, "event": event.model_dump(mode="json")}
        await self._redis.publish(f"{_CHANNEL}{event.session_id}", json.dumps(body))

    async def acquire(self, session_id: str) -> bool:
        key = f"operatorx:owner:{session_id}"
        if await self._redis.set(key, self.instance, nx=True, ex=LEASE_TTL_S):
            return True
        renewed = await cast(Any, self._redis.eval(_RENEW, 1, key, self.instance, str(LEASE_TTL_S)))
        return bool(renewed)

    async def release(self, session_id: str) -> None:
        key = f"operatorx:owner:{session_id}"
        await cast(Any, self._redis.eval(_RELEASE, 1, key, self.instance))

    async def allow(self, client: str, limit: int) -> bool:
        key = f"operatorx:rate:{client}:{int(time.time() // 60)}"
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, 60)
            count, _ = await pipe.execute()
        return count <= limit

    async def healthy(self) -> bool:
        try:
            return bool(await cast(Any, self._redis.ping()))
        except RedisError:
            return False

    async def close(self) -> None:
        if self._listener:
            self._listener.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._listener
        await self._redis.aclose()
