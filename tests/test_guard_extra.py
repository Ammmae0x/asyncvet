"""Additional runtime guard tests for Popen, allow_open, and no_task_leaks flags."""

from __future__ import annotations

import subprocess
import sys

import pytest

from asyncvet.guard import BlockingCallError, loop_guard


async def test_guard_blocks_popen_wait_and_communicate() -> None:
    with pytest.raises(BlockingCallError, match=r"subprocess\.Popen\.wait"):
        async with loop_guard():
            proc = subprocess.Popen([sys.executable, "-c", "pass"])
            proc.wait()

    with pytest.raises(BlockingCallError, match=r"subprocess\.Popen\.communicate"):
        async with loop_guard():
            proc = subprocess.Popen(
                [sys.executable, "-c", "pass"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            proc.communicate()


def test_pytest_plugin_allow_open_and_no_task_leaks_flags(pytester: pytest.Pytester) -> None:
    pytester.makeini(
        """
        [pytest]
        asyncio_mode = auto
        asyncio_default_fixture_loop_scope = function
        """
    )
    pytester.makepyfile(
        test_flags="""
        import asyncio
        import pytest

        @pytest.mark.asyncio
        async def test_open_and_task(tmp_path) -> None:
            p = tmp_path / "f.txt"
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("ok")
            t = asyncio.create_task(asyncio.sleep(5))
            t.cancel()
        """
    )
    res = pytester.runpytest("--asyncvet", "--asyncvet-allow-open", "--asyncvet-no-task-leaks")
    res.assert_outcomes(passed=1)
