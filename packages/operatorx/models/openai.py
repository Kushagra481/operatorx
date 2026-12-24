"""OpenAI and OpenAI-compatible endpoints."""

from __future__ import annotations

import json
from typing import Any

import openai
from openai.lib._pydantic import to_strict_json_schema
from pydantic import BaseModel, ValidationError

from operatorx.models._output import data_url, validated
from operatorx.models.base import ModelError, ModelRequest, ModelResult, Usage


class OpenAIProvider:
    """OpenAI Responses API."""

    name = "openai"

    def __init__(self, api_key: str) -> None:
        self._client = openai.AsyncOpenAI(api_key=api_key)

    async def generate[T: BaseModel](self, model: str, request: ModelRequest[T]) -> ModelResult[T]:
        content: list[Any] = [{"type": "input_text", "text": request.user_text()}]
        if request.image:
            content.append(
                {
                    "type": "input_image",
                    "detail": "auto",
                    "image_url": data_url(request.image),
                }
            )
        try:
            response = await self._client.responses.parse(
                model=model,
                instructions=request.system,
                input=[{"role": "user", "content": content}],
                text_format=request.output,
                max_output_tokens=request.max_tokens,
                store=False,
            )
        except (openai.OpenAIError, ValidationError) as exc:
            raise ModelError(f"openai request failed: {type(exc).__name__}") from exc
        if response.output_parsed is None:
            raise ModelError("openai returned a refusal or incomplete output")
        usage = Usage()
        if response.usage:
            usage = Usage(
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
                cached_tokens=response.usage.input_tokens_details.cached_tokens,
            )
        return ModelResult(value=response.output_parsed, usage=usage)

    async def close(self) -> None:
        await self._client.close()


class OpenAICompatibleProvider:
    """Chat Completions endpoints such as vLLM, Ollama, LM Studio, or llama.cpp."""

    name = "openai_compatible"

    def __init__(self, base_url: str, api_key: str, reasoning_effort: str = "") -> None:
        self._client = openai.AsyncOpenAI(base_url=base_url, api_key=api_key)
        # Not every server knows this field, so it is sent only when configured.
        self._extra = {"reasoning_effort": reasoning_effort} if reasoning_effort else None

    async def generate[T: BaseModel](self, model: str, request: ModelRequest[T]) -> ModelResult[T]:
        schema = to_strict_json_schema(request.output)
        # Local servers use the schema only to constrain the output. The model never sees it, and
        # with it the meaning of each field, unless the prompt includes it.
        system = f"{request.system}\nReply with compact JSON for this schema:\n{json.dumps(schema)}"
        content: list[Any] = [{"type": "text", "text": request.user_text()}]
        if request.image:
            content.append({"type": "image_url", "image_url": {"url": data_url(request.image)}})
        try:
            response = await self._client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": content},
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": request.output.__name__,
                        "schema": schema,
                        "strict": True,
                    },
                },
                max_tokens=request.max_tokens,
                extra_body=self._extra,
            )
        except openai.OpenAIError as exc:
            raise ModelError(f"endpoint request failed: {type(exc).__name__}") from exc
        if not response.choices:
            raise ModelError("endpoint returned no choices")
        usage = Usage()
        if response.usage:
            usage = Usage(
                input_tokens=response.usage.prompt_tokens,
                output_tokens=response.usage.completion_tokens,
            )
        choice = response.choices[0]
        if choice.finish_reason == "length":
            raise ModelError("output was cut off; the model may be thinking for too long")
        value = validated(request, choice.message.content)
        return ModelResult(value=value, usage=usage)

    async def close(self) -> None:
        await self._client.close()
