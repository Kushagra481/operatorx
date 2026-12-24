"""Session, secret, and file endpoints."""

from __future__ import annotations

import asyncio
from pathlib import PurePath

from fastapi import APIRouter, HTTPException, UploadFile, status
from operatorx.shared.errors import ConfigurationError, NotFound
from operatorx.shared.ids import new_id

from operatorx_api.deps import ServicesDep
from operatorx_api.schemas import (
    FileView,
    Message,
    MessageResult,
    SecretCreate,
    SecretView,
    SessionCreate,
    SessionView,
)
from operatorx_api.services import Services

router = APIRouter(prefix="/sessions", tags=["sessions"])
MAX_UPLOAD_BYTES = 20 * 1024 * 1024


async def _view(session_id: str, services: Services) -> SessionView:
    row = await services.tasks.get_session(session_id)
    if row is None:
        raise NotFound(f"session {session_id} does not exist")
    live = services.sessions.peek(session_id)
    active = live.coordinator.active if live else None
    return SessionView(
        id=row.id,
        browser_profile=row.profile,
        active_task=active.task_id if active else None,
        last_seq=await services.bus.store.last_seq(session_id),
        tasks=await services.tasks.list_tasks(session_id),
    )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_session(body: SessionCreate, services: ServicesDep) -> SessionView:
    if body.browser_profile and not services.profiles.available:
        raise ConfigurationError("set OPERATORX_ENCRYPTION_KEY to save browser sessions")
    live = await services.sessions.create(body.browser_profile)
    if body.browser_profile:
        await services.tasks.audit("profile.consent", body.browser_profile, session=live.id)
    return await _view(live.id, services)


@router.get("/{session_id}")
async def get_session(session_id: str, services: ServicesDep) -> SessionView:
    return await _view(session_id, services)


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(session_id: str, services: ServicesDep) -> None:
    """Stop the session and erase its trace, tasks, checkpoints, and files."""
    await services.sessions.delete(session_id)
    await services.tasks.audit("session.deleted", session_id)


@router.post("/{session_id}/messages", status_code=status.HTTP_202_ACCEPTED)
async def say(session_id: str, body: Message, services: ServicesDep) -> MessageResult:
    """The text equivalent of speaking: starts, steers, or asks about a task."""
    live = await services.sessions.get(session_id)
    return MessageResult(intent=await live.coordinator.say(body.text, "text"))


@router.post("/{session_id}/secrets", status_code=status.HTTP_201_CREATED)
async def add_secret(session_id: str, body: SecretCreate, services: ServicesDep) -> SecretView:
    """Register a value the agent may type on one site without ever seeing it.

    It is kept in memory only, so it must be entered again after a server restart.
    """
    live = await services.sessions.get(session_id)
    live.add_secret(body.name, body.value.get_secret_value(), body.domain)
    await services.tasks.audit("secret.registered", body.name, domain=body.domain)
    return SecretView(name=body.name, domain=body.domain)


@router.post("/{session_id}/files", status_code=status.HTTP_201_CREATED)
async def add_file(session_id: str, file: UploadFile, services: ServicesDep) -> FileView:
    """Authorize one file for upload to websites. The agent cannot read any other file."""
    live = await services.sessions.get(session_id)
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "files are limited to 20 MB")
    name = PurePath((file.filename or "file").replace("\\", "/")).name[:120] or "file"
    folder = live.files_dir() / new_id("up")
    path = folder / "".join(c if c.isalnum() or c in "._- " else "_" for c in name)
    await asyncio.to_thread(folder.mkdir)
    await asyncio.to_thread(path.write_bytes, content)
    stored = live.vault.add_file(path, name)
    await services.tasks.audit("file.authorized", stored.file_id, name=name)
    return FileView(file_id=stored.file_id, name=name)
