"""Durable storage on SQLite, and on PostgreSQL when OPERATORX_TEST_POSTGRES_URL is set."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from cryptography.fernet import Fernet
from operatorx.agent.graph import checkpoint_serializer
from operatorx.agent.instructions import Instruction, Intent
from operatorx.agent.state import ExecutionStatus
from operatorx.events import EventBus, EventType
from operatorx.memory import MemoryService
from operatorx.runtime.coordinator import TaskRecord
from operatorx.shared.errors import ConfigurationError
from operatorx.storage import (
    BrowserProfiles,
    Database,
    SqlEventStore,
    SqlLedger,
    SqlTaskStore,
    open_checkpointer,
    upgrade,
)
from operatorx.storage.schema import Base, BrowserProfileRow
from pydantic import SecretStr

from tests.builders import state

POSTGRES = os.environ.get("OPERATORX_TEST_POSTGRES_URL", "")


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
async def database(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Database]:
    if request.param == "postgres" and not POSTGRES:
        pytest.skip("OPERATORX_TEST_POSTGRES_URL is not set")
    url = POSTGRES if request.param == "postgres" else f"sqlite+aiosqlite:///{tmp_path}/t.db"
    opened = Database(url)
    await upgrade(opened)
    yield opened
    await opened.close()


async def _task(database: Database) -> tuple[SqlTaskStore, str, str]:
    store = SqlTaskStore(database, MemoryService(database).remember_task)
    session, task = uuid4().hex, uuid4().hex
    await store.create_session(session, None)
    await store.save_task(TaskRecord(id=task, session_id=session, goal="g"))
    return store, session, task


async def test_migrations_match_the_models(database: Database) -> None:
    def differences(connection: Any) -> list[Any]:
        context = MigrationContext.configure(connection)
        found = compare_metadata(context, Base.metadata)
        # Search indexes and LangGraph's own tables are not part of the ORM models.
        return [d for d in found if d[0] not in ("remove_table", "remove_index")]

    async with database.engine.connect() as connection:
        assert await connection.run_sync(differences) == []


async def test_events_survive_with_order_and_types(database: Database) -> None:
    _, session, task = await _task(database)
    bus = EventBus(SqlEventStore(database))
    sent = [
        await bus.publish(EventType.PLAN_UPDATED, session, {"n": n}, task_id=task) for n in range(5)
    ]
    assert await bus.store.read(session) == sent
    assert [e.seq for e in await bus.store.read(session, after_seq=3)] == [4, 5]
    assert await EventBus(SqlEventStore(database)).store.last_seq(session) == 5


async def test_instructions_round_trip_with_their_numbers(database: Database) -> None:
    store, _, task = await _task(database)
    instruction = Instruction(intent=Intent.PAUSE, seq=3, text="wait")
    await store.save_instruction(task, instruction)
    assert await store.instructions(task) == [instruction]


async def test_an_action_can_be_claimed_only_once(database: Database) -> None:
    _, _, task = await _task(database)
    claims = await asyncio.gather(*(SqlLedger(database).begin(task, "act") for _ in range(5)))
    assert sorted(claims) == [False, False, False, False, True]


async def test_unfinished_tasks_are_found_until_they_end(database: Database) -> None:
    store, session, task = await _task(database)
    assert task in [t.id for t in await store.unfinished()]
    await store.save_task(
        TaskRecord(id=task, session_id=session, goal="g", status=ExecutionStatus.COMPLETED)
    )
    assert task not in [t.id for t in await store.unfinished()]


async def test_deleting_a_session_erases_its_trace(database: Database) -> None:
    store, session, task = await _task(database)
    await EventBus(SqlEventStore(database)).publish(EventType.TASK_CREATED, session)
    assert await store.delete_session(session) == [task]
    assert await SqlEventStore(database).read(session) == []
    assert await store.get_task(task) is None


async def test_memory_search_ranks_related_tasks_and_can_be_cleared(database: Database) -> None:
    memory = MemoryService(database)
    await memory.clear()
    goals = ["Find remote machine learning internships", "Buy a desk lamp"]
    for goal in goals:
        await memory.remember_task(
            state(task_id=uuid4().hex, original_goal=goal, corrections=["only paid ones"])
        )
    await memory.set_preference("location", "Remote")
    await memory.set_preference("location", "Berlin")
    notes = await memory.recall("internship in machine learning")
    assert notes[0] == "User preference: location = Berlin"
    assert [goals[0] in n for n in notes] == [False, True]
    assert "only paid ones" in notes[1]
    # Characters with meaning in either query language are harmless.
    assert await memory.search("\"'); DROP TABLE episodes; -- & | ! *") == []
    assert await memory.clear() == 3
    assert await memory.recall("internship") == []


async def test_profiles_are_encrypted_and_need_the_same_key(database: Database) -> None:
    key = SecretStr(Fernet.generate_key().decode())
    profiles = BrowserProfiles(database, key)
    await profiles.save("work", {"cookies": [{"value": "session-cookie"}]})
    async with database.read() as session:
        row = await session.get(BrowserProfileRow, "work")
    assert row is not None
    assert b"session-cookie" not in row.sealed
    assert await profiles.load("work") == {"cookies": [{"value": "session-cookie"}]}
    other = BrowserProfiles(database, SecretStr(Fernet.generate_key().decode()))
    with pytest.raises(ConfigurationError):
        await other.load("work")
    with pytest.raises(ConfigurationError):
        await BrowserProfiles(database, None).save("x", {})
    assert await profiles.delete("work")


async def test_checkpointer_opens_and_deletes_threads(database: Database) -> None:
    async with open_checkpointer(database, checkpoint_serializer()) as saver:
        assert await saver.aget_tuple({"configurable": {"thread_id": uuid4().hex}}) is None
        await saver.adelete_thread("missing")
