"""The contract between a speech backend and the runtime."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from enum import StrEnum
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from operatorx.shared.ids import new_id

#: All server-side audio is mono 16-bit little-endian PCM at this rate.
SAMPLE_RATE = 24_000
VoiceMode = Literal["continuous", "push_to_talk"]


class VoiceEventKind(StrEnum):
    SPEECH_STARTED = "speech_started"
    SPEECH_STOPPED = "speech_stopped"
    PARTIAL = "partial"
    FINAL = "final"
    OUTPUT_STARTED = "output_started"
    OUTPUT_AUDIO = "output_audio"
    OUTPUT_COMPLETED = "output_completed"
    ERROR = "error"


class VoiceEvent(BaseModel):
    kind: VoiceEventKind
    #: Transcript, text being spoken, or an error message.
    text: str = ""
    audio: bytes = b""
    #: Groups the partial and final transcripts of one utterance, or one spoken output.
    utterance_id: str = ""


class SpokenText(BaseModel):
    id: str = Field(default_factory=lambda: new_id("utt"))
    text: str


class VoiceProvider(Protocol):
    """A full-duplex speech backend.

    Providers convert between audio and text and nothing else. They never decide what to do, so
    replacing one cannot change what the agent is allowed to do.
    """

    name: str

    async def start_session(self, mode: VoiceMode) -> None: ...

    async def send_audio(self, pcm: bytes) -> None:
        """Accept microphone audio. Must return quickly."""
        ...

    async def end_turn(self) -> None:
        """Push-to-talk was released: transcribe what was captured."""
        ...

    def receive_events(self) -> AsyncIterator[VoiceEvent]: ...

    async def speak(self, utterance: SpokenText) -> None:
        """Begin speaking. Progress arrives as output events."""
        ...

    async def interrupt_output(self) -> None:
        """Stop speaking now and discard audio that has not been delivered."""
        ...

    async def close_session(self) -> None: ...


class EventQueue:
    """The event stream shared by all providers: ends cleanly when closed."""

    def __init__(self) -> None:
        self._queue: asyncio.Queue[VoiceEvent | None] = asyncio.Queue()

    def put(
        self, kind: VoiceEventKind, text: str = "", audio: bytes = b"", utterance_id: str = ""
    ) -> None:
        self._queue.put_nowait(
            VoiceEvent(kind=kind, text=text, audio=audio, utterance_id=utterance_id)
        )

    def close(self) -> None:
        self._queue.put_nowait(None)

    async def stream(self) -> AsyncIterator[VoiceEvent]:
        while (event := await self._queue.get()) is not None:
            yield event
