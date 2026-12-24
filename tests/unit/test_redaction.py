from __future__ import annotations

import json
import logging

from hypothesis import given
from hypothesis import strategies as st
from operatorx.shared.logging import JsonFormatter
from operatorx.shared.redaction import MASK, Redactor, is_sensitive_label

_secret = st.text(st.characters(whitelist_categories=["Lu", "Ll", "Nd"]), min_size=8, max_size=30)


@given(_secret, st.text(max_size=30), st.text(max_size=30))
def test_registered_secrets_never_survive(secret: str, before: str, after: str) -> None:
    redactor = Redactor([secret])
    nested = {"note": [before + secret + after], "deep": {"x": (secret,)}}
    assert secret not in json.dumps(redactor.value(nested)).replace(MASK, "")


def test_credential_shapes_and_keys_are_masked() -> None:
    cleaned = Redactor().value(
        {
            "authorization": "Basic abc",
            "text": "use sk-abcdefghijklmnop and Bearer abcdefgh12345",
            "card": "4111 1111 1111 1111",
            "order": "1234 5678 9012 3456",
            "input_tokens": 12,
        }
    )
    assert cleaned["authorization"] == MASK
    assert "sk-" not in cleaned["text"]
    assert "abcdefgh12345" not in cleaned["text"]
    assert cleaned["card"] == MASK
    assert cleaned["order"] == "1234 5678 9012 3456"
    assert cleaned["input_tokens"] == 12


def test_log_lines_are_redacted_including_exceptions() -> None:
    formatter = JsonFormatter(Redactor(["hunter2-secret"]))
    try:
        raise ValueError("bad value hunter2-secret")
    except ValueError:
        import sys

        record = logging.LogRecord("x", 40, "f", 1, "got %s", ("hunter2-secret",), sys.exc_info())
    line = formatter.format(record)
    assert "hunter2" not in line
    assert json.loads(line)["level"] == "error"


def test_sensitive_labels() -> None:
    assert all(map(is_sensitive_label, ["Password", "CVV", "Card number", "One-time code"]))
    assert not any(map(is_sensitive_label, ["Email", "Passenger name", "Shipping address"]))
