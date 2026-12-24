"""Failure recovery: a different strategy each time, within a budget, or ask the user."""

from __future__ import annotations

import re
from enum import StrEnum

from langgraph.runtime import Runtime
from playwright.async_api import Error as PlaywrightError

from operatorx.agent.deps import AgentDeps
from operatorx.agent.reasoning.contracts import LocateInput
from operatorx.agent.state import (
    AgentState,
    ErrorRecord,
    ExecutionStatus,
    PendingAction,
    UserWait,
    active_step,
)
from operatorx.browser import ErrorKind, Observation
from operatorx.browser import actions as a
from operatorx.browser.actions import Point
from operatorx.events import EventType
from operatorx.models import ModelError
from operatorx.shared.ids import new_id


class Strategy(StrEnum):
    REOBSERVE = "reobserve"
    BACK_OFF = "back_off"
    RETURN_AND_RETRY = "return_and_retry"
    RETURN_AND_RETRY_AGAIN = "return_and_retry_again"
    DISMISS_OVERLAY = "dismiss_overlay"
    SCROLL_INTO_VIEW = "scroll_into_view"
    VISUAL_GROUNDING = "visual_grounding"
    REOPEN_BROWSER = "reopen_browser"
    REQUEST_APPROVAL = "request_approval"
    REPLAN = "replan"
    ASK_USER = "ask_user"


_S = Strategy
_LOST_TARGET = [_S.REOBSERVE, _S.BACK_OFF, _S.VISUAL_GROUNDING, _S.REPLAN]
LADDERS: dict[str, list[Strategy]] = {
    ErrorKind.STALE_ELEMENT: _LOST_TARGET,
    ErrorKind.NOT_FOUND: _LOST_TARGET,
    ErrorKind.AMBIGUOUS: [_S.REOBSERVE, _S.VISUAL_GROUNDING, _S.REPLAN],
    ErrorKind.OBSCURED: [_S.DISMISS_OVERLAY, _S.SCROLL_INTO_VIEW, _S.BACK_OFF, _S.REPLAN],
    ErrorKind.NOT_ACTIONABLE: [_S.BACK_OFF, _S.SCROLL_INTO_VIEW, _S.VISUAL_GROUNDING, _S.REPLAN],
    ErrorKind.TIMEOUT: [_S.REOBSERVE, _S.DISMISS_OVERLAY, _S.BACK_OFF, _S.REPLAN],
    ErrorKind.NAVIGATION: [_S.RETURN_AND_RETRY, _S.RETURN_AND_RETRY_AGAIN, _S.REPLAN],
    ErrorKind.BROWSER_LOST: [_S.REOPEN_BROWSER],
    ErrorKind.FORBIDDEN: [_S.REPLAN],
    ErrorKind.INVALID: [_S.BACK_OFF, _S.REPLAN],
    "loop": [_S.REPLAN],
    "model": [_S.BACK_OFF, _S.REPLAN],
}
#: Never includes accepting anything; dismissing must not agree to terms on the user's behalf.
_DISMISS = re.compile(
    r"^(close|dismiss|no,? thanks|not now|maybe later|skip|reject( all)?|decline( all)?|cancel"
    r"|got it|×|✕|x)\b|^[×✕]$",
    re.I,
)


async def recover_from_failure(state: AgentState, runtime: Runtime[AgentDeps]) -> AgentState:
    """Pick the next untried strategy for this failure and apply it."""
    deps, failure = runtime.context, state["failure"]
    step, pending = active_step(state), state["pending_action"]
    if failure is None or step is None:
        return AgentState(failure=None)
    strategy = _choose(state, failure, pending, deps)
    deps.metrics.count("recoveries_attempted")
    await deps.emit(
        EventType.RECOVERY_ATTEMPTED,
        {
            "strategy": strategy,
            "error": failure.kind,
            "message": failure.message,
            "step": step.description,
            "attempt": state["retry_count"] + 1,
        },
    )
    update = AgentState(
        failure=None,
        observation_fresh=False,
        retry_count=state["retry_count"] + 1,
        tried=[*state["tried"], f"{failure.kind}:{strategy}"],
        pending_action=None,
        recovery_note=f"The last attempt failed ({failure.message}). "
        "First check whether the page already shows this step is done. If not, try another way.",
        error_history=[
            *state["error_history"],
            failure.model_copy(update={"strategy": strategy.value}),
        ][-50:],
    )
    match strategy:
        case Strategy.REQUEST_APPROVAL if pending:
            # A new id: the blocked attempt already claimed the old one in the action ledger.
            update["pending_action"] = pending.model_copy(
                update={"escalated": True, "id": new_id("act")}
            )
        case Strategy.BACK_OFF:
            await _back_off(state, deps)
        case Strategy.RETURN_AND_RETRY | Strategy.RETURN_AND_RETRY_AGAIN:
            await _back_off(state, deps)
            await _return_to_origin(state, deps)
        case Strategy.DISMISS_OVERLAY:
            update["pending_action"] = _dismissal(state["browser_observation"])
        case Strategy.SCROLL_INTO_VIEW:
            await _scroll_to(state, pending, deps)
        case Strategy.VISUAL_GROUNDING:
            update["pending_action"] = await _locate(step.description, pending, deps)
        case Strategy.REOPEN_BROWSER:
            try:
                await deps.browser.reopen()
            except PlaywrightError as exc:
                problem = str(exc).splitlines()[0]
                update["execution_status"] = ExecutionStatus.AWAITING_USER
                update["waiting_for"] = UserWait(
                    kind="blocked", message=f"The browser could not start: {problem}"
                )
        case Strategy.REPLAN:
            update["failure"] = failure
        case Strategy.ASK_USER:
            update["execution_status"] = ExecutionStatus.AWAITING_USER
            update["waiting_for"] = UserWait(
                kind="blocked",
                message=(
                    f'I\'m stuck on "{step.description}": {failure.message}. How should I continue?'
                ),
            )
    return update


