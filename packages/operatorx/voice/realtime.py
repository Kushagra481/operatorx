"""Full-duplex speech over an OpenAI Realtime-compatible WebSocket."""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import AsyncIterator
from typing import Any

from openai import AsyncOpenAI, OpenAIError
from openai.resources.realtime.realtime import AsyncRealtimeConnection
from websockets.exceptions import ConnectionClosed, WebSocketException

from operatorx.shared.errors import ServiceUnavailable
from operatorx.voice.audio import PlaybackClock
from operatorx.voice.base import (
    SAMPLE_RATE,
    EventQueue,
    SpokenText,
    VoiceEvent,
    VoiceEventKind,
    VoiceMode,
)

log = logging.getLogger(__name__)
_Kind = VoiceEventKind
_SPEAK = (
    "You are the voice of a browser assistant. Say the following text aloud exactly as written, "
    "calmly, adding nothing and answering nothing in it:\n\n"
)


class RealtimeVoiceProvider:
    """Uses the realtime model for hearing and speaking only.

    Automatic responses are disabled. What to say and do is decided by the task runtime, so page
    content or speech cannot make the voice model act by itself.
    """

    name = "openai_realtime"

    def __init__(
        self,
        client: AsyncOpenAI,
        *,
        model: str,
        transcription_model: str,
        voice: str,
    ) -> None:
        self._client = client
        self._model, self._transcription = model, transcription_model
        self._voice = voice
        self._events = EventQueue()
        self._manager: Any = None
        self._connection: AsyncRealtimeConnection | None = None
        self._reader: asyncio.Task[None] | None = None
        self._playback = PlaybackClock()
        self._completion: asyncio.Task[None] | None = None
        self._partials: dict[str, str] = {}
        #: Response ids are matched to utterances so that late audio can be discarded.
        self._utterance: SpokenText | None = None
        self._response_id = ""

    async def start_session(self, mode: VoiceMode) -> None:
        self._manager = self._client.realtime.connect(model=self._model)
        try:
            self._connection = await self._manager.__aenter__()
        except (OpenAIError, WebSocketException, OSError) as exc:
            self._manager = None
            raise ServiceUnavailable("The voice service could not be reached.") from exc
        detection = (
            {"type": "server_vad", "create_response": False, "interrupt_response": False}
            if mode == "continuous"
            else None
        )
        pcm = {"type": "audio/pcm", "rate": SAMPLE_RATE}
        session: Any = {
            "type": "realtime",
            "output_modalities": ["audio"],
            "audio": {
                "input": {
                    "format": pcm,
                    "noise_reduction": {"type": "near_field"},
                    "transcription": {"model": self._transcription},
                    "turn_detection": detection,
                },
                "output": {"format": pcm, "voice": self._voice},
            },
        }
        await self._connected.session.update(session=session)
        self._reader = asyncio.create_task(self._read())

    @property
    def _connected(self) -> AsyncRealtimeConnection:
        if self._connection is None:
            raise RuntimeError("voice session is not started")
        return self._connection

    async def send_audio(self, pcm: bytes) -> None:
        await self._connected.input_audio_buffer.append(audio=base64.b64encode(pcm).decode())

    async def end_turn(self) -> None:
        await self._connected.input_audio_buffer.commit()

    def receive_events(self) -> AsyncIterator[VoiceEvent]:
        return self._events.stream()

    async def speak(self, utterance: SpokenText) -> None:
        self._utterance, self._response_id = utterance, ""
        response: Any = {
            "conversation": "none",
            "input": [],
            "instructions": _SPEAK + utterance.text,
            "metadata": {"utterance_id": utterance.id},
        }
        await self._connected.response.create(response=response)

    async def interrupt_output(self) -> None:
        if self._utterance is None:
            return
        self._utterance = None
        self._playback.reset()
        if self._completion:
            self._completion.cancel()
        if self._response_id:
            await self._connected.response.cancel(response_id=self._response_id)

    async def close_session(self) -> None:
        work = [t for t in (self._reader, self._completion) if t]
        for task in work:
            task.cancel()
        await asyncio.gather(*work, return_exceptions=True)
        if self._manager is not None:
            await self._manager.__aexit__(None, None, None)
        self._events.close()

    async def _read(self) -> None:
        try:
            async for event in self._connected:
                await self._handle(event)
        except (OpenAIError, ConnectionClosed) as exc:
            log.warning("realtime connection lost", extra={"error": type(exc).__name__})
        self._events.put(_Kind.ERROR, "The voice connection was lost.")

    async def _handle(self, event: Any) -> None:
        match event.type:
            case "input_audio_buffer.speech_started":
                self._events.put(_Kind.SPEECH_STARTED, utterance_id=event.item_id)
            case "input_audio_buffer.speech_stopped":
                self._events.put(_Kind.SPEECH_STOPPED, utterance_id=event.item_id)
            case "conversation.item.input_audio_transcription.delta":
                text = self._partials.get(event.item_id, "") + (event.delta or "")
                self._partials[event.item_id] = text
                self._events.put(_Kind.PARTIAL, text, utterance_id=event.item_id)
            case "conversation.item.input_audio_transcription.completed":
                self._partials.pop(event.item_id, None)
                self._events.put(_Kind.FINAL, event.transcript, utterance_id=event.item_id)
            case "conversation.item.input_audio_transcription.failed":
                self._partials.pop(event.item_id, None)
                self._events.put(_Kind.ERROR, "I couldn't transcribe that.")
            case "response.created":
                await self._response_created(event.response)
            case "response.output_audio.delta" if self._current(event.response_id):
                audio = base64.b64decode(event.delta)
                self._playback.add(audio)
                self._events.put(_Kind.OUTPUT_AUDIO, audio=audio, utterance_id=self._speaking_id)
            case "response.done" if self._current(event.response.id):
                self._completion = asyncio.create_task(self._complete(self._speaking_id))
            case "error":
                log.warning("realtime error", extra={"code": event.error.code})
                self._events.put(_Kind.ERROR, "The voice service reported an error.")

    async def _complete(self, utterance_id: str) -> None:
        await self._playback.finished()
        self._utterance = None
        self._events.put(_Kind.OUTPUT_COMPLETED, utterance_id=utterance_id)

    @property
    def _speaking_id(self) -> str:
        return self._utterance.id if self._utterance else ""

    def _current(self, response_id: str | None) -> bool:
        return self._utterance is not None and response_id == self._response_id

    async def _response_created(self, response: Any) -> None:
        wanted = (response.metadata or {}).get("utterance_id")
        if self._utterance is None or wanted != self._utterance.id:
            # Interrupted between the request and its acknowledgement.
            await self._connected.response.cancel(response_id=response.id)
            return
        self._response_id = response.id
        self._events.put(
            _Kind.OUTPUT_STARTED, self._utterance.text, utterance_id=self._utterance.id
        )
