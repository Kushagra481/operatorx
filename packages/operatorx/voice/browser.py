"""Speech handled by the user's own browser through the Web Speech API.

No audio reaches the server and no credentials are needed. The dashboard sends transcripts and
speaks the text it receives, so this provider only relays text and output progress.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from operatorx.voice.base import EventQueue, SpokenText, VoiceEvent, VoiceEventKind, VoiceMode

_Kind = VoiceEventKind


class BrowserVoiceProvider:
    name = "browser"

    def __init__(self) -> None:
        self._events = EventQueue()
        self._speaking = ""

    async def start_session(self, mode: VoiceMode) -> None:
        return None

    async def send_audio(self, pcm: bytes) -> None:
        return None  # The client never uploads audio in this mode.

    async def end_turn(self) -> None:
        return None

    def receive_events(self) -> AsyncIterator[VoiceEvent]:
        return self._events.stream()

    def client_transcript(self, text: str, final: bool, utterance_id: str) -> None:
        kind = _Kind.FINAL if final else _Kind.PARTIAL
        self._events.put(kind, text, utterance_id=utterance_id)

    def client_output_done(self, utterance_id: str) -> None:
        """The client finished speaking. A report about an older utterance is ignored."""
        if utterance_id == self._speaking:
            self._speaking = ""
            self._events.put(_Kind.OUTPUT_COMPLETED, utterance_id=utterance_id)

    async def speak(self, utterance: SpokenText) -> None:
        self._speaking = utterance.id
        self._events.put(_Kind.OUTPUT_STARTED, utterance.text, utterance_id=utterance.id)

    async def interrupt_output(self) -> None:
        self._speaking = ""

    async def close_session(self) -> None:
        self._events.close()
