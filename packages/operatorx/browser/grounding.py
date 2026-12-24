"""Resolve an observed element to something actionable, and measure how certain that is."""

from __future__ import annotations

from enum import StrEnum

from playwright.async_api import ElementHandle, Frame, Locator
from playwright.async_api import Error as PlaywrightError
from pydantic import BaseModel, ConfigDict

from operatorx.browser.actions import ErrorKind, GroundingSignals
from operatorx.browser.observation import Element, Observation
from operatorx.browser.session import BrowserSession

_ARIA_ROLES = frozenset(
    {
        "button",
        "link",
        "textbox",
        "searchbox",
        "checkbox",
        "radio",
        "combobox",
        "listbox",
        "option",
        "tab",
        "menuitem",
        "switch",
        "slider",
        "spinbutton",
    }
)


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class GroundingError(Exception):
    def __init__(self, kind: ErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind = kind


class Target(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    actor: ElementHandle | Locator
    signals: GroundingSignals

    @property
    def corroborated(self) -> bool:
        return self.signals.locator_agrees or self.signals.selector_stable


def _css_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _stable_selector(element: Element) -> str | None:
    """The most durable attribute selector the element offers."""
    if element.attr_testid:
        return f"[data-testid={_css_string(element.attr_testid)}]"
    if element.attr_id:
        return f"[id={_css_string(element.attr_id)}]"
    if element.attr_name and element.tag:
        return f"{element.tag}[name={_css_string(element.attr_name)}]"
    return None


def _by_role(frame: Frame, element: Element) -> Locator | None:
    if element.role not in _ARIA_ROLES or not element.name or element.name.endswith("…"):
        return None
    return frame.get_by_role(element.role, name=element.name, exact=True)  # type: ignore[arg-type]


async def resolve(session: BrowserSession, observation: Observation, element_id: str) -> Target:
    """Turn ``element_id`` into a live target.

    The element captured during observation is used while it is still attached. If the page
    replaced it, the element is found again by role and name, then stable attributes, then text;
    each fallback is accepted only when it matches exactly one element.
    """
    element = observation.element(element_id)
    if element is None:
        raise GroundingError(ErrorKind.INVALID, f"{element_id} is not in the current observation")
    try:
        live = await session.handle_for(element_id, observation.id)
        if live and await live[1].evaluate("(el) => el.isConnected && el.checkVisibility()"):
            return await _confirm(live[0], live[1], element)
        return await _relocate(session, element)
    except PlaywrightError as exc:
        kind = ErrorKind.BROWSER_LOST if "closed" in str(exc) else ErrorKind.STALE_ELEMENT
        raise GroundingError(kind, str(exc).splitlines()[0]) from exc


async def _confirm(frame: Frame, handle: ElementHandle, element: Element) -> Target:
    """Cross-check the captured element against the browser's own accessibility semantics."""
    signals = GroundingSignals(method="handle", connected=True, obscured=element.obscured)
    locator = _by_role(frame, element)
    if locator is not None:
        matches, index = await locator.evaluate_all(
            "(els, target) => [els.length, els.indexOf(target)]", handle
        )
        signals.semantic_matches, signals.locator_agrees = matches, index >= 0
    if selector := _stable_selector(element):
        signals.selector_stable = await frame.locator(selector).count() == 1
    return Target(actor=handle, signals=signals)


async def _relocate(session: BrowserSession, element: Element) -> Target:
    page = session.page
    frame_index = int(element.id[1:].split("e")[0]) if element.id else 0
    if frame_index >= len(page.frames):
        raise GroundingError(ErrorKind.STALE_ELEMENT, f"{element.name!r}: its frame is gone")
    frame = page.frames[frame_index]
    selector = _stable_selector(element)
    candidates: list[tuple[str, Locator | None]] = [
        ("role", _by_role(frame, element)),
        ("attribute", frame.locator(selector) if selector else None),
        ("text", frame.get_by_text(element.name, exact=True) if element.name else None),
    ]
    ambiguous = False
    for method, locator in candidates:
        if locator is None:
            continue
        count = await locator.count()
        if count == 1:
            return Target(
                actor=locator,
                signals=GroundingSignals(
                    method=method,  # type: ignore[arg-type]
                    semantic_matches=count if method == "role" else 0,
                    locator_agrees=method == "role",
                    selector_stable=method == "attribute",
                ),
            )
        ambiguous = ambiguous or count > 1
    kind = ErrorKind.AMBIGUOUS if ambiguous else ErrorKind.STALE_ELEMENT
    raise GroundingError(kind, f"{element.role} {element.name!r} is no longer uniquely on the page")


def assess(element: Element, observation: Observation, purpose: str) -> tuple[Confidence, str]:
    """Pre-execution confidence from observable facts only.

    ``purpose`` is the trusted step description; it can disambiguate twins such as two "Remove"
    buttons in different rows, but only when it names the row.
    """
    twins = [e for e in observation.elements if (e.role, e.name) == (element.role, element.name)]
    if not element.name:
        if element.attr_testid or element.attr_id or element.attr_name:
            return Confidence.MEDIUM, "target has no accessible name, only attributes"
        return Confidence.LOW, "target has no accessible name or stable attribute"
    if len(twins) == 1:
        if element.obscured:
            return Confidence.MEDIUM, "target is unique but covered by another element"
        return Confidence.HIGH, "unique role and name"
    if element.role == "link" and len({t.href for t in twins}) == 1:
        return Confidence.HIGH, "duplicate links share one destination"
    if element.context and len([t for t in twins if t.context == element.context]) == 1:
        lowered = purpose.lower()
        words = [w for w in element.context.lower().split() if len(w) > 2][:6]
        others = {w for t in twins if t is not element for w in t.context.lower().split()}
        distinctive = [w for w in words if w not in others]
        if any(word.strip(".,:;()") in lowered for word in distinctive):
            return Confidence.HIGH, f"disambiguated by context {element.context!r}"
    if element.in_dialog and sum(t.in_dialog for t in twins) == 1:
        return Confidence.MEDIUM, "only match inside the open dialog"
    return Confidence.LOW, f"{len(twins)} elements share the name {element.name!r}"
