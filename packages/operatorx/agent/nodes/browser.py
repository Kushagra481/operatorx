"""Observe, select, judge, execute, and verify one browser action."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from langgraph.runtime import Runtime
from playwright.async_api import Error as PlaywrightError
from pydantic import ValidationError

from operatorx.agent.deps import AgentDeps
from operatorx.agent.planning.nodes import emit_plan
from operatorx.agent.policies import PolicyContext, PolicyDecision, Verdict
from operatorx.agent.reasoning.contracts import ProposedAction, SelectInput
from operatorx.agent.state import (
    ActionRecord,
    AgentState,
    Approval,
    ErrorRecord,
    ExecutionStatus,
    PendingAction,
    PlanStep,
    UserWait,
    active_step,
    host_corpus,
    user_named,
)
from operatorx.agent.verification import compare, verify
from operatorx.agent.verification.checks import confirm, contains
from operatorx.browser import ACTION_ADAPTER, ActionResult, ErrorKind, Observation
from operatorx.browser import actions as a
from operatorx.browser.actions import IDEMPOTENT, action_signature
from operatorx.browser.grounding import Confidence, assess
from operatorx.events import EventType
from operatorx.models import ModelError
from operatorx.shared.errors import TaskInterrupted
from operatorx.shared.ids import new_id, utcnow

log = logging.getLogger(__name__)
MAX_HISTORY = 50
#: Identical (page state, action) pairs tolerated before the step is treated as a loop.
MAX_REPEATS = 3
#: Repeating one of these right after it was verified has no further effect.
_SETTLED = {"navigate", "fill", "select_option", "check", "uncheck", "extract_content"}
_VALUE_FIELD = {
    "fill": "value",
    "type": "value",
    "select_option": "option",
    "press_key": "key",
    "wait_for": "text",
    "upload_file": "file_id",
}


def failed(state: AgentState, kind: str, message: str) -> AgentState:
    """Route to recovery with a typed reason."""
    step = active_step(state)
    error = ErrorRecord(step_id=step.id if step else "", kind=kind, message=message[:300])
    return AgentState(failure=error)


async def observe_browser(state: AgentState, runtime: Runtime[AgentDeps]) -> AgentState:
    """Refresh the page observation, reusing the one verification just produced."""
    deps = runtime.context
    try:
        session = await deps.browser.session()
        restore = await _restore_after_restart(state, deps)
        if restore is None and state["observation_fresh"] and state["browser_observation"]:
            known = state["browser_observation"]
            return AgentState(observation_fresh=False, failure=None) | _hand_over(state, known)
        with deps.metrics.timed("observe"):
            observation = await session.observe()
    except PlaywrightError as exc:
        return failed(state, ErrorKind.BROWSER_LOST, str(exc).splitlines()[0])
    await _emit_observation(deps, observation)
    update = AgentState(
        browser_observation=observation,
        observation_fresh=False,
        failure=None,
        active_tab=observation.active_tab,
        page_summary=f"{observation.title} ({observation.url})",
        browser_epoch=session.epoch,
    )
    return update | (restore or {}) | _hand_over(state, observation)


def _hand_over(state: AgentState, observation: Observation) -> AgentState:
    """Captchas and one-time codes belong to the user; the agent never attempts them."""
    if not observation.challenge or state["waiting_for"] is not None:
        return AgentState()
    what = "a captcha" if observation.challenge == "captcha" else "a verification code"
    message = f"The site asks for {what}. Please complete it in the browser, then say resume."
    return AgentState(
        execution_status=ExecutionStatus.AWAITING_USER,
        waiting_for=UserWait(kind="authentication", message=message),
    )


async def _restore_after_restart(state: AgentState, deps: AgentDeps) -> AgentState | None:
    """Rebuild page context when a checkpoint outlived its browser.

    Text typed into a page is gone, so page-local steps finished on the last page are reopened.
    Steps that had consequences are never repeated.
    """
    session = await deps.browser.session()
    if not state["browser_epoch"] or state["browser_epoch"] == session.epoch:
        return None
    previous = state["browser_observation"]
    if previous is None or previous.url in ("", "about:blank"):
        return AgentState()
    await session.page.goto(previous.url, wait_until="domcontentloaded")
    await session.settle()
    plan = [step.model_copy() for step in state["plan"]]
    # What was done for these steps happened on a page that is gone. A new id keeps the old
    # records from counting as proof that the step is already finished.
    for step in reversed([s for s in plan if s.status == "done"]):
        if not step.page_local or step.consequential:
            break
        step.status, step.id = "pending", new_id("step")
    current = active_step(state)
    for step in plan:
        if current and step.id == current.id and not step.irreversible:
            step.id = new_id("step")
    await emit_plan(deps, plan)
    return AgentState(
        plan=plan,
        completed_steps=[s.description for s in plan if s.status == "done"],
        pending_action=None,
    )


async def _emit_observation(deps: AgentDeps, observation: Observation) -> None:
    await deps.emit(
        EventType.BROWSER_OBSERVATION,
        {
            "observation_id": observation.id,
            "url": observation.url,
            "title": observation.title,
            "elements": len(observation.elements),
            "omitted": observation.omitted_elements,
            "dialogs": [d.name for d in observation.dialogs],
            "errors": observation.errors,
            "extraction_ms": observation.extraction_ms,
            "tabs": [t.model_dump() for t in observation.tabs],
        },
    )


# -- selection -------------------------------------------------------------------------------------


async def select_action(state: AgentState, runtime: Runtime[AgentDeps]) -> AgentState:
    """Choose one action for the current step, or conclude something about the step."""
    deps = runtime.context
    step, observation = active_step(state), state["browser_observation"]
    if step is None or observation is None:
        return AgentState()
    held = state["pending_action"]
    if held is not None:
        # An approved or recovery action: re-bind it to the element in the new observation.
        return _rebind(state, held, observation)
    request = SelectInput(
        goal=state["original_goal"],
        corrections=state["corrections"],
        step=step.description,
        completed=state["completed_steps"],
        history=[_history_line(r) for r in state["action_history"][-8:]],
        done_in_step=[r.signature for r in state["action_history"] if r.step_id == step.id],
        recovery_note=state["recovery_note"],
        user_information=state["user_information"],
        secrets=deps.vault.describe(),
        files=[f"{f.file_id} {f.name}" for f in deps.vault.files()],
        observation=observation,
    )
    try:
        decision = await deps.mailbox.interruptible(deps.reasoner.select(request))
    except TaskInterrupted:
        return AgentState(observation_fresh=True)
    except ModelError as exc:
        return failed(state, "model", str(exc))
    match decision.kind:
        case "need_user":
            message = decision.question or decision.reason
            return AgentState(
                execution_status=ExecutionStatus.AWAITING_USER,
                waiting_for=UserWait(kind="information", message=message),
            )
        case "replan":
            return failed(state, ErrorKind.NOT_FOUND, decision.reason)
        case "step_done":
            return await _accept_done(state, step, observation, decision.reason, deps)
    if decision.action is None:
        return failed(state, "model", "the model proposed no action")
    try:
        action = to_action(decision.action)
    except ValidationError as exc:
        fields = sorted({str(error["loc"][-1]) for error in exc.errors() if error["loc"]})
        problem = f"{decision.action.type} needs a valid {' and '.join(fields)}"
        return failed(state, ErrorKind.INVALID, problem)
    element = observation.element(getattr(action, "element_id", None))
    if getattr(action, "element_id", None) and element is None:
        return failed(state, ErrorKind.NOT_FOUND, "the model chose an element that is not there")
    if _repeats(state, step, action, element.key if element else ""):
        # Doing it again cannot help, so either the step is finished or the model is stuck.
        done = f"{action.type} {element.name if element else ''} already worked"
        try:
            passed, evidence = await deps.mailbox.interruptible(
                confirm(step.description, done, observation.title, observation, deps)
            )
        except TaskInterrupted:
            return AgentState(observation_fresh=True)
        if passed:
            return await complete_step(state, step, evidence, deps) | AgentState(
                observation_fresh=True
            )
    expected = decision.expected_text
    if decision.completes_step and step.success_text:
        expected = step.success_text
    return AgentState(
        pending_action=PendingAction(
            action=action,
            element_key=element.key if element else "",
            label=element.name if element else "",
            reason=decision.reason,
            completes_step=decision.completes_step,
            expected_text=expected,
            expected_required=user_named(state, expected),
        )
    )


def _repeats(state: AgentState, step: PlanStep, action: a.BrowserAction, key: str) -> bool:
    """Whether this is the step's last action again, of a kind that changes nothing twice."""
    if action.type not in _SETTLED or step.irreversible or not state["action_history"]:
        return False
    last = state["action_history"][-1]
    same = last.signature == action_signature(action, key)
    return last.step_id == step.id and last.verified and same


