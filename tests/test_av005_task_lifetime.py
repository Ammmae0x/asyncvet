"""Regression and edge-case tests for AV005 task-lifetime analysis."""

from __future__ import annotations

from collections.abc import Callable

from asyncvet.models import AnalysisReport


def _av005_lines(report: AnalysisReport) -> list[int]:
    return [d.location.line for d in report.diagnostics if d.rule_id == "AV005"]


def test_av005_passing_to_logger_print_weakref_or_helper_still_flags(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
import logging
import weakref

logger = logging.getLogger(__name__)

async def work() -> None:
    await asyncio.sleep(0)

def inspect_task(t: asyncio.Task[None]) -> None:
    print(t.get_name())

async def bad_sinks() -> None:
    t1 = asyncio.create_task(work())
    logger.info("started %s", t1)

    t2 = asyncio.create_task(work())
    print(t2)

    t3 = asyncio.create_task(work())
    _ref = weakref.ref(t3)

    t4 = asyncio.create_task(work())
    inspect_task(t4)
"""
    )
    assert len(_av005_lines(report)) == 4


def test_av005_instance_attr_dict_collection_and_dead_local_container(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

async def work() -> None:
    await asyncio.sleep(0)

class WorkerManager:
    def __init__(self) -> None:
        self.active: set[asyncio.Task[None]] = set()
        self.by_id: dict[str, asyncio.Task[None]] = {}
        self.latest: asyncio.Task[None] | None = None

    async def start(self, key: str) -> None:
        t1 = asyncio.create_task(work())
        self.latest = t1

        t2 = asyncio.create_task(work())
        self.active.add(t2)
        t2.add_done_callback(self.active.discard)

        t3 = asyncio.create_task(work())
        self.by_id[key] = t3

        # Dead local container that never escapes or gets awaited -> still dangling!
        dead_list: list[asyncio.Task[None]] = []
        t4 = asyncio.create_task(work())
        dead_list.append(t4)

        dead_literal = [asyncio.create_task(work())]
        _ = dead_literal
"""
    )
    assert _av005_lines(report) == [26, 29]


def test_av005_annassign_named_expr_and_tuple_unpacking(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

async def work() -> None:
    await asyncio.sleep(0)

class Service:
    def __init__(self) -> None:
        self.tasks: set[asyncio.Task[None]] = set()

    async def run(self, flag: bool) -> None:
        t_ann_bad: asyncio.Task[None] = asyncio.create_task(work())
        t_ann_ok: asyncio.Task[None] = asyncio.create_task(work())
        await t_ann_ok

        if flag and (t_walrus_bad := asyncio.create_task(work())):
            print(t_walrus_bad)

        if flag and (t_walrus_ok := asyncio.create_task(work())):
            self.tasks.add(t_walrus_ok)

        t_tup_ok, t_tup_bad = asyncio.create_task(work()), asyncio.create_task(work())
        await t_tup_ok
"""
    )
    assert _av005_lines(report) == [12, 16, 22]


def test_av005_loop_created_and_sequential_reassignment_overwrites(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

async def work(i: int) -> None:
    await asyncio.sleep(0)

async def bad_loop_awaited_outside() -> None:
    for i in range(3):
        t = asyncio.create_task(work(i))
    await t  # Only awaits the final iteration; first two were overwritten!

async def bad_reassigned_before_await() -> None:
    t = asyncio.create_task(work(1))
    t = asyncio.create_task(work(2))
    await t

async def good_loop_retained() -> None:
    tasks: list[asyncio.Task[None]] = []
    for i in range(3):
        t = asyncio.create_task(work(i))
        tasks.append(t)
    await asyncio.gather(*tasks)
"""
    )
    assert _av005_lines(report) == [9, 13]


def test_av005_taskgroup_custom_objects_and_aliased_asyncio_create_task(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
import asyncio as aio
from asyncio import create_task as spawn

class JiraClient:
    def create_task(self, title: str) -> str:
        return title

async def work() -> None:
    await asyncio.sleep(0)

class Coordinator:
    def __init__(self, jira: JiraClient) -> None:
        self.jira = jira
        self._tg: asyncio.TaskGroup | None = None

    async def dispatch(self, my_group: asyncio.TaskGroup, custom: JiraClient) -> None:
        async with asyncio.TaskGroup() as custom_tg_name:
            custom_tg_name.create_task(work())

        my_group.create_task(work())
        if self._tg is not None:
            self._tg.create_task(work())

        self.jira.create_task("sync ticket")
        custom.create_task("another ticket")

        # Aliased & loop create_task MUST still be caught when dangling:
        spawn(work())
        aio.create_task(work())
        asyncio.get_running_loop().create_task(work())
        loop = asyncio.get_running_loop()
        loop.create_task(work())
"""
    )
    assert _av005_lines(report) == [30, 31, 32, 34]


def test_av005_nested_async_scope_retention_isolated(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

async def work() -> None:
    await asyncio.sleep(0)

async def outer() -> None:
    async def inner() -> None:
        t = asyncio.create_task(work())
        _ = t
    await inner()
"""
    )
    assert _av005_lines(report) == [9]


