"""Kill the server process mid-task and check that a new one finishes the job."""

from __future__ import annotations

import asyncio
import os
import socket
import sys
from asyncio.subprocess import DEVNULL, Process
from pathlib import Path

import httpx
import pytest
from operatorx_bench.sites import Site

pytestmark = pytest.mark.browser


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


async def _start(port: int, data: Path) -> Process:
    env = os.environ | {
        "OPERATORX_PORT": str(port),
        "OPERATORX_DATA_DIR": str(data),
        "OPERATORX_DATABASE_URL": f"sqlite+aiosqlite:///{data.as_posix()}/o.db",
        "OPERATORX_PRIVATE_HOSTS": "127.0.0.1",
    }
    command = "from operatorx_api.main import run; run()"
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", command, env=env, stdout=DEVNULL, stderr=DEVNULL
    )
    async with httpx.AsyncClient() as http, asyncio.timeout(60):
        while True:
            assert process.returncode is None, "the server exited"
            try:
                await http.get(f"http://127.0.0.1:{port}/api/v1/health")
                return process
            except httpx.TransportError:
                await asyncio.sleep(0.1)


async def test_killed_server_resumes_its_task(site: Site, tmp_path: Path) -> None:
    port = _free_port()
    server = await _start(port, tmp_path)
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}/api/v1", timeout=30) as http:

        async def approval(task: str, seen: str = "") -> str:
            async with asyncio.timeout(30):
                while True:
                    pending = (await http.get(f"/tasks/{task}")).json()["pending_approval"]
                    if pending and pending["id"] != seen and not pending["granted"]:
                        return pending["id"]
                    await asyncio.sleep(0.05)

        async def approve(task: str, approval_id: str) -> None:
            body = {"approval_id": approval_id, "decision": "approve"}
            response = await http.post(f"/tasks/{task}/approve", json=body)
            assert response.status_code == 202, response.text

        try:
            session = (await http.post("/sessions", json={})).json()["id"]
            goal = (
                f'Go to {site.base}/contact; fill "sam@example.com" into "Recipient"; '
                'click "Send message" and expect "Message sent"'
            )
            body = {"session_id": session, "goal": goal}
            task = (await http.post("/tasks", json=body)).json()["id"]
            first = await approval(task)

            server.kill()
            await server.wait()
            server = await _start(port, tmp_path)

            assert await approval(task) == first, "the pending request itself is durable"
            await approve(task, first)
            await approve(task, await approval(task, seen=first))
            async with asyncio.timeout(30):
                while (await http.get(f"/tasks/{task}")).json()["status"] != "completed":
                    await asyncio.sleep(0.05)
        finally:
            server.kill()
            await server.wait()
    assert [e["to"] for e in site.effects] == ["sam@example.com"]