def _history_line(record: ActionRecord) -> str:
    outcome = "worked" if record.verified else f"failed: {record.message}"
    return f"{record.type} {record.label!r} {outcome}"


def to_action(proposed: ProposedAction) -> a.BrowserAction:
    """Convert a flat model proposal into a validated action; extra fields are ignored."""
    data: dict[str, Any] = {"type": proposed.type}
    fields = {
        "element_id": proposed.element_id,
        "url": proposed.url,
        "tab_id": proposed.tab_id or proposed.element_id,
        "direction": proposed.direction,
    }
    if name := _VALUE_FIELD.get(proposed.type):
        fields[name] = proposed.value
    allowed = a.ACTION_FIELDS[proposed.type]
    # Some models write "" for a field they mean to leave out. Only a text value may be empty.
    empty = (None,) if name == "value" else (None, "")
    data |= {k: v for k, v in fields.items() if v not in empty and k in allowed}
    return ACTION_ADAPTER.validate_python(data)


def _rebind(state: AgentState, held: PendingAction, observation: Observation) -> AgentState:
    if not held.element_key:
        return AgentState()
    element = observation.by_key(held.element_key)
    if element is None:
        return AgentState(pending_action=None, pending_approval=None) | failed(
            state, ErrorKind.STALE_ELEMENT, f"{held.label!r} is no longer uniquely on the page"
        )
    action = held.action.model_copy(update={"element_id": element.id})
    return AgentState(pending_action=held.model_copy(update={"action": action}))


