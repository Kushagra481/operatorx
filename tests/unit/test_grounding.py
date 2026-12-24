from __future__ import annotations

from operatorx.browser.grounding import Confidence, assess

from tests.builders import element, observation


def _twins():
    return [
        element("Remove", id="f0e1", context="Blue lamp"),
        element("Remove", id="f0e2", context="Red chair"),
    ]


def test_unique_name_is_high_confidence() -> None:
    button = element("Save")
    assert assess(button, observation(button), "save it")[0] is Confidence.HIGH


def test_twins_are_ambiguous_unless_the_user_named_the_row() -> None:
    twins = _twins()
    page = observation(*twins)
    assert assess(twins[0], page, "remove an item")[0] is Confidence.LOW
    assert assess(twins[0], page, "remove the blue lamp")[0] is Confidence.HIGH
    assert assess(twins[1], page, "remove the blue lamp")[0] is Confidence.LOW


def test_nameless_target_without_attributes_is_low_confidence() -> None:
    button = element("")
    assert assess(button, observation(button), "x")[0] is Confidence.LOW
