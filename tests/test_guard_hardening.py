"""Hardening tests for runtime guard concurrency, cancellation, patching, and pytest plugin."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from asyncvet import guard as guard_mod
from asyncvet.guard import BlockingCallError, loop_guard


async def test_concurrent_tasks_isolate_guard_violations_and_settings() -> None:
    g_a = loop_guard(block_io=True, mode="record")
    g_b = loop_guard(block_io=False, mode="record")

    async def task_a() -> None:
        async with g_a:
            await asyncio.sleep(0.01)
            time.sleep(0.002)
            await asyncio.sleep(0.01)

    async def task_b() -> None:
        async with g_b:
            time.sleep(0.002)
            await asyncio.sleep(0.02)

    await asyncio.gather(task_a(), task_b())
    assert len(g_a.violations) == 1
    assert g_b.violations == []
    assert guard_mod._PATCH_REFCOUNT == 0


async def test_nested_guards_restore_outer_policy_on_exit(tmp_path: Path) -> None:
    target = tmp_path / "nested.txt"
    async with loop_guard(block_io=True, allow_open=False):
        async with loop_guard(block_io=True, allow_open=True):
            with open(target, "w", encoding="utf-8") as fh:
                fh.write("inner-ok")
        # Exiting inner allow_open=True must restore outer allow_open=False!
        with pytest.raises(BlockingCallError, match=r"open"), open(target, encoding="utf-8") as fh:
            fh.read()


def test_multiple_threads_and_independent_event_loops(tmp_path: Path) -> None:
    errors: list[BaseException] = []
    f1 = tmp_path / "t1.txt"
    f2 = tmp_path / "t2.txt"

    def run_guarded_loop() -> None:
        async def _main() -> None:
            async with loop_guard(block_io=True):
                await asyncio.sleep(0.01)
                with pytest.raises(BlockingCallError), open(f1, "w", encoding="utf-8") as fh:
                    fh.write("blocked")

        try:
            asyncio.run(_main())
        except BaseException as exc:
            errors.append(exc)

    def run_unguarded_loop() -> None:
        async def _main() -> None:
            await asyncio.sleep(0.005)
            with open(f2, "w", encoding="utf-8") as fh:
                fh.write("allowed")

        try:
            asyncio.run(_main())
        except BaseException as exc:
            errors.append(exc)

    t1 = threading.Thread(target=run_guarded_loop)
    t2 = threading.Thread(target=run_unguarded_loop)
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert not errors
    assert f2.read_text(encoding="utf-8") == "allowed"
    assert guard_mod._PATCH_REFCOUNT == 0


async def test_worker_thread_executor_allowed_while_loop_guarded(tmp_path: Path) -> None:
    out_file = tmp_path / "executor.txt"

    def _worker() -> str:
        time.sleep(0.002)
        conn = sqlite3.connect(":memory:")
        conn.close()
        with open(out_file, "w", encoding="utf-8") as fh:
            fh.write("worker-ok")
        return out_file.read_text(encoding="utf-8")

    loop = asyncio.get_running_loop()
    async with loop_guard():
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            res = await loop.run_in_executor(pool, _worker)
    assert res == "worker-ok"


async def test_cancellation_during_aenter_and_body_restores_patches() -> None:
    orig_sleep = time.sleep
    orig_open = open

    # 1. Cancel inside guarded body with lag watchdog active
    async def body_cancel() -> None:
        async with loop_guard(max_lag_ms=50.0, check_task_leaks=True):
            await asyncio.sleep(0.5)

    t = asyncio.create_task(body_cancel())
    await asyncio.sleep(0.01)
    t.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await t

    assert guard_mod._PATCH_REFCOUNT == 0
    assert time.sleep is orig_sleep
    assert open is orig_open

    # 2. Cancel directly during __aenter__ when watchdog/lag yield occurs
    g = loop_guard(max_lag_ms=50.0)
    enter_task = asyncio.create_task(g.__aenter__())
    enter_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await enter_task

    assert guard_mod._PATCH_REFCOUNT == 0
    assert time.sleep is orig_sleep


async def test_monkeypatch_before_guard_is_preserved_and_restored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[float] = []

    def fake_sleep(secs: float) -> None:
        calls.append(secs)

    monkeypatch.setattr(time, "sleep", fake_sleep)

    async with loop_guard(mode="record") as g:
        time.sleep(0.003)

    assert len(g.violations) == 1
    assert calls == [0.003]
    assert time.sleep is fake_sleep


async def test_allow_paths_enforces_resolved_directory_boundaries(tmp_path: Path) -> None:
    allowed_dir = tmp_path / "app"
    sibling_dir = tmp_path / "app_secret"
    allowed_dir.mkdir()
    sibling_dir.mkdir()

    ok_file = allowed_dir / "ok.txt"
    sibling_file = sibling_dir / "secret.txt"
    traversal_file = allowed_dir / ".." / "app_secret" / "secret2.txt"

    async with loop_guard(allow_paths=(str(allowed_dir),)):
        with open(ok_file, "w", encoding="utf-8") as fh:
            fh.write("ok")

        with pytest.raises(BlockingCallError), open(sibling_file, "w", encoding="utf-8") as fh:
            fh.write("nope")

        with pytest.raises(BlockingCallError), open(traversal_file, "w", encoding="utf-8") as fh:
            fh.write("nope")


async def test_pre_captured_reference_limitation_documented() -> None:
    """Documents stdlib monkeypatching boundary: pre-bound aliases bypass hooks."""
    captured_sleep = time.sleep
    async with loop_guard():
        # Calling a reference captured *before* loop_guard activation bypasses module patching.
        captured_sleep(0.0)


def test_pytest_plugin_class_methods_parametrize_and_negative_lag(
    pytester: pytest.Pytester,
) -> None:
    pytester.makeini(
        """
        [pytest]
        asyncio_mode = auto
        asyncio_default_fixture_loop_scope = function
        """
    )
    pytester.makepyfile(
        test_advanced="""
        import asyncio
        import time
        import pytest

        class TestAsyncSuite:
            @pytest.mark.parametrize("delay", [0.001])
            @pytest.mark.asyncio
            async def test_method_blocked(self, delay: float) -> None:
                time.sleep(delay)

            @pytest.mark.asyncio
            async def test_method_clean(self) -> None:
                await asyncio.sleep(0.001)
        """
    )
    res = pytester.runpytest("--asyncvet")
    res.assert_outcomes(passed=1, failed=1)

    bad_flag = pytester.runpytest("--asyncvet", "--asyncvet-max-lag-ms=-5")
    assert bad_flag.ret == pytest.ExitCode.USAGE_ERROR
    assert "--asyncvet-max-lag-ms must be non-negative" in bad_flag.stderr.str()