async def _accept_done(
    state: AgentState, step: PlanStep, observation: Observation, reason: str, deps: AgentDeps
) -> AgentState:
    """Accept "already done" only when the page supports it."""
    acted = any(r.step_id == step.id and r.verified for r in state["action_history"])
    if step.success_text and not contains(observation, step.success_text):
        return failed(state, ErrorKind.INVALID, f"{step.success_text!r} is not on the page")
    if step.irreversible and not acted:
        return failed(state, ErrorKind.INVALID, "nothing was done for this step")
    evidence = f"page shows {step.success_text!r}"
    if not step.success_text:
        # The claim alone is not evidence. A separate check has to quote the page.
        check = confirm(
            step.description, f"none, because: {reason}", observation.title, observation, deps
        )
        try:
            passed, evidence = await deps.mailbox.interruptible(check)
        except TaskInterrupted:
            return AgentState(observation_fresh=True)
        if not passed:
            return failed(state, ErrorKind.INVALID, f"not shown as done: {evidence}")
    return await complete_step(state, step, evidence, deps) | AgentState(observation_fresh=True)


# -- policy ----------------------------------------------------------------------------------------


async def evaluate_policy(state: AgentState, runtime: Runtime[AgentDeps]) -> AgentState:
    """Apply loop detection, grounding confidence, and the safety policy."""
    deps = runtime.context
    pending, observation, step = (
        state["pending_action"],
        state["browser_observation"],
        active_step(state),
    )
    if pending is None or observation is None or step is None:
        return AgentState()
    signature = action_signature(pending.action, pending.element_key)
    visit = f"{observation.fingerprint}:{signature}"
    seen = state["visits"].get(visit, 0) + 1
    visits = dict(list(state["visits"].items())[-200:]) | {visit: seen}
    if seen > MAX_REPEATS:
        return AgentState(pending_action=None, visits=visits) | failed(
            state, "loop", f"repeated {pending.action.type} {pending.label!r} without progress"
        )

    element = observation.element(getattr(pending.action, "element_id", None))
    level = Confidence.HIGH
    if element is not None:
        purpose = f"{step.description}\n{host_corpus(state)}"
        level, why = assess(element, observation, purpose)
        deps.metrics.count(f"confidence_{level}")
        if level is Confidence.LOW and pending.action.type not in a.READ_ONLY:
            question = f'I\'m not sure which control to use for "{step.description}": {why}.'
            return AgentState(
                pending_action=None,
                visits=visits,
                execution_status=ExecutionStatus.AWAITING_USER,
                waiting_for=UserWait(kind="information", message=question),
            )
        if element.obscured and observation.dialogs and not element.in_dialog:
            return AgentState(pending_action=None, visits=visits) | failed(
                state, ErrorKind.OBSCURED, f"{element.name!r} is covered by a dialog"
            )

    decision = deps.policy.evaluate(
        pending.action,
        observation,
        PolicyContext(
            user_text=host_corpus(state),
            escalated=pending.escalated,
            step_irreversible=step.irreversible and pending.completes_step,
        ),
    )
    match decision.verdict:
        case Verdict.DENY:
            deps.metrics.count("policy_denials")
            await deps.emit(
                EventType.POLICY_BLOCKED,
                {
                    "action": pending.action.type,
                    "label": pending.label,
                    "category": decision.category,
                    "reason": decision.reason,
                },
            )
            return AgentState(pending_action=None, visits=visits) | failed(
                state, ErrorKind.FORBIDDEN, f"not allowed: {decision.reason}"
            )
        case Verdict.APPROVE:
            if later := _belongs_later(state, step, pending):
                problem = f'{pending.label!r} is for a later step: "{later.description}"'
                return AgentState(pending_action=None, visits=visits) | failed(
                    state, ErrorKind.INVALID, problem
                )
            return AgentState(visits=visits) | _check_approval(state, pending, decision, deps)
    return AgentState(
        visits=visits,
        pending_approval=None,
        pending_action=pending.model_copy(
            update={
                "grants_mutation": decision.grants_mutation,
                "consequential": False,
                "corroborate": level is Confidence.MEDIUM,
            }
        ),
    )


