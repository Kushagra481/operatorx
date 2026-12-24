"""Every transition is a pure function of state, so it is tested without a browser or model."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from operatorx.agent.graph import builder as g
from operatorx.agent.instructions import Instruction, Intent
from operatorx.agent.state import Approval, ErrorRecord, ExecutionStatus, PendingAction
from operatorx.browser import actions as a
from operatorx.shared.ids import utcnow

from tests.builders import state, step

S = ExecutionStatus
FAILURE = ErrorRecord(step_id="", kind="not_found", message="gone")
PENDING = PendingAction(action=a.Click(element_id="f0e1"))
APPROVAL = Approval(
    digest="d",
    category="message",
    summary="s",
    site="x",
    reason="r",
    expires_at=utcnow() + timedelta(1),
)


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"plan": [step()]}, "observe_browser"),
        ({"plan": []}, "replan"),
        ({"plan": [step(status="done")]}, "finalize_task"),
        ({"plan": [step()], "new_corrections": ["x"]}, "replan"),
        ({"plan": [step()], "execution_status": S.PAUSED}, "await_user"),
        ({"plan": [step()], "execution_status": S.AWAITING_APPROVAL}, "await_user"),
        ({"plan": [step()], "execution_status": S.CANCELLED}, "finalize_task"),
        (
            {"plan": [step()], "pending_user_instruction": Instruction(intent=Intent.PAUSE)},
            "handle_voice_instruction",
        ),
        (
            {
                "plan": [step()],
                "execution_status": S.PAUSED,
                "pending_user_instruction": Instruction(intent=Intent.RESUME),
            },
            "handle_voice_instruction",
        ),
    ],
)
def test_safe_point(fields: dict[str, Any], expected: str) -> None:
    assert g.route_safe_point(state(**fields)) == expected


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"execution_status": S.CANCELLED}, "finalize_task"),
        ({"execution_status": S.AWAITING_USER}, "request_user_input"),
        ({"new_corrections": ["x"]}, "replan"),
        ({}, "safe_point"),
    ],
)
def test_after_an_instruction(fields: dict[str, Any], expected: str) -> None:
    assert g.route_instruction(state(**fields)) == expected


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"pending_action": PENDING}, "execution"),
        ({"pending_action": PENDING, "pending_approval": APPROVAL}, "request_user_approval"),
        ({"failure": FAILURE}, "recover_from_failure"),
        ({}, "safe_point"),
        ({"execution_status": S.AWAITING_USER, "pending_action": PENDING}, "request_user_input"),
        ({"execution_status": S.FAILED, "pending_action": PENDING}, "finalize_task"),
    ],
)
def test_policy_never_routes_an_unapproved_action_to_execution(
    fields: dict[str, Any], expected: str
) -> None:
    assert g.route_policy(state(**fields)) == expected


def test_browser_node_outcomes() -> None:
    assert g.route_observation(state()) == "select_action"
    assert g.route_observation(state(failure=FAILURE)) == "recover_from_failure"
    assert g.route_selection(state(pending_action=PENDING)) == "evaluate_policy"
    assert g.route_selection(state()) == "safe_point"
    assert g.route_execution(state()) == "safe_point"
    assert g.route_execution(state(failure=FAILURE)) == "recover_from_failure"


def test_recovery_and_planning_outcomes() -> None:
    assert g.route_recovery(state()) == "safe_point"
    assert g.route_recovery(state(failure=FAILURE)) == "replan"
    assert g.route_recovery(state(execution_status=S.AWAITING_USER)) == "request_user_input"
    assert g.route_plan(state()) == "safe_point"
    assert g.route_plan(state(execution_status=S.AWAITING_USER)) == "request_user_input"


def test_graph_contains_the_documented_nodes() -> None:
    nodes = set(g.build_graph().get_graph(xray=True).nodes)
    names = {n.split(":")[-1] for n in nodes}
    assert {
        "interpret_request",
        "retrieve_context",
        "create_plan",
        "observe_browser",
        "select_action",
        "evaluate_policy",
        "request_user_approval",
        "execute_action",
        "detect_state_change",
        "verify_outcome",
        "recover_from_failure",
        "replan",
        "handle_voice_instruction",
        "request_user_input",
        "finalize_task",
        "safe_point",
        "await_user",
    } <= names
