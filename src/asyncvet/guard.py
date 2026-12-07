"""Runtime event-loop guard that detects blocking I/O, lag, and leaked tasks in tests."""

from __future__ import annotations

import asyncio
import builtins
import io
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal


class AsyncVetRuntimeError(AssertionError):
    """Base error raised when the runtime event-loop guard catches a violation."""


class BlockingCallError(AsyncVetRuntimeError):
    """Raised when a synchronous blocking operation runs on the event-loop thread."""


class EventLoopLagError(AsyncVetRuntimeError):
    """Raised when event-loop scheduling lag exceeds `max_lag_ms`."""


class TaskLeakError(AsyncVetRuntimeError):
    """Raised when background tasks spawned inside a guarded scope remain pending on exit."""


@dataclass(frozen=True, slots=True)
class LoopGuardConfig:
    """Configuration for `AsyncLoopGuard` / `loop_guard(...)`."""

    block_io: bool = True
    allow_open: bool = False
    check_task_leaks: bool = True
    max_lag_ms: float | None = None
    allow_paths: tuple[str, ...] = ()
    mode: Literal["raise", "record"] = "raise"


@dataclass(frozen=True, slots=True)
class GuardViolation:
    """Recorded runtime violation when `mode="record"` is used."""

    kind: str
    message: str


_GUARD_LOCK = threading.RLock()
_PATCH_REFCOUNT = 0
_ACTIVE_GUARDS_BY_THREAD: dict[int, list[AsyncLoopGuard]] = {}
_IN_HOOK = threading.local()

_ORIG_SLEEP: Any = time.sleep
_ORIG_OPEN: Any = builtins.open
_ORIG_IO_OPEN: Any = io.open
_ORIG_SOCKET_CONNECT: Any = socket.socket.connect
_ORIG_SUBPROCESS_RUN: Any = subprocess.run
_ORIG_SUBPROCESS_CALL: Any = subprocess.call
_ORIG_SUBPROCESS_CHECK_CALL: Any = subprocess.check_call
_ORIG_SUBPROCESS_CHECK_OUTPUT: Any = subprocess.check_output
_ORIG_POPEN_COMMUNICATE: Any = subprocess.Popen.communicate
_ORIG_POPEN_WAIT: Any = subprocess.Popen.wait
_ORIG_SQLITE_CONNECT: Any = sqlite3.connect


def _current_guard() -> AsyncLoopGuard | None:
    if getattr(_IN_HOOK, "active", False):
        return None
    tid = threading.get_ident()
    with _GUARD_LOCK:
        stack = _ACTIVE_GUARDS_BY_THREAD.get(tid)
        return stack[-1] if stack else None


def _is_allowed_open_target(file_arg: Any, allow_paths: tuple[str, ...]) -> bool:
    if isinstance(file_arg, int):
        return True
    try:
        raw = str(Path(file_arg)) if isinstance(file_arg, (str, Path)) else str(file_arg)
    except Exception:
        return True

    if raw.startswith("<") or raw.endswith((".pyc", ".pyo")):
        return True

    prefixes = [sys.prefix, sys.base_prefix, sys.exec_prefix, *allow_paths]
    norm_raw = raw.replace("\\", "/").lower()
    for prefix in prefixes:
        if not prefix:
            continue
        norm_prefix = prefix.replace("\\", "/").rstrip("/").lower()
        if norm_prefix and norm_raw.startswith(norm_prefix):
            return True
    return False


def _guarded_sleep(secs: float) -> None:
    guard = _current_guard()
    if guard is not None and guard.config.block_io and secs > 0:
        guard._handle_violation(
            "blocking-io",
            f"Blocking `time.sleep({secs})` called on the asyncio event-loop thread; "
            "use `await asyncio.sleep(...)` or `await asyncio.to_thread(...)`.",
            exc_type=BlockingCallError,
        )
    _ORIG_SLEEP(secs)


def _is_internal_python_caller() -> bool:
    frame = sys._getframe(2)
    for _ in range(4):
        filename = frame.f_code.co_filename
        if filename.startswith("<frozen") or filename.endswith(
            ("linecache.py", "traceback.py", "gettext.py")
        ):
            return True
        if frame.f_back is None:
            break
        frame = frame.f_back
    return False


def _guarded_open_factory(orig_fn: Any) -> Any:
    def _guarded_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        guard = _current_guard()
        if guard is not None and guard.config.block_io and not guard.config.allow_open:
            _IN_HOOK.active = True
            try:
                allowed = _is_internal_python_caller() or _is_allowed_open_target(
                    file, guard.config.allow_paths
                )
            finally:
                _IN_HOOK.active = False
            if not allowed:
                guard._handle_violation(
                    "blocking-io",
                    f"Synchronous `open({file!r})` called on the asyncio event-loop thread; "
                    "offload with `await asyncio.to_thread(...)`.",
                    exc_type=BlockingCallError,
                )
        return orig_fn(file, *args, **kwargs)

    return _guarded_open


