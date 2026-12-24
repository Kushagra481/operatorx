"""A deterministic model provider: real parsing and grounding, no neural network.

It understands direct instructions ("search for "x"", "fill "a" into "Email""), reads the same
typed inputs as a hosted model, and must locate everything on the observed page. It never sees
expected answers, so it can fail. It exists for offline demos, CI, and measuring the agent harness;
it says nothing about how well a language model would reason.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from typing import Any, cast

from pydantic import BaseModel

from operatorx.agent.instructions import Intent, classify
from operatorx.agent.reasoning import contracts as c
from operatorx.browser.observation import Element, Observation
from operatorx.models import ModelError, ModelRequest, ModelResult

_QUOTED = r"[\"“”'](?P<{}>[^\"“”]+?)[\"“”']"
_ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "last": -1}


def _p(pattern: str) -> re.Pattern[str]:
    return re.compile(
        rf"^(?:please |also |then |and |now |instead,? |actually,? )*{pattern}$", re.I
    )


def _arg(name: str) -> str:
    return _QUOTED.format(name)


CLAUSES: list[tuple[str, re.Pattern[str]]] = [
    ("open_tab", _p(r"open (?P<url>https?://\S+) in a new tab")),
    ("open", _p(r"(?:go to|open|visit|navigate to|start at) (?P<url>https?://\S+)")),
    ("search", _p(rf"search (?:for )?(?:{_arg('query')}|(?P<bare>[\w][\w \-+.]*))")),
    (
        "fill",
        _p(
            rf"(?:fill|enter|type|put|use) (?:in )?{_arg('value')} (?:in|into|for|as)"
            rf" (?:the )?(?:{_arg('label')}|(?P<bare>[\w ]+?))(?: field)?"
        ),
    ),
    (
        "fill",
        _p(
            rf"(?:set|change) (?:the )?(?:{_arg('label')}|(?P<bare>[\w ]+?))(?: field)? to"
            rf" {_arg('value')}"
        ),
    ),
    (
        "select",
        _p(
            rf"(?:select|choose|pick) {_arg('option')} (?:in|from|for|under)"
            rf" (?:the )?{_arg('label')}"
        ),
    ),
    (
        "filter",
        _p(
            rf"(?:filter (?:by|for|to)|only (?:look for|show|include|want|consider|find))"
            rf" (?:{_arg('value')}|(?P<bare>[\w\-]+))"
            r"(?: (?:roles?|jobs?|results?|items?|products?|ones|positions?|options?))?"
        ),
    ),
    ("uncheck", _p(rf"(?:uncheck|untick) (?:the )?{_arg('name')}")),
    ("check", _p(rf"(?:check|tick) (?:the )?{_arg('name')}")),
    (
        "nth",
        _p(
            r"(?:open|choose|select|pick|click) the (?P<nth>first|second|third|fourth|fifth|last)"
            r" (?:result|option|item|one|link|product|job)(?: instead)?"
        ),
    ),
    ("switch_tab", _p(rf"switch to (?:the )?(?:tab )?{_arg('name')}(?: tab)?")),
    ("close_tab", _p(r"close (?:this|the current) tab")),
    (
        "click",
        _p(
            rf"(?:click|press|open|choose|select)(?: on)? (?:the )?{_arg('name')}"
            rf"(?: (?:button|link|tab|option))?(?: (?:in|for|on|under|next to)"
            rf" (?:the )?{_arg('context')})?"
        ),
    ),
    (
        "page_until",
        _p(
            rf"(?:page through|keep paging|go through) (?:the )?(?:results|pages)"
            rf" until (?:you see )?{_arg('text')}"
        ),
    ),
    ("scroll_until", _p(rf"scroll (?:down )?until (?:you see )?{_arg('text')}")),
    ("wait", _p(rf"wait (?:for|until you see) {_arg('text')}")),
    ("upload", _p(rf"upload (?:the file )?{_arg('file')} (?:to|into|as) (?:the )?{_arg('label')}")),
    ("back", _p(r"go back")),
    ("extract", _p(r"(?:read|extract|report|note|collect|summari[sz]e|tell me|find out)\b.*")),
]
_EXPECT = re.compile(rf",? and expect {_arg('expect')}$", re.I)


class Clause(BaseModel):
    kind: str
    args: dict[str, str]
    expect: str | None = None

    def get(self, *names: str) -> str:
        return next((self.args[n] for n in names if self.args.get(n)), "")


def parse_clause(text: str) -> Clause | None:
    """Parse one instruction, or None when it is outside the supported grammar."""
    said = text.strip().rstrip(".!")
    expect = None
    if found := _EXPECT.search(said):
        expect, said = found["expect"], said[: found.start()]
    for kind, pattern in CLAUSES:
        if match := pattern.match(said):
            args = {k: v.strip() for k, v in match.groupdict().items() if v}
            return Clause(kind=kind, args=args, expect=expect)
    return None


_FILLER = re.compile(r"^(?:(?:actually|instead|wait|no|ok|okay|please|sorry)\b[,.]?\s*)+", re.I)


def split_goal(goal: str) -> list[str]:
    """Split a request into clauses without breaking inside quotes or URLs."""
    quotes: list[str] = []

    def stash(match: re.Match[str]) -> str:
        quotes.append(match.group())
        return f"\x00{len(quotes) - 1}\x00"

    held = re.sub(r"[\"“][^\"“”]*[\"”]", stash, goal)
    parts = re.split(
        r"\.\s+|;\s*|\n+|,?\s+(?:and\s+)?then\s+"
        r"|,\s*(?:and\s+)?(?=(?:go|open|search|fill|click|select|choose|pick|read|report|only)\b)",
        _FILLER.sub("", held.strip().rstrip(".")),
    )
    restored = (re.sub(r"\x00(\d+)\x00", lambda m: quotes[int(m[1])], p) for p in parts)
    return [p.strip() for p in restored if p.strip()]


def _words(text: str) -> str:
    return re.sub(r"\W+", " ", text.casefold()).strip()


def _find(obs: Observation, name: str, roles: Iterable[str], context: str = "") -> Element | None:
    """Best enabled match by accessible name: exact, then prefix, then containment."""
    wanted, allowed = _words(name), set(roles)
    pool = [e for e in obs.elements if e.role in allowed and not e.disabled]
    if context:
        pool = [e for e in pool if _words(context) in _words(e.context)] or pool
    tests: list[Callable[[str], bool]] = [
        lambda n: n == wanted,
        lambda n: n.startswith(wanted),
        lambda n: wanted in n,
    ]
    for test in tests:
        found = [e for e in pool if e.name and test(_words(e.name))]
        if found:
            return min(found, key=lambda e: (not e.in_dialog, e.obscured, not e.in_viewport))
    return None


_CLICKABLE = ("button", "link", "tab", "menuitem", "option", "switch", "generic", "radio")
_TEXT = ("textbox", "searchbox", "combobox", "spinbutton")


def _action(type_: str, element: Element | None = None, **fields: Any) -> c.ProposedAction:
    data: dict[str, Any] = {
        "type": type_,
        "element_id": element.id if element else None,
        "value": None,
        "url": None,
        "tab_id": None,
        "direction": None,
    }
    return c.ProposedAction(**(data | fields))


def _act(
    action: c.ProposedAction, reason: str, *, completes: bool = True, expect: str | None = None
) -> c.ActionDecision:
    return c.ActionDecision(
        kind="act",
        reason=reason,
        action=action,
        completes_step=completes,
        expected_text=expect if completes else None,
        question=None,
    )


def _other(kind: str, reason: str, question: str | None = None) -> c.ActionDecision:
    return c.ActionDecision(
        kind=cast(Any, kind),
        reason=reason,
        action=None,
        completes_step=False,
        expected_text=None,
        question=question,
    )


class RulesProvider:
    """Implements :class:`operatorx.models.ModelProvider` without any network access."""

    name = "rules"

    async def generate[T: BaseModel](self, model: str, request: ModelRequest[T]) -> ModelResult[T]:
        payload = request.payload
        match payload:
            case c.PlanInput():
                value: BaseModel = self._plan(payload)
            case c.SelectInput():
                value = self._select(payload)
            case c.VerifyInput():
                value = self._verify(payload)
            case c.AnswerInput():
                value = c.Answer(text=self._answer(payload))
            case c.FinalInput():
                value = c.FinalReport(summary=self._final(payload))
            case c.IntentInput():
                guess = classify(payload.utterance, active=True, awaiting=payload.awaiting)
                known = parse_clause(payload.utterance) or split_goal(payload.utterance)
                fallback = Intent.MODIFY_GOAL if known else Intent.QUESTION
                value = c.IntentDecision(intent=guess.intent if guess else fallback)
            case _:
                raise ModelError(f"the rules provider cannot handle {type(payload).__name__}")
        return ModelResult(value=cast(T, value))

    async def close(self) -> None:
        return None

    @staticmethod
    def _verify(data: c.VerifyInput) -> c.Verdict:
        """An explicit expectation that never appeared, or a page error, means failure."""
        clause = parse_clause(data.step)
        if clause and clause.expect:
            return c.Verdict(satisfied=False, evidence=f"{clause.expect!r} did not appear")
        page = data.observation
        quote = next(iter([*page.errors, page.title, *page.headings, page.text[:60]]), "")
        return c.Verdict(satisfied=not page.errors, evidence=quote or page.text[:60])

    # -- planning ----------------------------------------------------------------------------

    def _plan(self, data: c.PlanInput) -> c.PlanOutput:
        if data.new_corrections:
            steps = [s for s in data.remaining if s != data.blocked_step]
            if not data.completed and not steps:
                steps = [s for s in split_goal(data.goal) if parse_clause(s)]
            for correction in data.new_corrections:
                steps = self._correct(steps, split_goal(correction))
        elif data.completed or data.remaining:
            steps = list(data.remaining)
        else:
            steps = split_goal(data.goal)
        unknown = [s for s in steps if parse_clause(s) is None]
        if unknown:
            return c.PlanOutput(
                steps=[],
                missing_information=[
                    f"I run without a language model right now and cannot interpret "
                    f'"{unknown[0]}". '
                    "Rephrase it as a direct instruction, or configure a model provider."
                ],
            )
        return c.PlanOutput(steps=[self._step(s) for s in steps], missing_information=[])

    @staticmethod
    def _step(text: str) -> c.PlannedStep:
        clause = parse_clause(text)
        name = clause.get("name") if clause else ""
        return c.PlannedStep(
            description=text,
            success_text=clause.expect if clause else None,
            irreversible=bool(re.search(r"submit|send|pay|buy|order|delete|publish", name, re.I)),
        )

    @staticmethod
    def _correct(steps: list[str], corrections: list[str]) -> list[str]:
        """Merge corrections into the remaining steps, replacing what they supersede."""
        position = 0
        for text in corrections:
            new = parse_clause(text)
            if new is None:
                steps.insert(position, text)
                position += 1
                continue
            label = _words(new.get("label", "bare"))
            replaced = False
            for index, step in enumerate(steps):
                old = parse_clause(step)
                if old is None or old.kind != new.kind:
                    continue
                same_field = (
                    new.kind in ("fill", "select")
                    and label
                    and (label in _words(old.get("label", "bare")))
                )
                if same_field or new.kind in ("search", "nth"):
                    steps[index], replaced = text, True
                    break
            if replaced:
                continue
            if new.kind == "filter":
                # Filters apply to a results page, so they go before the first step that reads it.
                reads = ("extract", "nth", "page_until", "click")
                kinds = [(parse_clause(s) or Clause(kind="", args={})).kind for s in steps]
                at = next((i for i, kind in enumerate(kinds) if kind in reads), len(steps))
                steps.insert(at, text)
            else:
                steps.insert(position, text)
                position += 1
        return steps

    # -- action selection --------------------------------------------------------------------

    def _select(self, data: c.SelectInput) -> c.ActionDecision:
        clause = parse_clause(data.step)
        if clause is None:
            return _other("need_user", "unsupported step", f"How should I handle: {data.step}?")
        handler = getattr(self, f"_do_{clause.kind}")
        return handler(clause, data.observation, data)

    @staticmethod
    def _missing(obs: Observation, what: str) -> c.ActionDecision:
        """Look further down the page before giving up on a target."""
        below = obs.scroll_y + obs.viewport_height < obs.page_height - 5
        if obs.omitted_elements and below:
            return _act(_action("scroll", direction="down"), f"looking for {what}", completes=False)
        return _other("replan", f"cannot find {what} on this page")

    def _do_open(self, k: Clause, obs: Observation, _: c.SelectInput) -> c.ActionDecision:
        return _act(_action("navigate", url=k.get("url")), "Opening the page", expect=k.expect)

    def _do_open_tab(self, k: Clause, obs: Observation, _: c.SelectInput) -> c.ActionDecision:
        return _act(_action("open_tab", url=k.get("url")), "Opening a new tab", expect=k.expect)

    def _do_back(self, k: Clause, obs: Observation, _: c.SelectInput) -> c.ActionDecision:
        return _act(_action("go_back"), "Going back", expect=k.expect)

    def _do_close_tab(self, k: Clause, obs: Observation, _: c.SelectInput) -> c.ActionDecision:
        return _act(_action("close_tab", tab_id=obs.active_tab), "Closing this tab")

    def _do_switch_tab(self, k: Clause, obs: Observation, _: c.SelectInput) -> c.ActionDecision:
        wanted = _words(k.get("name"))
        tab = next((t for t in obs.tabs if wanted in _words(t.title)), None)
        if tab is None:
            return _other("replan", f"no tab titled {k.get('name')!r}")
        return _act(_action("switch_tab", tab_id=tab.id), "Switching tabs", expect=k.expect)

    def _do_search(self, k: Clause, obs: Observation, _: c.SelectInput) -> c.ActionDecision:
        query = k.get("query", "bare")
        box = next((e for e in obs.elements if e.role == "searchbox"), None) or _find(
            obs, "search", _TEXT
        )
        if box is None:
            return self._missing(obs, "a search box")
        if box.value != query:
            return _act(_action("fill", box, value=query), "Entering the search", completes=False)
        button = next(
            (e for e in obs.elements if e.submits and e.form == box.form and e.form is not None),
            None,
        )
        action = _action("click", button) if button else _action("press_key", box, value="Enter")
        return _act(action, "Running the search", expect=k.expect)

    def _do_fill(self, k: Clause, obs: Observation, _: c.SelectInput) -> c.ActionDecision:
        label = k.get("label", "bare")
        field = _find(obs, label, _TEXT)
        if field is None:
            return self._missing(obs, f"a field named {label!r}")
        return _act(
            _action("fill", field, value=k.get("value")), f"Filling {label}", expect=k.expect
        )

    def _do_select(self, k: Clause, obs: Observation, _: c.SelectInput) -> c.ActionDecision:
        field = _find(obs, k.get("label"), ("combobox", "listbox"))
        if field is None:
            return self._missing(obs, f"a menu named {k.get('label')!r}")
        option = self._option(field, k.get("option"))
        if option is None:
            return _other(
                "need_user",
                "option missing",
                f"{k.get('label')} has no "
                f"{k.get('option')!r}. Options: {', '.join(field.options)}. Which one?",
            )
        return _act(
            _action("select_option", field, value=option), "Selecting an option", expect=k.expect
        )

    @staticmethod
    def _option(field: Element, wanted: str) -> str | None:
        exact = [o for o in field.options if _words(o) == _words(wanted)]
        partial = [o for o in field.options if _words(wanted) in _words(o)]
        return next(iter(exact + partial), None)

    def _do_filter(self, k: Clause, obs: Observation, _: c.SelectInput) -> c.ActionDecision:
        value = k.get("value", "bare")
        for element in obs.elements:
            if element.role == "combobox" and (option := self._option(element, value)):
                return _act(
                    _action("select_option", element, value=option),
                    f"Filtering {value}",
                    expect=k.expect,
                )
        if box := _find(obs, value, ("checkbox", "radio")):
            return _act(_action("check", box), f"Filtering {value}", expect=k.expect)
        if control := _find(obs, value, ("button", "tab")):
            return _act(_action("click", control), f"Filtering {value}", expect=k.expect)
        return self._missing(obs, f"a filter for {value!r}")

    def _do_check(self, k: Clause, obs: Observation, _: c.SelectInput) -> c.ActionDecision:
        return self._toggle("check", k, obs)

    def _do_uncheck(self, k: Clause, obs: Observation, _: c.SelectInput) -> c.ActionDecision:
        return self._toggle("uncheck", k, obs)

    def _toggle(self, type_: str, k: Clause, obs: Observation) -> c.ActionDecision:
        box = _find(obs, k.get("name"), ("checkbox", "radio", "switch"))
        if box is None:
            return self._missing(obs, f"a checkbox named {k.get('name')!r}")
        return _act(_action(type_, box), "Updating a checkbox", expect=k.expect)

    def _do_click(self, k: Clause, obs: Observation, _: c.SelectInput) -> c.ActionDecision:
        target = _find(obs, k.get("name"), _CLICKABLE, k.get("context"))
        if target is None:
            return self._missing(obs, f"{k.get('name')!r}")
        return _act(_action("click", target), f"Choosing {target.name}", expect=k.expect)

    def _do_nth(self, k: Clause, obs: Observation, _: c.SelectInput) -> c.ActionDecision:
        links = [
            e
            for e in obs.elements
            if e.role == "link" and e.context and e.landmark not in ("nav", "header", "footer")
        ]
        nth = _ORDINALS[k.get("nth").lower()]
        if not links or nth > len(links):
            return self._missing(obs, f"the {k.get('nth')} result")
        target = links[nth - 1 if nth > 0 else nth]
        return _act(_action("click", target), f"Opening {target.name}", expect=k.expect)

    def _do_page_until(self, k: Clause, obs: Observation, _: c.SelectInput) -> c.ActionDecision:
        if _words(k.get("text")) in _words(obs.text):
            return _other("step_done", "found it")
        following = _find(obs, "next", ("link", "button"))
        if following is None:
            return _other("replan", f"reached the last page without {k.get('text')!r}")
        return _act(_action("click", following), "Checking the next page", completes=False)

    def _do_scroll_until(self, k: Clause, obs: Observation, _: c.SelectInput) -> c.ActionDecision:
        if _words(k.get("text")) in _words(obs.text):
            return _other("step_done", "found it")
        return _act(_action("scroll", direction="bottom"), "Scrolling down", completes=False)

    def _do_wait(self, k: Clause, obs: Observation, _: c.SelectInput) -> c.ActionDecision:
        return _act(_action("wait_for", value=k.get("text")), "Waiting", expect=k.get("text"))

    def _do_upload(self, k: Clause, obs: Observation, data: c.SelectInput) -> c.ActionDecision:
        field = _find(obs, k.get("label"), ("file",))
        file = next((f for f in data.files if k.get("file") in f), None)
        if file is None:
            return _other("need_user", "no such file", f"Please attach {k.get('file')} first.")
        if field is None:
            return self._missing(obs, f"an upload field named {k.get('label')!r}")
        return _act(_action("upload_file", field, value=file.split()[0]), "Attaching the file")

    def _do_extract(self, k: Clause, obs: Observation, _: c.SelectInput) -> c.ActionDecision:
        return _act(_action("extract_content"), "Reading the page")

    # -- language ----------------------------------------------------------------------------

    @staticmethod
    def _answer(data: c.AnswerInput) -> str:
        done, total = len(data.completed), len(data.completed) + len(data.remaining)
        if re.search(r"\b(find|found|result|so far)\b", data.question, re.I) and data.findings:
            return f"So far I have: {data.findings[-1][:200]}"
        if data.current_step:
            return f"I'm on step {min(done + 1, total)} of {total}: {data.current_step}."
        return f"The task is {data.status}. {done} of {total} steps are done."

    @staticmethod
    def _final(data: c.FinalInput) -> str:
        lines = [f"Completed {len(data.completed)} verified steps."]
        if data.findings:
            lines.append("Page content collected:\n" + "\n\n".join(data.findings))
        if data.unfinished:
            lines.append("Not finished: " + "; ".join(data.unfinished))
        if data.blockers:
            lines.append("Blocked by: " + "; ".join(data.blockers))
        return "\n".join(lines)
