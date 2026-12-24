from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st
from operatorx.browser import ACTION_ADAPTER
from operatorx.browser.actions import Navigate
from pydantic import ValidationError


@pytest.mark.parametrize(
    "raw",
    [
        {"type": "evaluate", "script": "alert(1)"},
        {"type": "navigate", "url": "javascript:alert(1)"},
        {"type": "navigate", "url": "file:///etc/passwd"},
        {"type": "navigate", "url": "https://user:pw@site.example/"},
        {"type": "click", "element_id": "#buy"},
        {"type": "click", "element_id": "f0e1", "force": True},
        {"type": "press_key", "key": "Control+T"},
    ],
)
def test_invalid_actions_are_rejected(raw: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ACTION_ADAPTER.validate_python(raw)


@given(st.text(max_size=60))
def test_navigation_accepts_only_absolute_http_urls(url: str) -> None:
    try:
        action = ACTION_ADAPTER.validate_python({"type": "navigate", "url": url})
    except ValidationError:
        return
    assert isinstance(action, Navigate)
    assert action.url.lower().lstrip().startswith(("http://", "https://"))
