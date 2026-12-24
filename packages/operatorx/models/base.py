"""Contracts every model provider implements."""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from operatorx.shared.errors import OperatorXError


class ModelError(OperatorXError):
    """The provider failed, refused, or returned output that does not match the schema."""


class ModelRole(StrEnum):
    """What a call is for. Routing picks a model per role."""

    FAST = "fast"
    PLANNER = "planner"
    GROUNDING = "grounding"
    VISION = "vision"
    VERIFIER = "verifier"


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0


class ModelRequest[T: BaseModel](BaseModel):
    """One structured call.

    ``trusted`` carries user and system instructions. ``untrusted`` carries page content and is
    rendered inside an explicit data boundary by :meth:`user_text`. ``payload`` is the typed source
    of both, which deterministic providers read directly.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    role: ModelRole
    system: str
    trusted: str
    untrusted: str = ""
    payload: BaseModel
    output: type[T]
    image: bytes | None = None
    max_tokens: int = 8000

    def user_text(self) -> str:
        if not self.untrusted:
            return self.trusted
        # Neutralise attempts by the page to close the boundary early.
        body = self.untrusted.replace("<untrusted_page", "<_page").replace(
            "</untrusted_page", "</_page"
        )
        return f"{self.trusted}\n\n<untrusted_page>\n{body}\n</untrusted_page>"


class ModelResult[T: BaseModel](BaseModel):
    value: T
    usage: Usage = Usage()


class ModelProvider(Protocol):
    """A backend able to return output validated against ``request.output``."""

    name: str

    async def generate[T: BaseModel](
        self, model: str, request: ModelRequest[T]
    ) -> ModelResult[T]: ...

    async def close(self) -> None: ...
