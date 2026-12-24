"""Decides whether an action may run, needs the user's approval, or is forbidden.

The engine reads the action, the observed target, and what the user said. It ignores the model's
stated reasons. Unknown submissions fail closed. Because labels can lie, the browser's network
guard is a second, independent layer: it stops undisclosed state-changing requests, which come
back here as ``escalated`` actions.
"""

from __future__ import annotations

import re
from enum import StrEnum
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, Field

from operatorx.browser import actions as a
from operatorx.browser.actions import BrowserAction
from operatorx.browser.network import EgressDenied, NetworkPolicy, host_matches
from operatorx.browser.observation import Element, Form, Observation
from operatorx.browser.secrets import SECRET_REF, SecretVault
from operatorx.shared.ids import stable_hash
from operatorx.shared.redaction import MASK, is_sensitive_label


class Verdict(StrEnum):
    ALLOW = "allow"
    APPROVE = "approve"
    DENY = "deny"


class PolicyContext(BaseModel):
    """Trusted facts about the task. ``user_text`` is only what the user personally said."""

    user_text: str
    escalated: bool = False
    step_irreversible: bool = False


class PolicyDecision(BaseModel):
    verdict: Verdict
    category: str = ""
    reason: str = ""
    summary: str = ""
    site: str = ""
    account: str = ""
    values: dict[str, str] = Field(default_factory=dict)
    digest: str = ""
    #: Whether state-changing requests are expected from this action.
    grants_mutation: bool = False


_REASONS = {
    "payment": "it spends money",
    "transfer": "it moves money",
    "message": "it sends something to other people",
    "publish": "it makes content visible to others",
    "deletion": "it removes something and may be irreversible",
    "submission": "it submits information to the site",
    "settings": "it changes account or site settings",
    "agreement": "it accepts terms on your behalf",
    "upload": "it shares a file with the site",
    "sensitive_data": "it enters sensitive data",
    "data_disclosure": "it sends your information to a site you did not name",
    "state_change": "the page tried to change data without saying so",
}

_BENIGN = re.compile(
    r"^(apply|clear|remove|reset|save|update|show|hide|more|add) (all )?"
    r"(filters?|results|search|tags?)\b"
    r"|^(proceed to |go to |view )?(checkout|cart|basket)\b|^sort\b|\border (by|history|details)\b"
    r"|^(my |view |your )?orders?$|^post(ed)? (date|code)",
    re.I,
)
_CONSEQUENTIAL: list[tuple[str, re.Pattern[str]]] = [
    ("transfer", re.compile(r"\b(transfer|withdraw|send money|wire)\b", re.I)),
    (
        "payment",
        re.compile(
            r"\b(pay|buy|purchase|donate|subscribe|bid)\b|\bplace (your |my )?order\b|\border now\b"
            r"|\b(upgrade|start) (plan|subscription|membership|trial)\b",
            re.I,
        ),
    ),
    (
        "deletion",
        re.compile(
            r"\b(delete|remove|erase|discard|deactivate|destroy|unsubscribe|wipe)\b"
            r"|\bclose (my |your )?account\b|\bclear all\b|\bempty\b",
            re.I,
        ),
    ),
    ("message", re.compile(r"\b(send|reply|forward|invite|share|message)\b", re.I)),
    ("publish", re.compile(r"\b(post|publish|tweet|comment|go live)\b", re.I)),
    ("agreement", re.compile(r"\b(agree|accept|consent|sign (the|this)|e-?sign)\b", re.I)),
    (
        "settings",
        re.compile(
            r"^save\b|\bchange (password|email|plan)\b|\bupdate (profile|settings|password|email)\b"
            r"|\b(enable|disable|revoke|authori[sz]e|grant)\b",
            re.I,
        ),
    ),
    (
        "submission",
        re.compile(
            r"\b(submit|apply|register|sign ?up|enrol+|book|reserve|confirm|finish|complete)\b"
            r"|\bcreate (an |my )?account\b",
            re.I,
        ),
    ),
]
_LINK_START = re.compile(
    r"^(delete|remove|unsubscribe|confirm|pay|deactivate|revoke|approve|cancel my)\b", re.I
)
_RISKY_PATH = re.compile(
    r"/(delete|remove|destroy|unsubscribe|deactivate|revoke|purchase|transfer|confirm)(/|$|\?|\.)",
    re.I,
)
_SAFE_SUBMIT = re.compile(
    r"^(search|find|go|filter|apply filters?|show( results)?|update results|look ?up|next|continue"
    r"|back|previous|review)\b",
    re.I,
)
_LOGIN = re.compile(r"\b(log ?in|sign ?in|continue|next)\b", re.I)
_REGISTER = re.compile(r"\b(sign ?up|register|create)\b", re.I)
_AFFIRM = re.compile(r"^(ok(ay)?|yes|continue|next|proceed|got it|sure|go)\b", re.I)
_GRAVE = re.compile(
    r"permanently|cannot be undone|can't be undone|irreversible|\bdelete\b|will be charged"
    r"|total due|\bpay(ment)?\b|purchase",
    re.I,
)
_PERSONAL = re.compile(r"[\w.+\-]+@[\w\-]+\.[\w.\-]+|\+?\d[\d ()\-]{7,}\d")
_HOST = re.compile(r"\b((?:[a-z0-9\-]+\.)+[a-z]{2,}|localhost|127\.0\.0\.1)\b", re.I)


