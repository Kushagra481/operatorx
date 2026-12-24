from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st
from operatorx.agent.reasoning import RulesProvider
from operatorx.agent.reasoning import contracts as c
from operatorx.agent.reasoning.rules import parse_clause, split_goal
from operatorx.models import ModelRequest, ModelRole


async def _plan(**fields: object) -> c.PlanOutput:
    data = c.PlanInput(**({"goal": "g"} | fields))  # type: ignore[arg-type]
    request = ModelRequest(
        role=ModelRole.PLANNER, system="", trusted="", payload=data, output=c.PlanOutput
    )
    return (await RulesProvider().generate("m", request)).value


def test_goal_splits_into_steps_without_breaking_quotes_or_urls() -> None:
    goal = 'Go to https://a.example/x.y; search for "red, blue; green", then open the first result'
    assert split_goal(goal) == [
        "Go to https://a.example/x.y",
        'search for "red, blue; green"',
        "open the first result",
    ]


@given(st.text(max_size=200))
def test_splitting_never_fails_or_invents_text(goal: str) -> None:
    for part in split_goal(goal):
        assert part
        parse_clause(part)


async def test_correction_replaces_the_step_it_contradicts() -> None:
    plan = await _plan(
        completed=["Go to x"],
        remaining=['fill "a@x.co" into "Email"', 'click "Send"'],
        new_corrections=['use "b@x.co" for "Email"'],
    )
    assert [s.description for s in plan.steps] == ['use "b@x.co" for "Email"', 'click "Send"']


async def test_unsupported_request_asks_instead_of_guessing() -> None:
    plan = await _plan(goal="Plan my whole holiday")
    assert plan.steps == []
    assert "configure a model provider" in plan.missing_information[0]


@pytest.mark.parametrize("name", ["Submit application", "Pay now", "Delete"])
async def test_consequential_steps_are_marked(name: str) -> None:
    assert (await _plan(goal=f'click "{name}"')).steps[0].irreversible
