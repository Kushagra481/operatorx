"""Speaking, listening and browsing at the same time, with a deterministic voice provider."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable

import pytest
from operatorx.agent.state import ExecutionStatus
from operatorx.events import EventType
from operatorx.runtime.narrator import Narrator, shorten
from operatorx.runtime.voice_agent import VoiceAgent
from operatorx.voice import FakeVoiceProvider, VoiceEventKind
from operatorx_bench.harness import Harness
from operatorx_bench.sites import Site

pytestmark = pytest.mark.browser
E = EventType
Talk = Callable[..., Awaitable[tuple[Harness, VoiceAgent, FakeVoiceProvider]]]


@pytest.fixture
async def talk(harness: Callable[..., Harness]) -> AsyncIterator[Talk]:
    closing: list[VoiceAgent | Narrator] = []

    async def build(*, auto_play: bool = True):
        provider = FakeVoiceProvider(auto_play=auto_play)
        spoken: list[VoiceAgent] = []
        agent = harness(speak=lambda text: spoken[0].say(text))
        voice = VoiceAgent(provider, agent.coordinator, agent.bus)
        spoken.append(voice)
        await voice.start()
        closing.extend((voice, Narrator(agent.bus, agent.coordinator)))
        return agent, voice, provider

    yield build
    for item in closing:
        await item.close()


async def test_spoken_task_runs_and_only_milestones_are_spoken(talk: Talk, site: Site) -> None:
    agent, _, provider = await talk()
    provider.hear(f'Go to {site.base}/jobs; search for "platform"; read the page')
    await agent.next_event(E.TASK_COMPLETED)
    while len(provider.spoken) < 2:
        await asyncio.sleep(0.01)
    assert provider.spoken[0] == "On it."
    assert provider.spoken[1].startswith("Done.")
    assert len(provider.spoken) == 2, "clicks and page loads must not be narrated"


async def test_speech_in_progress_never_delays_the_browser(talk: Talk, site: Site) -> None:
    agent, _, provider = await talk(auto_play=False)  # Playback is stuck on its first word.
    provider.hear(f"Go to {site.base}/jobs; read the page")
    await agent.next_event(E.TASK_COMPLETED)
    assert not agent.of_type(E.VOICE_OUTPUT_COMPLETED)


async def test_barge_in_silences_the_agent_and_drops_queued_speech(talk: Talk) -> None:
    agent, voice, provider = await talk(auto_play=False)
    voice.say("This is a long explanation that nobody wants")
    voice.say("And one more thing")
    await agent.next_event(E.VOICE_OUTPUT_STARTED)
    provider.hear("hmm", complete=False)
    await agent.next_event(E.VOICE_INTERRUPTED)
    assert provider.interruptions == 1
    voice.say("Short answer")
    while len(provider.spoken) < 2:
        await asyncio.sleep(0.01)
    assert provider.spoken[1] == "Short answer"


async def test_browser_is_held_while_stop_is_still_being_spoken(talk: Talk, site: Site) -> None:
    agent, _, provider = await talk()
    provider.hear(
        f'Go to {site.base}/contact; fill "a@x.example" into "Recipient"; fill "Hi" into "Subject"'
    )
    await agent.next_event(E.VERIFICATION_COMPLETED)
    utterance = provider.hear("Stop that is the wrong", complete=False)
    held = 0
    while not agent.actor.deps.mailbox._held:
        await asyncio.sleep(0.005)
        held += 1
        assert held < 400
    await asyncio.sleep(0.3)
    before = len(agent.of_type(E.BROWSER_ACTION_COMPLETED))
    await asyncio.sleep(0.5)
    assert len(agent.of_type(E.BROWSER_ACTION_COMPLETED)) == before
    provider.finish(utterance, "Stop, that is the wrong address")
    await agent.next_event(E.TASK_PAUSED)
    assert agent.actor.status is ExecutionStatus.PAUSED


async def test_the_agents_own_question_is_not_taken_as_an_answer(talk: Talk, site: Site) -> None:
    agent, _, provider = await talk(auto_play=False)
    provider.hear(f'Go to {site.base}/contact; click "Send message"')
    await agent.next_event(E.APPROVAL_REQUIRED)
    while not any("approval" in s for s in provider.spoken):
        provider.play(3)
        await asyncio.sleep(0.01)
    said = next(s for s in provider.spoken if "approval" in s)
    provider._events.put(VoiceEventKind.FINAL, said, utterance_id="echo")
    await asyncio.sleep(0.1)
    assert agent.actor.status is ExecutionStatus.AWAITING_APPROVAL
    assert site.effects == []


async def test_provider_failure_is_reported_and_the_task_continues(talk: Talk, site: Site) -> None:
    agent, voice, provider = await talk(auto_play=False)
    voice.say("Hello there")
    await agent.next_event(E.VOICE_OUTPUT_STARTED)
    provider._events.put(VoiceEventKind.ERROR, "connection lost")
    await agent.next_event(E.VOICE_ERROR)
    await agent.coordinator.create_task(f"Go to {site.base}/jobs; read the page")
    await agent.next_event(E.TASK_COMPLETED)


def test_long_results_are_shortened_at_a_sentence() -> None:
    text = "First sentence is here. " * 20
    assert len(shorten(text)) <= 220
    assert shorten(text).endswith(".")
