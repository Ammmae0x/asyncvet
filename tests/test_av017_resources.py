"""TDD tests for Pillar 2 (Wave 2): `AV017` unclosed-async-resource rule."""

from __future__ import annotations

from collections.abc import Callable

from asyncvet.models import AnalysisReport


def test_av017_flags_all_five_resource_families_when_unclosed(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import aiohttp
import aiosqlite
import asyncpg
import httpx
import websockets
from websockets.asyncio.client import connect as ws_connect

async def bad_aiohttp_var() -> None:
    session = aiohttp.ClientSession()
    await session.get("https://example.com")

async def bad_httpx_bare() -> None:
    httpx.AsyncClient()

async def bad_aiosqlite() -> None:
    db = await aiosqlite.connect(":memory:")
    await db.execute("SELECT 1")

async def bad_websockets() -> None:
    ws = await websockets.connect("wss://example.com/ws")
    await ws.send("hi")

async def bad_websockets_v13() -> None:
    ws = await ws_connect("wss://example.com/ws")
    await ws.recv()

async def bad_asyncpg_connect_and_pool() -> None:
    conn = await asyncpg.connect("postgres://localhost/db")
    pool = await asyncpg.create_pool("postgres://localhost/db")
    print(conn, pool)
"""
    )
    av017 = [d for d in report.diagnostics if d.rule_id == "AV017"]
    assert len(av017) == 7
    assert [d.location.line for d in av017] == [10, 14, 17, 21, 25, 29, 30]


def test_av017_flags_early_return_and_overwrite_leaks(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import httpx

async def leak_on_early_return(skip: bool) -> None:
    client = httpx.AsyncClient()
    if skip:
        return
    await client.aclose()

async def leak_on_overwrite() -> None:
    client = httpx.AsyncClient()
    client = httpx.AsyncClient()
    await client.aclose()
"""
    )
    av017 = [d for d in report.diagnostics if d.rule_id == "AV017"]
    assert [d.location.line for d in av017] == [5, 11]


def test_av017_zero_false_positives_on_safe_lifecycle_and_escapes(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
from contextlib import AsyncExitStack
import aiohttp
import aiosqlite
import asyncpg
import httpx
import websockets

class Service:
    def __init__(self) -> None:
        self.session: aiohttp.ClientSession | None = None
        self.clients: list[httpx.AsyncClient] = []

    async def safe_context_managers(self) -> None:
        async with aiohttp.ClientSession() as session:
            await session.get("https://example.com")
        client = httpx.AsyncClient()
        async with client:
            await client.get("https://example.com")
        async with aiosqlite.connect(":memory:") as db:
            await db.execute("SELECT 1")
        async with websockets.connect("wss://example.com") as ws:
            await ws.recv()
        async with await asyncpg.create_pool("postgres://localhost/db") as pool:
            print(pool)

    async def safe_finally_even_with_early_return(self, flag: bool) -> int:
        client = httpx.AsyncClient()
        try:
            if flag:
                return 1
            return 2
        finally:
            await client.aclose()

    async def safe_explicit_terminate(self) -> None:
        pool = await asyncpg.create_pool("postgres://localhost/db")
        await pool.terminate()

    async def safe_factory_return_direct(self) -> httpx.AsyncClient:
        return httpx.AsyncClient()

    async def safe_factory_return_var(self) -> aiohttp.ClientSession:
        sess = aiohttp.ClientSession()
        return sess

    async def safe_fixture_yield(self):
        client = httpx.AsyncClient()
        yield client

    async def safe_exit_stack(self) -> None:
        async with AsyncExitStack() as stack:
            c1 = await stack.enter_async_context(httpx.AsyncClient())
            c2 = aiohttp.ClientSession()
            await stack.enter_async_context(c2)
            print(c1)

    async def safe_attribute_and_container_and_handoff(self, registry: dict[str, object]) -> None:
        self.session = aiohttp.ClientSession()
        c = httpx.AsyncClient()
        self.clients.append(c)
        registry["http"] = c
        handoff_c = httpx.AsyncClient()
        register_client(handoff_c)

    async def safe_nested_cleanup_closure(self):
        client = httpx.AsyncClient()
        async def cleanup() -> None:
            await client.aclose()
        return cleanup

async def shadowed_local(connect) -> None:
    res = await connect("x")
    print(res)
"""
    )
    av017 = [d for d in report.diagnostics if d.rule_id == "AV017"]
    assert av017 == [], f"Unexpected AV017 diagnostics: {av017}"


def test_av017_nonlocal_global_and_local_alias_transfers(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import websockets
import httpx

async def factory_outer():
    cm = None
    async def dial():
        nonlocal cm
        opening = websockets.connect("wss://example.com")
        ws = await opening.__aenter__()
        cm = opening
        return ws
    return dial

async def local_alias_closed() -> None:
    c = httpx.AsyncClient()
    alias = c
    await alias.aclose()

async def local_alias_still_leaked() -> None:
    c = httpx.AsyncClient()
    alias = c
    await alias.get("https://example.com")
"""
    )
    av017 = [d for d in report.diagnostics if d.rule_id == "AV017"]
    assert [d.location.line for d in av017] == [21]
