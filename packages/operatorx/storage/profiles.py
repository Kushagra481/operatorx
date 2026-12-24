"""Saved browser sessions, encrypted at rest and stored only with consent."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, SecretStr
from sqlalchemy import delete, select, update

from operatorx.shared.errors import ConfigurationError
from operatorx.shared.ids import utcnow
from operatorx.storage.database import Database
from operatorx.storage.schema import BrowserProfileRow, SessionRow


class ProfileInfo(BaseModel):
    name: str
    updated_at: datetime


class BrowserProfiles:
    def __init__(self, database: Database, key: SecretStr | None) -> None:
        self._db = database
        self._fernet: Fernet | None = None
        #: Orders saves and deletions, so revoking a profile cannot collide with saving it.
        self._lock = asyncio.Lock()
        if key:
            try:
                self._fernet = Fernet(key.get_secret_value())
            except ValueError as exc:
                raise ConfigurationError(
                    "OPERATORX_ENCRYPTION_KEY must be a Fernet key: 32 url-safe base64 bytes"
                ) from exc

    @property
    def available(self) -> bool:
        return self._fernet is not None

    def _cipher(self) -> Fernet:
        if self._fernet is None:
            raise ConfigurationError("set OPERATORX_ENCRYPTION_KEY to save browser sessions")
        return self._fernet

    async def save(self, name: str, state: dict[str, Any]) -> None:
        sealed = self._cipher().encrypt(json.dumps(state).encode())
        async with self._lock, self._db.begin() as session:
            await session.merge(BrowserProfileRow(name=name, sealed=sealed, updated_at=utcnow()))

    async def load(self, name: str) -> dict[str, Any] | None:
        async with self._db.read() as session:
            row = await session.get(BrowserProfileRow, name)
        if row is None:
            return None
        try:
            return json.loads(self._cipher().decrypt(row.sealed))
        except InvalidToken as exc:
            raise ConfigurationError(
                f"browser profile {name!r} was saved with a different encryption key"
            ) from exc

    async def list(self) -> list[ProfileInfo]:
        async with self._db.read() as session:
            rows = await session.scalars(select(BrowserProfileRow).order_by(BrowserProfileRow.name))
            return [ProfileInfo(name=r.name, updated_at=r.updated_at) for r in rows]

    async def delete(self, name: str) -> bool:
        """Delete a profile and detach every session that would save it again."""
        async with self._lock, self._db.begin() as session:
            detach = update(SessionRow).where(SessionRow.profile == name).values(profile=None)
            await session.execute(detach)
            statement = delete(BrowserProfileRow).where(BrowserProfileRow.name == name)
            return (await session.execute(statement)).rowcount > 0
