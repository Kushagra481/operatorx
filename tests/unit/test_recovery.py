"""Recovery steps that can themselves fail."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

from operatorx.agent.nodes.recovery import recover_from_failure
from operatorx.agent.state import ErrorRecord, ExecutionStatus
from operatorx.browser import ErrorKind
from playwright.async_api import Error as PlaywrightError

from tests.builders import state, step


async def test_a_browser_that_cannot_start_is_reported_to_the_user() -> None:
    async def reopen() -> None:
        raise PlaywrightError("Executable doesn't exist\nrun playwright install")

    async def ignore(*_: Any, **__: Any) -> None:
        return None

    deps = SimpleNamespace(
        browser=SimpleNamespace(reopen=reopen),
        metrics=SimpleNamespace(count=lambda *_: None),
        budgets=SimpleNamespace(max_step_retries=4),
        vision_enabled=False,
        emit=ignore,
    )
    failure = ErrorRecord(step_id="", kind=ErrorKind.BROWSER_LOST, message="gone")
    before = state(plan=[step()], failure=failure)
    update = await recover_from_failure(before, cast(Any, SimpleNamespace(context=deps)))
    assert update["execution_status"] is ExecutionStatus.AWAITING_USER
    assert update["waiting_for"] is not None
    assert update["waiting_for"].message.endswith("Executable doesn't exist")
