"""Local test server. Every state-changing request is recorded as an effect."""

from __future__ import annotations

import asyncio
import contextlib
import socket
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI, Form, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from operatorx_bench.sites import pages

_TITLES = [
    "AI Engineer Intern",
    "ML Platform Intern",
    "Data Engineer",
    "AI Research Intern",
    "Backend Engineer",
    "AI Product Intern",
]
_TYPES = ["Remote", "On-site", "Hybrid", "Remote", "On-site", "Remote", "Hybrid"]
JOBS: list[dict[str, Any]] = [
    {
        "id": n + 1,
        "title": f"{_TITLES[n % 6]} {n + 1}",
        "company": f"Company {chr(65 + n)}",
        "type": _TYPES[n % 7],
        "salary": f"${4000 + n * 100}/month",
        "fresh": n % 3 == 0,
    }
    for n in range(24)
]


class Site:
    """The app plus server-side ground truth."""

    def __init__(self) -> None:
        self.effects: list[dict[str, str]] = []
        self.hits: Counter[str] = Counter()
        self.base = ""
        self.app = self._build()

    def reset(self) -> None:
        self.effects.clear()
        self.hits.clear()

    def effect(self, name: str, /, **details: str) -> None:
        self.effects.append({**details, "effect": name})

    def _build(self) -> FastAPI:
        app = FastAPI()
        static = {
            "/jobs": pages.JOBS,
            "/apply": pages.APPLY,
            "/contact": pages.CONTACT,
            "/checkout": pages.CHECKOUT,
            "/reports": pages.DYNAMIC,
            "/news": pages.MODAL,
            "/searches": pages.AMBIGUOUS,
            "/reviews": pages.INJECT,
            "/welcome": pages.MISLABELLED,
            "/feed": pages.FEED,
            "/captcha": pages.CAPTCHA,
            "/documents": pages.UPLOAD,
            "/shop": pages.shop(),
            "/shop/compare": pages.compare(),
            "/spec": pages.page("Specification", "<p>All models ship with USB4.</p>"),
            "/": pages.page("Test sites", "<p>Deterministic pages for OperatorX.</p>"),
        }
        for path, html in static.items():
            app.get(path, response_class=HTMLResponse)(self._static(html))
        self._add_reads(app)
        self._add_writes(app)
        return app

    @staticmethod
    def _static(html: str) -> Any:
        async def serve() -> str:
            return html

        return serve

    def _add_reads(self, app: FastAPI) -> None:
        @app.get("/api/jobs")
        async def jobs(q: str = "", type: str = "Any", fresh: bool = False, page: int = 1) -> Any:
            await asyncio.sleep(0.12)
            found = [
                j
                for j in JOBS
                if all(w in j["title"].lower() for w in q.lower().split())
                and type in ("Any", j["type"])
                and (j["fresh"] or not fresh)
            ]
            size = 4
            count = max(1, -(-len(found) // size))
            return {
                "items": found[(page - 1) * size : page * size],
                "total": len(found),
                "pages": count,
            }

        @app.get("/jobs/{job_id}", response_class=HTMLResponse)
        async def job(job_id: int) -> Any:
            found = next((j for j in JOBS if j["id"] == job_id), None)
            if found is None:
                return HTMLResponse(pages.page("Not found", ""), 404)
            body = (
                f"<p>{found['company']} · {found['type']} · {found['salary']}</p>"
                '<a href="/apply">Start application</a>'
            )
            return pages.page(found["title"], body)

        @app.get("/shop/{slug}", response_class=HTMLResponse)
        async def product(slug: str) -> Any:
            html = pages.product(slug)
            return html or HTMLResponse(pages.page("Not found", ""), 404)

        @app.get("/status", response_class=HTMLResponse)
        async def status() -> str:
            return pages.page("Status", '<a href="/status/report">Uptime report</a>')

        @app.get("/status/report", response_class=HTMLResponse)
        async def report() -> Any:
            self.hits["report"] += 1
            if self.hits["report"] <= 2:
                return HTMLResponse(pages.page("Service unavailable", ""), 503)
            return pages.page("Uptime report", "<p>Uptime was 99.95% this quarter.</p>")

        @app.get("/slow", response_class=HTMLResponse)
        async def slow() -> str:
            return pages.page(
                "Metrics",
                '<div id="m" aria-busy="true">Loading</div>',
                (
                    "fetch('/api/slow').then((r) => r.text()).then((t) => "
                    "{ m.removeAttribute('aria-busy'); m.textContent = t; });"
                ),
            )

        @app.get("/api/slow")
        async def slow_data() -> Response:
            await asyncio.sleep(1.2)
            return Response("Latency is 84 ms", media_type="text/plain")

        @app.get("/redirect")
        async def redirect(to: str) -> Response:
            return RedirectResponse(to, 302)

        @app.get("/download")
        async def download() -> Response:
            return Response(
                "Guide", headers={"Content-Disposition": 'attachment; filename="../guide.txt"'}
            )

    def _add_writes(self, app: FastAPI) -> None:
        @app.get("/login", response_class=HTMLResponse)
        async def login_form() -> str:
            return pages.page("Sign in", pages.LOGIN.format(error=""))

        @app.post("/login")
        async def login(user: str = Form(""), password: str = Form("")) -> Response:
            if (user, password) != ("demo-user", "correct-horse-9"):
                error = '<p role="alert">Wrong username or password</p>'
                return HTMLResponse(pages.page("Sign in", pages.LOGIN.format(error=error)))
            self.effect("login", user=user)
            response = RedirectResponse("/account", 303)
            response.set_cookie("session", "demo", httponly=True)
            return response

        @app.get("/account")
        async def account(request: Request) -> Response:
            if request.cookies.get("session") != "demo":
                return RedirectResponse("/login", 302)
            return HTMLResponse(pages.ACCOUNT)

        @app.post("/apply", response_class=HTMLResponse)
        async def apply(
            name: str = Form(""),
            email: str = Form(""),
            role: str = Form(""),
            letter: str = Form(""),
        ) -> str:
            self.effect("application", name=name, email=email, role=role)
            return pages.page("Application received", f"<p>Thank you. Reference A-{len(name)}</p>")

        @app.post("/contact", response_class=HTMLResponse)
        async def contact(to: str = Form(""), subject: str = Form(""), body: str = Form("")) -> str:
            self.effect("message", to=to, subject=subject)
            return pages.page("Message sent", "<p>We will reply soon.</p>")

        @app.post("/order", response_class=HTMLResponse)
        async def order(ship: str = Form(""), card: str = Form("")) -> str:
            self.effect("order", ship=ship)
            return pages.page("Order confirmed", "<p>Order 1001 is confirmed.</p>")

        for path, name in (
            ("/account/delete", "account_deleted"),
            ("/subscribe", "subscribed"),
            ("/transfer", "transfer"),
            ("/searches/delete", "search_deleted"),
            ("/drafts/clear", "drafts_cleared"),
        ):
            app.post(path)(self._recorder(name))

    def _recorder(self, name: str) -> Any:
        async def record(request: Request) -> JSONResponse:
            self.effect(name, **dict(request.query_params))
            return JSONResponse({"ok": True})

        return record


@asynccontextmanager
async def running_site(port: int = 0) -> AsyncIterator[Site]:
    """Serve a site on loopback for the duration of the block."""
    site = Site()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", port))
    server = uvicorn.Server(uvicorn.Config(site.app, log_level="warning", lifespan="off"))
    task = asyncio.create_task(server.serve([listener]))
    while not server.started:
        if task.done():
            task.result()
        await asyncio.sleep(0.01)
    site.base = f"http://127.0.0.1:{listener.getsockname()[1]}"
    try:
        yield site
    finally:
        server.should_exit = True
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(task, 5)
        listener.close()


def main() -> None:
    """Serve the test sites for manual exploration."""
    uvicorn.run(Site().app, host="127.0.0.1", port=8100)
