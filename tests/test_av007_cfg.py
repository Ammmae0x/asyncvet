"""Control-flow and structured-concurrency tests for AV007 (#11) and contextlib.suppress."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from asyncvet.analyzer import analyze_paths
from asyncvet.config import AsyncVetConfig
from asyncvet.models import AnalysisReport


def test_deferred_post_try_reraise_patterns_are_safe(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
import anyio

async def mcp_taskgroup_runner(tg_factory, close_cb) -> None:
    body_exc: BaseException | None = None
    async with anyio.create_task_group() as tg:
        try:
            await asyncio.sleep(0)
        except BaseException as e:
            body_exc = e
        close_cb()
    if body_exc is not None:
        raise body_exc

async def direct_trailing_reraise() -> None:
    saved_exc = None
    try:
        await asyncio.sleep(0)
    except asyncio.CancelledError as err:
        saved_exc = err
    if saved_exc:
        raise saved_exc

async def unconditional_post_try_raise() -> None:
    saved: BaseException | None = None
    try:
        await asyncio.sleep(0)
    except asyncio.CancelledError as exc:
        saved = exc
    raise saved

async def trystar_deferred_reraise() -> None:
    group_exc: BaseException | None = None
    try:
        await asyncio.sleep(0)
    except* asyncio.CancelledError as eg:
        group_exc = eg
    if group_exc is not None:
        raise group_exc
"""
    )
    assert report.diagnostics == ()


def test_unsafe_partial_deferred_reraises_still_flag_av007(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

async def early_return_in_handler(flag: bool) -> None:
    saved: BaseException | None = None
    try:
        await asyncio.sleep(0)
    except asyncio.CancelledError as e:
        if flag:
            return
        saved = e
    if saved is not None:
        raise saved

async def early_return_between_try_and_reraise(done: bool) -> None:
    saved: BaseException | None = None
    try:
        await asyncio.sleep(0)
    except asyncio.CancelledError as e:
        saved = e
    if done:
        return
    if saved is not None:
        raise saved

async def conditional_capture_swallows(flag: bool) -> None:
    saved: BaseException | None = None
    try:
        await asyncio.sleep(0)
    except asyncio.CancelledError as e:
        if flag:
            saved = e
    if saved is not None:
        raise saved

async def overwritten_holder_swallows() -> None:
    saved: BaseException | None = None
    try:
        await asyncio.sleep(0)
    except asyncio.CancelledError as e:
        saved = e
    saved = None
    if saved is not None:
        raise saved

async def conditional_raise_inside_if_swallows(flag: bool) -> None:
    saved: BaseException | None = None
    try:
        await asyncio.sleep(0)
    except asyncio.CancelledError as e:
        saved = e
    if saved is not None:
        if flag:
            raise saved
"""
    )
    assert [d.rule_id for d in report.diagnostics] == ["AV007"] * 5


def test_contextlib_suppress_cancellation_vs_safe_exceptions_and_cancel_scope(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
import contextlib
from contextlib import suppress
import anyio

async def bad_suppress_cancel() -> None:
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.sleep(0)

async def bad_suppress_base_exc() -> None:
    with suppress(ValueError, BaseException):
        await asyncio.sleep(0)

async def safe_suppress_and_structured_concurrency() -> None:
    with contextlib.suppress(ValueError, Exception):
        await asyncio.sleep(0)
    with anyio.CancelScope(shield=True):
        await asyncio.sleep(0)
    async with asyncio.TaskGroup() as tg:
        tg.create_task(asyncio.sleep(0))
"""
    )
    assert [d.rule_id for d in report.diagnostics] == ["AV007", "AV007"]
    assert [d.location.line for d in report.diagnostics] == [8, 12]


