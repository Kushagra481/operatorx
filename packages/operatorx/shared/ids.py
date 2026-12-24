"""Identifier and clock helpers."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any


def new_id(prefix: str) -> str:
    """Return a unique, prefixed identifier such as ``task_3f2a...``."""
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def utcnow() -> datetime:
    return datetime.now(UTC)


def stable_hash(value: Any, length: int = 16) -> str:
    """Hash a JSON-serialisable value independently of key order."""
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:length]
