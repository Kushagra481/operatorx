"""Executes validated actions and normalises every outcome into an :class:`ActionResult`."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout

from operatorx.browser import actions as a
from operatorx.browser.actions import ActionResult, BrowserAction, ErrorKind
from operatorx.browser.grounding import GroundingError, Target, resolve
from operatorx.browser.network import EgressDenied
from operatorx.browser.observation import Observation
from operatorx.browser.secrets import SecretVault
from operatorx.browser.session import BrowserSession

_EXTRACT_JS = """(el) => {
  const clean = (s) => (s || "").replace(/[ \\t]+/g, " ").replace(/\\n{2,}/g, "\\n").trim();
  const root = el || document.querySelector("main,[role=main],article") || document.body;
  return clean(root.innerText).slice(0, 8000);
}"""


def _classify(exc: PlaywrightError) -> ErrorKind:
    text = str(exc)
    if "closed" in text or "crashed" in text:
        return ErrorKind.BROWSER_LOST
    if "intercepts pointer events" in text:
        return ErrorKind.OBSCURED
    if "ERR_TUNNEL_CONNECTION_FAILED" in text:
        return ErrorKind.FORBIDDEN
    if "not attached" in text or "detached" in text:
        return ErrorKind.STALE_ELEMENT
    if "net::" in text or "Navigation" in text:
        return ErrorKind.NAVIGATION
    if "not visible" in text or "not enabled" in text or "disabled" in text:
        return ErrorKind.NOT_ACTIONABLE
    if "did not find some options" in text:
        return ErrorKind.NOT_FOUND
    return ErrorKind.TIMEOUT if isinstance(exc, PlaywrightTimeout) else ErrorKind.NOT_ACTIONABLE


class ActionExecutor:
    """The only component that mutates a page."""

    def __init__(self, session: BrowserSession, vault: SecretVault) -> None:
        self.session = session
        self.vault = vault

    async def execute(
        self,
        action: BrowserAction,
        observation: Observation,
        *,
        grant_mutations: bool = False,
        corroborate: bool = False,
        before_mutation: Callable[[], None] = lambda: None,
    ) -> ActionResult:
        """Run one action, wait for the page to settle, and report what happened.

        ``before_mutation`` is called at the last safe point; it raises to stop the action when the
        user has paused or cancelled while the target was being resolved. ``corroborate`` rejects
        a target that neither the accessibility role nor a stable attribute confirms.
        """
        session = self.session
        started = time.perf_counter()
        tabs = set(session.tab_ids)
        marks = len(session.dialogs), len(session.downloads), len(session.blocked_requests)
        result = ActionResult(ok=False, action_type=action.type)
        session.last_status = None
        with session.grant_mutations(grant_mutations):
            try:
                result.url_before = session.page.url
                target = None
                if element_id := getattr(action, "element_id", None):
                    target = await resolve(session, observation, element_id)
                    result.signals = target.signals
                    if corroborate and not target.corroborated:
                        raise GroundingError(
                            ErrorKind.AMBIGUOUS, "independent locators disagree about the target"
                        )
                before_mutation()
                session.forget_inflight()
                result.extracted = await self._perform(action, target)
                result.ok = True
            except GroundingError as exc:
                result.error, result.message = exc.kind, str(exc)
            except (EgressDenied, PermissionError) as exc:
                result.error, result.message = ErrorKind.FORBIDDEN, str(exc)
            except PlaywrightError as exc:
                result.error = _classify(exc)
                result.message = str(exc).splitlines()[0][:300]
            result.duration_ms = round((time.perf_counter() - started) * 1000, 2)
            if result.error is not ErrorKind.BROWSER_LOST and action.type not in a.READ_ONLY:
                result.settle_ms = round(await session.settle(), 2)
        result.dialogs = session.dialogs[marks[0] :]
        result.downloads = session.downloads[marks[1] :]
        result.opened_tabs = [t for t in session.tab_ids if t not in tabs]
        result.http_status = session.last_status
        blocked = session.blocked_requests[marks[2] :]
        if blocked and not grant_mutations:
            result.ok = False
            result.error = ErrorKind.BLOCKED_REQUEST
            result.message = f"unapproved state-changing request stopped: {blocked[0]}"
        if session.tab_ids:
            result.url_after = session.page.url
        return result

    async def _perform(self, action: BrowserAction, target: Target | None) -> str | None:
        page = self.session.page
        actor = target.actor if target else None
        match action:
            case a.Navigate(url=url):
                await self._goto(url)
            case a.OpenTab(url=url):
                self.session.policy.check_url(url)
                await self.session.new_tab()
                await self._goto(url)
            case a.SwitchTab(tab_id=tab_id):
                if not await self.session.switch_tab(tab_id):
                    raise GroundingError(ErrorKind.NOT_FOUND, f"no tab {tab_id}")
            case a.CloseTab(tab_id=tab_id):
                if not await self.session.close_tab(tab_id):
                    raise GroundingError(ErrorKind.INVALID, f"cannot close tab {tab_id}")
            case a.GoBack():
                if await page.go_back(wait_until="domcontentloaded") is None:
                    raise GroundingError(ErrorKind.INVALID, "there is no previous page")
            case a.ClickPoint(point=point):
                await page.mouse.click(point.x, point.y)
            case a.Scroll(direction=direction):
                await self._scroll(direction, actor)
            case a.WaitFor(text=text, timeout_s=timeout):
                await page.get_by_text(text).first.wait_for(timeout=timeout * 1000)
            case a.PressKey(key=key):
                await (actor.press(key) if actor else page.keyboard.press(key))
            case a.ExtractContent():
                if target:
                    return await target.actor.evaluate(_EXTRACT_JS)
                return await page.evaluate(_EXTRACT_JS, None)
            case a.CaptureScreenshot():
                return None
            case _:
                if actor is None:
                    raise GroundingError(ErrorKind.INVALID, f"{action.type} needs a target")
                await self._on_element(action, actor)
        return None

    async def _on_element(self, action: BrowserAction, actor: object) -> None:
        # ElementHandle and Locator share these methods but no common base class.
        element: Any = actor
        url = self.session.page.url
        match action:
            case a.Click():
                await element.click()
            case a.Fill(value=value):
                await element.fill(self.vault.resolve(value, url))
            case a.Type(value=value):
                await element.fill("")
                await element.type(self.vault.resolve(value, url))
            case a.SelectOption(option=option):
                await element.select_option(label=option)
            case a.Hover():
                await element.hover()
            case a.Check():
                await element.check()
            case a.Uncheck():
                await element.uncheck()
            case a.UploadFile(file_id=file_id):
                file = self.vault.file(file_id)
                if file is None:
                    raise PermissionError("file is not authorised for upload")
                await element.set_input_files(file.path)
            case _:
                raise GroundingError(ErrorKind.INVALID, f"unsupported action {action.type}")

    async def _goto(self, url: str) -> None:
        self.session.policy.check_url(url)
        await self.session.page.goto(url, wait_until="domcontentloaded")

    async def _scroll(self, direction: str, actor: object) -> None:
        if actor is not None:
            await actor.scroll_into_view_if_needed()  # type: ignore[attr-defined]
            return
        await self.session.page.evaluate(
            """(d) => window.scrollTo({behavior: "instant", top: d === "top" ? 0
              : d === "bottom" ? document.documentElement.scrollHeight
              : scrollY + (d === "down" ? 1 : -1) * innerHeight * 0.8})""",
            direction,
        )

    async def field_matches(self, observation: Observation, element_id: str, expected: str) -> bool:
        """Compare a field's live value in-process, so secrets never enter an observation."""
        try:
            target = await resolve(self.session, observation, element_id)
            actual = await target.actor.evaluate(
                "(el) => 'value' in el ? String(el.value) : el.innerText"
            )
            wanted = self.vault.resolve(expected, self.session.page.url)
        except (GroundingError, PermissionError, PlaywrightError):
            return False
        return _normalise(str(actual)) == _normalise(wanted)


def _normalise(value: str) -> str:
    """Ignore whitespace and input-mask punctuation, e.g. phone formatting."""
    return "".join(c for c in value.casefold() if c.isalnum() or c in "@.+-_/")