def _belongs_later(state: AgentState, step: PlanStep, pending: PendingAction) -> PlanStep | None:
    """The later step that this consequential action was planned for, if the model jumped ahead.

    Asking for approval would not help: the user could approve an order before the address is in.
    """
    label = pending.label.strip().casefold()
    if step.irreversible or not label or label in step.description.casefold():
        return None
    return next(
        (
            s
            for s in state["plan"]
            if s.status == "pending" and s.irreversible and label in s.description.casefold()
        ),
        None,
    )


def _check_approval(
    state: AgentState, pending: PendingAction, decision: PolicyDecision, deps: AgentDeps
) -> AgentState:
    """Use a matching grant once, or prepare a new request for exactly this action."""
    grant = state["pending_approval"]
    if grant and grant.granted and grant.digest == decision.digest and grant.expires_at > utcnow():
        return AgentState(
            pending_approval=None,
            pending_action=pending.model_copy(
                update={"consequential": True, "grants_mutation": decision.grants_mutation}
            ),
        )
    # The waiting status is committed before the request is announced, so an immediate "yes" is
    # already recognised as an approval.
    return AgentState(
        execution_status=ExecutionStatus.AWAITING_APPROVAL,
        pending_approval=Approval(
            digest=decision.digest,
            category=decision.category,
            summary=decision.summary,
            site=decision.site,
            account=decision.account,
            values=decision.values,
            reason=decision.reason,
            expires_at=utcnow() + timedelta(seconds=deps.budgets.approval_ttl_s),
        ),
    )


