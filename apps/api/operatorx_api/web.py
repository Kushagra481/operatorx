"""Serves the exported dashboard from the API's own address."""

from __future__ import annotations

from fastapi.staticfiles import StaticFiles
from starlette.responses import Response
from starlette.types import Scope

_HEADERS = {
    # Another site must not be able to frame the dashboard and trick a click on "Approve".
    "Content-Security-Policy": "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


class Dashboard(StaticFiles):
    """Static files with the headers that ``next.config.ts`` sets for the Node.js server."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers.update(_HEADERS)
        return response
