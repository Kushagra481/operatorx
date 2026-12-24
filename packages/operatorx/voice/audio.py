"""Voice activity detection on raw PCM, without a model."""

from __future__ import annotations

import asyncio
import io
import time
import wave
from array import array
from collections import deque
from collections.abc import Callable
from enum import StrEnum

from operatorx.voice.base import SAMPLE_RATE

FRAME_MS = 20
FRAME_BYTES = SAMPLE_RATE * FRAME_MS // 1000 * 2


def rms(frame: bytes) -> float:
    """Root mean square level of 16-bit PCM, from 0 to 32767."""
    samples = array("h", frame[: len(frame) // 2 * 2])
    return (sum(s * s for s in samples) / len(samples)) ** 0.5 if samples else 0.0


def to_wav(pcm: bytes) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(pcm)
    return buffer.getvalue()


class PlaybackClock:
    """Estimates when the listener finishes hearing audio that is delivered faster than it plays."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._ends = 0.0

    def add(self, pcm: bytes) -> None:
        self._ends = max(self._ends, self._clock()) + len(pcm) / (SAMPLE_RATE * 2)

    def reset(self) -> None:
        self._ends = 0.0

    async def finished(self) -> None:
        await asyncio.sleep(max(0.0, self._ends - self._clock()))


class VadTransition(StrEnum):
    STARTED = "started"
    STOPPED = "stopped"


class EnergyVad:
    """Speech start and stop from signal energy relative to an adaptive noise floor.

    While the agent is speaking the threshold rises, so the residue left by the client's echo
    cancellation does not count as an interruption but a person talking over it does.
    """

    def __init__(
        self,
        *,
        min_level: float = 300.0,
        ratio: float = 3.0,
        speaking_ratio: float = 6.0,
        start_ms: int = 60,
        stop_ms: int = 600,
        preroll_ms: int = 300,
    ) -> None:
        self._min_level = min_level
        self._ratio, self._speaking_ratio = ratio, speaking_ratio
        self._start_frames = start_ms // FRAME_MS
        self._stop_frames = stop_ms // FRAME_MS
        self._floor = min_level / ratio
        self._run = 0
        self._partial = b""
        self._recent: deque[bytes] = deque(maxlen=preroll_ms // FRAME_MS)
        self.active = False
        self.agent_speaking = False
        #: Audio of the current utterance, including the moment before it was detected.
        self.captured = bytearray()

    @property
    def threshold(self) -> float:
        ratio = self._speaking_ratio if self.agent_speaking else self._ratio
        return max(self._min_level, self._floor * ratio)

    def feed(self, pcm: bytes) -> list[VadTransition]:
        """Consume audio of any length and return the transitions it caused."""
        data = self._partial + pcm
        whole = len(data) // FRAME_BYTES * FRAME_BYTES
        self._partial = data[whole:]
        found = (self._frame(data[at : at + FRAME_BYTES]) for at in range(0, whole, FRAME_BYTES))
        return [transition for transition in found if transition]

    def _frame(self, frame: bytes) -> VadTransition | None:
        level = rms(frame)
        loud = level > self.threshold
        if self.active:
            self.captured += frame
            self._run = 0 if loud else self._run + 1
            if self._run >= self._stop_frames:
                self.active, self._run = False, 0
                return VadTransition.STOPPED
            return None
        self._recent.append(frame)
        if not loud:
            self._run = 0
            self._floor += (level - self._floor) * 0.05
            return None
        self._run += 1
        if self._run < self._start_frames:
            return None
        self.active, self._run = True, 0
        self.captured = bytearray(b"".join(self._recent))
        self._recent.clear()
        return VadTransition.STARTED