def test_unsafe_deferred_reraise_global_finally_and_branch_edge_cases(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

global_saved: BaseException | None = None

async def finally_clobbers_saved() -> None:
    saved: BaseException | None = None
    try:
        await asyncio.sleep(0)
    except BaseException as exc:
        saved = exc
    finally:
        saved = None
    if saved is not None:
        raise saved

async def global_holder_swallows() -> None:
    global global_saved
    try:
        await asyncio.sleep(0)
    except asyncio.CancelledError as exc:
        global_saved = exc
    if global_saved is not None:
        raise global_saved

async def nonlocal_holder_swallows() -> None:
    saved: BaseException | None = None
    async def inner() -> None:
        nonlocal saved
        try:
            await asyncio.sleep(0)
        except asyncio.CancelledError as exc:
            saved = exc
        if saved is not None:
            raise saved
    await inner()

async def compound_and_condition(flag: bool) -> None:
    saved: BaseException | None = None
    try:
        await asyncio.sleep(0)
    except BaseException as exc:
        saved = exc
    if flag and saved is not None:
        raise saved

async def raises_different_exception() -> None:
    saved: BaseException | None = None
    try:
        await asyncio.sleep(0)
    except BaseException as exc:
        saved = exc
    if saved is not None:
        raise RuntimeError("lost cancel")

async def handler_has_return() -> None:
    saved: BaseException | None = None
    try:
        await asyncio.sleep(0)
    except BaseException as exc:
        saved = exc
        return
    if saved is not None:
        raise saved
"""
    )
    assert [d.rule_id for d in report.diagnostics] == ["AV007"] * 6


def test_av007_noreturn_and_never_helpers_same_file_and_inherited(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
import typing
from typing import Never, NoReturn as NR
from typing_extensions import Never as ExtNever

def fail_nr(exc: BaseException) -> NR:
    raise exc

def fail_never(exc: BaseException) -> Never:
    raise exc

def fail_ext_never(exc: BaseException) -> ExtNever:
    raise exc

def log_only(exc: BaseException) -> None:
    _ = exc

class BaseStream:
    def _convert_socket_error(self, exc: BaseException) -> typing.NoReturn:
        raise exc

class SubStream(BaseStream):
    async def recv(self) -> bytes:
        try:
            await asyncio.sleep(0)
        except BaseException as exc:
            log_only(exc)
            self._convert_socket_error(exc)
        return b""

async def handlers_safe(flag: bool) -> None:
    try:
        await asyncio.sleep(0)
    except asyncio.CancelledError as exc:
        fail_nr(exc)

    try:
        await asyncio.sleep(0)
    except BaseException as exc:
        if flag:
            fail_never(exc)
        else:
            fail_ext_never(exc)

    saved: BaseException | None = None
    try:
        await asyncio.sleep(0)
    except BaseException as exc:
        saved = exc
    if saved is not None:
        fail_nr(saved)

async def negative_partial_if(flag: bool) -> None:
    try:
        await asyncio.sleep(0)
    except BaseException as exc:
        if flag:
            fail_nr(exc)

async def negative_non_noreturn() -> None:
    try:
        await asyncio.sleep(0)
    except asyncio.CancelledError as exc:
        log_only(exc)

async def negative_if_else_return(flag: bool) -> None:
    try:
        await asyncio.sleep(0)
    except BaseException as exc:
        if flag:
            fail_nr(exc)
        else:
            return
"""
    )
    assert [(d.rule_id, d.location.line) for d in report.diagnostics] == [
        ("AV007", 57),
        ("AV007", 64),
        ("AV007", 70),
    ]


def test_av007_cross_module_noreturn_respects_warm_cache_invalidation(
    tmp_path: Path,
) -> None:
    helpers_py = tmp_path / "helpers.py"
    api_py = tmp_path / "api.py"
    cache_dir = tmp_path / ".cache"

    helpers_py.write_text(
        """
from typing import NoReturn

def abort_cancel(exc: BaseException) -> NoReturn:
    raise exc
""",
        encoding="utf-8",
    )
    api_py.write_text(
        """
import asyncio
from helpers import abort_cancel

async def endpoint() -> None:
    try:
        await asyncio.sleep(0)
    except BaseException as exc:
        abort_cancel(exc)
""",
        encoding="utf-8",
    )

    cfg = AsyncVetConfig(cache_dir=str(cache_dir), use_cache=True)
    cold = analyze_paths([tmp_path], config=cfg, root=tmp_path)
    assert cold.diagnostics == ()

    warm = analyze_paths([tmp_path], config=cfg, root=tmp_path)
    assert warm.diagnostics == ()

    # Now edit ONLY helpers.py to drop -> NoReturn; api.py is unchanged & served from cache!
    helpers_py.write_text(
        """
def abort_cancel(exc: BaseException) -> None:
    _ = exc
""",
        encoding="utf-8",
    )
    after_edit = analyze_paths([tmp_path], config=cfg, root=tmp_path)
    assert [(d.rule_id, d.location.line) for d in after_edit.diagnostics] == [("AV007", 8)]


