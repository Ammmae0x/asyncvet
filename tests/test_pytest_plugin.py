"""End-to-end pytester tests for the `asyncvet` pytest11 plugin."""

from __future__ import annotations

import pytest


def test_pytest_plugin_cli_flag_catches_blocking_and_respects_no_asyncvet(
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
        test_sample="""
        import asyncio
        import time
        import pytest

        @pytest.mark.asyncio
        async def test_clean_async() -> None:
            await asyncio.sleep(0.001)

        @pytest.mark.asyncio
        async def test_blocking_fails() -> None:
            time.sleep(0.01)

        @pytest.mark.no_asyncvet
        @pytest.mark.asyncio
        async def test_opted_out() -> None:
            time.sleep(0.001)
        """
    )

    result = pytester.runpytest("--asyncvet")
    result.assert_outcomes(passed=2, failed=1)
    result.stdout.fnmatch_lines(["*BlockingCallError*time.sleep*"])


def test_pytest_plugin_marker_and_fixture_without_global_flag(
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
        test_markers="""
        import asyncio
        import pytest

        @pytest.mark.asyncvet(check_task_leaks=True)
        @pytest.mark.asyncio
        async def test_leaked_task_fails_via_marker() -> None:
            asyncio.create_task(asyncio.sleep(5), name="orphan")

        @pytest.mark.asyncio
        async def test_fixture_guard(asyncvet_guard) -> None:
            async with asyncvet_guard(max_lag_ms=200.0):
                await asyncio.sleep(0.001)
        """
    )

    result = pytester.runpytest()
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["*TaskLeakError*orphan*"])
