from __future__ import annotations

from typing import Any, cast

import pytest
from operatorx.agent.reasoning.contracts import Verdict
from operatorx.agent.state import PendingAction, StateChange
from operatorx.agent.verification import compare, verify
from operatorx.browser import ActionResult, ErrorKind
from operatorx.browser import actions as a

from tests.builders import element, observation

CLICK = PendingAction(action=a.Click(element_id="f0e1"), completes_step=True)
CHANGED = StateChange(changed=True)


class Deps:
    """Only what verification touches: a model whose verdict the test controls."""

    def __init__(self, verdict: Verdict | None = None) -> None:
        self.verdict = verdict
        self.reasoner = self

    async def executor(self) -> None:
        return None

    async def verify(self, _: object) -> Verdict:
        assert self.verdict is not None, "the model must not be consulted here"
        return self.verdict


async def _verify(pending: PendingAction, change: StateChange, after: Any, **options: Any):
    result = options.pop("result", ActionResult(ok=True, action_type=pending.action.type))
    deps = cast(Any, Deps(options.pop("verdict", None)))
    record, _, error = await verify(pending, result, change, "Before", after, "the step", deps)
    return record, error


async def test_a_click_that_changes_nothing_is_not_success() -> None:
    record, error = await _verify(CLICK, StateChange(), observation())
    assert not record.passed
    assert error is ErrorKind.NOT_ACTIONABLE


async def test_execution_failure_is_reported_as_such() -> None:
    failed = ActionResult(ok=False, action_type="click", error=ErrorKind.TIMEOUT, message="slow")
    record, error = await _verify(CLICK, CHANGED, observation(), result=failed)
    assert (record.passed, error) == (False, ErrorKind.TIMEOUT)


async def test_new_page_error_fails_the_action() -> None:
    change = StateChange(changed=True, new_errors=["Email is required"])
    record, _ = await _verify(CLICK, change, observation(errors=["Email is required"]))
    assert not record.passed
    assert "Email is required" in record.evidence


async def test_model_claim_without_evidence_on_the_page_is_rejected() -> None:
    lie = Verdict(satisfied=True, evidence="Order confirmed")
    record, _ = await _verify(CLICK, CHANGED, observation(text="Cart is empty"), verdict=lie)
    assert not record.passed


async def test_model_claim_with_evidence_is_accepted() -> None:
    honest = Verdict(satisfied=True, evidence="order CONFIRMED")
    record, _ = await _verify(CLICK, CHANGED, observation(text="Order  confirmed!"), verdict=honest)
    assert record.passed


@pytest.mark.parametrize(("value", "passed"), [("Remote", True), ("Any", False)])
async def test_select_is_checked_against_the_live_value(value: str, passed: bool) -> None:
    menu = element("Work type", "combobox", value=value)
    pending = PendingAction(
        action=a.SelectOption(element_id="f0e1", option="Remote"), element_key=menu.key
    )
    record, _ = await _verify(pending, CHANGED, observation(menu))
    assert record.passed is passed


def test_compare_reports_only_new_errors() -> None:
    change = compare(observation(errors=["old"]), observation(errors=["old", "new"]))
    assert change.changed
    assert change.new_errors == ["new"]


@pytest.mark.parametrize(
    ("evidence", "passed"),
    [("Headings: ['Laptops']", True), ("Headings: ['Phones']", False), ("Headings:", False)],
)
async def test_evidence_may_use_the_layout_the_model_was_shown(evidence: str, passed: bool) -> None:
    claim = Verdict(satisfied=True, evidence=evidence)
    record, _ = await _verify(CLICK, CHANGED, observation(headings=["Laptops"]), verdict=claim)
    assert record.passed is passed


@pytest.mark.parametrize("required", [True, False])
async def test_only_text_the_user_named_is_a_requirement(required: bool) -> None:
    pending = PendingAction(
        action=a.Navigate(url="https://shop.example/page"),
        expected_text="Welcome",
        expected_required=required,
    )
    deps = cast(Any, Deps(Verdict(satisfied=False, evidence="no")))
    pending = pending.model_copy(update={"completes_step": True})
    result = ActionResult(ok=True, action_type="navigate")
    checks = pytest.MonkeyPatch()
    checks.setattr("operatorx.agent.verification.checks._await_text", _unchanged)
    record, *_ = await verify(pending, result, CHANGED, "Before", observation(), "the step", deps)
    checks.undo()
    assert record.passed is not required


async def _unchanged(_text: str, after: Any, _deps: Any) -> Any:
    return after


async def test_a_scroll_that_moves_nothing_is_not_success() -> None:
    pending = PendingAction(action=a.Scroll(direction="down"))
    record, _ = await _verify(pending, StateChange(), observation())
    assert not record.passed
    record, _ = await _verify(pending, CHANGED, observation())
    assert record.passed
