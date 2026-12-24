"""Connects a voice provider to the coordinator: listening and speaking run beside the browser."""

from __future__ import annotations

import asyncio
import base64
import logging
import time
from collections import deque
from typing import Any

from operatorx.agent.instructions import is_urgent_partial
from operatorx.events import EventBus, EventType
from operatorx.runtime.coordinator import SessionCoordinator
from operatorx.voice import (
    EchoFilter,
    SpokenText,
    VoiceEvent,
    VoiceEventKind,
    VoiceMode,
    VoiceProvider,
)

log = logging.getLogger(__name__)
_Kind = VoiceEventKind
#: Older queued remarks are dropped first; stale speech is worse than none.
MAX_QUEUED = 3


class VoiceAgent:
    """Three independent loops: hearing, speaking, and handling what was said.

    None of them is awaited by the task actor. A person can therefore interrupt speech, or the
    task, at any moment, and slow speech never delays a browser action.
    """

    def __init__(
        self,
        provider: VoiceProvider,
        coordinator: SessionCoordinator,
        bus: EventBus,
        mode: VoiceMode = "continuous",
    ) -> None:
        self.provider = provider
        self.mode: VoiceMode = mode
        self._coordinator = coordinator
        self._bus = bus
        self._echo = EchoFilter()
        self._queue: deque[SpokenText] = deque(maxlen=MAX_QUEUED)
        self._queued = asyncio.Event()
        self._speaking: SpokenText | None = None
        self._quiet = asyncio.Event()
        self._quiet.set()
        self._handling: set[asyncio.Task[None]] = set()
        self._loops: list[asyncio.Task[None]] = []
        self._holding = False

    # -- lifecycle ---------------------------------------------------------------------------

    async def start(self) -> None:
        await self.provider.start_session(self.mode)
        self._loops = [asyncio.create_task(self._listen()), asyncio.create_task(self._talk())]
        await self._state("listening")

    async def close(self) -> None:
        for task in (*self._loops, *self._handling):
            task.cancel()
        await asyncio.gather(*self._loops, *self._handling, return_exceptions=True)
        self._release()
        await self.provider.close_session()
        await self._state("off")

    # -- speaking ----------------------------------------------------------------------------

    def say(self, text: str) -> None:
        """Queue speech and return at once."""
        self._queue.append(SpokenText(text=text))
        self._queued.set()

    async def _talk(self) -> None:
        while True:
            await self._queued.wait()
            while self._queue:
                utterance = self._queue.popleft()
                self._speaking = utterance
                self._quiet.clear()
                self._echo.started(utterance.text)
                await self.provider.speak(utterance)
                await self._quiet.wait()
            self._queued.clear()

    async def interrupt(self, reason: str) -> None:
        """Barge-in: silence the agent and drop whatever it was about to say."""
        utterance = self._speaking
        self._queue.clear()
        if utterance is None:
            return
        self._finished_speaking()
        started = time.perf_counter()
        # Tell the client first: it holds buffered audio that is still playing.
        await self._emit(
            EventType.VOICE_INTERRUPTED, {"utterance_id": utterance.id, "reason": reason}
        )
        await self.provider.interrupt_output()
        if actor := self._coordinator.active:
            elapsed = (time.perf_counter() - started) * 1000
            actor.deps.metrics.observe("voice_barge_in", elapsed)
        await self._state("listening")

    def _finished_speaking(self) -> None:
        self._speaking = None
        self._echo.finished()
        self._quiet.set()

    # -- hearing -----------------------------------------------------------------------------

    async def _listen(self) -> None:
        async for event in self.provider.receive_events():
            try:
                await self._receive(event)
            except Exception:
                log.exception("voice event failed", extra={"kind": event.kind})

    async def _receive(self, event: VoiceEvent) -> None:
        match event.kind:
            case _Kind.SPEECH_STARTED:
                await self.interrupt("the user started speaking")
                await self._state("hearing")
            case _Kind.SPEECH_STOPPED:
                await self._state("thinking")
            case _Kind.PARTIAL:
                await self._partial(event)
            case _Kind.FINAL:
                await self._final(event)
            case _Kind.OUTPUT_STARTED:
                await self._emit(
                    EventType.VOICE_OUTPUT_STARTED,
                    {"utterance_id": event.utterance_id, "text": event.text},
                )
                await self._state("speaking")
            case _Kind.OUTPUT_AUDIO if self._is_current(event):
                audio = base64.b64encode(event.audio).decode()
                await self._emit(
                    EventType.VOICE_OUTPUT_AUDIO,
                    {"utterance_id": event.utterance_id, "pcm16": audio},
                )
            case _Kind.OUTPUT_COMPLETED if self._is_current(event):
                self._finished_speaking()
                await self._emit(
                    EventType.VOICE_OUTPUT_COMPLETED, {"utterance_id": event.utterance_id}
                )
                await self._state("listening")
            case _Kind.ERROR:
                # A provider failure must not leave the talk loop waiting for a completion.
                self._finished_speaking()
                self._release()
                await self._emit(EventType.VOICE_ERROR, {"message": event.text})

    def _is_current(self, event: VoiceEvent) -> bool:
        return self._speaking is not None and event.utterance_id == self._speaking.id

    async def _partial(self, event: VoiceEvent) -> None:
        if not event.text or self._echo.is_echo(event.text):
            return
        # Providers without voice activity detection barge in on the first words instead.
        await self.interrupt("the user started speaking")
        if not self._holding and is_urgent_partial(event.text):
            self._holding = True
            self._coordinator.hold()
        await self._emit(
            EventType.VOICE_TRANSCRIPT_PARTIAL,
            {"utterance_id": event.utterance_id, "text": event.text},
        )

    async def _final(self, event: VoiceEvent) -> None:
        text = event.text.strip()
        if not text or self._echo.is_echo(text):
            self._release()
            await self._state("listening")
            return
        await self.interrupt("the user spoke")
        await self._emit(
            EventType.VOICE_TRANSCRIPT_FINAL, {"utterance_id": event.utterance_id, "text": text}
        )
        # Classifying may need a model call, so it must not stop this loop from hearing "stop".
        task = asyncio.create_task(self._handle(text))
        self._handling.add(task)
        task.add_done_callback(self._handling.discard)

    async def _handle(self, text: str) -> None:
        try:
            await self._coordinator.say(text, "voice")
        except Exception:
            log.exception("could not handle a spoken instruction")
            await self._emit(EventType.VOICE_ERROR, {"message": "I couldn't act on that."})
        finally:
            self._release()
            await self._state("speaking" if self._speaking else "listening")

    def _release(self) -> None:
        if self._holding:
            self._holding = False
            self._coordinator.release_hold()

    # -- events ------------------------------------------------------------------------------

    async def _state(self, state: str) -> None:
        await self._emit(
            EventType.VOICE_STATE,
            {"state": state, "provider": self.provider.name, "mode": self.mode},
        )

    async def _emit(self, type_: EventType, payload: dict[str, Any]) -> None:
        await self._bus.publish(type_, self._coordinator.session_id, payload)
