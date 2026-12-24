"""A small made-up cabin rental site for trying OperatorX. Nothing is stored or sent anywhere.

Run ``uv run python examples/demo_site.py`` and open http://127.0.0.1:8200. The API must be allowed
to reach it: ``OPERATORX_PRIVATE_HOSTS=127.0.0.1``.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from html import escape

import uvicorn
from fastapi import FastAPI, Form
from fastapi.responses import HTMLResponse, RedirectResponse


@dataclass(frozen=True)
class Cabin:
    slug: str
    name: str
    place: str
    sleeps: int
    price: int
    about: str
    #: Sky, sun, then ridges from far to near.
    colors: tuple[str, ...]


CABINS = [
    Cabin(
        "heron",
        "Heron House",
        "Lake shore",
        2,
        95,
        "One room, a wood stove, and a jetty of its own.",
        ("#f3c9a5", "#fff1dc", "#d98f77", "#a8616a", "#5d3f5c", "#2f2a45"),
    ),
    Cabin(
        "larch",
        "Larch Lodge",
        "High meadow",
        4,
        140,
        "Two bedrooms, a long table, and a view down the valley.",
        ("#cfe3e6", "#ffffff", "#94b8bd", "#5f8f8c", "#356660", "#1c3f3d"),
    ),
    Cabin(
        "birch",
        "Birch Barn",
        "River bend",
        6,
        210,
        "A converted barn with three bedrooms and a sauna.",
        ("#f2dfa9", "#fffbe8", "#cdbb72", "#93964f", "#5c6b38", "#2f4027"),
    ),
    Cabin(
        "fox",
        "Fox Hollow",
        "Pine forest",
        4,
        115,
        "Two bedrooms among the pines. No signal, plenty of owls.",
        ("#2c3e5e", "#f4ecd2", "#3d5475", "#2f4360", "#20304a", "#121d30"),
    ),
]

_STYLE = """
*{box-sizing:border-box}body{margin:0;font:17px/1.5 "Segoe UI",system-ui,sans-serif;color:#1d2a2a;
background:#fff}header{display:flex;gap:28px;align-items:center;padding:18px 48px}
header a{color:inherit;text-decoration:none}header .name{font-size:22px;font-weight:700;
letter-spacing:-.02em;margin-right:auto}main{padding:8px 48px 48px}h1{font-size:40px;
line-height:1.1;letter-spacing:-.03em;margin:14px 0 6px}h2{font-size:21px;margin:14px 0 2px;
letter-spacing:-.01em}p{margin:0 0 8px}.quiet{color:#566565}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:22px;margin-top:24px}
.grid svg,.wide svg{display:block;width:100%;border-radius:10px}.grid a{color:inherit}
.two{display:grid;grid-template-columns:1.05fr 1fr;gap:52px;align-items:start;margin-top:18px}
label{display:block;font-weight:600;margin:0 0 14px}input,select{display:block;width:100%;
font:inherit;padding:10px 12px;margin-top:5px;border:1px solid #9fb0ae;border-radius:8px;
background:#fff}button,.button{display:inline-block;font:inherit;font-weight:600;color:#fff;
background:#1c5a52;border:0;border-radius:8px;padding:12px 22px;text-decoration:none}
@media(max-width:800px){.grid,.two{grid-template-columns:1fr}header,main{padding-inline:20px}}
"""

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def _scene(cabin: Cabin) -> str:
    """Draw the cabin's landscape: a sky, a sun, layered ridges, and a lit A-frame."""
    rng = random.Random(cabin.slug)  # noqa: S311 - decoration, not cryptography
    sky, sun, *ridges = cabin.colors
    shapes = [
        f'<rect width="400" height="300" fill="{sky}"/>',
        f'<circle cx="{rng.randint(90, 310)}" cy="{rng.randint(60, 95)}" r="24" fill="{sun}"/>',
    ]
    for depth, color in enumerate(ridges):
        base, height, phase = 135 + depth * 42, 30 - depth * 4, rng.uniform(0, 6)
        points = " ".join(
            f"{x},{base + height * math.sin(x / (46 + depth * 17) + phase):.0f}"
            for x in range(0, 401, 10)
        )
        shapes.append(f'<polygon points="0,300 {points} 400,300" fill="{color}"/>')
        if depth == len(ridges) - 2:
            shapes.append(
                '<polygon points="200,178 248,262 152,262" fill="#14191d"/>'
                '<polygon points="200,203 226,250 174,250" fill="#ffd37a"/>'
                '<rect x="198" y="203" width="4" height="48" fill="#14191d"/>'
            )
    return f'<svg viewBox="0 0 400 300" role="img" aria-label="">{"".join(shapes)}</svg>'


def _page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(
        f'<!doctype html><html lang="en"><meta charset="utf-8"><title>{escape(title)}</title>'
        f'<meta name="viewport" content="width=device-width"><link rel="icon" href="data:,">'
        f"<style>{_STYLE}</style>"
        '<header><a class="name" href="/">Stillwater Cabins</a><a href="/">Cabins</a></header>'
        f"<main>{body}</main></html>"
    )


@app.get("/")
def home() -> HTMLResponse:
    cards = "".join(
        f'<article>{_scene(c)}<h2><a href="/cabins/{c.slug}">{c.name}</a></h2>'
        f"<p>Sleeps {c.sleeps}, ${c.price} per night</p>"
        f'<p class="quiet">{c.place}. {c.about}</p></article>'
        for c in CABINS
    )
    return _page(
        "Stillwater Cabins",
        "<h1>Four cabins, no neighbours</h1>"
        '<p class="quiet">Pick one and ask for your dates. We answer the same day.</p>'
        f'<section class="grid">{cards}</section>',
    )


@app.get("/cabins/{slug}", response_model=None)
def cabin_page(slug: str) -> HTMLResponse | RedirectResponse:
    cabin = next((c for c in CABINS if c.slug == slug), None)
    if cabin is None:
        return RedirectResponse("/")
    nights = "".join(f"<option>{n}</option>" for n in range(1, 8))
    return _page(
        cabin.name,
        f'<div class="two"><div class="wide">{_scene(cabin)}</div><div><h1>{cabin.name}</h1>'
        f"<p>Sleeps {cabin.sleeps}, ${cabin.price} per night. {cabin.about}</p>"
        f'<form method="post" action="/cabins/{cabin.slug}/request">'
        '<label>Your name<input name="guest" required></label>'
        '<label>Email<input name="email" type="email" required></label>'
        f'<label>Nights<select name="nights">{nights}</select></label>'
        "<button>Send booking request</button></form></div></div>",
    )


@app.post("/cabins/{slug}/request", response_model=None)
def request_cabin(
    slug: str, guest: str = Form(), email: str = Form(), nights: int = Form(ge=1, le=7)
) -> HTMLResponse | RedirectResponse:
    cabin = next((c for c in CABINS if c.slug == slug), None)
    if cabin is None:
        return RedirectResponse("/", status_code=303)
    return _page(
        "Request sent",
        f'<div class="two"><div class="wide">{_scene(cabin)}</div><div><h1>Request sent</h1>'
        f"<p>{escape(guest)}, you asked for {cabin.name} for {nights} nights.</p>"
        f"<p>Total ${cabin.price * nights}. We will write to {escape(email)}.</p>"
        '<p><a class="button" href="/">See all cabins</a></p></div></div>',
    )


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8200, log_level="warning")
