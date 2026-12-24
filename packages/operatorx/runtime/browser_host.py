"""Opens a task's browser on first use and replaces it after a crash."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from playwright.async_api import Error as PlaywrightError

from operatorx.browser import BrowserSession
from operatorx.shared.errors import OperatorXError

log = logging.getLogger(__name__)

Opener = Callable[[], Awaitable[BrowserSession]]


class LazyBrowser:
    def __init__(
        self,
        opener: Opener,
        *,
        on_open: Callable[[BrowserSession], Awaitable[None]] | None = None,
        on_close: Callable[[BrowserSession], Awaitable[None]] | None = None,
    ) -> None:
        self._opener = opener
        self._on_open = on_open
        self._on_close = on_close
        self._session: BrowserSession | None = None
        self._lock = asyncio.Lock()
        self._closed = False

    @property
    def current(self) -> BrowserSession | None:
        return self._session

    async def session(self) -> BrowserSession:
        async with self._lock:
            if self._closed:
                raise RuntimeError("the task's browser has been shut down")
            if self._session is None or self._session.closed or not self._session.tab_ids:
                if self._session:
                    await self._session.close()
                self._session = await self._opener()
                if self._on_open:
                    await self._on_open(self._session)
            return self._session

    async def reopen(self) -> BrowserSession:
        if self._session:
            await self._session.close()
        return await self.session()

    async def close(self) -> None:
        """Permanently close, first letting the owner use the open page."""
        session, already = self._session, self._closed
        self._closed = True
        try:
            if session and not session.closed and not already and self._on_close:
                await self._on_close(session)
        except (PlaywrightError, OperatorXError):
            log.exception("could not finish work before closing the browser")
        finally:
            if session:
                await session.close()

    async def kill(self) -> None:
        """Close now. Skips the lock and the closing hook, so an emergency stop is immediate."""
        self._closed = True
        if self._session:
            await self._session.close()
