"""Claude, through the official SDK."""

from __future__ import annotations

import base64
from typing import Any

import anthropic
from pydantic import BaseModel

from operatorx.models.base import ModelError, ModelRequest, ModelResult, Usage


class AnthropicProvider:
    """Claude Messages API with structured outputs and a cached system prompt."""

    name = "anthropic"

    def __init__(self, api_key: str | None) -> None:
        # With no key the SDK resolves its own credentials, e.g. from ``ant auth login``.
        self._client = anthropic.AsyncAnthropic(api_key=api_key)

    async def generate[T: BaseModel](self, model: str, request: ModelRequest[T]) -> ModelResult[T]:
        content: list[Any] = []
        if request.image:
            content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/jpeg",
                        "data": base64.b64encode(request.image).decode(),
                    },
                }
            )
        content.append({"type": "text", "text": request.user_text()})
        try:
            response = await self._client.messages.parse(
                model=model,
                max_tokens=max(request.max_tokens, 16_000),
                system=[
                    {
                        "type": "text",
                        "text": request.system,
                        "cache_control": {"type": "ephemeral"},
                    }
                ],
                messages=[{"role": "user", "content": content}],
                output_format=request.output,
            )
        except (anthropic.AnthropicError, ValueError) as exc:
            raise ModelError(f"anthropic request failed: {type(exc).__name__}") from exc
        if response.stop_reason != "end_turn" or response.parsed_output is None:
            raise ModelError(f"anthropic returned no usable output: {response.stop_reason}")
        cached = response.usage.cache_read_input_tokens or 0
        created = response.usage.cache_creation_input_tokens or 0
        return ModelResult(
            value=response.parsed_output,
            usage=Usage(
                input_tokens=response.usage.input_tokens + cached + created,
                output_tokens=response.usage.output_tokens,
                cached_tokens=cached,
            ),
        )

    async def close(self) -> None:
        await self._client.close()
