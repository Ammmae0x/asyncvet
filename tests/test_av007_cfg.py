"""Control-flow and structured-concurrency tests for AV007 (#11) and contextlib.suppress."""

from __future__ import annotations

from collections.abc import Callable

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
