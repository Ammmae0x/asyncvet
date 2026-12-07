"""High-concurrency and multi-thread stress tests for `AsyncLoopGuard`."""

from __future__ import annotations

import asyncio
import random
import threading
import time
from pathlib import Path

import pytest

from asyncvet import guard as guard_mod
from asyncvet.guard import BlockingCallError, TaskLeakError, loop_guard


async def test_guard_35_task_concurrency_cancellation_and_offload_storm(tmp_path: Path) -> None:
    rng = random.Random(42)  # noqa: S311
    offload_file = tmp_path / "worker.txt"
    before = {
        key: getattr(obj, attr) for key, (obj, attr, _wrap) in guard_mod._PATCH_TARGETS.items()
    }

    sem = asyncio.Semaphore(35)

    async def storm_worker(idx: int) -> None:
        async with sem:
            delay = rng.uniform(0.001, 0.012)
            allow_open = (idx % 2) == 0
            use_lag = (idx % 3) == 0
            cancel_self = (idx % 5) == 0

            async def _body() -> None:
                async with loop_guard(
                    block_io=True,
                    allow_open=allow_open,
                    check_task_leaks=True,
                    max_lag_ms=250.0 if use_lag else None,
                    mode="raise" if not allow_open else "record",
                ):
                    await asyncio.sleep(delay)
                    if allow_open:
                        p = tmp_path / f"ok_{idx}.txt"
                        with open(p, "w", encoding="utf-8") as fh:
                            fh.write("ok")
                    else:
                        with pytest.raises(BlockingCallError):
                            time.sleep(0.001)
                    await asyncio.to_thread(
                        lambda: offload_file.write_text(f"thread-{idx}", encoding="utf-8")
                    )
                    await asyncio.sleep(delay / 2)

            if cancel_self:
                t = asyncio.create_task(_body())
                await asyncio.sleep(delay / 2)
                t.cancel()
                await asyncio.gather(t, return_exceptions=True)
            else:
                await _body()

    await asyncio.gather(*(storm_worker(i) for i in range(35)))

    assert guard_mod._PATCH_REFCOUNT == 0
    assert not guard_mod._WATCHDOG_TASKS
    for key, (obj, attr, _wrap) in guard_mod._PATCH_TARGETS.items():
        assert getattr(obj, attr) is before[key]


def test_guard_4_thread_concurrent_event_loop_storm(tmp_path: Path) -> None:
    errors: list[BaseException] = []
    before = {
        key: getattr(obj, attr) for key, (obj, attr, _wrap) in guard_mod._PATCH_TARGETS.items()
    }

    def thread_runner(tid_idx: int) -> None:
        f = tmp_path / f"t_{tid_idx}.txt"

        async def _main() -> None:
            for round_idx in range(10):
                if (round_idx + tid_idx) % 2 == 0:
                    async with loop_guard(block_io=True, check_task_leaks=True, max_lag_ms=200.0):
                        await asyncio.sleep(0)
                        await asyncio.to_thread(lambda: time.sleep(0.0005))
                        with pytest.raises(BlockingCallError), open(f, "w", encoding="utf-8") as fh:
                            fh.write("blocked")
                else:
                    await asyncio.sleep(0)
                    time.sleep(0.0005)
                    f.write_text("unguarded-ok", encoding="utf-8")

        try:
            asyncio.run(_main())
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=thread_runner, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    assert not errors
    assert guard_mod._PATCH_REFCOUNT == 0
    assert not guard_mod._WATCHDOG_TASKS
    for key, (obj, attr, _wrap) in guard_mod._PATCH_TARGETS.items():
        assert getattr(obj, attr) is before[key]


async def test_guard_task_leak_ignores_concurrent_sibling_tasks_but_catches_descendants() -> None:
    entered = asyncio.Event()
    sib_created = asyncio.Event()
    allow_sib_finish = asyncio.Event()
    siblings: list[asyncio.Task[None]] = []

    async def sibling_job() -> None:
        await allow_sib_finish.wait()

    async def task_a() -> None:
        async with loop_guard(check_task_leaks=True):
            entered.set()
            await sib_created.wait()

    async def task_b() -> None:
        await entered.wait()
        sib = asyncio.create_task(sibling_job())
        siblings.append(sib)
        sib_created.set()
        await sib

    async def release_sib() -> None:
        await sib_created.wait()
        await asyncio.sleep(0.02)
        allow_sib_finish.set()

    await asyncio.gather(task_a(), task_b(), release_sib())
    assert siblings
    assert all(not s.cancelled() for s in siblings)

    # Descendant/grandchild task spawned inside guard MUST still trigger TaskLeakError.
    grandchildren: list[asyncio.Task[None]] = []
    child_spawned = asyncio.Event()

    async def grandchild_coro() -> None:
        await asyncio.sleep(10)

    async def child_spawner() -> None:
        gc = asyncio.create_task(grandchild_coro())
        grandchildren.append(gc)
        child_spawned.set()

    with pytest.raises(TaskLeakError):
        async with loop_guard(check_task_leaks=True):
            await asyncio.create_task(child_spawner())
            await child_spawned.wait()

    assert grandchildren
    assert grandchildren[0].cancelled() or grandchildren[0].done()
