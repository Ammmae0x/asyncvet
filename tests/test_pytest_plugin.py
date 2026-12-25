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


def test_pytest_plugin_reports_guarded_tests_and_violations(
    pytester: pytest.Pytester,
) -> None:
    pytester.makeini("[pytest]\nasyncio_default_fixture_loop_scope = function")
    pytester.makepyfile(
        test_summary="""
        import asyncio
        import time
        import pytest

        from asyncvet.guard import BlockingCallError

        @pytest.mark.asyncio
        async def test_clean():
            await asyncio.sleep(0)

        @pytest.mark.asyncio
        async def test_blocking():
            time.sleep(0.001)

        @pytest.mark.asyncio
        async def test_caught_violation():
            with pytest.raises(BlockingCallError):
                time.sleep(0.001)

        @pytest.mark.asyncio
        async def test_leak():
            asyncio.create_task(asyncio.sleep(5))

        @pytest.mark.asyncio
        async def test_skips_inside_guard():
            pytest.skip()

        @pytest.mark.skip
        @pytest.mark.asyncio
        async def test_skips_before_guard():
            raise AssertionError()

        @pytest.mark.no_asyncvet
        @pytest.mark.asyncio
        async def test_opted_out():
            time.sleep(0.001)

        def test_sync():
            pass
        """
    )

    result = pytester.runpytest("--asyncvet", "--asyncvet-summary")
    result.assert_outcomes(passed=4, failed=2, skipped=2)
    result.stdout.fnmatch_lines(
        [
            "*asyncvet summary*",
            "Guarded tests: 5",
            "Peak loop lag: not measured",
            "Violations: 3",
            "  blocking-io: 2",
            "  task-leak: 1",
        ]
    )

    next_result = pytester.runpytest("--asyncvet-summary", "-k", "clean")
    next_result.assert_outcomes(passed=1, deselected=7)
    next_result.stdout.fnmatch_lines(
        ["*asyncvet summary*", "Guarded tests: 0", "Peak loop lag: not measured", "Violations: 0"]
    )


def test_pytest_plugin_summary_measures_lag_only_when_enabled(
    pytester: pytest.Pytester,
) -> None:
    pytester.makeini("[pytest]\nasyncio_default_fixture_loop_scope = function")
    pytester.makeconftest(
        """
        import pytest

        from asyncvet.guard import AsyncLoopGuard

        @pytest.fixture(autouse=True)
        def fake_lag(monkeypatch):
            async def fake_watchdog(self, max_lag_ms):
                self.peak_lag_ms = 125.5 if max_lag_ms == 100 else 1.25

            monkeypatch.setattr(AsyncLoopGuard, "_run_lag_watchdog", fake_watchdog)
        """
    )
    pytester.makepyfile(
        test_lag="""
        import pytest

        @pytest.mark.asyncvet(max_lag_ms=200)
        @pytest.mark.asyncio
        async def test_measured():
            pass

        @pytest.mark.asyncvet
        @pytest.mark.asyncio
        async def test_not_measured():
            pass

        @pytest.mark.asyncvet(max_lag_ms=100)
        @pytest.mark.asyncio
        async def test_over_limit():
            pass
        """
    )

    result = pytester.runpytest_subprocess("--asyncvet-summary")
    result.assert_outcomes(passed=2, failed=1)
    result.stdout.fnmatch_lines(
        [
            "*asyncvet summary*",
            "Guarded tests: 3",
            "Peak loop lag: 125.50 ms",
            "Violations: 1",
            "  event-loop-lag: 1",
        ]
    )
    default = pytester.runpytest()
    default.assert_outcomes(passed=2, failed=1)
    assert "asyncvet summary" not in default.stdout.str()


def test_pytest_plugin_marker_forwards_leak_cleanup_timeout_ms(
    pytester: pytest.Pytester,
) -> None:
    pytester.makeini("[pytest]\nasyncio_default_fixture_loop_scope = function")
    pytester.makepyfile(
        test_leak_timeout="""
        import asyncio
        import pytest

        @pytest.mark.asyncvet(leak_cleanup_timeout_ms=25.0)
        @pytest.mark.asyncio
        async def test_valid_timeout() -> None:
            await asyncio.sleep(0)

        @pytest.mark.asyncvet(leak_cleanup_timeout_ms=-1.0)
        @pytest.mark.asyncio
        async def test_invalid_timeout() -> None:
            await asyncio.sleep(0)
        """
    )
    result = pytester.runpytest()
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["*ValueError*leak_cleanup_timeout_ms*"])