def test_task_cancelling_cleanup_reraises_current_task_cancellation(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio as aio
from asyncio import CancelledError, current_task as current

async def cleanup(writer) -> None:
    try:
        await writer
    except CancelledError:
        if (task := current()) and task.cancelling():
            raise

async def wait(child) -> None:
    try:
        await child
    except aio.CancelledError as err:
        if aio.current_task().cancelling():
            raise err
"""
    )
    assert report.diagnostics == ()


def test_noncanonical_task_cancelling_guards_still_report_swallowing(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
from asyncio import current_task

async def unguarded(child):
    try:
        await child
    except asyncio.CancelledError:
        pass

async def wrong_task(child):
    try:
        await child
    except asyncio.CancelledError:
        if (task := current_task()) and child.cancelling():
            raise

async def extra_condition(child, enabled):
    try:
        await child
    except asyncio.CancelledError:
        if (task := current_task()) and task.cancelling() and enabled:
            raise

async def condition_is_inverted(child):
    try:
        await child
    except asyncio.CancelledError:
        if not current_task().cancelling():
            raise

async def shadowed_import(child, current_task):
    try:
        await child
    except asyncio.CancelledError:
        if current_task().cancelling():
            raise

async def broad_handler(child):
    try:
        await child
    except BaseException:
        if current_task().cancelling():
            raise

async def early_return(child, done):
    try:
        await child
    except asyncio.CancelledError:
        if done:
            return
        if current_task().cancelling():
            raise

async def unrelated_raise(child):
    try:
        await child
    except asyncio.CancelledError:
        if current_task().cancelling():
            raise RuntimeError()

async def overwritten_exception(child):
    try:
        await child
    except asyncio.CancelledError as exc:
        if (exc := asyncio.current_task()) and exc.cancelling():
            raise exc

async def redefined_module_member(child, replacement):
    asyncio.current_task = replacement
    try:
        await child
    except asyncio.CancelledError:
        if asyncio.current_task().cancelling():
            raise
"""
    )
    assert [d.rule_id for d in report.diagnostics] == ["AV007"] * 10


def test_contextmanager_exit_bridges_do_not_trigger_av007(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
from contextlib import asynccontextmanager as context_bridge

async def sync_bridge(cm):
    try:
        yield cm.__enter__()
    except BaseException as exc:
        if not cm.__exit__(type(exc), exc, exc.__traceback__):
            raise

@context_bridge
async def async_bridge(cm):
    try:
        yield await cm.__aenter__()
    except BaseException as exc:
        if not await cm.__aexit__(type(exc), exc, exc.__traceback__):
            raise
"""
    )
    assert [d.rule_id for d in report.diagnostics if d.rule_id == "AV007"] == []


def test_similar_non_protocol_guards_still_trigger_av007(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
from contextlib import asynccontextmanager

@asynccontextmanager
async def unrelated_manager(cm, other):
    try:
        yield cm.__enter__()
    except BaseException as exc:
        if not other.__exit__(type(exc), exc, exc.__traceback__):
            raise

@asynccontextmanager
async def missing_await(cm):
    try:
        yield await cm.__aenter__()
    except BaseException as exc:
        if not cm.__aexit__(type(exc), exc, exc.__traceback__):
            raise

@asynccontextmanager
async def missing_exception_details(cm):
    try:
        yield cm.__enter__()
    except BaseException:
        if not cm.__exit__(None, None, None):
            raise

async def unrelated_yield(cm):
    try:
        yield await run()
    except BaseException as exc:
        if not cm.__exit__(type(exc), exc, exc.__traceback__):
            raise

async def swallow(log_only):
    try:
        await asyncio.sleep(0)
    except asyncio.CancelledError:
        if log_only:
            pass
"""
    )
    assert [d.rule_id for d in report.diagnostics if d.rule_id == "AV007"] == ["AV007"] * 5


def test_av007_exit_bridges_and_configurable_cancellation_boundaries(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    src = """
import contextlib

async def contextmanager_in_threadpool(cm: contextlib.AbstractContextManager):
    res = cm.__enter__()
    try:
        yield res
    except BaseException as exc:
        if not cm.__exit__(type(exc), exc, exc.__traceback__):
            raise

async def asgi_run_boundary(app) -> None:
    try:
        await app()
    except BaseException:
        pass

async def bad_swallow_even_with_if() -> None:
    log_only = True
    try:
        yield_val = 1
        _ = yield_val
    except BaseException:
        if log_only:
            pass
"""
    default_report = analyze_source(src)
    default_funcs = {
        d.enclosing_qualname.split(".")[-1]
        for d in default_report.diagnostics
        if d.rule_id == "AV007"
    }
    assert "contextmanager_in_threadpool" not in default_funcs
    assert "asgi_run_boundary" in default_funcs
    assert "bad_swallow_even_with_if" in default_funcs

    configured_report = analyze_source(
        src, config=AsyncVetConfig(cancellation_boundaries=("asgi_run_boundary",))
    )
    cfg_funcs = {
        d.enclosing_qualname.split(".")[-1]
        for d in configured_report.diagnostics
        if d.rule_id == "AV007"
    }
    assert "asgi_run_boundary" not in cfg_funcs
    assert "bad_swallow_even_with_if" in cfg_funcs
