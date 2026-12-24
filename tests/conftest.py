"""Shared fixtures. Nothing here touches the internet or a paid API."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable

import pytest
from operatorx.browser import BrowserPool, NetworkPolicy
from operatorx_bench.harness import Harness
from operatorx_bench.sites import Site, running_site


@pytest.fixture(scope="session")
async def pool() -> AsyncIterator[BrowserPool]:
    browsers = BrowserPool()
    yield browsers
    await browsers.close()


@pytest.fixture(scope="session")
async def shared_site() -> AsyncIterator[Site]:
    async with running_site() as running:
        yield running


@pytest.fixture
def site(shared_site: Site) -> Site:
    shared_site.reset()
    return shared_site


@pytest.fixture
async def harness(pool: BrowserPool) -> AsyncIterator[Callable[..., Harness]]:
    """Build agents wired to the local test site; all are closed afterwards."""
    opened: list[Harness] = []

    def build(**options: object) -> Harness:
        made = Harness(pool, NetworkPolicy(private_hosts=["127.0.0.1"]), **options)  # type: ignore[arg-type]
        opened.append(made)
        return made

    yield build
    for made in opened:
        await made.close()
