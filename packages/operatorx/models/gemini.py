"""Gemini, through the official SDK."""

from __future__ import annotations

from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import BaseModel

from operatorx.models._output import validated
from operatorx.models.base import ModelError, ModelRequest, ModelResult, Usage


class GeminiProvider:
    """Gemini API via google-genai."""

    name = "gemini"

    def __init__(self, api_key: str) -> None:
        self._client = genai.Client(api_key=api_key)

    async def generate[T: BaseModel](self, model: str, request: ModelRequest[T]) -> ModelResult[T]:
        contents: list[Any] = [request.user_text()]
        if request.image:
            contents.append(genai_types.Part.from_bytes(data=request.image, mime_type="image/jpeg"))
        try:
            response = await self._client.aio.models.generate_content(
                model=model,
                contents=contents,
                config=genai_types.GenerateContentConfig(
                    system_instruction=request.system,
                    response_mime_type="application/json",
                    response_json_schema=request.output.model_json_schema(),
                    max_output_tokens=request.max_tokens,
                ),
            )
        except genai_errors.APIError as exc:
            raise ModelError(f"gemini request failed: {exc.code}") from exc
        meta = response.usage_metadata
        usage = Usage(
            input_tokens=(meta.prompt_token_count or 0) if meta else 0,
            output_tokens=(meta.candidates_token_count or 0) if meta else 0,
            cached_tokens=(meta.cached_content_token_count or 0) if meta else 0,
        )
        return ModelResult(value=validated(request, response.text), usage=usage)

    async def close(self) -> None:
        await self._client.aio.aclose()
