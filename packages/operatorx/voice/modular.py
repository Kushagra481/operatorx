"""Speech built from separate transcription and synthesis services.

Works with any server that implements OpenAI's audio endpoints, including self-hosted ones. Voice
activity detection runs in this process.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator

from openai import AsyncOpenAI, OpenAIError

from operatorx.shared.ids import new_id
from operatorx.voice.audio import EnergyVad, PlaybackClock, VadTransition, to_wav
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
#: New speech required before transcribing the unfinished utterance again.
_PARTIAL_BYTES = SAMPLE_RATE * 2 * 7 // 10
_MIN_BYTES = SAMPLE_RATE * 2 // 5
_CHUNK_BYTES = 4800


class ModularVoiceProvider:
    name = "modular"

    def __init__(
        self,
        client: AsyncOpenAI,
        *,
        stt_model: str,
        tts_model: str,
        voice: str,
        vad: EnergyVad | None = None,
    ) -> None:
        self._client = client
        self._stt, self._tts, self._voice = stt_model, tts_model, voice
        self._vad = vad or EnergyVad()
        self._events = EventQueue()
        self._playback = PlaybackClock()
        self._mode: VoiceMode = "continuous"
        self._utterance = ""
        self._pressed = bytearray()
        self._transcribed = 0
        self._partial: asyncio.Task[None] | None = None
        self._output: asyncio.Task[None] | None = None
        self._finals: set[asyncio.Task[None]] = set()

    async def start_session(self, mode: VoiceMode) -> None:
        self._mode = mode

    def receive_events(self) -> AsyncIterator[VoiceEvent]:
        return self._events.stream()

    # -- hearing -----------------------------------------------------------------------------

    async def send_audio(self, pcm: bytes) -> None:
        if self._mode == "push_to_talk":
            if not self._pressed:
                self._begin()
            self._pressed += pcm
            self._maybe_partial(self._pressed)
            return
        for transition in self._vad.feed(pcm):
            if transition is VadTransition.STARTED:
                self._begin()
            else:
                self._finish(bytes(self._vad.captured))
        if self._vad.active:
            self._maybe_partial(self._vad.captured)

    async def end_turn(self) -> None:
        if self._pressed:
            audio, self._pressed = bytes(self._pressed), bytearray()
            self._finish(audio)

    def _begin(self) -> None:
        self._utterance, self._transcribed = new_id("utt"), 0
        self._events.put(_Kind.SPEECH_STARTED, utterance_id=self._utterance)

    def _maybe_partial(self, audio: bytearray) -> None:
        busy = self._partial is not None and not self._partial.done()
        if busy or len(audio) - self._transcribed < _PARTIAL_BYTES:
            return
        self._transcribed = len(audio)
        work = self._transcribe(bytes(audio), _Kind.PARTIAL, self._utterance)
        self._partial = asyncio.create_task(work)

    def _finish(self, audio: bytes) -> None:
        if self._partial:
            self._partial.cancel()  # Its text would arrive after the final transcript.
        self._events.put(_Kind.SPEECH_STOPPED, utterance_id=self._utterance)
        if len(audio) < _MIN_BYTES:
            self._events.put(_Kind.FINAL, "", utterance_id=self._utterance)
            return
        task = asyncio.create_task(self._transcribe(audio, _Kind.FINAL, self._utterance))
        self._finals.add(task)
        task.add_done_callback(self._finals.discard)

    async def _transcribe(self, pcm: bytes, kind: VoiceEventKind, utterance: str) -> None:
        try:
            result = await self._client.audio.transcriptions.create(
                model=self._stt, file=("speech.wav", to_wav(pcm), "audio/wav")
            )
        except OpenAIError as exc:
            log.warning("transcription failed", extra={"error": type(exc).__name__})
            if kind is _Kind.FINAL:
                self._events.put(_Kind.ERROR, "I couldn't transcribe that.")
                self._events.put(_Kind.FINAL, "", utterance_id=utterance)
            return
        self._events.put(kind, result.text.strip(), utterance_id=utterance)

    # -- speaking ----------------------------------------------------------------------------

    async def speak(self, utterance: SpokenText) -> None:
        self._vad.agent_speaking = True
        self._output = asyncio.create_task(self._synthesise(utterance))

    async def _synthesise(self, utterance: SpokenText) -> None:
        self._events.put(_Kind.OUTPUT_STARTED, utterance.text, utterance_id=utterance.id)
        try:
            async with self._client.audio.speech.with_streaming_response.create(
                model=self._tts, voice=self._voice, input=utterance.text, response_format="pcm"
            ) as response:
                async for chunk in response.iter_bytes(_CHUNK_BYTES):
                    self._playback.add(chunk)
                    self._events.put(_Kind.OUTPUT_AUDIO, audio=chunk, utterance_id=utterance.id)
            await self._playback.finished()
        except OpenAIError as exc:
            log.warning("speech synthesis failed", extra={"error": type(exc).__name__})
            self._events.put(_Kind.ERROR, "Speech is unavailable; replies are shown as text.")
        finally:
            self._vad.agent_speaking = False
        self._events.put(_Kind.OUTPUT_COMPLETED, utterance_id=utterance.id)

    async def interrupt_output(self) -> None:
        if self._output:
            self._output.cancel()
        self._playback.reset()

    async def close_session(self) -> None:
        work = [t for t in (self._partial, self._output, *self._finals) if t]
        for task in work:
            task.cancel()
        await asyncio.gather(*work, return_exceptions=True)
        self._events.close()
