"""Per-task collaborators injected into graph nodes. Nothing here is checkpointed."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from operatorx.agent.control import Mailbox
from operatorx.agent.policies import PolicyEngine
from operatorx.agent.reasoning import Reasoner
from operatorx.browser import ActionExecutor, BrowserSession, SecretVault
from operatorx.events import EventType
from operatorx.shared.config import Budgets
from operatorx.shared.telemetry import TaskMetrics


class BrowserHost(Protocol):
    """Provides the task's browser, reopening it if the previous one was lost."""

    async def session(self) -> BrowserSession: ...

    async def reopen(self) -> BrowserSession: ...


class Emitter(Protocol):
    async def __call__(
        self, type: EventType, payload: dict[str, Any], *, correlation_id: str | None = None
    ) -> None: ...


class ActionLedger(Protocol):
    """Durable record that an action was started, written before it runs."""

    async def begin(self, task_id: str, action_id: str) -> bool:
        """Claim an action. False means an earlier process already started it."""
        ...


class MemoryReader(Protocol):
    async def recall(self, goal: str) -> list[str]: ...


class MemoryLedger:
    """In-process ledger for tests and benchmarks."""

    def __init__(self) -> None:
        self._seen: set[tuple[str, str]] = set()

    async def begin(self, task_id: str, action_id: str) -> bool:
        key = (task_id, action_id)
        if key in self._seen:
            return False
        self._seen.add(key)
        return True


class NoMemory:
    async def recall(self, goal: str) -> list[str]:
        return []


@dataclass(slots=True)
class AgentDeps:
    reasoner: Reasoner
    browser: BrowserHost
    policy: PolicyEngine
    vault: SecretVault
    mailbox: Mailbox
    emit: Emitter
    metrics: TaskMetrics
    budgets: Budgets
    ledger: ActionLedger = field(default_factory=MemoryLedger)
    memory: MemoryReader = field(default_factory=NoMemory)
    vision_enabled: bool = False
    #: Monotonic time of the last safe point, for counting active (not waiting) seconds.
    last_tick: float | None = None

    async def executor(self) -> ActionExecutor:
        return ActionExecutor(await self.browser.session(), self.vault)
