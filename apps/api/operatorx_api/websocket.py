"""The realtime channel: events out, speech and text in."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from operatorx.browser.actions import UserInput
from operatorx.events import EventEnvelope, EventType, Subscription
from operatorx.shared.errors import Conflict, NotFound, OperatorXError
from operatorx.voice import BrowserVoiceProvider, VoiceMode
from playwright.async_api import Error as PlaywrightError
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from operatorx_api.schemas import Text
from operatorx_api.security import WS_PROTOCOL, authorize_websocket
from operatorx_api.services import Services
from operatorx_api.session import LiveSession

log = logging.getLogger(__name__)
router = APIRouter()
_REPLAY_PAGE = 500
_MAX_AUDIO_BYTES = 64 * 1024
_UNAUTHORIZED, _NOT_FOUND, _ELSEWHERE, _LAGGED = 4401, 4404, 4409, 4408


class Say(BaseModel):
    type: Literal["say"]
    text: Text


class VoiceStart(BaseModel):
    type: Literal["voice.start"]
    mode: VoiceMode = "continuous"


class VoiceControl(BaseModel):
    type: Literal["voice.stop", "voice.interrupt", "voice.end_turn"]


class VoiceTranscript(BaseModel):
    """Speech recognised by the browser itself."""

    type: Literal["voice.transcript"]
    text: str = Field(max_length=4000)
    final: bool
    utterance_id: str = Field(max_length=60)


class VoiceOutputDone(BaseModel):
    type: Literal["voice.output_done"]
    utterance_id: str = Field(max_length=60)


class BrowserInput(BaseModel):
    """The user operating the live view directly. Its content is never stored or logged."""

    type: Literal["browser.input"]
    input: UserInput


ClientMessage = Annotated[
    Say | BrowserInput | VoiceStart | VoiceControl | VoiceTranscript | VoiceOutputDone,
    Field(discriminator="type"),
]
_MESSAGES: TypeAdapter[ClientMessage] = TypeAdapter(ClientMessage)


@router.websocket("/ws/v1/sessions/{session_id}")
async def session_socket(
    socket: WebSocket, session_id: str, after_seq: Annotated[int, Query(ge=0)] = 0
) -> None:
    """Replay everything after ``after_seq``, then stream live events without a gap."""
    services: Services = socket.app.state.services
    if not authorize_websocket(socket, services.settings):
        await socket.close(_UNAUTHORIZED)
        return
    offered = socket.headers.get("sec-websocket-protocol", "")
    await socket.accept(WS_PROTOCOL if WS_PROTOCOL in offered else None)
    live: LiveSession | None = None
    try:
        live = await services.sessions.get(session_id)
    except NotFound:
        await socket.close(_NOT_FOUND, "session not found")
        return
    except Conflict:
        # Another server runs this session. Follow it read-only through the event relay.
        log.info("following a remote session", extra={"session": session_id})
    # Subscribing before reading history is what makes the hand-over gap-free.
    feed = services.bus.subscribe(session_id)
    if live:
        live.viewers += 1
    sender = asyncio.create_task(_send(socket, services, session_id, feed, after_seq))
    receiver = asyncio.create_task(_receive(socket, live, services))
    try:
        await asyncio.wait({sender, receiver}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        if live:
            live.viewers -= 1
            live.touch()
        services.bus.unsubscribe(session_id, feed)
        for task in (sender, receiver):
            task.cancel()
        outcomes = await asyncio.gather(sender, receiver, return_exceptions=True)
        if live and live.viewers == 0:
            await live.stop_voice()
        for outcome in outcomes:
            expected = (WebSocketDisconnect, asyncio.CancelledError, RuntimeError)
            if isinstance(outcome, Exception) and not isinstance(outcome, expected):
                log.error("websocket failed", exc_info=outcome)


async def _send(
    socket: WebSocket, services: Services, session_id: str, feed: Subscription, after: int
) -> None:
    sent = after
    while page := await services.bus.store.read(session_id, sent, limit=_REPLAY_PAGE):
        for event in page:
            await _send_event(socket, event)
            sent = event.seq or sent
    async for event in feed:
        if event.seq is None or event.seq > sent:
            await _send_event(socket, event)
            sent = event.seq or sent
    if feed.lagged:
        await socket.close(_LAGGED, "client too slow; reconnect to replay")


async def _send_event(socket: WebSocket, event: EventEnvelope) -> None:
    await socket.send_text(event.model_dump_json())


async def _receive(socket: WebSocket, live: LiveSession | None, services: Services) -> None:
    working: set[asyncio.Task[Any]] = set()

    def start(work: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.create_task(work)
        working.add(task)
        task.add_done_callback(working.discard)

    try:
        while True:
            message = await socket.receive()
            if message["type"] == "websocket.disconnect":
                return
            if live is None:
                await socket.close(_ELSEWHERE, "this session is running on another server")
                return
            if audio := message.get("bytes"):
                if live.voice and len(audio) <= _MAX_AUDIO_BYTES:
                    await live.voice.provider.send_audio(audio)
                continue
            try:
                command = _MESSAGES.validate_json(message.get("text") or "")
            except ValidationError:
                await _problem(services, live, "The dashboard sent a message I don't know.")
                continue
            if isinstance(command, Say):
                # Classifying may call a model; keep reading so that a "stop" gets through.
                start(live.coordinator.say(command.text, "text"))
            elif isinstance(command, BrowserInput):
                start(_user_input(live, command.input, services))
            else:
                await _voice(command, live, services)
    finally:
        await asyncio.gather(*working, return_exceptions=True)


async def _voice(
    command: VoiceStart | VoiceControl | VoiceTranscript | VoiceOutputDone,
    live: LiveSession,
    services: Services,
) -> None:
    if isinstance(command, VoiceStart):
        try:
            await live.start_voice(command.mode)
        except OperatorXError as exc:
            log.warning("voice could not start", extra={"reason": str(exc)})
            await _problem(services, live, str(exc))
        return
    voice = live.voice
    if voice is None:
        return
    provider = voice.provider
    match command.type:
        case "voice.stop":
            await live.stop_voice()
        case "voice.interrupt":
            await voice.interrupt("the user pressed interrupt")
        case "voice.end_turn":
            await provider.end_turn()
        case "voice.transcript" if isinstance(provider, BrowserVoiceProvider):
            provider.client_transcript(command.text, command.final, command.utterance_id)
        case "voice.output_done" if isinstance(provider, BrowserVoiceProvider):
            provider.client_output_done(command.utterance_id)


async def _user_input(live: LiveSession, event: UserInput, services: Services) -> None:
    try:
        await live.user_input(event)
    except Conflict as exc:
        await _problem(services, live, str(exc))
    except PlaywrightError:
        await _problem(services, live, "The page did not accept that input.")


async def _problem(services: Services, live: LiveSession, message: str) -> None:
    await services.bus.publish(EventType.VOICE_ERROR, live.id, {"message": message})
