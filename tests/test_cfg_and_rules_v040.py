"""TDD tests for `asyncvet.cfg` and CFG-powered rules (`AV013`, `AV015`, `AV016`)."""

from __future__ import annotations

import ast
from collections.abc import Callable

from asyncvet.cfg import (
    ControlFlowGraph,
    all_paths_terminate,
    build_cfg,
    detect_back_edges,
    reachable_blocks,
    solve_forward_dataflow,
)
from asyncvet.models import AnalysisReport


def _parse_fn(src: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    mod = ast.parse(src)
    for node in mod.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return node
    raise AssertionError("No function found")


def test_cfg_constructs_branches_loops_try_and_match() -> None:
    fn = _parse_fn(
        """
async def complex_flow(flag: bool, items: list[int], val: int) -> int:
    if flag:
        x = 1
    else:
        return 0
    for item in items:
        if item < 0:
            continue
        if item == 99:
            break
    try:
        async with ctx():
            match val:
                case 1:
                    return 10
                case _:
                    pass
    except ValueError:
        return -1
    finally:
        cleanup()
    return x
"""
    )
    cfg = build_cfg(fn)
    assert isinstance(cfg, ControlFlowGraph)
    assert len(cfg.blocks) >= 8
    reach = reachable_blocks(cfg)
    assert cfg.entry_id in reach
    assert cfg.exit_id in reach
    back_edges = detect_back_edges(cfg)
    assert back_edges, "Expected loop back-edge in for-loop"
    assert all_paths_terminate(cfg) is True


def test_cfg_detects_non_terminating_loop_and_unreachable_after_return() -> None:
    fn_inf = _parse_fn(
        """
async def spin() -> None:
    while True:
        x = 1
"""
    )
    cfg_inf = build_cfg(fn_inf)
    assert detect_back_edges(cfg_inf)
    assert all_paths_terminate(cfg_inf) is False

    fn_dead = _parse_fn(
        """
async def early() -> int:
    return 1
    y = 2
    return y
"""
    )
    cfg_dead = build_cfg(fn_dead)
    reach = reachable_blocks(cfg_dead)
    dead_stmts = [
        stmt for bid, blk in cfg_dead.blocks.items() if bid not in reach for stmt in blk.stmts
    ]
    assert any(isinstance(s, ast.Assign) for s in dead_stmts)


def test_cfg_forward_dataflow_fixed_point_tracks_set_lattice() -> None:
    fn = _parse_fn(
        """
async def f(cond: bool) -> None:
    lock.acquire()
    if cond:
        lock.release()
    await ping()
"""
    )
    cfg = build_cfg(fn)

    def transfer(block_id: int, in_state: frozenset[str]) -> frozenset[str]:
        state = set(in_state)
        for stmt in cfg.blocks[block_id].stmts:
            for call in [n for n in ast.walk(stmt) if isinstance(n, ast.Call)]:
                if isinstance(call.func, ast.Attribute):
                    if call.func.attr == "acquire":
                        state.add("lock")
                    elif call.func.attr == "release":
                        state.discard("lock")
        return frozenset(state)

    in_states, _out_states = solve_forward_dataflow(
        cfg,
        initial=frozenset(),
        meet=lambda states: frozenset().union(*states) if states else frozenset(),
        transfer=transfer,
    )
    await_blocks = [
        bid
        for bid, blk in cfg.blocks.items()
        if any(isinstance(n, ast.Await) for s in blk.stmts for n in ast.walk(s))
    ]
    assert await_blocks
    assert "lock" in in_states[await_blocks[0]]


def test_av013_cfg_branch_loop_and_early_return_precision(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import threading

_lock = threading.Lock()

async def safe_early_return(flag: bool) -> None:
    with _lock:
        if flag:
            return
    await after_lock()

async def bad_branch_still_held(flag: bool) -> None:
    _lock.acquire()
    if flag:
        _lock.release()
    await maybe_held()

async def bad_inside_while(running: bool) -> None:
    _lock.acquire()
    while running:
        await step()
    _lock.release()
"""
    )
    av013 = [d for d in report.diagnostics if d.rule_id == "AV013"]
    assert len(av013) == 2
    assert {d.enclosing_qualname.split(".")[-1] for d in av013} == {
        "bad_branch_still_held",
        "bad_inside_while",
    }


def test_av015_detects_stored_overwritten_and_dropped_coroutines(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
from collections.abc import Coroutine
from typing import Any

async def fetch_user(uid: int) -> dict[str, int]:
    return {"id": uid}

def returns_coro() -> Coroutine[Any, Any, int]:
    return fetch_user(1)

async def bad_stored_never_awaited(uid: int) -> None:
    coro = fetch_user(uid)
    x = uid + 1

async def bad_overwritten_coro(uid: int) -> None:
    c = fetch_user(uid)
    c = "overwritten"

async def bad_early_return_drops_coro(uid: int, early: bool) -> None:
    c = fetch_user(uid)
    if early:
        return
    await c

def bad_sync_caller() -> None:
    coro = returns_coro()
"""
    )
    av015 = [d for d in report.diagnostics if d.rule_id == "AV015"]
    av011 = [d for d in report.diagnostics if d.rule_id == "AV011"]
    assert av011 == [], "Stored coroutines are handled by AV015 without duplicate AV011"
    assert len(av015) == 4
    fns = [d.enclosing_qualname.split(".")[-1] for d in av015]
    assert fns.count("bad_stored_never_awaited") == 1
    assert fns.count("bad_overwritten_coro") == 1
    assert fns.count("bad_early_return_drops_coro") == 1
    assert fns.count("bad_sync_caller") == 1


def test_av015_zero_false_positive_controls(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
import contextlib
from collections.abc import AsyncIterator

async def work(x: int) -> int:
    return x + 1

async def stream_items() -> AsyncIterator[int]:
    yield 1

@contextlib.asynccontextmanager
async def managed() -> AsyncIterator[str]:
    yield "ok"

def route_sync_adapter(fn):
    return fn

@route_sync_adapter
async def decorated_handler() -> None:
    pass

async def safe_uses(items: list[object]) -> object:
    c1 = work(1)
    await c1

    c2 = work(2)
    t = asyncio.create_task(c2)
    await t

    c3 = work(3)
    items.append(c3)

    c4 = work(4)
    c4.close()

    c5 = work(5)
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        c5.close()
        return items

async def safe_returns_coro() -> object:
    c = work(6)
    return c

async def safe_generators_and_bare_av011() -> None:
    gen = stream_items()
    async for _item in gen:
        pass
    async with managed() as m:
        _ = m
    decorated_handler()
"""
    )
    av015 = [d for d in report.diagnostics if d.rule_id == "AV015"]
    assert av015 == []


def test_av015_does_not_double_fire_with_av011_on_bare_stmt(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
async def child() -> None:
    pass

async def caller() -> None:
    child()
"""
    )
    assert [d.rule_id for d in report.diagnostics] == ["AV011"]


def test_av016_detects_unyielding_polling_loops_in_async_def(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
async def bad_spin_forever() -> None:
    while True:
        pass

async def bad_polling_queue(queue: object, event: object) -> None:
    while not queue.empty():
        event.is_set()

async def bad_while_running(self_obj: object) -> None:
    while self_obj.running:
        x = self_obj.counter
        if self_obj.ready:
            break
"""
    )
    av016 = [d for d in report.diagnostics if d.rule_id == "AV016"]
    assert len(av016) == 3
    assert {d.enclosing_qualname.split(".")[-1] for d in av016} == {
        "bad_spin_forever",
        "bad_polling_queue",
        "bad_while_running",
    }


def test_av016_zero_false_positive_controls(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

async def good_yield_sleep() -> None:
    while True:
        await asyncio.sleep(0.05)

async def good_async_with_loop(lock: asyncio.Lock) -> None:
    while True:
        async with lock:
            return

async def good_for_loop(items: list[int]) -> int:
    total = 0
    for item in items:
        total += item
    return total

async def good_counter_loop(n: int) -> int:
    i = 0
    total = 0
    while i < n:
        total += i
        i += 1
    return total

async def good_pop_loop(stack: list[int]) -> list[int]:
    out: list[int] = []
    while stack:
        out.append(stack.pop())
    return out

async def good_linked_traversal(node: object) -> None:
    while node is not None:
        node = getattr(node, "parent", None)

async def good_single_iteration_break(flag: bool) -> int:
    while True:
        if flag:
            return 1
        break
    return 0

class _CursorService:
    def __init__(self) -> None:
        self._next_id = 0
        self._ids: set[int] = set()
        self._chunks: list[bytes] = []
        self._cache: dict[str, int] = {}

    async def good_attribute_cursor_and_popitem(self, max_size: int) -> None:
        while self._next_id in self._ids:
            self._next_id += 1
        while self._chunks:
            _ = self._chunks.pop(0)
        while len(self._cache) > max_size:
            self._cache.popitem()
"""
    )
    av016 = [d for d in report.diagnostics if d.rule_id == "AV016"]
    assert av016 == []
