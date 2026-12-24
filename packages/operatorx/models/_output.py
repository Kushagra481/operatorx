"""Helpers shared by the hosted providers."""

from __future__ import annotations

import base64

from pydantic import BaseModel, ValidationError

from operatorx.models.base import ModelError, ModelRequest


def validated[T: BaseModel](request: ModelRequest[T], text: str | None) -> T:
    if not text:
        raise ModelError("model returned no output")
    try:
        return request.output.model_validate_json(text)
    except ValidationError as exc:
        # Error locations only: the raw output may echo page content.
        where = [".".join(map(str, e["loc"])) for e in exc.errors()][:5]
        raise ModelError(f"model output failed validation at {where}") from exc


def data_url(image: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(image).decode()
