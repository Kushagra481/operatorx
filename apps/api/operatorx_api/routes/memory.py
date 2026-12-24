"""Controls over everything OperatorX remembers between tasks."""

from __future__ import annotations

from fastapi import APIRouter, status
from operatorx.shared.errors import NotFound

from operatorx_api.deps import ServicesDep
from operatorx_api.schemas import MemoryView, Name, PreferenceWrite, ProfilesView

router = APIRouter(tags=["memory"])


@router.get("/memory")
async def read_memory(services: ServicesDep) -> MemoryView:
    return MemoryView(
        preferences=await services.memory.preferences(), episodes=await services.memory.episodes()
    )


@router.delete("/memory")
async def clear_memory(services: ServicesDep) -> dict[str, int]:
    """Forget all preferences and past tasks."""
    removed = await services.memory.clear()
    await services.tasks.audit("memory.cleared", "all", removed=removed)
    return {"removed": removed}


@router.put("/memory/preferences/{key}", status_code=status.HTTP_204_NO_CONTENT)
async def set_preference(key: Name, body: PreferenceWrite, services: ServicesDep) -> None:
    await services.memory.set_preference(key, body.value)


@router.delete("/memory/preferences/{key}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_preference(key: Name, services: ServicesDep) -> None:
    if not await services.memory.delete_preference(key):
        raise NotFound(f"no preference named {key}")


@router.get("/browser-profiles")
async def profiles(services: ServicesDep) -> ProfilesView:
    saved = await services.profiles.list()
    return ProfilesView(available=services.profiles.available, profiles=saved)


@router.delete("/browser-profiles/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_profile(name: Name, services: ServicesDep) -> None:
    """Delete saved cookies, withdrawing the consent given when the profile was created."""
    if not await services.sessions.revoke_profile(name):
        raise NotFound(f"no browser profile named {name}")
    await services.tasks.audit("profile.deleted", name)
