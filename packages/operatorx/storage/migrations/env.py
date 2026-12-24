"""Alembic environment for the async engine."""

from __future__ import annotations

import asyncio
import os
from typing import Any, Literal

from alembic import context
from operatorx.storage.schema import Base, UtcDateTime
from sqlalchemy import Connection
from sqlalchemy.ext.asyncio import create_async_engine

config = context.config
_url = config.get_main_option("sqlalchemy.url") or os.environ["OPERATORX_DATABASE_URL"]


def _render(kind: str, item: Any, _: Any) -> str | Literal[False]:
    """Keep migrations free of imports from application code."""
    is_time = kind == "type" and isinstance(item, UtcDateTime)
    return "sa.DateTime(timezone=True)" if is_time else False


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        render_item=_render,
        render_as_batch=connection.dialect.name == "sqlite",
    )
    with context.begin_transaction():
        context.run_migrations()


async def _online() -> None:
    engine = create_async_engine(_url)
    async with engine.connect() as connection:
        await connection.run_sync(_run)
        await connection.commit()
    await engine.dispose()


if context.is_offline_mode():
    context.configure(url=_url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(_online())
