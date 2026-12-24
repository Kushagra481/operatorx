from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st
from operatorx.agent.instructions import Intent, classify, is_urgent_partial


@pytest.mark.parametrize(
    ("said", "awaiting", "expected"),
    [
        ("Stop", "", Intent.PAUSE),
        ("Wait a second.", "", Intent.PAUSE),
        ("Stop everything", "", Intent.EMERGENCY_STOP),
        ("emergency stop", "", Intent.EMERGENCY_STOP),
        ("Cancel", "", Intent.CANCEL),
        ("never mind", "", Intent.CANCEL),
        ("continue", "", Intent.RESUME),
        ("Actually, only look for remote roles", "", Intent.MODIFY_GOAL),
        ("use the second one instead", "", Intent.MODIFY_GOAL),
        ("Pause, go back, and choose the second option instead", "", Intent.MODIFY_GOAL),
        ("what are you doing?", "", Intent.QUESTION),
        ("yes", "approval", Intent.APPROVE),
        ("go ahead", "approval", Intent.APPROVE),
        ("no", "approval", Intent.REJECT),
        ("don't do it", "approval", Intent.REJECT),
        ("My name is Ada", "information", Intent.PROVIDE_INFORMATION),
    ],
)
def test_common_phrases(said: str, awaiting: str, expected: Intent) -> None:
    found = classify(said, active=True, awaiting=awaiting)
    assert found is not None
    assert found.intent is expected


@pytest.mark.parametrize("said", ["yes", "sure", "ok", "go ahead", "approve"])
def test_agreement_is_never_an_approval_without_a_pending_request(said: str) -> None:
    found = classify(said, active=True)
    assert found is None or found.intent is not Intent.APPROVE


def test_stop_with_a_reason_stays_paused_and_keeps_the_reason() -> None:
    found = classify("Stop, that's the wrong email", active=True)
    assert found is not None
    assert (found.intent, found.text) == (Intent.PAUSE, "that's the wrong email")


def test_first_utterance_starts_a_task() -> None:
    found = classify("Find me a lamp", active=False)
    assert found is not None
    assert found.intent is Intent.NEW_TASK


@given(st.text(max_size=80))
def test_arbitrary_speech_never_approves_unless_an_approval_is_pending(said: str) -> None:
    for awaiting in ("", "information"):
        found = classify(said, active=True, awaiting=awaiting)
        assert found is None or found.intent is not Intent.APPROVE


@pytest.mark.parametrize("partial", ["Stop", "stop th", "Pause, go", "hold on", "Emergency"])
def test_urgent_partials(partial: str) -> None:
    assert is_urgent_partial(partial)


@pytest.mark.parametrize("partial", ["the bus stop", "find a", "stopwatch reviews"])
def test_ordinary_partials_do_not_hold_the_browser(partial: str) -> None:
    assert not is_urgent_partial(partial)