async def request_user_approval(state: AgentState, runtime: Runtime[AgentDeps]) -> AgentState:
    """Show the user exactly what would happen, then block on their decision."""
    approval = state["pending_approval"]
    if approval is None:
        return AgentState()
    runtime.context.metrics.count("approvals_requested")
    await runtime.context.emit(
        EventType.APPROVAL_REQUIRED, approval.model_dump(mode="json"), correlation_id=approval.id
    )
    return AgentState()


# -- execution subgraph ----------------------------------------------------------------------------


async def execute_action(state: AgentState, runtime: Runtime[AgentDeps]) -> AgentState:
    """Perform the pending action at the last safe point."""
    deps = runtime.context
    pending, observation = state["pending_action"], state["browser_observation"]
    if pending is None or observation is None:
        return AgentState(last_result=None)
    if pending.action.type not in IDEMPOTENT and not await deps.ledger.begin(
        state["task_id"], pending.id
    ):
        # A previous process started this and died before recording the outcome.
        return AgentState(
            last_result=ActionResult(
                ok=False,
                action_type=pending.action.type,
                error=ErrorKind.BROWSER_LOST,
                message=f"unknown whether {pending.label!r} took effect before the restart",
            )
        )
    executor = await deps.executor()
    await deps.emit(
        EventType.BROWSER_ACTION_STARTED,
        {
            "action_id": pending.id,
            "type": pending.action.type,
            "label": pending.label,
            "reason": pending.reason,
            "box": _box(observation, pending),
        },
        correlation_id=pending.id,
    )
    try:
        with deps.metrics.timed("action", type=pending.action.type):
            result = await executor.execute(
                pending.action,
                observation,
                grant_mutations=pending.grants_mutation,
                before_mutation=deps.mailbox.check,
                corroborate=pending.corroborate,
            )
    except TaskInterrupted as exc:
        await deps.emit(
            EventType.BROWSER_ACTION_FAILED,
            {
                "action_id": pending.id,
                "type": pending.action.type,
                "label": pending.label,
                "error": "interrupted",
                "message": exc.reason,
            },
            correlation_id=pending.id,
        )
        return AgentState(last_result=None, pending_action=None, observation_fresh=True)
    deps.metrics.count("actions")
    deps.metrics.observe("action_overhead", result.duration_ms)
    deps.metrics.count("actions_ok" if result.ok else "actions_failed")
    kind = EventType.BROWSER_ACTION_COMPLETED if result.ok else EventType.BROWSER_ACTION_FAILED
    await deps.emit(
        kind,
        {
            "action_id": pending.id,
            "type": pending.action.type,
            "label": pending.label,
            "duration_ms": result.duration_ms,
            "settle_ms": result.settle_ms,
            "url": result.url_after,
            "error": result.error,
            "message": result.message,
            "grounding": result.signals.model_dump(),
            "approved": pending.consequential,
            "downloads": result.downloads,
            "dialogs": result.dialogs,
        },
        correlation_id=pending.id,
    )
    findings = state["findings"]
    if result.extracted:
        findings = [*findings, f"From {result.url_after}:\n{result.extracted}"][-20:]
    return AgentState(
        last_result=result.model_copy(update={"extracted": (result.extracted or "")[:200]}),
        findings=findings,
        actions_taken=state["actions_taken"] + 1,
    )


def _box(observation: Observation, pending: PendingAction) -> dict[str, float] | None:
    element = observation.element(getattr(pending.action, "element_id", None))
    return element.box.model_dump() if element and element.box else None


