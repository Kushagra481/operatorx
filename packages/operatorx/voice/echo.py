"""Keeps the agent from obeying its own voice when echo cancellation is imperfect."""

from __future__ import annotations

import re
import time
from collections import deque
from collections.abc import Callable

_WORD = re.compile(r"[a-z0-9']+")
#: How long after an utterance the microphone may still pick it up.
TAIL_S = 2.0
_MIN_WORDS = 3
_OVERLAP = 0.8


def _words(text: str) -> list[str]:
    return _WORD.findall(text.casefold())


class EchoFilter:
    """Recognises transcripts that repeat what the agent has just said.

    Short transcripts are never treated as echo. Dropping a real "stop" would be far worse than
    acting on an echoed one.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._spoken: deque[tuple[float, list[str]]] = deque(maxlen=5)
        self._current: list[str] | None = None

    def started(self, text: str) -> None:
        self._current = _words(text)

    def finished(self) -> None:
        if self._current is not None:
            self._spoken.append((self._clock(), self._current))
            self._current = None

    def is_echo(self, transcript: str) -> bool:
        heard = _words(transcript)
        if len(heard) < _MIN_WORDS:
            return False
        recent = [words for at, words in self._spoken if self._clock() - at <= TAIL_S]
        if self._current is not None:
            recent.append(self._current)
        return any(self._ordered_overlap(heard, words) >= _OVERLAP for words in recent)

    @staticmethod
    def _ordered_overlap(heard: list[str], spoken: list[str]) -> float:
        """Share of heard words that appear in the spoken text in the same order."""
        best = 0
        for start in range(len(spoken)):
            at, matched = start, 0
            for word in heard:
                if word in spoken[at : at + 4]:
                    at = spoken.index(word, at) + 1
                    matched += 1
            best = max(best, matched)
        return best / len(heard)
