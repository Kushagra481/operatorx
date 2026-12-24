"""Authentication, origin checks, and rate limiting at the edge."""

from __future__ import annotations

import ipaddress
import secrets

from fastapi import HTTPException, Request, WebSocket
from operatorx.shared.config import Settings
from operatorx.shared.errors import ConfigurationError

_SAFE = frozenset({"GET", "HEAD", "OPTIONS"})
WS_PROTOCOL = "operatorx.v1"
_WS_TOKEN = "bearer."  # noqa: S105 - a subprotocol prefix, not a credential


def check_exposure(settings: Settings) -> None:
    """Refuse to listen beyond this machine without authentication."""
    try:
        loopback = ipaddress.ip_address(settings.host).is_loopback
    except ValueError:
        loopback = settings.host == "localhost"
    if not (loopback or settings.api_token or settings.allow_unauthenticated):
        raise ConfigurationError(
            f"refusing to listen on {settings.host} without OPERATORX_API_TOKEN: "
            "anyone who can reach the port could control the browser"
        )


def _token_matches(settings: Settings, offered: str) -> bool:
    if settings.api_token is None:
        return True
    return secrets.compare_digest(offered, settings.api_token.get_secret_value())


async def guard(request: Request) -> None:
    """Dependency applied to every REST route."""
    services = request.app.state.services
    settings: Settings = services.settings
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if not _token_matches(settings, token if scheme.lower() == "bearer" else ""):
        raise HTTPException(401, "missing or wrong API token")
    # A web page elsewhere must not be able to start tasks or approve actions.
    origin = request.headers.get("origin")
    if request.method not in _SAFE and origin and origin not in settings.allowed_origins:
        raise HTTPException(403, "origin is not allowed")
    client = request.client.host if request.client else "unknown"
    if request.method not in _SAFE and not await services.transport.allow(
        client, settings.rate_limit_per_minute
    ):
        raise HTTPException(429, "too many requests", headers={"Retry-After": "60"})


def authorize_websocket(socket: WebSocket, settings: Settings) -> bool:
    """Check origin and token. Browsers cannot set headers, so the token is a subprotocol.

    A query parameter would work too, but it would end up in access logs.
    """
    origin = socket.headers.get("origin")
    if origin and origin not in settings.allowed_origins:
        return False
    offered = [p.strip() for p in socket.headers.get("sec-websocket-protocol", "").split(",")]
    token = next((p.removeprefix(_WS_TOKEN) for p in offered if p.startswith(_WS_TOKEN)), "")
    return _token_matches(settings, token)
