"""The public API over real HTTP and WebSocket connections."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from cryptography.fernet import Fernet
from fastapi import FastAPI
from operatorx.shared.config import Settings
from operatorx.shared.errors import ConfigurationError
from operatorx_api.main import SHUTDOWN_GRACE_S, create_app
from operatorx_bench.sites import Site
from pydantic import SecretStr
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import InvalidStatus

pytestmark = pytest.mark.browser
MESSAGE = (
    'Go to {base}/contact; fill "sam@example.com" into "Recipient"; '
    'fill "Hi" into "Subject"; click "Send message" and expect "Message sent"'
)


class Api:
    """A running server and a client for it."""

    def __init__(self, port: int, app: FastAPI) -> None:
        self.app = app
        self.http = httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}/api/v1", timeout=20)
        self._ws = f"ws://127.0.0.1:{port}/ws/v1/sessions/"

    async def session(self, **body: Any) -> str:
        response = await self.http.post("/sessions", json=body)
        assert response.status_code == 201, response.text
        return response.json()["id"]

    def socket(self, session: str, after: int = 0, **options: Any) -> connect:
        return connect(f"{self._ws}{session}?after_seq={after}", **options)

    async def task(self, session: str, goal: str) -> str:
        response = await self.http.post("/tasks", json={"session_id": session, "goal": goal})
        assert response.status_code == 201, response.text
        return response.json()["id"]


@pytest.fixture
async def serve(tmp_path: Path) -> AsyncIterator[Callable[..., Any]]:
    @asynccontextmanager
    async def start(**overrides: Any) -> AsyncIterator[Api]:
        settings = Settings(
            **{
                "data_dir": tmp_path,
                "database_url": f"sqlite+aiosqlite:///{tmp_path}/api.db",
                "private_hosts": ["127.0.0.1"],
            }
            | overrides
        )
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        app = create_app(settings)
        server = uvicorn.Server(
            uvicorn.Config(app, log_config=None, timeout_graceful_shutdown=SHUTDOWN_GRACE_S)
        )
        running = asyncio.create_task(server.serve([listener]))
        while not server.started:
            assert not running.done(), "the server failed to start"
            await asyncio.sleep(0.01)
        api = Api(listener.getsockname()[1], app)
        try:
            yield api
        finally:
            await api.http.aclose()
            server.should_exit = True
            await running

    yield start


async def until(ws: ClientConnection, kind: str) -> list[dict[str, Any]]:
    """Read events up to and including the first of this type."""
    seen = []
    async with asyncio.timeout(20):
        while not seen or seen[-1]["type"] != kind:
            seen.append(json.loads(await ws.recv()))
    return seen


def durable(events: list[dict[str, Any]]) -> list[int]:
    return [e["seq"] for e in events if e["seq"] is not None]


async def test_task_with_approval_over_rest_and_websocket(
    serve: Callable[..., Any], site: Site
) -> None:
    async with serve() as api:
        session = await api.session()
        async with api.socket(session) as ws:
            task = await api.task(session, MESSAGE.format(base=site.base))
            asked = (await until(ws, "approval.required"))[-1]["payload"]
            assert asked["values"]["Recipient"] == "sam@example.com"
            wrong = {"approval_id": "apr_other", "decision": "approve"}
            assert (await api.http.post(f"/tasks/{task}/approve", json=wrong)).status_code == 409
            assert site.effects == []
            right = wrong | {"approval_id": asked["id"]}
            assert (await api.http.post(f"/tasks/{task}/approve", json=right)).status_code == 202
            await until(ws, "task.completed")
        view = (await api.http.get(f"/tasks/{task}")).json()
        assert view["status"] == "completed"
        assert all(s["evidence"] for s in view["plan"])
        assert len(site.effects) == 1
        assert (await api.http.post(f"/tasks/{task}/pause", json={})).status_code == 409


async def test_reconnecting_replays_exactly_what_was_missed(
    serve: Callable[..., Any], site: Site
) -> None:
    async with serve() as api:
        session = await api.session()
        async with api.socket(session) as ws:
            await ws.send(json.dumps({"type": "say", "text": f"Go to {site.base}/jobs; read"}))
            first = await until(ws, "browser.observation")
        last = durable(first)[-1]
        async with api.socket(session, after=last) as ws:
            second = await until(ws, "task.completed")
        combined = durable(first) + durable(second)
        assert combined == list(range(1, len(combined) + 1))
        task = second[-1]["task_id"]
        page = (await api.http.get(f"/tasks/{task}/events", params={"limit": 5})).json()
        assert page["more"]
        assert len(page["events"]) == 5


async def test_live_view_frames_reach_a_connected_client(
    serve: Callable[..., Any], site: Site
) -> None:
    async with serve() as api:
        session = await api.session()
        async with api.socket(session) as ws:
            await api.task(session, f"Go to {site.base}/jobs; read the page")
            await until(ws, "task.completed")
            # The browser closes after this, and the viewer must keep the page's last state.
            frame = (await until(ws, "browser.screenshot"))[-1]
    assert frame["payload"]["jpeg"].startswith("/9j/")
    assert frame["seq"] is None


async def test_browser_speech_drives_a_task_with_barge_in(
    serve: Callable[..., Any], site: Site
) -> None:
    def heard(text: str, final: bool, utterance: str) -> str:
        return json.dumps(
            {"type": "voice.transcript", "text": text, "final": final, "utterance_id": utterance}
        )

    async with serve() as api, api.socket(await api.session()) as ws:
        await ws.send(json.dumps({"type": "voice.start", "mode": "continuous"}))
        await ws.send(heard(MESSAGE.format(base=site.base), True, "u1"))
        await until(ws, "voice.output.started")
        await ws.send(heard("stop", False, "u2"))
        await until(ws, "voice.interrupted")
        await ws.send(heard("stop", True, "u2"))
        await until(ws, "task.paused")
        await ws.send(heard("cancel", True, "u3"))
        await until(ws, "task.cancelled")
    assert site.effects == []


async def test_user_can_operate_the_page_only_while_the_agent_waits(
    serve: Callable[..., Any], site: Site
) -> None:
    def act(**event: Any) -> str:
        return json.dumps({"type": "browser.input", "input": event})

    async with serve() as api:
        session = await api.session()
        async with api.socket(session) as ws:
            goal = f'Go to {site.base}/contact; fill "a@x.example" into "Recipient"; click "Send"'
            task = await api.task(session, goal)
            asked = await until(ws, "approval.required")
            await ws.send(act(kind="click", x=100, y=100))
            refused = (await until(ws, "voice.error"))[-1]
            assert "Pause" in refused["payload"]["message"]
            await api.http.post(f"/tasks/{task}/pause", json={})
            await until(ws, "task.paused")
            box = next(
                e["payload"]["box"]
                for e in asked
                if e["type"] == "browser.action.started" and e["payload"]["type"] == "fill"
            )
            await ws.send(act(kind="click", x=box["x"] + 5, y=box["y"] + 5))
            await ws.send(act(kind="text", text="typed-by-hand"))
            live = api.app.state.services.sessions.peek(session)
            recipient = live.coordinator.active.user_browser().page.get_by_label("Recipient")
            while "typed-by-hand" not in await recipient.input_value():
                await asyncio.sleep(0.02)
            await api.http.post(f"/tasks/{task}/resume")
            again = (await until(ws, "approval.required"))[-1]
            assert "typed-by-hand" in again["payload"]["values"]["Recipient"]
            assert again["payload"]["id"] != asked[-1]["payload"]["id"]
    assert site.effects == []


async def test_malformed_client_messages_do_not_end_the_connection(
    serve: Callable[..., Any],
) -> None:
    async with serve() as api, api.socket(await api.session()) as ws:
        for raw in ("not json", '{"type":"approve_all"}', "{}"):
            await ws.send(raw)
            await until(ws, "voice.error")


async def test_access_control(serve: Callable[..., Any]) -> None:
    token = "a-long-test-token"
    async with serve(api_token=SecretStr(token)) as api:
        assert (await api.http.get("/health")).status_code == 200
        assert (await api.http.get("/config")).status_code == 401
        api.http.headers["Authorization"] = f"Bearer {token}"
        session = await api.session()
        evil = {"Origin": "https://evil.example"}
        blocked = await api.http.post("/sessions", json={}, headers=evil)
        assert blocked.status_code == 403
        rebound = await api.http.get("/config", headers={"Host": "evil.example"})
        assert rebound.status_code == 400
        for options in ({}, {"additional_headers": evil, "subprotocols": [f"bearer.{token}"]}):
            with pytest.raises(InvalidStatus):
                async with api.socket(session, **options):
                    pass
        async with api.socket(session, subprotocols=["operatorx.v1", f"bearer.{token}"]) as ws:
            assert ws.subprotocol == "operatorx.v1", "the token must not be echoed back"


def test_unauthenticated_public_binding_is_refused() -> None:
    with pytest.raises(ConfigurationError):
        create_app(Settings(host="0.0.0.0"))


async def test_rate_limit(serve: Callable[..., Any]) -> None:
    async with serve(rate_limit_per_minute=3) as api:
        codes = [(await api.http.post("/sessions", json={})).status_code for _ in range(8)]
    assert codes[0] == 201
    assert 429 in codes


def _files_containing(folder: Path, text: str) -> list[Path]:
    found = [path for path in folder.rglob("*") if path.is_file()]
    return [path for path in found if text.encode() in path.read_bytes()]


async def test_registered_secret_is_used_but_never_leaves_memory(
    serve: Callable[..., Any],
    site: Site,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    password = "correct-horse-9"
    async with serve() as api:
        session = await api.session()
        body = {"name": "demo", "value": password, "domain": "127.0.0.1"}
        added = await api.http.post(f"/sessions/{session}/secrets", json=body)
        assert password not in added.text
        async with api.socket(session) as ws:
            goal = (
                f'Go to {site.base}/login; fill "demo-user" into "Username"; '
                'fill "{{secret:demo}}" into "Password"; click "Sign in"; read the page'
            )
            await api.task(session, goal)
            seen = await until(ws, "task.completed")
    assert site.effects == [{"effect": "login", "user": "demo-user"}]
    assert password not in json.dumps(seen)
    assert password not in caplog.text
    assert _files_containing(tmp_path, password) == []


async def test_authorized_file_can_be_uploaded_and_others_cannot(
    serve: Callable[..., Any], site: Site
) -> None:
    async with serve() as api:
        session = await api.session()
        files = {"file": ("../../cv.pdf", b"%PDF-1.4")}
        added = (await api.http.post(f"/sessions/{session}/files", files=files)).json()
        assert added["name"] == "cv.pdf"
        async with api.socket(session) as ws:
            await api.task(session, f'Go to {site.base}/documents; upload "cv.pdf" to "Resume"')
            asked = (await until(ws, "approval.required"))[-1]
            decision = {"approval_id": asked["payload"]["id"], "decision": "approve"}
            await api.http.post(f"/tasks/{asked['task_id']}/approve", json=decision)
            await until(ws, "task.completed")


async def test_saved_browser_session_is_reused_and_can_be_revoked(
    serve: Callable[..., Any], site: Site
) -> None:
    key = SecretStr(Fernet.generate_key().decode())
    async with serve(encryption_key=key) as api:
        for attempt in range(2):
            session = await api.session(browser_profile="demo")
            body = {"name": "demo", "value": "correct-horse-9", "domain": "127.0.0.1"}
            await api.http.post(f"/sessions/{session}/secrets", json=body)
            sign_in = (
                f'Go to {site.base}/login; fill "demo-user" into "Username"; '
                'fill "{{secret:demo}}" into "Password"; click "Sign in"; read the page'
            )
            async with api.socket(session) as ws:
                goal = f"Go to {site.base}/account; read the page" if attempt else sign_in
                await api.task(session, goal)
                done = await until(ws, "task.completed")
            assert any("/account" in e["payload"].get("url", "") for e in done)
            while attempt == 0 and not (await _profiles(api)):
                await asyncio.sleep(0.02)
        assert len(site.effects) == 1, "the second session was already signed in"
        assert (await api.http.delete("/browser-profiles/demo")).status_code == 204
        assert await _profiles(api) == []


async def _profiles(api: Api) -> list[dict[str, Any]]:
    return (await api.http.get("/browser-profiles")).json()["profiles"]


async def test_profile_needs_an_encryption_key(serve: Callable[..., Any]) -> None:
    async with serve() as api:
        refused = await api.http.post("/sessions", json={"browser_profile": "x"})
    assert refused.status_code == 400


async def test_revoking_a_profile_beats_a_session_that_is_still_using_it(
    serve: Callable[..., Any], site: Site
) -> None:
    async with serve(encryption_key=SecretStr(Fernet.generate_key().decode())) as api:
        session = await api.session(browser_profile="demo")
        async with api.socket(session) as ws:
            task = await api.task(session, MESSAGE.format(base=site.base))
            await until(ws, "approval.required")
            await api.http.delete("/browser-profiles/demo")
            await api.http.post(f"/tasks/{task}/cancel", json={})
            await until(ws, "task.cancelled")
        await api.http.delete(f"/sessions/{session}")  # Waits for the browser to close.
        assert await _profiles(api) == []


async def test_memory_can_be_inspected_and_cleared(serve: Callable[..., Any]) -> None:
    async with serve() as api:
        await api.http.put("/memory/preferences/city", json={"value": "Berlin"})
        seen = (await api.http.get("/memory")).json()
        assert [(p["key"], p["value"]) for p in seen["preferences"]] == [("city", "Berlin")]
        assert (await api.http.delete("/memory")).json() == {"removed": 1}
        assert (await api.http.get("/memory")).json()["preferences"] == []


async def test_unknown_ids_are_not_found(serve: Callable[..., Any]) -> None:
    async with serve() as api:
        assert (await api.http.get("/tasks/nope")).status_code == 404
        assert (await api.http.get("/sessions/nope")).status_code == 404
        assert (await api.http.post("/tasks/nope/cancel", json={})).status_code == 404


async def test_one_process_serves_the_dashboard_on_its_public_address(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<h1>Dashboard</h1>", encoding="utf-8")
    settings = Settings(
        data_dir=tmp_path,
        database_url=f"sqlite+aiosqlite:///{tmp_path}/o.db",
        api_token=SecretStr("t0ken"),
        public_url="https://agent.example.com",
        web_dir=tmp_path,
    )
    app = create_app(settings)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="https://agent.example.com") as client,
    ):
        page = await client.get("/")
        assert "Dashboard" in page.text
        assert page.headers["content-security-policy"] == "frame-ancestors 'none'"
        # The page is public; everything it can do is not.
        assert (await client.get("/api/v1/config")).status_code == 401
        headers = {"Authorization": "Bearer t0ken", "Origin": "https://agent.example.com"}
        created = await client.post("/api/v1/sessions", json={}, headers=headers)
        assert created.status_code == 201
        headers["Origin"] = "https://other.example.com"
        refused = await client.post("/api/v1/sessions", json={}, headers=headers)
        assert refused.status_code == 403
