"""The closed set of actions the browser runtime accepts.

Nothing outside this union can reach Playwright; there is no script-evaluation action.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

from operatorx.shared.ids import stable_hash

ALLOWED_KEYS = frozenset(
    {
        "Enter",
        "Tab",
        "Escape",
        "Backspace",
        "Delete",
        "Space",
        "Home",
        "End",
        "PageUp",
        "PageDown",
        "ArrowUp",
        "ArrowDown",
        "ArrowLeft",
        "ArrowRight",
    }
)


class _Action(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Targeted(_Action):
    element_id: str = Field(pattern=r"^f\d+e\d+$")


class Navigate(_Action):
    type: Literal["navigate"] = "navigate"
    url: str = Field(max_length=2048)

    @field_validator("url")
    @classmethod
    def _http_only(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("only absolute http(s) URLs are allowed")
        if parts.username or parts.password:
            raise ValueError("credentials are not allowed in URLs")
        return value


class Point(BaseModel):
    model_config = ConfigDict(frozen=True)
    x: float = Field(ge=0)
    y: float = Field(ge=0)


class Click(_Targeted):
    type: Literal["click"] = "click"


class ClickPoint(_Action):
    """Coordinate click. Only visual recovery creates this; models cannot propose it."""

    type: Literal["click_point"] = "click_point"
    point: Point
    label: str = Field(max_length=200)


class Fill(_Targeted):
    type: Literal["fill"] = "fill"
    value: str = Field(max_length=10_000)


class Type(_Targeted):
    """Keystroke-by-keystroke entry, for widgets that ignore programmatic fills."""

    type: Literal["type"] = "type"
    value: str = Field(max_length=2_000)


class UserInput(BaseModel):
    """Direct input from the person watching, in viewport coordinates. Never model-generated."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["click", "text", "key", "scroll"]
    x: float = Field(default=0, ge=0, le=10_000)
    y: float = Field(default=0, ge=0, le=10_000)
    delta: float = Field(default=0, ge=-5000, le=5000)
    text: str = Field(default="", max_length=1000)
    key: str = "Enter"

    @field_validator("key")
    @classmethod
    def _known_key(cls, value: str) -> str:
        if value not in ALLOWED_KEYS | {"Shift+Tab"}:
            raise ValueError("unsupported key")
        return value


class PressKey(_Action):
    type: Literal["press_key"] = "press_key"
    key: str
    element_id: str | None = Field(default=None, pattern=r"^f\d+e\d+$")

    @field_validator("key")
    @classmethod
    def _known(cls, value: str) -> str:
        if value not in ALLOWED_KEYS:
            raise ValueError(f"key {value!r} is not allowed")
        return value


class Scroll(_Action):
    type: Literal["scroll"] = "scroll"
    direction: Literal["up", "down", "top", "bottom"] = "down"
    element_id: str | None = Field(default=None, pattern=r"^f\d+e\d+$")


class SelectOption(_Targeted):
    type: Literal["select_option"] = "select_option"
    option: str = Field(max_length=300)


class Hover(_Targeted):
    type: Literal["hover"] = "hover"


class Check(_Targeted):
    type: Literal["check"] = "check"


class Uncheck(_Targeted):
    type: Literal["uncheck"] = "uncheck"


class WaitFor(_Action):
    """Wait for visible text. Unconditional sleeps are deliberately not expressible."""

    type: Literal["wait_for"] = "wait_for"
    text: str = Field(min_length=1, max_length=300)
    timeout_s: float = Field(default=5.0, gt=0, le=20)


class OpenTab(_Action):
    type: Literal["open_tab"] = "open_tab"
    url: str = Field(max_length=2048)

    _http_only = field_validator("url")(Navigate._http_only.__func__)  # type: ignore[attr-defined]


class SwitchTab(_Action):
    type: Literal["switch_tab"] = "switch_tab"
    tab_id: str


