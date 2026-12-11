from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from asyncvet import analyze_paths
from asyncvet.config import AsyncVetConfig
from asyncvet.models import AnalysisReport


def test_av014_flags_unbounded_taskgroup_and_create_task_loops(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
import anyio

async def work(item: str) -> None:
    await asyncio.sleep(0)

async def bad_taskgroup(items: list[str]) -> None:
    async with asyncio.TaskGroup() as tg:
        for item in items:
            tg.create_task(work(item))

async def bad_async_for(stream) -> None:
    async with asyncio.TaskGroup() as tg:
        async for item in stream:
            tg.create_task(work(item))

async def bad_anyio_nursery(items: list[str]) -> None:
    async with anyio.create_task_group() as tg:
        for item in items:
            tg.start_soon(work, item)

async def bad_create_task_wait(items: list[str]) -> None:
    tasks = []
    for item in items:
        tasks.append(asyncio.create_task(work(item)))
    await asyncio.wait(tasks)
"""
    )
    av014_funcs = {
        d.enclosing_qualname.split(".")[-1] for d in report.diagnostics if d.rule_id == "AV014"
    }
    assert av014_funcs == {
        "bad_taskgroup",
        "bad_async_for",
        "bad_anyio_nursery",
        "bad_create_task_wait",
    }


def test_av014_exempts_limiters_small_ranges_and_inloop_drains(
    tmp_path: Path,
) -> None:
    (tmp_path / "workers.py").write_text(
        """
import asyncio

_SEM = asyncio.Semaphore(8)

async def bounded_worker(item: str) -> None:
    async with _SEM:
        await asyncio.sleep(0)
""",
        encoding="utf-8",
    )
    target = tmp_path / "pipelines.py"
    target.write_text(
        """
import asyncio
from workers import bounded_worker

async def work(item: int) -> None:
    await asyncio.sleep(0)

async def good_local_semaphore(items: list[int]) -> None:
    sem = asyncio.Semaphore(10)
    async def run(x: int) -> None:
        async with sem:
            await work(x)
    async with asyncio.TaskGroup() as tg:
        for item in items:
            tg.create_task(run(item))

async def good_cross_file_bounded_callee(items: list[str]) -> None:
    async with asyncio.TaskGroup() as tg:
        for item in items:
            tg.create_task(bounded_worker(item))

async def good_small_constant_range() -> None:
    async with asyncio.TaskGroup() as tg:
        for idx in range(5):
            tg.create_task(work(idx))

async def good_small_tuple() -> None:
    async with asyncio.TaskGroup() as tg:
        for idx in (1, 2, 3):
            tg.create_task(work(idx))

async def good_per_iteration_await(items: list[int]) -> None:
    for idx in items:
        t = asyncio.create_task(work(idx))
        await t

async def good_batched_wait(items: list[int]) -> None:
    pending = set()
    for idx in items:
        pending.add(asyncio.create_task(work(idx)))
        if len(pending) >= 10:
            _done, pending = await asyncio.wait(pending)
    if pending:
        await asyncio.wait(pending)
""",
        encoding="utf-8",
    )
    report = analyze_paths([tmp_path], config=AsyncVetConfig(), root=tmp_path)
    av014 = [d for d in report.diagnostics if d.rule_id == "AV014"]
    assert av014 == []
