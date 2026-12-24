"""Compact, model-ready description of the current page."""

from __future__ import annotations

from functools import cached_property
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from operatorx.shared.ids import new_id, stable_hash


class Box(BaseModel):
    x: float
    y: float
    width: float
    height: float


class Element(BaseModel):
    """An interactive element. ``id`` is only valid with the observation that produced it."""

    id: str
    role: str
    name: str = ""
    tag: str = ""
    type: str = ""
    value: str = ""
    has_value: bool = False
    placeholder: str = ""
    context: str = ""
    landmark: str = ""
    href: str = ""
    options: list[str] = Field(default_factory=list)
    checked: bool | None = None
    disabled: bool = False
    expanded: bool | None = None
    current: bool = False
    required: bool = False
    invalid: bool = False
    sensitive: bool = False
    submits: bool = False
    in_dialog: bool = False
    in_viewport: bool = True
    obscured: bool = False
    form: int | None = None
    box: Box | None = None
    attr_id: str = ""
    attr_name: str = ""
    attr_testid: str = ""

    @property
    def key(self) -> str:
        """Semantic identity that survives re-observation."""
        return stable_hash([self.role, self.name, self.context, self.attr_name, self.form])

    def render(self) -> str:
        """One-line form used in prompts."""
        parts = [f"[{self.id}] {self.role} {self.name!r}"]
        if self.type and self.role in ("textbox", "file"):
            parts.append(f"type={self.type}")
        if self.sensitive:
            parts.append(f"sensitive filled={self.has_value}")
        elif self.value and self.role not in ("button", "link"):
            parts.append(f"value={self.value!r}")
        if self.options:
            parts.append(f"options={self.options}")
        if self.checked is not None:
            parts.append("checked" if self.checked else "unchecked")
        flags = ("disabled", "required", "invalid", "current", "in_dialog", "obscured")
        parts += [flag for flag in flags if getattr(self, flag)]
        if not self.in_viewport:
            parts.append("offscreen")
        if self.href:
            parts.append(f"href={self.href}")
        if self.context and self.context != self.name:
            parts.append(f"in={self.context!r}")
        return " ".join(parts)


class Form(BaseModel):
    index: int
    name: str = ""
    method: str = "get"
    action: str = ""
    submit_labels: list[str] = Field(default_factory=list)
    fields: list[str] = Field(default_factory=list)
    has_password: bool = False
    has_payment: bool = False
    is_search: bool = False


class Dialog(BaseModel):
    name: str = ""
    text: str = ""
    modal: bool = False


class Tab(BaseModel):
    id: str
    url: str
    title: str
    active: bool = False


class Observation(BaseModel):
    """Snapshot of one tab. Everything here originates from the page and is untrusted."""

    model_config = ConfigDict(ignored_types=(cached_property,))

    id: str = Field(default_factory=lambda: new_id("obs"))
    url: str
    title: str = ""
    elements: list[Element] = Field(default_factory=list)
    omitted_elements: int = 0
    headings: list[str] = Field(default_factory=list)
    text: str = ""
    forms: list[Form] = Field(default_factory=list)
    dialogs: list[Dialog] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    statuses: list[str] = Field(default_factory=list)
    loading: bool = False
    focused: str = ""
    challenge: Literal["", "captcha", "mfa"] = ""
    scroll_y: int = 0
    page_height: int = 0
    viewport_width: int = 0
    viewport_height: int = 0
    tabs: list[Tab] = Field(default_factory=list)
    active_tab: str = ""
    extraction_ms: float = 0

    @cached_property
    def _by_id(self) -> dict[str, Element]:
        return {element.id: element for element in self.elements}

    def element(self, element_id: str | None) -> Element | None:
        return self._by_id.get(element_id or "")

    def by_key(self, key: str) -> Element | None:
        """The unique element with this semantic key, or None when absent or ambiguous."""
        found = [e for e in self.elements if e.key == key]
        return found[0] if len(found) == 1 else None

    def form_of(self, element: Element | None) -> Form | None:
        if element is None or element.form is None:
            return None
        return next((f for f in self.forms if f.index == element.form), None)

    @property
    def fingerprint(self) -> str:
        """Hash of user-visible state; equal fingerprints mean nothing observable changed."""
        return stable_hash(
            [
                self.url,
                self.title,
                self.text,
                self.errors,
                self.active_tab,
                [d.name for d in self.dialogs],
                [
                    (
                        e.role,
                        e.name,
                        e.value,
                        e.has_value,
                        e.checked,
                        e.disabled,
                        e.expanded,
                        e.current,
                    )
                    for e in self.elements
                ],
                round(self.scroll_y / 50),
            ]
        )

    def _scroll_position(self) -> str:
        below = self.page_height - self.scroll_y - self.viewport_height
        if below <= 1 and self.scroll_y == 0:
            return "the whole page is visible, nothing to scroll"
        if below <= 1:
            return "at the bottom"
        return f"{below} px more below" + ("" if self.scroll_y == 0 else ", more above")

    def render(self, max_elements: int = 120, max_text: int = 2500) -> str:
        """Prompt text. Callers must wrap it as untrusted content."""
        lines = [f"URL: {self.url}", f"Title: {self.title}"]
        if len(self.tabs) > 1:
            lines.append(
                "Tabs: "
                + "; ".join(f"{t.id}{'*' if t.active else ''} {t.title!r}" for t in self.tabs)
            )
        if self.dialogs:
            lines.append(
                "Open dialogs: " + "; ".join(f"{d.name!r}: {d.text}" for d in self.dialogs)
            )
        if self.errors:
            lines.append(f"Errors: {self.errors}")
        if self.statuses:
            lines.append(f"Status: {self.statuses}")
        if self.loading:
            lines.append("Still loading.")
        if self.headings:
            lines.append(f"Headings: {self.headings}")
        lines.append(f"Scroll: {self._scroll_position()}")
        lines.append("Elements:")
        lines += [element.render() for element in self.elements[:max_elements]]
        hidden = self.omitted_elements + max(0, len(self.elements) - max_elements)
        if hidden:
            lines.append(f"({hidden} more elements omitted; scroll to reach them)")
        lines.append(f"Text: {self.text[:max_text]}")
        return "\n".join(lines)
