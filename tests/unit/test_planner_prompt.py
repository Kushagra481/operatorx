"""What the planner is told about corrections."""

from __future__ import annotations

from typing import Any, cast

from operatorx.agent.reasoning.contracts import PlanInput, PlanOutput
from operatorx.agent.reasoning.reasoner import Reasoner


async def test_a_correction_to_finished_work_reaches_the_planner_as_new() -> None:
    sent: list[Any] = []

    class Router:
        async def generate(self, request: Any) -> PlanOutput:
            sent.append(request)
            return PlanOutput(steps=[], missing_information=[])

    data = PlanInput(
        goal="Write to Sam",
        completed=["Fill in Sam as the recipient"],
        new_corrections=["Send it to Kim instead"],
    )
    await Reasoner(cast(Any, Router())).plan(data)
    done, _, new = sent[0].trusted.partition("New corrections, not applied yet")
    assert "Fill in Sam as the recipient" in done
    assert "Send it to Kim instead" in new
