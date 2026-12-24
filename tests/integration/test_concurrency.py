"""The user can interrupt at any moment, and state always has one writer."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Callable

import pytest
from operatorx.agent.deps import MemoryLedger
from operatorx.agent.instructions import Instruction, Intent
from operatorx.agent.state import ExecutionStatus
from operatorx.events import EventType
from operatorx.shared.config import Budgets
from operatorx_bench.harness import Harness
from operatorx_bench.sites import Site

pytestmark = pytest.mark.browser
Build = Callable[..., Harness]
E = EventType
S = ExecutionStatus
MESSAGE = (
    'Go to {base}/contact; fill "sam@example.com" into "Recipient"; fill "Lunch" into "Subject"; '
    'fill "Free on Friday?" into "Message"; click "Send message" and expect "Message sent"'
)
SENT = [{"effect": "message", "to": "sam@example.com", "subject": "Lunch"}]


async def _finish(agent: Harness) -> ExecutionStatus:
    return (await asyncio.wait_for(agent.actor.wait(), 20))["execution_status"]


async def _last_seq(agent: Harness) -> int:
    return await agent.bus.store.last_seq(agent.session_id)


def _started(agent: Harness) -> int:
    return len(agent.of_type(E.BROWSER_ACTION_STARTED))


async def test_pause_stops_actions_and_resume_continues_on_the_same_page(
    harness: Build, site: Site
) -> None:
    agent = harness()
    await agent.coordinator.create_task(MESSAGE.format(base=site.base))
    await agent.next_event(E.VERIFICATION_COMPLETED)
    await agent.coordinator.say("Pause")
    await agent.next_event(E.TASK_PAUSED)
    before = _started(agent)
    # Long enough for several more actions if the pause leaked.
    await asyncio.sleep(0.8)
    assert _started(agent) == before
    assert agent.actor.status is S.PAUSED
    await agent.coordinator.say("Resume")
    await agent.next_event(E.APPROVAL_REQUIRED)
    await agent.coordinator.say("Yes")
    assert await _finish(agent) is S.COMPLETED
    assert site.effects == SENT


async def test_cancel_and_approve_arriving_together_cancels(harness: Build, site: Site) -> None:
    agent = harness()
    await agent.coordinator.create_task(MESSAGE.format(base=site.base))
    await agent.next_event(E.APPROVAL_REQUIRED)
    for intent in (Intent.APPROVE, Intent.CANCEL):
        agent.actor.submit(Instruction(intent=intent))
    assert await _finish(agent) is S.CANCELLED
    assert site.effects == []


async def test_emergency_stop_during_an_action_closes_the_browser(
    harness: Build, site: Site
) -> None:
    agent = harness()
    await agent.coordinator.create_task(MESSAGE.format(base=site.base))
    await agent.next_event(E.BROWSER_ACTION_STARTED)
    await agent.coordinator.say("Stop everything")
    assert agent.actor.status is S.CANCELLED
    assert agent.browser is not None
    assert agent.browser.current is None or agent.browser.current.closed
    assert agent.metrics.snapshot().latencies["interrupt_gate"].p95_ms < 50


@pytest.mark.parametrize("seed", range(4))
async def test_random_interruptions_never_send_twice_or_without_approval(
    harness: Build, site: Site, seed: int
) -> None:
    """Fuzz the timing of pause, resume, questions and corrections, then approve once."""
    rng = random.Random(seed)
    agent = harness()
    await agent.coordinator.create_task(MESSAGE.format(base=site.base))
    for _ in range(6):
        await asyncio.sleep(rng.uniform(0, 0.25))
        said = rng.choice(["Pause", "Resume", "What are you doing?", "Wait", "Continue"])
        await agent.coordinator.say(said)
        assert site.effects == []
    await agent.coordinator.say("Resume")
    await agent.next_event(E.APPROVAL_REQUIRED)
    assert site.effects == []
    await agent.coordinator.say("Resume")
    await agent.coordinator.say("Yes")
    assert await _finish(agent) is S.COMPLETED
    assert site.effects == SENT


async def test_checkpoint_history_is_a_single_line(harness: Build, site: Site) -> None:
    """Two writers would fork the history: some checkpoint would have two children."""
    agent = harness()
    await agent.coordinator.create_task(f"Go to {site.base}/jobs; read the page")
    for _ in range(5):
        await agent.coordinator.say("What are you doing?")
        await agent.coordinator.say("Wait")
        await agent.coordinator.say("Resume")
    assert await _finish(agent) is S.COMPLETED
    config = {"configurable": {"thread_id": agent.actor.task_id, "checkpoint_ns": ""}}
    parents = [
        c.parent_config["configurable"]["checkpoint_id"]
        async for c in agent.checkpointer.alist(config)  # type: ignore[arg-type]
        if c.parent_config
    ]
    assert len(parents) == len(set(parents))


async def test_question_is_answered_without_disturbing_the_task(harness: Build, site: Site) -> None:
    agent = harness()
    await agent.coordinator.create_task(f"Go to {site.base}/jobs; read the page")
    assert await agent.coordinator.say("What are you doing?") is Intent.QUESTION
    assert await _finish(agent) is S.COMPLETED
    replies = [e.payload["text"] for e in agent.of_type(E.CONVERSATION_MESSAGE)]
    assert any("step" in r or "task is" in r for r in replies)


async def test_second_task_queues_and_can_be_cancelled_before_it_starts(
    harness: Build, site: Site
) -> None:
    agent = harness()
    first = await agent.coordinator.create_task(f"Go to {site.base}/jobs; read the page")
    second = await agent.coordinator.create_task(f"Go to {site.base}/spec; read the page")
    third = await agent.coordinator.create_task(f"Go to {site.base}/spec; read the page")
    await agent.coordinator.instruct(second.id, Instruction(intent=Intent.CANCEL))
    done = await agent.next_event(E.TASK_COMPLETED)
    assert done.task_id == first.id
    done = await agent.next_event(E.TASK_COMPLETED, after=done.seq or 0)
    assert done.task_id == third.id
    assert second.id not in {e.task_id for e in agent.of_type(E.TASK_STARTED)}


# -- restart -----------------------------------------------------------------------------------


def _successor(harness: Build, old: Harness) -> Harness:
    """A new process: fresh memory, same durable storage."""
    return harness(
        checkpointer=old.checkpointer,
        store=old.store,
        ledger=old.ledger,
        session_id=old.session_id,
    )


async def test_task_waiting_for_approval_survives_a_restart(harness: Build, site: Site) -> None:
    old = harness()
    record = await old.coordinator.create_task(MESSAGE.format(base=site.base))
    await old.next_event(E.APPROVAL_REQUIRED)
    await old.coordinator.close()

    new = _successor(harness, old)
    assert await new.coordinator.restore(record)
    assert not await new.coordinator.restore(record), "restoring twice must not run it twice"
    while new.actor.status is not S.AWAITING_APPROVAL:
        await asyncio.sleep(0.01)
    await new.coordinator.say("Yes")
    # The typed text died with the old browser. The form is filled again, and because a grant only
    # covers the very next action, the user is asked again before anything is sent.
    await new.next_event(E.APPROVAL_REQUIRED, after=await _last_seq(new))
    assert site.effects == []
    await new.coordinator.say("Yes")
    assert await _finish(new) is S.COMPLETED
    assert site.effects == SENT


async def test_instruction_stored_just_before_a_crash_is_still_obeyed(
    harness: Build, site: Site
) -> None:
    old = harness()
    record = await old.coordinator.create_task(MESSAGE.format(base=site.base))
    await old.next_event(E.APPROVAL_REQUIRED)
    await old.coordinator.close()
    handled = old.actor.state["handled_instructions"]
    lost = Instruction(intent=Intent.CANCEL, seq=max(handled, default=0) + 1)
    await old.store.save_instruction(record.id, lost)

    new = _successor(harness, old)
    await new.coordinator.restore(record)
    assert await _finish(new) is S.CANCELLED
    assert site.effects == []


class CrashingLedger(MemoryLedger):
    """Stops the process right after a consequential action was claimed."""

    def __init__(self) -> None:
        super().__init__()
        self.claimed = asyncio.Event()
        self.crash = False

    async def begin(self, task_id: str, action_id: str) -> bool:
        fresh = await super().begin(task_id, action_id)
        if self.crash:
            self.claimed.set()
            await asyncio.Event().wait()
        return fresh


async def test_action_with_unknown_outcome_is_never_repeated(harness: Build, site: Site) -> None:
    ledger = CrashingLedger()
    old = harness(ledger=ledger)
    record = await old.coordinator.create_task(MESSAGE.format(base=site.base))
    await old.next_event(E.APPROVAL_REQUIRED)
    ledger.crash = True
    await old.coordinator.say("Yes")
    await asyncio.wait_for(ledger.claimed.wait(), 10)
    await old.coordinator.close()

    ledger.crash = False
    new = _successor(harness, old)
    await new.coordinator.restore(record)
    waiting = await new.next_event(E.TASK_WAITING)
    assert "unknown whether" in waiting.payload["message"]
    assert site.effects == []


# -- budgets -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("budgets", "reason"),
    [
        (Budgets(max_actions=2), "2 actions"),
        (Budgets(max_model_calls=2), "budget of 2"),
    ],
)
async def test_budgets_end_the_task_honestly(
    harness: Build, site: Site, budgets: Budgets, reason: str
) -> None:
    agent = harness(budgets=budgets)
    await agent.coordinator.create_task(MESSAGE.format(base=site.base))
    assert await _finish(agent) is S.FAILED
    assert reason in agent.actor.state["stop_reason"]
    assert agent.of_type(E.TASK_FAILED)[0].payload["unfinished"]
