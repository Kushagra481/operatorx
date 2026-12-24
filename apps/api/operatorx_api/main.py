"""Application factory and process entry point."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import version

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from operatorx.shared.config import Settings
from operatorx.shared.errors import ConfigurationError, Conflict, NotFound, OperatorXError
from operatorx.shared.logging import configure_logging
from operatorx.shared.redaction import Redactor
from operatorx.shared.telemetry import configure_tracing

from operatorx_api import websocket
from operatorx_api.routes import memory, sessions, system, tasks
from operatorx_api.security import check_exposure, guard
from operatorx_api.services import open_services
from operatorx_api.web import Dashboard

_STATUS: dict[type[OperatorXError], int] = {NotFound: 404, Conflict: 409, ConfigurationError: 400}

#: Without a limit, a reset connection on Windows can block shutdown forever (asyncio never marks
#: it closed), and anywhere else a slow client could.
SHUTDOWN_GRACE_S = 5


async def _expected_error(_: Request, exc: Exception) -> JSONResponse:
    status = next((code for kind, code in _STATUS.items() if isinstance(exc, kind)), 422)
    return JSONResponse({"detail": str(exc)}, status_code=status)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the application. Tests pass their own settings."""
    config = settings or Settings()
    check_exposure(config)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        redactor = Redactor(config.secret_values())
        configure_logging(config.log_level, redactor)
        if config.otel_enabled:
            configure_tracing("operatorx-api")
        async with open_services(config, redactor) as services:
            app.state.services = services
            yield

    app = FastAPI(title="OperatorX", version=version("operatorx"), lifespan=lifespan)
    app.add_exception_handler(OperatorXError, _expected_error)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.allowed_origins,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )
    # Checking Host defeats DNS rebinding, which would otherwise make a hostile page same-origin.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=config.allowed_hosts)
    app.include_router(system.public, prefix="/api/v1")
    api = APIRouter(prefix="/api/v1", dependencies=[Depends(guard)])
    for module in (tasks, sessions, memory, system):
        api.include_router(module.router)
    app.include_router(api)
    app.include_router(websocket.router)
    if config.web_dir:
        app.mount("/", Dashboard(directory=config.web_dir, html=True))
    return app


def run() -> None:
    """Start the server. One worker per process: a session lives in exactly one process."""
    settings = Settings()
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_config=None,
        access_log=False,
        ws_max_size=1024 * 1024,
        timeout_graceful_shutdown=SHUTDOWN_GRACE_S,
    )
