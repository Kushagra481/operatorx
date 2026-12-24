"""Process lifecycle: opens shared resources, owns live sessions, and recovers tasks."""

from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from operatorx.agent.graph import build_graph, checkpoint_serializer
from operatorx.browser import BrowserPool
from operatorx.browser.session import BrowserConfig
from operatorx.events import EventBus
from operatorx.memory import MemoryService
from operatorx.runtime.coordinator import TaskRecord
from operatorx.runtime.providers import build_routes, close_routes
from operatorx.shared.config import Settings
from operatorx.shared.errors import Conflict, NotFound, OperatorXError
from operatorx.shared.ids import new_id
from operatorx.shared.redaction import Redactor
from operatorx.storage import (
    BrowserProfiles,
    Database,
    SqlEventStore,
    SqlLedger,
    SqlTaskStore,
    open_checkpointer,
    upgrade,
)

from operatorx_api.session import LiveSession, SessionResources
from operatorx_api.transport import LEASE_TTL_S, LocalTransport, RedisTransport, Transport

log = logging.getLogger(__name__)
_IDLE_LIMIT_S = 900
_MAINTENANCE_S = LEASE_TTL_S / 3


class SessionManager:
    """Loads sessions on demand and guarantees that one process runs each of them."""

    def __init__(
        self,
        shared: SessionResources,
        transport: Transport,
        checkpointer: BaseCheckpointSaver[Any],
    ) -> None:
        self._shared = shared
        self._transport = transport
        self._checkpointer = checkpointer
        self._live: dict[str, LiveSession] = {}
        self._lock = asyncio.Lock()
        self._maintenance: asyncio.Task[None] | None = None

    async def create(self, profile: str | None) -> LiveSession:
        session_id = new_id("ses")
        await self._shared.tasks.create_session(session_id, profile)
        return await self.get(session_id)

    async def get(self, session_id: str) -> LiveSession:
        async with self._lock:
            if live := self._live.get(session_id):
                live.touch()
                return live
            row = await self._shared.tasks.get_session(session_id)
            if row is None:
                raise NotFound(f"session {session_id} does not exist")
            if not await self._transport.acquire(session_id):
                raise Conflict("this session is running on another server; route it there")
            live = LiveSession(session_id, row.profile, self._shared)
            self._live[session_id] = live
            return live

    async def for_task(self, task_id: str) -> LiveSession:
        return await self.get((await self.record(task_id)).session_id)

    async def record(self, task_id: str) -> TaskRecord:
        """Read a task without loading its session or claiming ownership."""
        record = await self._shared.tasks.get_task(task_id)
        if record is None:
            raise NotFound(f"task {task_id} does not exist")
        return record

    def peek(self, session_id: str) -> LiveSession | None:
        """The session if this process runs it."""
        return self._live.get(session_id)

    async def revoke_profile(self, name: str) -> bool:
        """Forget saved cookies and stop running sessions from saving them again."""
        for live in self._live.values():
            if live.profile == name:
                live.profile = None
        return await self._shared.profiles.delete(name)

    async def delete(self, session_id: str) -> None:
        """Erase a session: trace, tasks, checkpoints, and files."""
        await self.get(session_id)
        await self._evict(session_id)
        for task_id in await self._shared.tasks.delete_session(session_id):
            await self._checkpointer.adelete_thread(task_id)
            await self._remove("downloads", task_id)
        await self._remove("uploads", session_id)

    async def _remove(self, kind: str, name: str) -> None:
        path = self._shared.settings.data_dir / kind / name
        await asyncio.to_thread(shutil.rmtree, path, ignore_errors=True)

    async def _evict(self, session_id: str) -> None:
        if live := self._live.pop(session_id, None):
            await live.close()
            await self._transport.release(session_id)

    # -- recovery ----------------------------------------------------------------------------

    async def start(self) -> None:
        await self._recover()
        self._maintenance = asyncio.create_task(self._maintain())

    async def _recover(self) -> None:
        """Continue every unfinished task that no other process owns."""
        for record in await self._shared.tasks.unfinished():
            try:
                live = await self.get(record.session_id)
                if await live.coordinator.restore(record):
                    log.info("task restored", extra={"task_id": record.id})
            except Conflict:
                continue  # Owned elsewhere. Its lease expires if that process has died.
            except OperatorXError:
                log.exception("could not restore a task", extra={"task_id": record.id})

    async def _maintain(self) -> None:
        """Renew leases, adopt orphaned tasks, and drop idle sessions."""
        while True:
            await asyncio.sleep(_MAINTENANCE_S)
            try:
                for session_id, live in list(self._live.items()):
                    if not await self._transport.acquire(session_id):
                        log.error("session lease lost; suspending", extra={"session": session_id})
                        self._live.pop(session_id)
                        await live.close()
                    elif live.idle_seconds > _IDLE_LIMIT_S:
                        await self._evict(session_id)
                await self._recover()
            except Exception:
                log.exception("maintenance pass failed")

    async def close(self) -> None:
        if self._maintenance:
            self._maintenance.cancel()
            await asyncio.gather(self._maintenance, return_exceptions=True)
        for session_id in list(self._live):
            await self._evict(session_id)


@dataclass(frozen=True)
class Services:
    settings: Settings
    database: Database
    bus: EventBus
    transport: Transport
    tasks: SqlTaskStore
    memory: MemoryService
    profiles: BrowserProfiles
    sessions: SessionManager
    models: dict[str, str]


@asynccontextmanager
async def open_services(settings: Settings, redactor: Redactor) -> AsyncIterator[Services]:
    """Start everything in dependency order and stop it in reverse."""
    database = Database(settings.database_url)
    transport: Transport = (
        RedisTransport(settings.redis_url) if settings.redis_url else LocalTransport()
    )
    routes = build_routes(settings)
    pool = BrowserPool(
        BrowserConfig(
            headless=settings.headless,
            sandbox=settings.browser_sandbox,
            action_timeout_s=settings.action_timeout_s,
            navigation_timeout_s=settings.navigation_timeout_s,
            max_download_mb=settings.max_download_mb,
            network_guard=settings.network_guard,
        )
    )
    try:
        if settings.auto_migrate:
            await upgrade(database)
        memory = MemoryService(database)
        tasks = SqlTaskStore(database, memory.remember_task)
        bus = EventBus(SqlEventStore(database), redactor, transport)
        await transport.start(bus)
        async with open_checkpointer(database, checkpoint_serializer()) as checkpointer:
            profiles = BrowserProfiles(database, settings.encryption_key)
            shared = SessionResources(
                settings=settings,
                bus=bus,
                pool=pool,
                graph=build_graph(checkpointer),
                routes=routes,
                tasks=tasks,
                ledger=SqlLedger(database),
                memory=memory,
                profiles=profiles,
            )
            sessions = SessionManager(shared, transport, checkpointer)
            await sessions.start()
            try:
                yield Services(
                    settings=settings,
                    database=database,
                    bus=bus,
                    transport=transport,
                    tasks=tasks,
                    memory=memory,
                    profiles=profiles,
                    sessions=sessions,
                    models={role.value: route.label for role, route in routes.items()},
                )
            finally:
                await sessions.close()
    finally:
        await pool.close()
        await close_routes(routes)
        await transport.close()
        await database.close()
