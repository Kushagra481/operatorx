"""Small factories for observations and state, so tests state only what matters."""

from __future__ import annotations

from typing import Any

from operatorx.agent.state import AgentState, ExecutionStatus, PlanStep, initial_state
from operatorx.browser.observation import Element, Form, Observation


def element(name: str, role: str = "button", **fields: Any) -> Element:
    return Element.model_validate({"id": "f0e1", "role": role, "name": name, "tag": role} | fields)


def observation(*elements: Element, **fields: Any) -> Observation:
    return Observation(
        **(
            {"url": "https://shop.example/page", "title": "Page", "elements": list(elements)}
            | fields
        )
    )


def form(**fields: Any) -> Form:
    return Form(**({"index": 0, "method": "post"} | fields))


def state(**fields: Any) -> AgentState:
    base = initial_state("task_1", "ses_1", "a goal")
    base["execution_status"] = ExecutionStatus.RUNNING
    return base | AgentState(**fields)


def step(description: str = "do it", **fields: Any) -> PlanStep:
    return PlanStep(description=description, **fields)
