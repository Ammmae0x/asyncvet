"""Comprehensive TDD tests for asyncvet v0.6.0 rules (`AV020`, `AV021`, `AV022`)."""

from __future__ import annotations

import ast
from pathlib import Path

from asyncvet.cfg import build_cfg
from asyncvet.concurrency_rules import (
    V060_RULE_SPECS,
    collect_v060_raw_diagnostics,
    evaluate_av020,
    evaluate_av021,
    evaluate_av022,
    evaluate_v060_interprocedural,
    evaluate_v060_intra_module,
    evaluate_v060_module,
    has_v060_rule_hints,
)
from asyncvet.config import AsyncVetConfig
from asyncvet.indexer import ModuleInfo, ProjectIndex, index_project
from asyncvet.models import Category, Diagnostic, RawIntraDiagnostic, Severity


def _index_files(tmp_path: Path, files: dict[str, str]) -> ProjectIndex:
    paths: list[Path] = []
    for rel, code in files.items():
        fpath = tmp_path / rel
        fpath.parent.mkdir(parents=True, exist_ok=True)
        fpath.write_text(code, encoding="utf-8")
        paths.append(fpath)
    return index_project(paths, tmp_path, AsyncVetConfig())


def _eval_code(
    tmp_path: Path,
    code: str,
    *,
    filename: str = "sample.py",
    config: AsyncVetConfig | None = None,
    av005_reported_lines: set[int] | frozenset[int] = frozenset(),
    av001_reported_lines: set[int] | frozenset[int] = frozenset(),
    max_depth: int | None = None,
) -> list[Diagnostic]:
    index = _index_files(tmp_path, {filename: code})
    mod = next(iter(index.modules.values()))
    return evaluate_v060_module(
        mod,
        index,
        config,
        av005_reported_lines=av005_reported_lines,
        av001_reported_lines=av001_reported_lines,
        max_depth=max_depth,
    )


def _eval_multi(
    tmp_path: Path,
    files: dict[str, str],
    *,
    target_rel: str = "sample.py",
    config: AsyncVetConfig | None = None,
    max_depth: int | None = None,
) -> list[Diagnostic]:
    index = _index_files(tmp_path, files)
    mod: ModuleInfo | None = None
    for m in index.modules.values():
        if m.rel_posix == target_rel:
            mod = m
            break
    assert mod is not None
    return evaluate_v060_module(mod, index, config, max_depth=max_depth)


