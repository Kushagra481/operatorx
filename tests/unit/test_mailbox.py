from __future__ import annotations

import asyncio

import pytest
from hypothesis import given
from hypothesis import strategies as st
from operatorx.agent import control
from operatorx.agent.control import Mailbox
from operatorx.agent.instructions import PRIORITY, Instruction, Intent
from operatorx.shared.errors import TaskInterrupted


@given(st.lists(st.sampled_from(list(Intent)), min_size=1, max_size=30))
def test_instructions_leave_by_priority_then_arrival(intents: list[Intent]) -> None:
    mailbox = Mailbox()
    for intent in intents:
        mailbox.put(Instruction(intent=intent))
    taken = []
    while item := mailbox.peek():
        mailbox.acknowledge(item.seq)
        taken.append((PRIORITY[item.intent], item.seq))
    assert len(taken) == len(intents)
    assert taken == sorted(taken)


def test_stopping_outranks_everything_that_lets_work_continue() -> None:
    stops = {Intent.EMERGENCY_STOP, Intent.CANCEL, Intent.PAUSE, Intent.REJECT}
    rest = set(Intent) - stops
    assert max(PRIORITY[i] for i in stops) < min(PRIORITY[i] for i in rest)


def test_gate_closes_the_moment_an_instruction_arrives() -> None:
    mailbox = Mailbox()
    mailbox.check()
    stored = mailbox.put(Instruction(intent=Intent.PAUSE))
    with pytest.raises(TaskInterrupted):
        mailbox.check()
    mailbox.acknowledge(stored.seq)
    mailbox.check()


async def test_interruptible_work_is_cancelled_by_an_instruction() -> None:
    mailbox = Mailbox()
    cancelled = asyncio.Event()

    async def model_call() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    work = asyncio.create_task(mailbox.interruptible(model_call()))
    await asyncio.sleep(0)
    mailbox.put(Instruction(intent=Intent.PAUSE))
    with pytest.raises(TaskInterrupted):
        await work
    assert cancelled.is_set()


async def test_hold_blocks_mutations_until_released() -> None:
    mailbox = Mailbox()
    mailbox.hold()
    with pytest.raises(TaskInterrupted):
        mailbox.check()
    waiting = asyncio.create_task(mailbox.hold_released())
    await asyncio.sleep(0)
    assert not waiting.done()
    mailbox.release()
    await waiting
    mailbox.check()


async def test_abandoned_hold_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(control, "HOLD_TIMEOUT_S", 0.01)
    mailbox = Mailbox()
    mailbox.hold()
    await mailbox.hold_released()
    mailbox.check()


def test_redelivered_instructions_keep_their_numbers() -> None:
    mailbox = Mailbox()
    mailbox.put(Instruction(intent=Intent.PAUSE, seq=7))
    assert mailbox.put(Instruction(intent=Intent.RESUME)).seq == 8
