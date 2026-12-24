"""How a model's claims about steps are accepted or refused before anything is executed."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from operatorx.agent.nodes.browser import _belongs_later, select_action, to_action
from operatorx.agent.reasoning import ActionDecision, ProposedAction
from operatorx.agent.reasoning.contracts import Verdict
from operatorx.agent.state import ActionRecord, PendingAction, user_named
from operatorx.browser.actions import Click, Fill, SwitchTab, action_signature

from tests.builders import element, observation, state, step

BOX = element("Email", "textbox", value="a@b.example")
FILL = Fill(element_id=BOX.id, value="a@b.example")


def _proposed(**fields: Any) -> ProposedAction:
    empty = dict.fromkeys(("element_id", "value", "url", "tab_id", "direction"))
    return ProposedAction.model_validate(empty | fields)


def _decision(kind: str, action: ProposedAction | None = None) -> ActionDecision:
    return ActionDecision.model_validate(
        {
            "kind": kind,
            "reason": "because",
            "action": action,
            "completes_step": False,
            "expected_text": None,
            "question": None,
        }
    )


async def _select(decision: ActionDecision, verdict: Verdict, **fields: Any) -> Any:
    async def answer(value: Any) -> Any:
        return value

    async def ignore(*_: Any, **__: Any) -> None:
        return None

    deps = SimpleNamespace(
        vault=SimpleNamespace(describe=list, files=list),
        mailbox=SimpleNamespace(interruptible=lambda work: work),
        reasoner=SimpleNamespace(
            select=lambda _: answer(decision), verify=lambda _: answer(verdict)
        ),
        emit=ignore,
    )
    current = step("Fill in the email")
    before = state(plan=[current], browser_observation=observation(BOX), **fields)
    if "action_history" in fields:
        before["action_history"] = [
            r.model_copy(update={"step_id": current.id}) for r in before["action_history"]
        ]
    return await select_action(before, cast(Any, SimpleNamespace(context=deps)))


@pytest.mark.parametrize(("evidence", "accepted"), [("Email", True), ("All done", False)])
async def test_step_done_needs_a_quote_from_the_page(evidence: str, accepted: bool) -> None:
    update = await _select(_decision("step_done"), Verdict(satisfied=True, evidence=evidence))
    assert bool(update.get("failure")) is not accepted
    assert ("plan" in update) is accepted


@pytest.mark.parametrize("finished", [True, False])
async def test_repeating_a_verified_action_asks_whether_the_step_is_done(finished: bool) -> None:
    done = ActionRecord(
        id="act_1",
        step_id="",
        type="fill",
        label="Email",
        signature=action_signature(FILL, BOX.key),
        ok=True,
        verified=True,
    )
    again = _decision("act", _proposed(type="fill", element_id=BOX.id, value=FILL.value))
    verdict = Verdict(satisfied=finished, evidence="a@b.example")
    update = await _select(again, verdict, action_history=[done])
    assert ("plan" in update) is finished
    assert bool(update.get("pending_action")) is not finished


@pytest.mark.parametrize(("current", "refused"), [("Open the checkout", True), ("Buy it", False)])
def test_an_irreversible_action_waits_for_its_own_step(current: str, refused: bool) -> None:
    now = step(current, irreversible=not refused)
    later = step("Click 'Place order'", irreversible=True)
    pending = PendingAction(action=Click(element_id="f0e1"), label="Place order")
    found = _belongs_later(state(plan=[now, later]), now, pending)
    assert found == (later if refused else None)


def test_empty_strings_in_optional_fields_mean_absent() -> None:
    assert to_action(_proposed(type="scroll", element_id="", direction="down")).type == "scroll"
    cleared = to_action(_proposed(type="fill", element_id="f0e1", value=""))
    assert isinstance(cleared, Fill)
    assert cleared.value == ""


def test_a_tab_named_in_the_element_field_is_understood() -> None:
    assert to_action(_proposed(type="switch_tab", element_id="tab1")) == SwitchTab(tab_id="tab1")


def test_only_the_users_words_count_as_named() -> None:
    current = state(corrections=['expect "Order  confirmed"'], observation_fresh=True)
    assert user_named(current, "order  CONFIRMED")
    assert not user_named(current, "Welcome back")
    assert not user_named(current, None)
