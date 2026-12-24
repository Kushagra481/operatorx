"""The real dashboard, driven like a user would, against a real server and a real browser agent.

Build and start the dashboard first, then set OPERATORX_TEST_WEB_URL=http://localhost:3000. The
tests start the API on port 8000, which is where the dashboard looks for it by default.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import uvicorn
from operatorx.shared.config import Settings
from operatorx_api.main import SHUTDOWN_GRACE_S, create_app
from operatorx_bench.sites import Site
from playwright.async_api import Page, async_playwright, expect

WEB = os.environ.get("OPERATORX_TEST_WEB_URL", "")
pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(not WEB, reason="OPERATORX_TEST_WEB_URL is not set"),
]
MESSAGE = (
    'Go to {base}/contact; fill "sam@example.com" into "Recipient"; fill "Hi" into "Subject"; '
    'click "Send message" and expect "Message sent"'
)

#: A stand-in for the Web Speech API: the test decides what the microphone hears.
FAKE_SPEECH = """
window.spoken = [];
window.SpeechRecognition = class extends EventTarget {
  start() { window.microphone = this; }
  stop() { this.onend?.(); }
  abort() {}
};
window.hear = (text, isFinal) => window.microphone.onresult({
  resultIndex: 0, results: [Object.assign([{ transcript: text }], { isFinal })],
});
speechSynthesis.speak = (speech) => { window.spoken.push(speech.text); window.speaking = speech; };
speechSynthesis.cancel = () => { window.silenced = true; };
"""


@pytest.fixture(scope="module")
async def server(tmp_path_factory: pytest.TempPathFactory) -> AsyncIterator[None]:
    data: Path = tmp_path_factory.mktemp("e2e")
    settings = Settings(
        data_dir=data,
        database_url=f"sqlite+aiosqlite:///{data}/o.db",
        private_hosts=["127.0.0.1"],
        rate_limit_per_minute=1000,
    )
    config = uvicorn.Config(
        create_app(settings),
        port=8000,
        log_config=None,
        timeout_graceful_shutdown=SHUTDOWN_GRACE_S,
    )
    api = uvicorn.Server(config)
    running = asyncio.create_task(api.serve())
    while not api.started:
        assert not running.done(), "port 8000 is in use"
        await asyncio.sleep(0.01)
    yield
    api.should_exit = True
    await running


@pytest.fixture
async def page(server: None) -> AsyncIterator[Page]:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        opened = await browser.new_page(viewport={"width": 1440, "height": 900})
        problems: list[str] = []
        opened.on("pageerror", lambda error: problems.append(str(error)))
        await opened.add_init_script(FAKE_SPEECH)
        await opened.goto(WEB)
        await expect(opened.get_by_text("Connected", exact=True)).to_be_visible()
        yield opened
        await browser.close()
        assert problems == []


async def say(page: Page, text: str) -> None:
    await page.get_by_role("textbox").fill(text)
    await page.keyboard.press("Enter")


async def test_task_is_watched_corrected_and_approved(page: Page, site: Site) -> None:
    await say(page, MESSAGE.format(base=site.base))
    dialog = page.get_by_role("alertdialog")
    await expect(dialog).to_contain_text("sam@example.com")
    await expect(page.get_by_role("img", name="Live view")).to_be_visible()
    await expect(page.get_by_text("3 of 4 verified")).to_be_visible()

    # A stray Enter must not approve: focus rests on the question, not on a button.
    await page.keyboard.press("Enter")
    assert site.effects == []

    await say(page, 'Actually, change "Recipient" to "kim@example.com"')
    await expect(dialog).to_contain_text("kim@example.com")
    await dialog.get_by_role("button", name="Approve once").click()
    await expect(page.get_by_text("Completed", exact=True)).to_be_visible()
    assert [e["to"] for e in site.effects] == ["kim@example.com"]


async def test_reload_restores_the_whole_view(page: Page, site: Site) -> None:
    await say(page, MESSAGE.format(base=site.base))
    await expect(page.get_by_role("alertdialog")).to_be_visible()
    timeline = await page.get_by_label("Timeline, newest first").inner_text()
    await page.reload()
    await expect(page.get_by_role("alertdialog")).to_contain_text("sam@example.com")
    assert await page.get_by_label("Timeline, newest first").inner_text() == timeline
    await page.get_by_role("button", name="Stop task").click()
    await expect(page.get_by_text("Cancelled", exact=True)).to_be_visible()
    assert site.effects == []


async def test_user_takes_over_the_page_while_paused(page: Page, site: Site) -> None:
    await say(page, MESSAGE.format(base=site.base))
    await expect(page.get_by_role("alertdialog")).to_be_visible()
    await page.keyboard.press("p")
    await expect(page.get_by_text("Paused", exact=True).first).to_be_visible()
    live = page.get_by_role("application")
    box = await live.bounding_box()
    assert box
    # "Subject" is 316 px down in the agent's 1280 px wide page.
    scale = box["width"] / 1280
    await live.click(position={"x": 200 * scale, "y": 252 * scale})
    await page.keyboard.type(" there")
    await asyncio.sleep(1)  # Typing travels to the remote page; there is nothing local to await.
    await page.get_by_role("button", name="Resume").click()
    await expect(page.get_by_role("alertdialog")).to_contain_text("Hi there")


async def test_emergency_stop_from_the_keyboard(page: Page, site: Site) -> None:
    await say(page, MESSAGE.format(base=site.base))
    await expect(page.get_by_role("alertdialog")).to_be_visible()
    await page.keyboard.press("Shift+Escape")
    await expect(page.get_by_text("Cancelled", exact=True)).to_be_visible()
    await expect(page.get_by_role("button", name="Emergency stop")).to_be_disabled()
    assert site.effects == []


async def test_voice_with_barge_in(page: Page, site: Site) -> None:
    await page.get_by_role("button", name="Talk to it").click()
    await expect(page.get_by_text("Listening", exact=True)).to_be_visible()
    await page.evaluate("(text) => hear(text, true)", MESSAGE.format(base=site.base))
    await page.wait_for_function("spoken.length > 0")
    await page.evaluate("hear('stop', false)")
    await page.wait_for_function("window.silenced === true")
    await page.evaluate("hear('stop', true)")
    await expect(page.get_by_text("Paused", exact=True).first).to_be_visible()
    await page.evaluate("hear('cancel', true)")
    await expect(page.get_by_text("Cancelled", exact=True)).to_be_visible()
    assert site.effects == []


async def test_secret_is_masked_everywhere(page: Page, site: Site) -> None:
    await page.get_by_role("button", name="Access and memory").click()
    dialog = page.get_by_role("dialog")
    await dialog.get_by_label("Name", exact=True).fill("demo")
    await dialog.get_by_label("Site", exact=True).fill("127.0.0.1")
    await dialog.get_by_label("Secret value").fill("correct-horse-9")
    await dialog.get_by_role("button", name="Add", exact=True).click()
    await expect(dialog.get_by_text("{{secret:demo}}")).to_be_visible()
    await dialog.get_by_role("button", name="Close").click()
    await say(
        page,
        f'Go to {site.base}/login; fill "demo-user" into "Username"; '
        'fill "{{secret:demo}}" into "Password"; click "Sign in"; read the page',
    )
    await expect(page.get_by_text("Completed", exact=True)).to_be_visible()
    assert "correct-horse-9" not in await page.content()


@pytest.mark.parametrize("width", [360, 768, 1440])
async def test_layout_has_no_sideways_scroll(page: Page, width: int) -> None:
    await page.set_viewport_size({"width": width, "height": 800})
    overflow = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    assert await page.evaluate(overflow) <= 0
    for name in ("Emergency stop", "Send", "Talk to it"):
        await expect(page.get_by_role("button", name=name)).to_be_visible()