def _parse_fn(src: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return node
    raise AssertionError("No top-level function found")


def _by_rule(diags: list[Diagnostic], rule_id: str) -> list[Diagnostic]:
    return [d for d in diags if d.rule_id == rule_id]


# ---------------------------------------------------------------------------
# Metadata & fast pre-gating hints
# ---------------------------------------------------------------------------


def test_v060_rule_specs_metadata_and_av014_reserved() -> None:
    ids = [spec.id for spec in V060_RULE_SPECS]
    assert ids == ["AV020", "AV021", "AV022"]
    assert "AV014" not in ids

    spec_map = {spec.id: spec for spec in V060_RULE_SPECS}

    av020 = spec_map["AV020"]
    assert av020.name == "fire-and-forget-task"
    assert av020.severity is Severity.WARNING
    assert av020.category is Category.TASK_LIFECYCLE
    assert av020.summary and av020.explanation and av020.bad_example and av020.good_example

    av021 = spec_map["AV021"]
    assert av021.name == "sync-context-manager-in-async"
    assert av021.severity is Severity.WARNING
    assert av021.category is Category.BLOCKING_IO
    assert av021.summary and av021.explanation and av021.bad_example and av021.good_example

    av022 = spec_map["AV022"]
    assert av022.name == "async-lock-reentrant-deadlock"
    assert av022.severity is Severity.ERROR
    assert av022.category is Category.CONCURRENCY
    assert av022.summary and av022.explanation and av022.bad_example and av022.good_example


def test_has_v060_rule_hints_and_nested_isolation() -> None:
    assert has_v060_rule_hints(_parse_fn("def f() -> int:\n    return 1\n")) == (
        False,
        False,
        False,
    )
    assert has_v060_rule_hints(_parse_fn("async def f() -> int:\n    return 1\n")) == (
        False,
        False,
        False,
    )
    assert has_v060_rule_hints(
        _parse_fn("def f() -> None:\n    asyncio.create_task(work())\n")
    ) == (True, False, False)
    assert has_v060_rule_hints(
        _parse_fn("def f() -> None:\n    with open('x'):\n        pass\n")
    ) == (False, False, False)
    assert has_v060_rule_hints(
        _parse_fn("async def f() -> None:\n    with open('x'):\n        pass\n")
    ) == (False, True, False)
    assert has_v060_rule_hints(
        _parse_fn("async def f(self) -> None:\n    async with self._lock:\n        pass\n")
    ) == (False, False, True)
    assert has_v060_rule_hints(
        _parse_fn("async def f(self) -> None:\n    await self._lock.acquire()\n")
    ) == (False, False, True)

    # Nested scopes must not leak hints into outer function.
    outer = _parse_fn(
        "async def outer() -> None:\n"
        "    def inner_sync() -> None:\n"
        "        asyncio.create_task(work())\n"
        "        with open('a'):\n"
        "            pass\n"
        "    async def inner_async(self) -> None:\n"
        "        async with self._lock:\n"
        "            pass\n"
    )
    assert has_v060_rule_hints(outer) == (False, False, False)


# ---------------------------------------------------------------------------
# AV020: fire-and-forget-task
# ---------------------------------------------------------------------------


def test_av020_flags_bare_and_unretained_tasks_in_async_and_sync(tmp_path: Path) -> None:
    code = """
import asyncio
import asyncio as aio
from asyncio import create_task as spawn
import logging

logger = logging.getLogger(__name__)

async def work() -> None:
    await asyncio.sleep(0)

class Dispatcher:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def bad_async(self, loop: asyncio.AbstractEventLoop) -> None:
        asyncio.create_task(work())
        aio.create_task(work())
        spawn(work())
        loop.create_task(work())
        asyncio.get_running_loop().create_task(work())
        self._loop.create_task(work())

        t1 = asyncio.create_task(work())
        logger.info("started %s", t1)

        t2: asyncio.Task[None] = asyncio.create_task(work())
        _ = t2

        if (t3 := asyncio.create_task(work())):
            print(t3)

    def bad_sync(self, flag: bool) -> None:
        asyncio.create_task(work())
        t_sync = asyncio.get_running_loop().create_task(work())
        if flag:
            print(t_sync)
"""
    diags = _by_rule(_eval_code(tmp_path, code), "AV020")
    lines = [d.location.line for d in diags]
    assert lines == [17, 18, 19, 20, 21, 22, 24, 27, 30, 34, 35]


def test_av020_cfg_partial_branches_loops_and_dead_containers(tmp_path: Path) -> None:
    code = """
import asyncio

async def work(i: int = 0) -> None:
    await asyncio.sleep(0)

async def partial_branch(cond: bool) -> None:
    t = asyncio.create_task(work())
    if cond:
        await t

async def early_return(cond: bool) -> None:
    t = asyncio.create_task(work())
    if cond:
        return
    await t

async def partial_callback(cond: bool) -> None:
    t = asyncio.create_task(work())
    if cond:
        t.add_done_callback(lambda _t: None)

async def loop_overwrite() -> None:
    for i in range(3):
        t = asyncio.create_task(work(i))
    await t

async def sequential_overwrite() -> None:
    t = asyncio.create_task(work(1))
    t = asyncio.create_task(work(2))
    await t

async def dead_container() -> None:
    tasks: list[asyncio.Task[None]] = []
    t = asyncio.create_task(work())
    tasks.append(t)
"""
    diags = _by_rule(_eval_code(tmp_path, code), "AV020")
    assert [d.location.line for d in diags] == [8, 13, 19, 25, 29, 35]


def test_av020_zero_false_positives(tmp_path: Path) -> None:
    code = """
import asyncio
from typing import Any

GLOBAL_TASKS: set[asyncio.Task[None]] = set()
GLOBAL_TASK: asyncio.Task[None] | None = None

class JiraClient:
    def create_task(self, title: str) -> str:
        return title

async def work() -> None:
    await asyncio.sleep(0)

class SafeManager:
    def __init__(self, jira: JiraClient, tg: Any) -> None:
        self.jira = jira
        self.tasks: set[asyncio.Task[None]] = set()
        self.latest: asyncio.Task[None] | None = None
        self._by_key: dict[str, asyncio.Task[None]] = {}
        self._tg: asyncio.TaskGroup | None = None

    async def safe_taskgroup_and_custom(
        self,
        tg: asyncio.TaskGroup,
        anyio_tg: Any,
        custom: JiraClient,
    ) -> None:
        async with asyncio.TaskGroup() as local_tg:
            local_tg.create_task(work())
        tg.create_task(work())
        if self._tg is not None:
            self._tg.create_task(work())
        anyio_tg.start_soon(work)
        self.jira.create_task("ticket")
        custom.create_task("ticket")

    async def safe_inline_retentions(self) -> list[asyncio.Task[None]]:
        _a = [asyncio.create_task(work())]
        _b = {"k": asyncio.create_task(work())}
        await asyncio.gather(asyncio.create_task(work()))
        self.latest = asyncio.create_task(work())
        self.tasks.add(asyncio.create_task(work()))
        return [asyncio.create_task(work())]

    async def safe_return_single(self) -> asyncio.Task[None]:
        return asyncio.create_task(work())

    async def safe_yield(self):
        yield asyncio.create_task(work())

    async def safe_local_retentions(self, cond: bool, key: str) -> None:
        t1 = asyncio.create_task(work())
        await t1

        t2 = asyncio.create_task(work())
        if cond:
            await t2
        else:
            self.tasks.add(t2)

        t3 = asyncio.create_task(work())
        t3.add_done_callback(lambda _t: None)

        t4 = asyncio.create_task(work())
        self._by_key[key] = t4

        t5 = asyncio.create_task(work())
        GLOBAL_TASKS.add(t5)

        global GLOBAL_TASK
        t6 = asyncio.create_task(work())
        GLOBAL_TASK = t6

        t7 = asyncio.create_task(work())
        await asyncio.wait_for(t7, timeout=1.0)

        t8 = asyncio.create_task(work())
        await asyncio.shield(t8)

        t9 = asyncio.create_task(work())
        await asyncio.wait([t9])

        t10 = asyncio.create_task(work())
        for done in asyncio.as_completed([t10]):
            await done

        t_alias = asyncio.create_task(work())
        t_alias2 = t_alias
        await t_alias2

        for _ in range(2):
            t_in_loop = asyncio.create_task(work())
            await t_in_loop

        local_list: list[asyncio.Task[None]] = []
        t11 = asyncio.create_task(work())
        local_list.append(t11)
        await t11

        outer_list: list[asyncio.Task[None]] = []

        async def _inner_capture() -> None:
            sib = asyncio.create_task(work())
            outer_list.append(sib)

        await _inner_capture()

        loop_tasks: list[asyncio.Task[None]] = []
        for _ in range(3):
            lt = asyncio.create_task(work())
            loop_tasks.append(lt)
        await asyncio.gather(*loop_tasks)

    def safe_sync_retentions(self) -> asyncio.Task[None]:
        self.latest = asyncio.create_task(work())
        t = asyncio.create_task(work())
        self.tasks.add(t)
        return asyncio.create_task(work())
"""
    diags = _by_rule(_eval_code(tmp_path, code), "AV020")
    assert diags == []


def test_av020_av005_dedup_parameter_respects_standalone_and_sync_and_cfg(tmp_path: Path) -> None:
    code = """
import asyncio

async def work() -> None:
    await asyncio.sleep(0)

async def async_fn(cond: bool) -> None:
    asyncio.create_task(work())
    t = asyncio.create_task(work())
    if cond:
        await t

def sync_fn() -> None:
    asyncio.create_task(work())
"""
    # Standalone / --select AV020: all 3 are reported.
    all_diags = _by_rule(_eval_code(tmp_path, code), "AV020")
    assert [d.location.line for d in all_diags] == [8, 9, 14]

    # When AV005 already reported line 8 (bare async create_task), AV020 skips line 8
    # while still catching CFG partial branch (line 9) and sync def (line 14).
    dedup_diags = _by_rule(_eval_code(tmp_path, code, av005_reported_lines={8}), "AV020")
    assert [d.location.line for d in dedup_diags] == [9, 14]


# ---------------------------------------------------------------------------
# AV021: sync-context-manager-in-async
# ---------------------------------------------------------------------------


def test_av021_flags_all_blocking_sync_cms_and_aliases(tmp_path: Path) -> None:
    code = """
import contextlib
import io
from pathlib import Path
from pathlib import Path as P
import socket
import sqlite3
from sqlite3 import connect as db_connect
import subprocess
import urllib.request
from urllib.request import urlopen as uopen
import httpx
import httpx as hx
import requests
from requests import Session as ReqSession

async def bad_cms(url: str, path: Path) -> None:
    with open("a.txt", encoding="utf-8") as f:
        _ = f.read()
    with io.open("b.txt", encoding="utf-8") as f:
        _ = f.read()
    with path.open("r") as f:
        _ = f.read()
    with P("c.txt").open("r") as f:
        _ = f.read()
    with (path / "sub.txt").open("r") as f:
        _ = f.read()
    with sqlite3.connect(":memory:") as conn:
        _ = conn
    with db_connect(":memory:") as conn:
        _ = conn
    with requests.Session() as sess:
        _ = sess
    with ReqSession() as sess:
        _ = sess
    with httpx.Client() as client:
        _ = client
    with hx.Client() as client:
        _ = client
    with urllib.request.urlopen(url) as resp:
        _ = resp
    with uopen(url) as resp:
        _ = resp
    with subprocess.Popen(["echo", "hi"]) as proc:
        _ = proc
    with socket.socket() as sock:
        _ = sock
    with socket.create_connection(("localhost", 80)) as sock:
        _ = sock
    with contextlib.closing(uopen(url)) as resp:
        _ = resp

    # Local variable aliases
    s_alias = requests.Session()
    with s_alias:
        pass
    f_alias = open("d.txt", encoding="utf-8")
    with f_alias:
        pass
"""
    diags = _by_rule(_eval_code(tmp_path, code), "AV021")
    assert [d.location.line for d in diags] == [
        18,
        20,
        22,
        24,
        26,
        28,
        30,
        32,
        34,
        36,
        38,
        40,
        42,
        44,
        46,
        48,
        50,
        55,
        58,
    ]


def test_av021_zero_false_positives_and_av001_dedup(tmp_path: Path) -> None:
    code = """
import contextlib
import decimal
import io
from unittest import mock
import warnings
import httpx
import pytest
import requests

async def safe_cms() -> None:
    with contextlib.suppress(ValueError):
        pass
    with contextlib.nullcontext():
        pass
    with contextlib.redirect_stdout(io.StringIO()):
        pass
    with contextlib.closing(io.StringIO()):
        pass
    with decimal.localcontext():
        pass
    with warnings.catch_warnings():
        pass
    with mock.patch("builtins.print"):
        pass
    with pytest.raises(RuntimeError):
        raise RuntimeError("ok")

    # Reassigned before `with`: must not false-positive
    s = requests.Session()
    s = contextlib.nullcontext()
    with s:
        pass

    async with httpx.AsyncClient() as client:
        _ = client

def sync_function() -> None:
    with open("sync.txt", encoding="utf-8") as f:
        _ = f.read()
    with requests.Session() as s:
        _ = s

async def outer_with_nested_sync() -> None:
    def inner_sync() -> None:
        with open("inner.txt", encoding="utf-8") as f:
            _ = f.read()
    _ = inner_sync
"""
    assert _by_rule(_eval_code(tmp_path, code), "AV021") == []

    # Test AV001 deduplication behavior:
    dedup_code = """
import requests

async def mixed() -> None:
    with open("a.txt", encoding="utf-8") as f:  # line 5: covered by AV001
        _ = f.read()
    with requests.Session() as s:  # line 7: NOT covered by AV001 -> AV021 fires
        _ = s
    handle = open("b.txt", encoding="utf-8")  # line 9: AV001 covers open()
    with handle:  # line 10: pre-opened handle -> AV021 fires
        _ = handle.read()
"""
    standalone = _by_rule(_eval_code(tmp_path, dedup_code), "AV021")
    assert [d.location.line for d in standalone] == [5, 7, 10]

    deduped = _by_rule(
        _eval_code(tmp_path, dedup_code, av001_reported_lines={5, 9}),
        "AV021",
    )
    assert [d.location.line for d in deduped] == [7, 10]


# ---------------------------------------------------------------------------
# AV022: async-lock-reentrant-deadlock (intra-procedural & inter-procedural)
# ---------------------------------------------------------------------------


def test_av022_intra_procedural_reentrant_locks(tmp_path: Path) -> None:
    code = """
import asyncio
import anyio
import trio

class Store:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._anyio_lock = anyio.Lock()

    async def nested_self_lock(self) -> None:
        async with self._lock:
            async with self._lock:
                pass

    async def nested_acquire_inside_with(self) -> None:
        async with self._anyio_lock:
            await self._anyio_lock.acquire()

    async def double_manual_acquire(self) -> None:
        await self._lock.acquire()
        await self._lock.acquire()

    async def manual_then_with(self, cond: bool) -> None:
        if cond:
            await self._lock.acquire()
        async with self._lock:
            pass

    async def nested_try_inside_with(self) -> None:
        async with self._lock:
            try:
                await asyncio.sleep(0)
            except RuntimeError:
                async with self._lock:
                    pass

async def local_trio_lock() -> None:
    lock = trio.Lock()
    async with lock:
        async with lock:
            pass
"""
    diags = _by_rule(_eval_code(tmp_path, code), "AV022")
    assert [d.location.line for d in diags] == [13, 18, 22, 27, 35, 41]
    assert all(d.severity is Severity.ERROR for d in diags)


def test_av022_interprocedural_call_chain_and_hierarchy(tmp_path: Path) -> None:
    files = {
        "base.py": """
import asyncio

class BaseStore:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()

    async def base_acquire(self) -> None:
        async with self._lock:
            pass
""",
        "child.py": """
import asyncio
from base import BaseStore

class ChildStore(BaseStore):
    async def outer(self) -> None:
        async with self._lock:
            await self.inner()

    async def inner(self) -> None:
        async with self._lock:
            pass

    async def outer_multi_hop(self) -> None:
        await self._lock.acquire()
        try:
            await self.mid()
        finally:
            self._lock.release()

    async def mid(self) -> None:
        await self.inner()

    async def call_inherited(self) -> None:
        async with self._lock:
            await self.base_acquire()

    async def call_super(self) -> None:
        async with self._lock:
            await super().base_acquire()

    async def safe_override(self) -> None:
        async with self._lock:
            await self.conditional_reacquire(True)

    async def wait_for_reacquire(self) -> None:
        async with self._lock:
            await asyncio.wait_for(self.inner(), timeout=1.0)

    async def self_recursive(self, n: int) -> None:
        if n <= 0:
            return
        async with self._lock:
            await self.self_recursive(n - 1)

    async def conditional_reacquire(self, flag: bool) -> None:
        if flag:
            async with self._lock:
                pass
""",
    }
    diags = _by_rule(_eval_multi(tmp_path, files, target_rel="child.py"), "AV022")
    assert [d.location.line for d in diags] == [8, 17, 26, 30, 34, 38, 44]

    # Check exact call_chain structure on 1-hop and 2-hop chains
    d_one = diags[0]
    assert len(d_one.call_chain) == 2
    assert d_one.call_chain[0].symbol == "child.ChildStore.outer"
    assert "[holds self._lock]" in d_one.call_chain[0].expression
    assert d_one.call_chain[1].symbol == "child.ChildStore.inner"
    assert "[re-acquires self._lock]" in d_one.call_chain[1].expression

    d_two = diags[1]
    assert len(d_two.call_chain) == 3
    assert [h.symbol for h in d_two.call_chain] == [
        "child.ChildStore.outer_multi_hop",
        "child.ChildStore.mid",
        "child.ChildStore.inner",
    ]
    assert "[holds self._lock]" in d_two.call_chain[0].expression
    assert "[re-acquires self._lock]" in d_two.call_chain[-1].expression

    # Cross-file inherited method hop
    d_inh = diags[2]
    assert [h.symbol for h in d_inh.call_chain] == [
        "child.ChildStore.call_inherited",
        "base.BaseStore.base_acquire",
    ]


def test_av022_interprocedural_max_depth_and_cycle_safety(tmp_path: Path) -> None:
    code = """
import asyncio

class DeepStore:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()

    async def entry(self) -> None:
        async with self._lock:
            await self.step1()

    async def step1(self) -> None:
        await self.step2()

    async def step2(self) -> None:
        await self.step3()

    async def step3(self) -> None:
        await self.step4()

    async def step4(self) -> None:
        await self.step5()

    async def step5(self) -> None:
        async with self._lock:
            pass

    async def cyc_entry(self) -> None:
        async with self._lock:
            await self.cyc_a()

    async def cyc_a(self) -> None:
        await self.cyc_b()

    async def cyc_b(self) -> None:
        await self.cyc_a()
"""
    # Default max_depth=4: entry -> step1 -> step2 -> step3 -> step4 -> step5 is depth 5 -> skipped!
    # Also cyc_a <-> cyc_b terminates cleanly with no infinite recursion.
    diags_d4 = _by_rule(_eval_code(tmp_path, code), "AV022")
    assert diags_d4 == []

    # With max_depth=5: depth-5 chain IS caught!
    diags_d5 = _by_rule(_eval_code(tmp_path, code, max_depth=5), "AV022")
    assert [d.location.line for d in diags_d5] == [10]
    assert len(diags_d5[0].call_chain) == 6

    # Via AsyncVetConfig(max_depth=5)
    diags_cfg = _by_rule(
        _eval_code(tmp_path, code, config=AsyncVetConfig(max_depth=5)),
        "AV022",
    )
    assert [d.location.line for d in diags_cfg] == [10]


def test_av022_zero_false_positives(tmp_path: Path) -> None:
    code = """
import asyncio
import contextlib
import anyio
import trio

class SafeConcurrency:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._read_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._sem = asyncio.Semaphore(2)
        self._bsem = asyncio.BoundedSemaphore(2)
        self._cond = asyncio.Condition()
        # Even if named `_lock`, typed Semaphore/Condition must NOT be flagged!
        self._typed_sem_lock = asyncio.Semaphore(3)
        self._anyio_lim = anyio.CapacityLimiter(4)
        self._trio_cond = trio.Condition()
        self._locks: dict[str, asyncio.Lock] = {}

    async def safe_semaphores_and_conditions(self) -> None:
        async with self._sem:
            async with self._sem:
                pass
        async with self._bsem:
            async with self._bsem:
                pass
        async with self._cond:
            async with self._cond:
                pass
        async with self._typed_sem_lock:
            async with self._typed_sem_lock:
                pass
        async with self._anyio_lim:
            async with self._anyio_lim:
                pass
        async with self._trio_cond:
            async with self._trio_cond:
                pass
        async with contextlib.AsyncExitStack() as stack:
            async with stack:
                pass

    async def safe_distinct_locks(self) -> None:
        async with self._read_lock:
            async with self._write_lock:
                pass
        async with self._locks["a"]:
            async with self._locks["b"]:
                pass

    async def safe_sequential_and_branch_locks(self, cond: bool) -> None:
        async with self._lock:
            await asyncio.sleep(0)
        async with self._lock:
            await asyncio.sleep(0)

        await self._lock.acquire()
        self._lock.release()
        await self._lock.acquire()
        self._lock.release()

        if cond:
            async with self._lock:
                pass
        else:
            async with self._lock:
                pass

    async def safe_try_except_unwind(self) -> None:
        try:
            async with self._lock:
                await asyncio.sleep(0)
        except RuntimeError:
            async with self._lock:
                await asyncio.sleep(0)

    async def safe_release_before_call(self) -> None:
        async with self._lock:
            await asyncio.sleep(0)
        await self.inner()

        await self._lock.acquire()
        self._lock.release()
        await self.inner()

    async def safe_other_instance(self, other: "SafeConcurrency") -> None:
        async with self._lock:
            await other.inner()

    async def safe_locked_guard(self) -> None:
        async with self._lock:
            await self.guarded_inner()

    async def guarded_inner(self) -> None:
        if not self._lock.locked():
            async with self._lock:
                pass

    async def inner(self) -> None:
        async with self._lock:
            pass
"""
    diags = _by_rule(_eval_code(tmp_path, code), "AV022")
    assert diags == []


# ---------------------------------------------------------------------------
# Suppressions, config filters, and direct evaluation entrypoints
# ---------------------------------------------------------------------------


def test_v060_suppressions_config_filters_and_direct_entrypoints(tmp_path: Path) -> None:
    code = """
import asyncio
import requests

class Service:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()

    async def work(self) -> None:
        asyncio.create_task(asyncio.sleep(0))  # asyncvet: ignore[AV020]
        with requests.Session() as s:  # asyncvet: ignore[AV021]
            _ = s
        async with self._lock:
            await self.inner()  # asyncvet: ignore[AV022]

    async def inner(self) -> None:
        async with self._lock:  # noqa: AV022
            async with self._lock:  # asyncvet: ignore
                pass
"""
    assert _eval_code(tmp_path, code) == []

    # Config select / ignore filtering
    unfiltered = """
import asyncio
import requests

class Service:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()

    async def work(self) -> None:
        asyncio.create_task(asyncio.sleep(0))
        with requests.Session() as s:
            _ = s
        async with self._lock:
            async with self._lock:
                pass
"""
    only_21 = _eval_code(tmp_path, unfiltered, config=AsyncVetConfig(select=("AV021",)))
    assert [d.rule_id for d in only_21] == ["AV021"]

    ignore_20 = _eval_code(tmp_path, unfiltered, config=AsyncVetConfig(ignore=("AV020",)))
    assert [d.rule_id for d in ignore_20] == ["AV021", "AV022"]

    # Direct per-rule evaluators + collect_v060_raw_diagnostics + evaluate_v060_intra_module
    index = _index_files(tmp_path, {"sample.py": unfiltered})
    mod = next(iter(index.modules.values()))
    work_fn = next(f for f in mod.functions if f.name == "work")
    assert isinstance(work_fn.node, ast.AsyncFunctionDef)
    cfg = build_cfg(work_fn.node)

    raw_items: list[RawIntraDiagnostic] = collect_v060_raw_diagnostics(
        work_fn.node, work_fn, cfg, mod, index, mod.rel_posix
    )
    assert [r.rule_id for r in raw_items] == ["AV020", "AV021", "AV022"]
    assert [
        d.rule_id for d in evaluate_av020(work_fn.node, work_fn, cfg, mod, index, mod.rel_posix)
    ] == ["AV020"]
    assert [
        d.rule_id for d in evaluate_av021(work_fn.node, work_fn, mod, index, mod.rel_posix)
    ] == ["AV021"]
    assert [
        d.rule_id for d in evaluate_av022(work_fn.node, work_fn, cfg, mod, index, mod.rel_posix)
    ] == ["AV022"]
    assert [d.rule_id for d in evaluate_v060_intra_module(mod, index)] == [
        "AV020",
        "AV021",
        "AV022",
    ]
    assert evaluate_v060_interprocedural(index) == []


def test_av020_corpus_driven_root_cause_patterns(tmp_path: Path) -> None:
    code = """
import asyncio
from dataclasses import dataclass

@dataclass
class Box:
    task: asyncio.Task[None]

async def job() -> None:
    await asyncio.sleep(0)

class Manager:
    def __init__(self) -> None:
        self._writer: asyncio.Task[None] | None = None
        self._ping_task: asyncio.Task[None] | None = None
        self._started: set[Box] = set()
        self.next_task: asyncio.Task[None] | None = None

    def _done_cb(self, t: asyncio.Task[None]) -> None:
        _ = t

    async def chained_attr_assign(self) -> None:
        self.next_task = next_task = asyncio.create_task(job())
        await asyncio.wait((next_task,))

    async def done_fast_path_else_store(self) -> None:
        task = asyncio.create_task(job())
        if task.done():
            task = None
        else:
            self._writer = task

    async def not_done_cb_and_else_done(self) -> None:
        ping_task = asyncio.create_task(job())
        if not ping_task.done():
            self._ping_task = ping_task
            ping_task.add_done_callback(self._done_cb)
        else:
            self._done_cb(ping_task)

    def run_until_complete_sync(self, loop: asyncio.AbstractEventLoop) -> None:
        main_task = loop.create_task(job())
        loop.run_until_complete(main_task)

    def while_not_done_drive_sync(self, loop: asyncio.AbstractEventLoop) -> None:
        waiter = loop.create_task(job())
        while not waiter.done():
            loop.run_until_complete(waiter)

    def wrapper_stored_on_self(self, loop: asyncio.AbstractEventLoop) -> None:
        t = loop.create_task(job())
        work = Box(task=t)
        self._started.add(work)

    def dead_wrapper_still_flags(self, loop: asyncio.AbstractEventLoop) -> None:
        t = loop.create_task(job())
        dead = Box(task=t)
        _ = dead
"""
    diags = _by_rule(_eval_code(tmp_path, code), "AV020")
    assert [d.location.line for d in diags] == [56]