class CloseTab(_Action):
    type: Literal["close_tab"] = "close_tab"
    tab_id: str


class GoBack(_Action):
    type: Literal["go_back"] = "go_back"


class CaptureScreenshot(_Action):
    type: Literal["capture_screenshot"] = "capture_screenshot"


class ExtractContent(_Action):
    type: Literal["extract_content"] = "extract_content"
    element_id: str | None = Field(default=None, pattern=r"^f\d+e\d+$")


class UploadFile(_Targeted):
    """Attach a file the user registered. ``file_id`` is a registry key, never a path."""

    type: Literal["upload_file"] = "upload_file"
    file_id: str = Field(pattern=r"^file_[0-9a-f]+$")


BrowserAction = Annotated[
    Navigate
    | Click
    | ClickPoint
    | Fill
    | Type
    | PressKey
    | Scroll
    | SelectOption
    | Hover
    | Check
    | Uncheck
    | WaitFor
    | OpenTab
    | SwitchTab
    | CloseTab
    | GoBack
    | CaptureScreenshot
    | ExtractContent
    | UploadFile,
    Field(discriminator="type"),
]
ACTION_ADAPTER: TypeAdapter[BrowserAction] = TypeAdapter(BrowserAction)

#: Field names each model-visible action type accepts.
ACTION_FIELDS: dict[str, frozenset[str]] = {
    cls.model_fields["type"].default: frozenset(cls.model_fields)
    for cls in (
        Navigate,
        Click,
        Fill,
        Type,
        PressKey,
        Scroll,
        SelectOption,
        Hover,
        Check,
        Uncheck,
        WaitFor,
        OpenTab,
        SwitchTab,
        CloseTab,
        GoBack,
        CaptureScreenshot,
        ExtractContent,
        UploadFile,
    )
}

#: Actions that cannot change page or server state.
READ_ONLY = frozenset(
    {
        "scroll",
        "wait_for",
        "capture_screenshot",
        "extract_content",
        "switch_tab",
        "hover",
    }
)
#: Actions that are safe to repeat after a crash between execution and checkpoint.
IDEMPOTENT = READ_ONLY | {"navigate", "fill", "select_option", "check", "uncheck", "close_tab"}


class ErrorKind(StrEnum):
    STALE_ELEMENT = "stale_element"
    NOT_FOUND = "not_found"
    AMBIGUOUS = "ambiguous"
    OBSCURED = "obscured"
    NOT_ACTIONABLE = "not_actionable"
    TIMEOUT = "timeout"
    NAVIGATION = "navigation"
    BLOCKED_REQUEST = "blocked_request"
    FORBIDDEN = "forbidden"
    INVALID = "invalid"
    BROWSER_LOST = "browser_lost"


class GroundingSignals(BaseModel):
    """Observed facts about how well a target was identified. Never produced by a model."""

    method: Literal["none", "handle", "role", "attribute", "text", "visual", "coordinate"] = "none"
    connected: bool = False
    semantic_matches: int = 0
    locator_agrees: bool = False
    selector_stable: bool = False
    obscured: bool = False


class ActionResult(BaseModel):
    """Normalised outcome of one action, identical in shape for every action type."""

    ok: bool
    action_type: str
    error: ErrorKind | None = None
    message: str = ""
    url_before: str = ""
    url_after: str = ""
    duration_ms: float = 0
    settle_ms: float = 0
    signals: GroundingSignals = Field(default_factory=GroundingSignals)
    opened_tabs: list[str] = Field(default_factory=list)
    downloads: list[str] = Field(default_factory=list)
    dialogs: list[str] = Field(default_factory=list)
    http_status: int | None = None
    extracted: str | None = None


def action_signature(action: BrowserAction, element_key: str = "") -> str:
    """Identity of an action independent of observation-scoped element ids."""
    data = action.model_dump(exclude={"element_id"})
    return stable_hash({**data, "target": element_key})
