"""User instructions that can arrive at any time, and their deterministic classification."""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from operatorx.shared.ids import new_id, utcnow


class Intent(StrEnum):
    NEW_TASK = "NEW_TASK"
    MODIFY_GOAL = "MODIFY_GOAL"
    PAUSE = "PAUSE"
    RESUME = "RESUME"
    CANCEL = "CANCEL"
    EMERGENCY_STOP = "EMERGENCY_STOP"
    APPROVE = "APPROVE"
    REJECT = "REJECT"
    QUESTION = "QUESTION"
    PROVIDE_INFORMATION = "PROVIDE_INFORMATION"


#: Lower runs first. Stopping always outranks anything that would let work continue.
PRIORITY: dict[Intent, int] = {
    Intent.EMERGENCY_STOP: 0,
    Intent.CANCEL: 1,
    Intent.PAUSE: 2,
    Intent.REJECT: 3,
    Intent.MODIFY_GOAL: 4,
    Intent.PROVIDE_INFORMATION: 5,
    Intent.APPROVE: 6,
    Intent.RESUME: 7,
    Intent.QUESTION: 8,
    Intent.NEW_TASK: 9,
}


class Instruction(BaseModel):
    """One classified user instruction. ``seq`` orders instructions within a task."""

    id: str = Field(default_factory=lambda: new_id("ins"))
    seq: int = 0
    intent: Intent
    text: str = ""
    source: Literal["voice", "text", "api"] = "api"
    approval_id: str | None = None
    ts: datetime = Field(default_factory=utcnow)


_EMERGENCY = re.compile(
    r"^(emergency( stop)?|stop everything|kill (it|the browser|everything)|abort now)\b", re.I
)
_CANCEL = re.compile(
    r"^(cancel|abort|forget (it|about it|this)|never ?mind|quit|end the task)"
    r"( (it|this|that|the task|everything))?[.!]?$",
    re.I,
)
_STOP = re.compile(
    r"^(stop|pause|wait|hold on|hold it|hang on|freeze)\b[\s,.!:;-]*(?P<rest>.*)$", re.I | re.S
)
_STOP_FILLER = re.compile(
    r"^(please|now|there|it|that|a (second|sec|moment|minute)|for a (second|sec|moment|minute)|up"
    r"|the task|right there)?[.!]*$",
    re.I,
)
_REDIRECT = re.compile(
    r"^(please )?(go back|use|choose|pick|select|only|change|switch|instead|search|open|try)\b",
    re.I,
)
_RESUME = re.compile(
    r"^(resume|continue|carry on|keep going|go on|proceed|unpause)"
    r"( please| with (it|the task))?[.!]?$",
    re.I,
)
_APPROVE = re.compile(
    r"^(yes|yep|yeah|sure|ok(ay)?|approved?|confirm(ed)?|go ahead|do it|looks good|submit it"
    r"|send it)"
    r"([ ,]+(please|go ahead|do it|approve it|that's (fine|right)|submit it|send it))?[.!]?$",
    re.I,
)
_REJECT = re.compile(
    r"^(no|nope|reject(ed)?|deny|denied|don'?t( do (it|that))?|do not( do (it|that))?|decline)"
    r"([ ,]+(thanks|thank you|don'?t( do (it|that))?))?[.!]?$",
    re.I,
)
_MODIFY = re.compile(
    r"^(actually|instead|also|only|change|make (it|that)|rather|no[,.]? |go back|use |switch to"
    r"|not |don'?t |just |skip |add )|\binstead\b|\bwrong\b",
    re.I,
)
_QUESTION = re.compile(
    r"^(what|where|when|why|who|which|how|is|are|did|does|do you|have you|can you tell|status)\b",
    re.I,
)


class Classification(BaseModel):
    intent: Intent
    text: str
    certain: bool = True


def classify(text: str, *, active: bool, awaiting: str = "") -> Classification | None:
    """Classify an utterance with rules, or return None when a model should decide.

    ``awaiting`` is ``"approval"`` or ``"information"`` when the task is blocked on the user.
    A bare "yes" is an approval only while an approval is pending.
    """
    said = text.strip()

    def result(intent: Intent, body: str = said, certain: bool = True) -> Classification:
        return Classification(intent=intent, text=body, certain=certain)

    if _EMERGENCY.match(said):
        return result(Intent.EMERGENCY_STOP)
    if not active:
        return result(Intent.QUESTION) if _QUESTION.match(said) else result(Intent.NEW_TASK)
    if _CANCEL.match(said):
        return result(Intent.CANCEL)
    if stop := _STOP.match(said):
        rest = stop["rest"].strip()
        if _STOP_FILLER.match(rest):
            return result(Intent.PAUSE, "")
        if _REDIRECT.match(rest):
            # "Pause, go back and choose the second option": a correction, applied before
            # any further browser action, so no separate resume is needed.
            return result(Intent.MODIFY_GOAL, rest)
        # "Stop, that's the wrong email": stay paused and keep the reason as a correction.
        return result(Intent.PAUSE, rest)
    if awaiting == "approval":
        if _APPROVE.match(said):
            return result(Intent.APPROVE)
        if _REJECT.match(said):
            return result(Intent.REJECT)
    if _RESUME.match(said):
        return result(Intent.RESUME)
    if awaiting == "information" and not said.endswith("?"):
        return result(Intent.PROVIDE_INFORMATION)
    if said.endswith("?") or _QUESTION.match(said):
        return result(Intent.QUESTION)
    if _MODIFY.search(said):
        return result(Intent.MODIFY_GOAL)
    return None


_PARTIAL_STOP = re.compile(r"^\W*(stop|pause|hold on|hang on|freeze|emergency)\b", re.I)


def is_urgent_partial(transcript: str) -> bool:
    """Whether an unfinished transcript already warrants holding browser mutations."""
    return bool(_PARTIAL_STOP.match(transcript))