def test_av005_mutually_exclusive_if_branches_retained_afterwards(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
import sys

async def work() -> None:
    await asyncio.sleep(0)

class Connection:
    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[None]] = set()
        self._writer: asyncio.Task[None] | None = None

    async def send(self, flag: bool, flag2: bool) -> None:
        if flag:
            if flag2:
                send_task = asyncio.create_task(work())
            else:
                send_task = asyncio.Task(work(), loop=asyncio.get_running_loop())
        elif sys.version_info >= (3, 12):
            send_task = asyncio.Task(work(), loop=asyncio.get_running_loop())
        else:
            send_task = asyncio.create_task(work())
        self._tasks.add(send_task)
        send_task.add_done_callback(self._tasks.discard)
        await asyncio.shield(send_task)

    async def cross_branch_and_rebind(self, cond: bool) -> None:
        if cond:
            leak_a = asyncio.create_task(work())  # NOT retained in if-branch or after!
        else:
            leak_a = asyncio.create_task(work())
            self._writer = leak_a  # only else retains it; line above must still flag

        # Sequential overwrite after conditional branch still flags first task:
        if cond:
            seq = asyncio.create_task(work())  # overwritten sequentially below before retain
        else:
            seq = asyncio.create_task(work())  # overwritten sequentially below before retain
        seq = asyncio.create_task(work())
        await seq
"""
    )
    assert _av005_lines(report) == [29, 36, 38]


def test_av005_returned_task_from_helper_discarded_vs_retained(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

async def work() -> None:
    await asyncio.sleep(0)

def launch_sync() -> asyncio.Task[None]:
    return asyncio.create_task(work())

async def launch_async() -> asyncio.Task[None]:
    return asyncio.create_task(work())

async def bad_discard_sync() -> None:
    launch_sync()

async def bad_discard_async() -> None:
    await launch_async()

async def bad_unawaited_local() -> None:
    t = launch_sync()
    print(t.get_name())

async def good_awaited() -> None:
    await launch_sync()

async def good_retained() -> None:
    tasks: set[asyncio.Task[None]] = set()
    t = launch_sync()
    tasks.add(t)
    t.add_done_callback(tasks.discard)
    tasks.add(await launch_async())
    await asyncio.gather(*tasks)
"""
    )
    bad_names = ("bad_discard_sync", "bad_discard_async", "bad_unawaited_local")
    bad = [
        d
        for d in report.diagnostics
        if d.rule_id == "AV005" and d.enclosing_qualname.endswith(bad_names)
    ]
    good = [
        d
        for d in report.diagnostics
        if d.rule_id == "AV005" and d.enclosing_qualname.endswith(("good_awaited", "good_retained"))
    ]
    assert len(bad) == 3, [d.message for d in bad]
    assert good == []


def test_av005_dict_subscript_overwrite_and_asyncio_wait(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

async def work() -> None:
    await asyncio.sleep(0)

async def bad_static_key_loop(items: list[str]) -> None:
    tasks: dict[str, asyncio.Task[None]] = {}
    for _item in items:
        tasks["current"] = asyncio.create_task(work())
    await asyncio.wait(tasks.values())

async def bad_unwaited_dict(keys: list[str]) -> None:
    tasks: dict[str, asyncio.Task[None]] = {}
    for k in keys:
        tasks[k] = asyncio.create_task(work())

async def good_dynamic_dict_with_wait(keys: list[str]) -> None:
    tasks: dict[str, asyncio.Task[None]] = {}
    for k in keys:
        tasks[k] = asyncio.create_task(work())
    done, pending = await asyncio.wait(tasks.values())
    for p in pending:
        await p
    _ = done
"""
    )
    av5 = [d for d in report.diagnostics if d.rule_id == "AV005"]
    funcs = {d.enclosing_qualname.split(".")[-1] for d in av5}
    assert "bad_static_key_loop" in funcs
    assert "bad_unwaited_dict" in funcs
    assert "good_dynamic_dict_with_wait" not in funcs
