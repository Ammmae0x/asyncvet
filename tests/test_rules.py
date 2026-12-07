"""Positive and negative tests for static rules AV001 through AV012."""

from __future__ import annotations

from collections.abc import Callable

from asyncvet.models import AnalysisReport


def _rule_ids(report: AnalysisReport) -> list[str]:
    return [d.rule_id for d in report.diagnostics]


def test_av001_direct_blocking_calls_detected(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import time
import requests
import redis

async def handler(url: str) -> None:
    time.sleep(0.5)
    requests.get(url, timeout=5)
    redis.from_url("redis://localhost:6379")
"""
    )
    assert _rule_ids(report) == ["AV001", "AV001", "AV001"]


def test_av001_async_clients_and_offloading_are_clean(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
import time
import httpx
import redis.asyncio as aioredis
from pathlib import Path

async def handler(url: str, path: Path) -> str:
    await asyncio.sleep(0.1)
    await asyncio.to_thread(time.sleep, 0.1)
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, time.sleep, 0.1)
    async with httpx.AsyncClient() as client:
        await client.get(url)
    _r = aioredis.from_url("redis://localhost:6379")
    return await asyncio.to_thread(path.read_text, encoding="utf-8")
"""
    )
    assert report.diagnostics == ()


def test_av001_httpx_sync_client_vs_async_client(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import httpx

async def bad() -> None:
    client = httpx.Client()
    client.get("https://example.com")

async def good() -> None:
    async with httpx.AsyncClient() as client:
        await client.get("https://example.com")
"""
    )
    assert _rule_ids(report) == ["AV001"]
    assert report.diagnostics[0].symbol == "httpx.Client.get"


def test_av001_offloaded_lambda_is_clean(analyze_source: Callable[..., AnalysisReport]) -> None:
    report = analyze_source(
        """
import asyncio
import requests

async def fetch(url: str) -> int:
    resp = await asyncio.to_thread(lambda: requests.get(url, timeout=3))
    return resp.status_code
"""
    )
    assert report.diagnostics == ()


def test_av001_av002_pil_yaml_zipfile_and_tarfile_blocking_signatures(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
import tarfile
import zipfile
import yaml
from PIL import Image

def parse_payload(raw: str) -> object:
    return yaml.safe_load(raw)

def extract_tar(path: str) -> None:
    with tarfile.open(path) as tf:
        tf.extractall("/tmp/out")

async def bad_upload(archive_path: str, img_path: str, raw: str) -> object:
    with zipfile.ZipFile(archive_path) as zf:
        zf.extractall("/tmp/out")
    _img = Image.open(img_path)
    _unsafe = yaml.load(raw, Loader=yaml.SafeLoader)
    extract_tar(archive_path)
    return parse_payload(raw)

async def good_upload(archive_path: str, img_path: str, raw: str) -> object:
    await asyncio.to_thread(extract_tar, archive_path)
    await asyncio.to_thread(zipfile.ZipFile, archive_path)
    await asyncio.to_thread(Image.open, img_path)
    return await asyncio.to_thread(yaml.safe_load, raw)
"""
    )
    assert [(d.rule_id, d.symbol) for d in report.diagnostics] == [
        ("AV001", "zipfile.ZipFile"),
        ("AV001", "PIL.Image.open"),
        ("AV001", "yaml.load"),
        ("AV002", "tarfile.open"),
        ("AV002", "yaml.safe_load"),
    ]
    assert all(d.suggestion and "asyncio.to_thread" in d.suggestion for d in report.diagnostics)


def test_av003_sync_lock_in_async_and_asyncio_lock_clean(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
import threading

class BadCache:
    def __init__(self) -> None:
        self._lock = threading.Lock()

    async def write(self) -> None:
        with self._lock:
            await asyncio.sleep(0)

class GoodCache:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()

    async def write(self) -> None:
        async with self._lock:
            await asyncio.sleep(0)
"""
    )
    assert _rule_ids(report) == ["AV003"]
    assert report.diagnostics[0].symbol == "self._lock"


def test_av003_module_level_rlock_acquire(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import threading

GLOBAL_LOCK = threading.RLock()

async def critical() -> None:
    GLOBAL_LOCK.acquire()
    GLOBAL_LOCK.release()
"""
    )
    assert _rule_ids(report) == ["AV003"]


