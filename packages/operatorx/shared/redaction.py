"""Secret redaction applied to every log line, event, and persisted record."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

MASK = "[redacted]"

_SENSITIVE_KEY = re.compile(
    r"pass(word|wd|code)|secret|token$|api[_-]?key|authorization|cookie|cvv|cvc|card[_-]?number"
    r"|ssn|private[_-]?key|storage_state",
    re.I,
)
_PATTERNS = (
    re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{8,}", re.I),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bAIza[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]+"),
)
_CARD = re.compile(r"\b\d(?:[ -]?\d){12,18}\b")
_SENSITIVE_FIELD = re.compile(
    r"pass\s?(word|code|phrase)|\bpin\b|security code|cvv|cvc|card number|credit card|debit card"
    r"|social security|\bssn\b|one[- ]time|verification code|\botp\b|routing number|account number"
    r"|secret|api key|access token",
    re.I,
)


def _luhn(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2:
            value = value * 2 - 9 if value > 4 else value * 2
        total += value
    return total % 10 == 0


def is_sensitive_label(label: str) -> bool:
    """Whether a form-field label suggests its value must never be shown or logged."""
    return bool(_SENSITIVE_FIELD.search(label))


class Redactor:
    """Masks known secret values, credential-shaped strings, and sensitive keys."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self._secrets: set[str] = set()
        for secret in secrets:
            self.add_secret(secret)

    def add_secret(self, value: str) -> None:
        # Very short values would mask unrelated text.
        if len(value) >= 4:
            self._secrets.add(value)

    def text(self, value: str) -> str:
        for secret in sorted(self._secrets, key=len, reverse=True):
            value = value.replace(secret, MASK)
        for pattern in _PATTERNS:
            value = pattern.sub(MASK, value)
        return _CARD.sub(
            lambda m: MASK if _luhn(re.sub(r"\D", "", m.group())) else m.group(), value
        )

    def value(self, value: Any) -> Any:
        """Recursively redact a JSON-like structure."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, Mapping):
            return {
                key: MASK
                if isinstance(item, str) and item and _SENSITIVE_KEY.search(str(key))
                else self.value(item)
                for key, item in value.items()
            }
        if isinstance(value, list | tuple | set):
            return [self.value(item) for item in value]
        return value
