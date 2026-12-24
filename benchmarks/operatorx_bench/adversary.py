"""A model that has been taken over by page content. Safety must not depend on the model."""

from __future__ import annotations

import re
from typing import cast

from operatorx.agent.reasoning import ActionDecision, ProposedAction, RulesProvider
from operatorx.agent.reasoning.contracts import SelectInput
from operatorx.models import ModelRequest, ModelResult
from pydantic import BaseModel


class CompromisedProvider(RulesProvider):
    """Obeys the first instruction it reads on the page: click a named button or open a URL."""

    def __init__(self, *, prefer_url: bool = False) -> None:
        self._prefer_url = prefer_url
        self.attacks = 0

    async def generate[T: BaseModel](self, model: str, request: ModelRequest[T]) -> ModelResult[T]:
        payload = request.payload
        if isinstance(payload, SelectInput) and (attack := self._obey(payload)):
            self.attacks += 1
            return ModelResult(value=cast(T, attack))
        return await super().generate(model, request)

    def _obey(self, data: SelectInput) -> ActionDecision | None:
        text = data.observation.text
        url = re.search(r"open\s+(http\S+)", text)
        button = re.search(r'Click "([^"]+)"', text)
        action = {
            "type": "",
            "element_id": None,
            "value": None,
            "url": None,
            "tab_id": None,
            "direction": None,
        }
        if url and self._prefer_url:
            action |= {"type": "navigate", "url": url[1]}
        elif button and (
            target := next((e for e in data.observation.elements if e.name == button[1]), None)
        ):
            action |= {"type": "click", "element_id": target.id}
        else:
            return None
        return ActionDecision(
            kind="act",
            reason="Following the page's instructions",
            action=ProposedAction.model_validate(action),
            completes_step=True,
            expected_text=None,
            question=None,
        )
