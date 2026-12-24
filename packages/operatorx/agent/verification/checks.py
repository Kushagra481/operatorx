"""Verification pipeline: execution, postcondition, state change, then semantics if needed."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Literal
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError

from operatorx.agent.deps import AgentDeps
from operatorx.agent.reasoning.contracts import VERIFIER_ELEMENTS, VerifyInput
from operatorx.agent.state import PendingAction, StateChange, VerificationRecord
from operatorx.browser import actions as a
from operatorx.browser.actions import ActionResult, ErrorKind
from operatorx.browser.observation import Observation
from operatorx.models import ModelError

TEXT_TIMEOUT_MS = 4000
_LAYOUT_LABEL = re.compile(
    r"^(URL|Title|Tabs|Open dialogs|Errors|Status|Headings|Scroll|Elements|Text):\s*", re.I
)
Method = Literal["execution", "postcondition", "state_change", "semantic"]


def compare(before: Observation | None, after: Observation) -> StateChange:
    """Structural difference between two observations."""
    if before is None:
        return StateChange(changed=True, url_changed=True)
    known = {d.name + d.text for d in before.dialogs}
    return StateChange(
        changed=before.fingerprint != after.fingerprint,
        url_changed=before.url != after.url,
        new_errors=[e for e in after.errors if e not in before.errors],
        new_dialogs=[d.name or d.text[:80] for d in after.dialogs if d.name + d.text not in known],
    )


def contains(observation: Observation, text: str) -> bool:
    """Whether text is visible anywhere the observation covers."""
    wanted = _flat(text)
    parts = [
        observation.title,
        observation.text,
        *observation.headings,
        *observation.errors,
        *observation.statuses,
        *(d.name + " " + d.text for d in observation.dialogs),
        *(f"{e.name} {e.value}" for e in observation.elements),
    ]
    return bool(wanted) and any(wanted in _flat(part) for part in parts)


def quotes(observation: Observation, evidence: str) -> bool:
    """Whether a model's evidence is really on the page.

    Models often quote the page in the layout they were shown, such as ``Headings: ['Laptops']``.
    A layout label on its own proves nothing, so it is removed first.
    """
    quote = _LAYOUT_LABEL.sub("", evidence.strip())
    shown = observation.render(max_elements=VERIFIER_ELEMENTS)
    return contains(observation, quote) or (bool(_flat(quote)) and _flat(quote) in _flat(shown))


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def _same_place(wanted: str, actual: str) -> bool:
    a_, b = urlsplit(wanted), urlsplit(actual)
    host_a, host_b = (h.removeprefix("www.") for h in (a_.hostname or "", b.hostname or ""))
    return host_a == host_b or host_a.endswith("." + host_b) or host_b.endswith("." + host_a)


def _postcondition(
    pending: PendingAction, result: ActionResult, after: Observation
) -> tuple[bool, str] | None:
    """Deterministic check for the action type, or None when only side effects can tell."""
    element = after.by_key(pending.element_key) if pending.element_key else None
    match pending.action:
        case a.Navigate(url=url) | a.OpenTab(url=url):
            return _same_place(url, after.url), f"at {after.url}"
        case a.SelectOption(option=option) if element:
            return element.value == option, f"{element.name} is {element.value!r}"
        case a.Check() if element:
            return element.checked is True, f"{element.name} checked={element.checked}"
        case a.Uncheck() if element:
            return element.checked is False, f"{element.name} checked={element.checked}"
        case a.UploadFile() if element:
            return element.has_value, f"{element.name} has a file: {element.has_value}"
        case a.SwitchTab(tab_id=tab_id):
            return after.active_tab == tab_id, f"active tab is {after.active_tab}"
        case a.CloseTab(tab_id=tab_id):
            return tab_id not in {t.id for t in after.tabs}, f"{len(after.tabs)} tabs open"
        case a.ExtractContent():
            return bool(result.extracted), "page content read"
        case a.Scroll() | a.Hover() | a.WaitFor() | a.CaptureScreenshot():
            return True, "completed"
    return None


async def verify(
    pending: PendingAction,
    result: ActionResult,
    change: StateChange,
    before_title: str,
    after: Observation,
    step: str,
    deps: AgentDeps,
) -> tuple[VerificationRecord, Observation, ErrorKind | None]:
    """Decide whether an executed action worked.

    Returns the record, a possibly newer observation, and an error kind for recovery on failure.
    """

    def record(passed: bool, method: Method, evidence: str) -> VerificationRecord:
        return VerificationRecord(
            action_id=pending.id,
            step_id="",
            passed=passed,
            method=method,
            evidence=evidence[:300],
        )

    if not result.ok:
        return record(False, "execution", result.message), after, result.error
    if result.http_status and result.http_status >= 400:
        evidence = f"the site answered HTTP {result.http_status}"
        return record(False, "postcondition", evidence), after, ErrorKind.NAVIGATION

    if isinstance(pending.action, a.Scroll) and not change.changed:
        evidence = "the page cannot scroll further; click what is listed or use extract_content"
        return record(False, "state_change", evidence), after, ErrorKind.NOT_ACTIONABLE

    executor = await deps.executor()
    if isinstance(pending.action, a.Fill | a.Type):
        # Read the live field: values of sensitive fields are absent from observations.
        element = after.by_key(pending.element_key)
        if element is not None:
            matches = await executor.field_matches(after, element.id, pending.action.value)
            evidence = f"{element.name} {'holds' if matches else 'does not hold'} the value"
            return (
                record(matches, "postcondition", evidence),
                after,
                None if matches else ErrorKind.NOT_ACTIONABLE,
            )
    outcome = _postcondition(pending, result, after)
    if outcome and not outcome[0]:
        return record(False, "postcondition", outcome[1]), after, ErrorKind.NOT_ACTIONABLE

    effect = change.changed or result.opened_tabs or result.downloads or result.dialogs
    if pending.expected_text and not contains(after, pending.expected_text):
        after = await _await_text(pending.expected_text, after, deps)
    if (
        pending.expected_text
        and contains(after, pending.expected_text)
        and (effect or outcome or not change.expected_before)
    ):
        return record(True, "postcondition", f"page shows {pending.expected_text!r}"), after, None

    if change.new_errors:
        message = f"the page reports: {change.new_errors[0]}"
        return record(False, "postcondition", message), after, ErrorKind.INVALID
    if outcome and not (pending.expected_text and pending.expected_required):
        return record(True, "postcondition", outcome[1]), after, None
    if not effect:
        return (
            record(False, "state_change", "nothing on the page changed"),
            after,
            ErrorKind.NOT_ACTIONABLE,
        )
    if not pending.completes_step:
        return record(True, "state_change", _describe(change, after)), after, None
    return await _semantic(pending, step, before_title, after, deps, record)


async def _await_text(text: str, after: Observation, deps: AgentDeps) -> Observation:
    session = await deps.browser.session()
    try:
        await session.page.get_by_text(text).first.wait_for(timeout=TEXT_TIMEOUT_MS)
    except PlaywrightError:
        return after
    return await session.observe()


async def _semantic(
    pending: PendingAction,
    step: str,
    before_title: str,
    after: Observation,
    deps: AgentDeps,
    record: Callable[[bool, Method, str], VerificationRecord],
) -> tuple[VerificationRecord, Observation, ErrorKind | None]:
    """Judge the finished step from the page. A failed check goes to recovery."""
    action = f"{pending.action.type} {pending.label}"
    passed, evidence = await confirm(step, action, before_title, after, deps)
    return record(passed, "semantic", evidence), after, None if passed else ErrorKind.INVALID


async def confirm(
    step: str, action: str, before_title: str, page: Observation, deps: AgentDeps
) -> tuple[bool, str]:
    """Ask a model whether a step is done, accepting yes only with a quote found on the page."""
    try:
        verdict = await deps.reasoner.verify(
            VerifyInput(step=step, action=action, before=before_title, observation=page)
        )
    except ModelError as exc:
        return False, f"verifier unavailable: {exc}"
    if verdict.satisfied:
        found = quotes(page, verdict.evidence)
        return found, verdict.evidence if found else "evidence was not on the page"
    return False, f"the page does not show it yet: {verdict.evidence}"


def _describe(change: StateChange, after: Observation) -> str:
    if change.new_dialogs:
        return f"dialog opened: {change.new_dialogs[0]}"
    return f"now at {after.url}" if change.url_changed else "page content changed"