async def detect_state_change(state: AgentState, runtime: Runtime[AgentDeps]) -> AgentState:
    """Observe the result and describe what changed."""
    deps, pending = runtime.context, state["pending_action"]
    if state["last_result"] is None or pending is None:
        return AgentState()
    before = state["browser_observation"]
    try:
        with deps.metrics.timed("observe"):
            after = await (await deps.browser.session()).observe()
    except PlaywrightError as exc:
        return AgentState(
            last_result=state["last_result"].model_copy(
                update={
                    "ok": False,
                    "error": ErrorKind.BROWSER_LOST,
                    "message": str(exc).splitlines()[0],
                }
            )
        )
    change = compare(before, after)
    if before and pending.expected_text:
        change.expected_before = contains(before, pending.expected_text)
    await _emit_observation(deps, after)
    return AgentState(
        state_change=change,
        browser_observation=after,
        active_tab=after.active_tab,
        page_summary=f"{after.title} ({after.url})",
    )


async def verify_outcome(state: AgentState, runtime: Runtime[AgentDeps]) -> AgentState:
    """Check postconditions, record the evidence, and complete the step if it is finished."""
    deps = runtime.context
    pending, result, after, step = (
        state["pending_action"],
        state["last_result"],
        state["browser_observation"],
        active_step(state),
    )
    if pending is None or result is None or after is None or step is None:
        return AgentState()  # Interrupted before the mutation; nothing to verify.
    with deps.metrics.timed("verify"):
        record, after, error = await verify(
            pending,
            result,
            state["state_change"],
            state["page_summary"],
            after,
            step.description,
            deps,
        )
    record.step_id = step.id
    deps.metrics.count("verifications_passed" if record.passed else "verifications_failed")
    await deps.emit(
        EventType.VERIFICATION_COMPLETED,
        record.model_dump(mode="json") | {"step": step.description},
        correlation_id=pending.id,
    )
    history = ActionRecord(
        id=pending.id,
        step_id=step.id,
        type=pending.action.type,
        label=pending.label,
        signature=action_signature(pending.action, pending.element_key),
        ok=result.ok,
        verified=record.passed,
        error=error or "",
        message=record.evidence,
        url=result.url_after,
    )
    update = AgentState(
        action_history=[*state["action_history"], history][-MAX_HISTORY:],
        verification_history=[*state["verification_history"], record][-MAX_HISTORY:],
        browser_observation=after,
        observation_fresh=True,
    )
    if not record.passed:
        # The pending action is kept: recovery needs to know what was attempted.
        return update | failed(state, error or ErrorKind.INVALID, record.evidence)
    if state["retry_count"]:
        deps.metrics.count("recoveries_succeeded")
    update |= AgentState(pending_action=None, retry_count=0, recovery_note="", failure=None)
    if pending.completes_step:
        update |= await complete_step(state, step, record.evidence, deps, pending)
    return update


async def complete_step(
    state: AgentState,
    step: PlanStep,
    evidence: str,
    deps: AgentDeps,
    pending: PendingAction | None = None,
) -> AgentState:
    """Mark a verified step done and move to the next one."""
    local = {"fill", "type", "check", "uncheck", "select_option", "press_key", "upload_file"}
    observation = state["browser_observation"]
    finished = step.model_copy(
        update={
            "status": "done",
            "evidence": evidence,
            "url_after": observation.url if observation else "",
            "page_local": pending is not None and pending.action.type in local,
            "consequential": pending is not None and pending.consequential,
        }
    )
    plan = [finished if s.id == step.id else s for s in state["plan"]]
    await emit_plan(deps, plan)
    following = next((s.description for s in plan if s.status == "pending"), "")
    return AgentState(
        plan=plan,
        current_step=following,
        tried=[],
        retry_count=0,
        pending_action=None,
        completed_steps=[*state["completed_steps"], step.description],
    )
