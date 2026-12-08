"""Runtime tests for `AsyncLoopGuard` and `loop_guard`."""

from __future__ import annotations

import asyncio
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from asyncvet.guard import BlockingCallError, EventLoopLagError, TaskLeakError, loop_guard


async def test_guard_blocks_sync_sleep_on_event_loop() -> None:
    with pytest.raises(BlockingCallError, match=r"time\.sleep"):
        async with loop_guard():
            time.sleep(0.01)


async def test_guard_blocks_sync_open_on_event_loop(tmp_path: Path) -> None:
    target = tmp_path / "data.txt"
    with pytest.raises(BlockingCallError, match="open"):
        async with loop_guard():
            with open(target, "w", encoding="utf-8") as fh:
                fh.write("hello")


async def test_guard_allows_open_when_allow_open_enabled(tmp_path: Path) -> None:
    target = tmp_path / "allowed.txt"
    async with loop_guard(allow_open=True):
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("ok")
    assert target.read_text(encoding="utf-8") == "ok"


async def test_guard_blocks_blocking_socket_connect_but_allows_async_socket() -> None:
    with pytest.raises(BlockingCallError, match=r"socket\.connect"):
        async with loop_guard():
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.connect(("127.0.0.1", 1))
            finally:
                sock.close()

    # Non-blocking asyncio server + open_connection must pass cleanly
    async def _echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        data = await reader.read(5)
        writer.write(data)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async with loop_guard():
        server = await asyncio.start_server(_echo, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"async")
            await writer.drain()
            assert await reader.read(5) == b"async"
            writer.close()
            await writer.wait_closed()
        finally:
            server.close()
            await server.wait_closed()


async def test_guard_blocks_subprocess_run_and_sqlite_on_loop_thread() -> None:
    with pytest.raises(BlockingCallError, match=r"subprocess\.run"):
        async with loop_guard():
            subprocess.run([sys.executable, "-c", "print(1)"], check=True)

    with pytest.raises(BlockingCallError, match=r"sqlite3\.connect"):
        async with loop_guard():
            sqlite3.connect(":memory:")


async def test_guard_allows_to_thread_offloaded_operations(tmp_path: Path) -> None:
    target = tmp_path / "thread.txt"

    def _sync_work() -> str:
        time.sleep(0.005)
        conn = sqlite3.connect(":memory:")
        conn.close()
        target.write_text("threaded", encoding="utf-8")
        return target.read_text(encoding="utf-8")

    async with loop_guard():
        res = await asyncio.to_thread(_sync_work)
    assert res == "threaded"


async def test_guard_detects_and_cleans_up_leaked_tasks() -> None:
    leaked_ref: asyncio.Task[None] | None = None
    with pytest.raises(TaskLeakError, match="leaked-bg"):
        async with loop_guard(check_task_leaks=True):
            leaked_ref = asyncio.create_task(asyncio.sleep(10), name="leaked-bg")
    assert leaked_ref is not None
    assert leaked_ref.cancelled()


async def test_guard_detects_event_loop_lag() -> None:
    with pytest.raises(EventLoopLagError, match="Event loop lag"):
        async with loop_guard(max_lag_ms=15.0):
            deadline = time.perf_counter() + 0.05
            while time.perf_counter() < deadline:  # asyncvet: ignore[AV016]
                pass


async def test_guard_nested_and_record_mode(tmp_path: Path) -> None:
    async with loop_guard(mode="record") as outer:
        time.sleep(0.002)
        async with loop_guard(mode="record") as inner:
            target = tmp_path / "rec.txt"
            with open(target, "w", encoding="utf-8") as fh:
                fh.write("x")
        assert len(inner.violations) == 1
    assert len(outer.violations) == 1
    # Verify stdlib functions are fully restored after exit
    time.sleep(0.001)


async def test_guard_blocks_sync_dns_lookups_on_event_loop() -> None:
    orig_getaddrinfo = socket.getaddrinfo
    orig_gethostbyname = socket.gethostbyname
    orig_gethostbyaddr = socket.gethostbyaddr

    with pytest.raises(BlockingCallError, match=r"socket\.getaddrinfo"):
        async with loop_guard():
            socket.getaddrinfo("127.0.0.1", 80)

    with pytest.raises(BlockingCallError, match=r"socket\.gethostbyname"):
        async with loop_guard():
            socket.gethostbyname("127.0.0.1")

    with pytest.raises(BlockingCallError, match=r"socket\.gethostbyaddr"):
        async with loop_guard():
            socket.gethostbyaddr("127.0.0.1")

    assert socket.getaddrinfo is orig_getaddrinfo
    assert socket.gethostbyname is orig_gethostbyname
    assert socket.gethostbyaddr is orig_gethostbyaddr


async def test_guard_allows_async_and_offloaded_dns_lookups() -> None:
    loop = asyncio.get_running_loop()
    async with loop_guard():
        via_loop = await loop.getaddrinfo("127.0.0.1", 80)
        via_thread = await asyncio.to_thread(socket.getaddrinfo, "127.0.0.1", 80)
        via_name = await asyncio.to_thread(socket.gethostbyname, "127.0.0.1")
    assert via_loop
    assert via_thread
    assert via_name == "127.0.0.1"
