"""One live user session: its coordinator, voice, secrets, files, and browser mirror."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langgraph.graph.state import CompiledStateGraph
from operatorx.agent.control import Mailbox
from operatorx.agent.deps import AgentDeps
from operatorx.agent.policies import PolicyEngine
from operatorx.agent.reasoning import Reasoner
from operatorx.browser import BrowserPool, BrowserSession, NetworkPolicy, SecretVault
from operatorx.browser.actions import UserInput
from operatorx.events import EventBus, EventType
from operatorx.memory import MemoryService
from operatorx.models import ModelRole, ModelRouter, Route, parse_prices
from operatorx.runtime import SessionCoordinator, TaskActor
from operatorx.runtime.browser_host import LazyBrowser
from operatorx.runtime.narrator import Narrator
from operatorx.runtime.providers import build_voice
from operatorx.runtime.voice_agent import VoiceAgent
from operatorx.shared.config import Budgets, Settings
from operatorx.shared.errors import Conflict
from operatorx.shared.telemetry import TaskMetrics
from operatorx.storage import BrowserProfiles, SqlLedger, SqlTaskStore
from operatorx.voice import VoiceMode

log = logging.getLogger(__name__)
_FRAME_INTERVAL_S = 0.2


@dataclass(frozen=True)
class SessionResources:
    """Process-wide collaborators shared by every session."""

    settings: Settings
    bus: EventBus
    pool: BrowserPool
    graph: CompiledStateGraph[Any, Any, Any, Any]
    routes: Mapping[ModelRole, Route]
    tasks: SqlTaskStore
    ledger: SqlLedger
    memory: MemoryService
    profiles: BrowserProfiles


class LiveSession:
    def __init__(self, session_id: str, profile: str | None, shared: SessionResources) -> None:
        self.id = session_id
        self.profile = profile
        self.vault = SecretVault()
        self.voice: VoiceAgent | None = None
        self.last_used = time.monotonic()
        #: Open dashboard connections. Frames are captured only while someone is watching.
        self.viewers = 0
        self._shared = shared
        self._policy = NetworkPolicy(
            allowed_domains=shared.settings.allowed_domains,
            blocked_domains=shared.settings.blocked_domains,
            private_hosts=shared.settings.private_hosts,
        )
        #: Keeps clicks and keystrokes in the order the user made them.
        self._input = asyncio.Lock()
        self._mirror: asyncio.Task[None] | None = None
        self.coordinator = SessionCoordinator(
            session_id, shared.bus, shared.tasks, self._build_actor, self._speak
        )
        self._narrator = Narrator(shared.bus, self.coordinator)

    @property
    def idle_seconds(self) -> float:
        busy = self.viewers > 0 or self.coordinator.active is not None
        return 0.0 if busy else time.monotonic() - self.last_used

    def touch(self) -> None:
        self.last_used = time.monotonic()

    # -- voice -------------------------------------------------------------------------------

    def _speak(self, text: str) -> None:
        if self.voice:
            self.voice.say(text)

    async def start_voice(self, mode: VoiceMode) -> VoiceAgent:
        await self.stop_voice()
        provider = build_voice(self._shared.settings)
        voice = VoiceAgent(provider, self.coordinator, self._shared.bus, mode)
        await voice.start()
        self.voice = voice
        return voice

    async def stop_voice(self) -> None:
        voice, self.voice = self.voice, None
        if voice:
            await voice.close()

    # -- secrets -----------------------------------------------------------------------------

    def add_secret(self, name: str, value: str, domain: str) -> None:
        self._shared.bus.redactor.add_secret(value)
        self.vault.add(name, value, domain)

    # -- tasks -------------------------------------------------------------------------------

    async def _build_actor(self, task_id: str, session_id: str, goal: str) -> TaskActor:
        shared, settings = self._shared, self._shared.settings
        budgets = Budgets.from_settings(settings)
        metrics = TaskMetrics()

        async def emit(
            type: EventType, payload: dict[str, Any], *, correlation_id: str | None = None
        ) -> None:
            await shared.bus.publish(
                type, session_id, payload, task_id=task_id, correlation_id=correlation_id
            )

        async def open_browser() -> BrowserSession:
            state = await shared.profiles.load(self.profile) if self.profile else None
            return await shared.pool.open_session(
                self._policy,
                storage_state=state,
                download_dir=settings.data_dir / "downloads" / task_id,
            )

        router = ModelRouter(
            shared.routes,
            metrics,
            max_calls=budgets.max_model_calls,
            timeout_s=settings.model_timeout_s,
            prices=parse_prices(settings.model_prices),
        )
        browser = LazyBrowser(open_browser, on_open=self._watch, on_close=self._before_close)
        deps = AgentDeps(
            reasoner=Reasoner(router),
            browser=browser,
            policy=PolicyEngine(self._policy, self.vault),
            vault=self.vault,
            mailbox=Mailbox(),
            emit=emit,
            metrics=metrics,
            budgets=budgets,
            ledger=shared.ledger,
            memory=shared.memory,
            vision_enabled=shared.routes[ModelRole.VISION].provider.name != "rules",
        )
        return TaskActor(task_id, session_id, goal, shared.graph, deps, browser)

    async def _before_close(self, browser: BrowserSession) -> None:
        """Keep the sign-ins, then leave the viewer with the page as the task left it."""
        await self._save_profile(browser)
        await self._stop_mirror()
        if self.viewers:
            await self._show(base64.b64encode(await browser.screenshot()).decode())

    async def _save_profile(self, browser: BrowserSession) -> None:
        if not self.profile:
            return
        state = await browser.storage_state()
        if self.profile:  # The user may have revoked it in the meantime.
            await self._shared.profiles.save(self.profile, state)

    # -- takeover ----------------------------------------------------------------------------

    async def user_input(self, event: UserInput) -> None:
        """Let the user operate the page, for example to sign in or solve a captcha."""
        async with self._input:
            actor = self.coordinator.active
            if actor is None:
                raise Conflict("There is no open page to use.")
            await actor.user_browser().user_input(event)

    # -- live view ---------------------------------------------------------------------------

    async def _watch(self, browser: BrowserSession) -> None:
        await self._stop_mirror()
        self._mirror = asyncio.create_task(self._stream(browser))

    async def _stream(self, browser: BrowserSession) -> None:
        """Forward the newest frame at a bounded rate; frames in between are dropped."""
        latest: list[str] = []
        ready = asyncio.Event()

        def received(frame: str) -> None:
            latest[:] = [frame]
            ready.set()

        async with browser.screencast(received):
            while not browser.closed:
                await ready.wait()
                ready.clear()
                if self.viewers:
                    await self._show(latest[0])
                await asyncio.sleep(_FRAME_INTERVAL_S)

    async def _show(self, jpeg: str) -> None:
        actor, size = self.coordinator.active, self._shared.pool.config
        await self._shared.bus.publish(
            EventType.BROWSER_SCREENSHOT,
            self.id,
            {"jpeg": jpeg, "width": size.viewport_width, "height": size.viewport_height},
            task_id=actor.task_id if actor else None,
        )

    async def _stop_mirror(self) -> None:
        if self._mirror:
            self._mirror.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._mirror

    async def close(self) -> None:
        """Suspend the running task, leaving it resumable, and free everything else."""
        await self.stop_voice()
        await self.coordinator.close()
        await self._stop_mirror()
        await self._narrator.close()

    def files_dir(self) -> Path:
        path = self._shared.settings.data_dir / "uploads" / self.id
        path.mkdir(parents=True, exist_ok=True)
        return path
