"""Playwright lifecycle: one shared Chromium, one isolated context per task."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from playwright.async_api import (
    Browser,
    BrowserContext,
    CDPSession,
    Dialog,
    Download,
    ElementHandle,
    Frame,
    JSHandle,
    Page,
    Playwright,
    Request,
    Response,
    Route,
    async_playwright,
)
from playwright.async_api import Error as PlaywrightError
from pydantic import BaseModel

from operatorx.browser.actions import UserInput
from operatorx.browser.network import EgressProxy, NetworkPolicy
from operatorx.browser.observation import Observation, Tab
from operatorx.shared.config import NetworkGuard
from operatorx.shared.ids import new_id

log = logging.getLogger(__name__)

_OBSERVER_JS = Path(__file__).with_name("observer.js").read_text(encoding="utf-8")
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_TRACKED = frozenset({"document", "xhr", "fetch", "script"})
_MAX_FRAMES = 6
_QUIET_JS = """({quiet, max}) => new Promise((resolve) => {
  const root = document.documentElement;
  if (!root) return resolve();
  let timer = setTimeout(done, quiet);
  const cap = setTimeout(done, max);
  const seen = new MutationObserver(
    () => { clearTimeout(timer); timer = setTimeout(done, quiet); });
  function done() { seen.disconnect(); clearTimeout(timer); clearTimeout(cap); resolve(); }
  seen.observe(root, {subtree: true, childList: true, attributes: true, characterData: true});
})"""


class BrowserConfig(BaseModel):
    headless: bool = True
    #: Chromium's own process sandbox. Playwright leaves it off unless asked.
    sandbox: bool = True
    viewport_width: int = 1280
    viewport_height: int = 800
    action_timeout_s: float = 8.0
    navigation_timeout_s: float = 30.0
    settle_timeout_s: float = 3.0
    quiet_ms: int = 60
    max_elements: int = 150
    max_text: int = 4000
    max_tabs: int = 10
    max_download_mb: int = 50
    network_guard: NetworkGuard = "documents"


class BrowserPool:
    """Owns the Playwright driver and browser process; hands out isolated sessions."""

    def __init__(self, config: BrowserConfig | None = None) -> None:
        self.config = config or BrowserConfig()
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._lock = asyncio.Lock()

    async def _ensure(self) -> Browser:
        async with self._lock:
            if self._browser is None or not self._browser.is_connected():
                if self._playwright is None:
                    self._playwright = await async_playwright().start()
                self._browser = await self._playwright.chromium.launch(
                    headless=self.config.headless,
                    chromium_sandbox=self.config.sandbox,
                    # WebRTC can bypass an HTTP proxy, and so the egress policy.
                    args=["--force-webrtc-ip-handling-policy=disable_non_proxied_udp"],
                )
            return self._browser

    async def open_session(
        self,
        policy: NetworkPolicy,
        *,
        storage_state: dict[str, Any] | None = None,
        download_dir: Path | None = None,
        network_guard: NetworkGuard | None = None,
    ) -> BrowserSession:
        browser = await self._ensure()
        proxy = EgressProxy(policy)
        await proxy.start()
        try:
            context = await browser.new_context(
                viewport={
                    "width": self.config.viewport_width,
                    "height": self.config.viewport_height,
                },
                proxy={"server": proxy.url},
                service_workers="block",
                accept_downloads=download_dir is not None,
                storage_state=storage_state,  # type: ignore[arg-type]
            )
        except BaseException:
            await proxy.close()
            raise
        session = BrowserSession(
            context,
            policy,
            proxy,
            self.config,
            download_dir,
            network_guard or self.config.network_guard,
        )
        await session.start()
        return session

    async def close(self) -> None:
        async with self._lock:
            if self._browser:
                await self._browser.close()
            if self._playwright:
                await self._playwright.stop()
            self._browser = self._playwright = None


class BrowserSession:
    """Tabs, dialogs, downloads, and network activity for one task."""

    def __init__(
        self,
        context: BrowserContext,
        policy: NetworkPolicy,
        proxy: EgressProxy,
        config: BrowserConfig,
        download_dir: Path | None,
        guard: NetworkGuard,
    ) -> None:
        #: Changes whenever a new browser context backs the task, e.g. after a restart.
        self.epoch = new_id("ctx")
        self.context = context
        self.policy = policy
        self.config = config
        self._proxy = proxy
        self._guard = guard
        self._download_dir = download_dir
        self._pages: dict[str, Page] = {}
        self._active = ""
        self._tab_counter = 0
        self._inflight: set[Request] = set()
        self._idle = asyncio.Event()
        self._idle.set()
        self._mutations_granted = False
        self._handles: dict[int, tuple[Frame, JSHandle]] = {}
        self._observation_id = ""
        self._background: set[asyncio.Task[None]] = set()
        self.closed = False
        self.blocked_requests: list[str] = []
        self.dialogs: list[str] = []
        self.downloads: list[str] = []
        self.last_status: int | None = None

    # -- lifecycle ---------------------------------------------------------------------------

    async def start(self) -> None:
        self.context.set_default_timeout(self.config.action_timeout_s * 1000)
        self.context.set_default_navigation_timeout(self.config.navigation_timeout_s * 1000)
        self.context.on("page", self._adopt)
        self.context.on("request", self._request_started)
        self.context.on("requestfinished", self._request_ended)
        self.context.on("requestfailed", self._request_ended)
        await self.context.route("**/*", self._guard_request)
        page = await self.context.new_page()
        self._adopt(page)

    async def close(self) -> None:
        """Tear down the context. Safe to call twice and while actions are in flight."""
        if self.closed:
            return
        self.closed = True
        for task in tuple(self._background):
            task.cancel()
        with contextlib.suppress(PlaywrightError):
            await self.context.close()
        await self._proxy.close()

    def _spawn(self, work: Awaitable[None]) -> None:
        async def run() -> None:
            try:
                await work
            except PlaywrightError as exc:
                log.info("background browser task ended", extra={"reason": str(exc)[:200]})

        task = asyncio.create_task(run())
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    # -- tabs --------------------------------------------------------------------------------

    def _adopt(self, page: Page) -> None:
        if page in self._pages.values():
            return
        if len(self._pages) >= self.config.max_tabs:
            self._spawn(page.close())
            return
        self._tab_counter += 1
        tab_id = f"tab{self._tab_counter}"
        self._pages[tab_id] = page
        # A popup is where the workflow continues, so it becomes active.
        self._active = tab_id
        page.on("close", lambda _: self._forget(tab_id))
        page.on("response", self._on_response)
        page.on("dialog", lambda dialog: self._spawn(self._on_dialog(dialog)))
        page.on("download", lambda download: self._spawn(self._on_download(download)))

    def _forget(self, tab_id: str) -> None:
        self._pages.pop(tab_id, None)
        if self._active == tab_id:
            self._active = next(reversed(self._pages), "")

    @property
    def tab_ids(self) -> list[str]:
        return list(self._pages)

    @property
    def active_tab(self) -> str:
        return self._active

    @property
    def page(self) -> Page:
        if self._active not in self._pages:
            raise PlaywrightError("no open tab: Target closed")
        return self._pages[self._active]

    async def new_tab(self) -> str:
        if len(self._pages) >= self.config.max_tabs:
            raise PlaywrightError(f"tab limit of {self.config.max_tabs} reached")
        page = await self.context.new_page()
        self._adopt(page)
        return self._active

    async def switch_tab(self, tab_id: str) -> bool:
        if tab_id not in self._pages:
            return False
        self._active = tab_id
        await self.page.bring_to_front()
        return True

    async def close_tab(self, tab_id: str) -> bool:
        page = self._pages.get(tab_id)
        if page is None or len(self._pages) == 1:
            return False
        await page.close()
        self._forget(tab_id)
        return True

    # -- network -----------------------------------------------------------------------------

    @contextlib.contextmanager
    def grant_mutations(self, granted: bool) -> Any:
        """Permit state-changing requests while an approved action runs."""
        self._mutations_granted = granted
        try:
            yield
        finally:
            self._mutations_granted = False

    async def _guard_request(self, route: Route) -> None:
        request = route.request
        guarded = self._guard == "strict" or request.is_navigation_request()
        with contextlib.suppress(PlaywrightError):  # The page may close mid-request.
            if request.method in _SAFE_METHODS or self._mutations_granted or not guarded:
                await route.continue_()
                return
            self.blocked_requests.append(f"{request.method} {request.url.split('?')[0]}")
            # "aborted" leaves the current page in place; other codes show an error page.
            await route.abort("aborted")

    def _on_response(self, response: Response) -> None:
        request = response.request
        with contextlib.suppress(PlaywrightError):  # A new popup has no frame yet.
            if request.is_navigation_request() and request.frame.parent_frame is None:
                self.last_status = response.status

    def _request_started(self, request: Request) -> None:
        if request.resource_type in _TRACKED:
            self._inflight.add(request)
            self._idle.clear()

    def _request_ended(self, request: Request) -> None:
        self._inflight.discard(request)
        if not self._inflight:
            self._idle.set()

    async def user_input(self, event: UserInput) -> None:
        """Pass on what the user did in the live view. Acting personally needs no approval."""
        with self.grant_mutations(True):
            match event.kind:
                case "click":
                    await self.page.mouse.click(event.x, event.y)
                case "scroll":
                    await self.page.mouse.move(event.x, event.y)
                    await self.page.mouse.wheel(0, event.delta)
                case "key":
                    await self.page.keyboard.press(event.key)
                case "text":
                    await self.page.keyboard.type(event.text)
            await self.settle()

    def forget_inflight(self) -> None:
        """Ignore requests already running, so long polls cannot stall the next settle."""
        self._inflight.clear()
        self._idle.set()

    async def settle(self) -> float:
        """Wait until the DOM is quiet and requests started by the last action finished.

        Bounded by ``settle_timeout_s``; returns the milliseconds spent.
        """
        started = time.perf_counter()
        budget = self.config.settle_timeout_s
        while (left := budget - (time.perf_counter() - started)) > 0:
            try:
                page = self.page
                await page.wait_for_load_state("domcontentloaded", timeout=left * 1000)
                await page.evaluate(_QUIET_JS, {"quiet": self.config.quiet_ms, "max": left * 1000})
            except PlaywrightError as exc:
                if not self._pages or "closed" in str(exc):
                    break
                # A navigation replaced the document; loop to wait for the new one.
                await asyncio.sleep(0)
                continue
            if self._idle.is_set():
                break
            left = budget - (time.perf_counter() - started)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._idle.wait(), max(0.01, left))
        return (time.perf_counter() - started) * 1000

    # -- dialogs and downloads ---------------------------------------------------------------

    async def _on_dialog(self, dialog: Dialog) -> None:
        # A native confirm() is accepted only while an approved action is running.
        accept = dialog.type == "alert" or (dialog.type == "confirm" and self._mutations_granted)
        self.dialogs.append(
            f"{dialog.type} {'accepted' if accept else 'dismissed'}: {dialog.message[:200]}"
        )
        await (dialog.accept() if accept else dialog.dismiss())

    async def _on_download(self, download: Download) -> None:
        if self._download_dir is None:
            await download.cancel()
            return
        name = re.sub(r"[^\w.\-]", "_", Path(download.suggested_filename).name)[-120:] or "download"
        source = Path(await download.path())
        size = (await asyncio.to_thread(source.stat)).st_size
        if size > self.config.max_download_mb * 1024 * 1024:
            await download.delete()
            self.downloads.append(f"{name} (rejected: over {self.config.max_download_mb} MB)")
            return
        self._download_dir.mkdir(parents=True, exist_ok=True)
        await download.save_as(self._download_dir / name)
        self.downloads.append(name)

    # -- observation -------------------------------------------------------------------------

    async def observe(self) -> Observation:
        """Extract a fresh observation and make its element ids resolvable."""
        started = time.perf_counter()
        observation: Observation | None = None
        for _ in range(3):
            try:
                observation = await self._extract()
                break
            except PlaywrightError as exc:
                if "closed" in str(exc):
                    raise
                # Navigation destroyed the execution context between settle and extraction.
                await self.settle()
        observation = observation or await self._extract()
        observation.extraction_ms = round((time.perf_counter() - started) * 1000, 2)
        self._observation_id = observation.id
        return observation

    async def _extract(self) -> Observation:
        page = self.page
        for _, stale in self._handles.values():
            with contextlib.suppress(PlaywrightError):
                await stale.dispose()
        self._handles = {}
        options = {"maxElements": self.config.max_elements, "maxText": self.config.max_text}
        merged: dict[str, Any] = {}
        for index, frame in enumerate(page.frames[:_MAX_FRAMES]):
            try:
                result = await frame.evaluate_handle(_OBSERVER_JS, options)
                data = await (await result.get_property("data")).json_value()
                self._handles[index] = (frame, await result.get_property("handles"))
            except PlaywrightError:
                if index == 0:
                    raise
                continue  # A detached or crashed child frame must not hide the main document.
            for position, element in enumerate(data["elements"]):
                element["id"] = f"f{index}e{position}"
            if index == 0:
                merged = data
                continue
            offset = len(merged["forms"])
            for form in data["forms"]:
                form["index"] += offset
            for element in data["elements"]:
                if element["form"] is not None:
                    element["form"] += offset
            for key in ("elements", "forms", "errors", "dialogs", "headings"):
                merged[key] += data[key]
            merged["text"] = f"{merged['text']}\n{data['text']}".strip()[: self.config.max_text]
        tabs = (
            [
                Tab(id=tab_id, url=tab.url, title=await tab.title(), active=tab_id == self._active)
                for tab_id, tab in tuple(self._pages.items())
            ]
            if len(self._pages) > 1
            else [Tab(id=self._active, url=page.url, title=merged["title"], active=True)]
        )
        return Observation(**merged, tabs=tabs, active_tab=self._active)

    async def handle_for(
        self, element_id: str, observation_id: str
    ) -> tuple[Frame, ElementHandle] | None:
        """Resolve an observation-scoped id to a live handle, or None when it is out of date."""
        if observation_id != self._observation_id:
            return None
        frame_index, position = (int(p) for p in element_id[1:].split("e"))
        entry = self._handles.get(frame_index)
        if entry is None:
            return None
        frame, handles = entry
        try:
            handle = await handles.evaluate_handle("(els, i) => els[i] ?? null", position)
        except PlaywrightError:
            return None
        element = handle.as_element()
        return (frame, element) if element else None

    # -- imagery -----------------------------------------------------------------------------

    async def screenshot(self) -> bytes:
        """Viewport JPEG with sensitive inputs masked, suitable for sending to a vision model."""
        page = self.page
        mask = [
            page.locator(
                "input[type=password],input[autocomplete^=cc-],input[autocomplete=one-time-code]"
            )
        ]
        return await page.screenshot(type="jpeg", quality=60, scale="css", mask=mask)

    async def storage_state(self) -> dict[str, Any]:
        return dict(await self.context.storage_state())

    @asynccontextmanager
    async def screencast(self, on_frame: Callable[[str], None]) -> AsyncIterator[None]:
        """Stream base64 JPEG frames of the active tab. Follows tab switches."""
        stop = asyncio.Event()

        async def follow() -> None:
            current: Page | None = None
            cdp: CDPSession | None = None
            while not stop.is_set() and not self.closed:
                page = self._pages.get(self._active)
                if page is not current and page is not None:
                    current = page
                    cdp = await self._start_screencast(page, on_frame, cdp)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), 0.25)
            if cdp:
                await cdp.detach()

        async def guarded() -> None:
            with contextlib.suppress(PlaywrightError):
                await follow()

        task = asyncio.create_task(guarded())
        try:
            yield
        finally:
            stop.set()
            await task

    async def _start_screencast(
        self, page: Page, on_frame: Callable[[str], None], previous: CDPSession | None
    ) -> CDPSession:
        if previous:
            with contextlib.suppress(PlaywrightError):
                await previous.detach()
        cdp = await self.context.new_cdp_session(page)

        def received(params: dict[str, Any]) -> None:
            on_frame(params["data"])

            async def acknowledge() -> None:
                await cdp.send("Page.screencastFrameAck", {"sessionId": params["sessionId"]})

            self._spawn(acknowledge())

        cdp.on("Page.screencastFrame", received)
        await cdp.send(
            "Page.startScreencast",
            {
                "format": "jpeg",
                "quality": 55,
                "maxWidth": 1280,
                "maxHeight": 800,
                "everyNthFrame": 2,
            },
        )
        return cdp
