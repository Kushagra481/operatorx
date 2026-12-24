"""LangGraph checkpoint persistence for both supported databases."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.base import SerializerProtocol
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from operatorx.storage.database import Database


class ThreadedPostgresSaver(PostgresSaver):
    """The synchronous saver, run on worker threads.

    psycopg's async mode refuses the Proactor event loop, which Playwright requires on Windows.
    Threads work on every platform, so there is one code path instead of two.
    """

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await asyncio.to_thread(self.get_tuple, config)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        def collect() -> list[CheckpointTuple]:
            return list(self.list(config, filter=filter, before=before, limit=limit))

        for item in await asyncio.to_thread(collect):
            yield item

    async def aput(
        self, config: RunnableConfig, checkpoint: Any, metadata: Any, new_versions: Any
    ) -> RunnableConfig:
        return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id: str) -> None:
        await asyncio.to_thread(self.delete_thread, thread_id)


@asynccontextmanager
async def open_checkpointer(
    database: Database, serializer: SerializerProtocol
) -> AsyncIterator[BaseCheckpointSaver[Any]]:
    """Open a saver next to the application tables."""
    if database.is_sqlite:
        path = f"{database.url.database}.checkpoints"
        async with AsyncSqliteSaver.from_conn_string(path) as sqlite:
            sqlite.serde = serializer
            await sqlite.setup()
            yield sqlite
        return
    conninfo = database.url.set(drivername="postgresql").render_as_string(hide_password=False)
    pool: ConnectionPool[Any] = ConnectionPool(
        conninfo,
        min_size=1,
        max_size=8,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )
    await asyncio.to_thread(pool.open, True)
    try:
        saver = ThreadedPostgresSaver(pool, serde=serializer)
        await asyncio.to_thread(saver.setup)
        yield saver
    finally:
        await asyncio.to_thread(pool.close)
