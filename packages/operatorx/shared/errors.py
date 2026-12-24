"""Exception hierarchy shared across modules."""

from __future__ import annotations


class OperatorXError(Exception):
    """Base class for expected, typed failures."""


class ConfigurationError(OperatorXError):
    """The process is misconfigured and cannot serve the request."""


class ServiceUnavailable(OperatorXError):
    """An external service this feature depends on cannot be reached."""


class BudgetExceeded(OperatorXError):
    """A task exhausted a hard resource budget."""


class TaskInterrupted(OperatorXError):
    """Work stopped at a safe point because the user paused, cancelled, or stopped it."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class NotFound(OperatorXError):
    """A requested entity does not exist."""


class Conflict(OperatorXError):
    """The request is not valid in the entity's current state."""
