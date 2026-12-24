"""Typed, checkpointed state of one task.

Single-writer rule: only LangGraph nodes write this state, and only the owning task actor runs the
graph. Everything else (voice, REST, timers) communicates through the instruction mailbox.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal, TypedDict

from pydantic import BaseModel, Field

from operatorx.agent.instructions import Instruction
from operatorx.browser.actions import ActionResult, BrowserAction
from operatorx.browser.observation import Observation
from operatorx.shared.ids import new_id, utcnow


class ExecutionStatus(StrEnum):
    PENDING = "pending"
    PLANNING = "planning"
    RUNNING = "running"
    PAUSED = "paused"
    AWAITING_APPROVAL = "awaiting_approval"
    AWAITING_USER = "awaiting_user"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self in (self.COMPLETED, self.FAILED, self.CANCELLED)

    @property
    def waiting(self) -> bool:
        return self in (self.PAUSED, self.AWAITING_APPROVAL, self.AWAITING_USER)


class PlanStep(BaseModel):
    id: str = Field(default_factory=lambda: new_id("step"))
    description: str
    success_text: str | None = None
    irreversible: bool = False
    status: Literal["pending", "done", "skipped"] = "pending"
    evidence: str = ""
    #: Where the step finished, and whether its effect lives only in the page (typed text, ticked
    #: boxes) and is therefore lost if the browser restarts.
    url_after: str = ""
    page_local: bool = False
    consequential: bool = False


class Approval(BaseModel):
    """A request bound to one exact action. ``digest`` changes if any parameter changes."""

    id: str = Field(default_factory=lambda: new_id("appr"))
    digest: str
    category: str
    summary: str
    site: str
    account: str = ""
    values: dict[str, str] = Field(default_factory=dict)
    reason: str
    created_at: datetime = Field(default_factory=utcnow)
    expires_at: datetime
    granted: bool = False


class PendingAction(BaseModel):
    """An action chosen but not yet verified."""

    id: str = Field(default_factory=lambda: new_id("act"))
    action: BrowserAction
    element_key: str = ""
    label: str = ""
    reason: str = ""
    completes_step: bool = False
    expected_text: str | None = None
    #: The user named this text, so its absence is a failure. A model's guess is only a hint.
    expected_required: bool = False
    source: Literal["model", "recovery"] = "model"
    consequential: bool = False
    grants_mutation: bool = False
    #: Medium-confidence targets must also agree with an independent locator when executed.
    corroborate: bool = False
    #: Set after the network guard caught a state change the page had not disclosed.
    escalated: bool = False


class ActionRecord(BaseModel):
    id: str
    step_id: str
    type: str
    label: str
    signature: str
    ok: bool
    verified: bool = False
    error: str = ""
    message: str = ""
    url: str = ""


class VerificationRecord(BaseModel):
    action_id: str
    step_id: str
    passed: bool
    method: Literal["execution", "postcondition", "state_change", "semantic"]
    evidence: str


class ErrorRecord(BaseModel):
    step_id: str
    kind: str
    message: str
    strategy: str = ""


class StateChange(BaseModel):
    changed: bool = False
    url_changed: bool = False
    #: The expected text was already visible, so seeing it afterwards proves nothing by itself.
    expected_before: bool = False
    new_errors: list[str] = Field(default_factory=list)
    new_dialogs: list[str] = Field(default_factory=list)


class UserWait(BaseModel):
    """Why the task is blocked on the user."""

    kind: Literal["information", "authentication", "blocked", "declined"]
    message: str


class AgentState(TypedDict, total=False):
    # Identity and goal
    task_id: str
    session_id: str
    original_goal: str
    current_goal: str
    corrections: list[str]
    new_corrections: list[str]
    #: The step the user was answering about; their reply supersedes it.
    blocked_step: str
    user_information: list[str]
    # Plan
    plan: list[PlanStep]
    current_step: str
    completed_steps: list[str]
    memory_references: list[str]
    # Browser
    browser_observation: Observation | None
    observation_fresh: bool
    browser_epoch: str
    page_summary: str
    active_tab: str
    state_change: StateChange
    # Execution
    pending_action: PendingAction | None
    last_result: ActionResult | None
    action_history: list[ActionRecord]
    verification_history: list[VerificationRecord]
    error_history: list[ErrorRecord]
    failure: ErrorRecord | None
    recovery_note: str
    tried: list[str]
    visits: dict[str, int]
    findings: list[str]
    actions_taken: int
    retry_count: int
    replan_count: int
    # User interaction
    pending_user_instruction: Instruction | None
    handled_instructions: list[int]
    pending_approval: Approval | None
    waiting_for: UserWait | None
    execution_status: ExecutionStatus
    # Outcome
    started_at: datetime
    active_seconds: float
    stop_reason: str
    final_result: str


def initial_state(task_id: str, session_id: str, goal: str) -> AgentState:
    return AgentState(
        task_id=task_id,
        session_id=session_id,
        original_goal=goal,
        current_goal=goal,
        corrections=[],
        new_corrections=[],
        blocked_step="",
        user_information=[],
        plan=[],
        current_step="",
        completed_steps=[],
        memory_references=[],
        browser_observation=None,
        observation_fresh=False,
        browser_epoch="",
        page_summary="",
        active_tab="",
        state_change=StateChange(),
        pending_action=None,
        last_result=None,
        action_history=[],
        verification_history=[],
        error_history=[],
        failure=None,
        recovery_note="",
        tried=[],
        visits={},
        findings=[],
        actions_taken=0,
        retry_count=0,
        replan_count=0,
        pending_user_instruction=None,
        handled_instructions=[],
        pending_approval=None,
        waiting_for=None,
        execution_status=ExecutionStatus.PENDING,
        started_at=utcnow(),
        active_seconds=0.0,
        stop_reason="",
        final_result="",
    )


def active_step(state: AgentState) -> PlanStep | None:
    return next((s for s in state["plan"] if s.status == "pending"), None)


def host_corpus(state: AgentState) -> str:
    """Everything the user personally said; the only source of authority in the state."""
    return "\n".join([state["original_goal"], *state["corrections"], *state["user_information"]])


def user_named(state: AgentState, text: str | None) -> bool:
    """Whether the user personally mentioned this text."""
    return bool(text) and text.strip().casefold() in host_corpus(state).casefold()
