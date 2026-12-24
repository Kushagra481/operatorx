"""Typed model inputs and outputs.

Output fields have no defaults: strict structured-output modes require every key to be present.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from operatorx.agent.instructions import Intent
from operatorx.browser.observation import Observation

#: How much of the page the verifier sees, and therefore may quote.
VERIFIER_ELEMENTS = 60

# -- inputs --------------------------------------------------------------------------------------


class IntentInput(BaseModel):
    utterance: str
    current_goal: str
    awaiting: str = ""


class PlanInput(BaseModel):
    goal: str
    corrections: list[str] = Field(default_factory=list)
    #: Corrections not yet reflected in ``remaining``.
    new_corrections: list[str] = Field(default_factory=list)
    completed: list[str] = Field(default_factory=list)
    remaining: list[str] = Field(default_factory=list)
    #: The step the user was asked about; their newest correction replaces it.
    blocked_step: str = ""
    failure: str = ""
    user_information: list[str] = Field(default_factory=list)
    memory: list[str] = Field(default_factory=list)
    secrets: list[str] = Field(default_factory=list)
    files: list[str] = Field(default_factory=list)
    observation: Observation | None = None


class SelectInput(BaseModel):
    goal: str
    corrections: list[str] = Field(default_factory=list)
    step: str
    completed: list[str] = Field(default_factory=list)
    history: list[str] = Field(default_factory=list)
    #: ``type:element key`` of actions already performed for this step.
    done_in_step: list[str] = Field(default_factory=list)
    recovery_note: str = ""
    user_information: list[str] = Field(default_factory=list)
    secrets: list[str] = Field(default_factory=list)
    files: list[str] = Field(default_factory=list)
    observation: Observation


class VerifyInput(BaseModel):
    step: str
    action: str
    before: str
    observation: Observation


class AnswerInput(BaseModel):
    question: str
    goal: str
    status: str
    current_step: str
    completed: list[str]
    remaining: list[str]
    conversation: list[str]
    findings: list[str]


class FinalInput(BaseModel):
    goal: str
    corrections: list[str]
    completed: list[str]
    unfinished: list[str]
    findings: list[str]
    blockers: list[str]


class LocateInput(BaseModel):
    description: str
    width: int
    height: int


# -- outputs -------------------------------------------------------------------------------------


class _Output(BaseModel):
    model_config = ConfigDict(extra="forbid")


class IntentDecision(_Output):
    intent: Intent


class PlannedStep(_Output):
    description: str = Field(description="One verifiable subgoal, not a click-by-click script.")
    success_text: str | None = Field(
        description="Words the page itself will show once this is done, copied exactly. Null "
        "unless the user or the page gave them. Never a description of success."
    )
    irreversible: bool = Field(description="True if it sends, submits, buys, deletes, or posts.")


class PlanOutput(_Output):
    steps: list[PlannedStep]
    missing_information: list[str] = Field(
        description="Questions for the user that block progress. Empty when none do."
    )


class ProposedAction(_Output):
    """Flat action proposal. It is converted to a validated browser action before use."""

    type: Literal[
        "navigate",
        "click",
        "fill",
        "type",
        "press_key",
        "scroll",
        "select_option",
        "hover",
        "check",
        "uncheck",
        "wait_for",
        "open_tab",
        "switch_tab",
        "close_tab",
        "go_back",
        "capture_screenshot",
        "extract_content",
        "upload_file",
    ]
    element_id: str | None = Field(description="Id from the element list, e.g. f0e12.")
    value: str | None = Field(
        description="Text to fill or type, option label, key name, text to wait for, or file id."
    )
    url: str | None = Field(description="For navigate and open_tab.")
    tab_id: str | None = Field(description="For switch_tab and close_tab.")
    direction: Literal["up", "down", "top", "bottom"] | None = Field(description="For scroll.")


class ActionDecision(_Output):
    kind: Literal["act", "step_done", "need_user", "replan"]
    reason: str = Field(description="One short sentence.")
    action: ProposedAction | None = Field(description="Required when kind is act.")
    completes_step: bool = Field(
        description="True when nothing else is left to do for the current step after this action. "
        "Opening the page, filling the field, or clicking the control that a step names finishes "
        "it. Later steps do not count."
    )
    expected_text: str | None = Field(
        description="Words the page itself will show as a result, copied exactly. Null unless you "
        "know them. Never a description."
    )
    question: str | None = Field(description="Required when kind is need_user.")


class Verdict(_Output):
    satisfied: bool
    evidence: str = Field(description="Verbatim quote from the page that supports the verdict.")


class Answer(_Output):
    text: str


class FinalReport(_Output):
    summary: str


class VisualTarget(_Output):
    found: bool
    x: int
    y: int
