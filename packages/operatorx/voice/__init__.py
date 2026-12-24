"""Speech providers, voice activity detection, and echo suppression."""

from operatorx.voice.base import (
    SAMPLE_RATE,
    SpokenText,
    VoiceEvent,
    VoiceEventKind,
    VoiceMode,
    VoiceProvider,
)
from operatorx.voice.browser import BrowserVoiceProvider
from operatorx.voice.echo import EchoFilter
from operatorx.voice.fake import FakeVoiceProvider

__all__ = [
    "SAMPLE_RATE",
    "BrowserVoiceProvider",
    "EchoFilter",
    "FakeVoiceProvider",
    "SpokenText",
    "VoiceEvent",
    "VoiceEventKind",
    "VoiceMode",
    "VoiceProvider",
]
