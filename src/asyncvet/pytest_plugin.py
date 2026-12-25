"""Zero-config pytest plugin for runtime event-loop and task-leak guarding."""

from __future__ import annotations

import functools
import inspect
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest

from asyncvet.guard import AsyncLoopGuard, loop_guard


@dataclass
class _GuardSummary:
    guarded_tests: int = 0
    peak_lag_ms: float | None = None
    violations: Counter[str] = field(default_factory=Counter)

    def record(self, guard: AsyncLoopGuard) -> None:
        self.guarded_tests += 1
        if guard.config.max_lag_ms is not None:
            previous = self.peak_lag_ms
            self.peak_lag_ms = (
                guard.peak_lag_ms if previous is None else max(previous, guard.peak_lag_ms)
            )
        self.violations.update(v.kind for v in guard.violations)


_SUMMARY_KEY = pytest.StashKey[_GuardSummary]()


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register CLI flags for enabling and configuring the runtime event-loop guard."""
    group = parser.getgroup("asyncvet", "Async runtime event-loop verification")
    group.addoption(
        "--asyncvet",
        action="store_true",
        default=False,
        help="Enable asyncvet runtime blocking-I/O and task-leak guards on async tests.",
    )
    group.addoption(
        "--asyncvet-summary",
        action="store_true",
        default=False,
        help="Summarize guarded tests, observed loop lag, and runtime violations.",
    )
    group.addoption(
        "--asyncvet-max-lag-ms",
        type=float,
        default=None,
        help="Fail async tests if event-loop callback lag exceeds this threshold (milliseconds).",
    )
    group.addoption(
        "--asyncvet-allow-open",
        action="store_true",
        default=False,
        help="Allow synchronous open() calls while keeping sleep/socket/subprocess/sqlite guards.",
    )
    group.addoption(
        "--asyncvet-no-task-leaks",
        action="store_true",
        default=False,
        help="Disable background asyncio.Task leak checks when --asyncvet is active.",
    )


def pytest_configure(config: pytest.Config) -> None:
    """Register `asyncvet` and `no_asyncvet` markers and validate CLI options."""
    if config.getoption("--asyncvet-summary"):
        config.stash[_SUMMARY_KEY] = _GuardSummary()
    max_lag = config.getoption("--asyncvet-max-lag-ms", default=None)
    if max_lag is not None and max_lag < 0:
        raise pytest.UsageError("--asyncvet-max-lag-ms must be non-negative.")
    config.addinivalue_line(
        "markers",
        "asyncvet(block_io=True, allow_open=False, check_task_leaks=True, max_lag_ms=None, "
        "leak_cleanup_timeout_ms=250.0): Enable asyncvet runtime guard for this async test.",
    )
    config.addinivalue_line(
        "markers",
        "no_asyncvet: Opt out this test from global --asyncvet runtime guarding.",
    )


def _resolve_guard_kwargs(item: pytest.Item) -> dict[str, Any] | None:
    if item.get_closest_marker("no_asyncvet") is not None:
        return None

    marker = item.get_closest_marker("asyncvet")
    global_enabled = bool(item.config.getoption("--asyncvet"))
    if not global_enabled and marker is None:
        return None

    global_lag = item.config.getoption("--asyncvet-max-lag-ms")
    global_allow_open = bool(item.config.getoption("--asyncvet-allow-open"))
    global_no_leaks = bool(item.config.getoption("--asyncvet-no-task-leaks"))

    kwargs: dict[str, Any] = {
        "block_io": True,
        "allow_open": global_allow_open,
        "check_task_leaks": not global_no_leaks,
        "max_lag_ms": global_lag,
    }
    if marker is not None:
        for key in (
            "block_io",
            "allow_open",
            "check_task_leaks",
            "max_lag_ms",
            "leak_cleanup_timeout_ms",
        ):
            if key in marker.kwargs:
                kwargs[key] = marker.kwargs[key]
    return kwargs


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Wrap guarded coroutine test functions so asyncvet executes inside the test event loop."""
    for item in items:
        if not isinstance(item, pytest.Function):
            continue
        guard_kwargs = _resolve_guard_kwargs(item)
        if guard_kwargs is None:
            continue
        orig = item.obj
        if not inspect.iscoroutinefunction(orig):
            continue
        if getattr(orig, "_asyncvet_wrapped", False):
            continue

        summary = item.config.stash.get(_SUMMARY_KEY, None)

        @functools.wraps(orig)
        async def _guarded_coro(
            *args: Any,
            __orig: Any = orig,
            __kw: dict[str, Any] = guard_kwargs,
            __summary: _GuardSummary | None = summary,
            **kwargs: Any,
        ) -> Any:
            guard = loop_guard(**__kw)
            entered = False
            try:
                async with guard:
                    entered = True
                    return await __orig(*args, **kwargs)
            finally:
                if entered and __summary is not None:
                    __summary.record(guard)

        _guarded_coro._asyncvet_wrapped = True  # type: ignore[attr-defined]
        item.obj = _guarded_coro


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    """Write the opt-in summary without changing test outcomes."""
    summary = terminalreporter.config.stash.get(_SUMMARY_KEY, None)
    if summary is None:
        return

    terminalreporter.section("asyncvet summary")
    terminalreporter.write_line(f"Guarded tests: {summary.guarded_tests}")
    peak = "not measured" if summary.peak_lag_ms is None else f"{summary.peak_lag_ms:.2f} ms"
    terminalreporter.write_line(f"Peak loop lag: {peak}")
    terminalreporter.write_line(f"Violations: {sum(summary.violations.values())}")
    for kind, count in sorted(summary.violations.items()):
        terminalreporter.write_line(f"  {kind}: {count}")


@pytest.fixture
def asyncvet_guard() -> Iterator[type[AsyncLoopGuard] | Any]:
    """Expose `loop_guard` factory as a pytest fixture for targeted async scopes."""
    yield loop_guard