def test_av004_direct_and_transitive_nested_loop_run(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

async def inner() -> int:
    return 1

def sync_bridge() -> int:
    return asyncio.run(inner())

async def caller() -> int:
    asyncio.run(inner())
    return sync_bridge()
"""
    )
    assert _rule_ids(report) == ["AV004", "AV004"]


def test_av005_dangling_tasks_and_safe_retention(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

async def work() -> None:
    await asyncio.sleep(0)

async def bad_cases() -> None:
    asyncio.create_task(work())
    t1 = asyncio.create_task(work())
    t1.add_done_callback(lambda _t: None)
    for _ in range(3):
        loop_task = asyncio.create_task(work())
    _ = loop_task

async def good_cases() -> None:
    bg: set[asyncio.Task[None]] = set()
    t = asyncio.create_task(work())
    bg.add(t)
    t.add_done_callback(bg.discard)

    awaited = asyncio.create_task(work())
    await awaited

    async with asyncio.TaskGroup() as tg:
        tg.create_task(work())
"""
    )
    assert _rule_ids(report) == ["AV005", "AV005", "AV005"]


def test_av001_resolves_client_bound_by_assignment_expression(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import httpx

async def bad(url: str) -> None:
    if (client := httpx.Client()):
        client.get(url)

async def good(url: str) -> None:
    client = httpx.AsyncClient()
    _factory = lambda: (client := httpx.Client())
    await client.get(url)
"""
    )
    assert _rule_ids(report) == ["AV001"]
    assert report.diagnostics[0].symbol == "httpx.Client.get"


def test_av006_unbounded_gather_vs_semaphore_and_fixed(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

async def fetch(i: int) -> int:
    return i

async def bad_fanout(items: list[int]) -> list[int]:
    return await asyncio.gather(*(fetch(i) for i in items))

async def good_bounded(items: list[int]) -> list[int]:
    sem = asyncio.Semaphore(5)
    async def run_one(i: int) -> int:
        async with sem:
            return await fetch(i)
    return await asyncio.gather(*(run_one(i) for i in items))

async def good_fixed() -> tuple[int, int]:
    return await asyncio.gather(fetch(1), fetch(2))
"""
    )
    assert _rule_ids(report) == ["AV006"]


def test_av007_cancelled_error_swallowed_vs_reraised(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

async def step() -> None:
    await asyncio.sleep(0)

async def bad_swallow() -> None:
    try:
        await step()
    except asyncio.CancelledError:
        return None

async def bad_base_exception() -> None:
    try:
        await step()
    except BaseException:
        pass

async def good_reraise() -> None:
    try:
        await step()
    except asyncio.CancelledError:
        print("cleaning up")
        raise
"""
    )
    assert _rule_ids(report) == ["AV007", "AV007"]


def test_av008_recursive_async_retry_vs_iterative(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

class Uploader:
    async def send(self, attempt: int = 0) -> None:
        try:
            await asyncio.sleep(0)
        except TimeoutError:
            return await self.send(attempt + 1)

    async def send_iterative(self) -> None:
        for _ in range(3):
            try:
                await asyncio.sleep(0)
                return
            except TimeoutError:
                await asyncio.sleep(0.01)
"""
    )
    assert _rule_ids(report) == ["AV008"]


def test_av009_return_in_async_finally(analyze_source: Callable[..., AnalysisReport]) -> None:
    report = analyze_source(
        """
import asyncio

async def bad() -> bool:
    try:
        await asyncio.sleep(0)
    finally:
        return False

async def good() -> bool:
    try:
        await asyncio.sleep(0)
        return True
    finally:
        await asyncio.sleep(0)
"""
    )
    assert _rule_ids(report) == ["AV009"]


def test_av010_yield_in_async_gen_cancel_or_finally(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

async def bad_stream():
    try:
        yield 1
    except asyncio.CancelledError:
        yield 2
        raise
    finally:
        yield 3

async def good_stream():
    try:
        yield 1
    finally:
        await asyncio.sleep(0)
"""
    )
    assert _rule_ids(report) == ["AV010", "AV010"]


def test_av011_unawaited_coroutine_vs_async_cm_and_async_gen(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
from contextlib import asynccontextmanager

async def save_audit() -> None:
    await asyncio.sleep(0)

@asynccontextmanager
async def session_cm():
    yield "db"

async def stream_values():
    yield 1

async def handler() -> None:
    save_audit()
    await save_audit()
    async with session_cm():
        pass
    async for _item in stream_values():
        pass
"""
    )
    assert _rule_ids(report) == ["AV011"]


def test_av012_blocking_iterators_without_duplicate_av001(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
import os
from pathlib import Path

async def scan(root: Path) -> list[str]:
    names: list[str] = []
    for _r, _d, files in os.walk(root):
        names.extend(files)
    for p in root.rglob("*.py"):
        names.append(p.name)
    return names

async def scan_offloaded(root: Path) -> list[Path]:
    return await asyncio.to_thread(lambda: list(root.rglob("*.py")))
"""
    )
    assert _rule_ids(report) == ["AV012", "AV012"]
