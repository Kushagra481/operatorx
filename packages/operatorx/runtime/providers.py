"""Builds the model routing table from settings. The only place that maps names to providers."""

from __future__ import annotations

from typing import get_args

from pydantic import SecretStr

from operatorx.agent.reasoning import RulesProvider
from operatorx.models import ModelProvider, ModelRole, Route
from operatorx.shared.config import ProviderName, Settings
from operatorx.shared.errors import ConfigurationError
from operatorx.voice import BrowserVoiceProvider, FakeVoiceProvider, VoiceProvider


def _key(value: SecretStr | None, variable: str) -> str:
    if value is None or not value.get_secret_value():
        raise ConfigurationError(f"{variable} is required by the configured model provider")
    return value.get_secret_value()


def _build(name: str, settings: Settings) -> ModelProvider:
    """Create a provider. Vendor SDKs are slow to import, so only the configured ones load."""
    match name:
        case "rules":
            return RulesProvider()
        case "openai":
            from operatorx.models.openai import OpenAIProvider

            return OpenAIProvider(_key(settings.openai_api_key, "OPERATORX_OPENAI_API_KEY"))
        case "openai_compatible":
            from operatorx.models.openai import OpenAICompatibleProvider

            key = settings.openai_compatible_api_key.get_secret_value()
            return OpenAICompatibleProvider(
                settings.openai_compatible_base_url,
                key,
                reasoning_effort=settings.openai_compatible_reasoning_effort,
            )
        case "anthropic":
            from operatorx.models.anthropic import AnthropicProvider

            # Without a key the SDK uses its own credential chain, such as `ant auth login`.
            configured = settings.anthropic_api_key
            return AnthropicProvider(configured.get_secret_value() if configured else None)
        case "gemini":
            from operatorx.models.gemini import GeminiProvider

            return GeminiProvider(_key(settings.gemini_api_key, "OPERATORX_GEMINI_API_KEY"))
    raise ConfigurationError(
        f"unknown model provider {name!r}; use one of {', '.join(get_args(ProviderName))}"
    )


def build_routes(settings: Settings) -> dict[ModelRole, Route]:
    """Resolve ``provider:model`` for every role, sharing one client per provider."""
    providers: dict[str, ModelProvider] = {}
    routes: dict[ModelRole, Route] = {}
    for role in ModelRole:
        spec = getattr(settings, f"model_{role.value}") or settings.model_default
        name, _, model = spec.partition(":")
        if not model:
            raise ConfigurationError(f"model setting {spec!r} must look like provider:model")
        if name not in providers:
            providers[name] = _build(name, settings)
        routes[role] = Route(provider=providers[name], model=model)
    return routes


def _required(value: str, variable: str) -> str:
    if not value:
        raise ConfigurationError(f"{variable} is required by the configured voice provider")
    return value


def build_voice(settings: Settings) -> VoiceProvider:
    """Create a voice provider for one session."""
    match settings.voice_provider:
        case "browser":
            return BrowserVoiceProvider()
        case "fake":
            return FakeVoiceProvider()
        case "openai_realtime":
            from openai import AsyncOpenAI

            from operatorx.voice.realtime import RealtimeVoiceProvider

            return RealtimeVoiceProvider(
                AsyncOpenAI(
                    api_key=_key(settings.openai_api_key, "OPERATORX_OPENAI_API_KEY"),
                    base_url=settings.realtime_base_url or None,
                ),
                model=_required(settings.realtime_model, "OPERATORX_REALTIME_MODEL"),
                transcription_model=_required(
                    settings.realtime_transcription_model, "OPERATORX_REALTIME_TRANSCRIPTION_MODEL"
                ),
                voice=settings.realtime_voice,
            )
        case "modular":
            from openai import AsyncOpenAI

            from operatorx.voice.modular import ModularVoiceProvider

            return ModularVoiceProvider(
                AsyncOpenAI(
                    api_key=settings.speech_api_key.get_secret_value(),
                    base_url=settings.speech_base_url,
                ),
                stt_model=_required(settings.stt_model, "OPERATORX_STT_MODEL"),
                tts_model=_required(settings.tts_model, "OPERATORX_TTS_MODEL"),
                voice=_required(settings.tts_voice, "OPERATORX_TTS_VOICE"),
            )


async def close_routes(routes: dict[ModelRole, Route]) -> None:
    for provider in {id(r.provider): r.provider for r in routes.values()}.values():
        await provider.close()
