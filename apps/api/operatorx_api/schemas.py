"""Request and response bodies."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from operatorx.agent.instructions import Intent
from operatorx.agent.state import Approval, PlanStep, UserWait
from operatorx.events import EventEnvelope
from operatorx.memory import Episode, Preference
from operatorx.runtime.coordinator import TaskRecord
from operatorx.shared.config import VoiceName
from operatorx.shared.telemetry import MetricsSnapshot
from operatorx.storage.profiles import ProfileInfo
from pydantic import BaseModel, Field, SecretStr, StringConstraints

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][\w.\-]{0,59}$")]
Domain = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9.\-]{0,252}$")]


class SessionCreate(BaseModel):
    #: Naming a profile is the user's consent to save this session's cookies, encrypted.
    browser_profile: Name | None = None


class SessionView(BaseModel):
    id: str
    browser_profile: str | None
    active_task: str | None
    last_seq: int
    tasks: list[TaskRecord]


class TaskCreate(BaseModel):
    session_id: str
    goal: Text


class TaskView(TaskRecord):
    """A task with live detail. Detail is empty when the task is not loaded in memory."""

    plan: list[PlanStep] = Field(default_factory=list)
    pending_approval: Approval | None = None
    waiting_for: UserWait | None = None
    metrics: MetricsSnapshot = MetricsSnapshot()


class Message(BaseModel):
    text: Text


class MessageResult(BaseModel):
    intent: Intent


class Decision(BaseModel):
    """Approves or rejects one specific request, identified by its id."""

    approval_id: str
    decision: Literal["approve", "reject"]


class Reason(BaseModel):
    reason: Annotated[str, StringConstraints(max_length=500)] = ""


class Cancel(BaseModel):
    #: Emergency stop: close the browser now instead of finishing at the next safe point.
    immediate: bool = False


class EventPage(BaseModel):
    events: list[EventEnvelope]
    #: Pass as ``after_seq`` to read the next page.
    next_after: int
    more: bool


class SecretCreate(BaseModel):
    name: Name
    value: SecretStr = Field(min_length=1, max_length=1000)
    #: The only site, including subdomains, where the secret may be typed.
    domain: Domain


class SecretView(BaseModel):
    name: str
    domain: str


class FileView(BaseModel):
    file_id: str
    name: str


class PreferenceWrite(BaseModel):
    value: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class MemoryView(BaseModel):
    preferences: list[Preference]
    episodes: list[Episode]


class ProfilesView(BaseModel):
    #: False when no encryption key is configured, so nothing can be saved.
    available: bool
    profiles: list[ProfileInfo]


class Health(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    checks: dict[str, bool]


class ConfigView(BaseModel):
    """Non-secret configuration the dashboard needs."""

    models: dict[str, str]
    #: True when no language model is configured and only direct instructions are understood.
    rules_only: bool
    voice_provider: VoiceName
    profiles_available: bool
    budgets: dict[str, Any]