def _choose(
    state: AgentState, failure: ErrorRecord, pending: PendingAction | None, deps: AgentDeps
) -> Strategy:
    if failure.kind == ErrorKind.BLOCKED_REQUEST and pending and not pending.escalated:
        return Strategy.REQUEST_APPROVAL
    result = state["last_result"]
    uncertain = result is not None and result.message.startswith("unknown whether")
    if pending and (pending.consequential or uncertain):
        # It may already have taken effect. Repeating it could pay or send twice.
        return Strategy.ASK_USER
    if state["retry_count"] >= deps.budgets.max_step_retries:
        return Strategy.ASK_USER
    for strategy in LADDERS.get(failure.kind, [Strategy.REPLAN]):
        if strategy is Strategy.VISUAL_GROUNDING and not deps.vision_enabled:
            continue
        if f"{failure.kind}:{strategy}" not in state["tried"]:
            return strategy
    return Strategy.ASK_USER


async def _back_off(state: AgentState, deps: AgentDeps) -> None:
    """Exponential delay that ends early when the user says something."""
    await deps.mailbox.wait(timeout=min(0.25 * 2 ** state["retry_count"], 4.0))


async def _return_to_origin(state: AgentState, deps: AgentDeps) -> None:
    """After a click led to a broken page, go back so the click can be tried again."""
    result = state["last_result"]
    if result is None or not result.ok or result.action_type in ("navigate", "open_tab"):
        return
    session = await deps.browser.session()
    try:
        if session.page.url != result.url_before:
            await session.page.go_back(wait_until="domcontentloaded")
            await session.settle()
    except PlaywrightError as exc:
        await deps.emit(
            EventType.RECOVERY_ATTEMPTED,
            {
                "strategy": Strategy.RETURN_AND_RETRY,
                "error": "go_back",
                "message": str(exc).splitlines()[0],
            },
        )


def _dismissal(observation: Observation | None) -> PendingAction:
    """Close the overlay through the normal policy path."""
    controls = [
        e
        for e in (observation.elements if observation else [])
        if e.in_dialog and e.role in ("button", "link") and _DISMISS.search(e.name)
    ]
    if controls:
        target = controls[0]
        return PendingAction(
            action=a.Click(element_id=target.id),
            element_key=target.key,
            label=target.name,
            reason="Closing an overlay",
            source="recovery",
        )
    return PendingAction(
        action=a.PressKey(key="Escape"),
        label="Escape",
        reason="Closing an overlay",
        source="recovery",
    )


async def _scroll_to(state: AgentState, pending: PendingAction | None, deps: AgentDeps) -> None:
    observation = state["browser_observation"]
    element_id = getattr(pending.action, "element_id", None) if pending else None
    if observation is None or element_id is None:
        return
    executor = await deps.executor()
    await executor.execute(a.Scroll(element_id=element_id), observation)


async def _locate(
    description: str, pending: PendingAction | None, deps: AgentDeps
) -> PendingAction | None:
    """Find the target in a screenshot; prefer the semantic element under the point."""
    session = await deps.browser.session()
    observation = await session.observe()
    try:
        found = await deps.reasoner.locate(
            LocateInput(
                description=pending.label if pending and pending.label else description,
                width=observation.viewport_width,
                height=observation.viewport_height,
            ),
            await session.screenshot(),
        )
    except (ModelError, PlaywrightError):
        return None
    inside = (
        0 <= found.x < observation.viewport_width and 0 <= found.y < observation.viewport_height
    )
    if not found.found or not inside:
        return None
    hits = [
        e
        for e in observation.elements
        if e.box
        and e.box.x <= found.x <= e.box.x + e.box.width
        and e.box.y <= found.y <= e.box.y + e.box.height
    ]
    completes = pending.completes_step if pending else False
    if hits:
        target = min(hits, key=lambda e: e.box.width * e.box.height if e.box else 0)
        return PendingAction(
            action=a.Click(element_id=target.id),
            element_key=target.key,
            label=target.name,
            reason="Located visually",
            completes_step=completes,
            source="recovery",
        )
    label = pending.label if pending and pending.label else description
    return PendingAction(
        action=a.ClickPoint(point=Point(x=found.x, y=found.y), label=label[:200]),
        label=label,
        reason="Located visually",
        completes_step=completes,
        source="recovery",
    )
