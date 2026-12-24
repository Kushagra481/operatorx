"""Assembles a complete agent (graph, browser, policy, actor) without the API or a database."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from operatorx.agent.control import Mailbox
from operatorx.agent.deps import ActionLedger, AgentDeps, MemoryLedger
from operatorx.agent.graph import build_graph, checkpoint_serializer
from operatorx.agent.policies import PolicyEngine
from operatorx.agent.reasoning import Reasoner, RulesProvider
from operatorx.browser import BrowserPool, BrowserSession, NetworkPolicy, SecretVault
from operatorx.events import EventBus, EventEnvelope, EventType, MemoryEventStore
from operatorx.models import ModelProvider, ModelRole, ModelRouter, Route
from operatorx.runtime import SessionCoordinator, TaskActor
from operatorx.runtime.browser_host import LazyBrowser
from operatorx.runtime.coordinator import MemoryTaskStore
from operatorx.shared.config import Budgets, NetworkGuard
from operatorx.shared.ids import new_id
from operatorx.shared.telemetry import TaskMetrics


class Harness:
    """One session wired to in-memory stores. Used by benchmarks and end-to-end tests."""

    def __init__(
        self,
        pool: BrowserPool,
        policy: NetworkPolicy,
        *,
        provider: ModelProvider | None = None,
        model: str = "deterministic",
        budgets: Budgets | None = None,
        checkpointer: BaseCheckpointSaver[str] | None = None,
        store: MemoryTaskStore | None = None,
        ledger: ActionLedger | None = None,
        guard: NetworkGuard = "documents",
        download_dir: Path | None = None,
        speak: Callable[[str], None] = lambda text: None,
        session_id: str | None = None,
    ) -> None:
        self.pool, self.policy, self.budgets = pool, policy, budgets or Budgets()
        self.provider, self.model = provider or RulesProvider(), model
        self.vault = SecretVault()
        self.events = MemoryEventStore()
        self.bus = EventBus(self.events)
        self.checkpointer = checkpointer or InMemorySaver(serde=checkpoint_serializer())
        self.graph = build_graph(self.checkpointer)
        self.store = store or MemoryTaskStore()
        self.ledger = ledger or MemoryLedger()
        self.guard: NetworkGuard = guard
        self.download_dir = download_dir
        self.session_id = session_id or new_id("ses")
        self.browser: LazyBrowser | None = None
        self.metrics = TaskMetrics()
        self.coordinator = SessionCoordinator(
            self.session_id, self.bus, self.store, self._actor, speak
        )

    async def _open(self) -> BrowserSession:
        return await self.pool.open_session(
            self.policy, download_dir=self.download_dir, network_guard=self.guard
        )

    async def _actor(self, task_id: str, session_id: str, goal: str) -> TaskActor:
        async def emit(
            type: EventType, payload: dict[str, object], *, correlation_id: str | None = None
        ) -> None:
            await self.bus.publish(
                type, session_id, payload, task_id=task_id, correlation_id=correlation_id
            )

        self.metrics = TaskMetrics()
        self.browser = LazyBrowser(self._open)
        route = Route(provider=self.provider, model=self.model)
        router = ModelRouter(
            dict.fromkeys(ModelRole, route), self.metrics, max_calls=self.budgets.max_model_calls
        )
        deps = AgentDeps(
            reasoner=Reasoner(router),
            browser=self.browser,
            policy=PolicyEngine(self.policy, self.vault),
            vault=self.vault,
            mailbox=Mailbox(),
            emit=emit,
            metrics=self.metrics,
            budgets=self.budgets,
            ledger=self.ledger,
            vision_enabled=self.provider.name != "rules",
        )
        return TaskActor(task_id, session_id, goal, self.graph, deps, self.browser)

    @property
    def actor(self) -> TaskActor:
        actor = self.coordinator._actor
        if actor is None:
            raise RuntimeError("no task has started")
        return actor

    def of_type(self, type_: EventType) -> list[EventEnvelope]:
        return [e for e in self.events.events if e.type is type_]

    async def next_event(
        self, *types: EventType, after: int = 0, timeout: float = 20.0
    ) -> EventEnvelope:
        """Return the first event of these types with ``seq`` greater than ``after``."""
        feed = self.bus.subscribe(self.session_id)
        try:
            for event in self.events.events:
                if event.type in types and (event.seq or 0) > after:
                    return event
            async with asyncio.timeout(timeout):
                async for event in feed:
                    if event.type in types and (event.seq or 0) > after:
                        return event
            raise RuntimeError("event feed ended")
        finally:
            self.bus.unsubscribe(self.session_id, feed)

    async def close(self) -> None:
        await self.coordinator.close()