def _guarded_socket_connect(self: socket.socket, address: Any) -> Any:
    guard = _current_guard()
    if guard is not None and guard.config.block_io:
        timeout = self.gettimeout()
        # asyncio non-blocking sockets have timeout == 0.0; blocking/timed sockets do not.
        if timeout is None or timeout > 0.0:
            guard._handle_violation(
                "blocking-io",
                f"Blocking `socket.connect({address!r})` (timeout={timeout}) called on the "
                "asyncio event-loop thread.",
                exc_type=BlockingCallError,
            )
    return _ORIG_SOCKET_CONNECT(self, address)


def _guarded_subprocess_factory(name: str, orig_fn: Any) -> Any:
    def _wrapper(*args: Any, **kwargs: Any) -> Any:
        guard = _current_guard()
        if guard is not None and guard.config.block_io:
            guard._handle_violation(
                "blocking-io",
                f"Blocking `{name}(...)` called on the asyncio event-loop thread; "
                "use `await asyncio.create_subprocess_exec(...)`.",
                exc_type=BlockingCallError,
            )
        return orig_fn(*args, **kwargs)

    return _wrapper


def _guarded_sqlite_connect(*args: Any, **kwargs: Any) -> Any:
    guard = _current_guard()
    if guard is not None and guard.config.block_io:
        guard._handle_violation(
            "blocking-io",
            "Synchronous `sqlite3.connect(...)` called on the asyncio event-loop thread; "
            "use `aiosqlite` or `await asyncio.to_thread(...)`.",
            exc_type=BlockingCallError,
        )
    return _ORIG_SQLITE_CONNECT(*args, **kwargs)


_PATCHED_OPEN = _guarded_open_factory(_ORIG_OPEN)
_PATCHED_IO_OPEN = _guarded_open_factory(_ORIG_IO_OPEN)
_PATCHED_RUN = _guarded_subprocess_factory("subprocess.run", _ORIG_SUBPROCESS_RUN)
_PATCHED_CALL = _guarded_subprocess_factory("subprocess.call", _ORIG_SUBPROCESS_CALL)
_PATCHED_CHECK_CALL = _guarded_subprocess_factory(
    "subprocess.check_call", _ORIG_SUBPROCESS_CHECK_CALL
)
_PATCHED_CHECK_OUTPUT = _guarded_subprocess_factory(
    "subprocess.check_output", _ORIG_SUBPROCESS_CHECK_OUTPUT
)
_PATCHED_POPEN_COMM = _guarded_subprocess_factory(
    "subprocess.Popen.communicate", _ORIG_POPEN_COMMUNICATE
)
_PATCHED_POPEN_WAIT = _guarded_subprocess_factory("subprocess.Popen.wait", _ORIG_POPEN_WAIT)


def _install_patches() -> None:
    global _PATCH_REFCOUNT
    with _GUARD_LOCK:
        if _PATCH_REFCOUNT == 0:
            time.sleep = _guarded_sleep  # type: ignore[assignment]
            builtins.open = _PATCHED_OPEN
            io.open = _PATCHED_IO_OPEN
            socket.socket.connect = _guarded_socket_connect  # type: ignore[method-assign,assignment]
            subprocess.run = _PATCHED_RUN
            subprocess.call = _PATCHED_CALL
            subprocess.check_call = _PATCHED_CHECK_CALL
            subprocess.check_output = _PATCHED_CHECK_OUTPUT
            subprocess.Popen.communicate = _PATCHED_POPEN_COMM  # type: ignore[method-assign]
            subprocess.Popen.wait = _PATCHED_POPEN_WAIT  # type: ignore[method-assign]
            sqlite3.connect = _guarded_sqlite_connect
        _PATCH_REFCOUNT += 1


def _uninstall_patches() -> None:
    global _PATCH_REFCOUNT
    with _GUARD_LOCK:
        if _PATCH_REFCOUNT > 0:
            _PATCH_REFCOUNT -= 1
        if _PATCH_REFCOUNT == 0:
            time.sleep = _ORIG_SLEEP
            builtins.open = _ORIG_OPEN
            io.open = _ORIG_IO_OPEN
            socket.socket.connect = _ORIG_SOCKET_CONNECT  # type: ignore[method-assign]
            subprocess.run = _ORIG_SUBPROCESS_RUN
            subprocess.call = _ORIG_SUBPROCESS_CALL
            subprocess.check_call = _ORIG_SUBPROCESS_CHECK_CALL
            subprocess.check_output = _ORIG_SUBPROCESS_CHECK_OUTPUT
            subprocess.Popen.communicate = _ORIG_POPEN_COMMUNICATE  # type: ignore[method-assign]
            subprocess.Popen.wait = _ORIG_POPEN_WAIT  # type: ignore[method-assign]
            sqlite3.connect = _ORIG_SQLITE_CONNECT


