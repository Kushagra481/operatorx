from __future__ import annotations

import math
from array import array
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

from operatorx.voice import EchoFilter, SpokenText, VoiceEvent, VoiceEventKind
from operatorx.voice.audio import FRAME_BYTES, SAMPLE_RATE, EnergyVad, VadTransition, to_wav
from operatorx.voice.modular import ModularVoiceProvider
from operatorx.voice.realtime import RealtimeVoiceProvider

K = VoiceEventKind


def tone(level: int, ms: int) -> bytes:
    count = SAMPLE_RATE * ms // 1000
    return array("h", (int(level * math.sin(n / 8)) for n in range(count))).tobytes()


def test_vad_finds_one_utterance_and_keeps_its_beginning() -> None:
    vad = EnergyVad()
    transitions = vad.feed(tone(20, 400) + tone(8000, 500) + tone(20, 800))
    assert transitions == [VadTransition.STARTED, VadTransition.STOPPED]
    assert len(vad.captured) > len(tone(8000, 500))


def test_vad_gives_the_same_result_for_any_chunk_size() -> None:
    audio = tone(20, 200) + tone(8000, 300) + tone(20, 800)
    for size in (7, FRAME_BYTES, 5000):
        vad = EnergyVad()
        found = [t for at in range(0, len(audio), size) for t in vad.feed(audio[at : at + size])]
        assert found == [VadTransition.STARTED, VadTransition.STOPPED]


def test_vad_ignores_echo_residue_but_not_a_person_talking_over_the_agent() -> None:
    vad = EnergyVad()
    vad.feed(tone(200, 1000))
    vad.agent_speaking = True
    assert vad.feed(tone(800, 300)) == []
    assert vad.feed(tone(9000, 300)) == [VadTransition.STARTED]


def test_echo_of_the_agents_own_voice_is_ignored() -> None:
    now = [0.0]
    echo = EchoFilter(clock=lambda: now[0])
    echo.started("I need your approval to submit the application. Shall I go ahead?")
    assert echo.is_echo("need your approval to submit the application")
    assert not echo.is_echo("change the email address first")
    # A short word may be an echo or a command. Commands win.
    assert not echo.is_echo("go ahead")
    echo.finished()
    now[0] = 10
    assert not echo.is_echo("need your approval to submit the application")


class FakeSpeechClient:
    def __init__(self) -> None:
        self.audio = SimpleNamespace(
            transcriptions=SimpleNamespace(create=self._transcribe),
            speech=SimpleNamespace(with_streaming_response=SimpleNamespace(create=self._speak)),
        )
        self.uploads: list[bytes] = []

    async def _transcribe(self, *, model: str, file: tuple[str, bytes, str]) -> Any:
        self.uploads.append(file[1])
        return SimpleNamespace(text=" stop ")

    @asynccontextmanager
    async def _speak(self, **_: Any) -> AsyncIterator[Any]:
        async def chunks(size: int) -> AsyncIterator[bytes]:
            for _ in range(2):
                yield bytes(480)

        yield SimpleNamespace(iter_bytes=chunks)


async def _until(events: AsyncIterator[VoiceEvent], kind: VoiceEventKind) -> list[VoiceEvent]:
    seen = []
    async for event in events:
        seen.append(event)
        if event.kind is kind:
            break
    return seen


def _modular(client: FakeSpeechClient) -> ModularVoiceProvider:
    return ModularVoiceProvider(cast(Any, client), stt_model="s", tts_model="t", voice="v")


async def test_modular_provider_transcribes_detected_speech() -> None:
    client = FakeSpeechClient()
    provider = _modular(client)
    await provider.start_session("continuous")
    await provider.send_audio(tone(20, 200) + tone(8000, 400) + tone(20, 800))
    seen = await _until(provider.receive_events(), K.FINAL)
    await provider.close_session()
    assert [e.kind for e in seen] == [K.SPEECH_STARTED, K.SPEECH_STOPPED, K.FINAL]
    assert seen[-1].text == "stop"
    assert client.uploads[0].startswith(b"RIFF")


async def test_modular_push_to_talk_ends_when_released() -> None:
    provider = _modular(FakeSpeechClient())
    await provider.start_session("push_to_talk")
    await provider.send_audio(tone(50, 500))
    await provider.end_turn()
    seen = await _until(provider.receive_events(), K.FINAL)
    await provider.close_session()
    assert seen[-1].text == "stop"


async def test_modular_speech_streams_audio_then_completes() -> None:
    provider = _modular(FakeSpeechClient())
    await provider.speak(SpokenText(id="u1", text="Hello"))
    seen = await _until(provider.receive_events(), K.OUTPUT_COMPLETED)
    await provider.close_session()
    assert [e.kind for e in seen] == [
        K.OUTPUT_STARTED,
        K.OUTPUT_AUDIO,
        K.OUTPUT_AUDIO,
        K.OUTPUT_COMPLETED,
    ]


def test_wav_header_describes_the_audio() -> None:
    wav = to_wav(bytes(100))
    assert int.from_bytes(wav[24:28], "little") == SAMPLE_RATE


# -- realtime ----------------------------------------------------------------------------------


class FakeResponses:
    def __init__(self) -> None:
        self.created: list[Any] = []
        self.cancelled: list[str] = []

    async def create(self, *, response: Any) -> None:
        self.created.append(response)

    async def cancel(self, *, response_id: str) -> None:
        self.cancelled.append(response_id)


def _realtime() -> tuple[RealtimeVoiceProvider, FakeResponses]:
    provider = RealtimeVoiceProvider(cast(Any, None), model="m", transcription_model="t", voice="v")
    responses = FakeResponses()
    provider._connection = cast(Any, SimpleNamespace(response=responses))
    return provider, responses


def _created(response_id: str, utterance: str) -> Any:
    response = SimpleNamespace(id=response_id, metadata={"utterance_id": utterance})
    return SimpleNamespace(type="response.created", response=response)


def _audio(response_id: str) -> Any:
    return SimpleNamespace(
        type="response.output_audio.delta", response_id=response_id, delta="AAAA"
    )


async def test_realtime_partials_accumulate_into_a_final_transcript() -> None:
    provider, _ = _realtime()
    kind = "conversation.item.input_audio_transcription"
    for delta in ("Sto", "p"):
        await provider._handle(SimpleNamespace(type=f"{kind}.delta", item_id="i", delta=delta))
    await provider._handle(
        SimpleNamespace(type=f"{kind}.completed", item_id="i", transcript="Stop.")
    )
    seen = await _until(provider.receive_events(), K.FINAL)
    assert [e.text for e in seen] == ["Sto", "Stop", "Stop."]


async def test_realtime_interruption_cancels_and_discards_late_audio() -> None:
    provider, responses = _realtime()
    await provider.speak(SpokenText(id="u1", text="A long reply"))
    await provider._handle(_created("r1", "u1"))
    await provider._handle(_audio("r1"))
    await provider.interrupt_output()
    await provider._handle(_audio("r1"))
    provider._events.close()
    kinds = [e.kind async for e in provider.receive_events()]
    assert kinds == [K.OUTPUT_STARTED, K.OUTPUT_AUDIO]
    assert responses.cancelled == ["r1"]


async def test_realtime_interruption_before_acknowledgement_still_cancels() -> None:
    provider, responses = _realtime()
    await provider.speak(SpokenText(id="u1", text="Hi"))
    await provider.interrupt_output()
    await provider._handle(_created("r1", "u1"))
    assert responses.cancelled == ["r1"]
