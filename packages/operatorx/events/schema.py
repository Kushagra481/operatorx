"""Versioned event envelope delivered over WebSocket and stored for replay."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field

from operatorx.shared.ids import new_id, utcnow


class EventType(StrEnum):
    TASK_CREATED = "task.created"
    TASK_STARTED = "task.started"
    TASK_PAUSED = "task.paused"
    TASK_RESUMED = "task.resumed"
    TASK_COMPLETED = "task.completed"
    TASK_FAILED = "task.failed"
    TASK_CANCELLED = "task.cancelled"
    TASK_GOAL_UPDATED = "task.goal_updated"
    TASK_WAITING = "task.waiting"
    PLAN_UPDATED = "plan.updated"
    BROWSER_OBSERVATION = "browser.observation"
    BROWSER_ACTION_STARTED = "browser.action.started"
    BROWSER_ACTION_COMPLETED = "browser.action.completed"
    BROWSER_ACTION_FAILED = "browser.action.failed"
    BROWSER_SCREENSHOT = "browser.screenshot"
    POLICY_BLOCKED = "policy.blocked"
    RECOVERY_ATTEMPTED = "recovery.attempted"
    VERIFICATION_COMPLETED = "verification.completed"
    INSTRUCTION_RECEIVED = "instruction.received"
    APPROVAL_REQUIRED = "approval.required"
    APPROVAL_RECEIVED = "approval.received"
    CONVERSATION_MESSAGE = "conversation.message"
    VOICE_STATE = "voice.state"
    VOICE_TRANSCRIPT_PARTIAL = "voice.transcript.partial"
    VOICE_TRANSCRIPT_FINAL = "voice.transcript.final"
    VOICE_OUTPUT_STARTED = "voice.output.started"
    VOICE_OUTPUT_AUDIO = "voice.output.audio"
    VOICE_OUTPUT_COMPLETED = "voice.output.completed"
    VOICE_INTERRUPTED = "voice.interrupted"
    VOICE_ERROR = "voice.error"
    METRICS_UPDATED = "metrics.updated"


#: High-frequency or bulky events. Delivered live, never persisted, never replayed.
EPHEMERAL = frozenset(
    {
        EventType.BROWSER_SCREENSHOT,
        EventType.VOICE_TRANSCRIPT_PARTIAL,
        EventType.VOICE_OUTPUT_AUDIO,
        EventType.VOICE_STATE,
    }
)


class EventEnvelope(BaseModel):
    """One event. ``seq`` is gap-free per session for durable events, null for ephemeral ones."""

    version: Literal[1] = 1
    event_id: str = Field(default_factory=lambda: new_id("evt"))
    seq: int | None = None
    type: EventType
    ts: datetime = Field(default_factory=utcnow)
    session_id: str
    task_id: str | None = None
    correlation_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
