"""A deterministic voice provider for tests: text in, transcripts and silent audio out."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from operatorx.shared.ids import new_id
from operatorx.voice.base import EventQueue, SpokenText, VoiceEvent, VoiceEventKind, VoiceMode

_Kind = VoiceEventKind


class FakeVoiceProvider:
    """Speaks one audio chunk per word, each released by :meth:`play`."""

    name = "fake"

    def __init__(self, *, auto_play: bool = True) -> None:
        self._events = EventQueue()
        self._auto = auto_play
        self._credits = asyncio.Semaphore(0)
        self._output: asyncio.Task[None] | None = None
        self.spoken: list[str] = []
        self.interruptions = 0
        self.audio_received = 0

    async def start_session(self, mode: VoiceMode) -> None:
        return None

    async def send_audio(self, pcm: bytes) -> None:
        self.audio_received += len(pcm)

    async def end_turn(self) -> None:
        return None

    def receive_events(self) -> AsyncIterator[VoiceEvent]:
        return self._events.stream()

    # -- the simulated person ----------------------------------------------------------------

    def hear(self, text: str, *, complete: bool = True) -> str:
        """Simulate a person saying text, word by word."""
        utterance = new_id("utt")
        self._events.put(_Kind.SPEECH_STARTED, utterance_id=utterance)
        words = text.split()
        for count in range(1, len(words) + 1):
            self._events.put(_Kind.PARTIAL, " ".join(words[:count]), utterance_id=utterance)
        if complete:
            self.finish(utterance, text)
        return utterance

    def finish(self, utterance: str, text: str) -> None:
        self._events.put(_Kind.SPEECH_STOPPED, utterance_id=utterance)
        self._events.put(_Kind.FINAL, text, utterance_id=utterance)

    # -- output ------------------------------------------------------------------------------

    def play(self, chunks: int = 1) -> None:
        """Let this many audio chunks through when auto_play is off."""
        for _ in range(chunks):
            self._credits.release()

    async def speak(self, utterance: SpokenText) -> None:
        self._output = asyncio.create_task(self._emit(utterance))

    async def _emit(self, utterance: SpokenText) -> None:
        self.spoken.append(utterance.text)
        self._events.put(_Kind.OUTPUT_STARTED, utterance.text, utterance_id=utterance.id)
        for _ in utterance.text.split():
            if not self._auto:
                await self._credits.acquire()
            self._events.put(_Kind.OUTPUT_AUDIO, audio=bytes(960), utterance_id=utterance.id)
        self._events.put(_Kind.OUTPUT_COMPLETED, utterance_id=utterance.id)

    async def interrupt_output(self) -> None:
        if self._output and not self._output.done():
            self._output.cancel()
            self.interruptions += 1

    async def close_session(self) -> None:
        if self._output:
            self._output.cancel()
            await asyncio.gather(self._output, return_exceptions=True)
        self._events.close()
