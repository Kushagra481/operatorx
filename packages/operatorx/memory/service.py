"""Preferences and past tasks, stored as rows and found with full-text search.

Only user-authored text and plan steps are remembered. Page content never enters memory, so a
hostile page cannot plant an instruction for a later task.
"""

from __future__ import annotations

import re
from datetime import datetime

from pydantic import BaseModel
from sqlalchemy import delete, func, select, text

from operatorx.agent.state import AgentState
from operatorx.shared.ids import utcnow
from operatorx.storage.database import Database
from operatorx.storage.schema import EpisodeRow, PreferenceRow

MAX_RECALLED = 3
_STOPWORDS = frozenset({"and", "the", "for", "with", "from", "this", "that", "then", "into"})


class Preference(BaseModel):
    key: str
    value: str
    updated_at: datetime


class Episode(BaseModel):
    task_id: str
    goal: str
    status: str
    steps: list[str]
    corrections: list[str]
    created_at: datetime


def search_terms(goal: str) -> list[str]:
    """Distinctive words of a goal, safe to embed in a full-text query."""
    words = re.findall(r"[a-z0-9]{3,}", goal.casefold())
    return list(dict.fromkeys(w for w in words if w not in _STOPWORDS))[:12]


class MemoryService:
    def __init__(self, database: Database) -> None:
        self._db = database

    # -- used by the agent -------------------------------------------------------------------

    async def recall(self, goal: str) -> list[str]:
        """Preferences plus the most similar earlier tasks, phrased for a planner."""
        notes = [f"User preference: {p.key} = {p.value}" for p in await self.preferences()]
        for episode in await self.search(goal):
            note = f"Earlier task ({episode.status}): {episode.goal}"
            if episode.corrections:
                note += f". The user corrected it: {'; '.join(episode.corrections)}"
            notes.append(note[:400])
        return notes

    async def remember_task(self, state: AgentState) -> None:
        async with self._db.begin() as session:
            session.add(
                EpisodeRow(
                    task_id=state["task_id"],
                    goal=state["original_goal"],
                    status=state["execution_status"].value,
                    steps=state["completed_steps"],
                    corrections=state["corrections"],
                )
            )

    async def search(self, query: str, limit: int = MAX_RECALLED) -> list[Episode]:
        """Rank past tasks by full-text relevance."""
        terms = search_terms(query)
        if not terms:
            return []
        if self._db.is_sqlite:
            ranked = text(
                "SELECT rowid AS id FROM episodes_fts WHERE episodes_fts MATCH :q "
                "ORDER BY rank LIMIT :n"
            ).bindparams(q=" OR ".join(f'"{t}"' for t in terms), n=limit)
        else:
            ranked = text(
                "SELECT id FROM episodes, to_tsquery('english', :q) query "
                "WHERE to_tsvector('english', goal) @@ query "
                "ORDER BY ts_rank(to_tsvector('english', goal), query) DESC, id DESC LIMIT :n"
            ).bindparams(q=" | ".join(terms), n=limit)
        async with self._db.read() as session:
            order = [row.id for row in await session.execute(ranked)]
            rows = await session.scalars(select(EpisodeRow).where(EpisodeRow.id.in_(order)))
            return [_episode(r) for r in sorted(rows, key=lambda r: order.index(r.id))]

    # -- used by the person ------------------------------------------------------------------

    async def preferences(self) -> list[Preference]:
        async with self._db.read() as session:
            rows = await session.scalars(select(PreferenceRow).order_by(PreferenceRow.key))
            return [Preference(key=r.key, value=r.value, updated_at=r.updated_at) for r in rows]

    async def set_preference(self, key: str, value: str) -> None:
        async with self._db.begin() as session:
            await session.merge(PreferenceRow(key=key, value=value, updated_at=utcnow()))

    async def delete_preference(self, key: str) -> bool:
        async with self._db.begin() as session:
            result = await session.execute(delete(PreferenceRow).where(PreferenceRow.key == key))
            return result.rowcount > 0

    async def episodes(self, limit: int = 50) -> list[Episode]:
        async with self._db.read() as session:
            query = select(EpisodeRow).order_by(EpisodeRow.id.desc()).limit(limit)
            return [_episode(r) for r in await session.scalars(query)]

    async def clear(self) -> int:
        """Forget every past task and preference; returns how many entries were removed."""
        async with self._db.begin() as session:
            count = 0
            for table in (EpisodeRow, PreferenceRow):
                count += await session.scalar(select(func.count()).select_from(table)) or 0
                await session.execute(delete(table))
        return count


def _episode(row: EpisodeRow) -> Episode:
    return Episode(**{name: getattr(row, name) for name in Episode.model_fields})
