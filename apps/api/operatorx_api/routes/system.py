"""Health and configuration."""

from __future__ import annotations

import logging
from importlib.metadata import version

from fastapi import APIRouter, Response, status
from operatorx.shared.config import Budgets
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from operatorx_api.deps import ServicesDep
from operatorx_api.schemas import ConfigView, Health

log = logging.getLogger(__name__)
#: Mounted without authentication so that orchestrators can probe it.
public = APIRouter(tags=["system"])
router = APIRouter(tags=["system"])


@public.get("/health")
async def health(services: ServicesDep, response: Response) -> Health:
    checks = {"database": await _database_ok(services)}
    if services.settings.redis_url:
        checks["redis"] = await services.transport.healthy()
    healthy = all(checks.values())
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return Health(
        status="ok" if healthy else "degraded", version=version("operatorx"), checks=checks
    )


async def _database_ok(services: ServicesDep) -> bool:
    try:
        async with services.database.read() as session:
            await session.execute(text("SELECT 1"))
    except (SQLAlchemyError, OSError):
        log.exception("database health check failed")
        return False
    return True


@router.get("/config")
async def config(services: ServicesDep) -> ConfigView:
    return ConfigView(
        models=services.models,
        rules_only=all(label.startswith("rules:") for label in services.models.values()),
        voice_provider=services.settings.voice_provider,
        profiles_available=services.profiles.available,
        budgets=Budgets.from_settings(services.settings).model_dump(),
    )