def categorise(label: str) -> str:
    """Consequence category implied by a control's label, or an empty string."""
    if _BENIGN.search(label):
        return ""
    return next((name for name, pattern in _CONSEQUENTIAL if pattern.search(label)), "")


class PolicyEngine:
    def __init__(self, network: NetworkPolicy, vault: SecretVault) -> None:
        self._network = network
        self._vault = vault

    def evaluate(
        self, action: BrowserAction, observation: Observation | None, context: PolicyContext
    ) -> PolicyDecision:
        """Judge one fully-specified action against the page it targets."""
        element = observation.element(getattr(action, "element_id", None)) if observation else None
        form = observation.form_of(element) if observation else None
        try:
            verdict, category, grants = self._judge(action, element, form, observation, context)
        except EgressDenied as exc:
            return PolicyDecision(verdict=Verdict.DENY, category="network", reason=str(exc))
        except PermissionError as exc:
            return PolicyDecision(verdict=Verdict.DENY, category="secret", reason=str(exc))
        if verdict is Verdict.DENY:
            return PolicyDecision(verdict=verdict, category=category, reason="no such control")
        if verdict is Verdict.ALLOW and context.escalated:
            verdict, category = Verdict.APPROVE, "state_change"
        activates = isinstance(action, a.Click | a.ClickPoint | a.PressKey)
        if verdict is Verdict.ALLOW and context.step_irreversible and activates and not grants:
            verdict, category = Verdict.APPROVE, "submission"
        if verdict is Verdict.ALLOW:
            return PolicyDecision(verdict=verdict, grants_mutation=grants)
        return self._describe(action, element, form, observation, category)

    # -- judgement ---------------------------------------------------------------------------

    def _judge(
        self,
        action: BrowserAction,
        element: Element | None,
        form: Form | None,
        observation: Observation | None,
        context: PolicyContext,
    ) -> tuple[Verdict, str, bool]:
        allow = (Verdict.ALLOW, "", False)
        match action:
            case a.Navigate(url=url) | a.OpenTab(url=url):
                self._network.check_url(url)
                if self._discloses(url, context.user_text):
                    return Verdict.APPROVE, "data_disclosure", False
                return allow
            case a.Fill(value=value) | a.Type(value=value):
                return self._judge_entry(value, element, observation, context)
            case a.UploadFile():
                return Verdict.APPROVE, "upload", True
            case a.Check() if element and categorise(element.name) == "agreement":
                return Verdict.APPROVE, "agreement", False
            case a.ClickPoint(label=label):
                category = categorise(label)
                return (Verdict.APPROVE, category, True) if category else allow
            case a.PressKey(key=key) if key in ("Enter", "Space"):
                return self._judge_key(key, element, form, observation)
            case a.Click():
                return self._judge_activation(element, form, observation)
        return allow

    def _judge_entry(
        self,
        value: str,
        element: Element | None,
        observation: Observation | None,
        context: PolicyContext,
    ) -> tuple[Verdict, str, bool]:
        url = observation.url if observation else ""
        if SECRET_REF.search(value):
            if not self._vault.permits(value, url):
                raise PermissionError("that secret is not registered for this site")
            return Verdict.ALLOW, "", False
        if element and (element.sensitive or is_sensitive_label(element.name)):
            return Verdict.APPROVE, "sensitive_data", False
        named = _HOST.findall(context.user_text)
        host = urlsplit(url).hostname or ""
        # Ignore the domains inside email addresses: they are data, not destinations.
        named = [h for h in named if f"@{h}" not in context.user_text]
        if named and not host_matches(host, named) and self._is_personal(value, context.user_text):
            return Verdict.APPROVE, "data_disclosure", False
        return Verdict.ALLOW, "", False

    def _judge_key(
        self,
        key: str,
        element: Element | None,
        form: Form | None,
        observation: Observation | None,
    ) -> tuple[Verdict, str, bool]:
        if element and element.role in ("button", "link", "checkbox", "tab", "menuitem"):
            return self._judge_activation(element, form, observation)
        if key != "Enter" or (element and element.tag == "textarea"):
            return Verdict.ALLOW, "", False
        if element is None:
            # The key goes to whatever is focused; assume the riskiest form on the page.
            risky = [f for f in observation.forms if not f.is_search] if observation else []
            return (Verdict.APPROVE, "submission", True) if risky else (Verdict.ALLOW, "", False)
        if form is None:
            return Verdict.ALLOW, "", False
        label = form.submit_labels[0] if form.submit_labels else ""
        return self._judge_submit(label, form)

    def _judge_activation(
        self, element: Element | None, form: Form | None, observation: Observation | None
    ) -> tuple[Verdict, str, bool]:
        if element is None:
            return Verdict.DENY, "unknown_target", False
        label = element.name
        if element.role == "link" and element.href:
            if urlsplit(element.href).scheme in ("http", "https"):
                self._network.check_url(element.href)
            if _LINK_START.search(label) or _RISKY_PATH.search(urlsplit(element.href).path):
                return Verdict.APPROVE, categorise(label) or "submission", True
            return Verdict.ALLOW, "", False
        if element.in_dialog and observation and _AFFIRM.search(label):
            text = " ".join(f"{d.name} {d.text}" for d in observation.dialogs)
            if _GRAVE.search(text):
                return Verdict.APPROVE, categorise(text) or "submission", True
        if element.submits and form:
            return self._judge_submit(label, form)
        if category := categorise(label):
            return Verdict.APPROVE, category, True
        return Verdict.ALLOW, "", False

    @staticmethod
    def _judge_submit(label: str, form: Form) -> tuple[Verdict, str, bool]:
        if form.is_search and not categorise(label):
            return Verdict.ALLOW, "", True
        if form.has_payment:
            return Verdict.APPROVE, "payment", True
        if form.has_password and _LOGIN.search(label) and not _REGISTER.search(label):
            # Passwords only enter a form through a bound secret or an explicit approval, so
            # signing in uses credentials the user already released to this site.
            return Verdict.ALLOW, "", True
        if category := categorise(label):
            return Verdict.APPROVE, category, True
        if _BENIGN.search(label) or _SAFE_SUBMIT.search(label):
            # Not granted: if this turns out to write data, the network guard stops it.
            return Verdict.ALLOW, "", False
        return Verdict.APPROVE, "submission", True

    # -- disclosure --------------------------------------------------------------------------

    def _is_personal(self, value: str, user_text: str) -> bool:
        return bool(_PERSONAL.search(value)) and value.strip() in user_text

    def _discloses(self, url: str, user_text: str) -> bool:
        """Whether a URL the user did not write carries the user's data or a stored secret."""
        if url in user_text:
            return False
        parts = urlsplit(url)
        payload = unquote(f"{parts.path}?{parts.query}#{parts.fragment}")
        private = {*_PERSONAL.findall(user_text), *self._vault.values()}
        return bool(SECRET_REF.search(payload)) or any(p in payload for p in private if len(p) > 5)

    # -- description -------------------------------------------------------------------------

    def _describe(
        self,
        action: BrowserAction,
        element: Element | None,
        form: Form | None,
        observation: Observation | None,
        category: str,
    ) -> PolicyDecision:
        url = observation.url if observation else ""
        parts = urlsplit(url)
        values = _form_values(form, observation) if form and observation else {}
        summary = self._summary(action, element, form)
        match action:
            case a.Fill(value=value) | a.Type(value=value):
                name = element.name if element else "field"
                sensitive = element is not None and element.sensitive
                values = {name: MASK if sensitive else value}
            case a.UploadFile(file_id=file_id):
                file = self._vault.file(file_id)
                values = {"File": file.name if file else "unknown file"}
            case a.Navigate(url=target) | a.OpenTab(url=target):
                values = {"Address": target}
        digest = stable_hash(
            [
                action.model_dump(exclude={"element_id"}),
                element.key if element else "",
                parts.scheme,
                parts.netloc,
                parts.path,
                values,
            ],
            length=32,
        )
        account = next(
            (
                m.group()
                for e in (observation.elements if observation else [])
                if e.landmark in ("header", "nav", "navigation")
                and (m := re.search(r"[\w.+\-]+@[\w.\-]+", e.name))
            ),
            "",
        )
        return PolicyDecision(
            verdict=Verdict.APPROVE,
            category=category,
            reason=_REASONS.get(category, "it has consequences"),
            summary=summary,
            site=parts.netloc,
            account=account,
            values=values,
            digest=digest,
            grants_mutation=not isinstance(action, a.Fill | a.Type | a.Navigate | a.OpenTab),
        )

    @staticmethod
    def _summary(action: BrowserAction, element: Element | None, form: Form | None) -> str:
        name = element.name if element else ""
        match action:
            case a.PressKey(key=key):
                return (
                    f"Press {key} to submit {form.name or 'the form'}" if form else f"Press {key}"
                )
            case a.Fill() | a.Type():
                return f'Enter data into "{name}"'
            case a.UploadFile():
                return f'Upload a file to "{name}"'
            case a.Check():
                return f'Tick "{name}"'
            case a.Navigate() | a.OpenTab():
                return "Open a link that contains your information"
            case a.ClickPoint(label=label):
                return f'Click "{label}"'
        return f'Click "{name}"' + (f" ({element.context})" if element and element.context else "")


def _form_values(form: Form, observation: Observation) -> dict[str, str]:
    values: dict[str, str] = {}
    for element in observation.elements:
        if element.form != form.index or element.role in ("button", "link"):
            continue
        if element.checked is not None:
            shown = "yes" if element.checked else "no"
        elif element.sensitive:
            shown = MASK if element.has_value else ""
        else:
            shown = element.value
        if shown:
            values[element.name or element.attr_name or element.id] = shown
    return values