class AsyncLoopGuard:
    """Context manager / async context manager verifying event-loop health at runtime."""

    def __init__(self, config: LoopGuardConfig | None = None) -> None:
        self.config = config or LoopGuardConfig()
        self.violations: list[GuardViolation] = []
        self.peak_lag_ms: float = 0.0
        self._thread_id: int | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._initial_tasks: set[asyncio.Task[Any]] = set()
        self._watchdog_task: asyncio.Task[None] | None = None
        self._watchdog_stop = False

    def _handle_violation(
        self,
        kind: str,
        message: str,
        *,
        exc_type: type[AsyncVetRuntimeError],
    ) -> None:
        self.violations.append(GuardViolation(kind=kind, message=message))
        if self.config.mode == "raise":
            raise exc_type(message)

    def _activate_sync(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._thread_id = threading.get_ident()
        with _GUARD_LOCK:
            _install_patches()
            _ACTIVE_GUARDS_BY_THREAD.setdefault(self._thread_id, []).append(self)

    def _deactivate_sync(self) -> None:
        with _GUARD_LOCK:
            if self._thread_id is not None:
                stack = _ACTIVE_GUARDS_BY_THREAD.get(self._thread_id)
                if stack and self in stack:
                    stack.remove(self)
                if stack is not None and not stack:
                    _ACTIVE_GUARDS_BY_THREAD.pop(self._thread_id, None)
            _uninstall_patches()

    def __enter__(self) -> AsyncLoopGuard:
        self._activate_sync()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self._deactivate_sync()

    async def __aenter__(self) -> AsyncLoopGuard:
        self._activate_sync()
        assert self._loop is not None
        if self.config.check_task_leaks:
            self._initial_tasks = set(asyncio.all_tasks(self._loop))

        if self.config.max_lag_ms is not None:
            self._watchdog_stop = False
            self._watchdog_task = self._loop.create_task(
                self._run_lag_watchdog(self.config.max_lag_ms),
                name="asyncvet-lag-watchdog",
            )
            # Let the watchdog schedule its first sleep before user code runs.
            await asyncio.sleep(0)
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        lag_error: EventLoopLagError | None = None
        leak_error: TaskLeakError | None = None

        try:
            if self._watchdog_task is not None:
                # Sleep one watchdog interval so any expired watchdog tick executes first.
                interval = max(min((self.config.max_lag_ms or 10.0) / 4000.0, 0.01), 0.002)
                await asyncio.sleep(interval * 1.5)
                self._watchdog_stop = True
                self._watchdog_task.cancel()
                await asyncio.gather(self._watchdog_task, return_exceptions=True)

                if (
                    exc_type is None
                    and self.config.max_lag_ms is not None
                    and self.peak_lag_ms > self.config.max_lag_ms
                ):
                    msg = (
                        f"Event loop lag reached {self.peak_lag_ms:.1f}ms "
                        f"(limit: {self.config.max_lag_ms:.1f}ms)."
                    )
                    self.violations.append(GuardViolation(kind="event-loop-lag", message=msg))
                    if self.config.mode == "raise":
                        lag_error = EventLoopLagError(msg)

            if exc_type is None and self.config.check_task_leaks and self._loop is not None:
                await asyncio.sleep(0)
                current = set(asyncio.all_tasks(self._loop))
                leaked = [
                    task
                    for task in (current - self._initial_tasks)
                    if task is not self._watchdog_task and not task.done()
                ]
                if leaked:
                    names = ", ".join(task.get_name() for task in leaked)
                    for task in leaked:
                        task.cancel()
                    await asyncio.gather(*leaked, return_exceptions=True)  # asyncvet: ignore[AV006]
                    msg = f"Detected {len(leaked)} leaked pending task(s) on scope exit: {names}"
                    self.violations.append(GuardViolation(kind="task-leak", message=msg))
                    if self.config.mode == "raise":
                        leak_error = TaskLeakError(msg)
        finally:
            # Always restore stdlib hooks before raising any runtime violation.
            self._deactivate_sync()

        if lag_error is not None:
            raise lag_error
        if leak_error is not None:
            raise leak_error

    async def _run_lag_watchdog(self, max_lag_ms: float) -> None:
        interval = max(min(max_lag_ms / 4000.0, 0.01), 0.002)
        while not self._watchdog_stop:
            expected = time.perf_counter() + interval
            await asyncio.sleep(interval)
            overshoot_ms = max(0.0, (time.perf_counter() - expected) * 1000.0)
            if overshoot_ms > self.peak_lag_ms:
                self.peak_lag_ms = overshoot_ms


def loop_guard(
    *,
    block_io: bool = True,
    allow_open: bool = False,
    check_task_leaks: bool = True,
    max_lag_ms: float | None = None,
    allow_paths: tuple[str, ...] = (),
    mode: Literal["raise", "record"] = "raise",
) -> AsyncLoopGuard:
    """Create a configured `AsyncLoopGuard` context manager."""
    return AsyncLoopGuard(
        LoopGuardConfig(
            block_io=block_io,
            allow_open=allow_open,
            check_task_leaks=check_task_leaks,
            max_lag_ms=max_lag_ms,
            allow_paths=allow_paths,
            mode=mode,
        )
    )
