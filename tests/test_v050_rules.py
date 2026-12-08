"""Comprehensive tests for asyncvet v0.5.0 CFG dataflow rules (`AV018`, `AV019`)."""

from __future__ import annotations

import ast
from pathlib import Path

from asyncvet.cfg import build_cfg
from asyncvet.config import AsyncVetConfig
from asyncvet.dataflow import (
    V050_RULE_SPECS,
    collect_v050_raw_diagnostics,
    evaluate_av018,
    evaluate_av019,
    has_v050_rule_hints,
)
from asyncvet.indexer import FunctionInfo, ModuleInfo, ProjectIndex, index_project
from asyncvet.models import Category, Diagnostic, RawIntraDiagnostic, Severity


def _index_files(
    tmp_path: Path,
    files: dict[str, str],
) -> ProjectIndex:
    paths: list[Path] = []
    for rel, code in files.items():
        fpath = tmp_path / rel
        fpath.parent.mkdir(parents=True, exist_ok=True)
        fpath.write_text(code, encoding="utf-8")
        paths.append(fpath)
    return index_project(paths, tmp_path, AsyncVetConfig())


def _eval_module_av018(
    tmp_path: Path,
    code: str,
    *,
    filename: str = "sample.py",
    pass_project_index: bool = True,
) -> list[Diagnostic]:
    index = _index_files(tmp_path, {filename: code})
    mod = next(iter(index.modules.values()))
    out: list[Diagnostic] = []
    for fn in mod.functions:
        if isinstance(fn.node, ast.AsyncFunctionDef):
            cfg = build_cfg(fn.node)
            out.extend(
                evaluate_av018(
                    fn.node,
                    fn,
                    cfg,
                    mod,
                    index if pass_project_index else None,
                    mod.rel_posix,
                )
            )
    return out


def _eval_module_av019(
    tmp_path: Path,
    files: dict[str, str],
    *,
    target_rel: str = "sample.py",
    pass_project_index: bool = True,
) -> list[Diagnostic]:
    index = _index_files(tmp_path, files)
    mod: ModuleInfo | None = None
    for m in index.modules.values():
        if m.rel_posix == target_rel:
            mod = m
            break
    assert mod is not None, f"Module {target_rel!r} not found in index"
    out: list[Diagnostic] = []
    for fn in mod.functions:
        if isinstance(fn.node, ast.AsyncFunctionDef):
            cfg = build_cfg(fn.node)
            out.extend(
                evaluate_av019(
                    fn.node,
                    fn,
                    cfg,
                    mod,
                    index if pass_project_index else None,
                    mod.rel_posix,
                )
            )
    return out


def _eval_raw(tmp_path: Path, code: str) -> list[RawIntraDiagnostic]:
    index = _index_files(tmp_path, {"sample.py": code})
    mod = next(iter(index.modules.values()))
    out: list[RawIntraDiagnostic] = []
    for fn in mod.functions:
        if isinstance(fn.node, ast.AsyncFunctionDef):
            cfg = build_cfg(fn.node)
            out.extend(collect_v050_raw_diagnostics(fn.node, fn, cfg, mod, index, mod.rel_posix))
    return out


def _parse_async_fn(src: str) -> ast.AsyncFunctionDef:
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef):
            return node
    raise AssertionError("No top-level AsyncFunctionDef found")


def _fn_names(diags: list[Diagnostic]) -> list[str]:
    return [d.enclosing_qualname.rsplit(".", maxsplit=1)[-1] for d in diags]


# ---------------------------------------------------------------------------
# Metadata & pre-gating hints
# ---------------------------------------------------------------------------


def test_v050_rule_specs_metadata_and_av014_reserved() -> None:
    ids = [spec.id for spec in V050_RULE_SPECS]
    assert ids == ["AV018", "AV019"]
    assert "AV014" not in ids

    spec_map = {spec.id: spec for spec in V050_RULE_SPECS}
    av018 = spec_map["AV018"]
    assert av018.name == "shared-state-race-across-await"
    assert av018.severity is Severity.WARNING
    assert av018.category is Category.CONCURRENCY
    assert av018.summary and av018.explanation and av018.bad_example and av018.good_example

    av019 = spec_map["AV019"]
    assert av019.name == "unclosed-async-generator"
    assert av019.severity is Severity.WARNING
    assert av019.category is Category.TASK_LIFECYCLE
    assert av019.summary and av019.explanation and av019.bad_example and av019.good_example


def test_has_v050_rule_hints_fast_gating_and_nested_isolation() -> None:
    fn_plain = _parse_async_fn("async def f(x: int) -> int:\n    return x + 1\n")
    assert has_v050_rule_hints(fn_plain) == (False, False)

    fn_self_no_await = _parse_async_fn(
        "async def f(self) -> None:\n    cur = self._count\n    self._count = cur + 1\n"
    )
    assert has_v050_rule_hints(fn_self_no_await) == (False, False)

    fn_await_no_self = _parse_async_fn("async def f() -> None:\n    await io()\n")
    assert has_v050_rule_hints(fn_await_no_self) == (False, False)

    fn_av018_await = _parse_async_fn(
        "async def f(self) -> None:\n    cur = self._count\n    await io()\n"
    )
    assert has_v050_rule_hints(fn_av018_await) == (True, False)

    fn_av018_async_with = _parse_async_fn(
        "async def f(self) -> None:\n    async with cm():\n        self._count = 1\n"
    )
    assert has_v050_rule_hints(fn_av018_async_with) == (True, False)

    fn_av018_async_for = _parse_async_fn(
        "async def f(self, s) -> None:\n    async for x in s:\n        self._last = x\n"
    )
    assert has_v050_rule_hints(fn_av018_async_for) == (True, False)

    fn_av019_anext = _parse_async_fn(
        "async def f() -> None:\n    g = make_gen()\n    await anext(g)\n"
    )
    assert has_v050_rule_hints(fn_av019_anext) == (False, True)

    fn_av019_dunder = _parse_async_fn(
        "async def f() -> None:\n    g = make_gen()\n    await g.__anext__()\n"
    )
    assert has_v050_rule_hints(fn_av019_dunder) == (False, True)

    fn_av019_asend = _parse_async_fn(
        "async def f() -> None:\n    g = make_gen()\n    await g.asend(1)\n"
    )
    assert has_v050_rule_hints(fn_av019_asend) == (False, True)

    fn_both = _parse_async_fn(
        "async def f(self) -> None:\n    g = self._stream()\n    self._count += await anext(g)\n"
    )
    assert has_v050_rule_hints(fn_both) == (True, True)

    # Nested scopes must not leak hints into the outer function.
    fn_nested_only = _parse_async_fn(
        "async def outer() -> None:\n"
        "    async def inner(self) -> None:\n"
        "        cur = self._count\n"
        "        await anext(gen)\n"
        "        self._count = cur + 1\n"
        "    class Nested:\n"
        "        async def m(self) -> None:\n"
        "            self._x += await anext(gen)\n"
    )
    assert has_v050_rule_hints(fn_nested_only) == (False, False)


# ---------------------------------------------------------------------------
# AV018: Positive cases (Case 1, Case 2, Case 3)
# ---------------------------------------------------------------------------


def test_av018_flags_case1_stale_local_read_modify_write(tmp_path: Path) -> None:
    diags = _eval_module_av018(
        tmp_path,
        """
import asyncio

class State:
    def __init__(self) -> None:
        self._count = 0
        self._cache: dict[str, int] = {}
        self._items: list[int] = []
        self._lock = asyncio.Lock()

    async def bad_counter(self) -> None:
        cur = self._count
        await asyncio.sleep(0)
        self._count = cur + 1

    async def bad_cache_get(self, k: str) -> None:
        val = self._cache.get(k, 0)
        await asyncio.sleep(0)
        self._cache[k] = val + 1

    async def bad_list_unpack(self, x: int) -> None:
        items = self._items
        await asyncio.sleep(0)
        self._items = [*items, x]

    async def bad_transitive_and_aug_local(self) -> None:
        cur = self._count
        await asyncio.sleep(0)
        cur += 1
        self._count = cur

    async def bad_conditional_await(self, flag: bool) -> None:
        cur = self._count
        if flag:
            await asyncio.sleep(0)
        self._count = cur + 1

    async def bad_lock_released_before_await(self) -> None:
        async with self._lock:
            cur = self._count
        await asyncio.sleep(0)
        self._count = cur + 1

    async def bad_manual_lock_released_before_await(self) -> None:
        await self._lock.acquire()
        cur = self._count
        self._lock.release()
        await asyncio.sleep(0)
        self._count = cur + 1

    async def bad_inline_rhs_read_before_await(self) -> None:
        self._count = self._count + await get_delta()

    async def bad_inline_bind_before_await(self) -> None:
        nxt = self._count + await get_delta()
        self._count = nxt

    async def bad_async_for_suspension(self, stream) -> None:
        cur = self._count
        async for _ in stream:
            pass
        self._count = cur + 1

    async def bad_non_lock_async_with(self, session) -> None:
        cur = self._count
        async with session.get("https://example.com"):
            self._count = cur + 1
""",
    )
    assert [d.rule_id for d in diags] == ["AV018"] * 11
    assert set(_fn_names(diags)) == {
        "bad_counter",
        "bad_cache_get",
        "bad_list_unpack",
        "bad_transitive_and_aug_local",
        "bad_conditional_await",
        "bad_lock_released_before_await",
        "bad_manual_lock_released_before_await",
        "bad_inline_rhs_read_before_await",
        "bad_inline_bind_before_await",
        "bad_async_for_suspension",
        "bad_non_lock_async_with",
    }
    assert all(d.severity is Severity.WARNING for d in diags)
    assert all(d.category is Category.CONCURRENCY for d in diags)
    assert all(d.fingerprint for d in diags)


def test_av018_flags_case2_check_then_act_container_guards(tmp_path: Path) -> None:
    diags = _eval_module_av018(
        tmp_path,
        """
import asyncio

class Cache:
    def __init__(self) -> None:
        self._cache: dict[str, int] = {}
        self._items: dict[str, int] = {}
        self._seen: set[str] = set()

    async def bad_not_in_assign(self, k: str) -> None:
        if k not in self._cache:
            val = await fetch(k)
            self._cache[k] = val

    async def bad_not_in_inline_await(self, k: str) -> None:
        if k not in self._cache:
            self._cache[k] = await fetch(k)

    async def bad_in_del(self, k: str) -> None:
        if k in self._items:
            await asyncio.sleep(0)
            del self._items[k]

    async def bad_in_pop(self, k: str) -> None:
        if k in self._items:
            await asyncio.sleep(0)
            self._items.pop(k)

    async def bad_not_in_set_add(self, k: str) -> None:
        if k not in self._seen:
            await asyncio.sleep(0)
            self._seen.add(k)

    async def bad_early_return_guard(self, k: str) -> int:
        if k in self._cache:
            return self._cache[k]
        val = await fetch(k)
        self._cache[k] = val
        return val
""",
    )
    assert [d.rule_id for d in diags] == ["AV018"] * 6
    assert set(_fn_names(diags)) == {
        "bad_not_in_assign",
        "bad_not_in_inline_await",
        "bad_in_del",
        "bad_in_pop",
        "bad_not_in_set_add",
        "bad_early_return_guard",
    }


def test_av018_flags_case3_augassign_with_await_rhs(tmp_path: Path) -> None:
    diags = _eval_module_av018(
        tmp_path,
        """
class Metrics:
    def __init__(self) -> None:
        self._count = 0
        self._buckets: dict[str, int] = {}
        self._items: list[int] = []

    async def bad_aug_attr(self) -> None:
        self._count += await get_delta()

    async def bad_aug_subscript(self, k: str) -> None:
        self._buckets[k] += await get_delta()

    async def bad_aug_list(self) -> None:
        self._items += await fetch_more()
""",
    )
    assert [d.rule_id for d in diags] == ["AV018"] * 3
    assert [d.symbol for d in diags] == ["self._count", "self._buckets", "self._items"]


# ---------------------------------------------------------------------------
# AV018: Zero-FP negative controls
# ---------------------------------------------------------------------------


def test_av018_zero_fp_locks_dcl_reread_lazy_init_and_state_machine(tmp_path: Path) -> None:
    diags = _eval_module_av018(
        tmp_path,
        """
import asyncio
from contextlib import AsyncExitStack
import anyio
import trio

class SafeService:
    def __init__(self) -> None:
        self._count = 0
        self._cache: dict[str, int] = {}
        self._items: dict[str, int] = {}
        self._lock = asyncio.Lock()
        self._sem = asyncio.Semaphore(1)
        self._bsem = asyncio.BoundedSemaphore(1)
        self._cond = asyncio.Condition()
        self._alock = anyio.Lock()
        self._tlock = trio.Lock()
        self._sync_thing: asyncio.Lock = asyncio.Lock()
        self._mutex = object()
        self._guard = object()
        self._limiter = object()
        self._gate = object()
        self._rwlock = object()
        self._rlock = object()
        self._critical = object()
        self._x: object | None = None
        self._ready = False
        self.state = "init"
        self._connected = False
        self._token = ""

    async def safe_asyncio_lock(self, k: str) -> None:
        async with self._lock:
            cur = self._count
            await asyncio.sleep(0)
            self._count = cur + 1
            self._count += await get_delta()
            if k not in self._cache:
                val = await fetch(k)
                self._cache[k] = val

    async def safe_other_locks(self, k: str) -> None:
        async with self._sem:
            self._count += await get_delta()
        async with self._bsem:
            self._count += await get_delta()
        async with self._cond:
            self._count += await get_delta()
        async with self._alock:
            self._count += await get_delta()
        async with self._tlock:
            self._count += await get_delta()
        async with self._sync_thing:
            self._count += await get_delta()
        async with self._mutex:
            self._count += await get_delta()
        async with self._guard:
            self._count += await get_delta()
        async with self._limiter:
            self._count += await get_delta()
        async with self._gate:
            self._count += await get_delta()
        async with self._rwlock:
            self._count += await get_delta()
        async with self._rlock:
            self._count += await get_delta()
        async with self._critical:
            self._count += await get_delta()

    async def safe_local_typed_lock(self) -> None:
        mu: anyio.Lock = anyio.Lock()
        async with mu:
            cur = self._count
            await asyncio.sleep(0)
            self._count = cur + 1

    async def safe_manual_acquire_release(self) -> None:
        await self._lock.acquire()
        try:
            cur = self._count
            await asyncio.sleep(0)
            self._count = cur + 1
        finally:
            self._lock.release()

    async def safe_exit_stack_lock(self) -> None:
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(self._lock)
            cur = self._count
            await asyncio.sleep(0)
            self._count = cur + 1

    async def safe_double_checked_locking(self, k: str) -> int:
        if k not in self._cache:
            async with self._lock:
                if k not in self._cache:
                    val = await fetch(k)
                    self._cache[k] = val
        return self._cache[k]

    async def safe_double_checked_locking_early_return(self, k: str) -> int:
        if k in self._cache:
            return self._cache[k]
        async with self._lock:
            if k in self._cache:
                return self._cache[k]
            val = await fetch(k)
            self._cache[k] = val
            return val

    async def safe_reread_after_await(self) -> None:
        cur = self._count
        await asyncio.sleep(0)
        cur = self._count
        self._count = cur + 1

    async def safe_reread_both_branches(self, flag: bool) -> None:
        cur = self._count
        await asyncio.sleep(0)
        if flag:
            cur = self._count
        else:
            cur = self._count
        self._count = cur + 1

    async def safe_rebind_constant(self) -> None:
        cur = self._count
        await asyncio.sleep(0)
        cur = 0
        self._count = cur + 1

    async def safe_state_machine_and_independent_writes(self) -> None:
        await connect()
        self.state = "ready"
        self._connected = True
        self._token = await refresh()
        tok = self._token
        new_tok = await refresh(tok)
        self._token = new_tok

    async def safe_lazy_init_none(self) -> object:
        if self._x is None:
            self._x = await init()
        return self._x

    async def safe_lazy_init_flag(self) -> None:
        if not self._ready:
            await init()
            self._ready = True

    async def safe_lazy_init_early_return(self) -> object:
        if self._x is not None:
            return self._x
        self._x = await init()
        return self._x

    async def safe_sync_before_and_after_await(self) -> None:
        cur = self._count
        self._count = cur + 1
        await asyncio.sleep(0)
        self._count += 1
        self._count = (await get_delta()) + self._count

    async def safe_unrelated_attr_and_key(self, k1: str, k2: str) -> None:
        other = self._count
        await asyncio.sleep(0)
        self._cache[k1] = other + 1
        if k1 not in self._cache:
            await asyncio.sleep(0)
            self._cache[k2] = 1

    async def safe_guard_exited_before_await(self, k: str) -> None:
        if k not in self._cache:
            log("miss")
        await asyncio.sleep(0)
        self._cache[k] = 1

    async def safe_finally_save_restore(self, temp: int) -> None:
        old = self._count
        self._count = temp
        try:
            await asyncio.sleep(0)
        finally:
            self._count = old

    async def safe_loop_atomic_before_await(self) -> None:
        for _ in range(3):
            cur = self._count
            self._count = cur + 1
            await asyncio.sleep(0)
""",
    )
    assert diags == [], f"Unexpected AV018 diagnostics: {diags}"


def test_av018_nested_scope_isolation_and_suppression(tmp_path: Path) -> None:
    code = """
import asyncio

class Box:
    def __init__(self) -> None:
        self._count = 0

    async def outer_clean(self) -> None:
        async def inner_racy() -> None:
            cur = self._count
            await asyncio.sleep(0)
            self._count = cur + 1
        await inner_racy()

    async def suppressed_race(self) -> None:
        cur = self._count
        await asyncio.sleep(0)
        self._count = cur + 1  # asyncvet: ignore[AV018]
"""
    diags = _eval_module_av018(tmp_path, code)
    # Only inner_racy should be reported; outer_clean has no race of its own, and suppressed_race
    # is ignored by evaluate_av018.
    assert len(diags) == 1
    assert diags[0].enclosing_qualname.endswith(".inner_racy")

    # Raw diagnostics remain unfiltered for cache replay in analyzer.py.
    raw = _eval_raw(tmp_path, code)
    assert len(raw) == 2
    assert {r.enclosing_qualname.rsplit(".", maxsplit=1)[-1] for r in raw} == {
        "inner_racy",
        "suppressed_race",
    }


def test_av018_works_without_project_index(tmp_path: Path) -> None:
    diags = _eval_module_av018(
        tmp_path,
        """
import asyncio

class Counter:
    async def inc(self) -> None:
        cur = self._count
        await asyncio.sleep(0)
        self._count = cur + 1
""",
        pass_project_index=False,
    )
    assert len(diags) == 1
    assert diags[0].rule_id == "AV018"
    assert diags[0].symbol == "self._count"


# ---------------------------------------------------------------------------
# AV019: Positive cases
# ---------------------------------------------------------------------------


def test_av019_flags_unclosed_manual_stepped_async_generators(tmp_path: Path) -> None:
    diags = _eval_module_av019(
        tmp_path,
        {
            "producers.py": """
async def remote_stream():
    yield 1
    yield 2
""",
            "sample.py": """
from producers import remote_stream

async def local_stream():
    yield 1
    yield 2

class Service:
    async def method_stream(self):
        yield "a"

    async def bad_method_stream(self) -> str:
        gen = self.method_stream()
        return await anext(gen)

async def bad_genexpr(src) -> int:
    gen = (x async for x in src)
    return await anext(gen)

async def bad_local_anext() -> int:
    gen = local_stream()
    return await anext(gen)

async def bad_local_anext_default() -> int | None:
    gen = local_stream()
    return await anext(gen, None)

async def bad_dunder_anext() -> int:
    gen = local_stream()
    return await gen.__anext__()

async def bad_asend() -> int:
    gen = local_stream()
    return await gen.asend(None)

async def bad_remote_stream() -> int:
    gen = remote_stream()
    return await anext(gen)

async def bad_unresolved_factory() -> int:
    gen = make_unknown_stream()
    return await anext(gen)

async def bad_early_return(flag: bool) -> int:
    gen = local_stream()
    first = await anext(gen)
    if flag:
        return first
    await gen.aclose()
    return first

async def bad_branch_missing_close(flag: bool) -> None:
    gen = local_stream()
    await anext(gen)
    if flag:
        await gen.aclose()

async def bad_overwrite_leak() -> None:
    gen = local_stream()
    await anext(gen)
    gen = local_stream()
    await anext(gen)
    await gen.aclose()

async def bad_loop_overwrite() -> None:
    gen = None
    for _ in range(3):
        gen = local_stream()
        await anext(gen)
    if gen is not None:
        await gen.aclose()

async def bad_alias_leak() -> None:
    gen = local_stream()
    alias = gen
    await anext(alias)

async def bad_yield_stepped_value():
    gen = local_stream()
    yield await anext(gen)

async def bad_aiter_of_known_agen() -> int:
    raw = local_stream()
    gen = aiter(raw)
    return await anext(gen)

async def bad_aiter_with_asend(src) -> int:
    gen = aiter(src)
    return await gen.asend(None)

async def bad_async_with_yielded_cm() -> None:
    gen = local_stream()
    async with await anext(gen):
        pass

async def bad_peek_then_break() -> None:
    gen = local_stream()
    _first = await anext(gen)
    async for _item in gen:
        break

async def bad_unawaited_aclose() -> None:
    gen = local_stream()
    await anext(gen)
    gen.aclose()
""",
        },
    )
    assert all(d.rule_id == "AV019" for d in diags)
    assert all(d.severity is Severity.WARNING for d in diags)
    assert all(d.category is Category.TASK_LIFECYCLE for d in diags)
    assert set(_fn_names(diags)) == {
        "bad_method_stream",
        "bad_genexpr",
        "bad_local_anext",
        "bad_local_anext_default",
        "bad_dunder_anext",
        "bad_asend",
        "bad_remote_stream",
        "bad_unresolved_factory",
        "bad_early_return",
        "bad_branch_missing_close",
        "bad_overwrite_leak",
        "bad_loop_overwrite",
        "bad_alias_leak",
        "bad_yield_stepped_value",
        "bad_aiter_of_known_agen",
        "bad_aiter_with_asend",
        "bad_async_with_yielded_cm",
        "bad_peek_then_break",
        "bad_unawaited_aclose",
    }
    assert len(diags) == 19


# ---------------------------------------------------------------------------
# AV019: Zero-FP negative controls
# ---------------------------------------------------------------------------


def test_av019_zero_fp_safe_closing_escapes_aiter_and_non_agen_callees(tmp_path: Path) -> None:
    diags = _eval_module_av019(
        tmp_path,
        {
            "helpers.py": """
class ExternalIter:
    def __aiter__(self):
        return self

    async def __anext__(self) -> int:
        return 1

def sync_make_iter() -> ExternalIter:
    return ExternalIter()
""",
            "sample.py": """
import asyncio
import contextlib
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from helpers import ExternalIter, sync_make_iter

async def local_stream():
    yield 1
    yield 2

@asynccontextmanager
async def managed_ctx():
    yield 1

class LocalAsyncIter:
    def __aiter__(self):
        return self

    async def __anext__(self) -> int:
        return 1

def local_non_agen():
    return LocalAsyncIter()

GLOBAL_GEN: object | None = None

class SafeHolder:
    def __init__(self) -> None:
        self._gen: object | None = None
        self._gens: list[object] = []

    async def safe_async_for_loop(self) -> None:
        async for _x in local_stream():
            break
        gen = local_stream()
        async for _x in gen:
            break

    async def safe_param_owned_by_caller(self, gen) -> int:
        return await anext(gen)

    async def safe_contextlib_aclosing(self) -> int:
        gen = local_stream()
        async with contextlib.aclosing(gen):
            return await anext(gen)

    async def safe_imported_aclosing(self) -> int:
        gen = local_stream()
        async with aclosing(gen):
            return await anext(gen)

    async def safe_inline_aclosing(self) -> int:
        async with aclosing(local_stream()) as gen:
            return await anext(gen)

    async def safe_async_with_gen(self) -> int:
        gen = local_stream()
        async with gen:
            return await anext(gen)

    async def safe_exit_stack(self) -> int:
        async with AsyncExitStack() as stack:
            gen = local_stream()
            await stack.enter_async_context(aclosing(gen))
            return await anext(gen)

    async def safe_exit_stack_callback(self) -> int:
        async with AsyncExitStack() as stack:
            gen = local_stream()
            stack.push_async_callback(gen.aclose)
            return await anext(gen)

    async def safe_try_finally_with_early_returns(self, flag: bool) -> int:
        gen = local_stream()
        try:
            first = await anext(gen)
            if flag:
                return first
            return first + 1
        finally:
            await gen.aclose()

    async def safe_hasattr_aclose(self) -> int:
        gen = local_stream()
        try:
            return await anext(gen)
        finally:
            if hasattr(gen, "aclose"):
                await gen.aclose()

    async def safe_getattr_aclose_alias(self) -> int:
        gen = local_stream()
        try:
            return await anext(gen)
        finally:
            aclose = getattr(gen, "aclose", None)
            if aclose is not None:
                await aclose()

    async def safe_nullable_finally(self) -> int:
        gen = None
        try:
            gen = local_stream()
            return await anext(gen)
        finally:
            if gen is not None:
                await gen.aclose()

    async def safe_try_stop_async_iteration_then_close(self) -> int | None:
        gen = local_stream()
        try:
            val = await anext(gen)
        except StopAsyncIteration:
            return None
        await gen.aclose()
        return val

    async def safe_drain_until_stop_async_iteration(self) -> list[int]:
        gen = local_stream()
        out: list[int] = []
        try:
            while True:
                out.append(await anext(gen))
        except StopAsyncIteration:
            pass
        return out

    async def safe_return_and_yield_escapes(self):
        gen = local_stream()
        _first = await anext(gen)
        return gen

    async def safe_return_tuple_escape(self):
        gen = local_stream()
        first = await anext(gen)
        return first, gen

    async def safe_yield_gen_escape(self):
        gen = local_stream()
        await anext(gen)
        yield gen

    async def safe_attr_and_container_escapes(self, mapping: dict[str, object]) -> None:
        g1 = local_stream()
        await anext(g1)
        self._gen = g1

        g2 = local_stream()
        await anext(g2)
        self._gens.append(g2)

        g3 = local_stream()
        await anext(g3)
        mapping["g"] = g3

    async def safe_nonlocal_and_global(self):
        holder = None

        async def inner_nonlocal() -> int:
            nonlocal holder
            holder = local_stream()
            return await anext(holder)

        async def inner_global() -> int:
            global GLOBAL_GEN
            GLOBAL_GEN = local_stream()
            return await anext(GLOBAL_GEN)

        return inner_nonlocal, inner_global

    async def safe_closure_cleanup(self):
        gen = local_stream()
        await anext(gen)

        async def close_later() -> None:
            await gen.aclose()

        return close_later

    async def safe_aiter_and_dunder_aiter(self, src) -> tuple[int, int]:
        it1 = aiter(src)
        v1 = await anext(it1)
        it2 = src.__aiter__()
        v2 = await it2.__anext__()
        return v1, v2

    async def safe_known_classes_and_non_agen_functions(self) -> None:
        c1 = LocalAsyncIter()
        await anext(c1)
        c2 = ExternalIter()
        await anext(c2)
        c3 = local_non_agen()
        await anext(c3)
        c4 = sync_make_iter()
        await anext(c4)
        c5 = UnknownExternalClass()
        await anext(c5)
        c6 = managed_ctx()
        await anext(c6)

    async def safe_local_alias_closed(self) -> None:
        gen = local_stream()
        alias = gen
        await anext(alias)
        await alias.aclose()

    async def safe_peek_then_full_async_for(self) -> None:
        gen = local_stream()
        _header = await anext(gen)
        async for _row in gen:
            pass

    async def safe_loop_closed_each_iter(self) -> None:
        for _ in range(3):
            gen = local_stream()
            await anext(gen)
            await gen.aclose()

    async def safe_wait_for_aclose(self) -> int:
        gen = local_stream()
        try:
            return await anext(gen)
        finally:
            await asyncio.wait_for(gen.aclose(), timeout=1.0)
""",
        },
    )
    assert diags == [], f"Unexpected AV019 diagnostics: {diags}"


def test_av019_suppression_nested_isolation_and_no_project_index(tmp_path: Path) -> None:
    code = """
async def local_stream():
    yield 1

async def outer() -> None:
    async def inner_leak() -> int:
        gen = local_stream()
        return await anext(gen)
    await inner_leak()

async def suppressed() -> int:
    gen = local_stream()  # asyncvet: ignore[AV019]
    return await anext(gen)
"""
    diags = _eval_module_av019(tmp_path, {"sample.py": code}, pass_project_index=False)
    assert len(diags) == 1
    assert diags[0].enclosing_qualname.endswith(".inner_leak")

    raw = _eval_raw(tmp_path, code)
    assert len(raw) == 2
    assert {r.enclosing_qualname.rsplit(".", maxsplit=1)[-1] for r in raw} == {
        "inner_leak",
        "suppressed",
    }


def test_collect_v050_raw_diagnostics_combines_av018_and_av019(tmp_path: Path) -> None:
    code = """
import asyncio

async def stream():
    yield 1

class Combined:
    def __init__(self) -> None:
        self._count = 0

    async def both(self) -> None:
        gen = stream()
        cur = self._count
        delta = await anext(gen)
        self._count = cur + delta
"""
    raw = _eval_raw(tmp_path, code)
    assert [r.rule_id for r in raw] == ["AV019", "AV018"]
    assert all(isinstance(r, RawIntraDiagnostic) for r in raw)
    assert all(r.enclosing_qualname.endswith("Combined.both") for r in raw)


def test_minimal_function_info_without_calls_still_evaluates(tmp_path: Path) -> None:
    """Ensure direct unit callers with minimal FunctionInfo objects work cleanly."""
    code = """
import asyncio

class Counter:
    async def inc(self) -> None:
        cur = self._count
        await asyncio.sleep(0)
        self._count = cur + 1
"""
    index = _index_files(tmp_path, {"sample.py": code})
    mod = next(iter(index.modules.values()))
    inc_fn = next(f for f in mod.functions if f.name == "inc")
    assert isinstance(inc_fn.node, ast.AsyncFunctionDef)
    minimal_fn = FunctionInfo(
        qualname=inc_fn.qualname,
        name=inc_fn.name,
        module_name=inc_fn.module_name,
        file=inc_fn.file,
        rel_posix=inc_fn.rel_posix,
        line=inc_fn.line,
        col=inc_fn.col,
        is_async=True,
        is_async_generator=False,
        is_async_context_manager=False,
        class_qualname=inc_fn.class_qualname,
        node=inc_fn.node,
    )
    cfg = build_cfg(inc_fn.node)
    diags = evaluate_av018(inc_fn.node, minimal_fn, cfg, mod, None, mod.rel_posix)
    assert len(diags) == 1
    assert diags[0].rule_id == "AV018"


# ---------------------------------------------------------------------------
# Corpus audit regression tests (v0.5.0 refinement pass)
# ---------------------------------------------------------------------------


def test_av018_regression_aiohttp_call_arg_does_not_taint_and_pre_await_overwrite(
    tmp_path: Path,
) -> None:
    diags = _eval_module_av018(
        tmp_path,
        """
import asyncio

class TestServer:
    def __init__(self) -> None:
        self.host = "127.0.0.1"
        self.port = 0
        self.runner = object()
        self._items: list[int] = []
        self._count = 0

    def socket_factory(self, host: str, port: int, family: int):
        return object()

    async def safe_aiohttp_start_server(self, family: int) -> None:
        _sock = self.socket_factory(self.host, self.port, family)
        self.host, self.port = _sock.getsockname()[:2]
        site = SockSite(self.runner, sock=_sock)
        await site.start()
        server = site._server
        sockets = server.sockets
        self.port = sockets[0].getsockname()[1]

    async def safe_arbitrary_ctor_arg_not_tainted(self) -> None:
        wrapper = Wrapper(self._count)
        await asyncio.sleep(0)
        self._count = wrapper.other

    async def bad_pure_copy_still_flagged(self, x: int) -> None:
        items = list(self._items)
        await asyncio.sleep(0)
        self._items = [*items, x]
""",
    )
    assert [d.rule_id for d in diags] == ["AV018"]
    assert _fn_names(diags) == ["bad_pure_copy_still_flagged"]


def test_av018_regression_pydantic_ai_atomic_swap_and_non_destructive_slice_insert(
    tmp_path: Path,
) -> None:
    diags = _eval_module_av018(
        tmp_path,
        """
import asyncio

class RealtimeSession:
    def __init__(self) -> None:
        self._tool_rounds_over: list[str] = []
        self._items: list[int] = []
        self._send_lock = asyncio.Lock()
        self._connection = object()

    async def safe_pydantic_ai_atomic_swap_rollback(self) -> None:
        calls, self._tool_rounds_over = self._tool_rounds_over, []
        async with self._send_lock:
            try:
                _pruned = await self._connection._prune_tool_calls(calls)
            except self._connection.transport_errors:
                self._tool_rounds_over[:0] = calls
                return

    async def safe_non_destructive_slice_inserts(self) -> None:
        snapshot = list(self._items)
        await asyncio.sleep(0)
        self._items[:0] = snapshot
        self._items[0:0] = snapshot
        self._items[len(self._items) :] = snapshot

    async def bad_destructive_full_slice_overwrite_still_flagged(self, x: int) -> None:
        items = self._items
        await asyncio.sleep(0)
        self._items[:] = [*items, x]
""",
    )
    assert [d.rule_id for d in diags] == ["AV018"]
    assert _fn_names(diags) == ["bad_destructive_full_slice_overwrite_still_flagged"]


def test_av018_regression_mcp_idempotent_pop_default_and_discard(tmp_path: Path) -> None:
    diags = _eval_module_av018(
        tmp_path,
        """
import asyncio

class StreamableTransport:
    def __init__(self) -> None:
        self._request_streams: dict[str, object] = {}
        self._active: set[str] = set()
        self._cache: dict[str, int] = {}

    async def safe_pop_with_default_finally(self, req_id: str) -> None:
        if req_id in self._request_streams:
            try:
                await asyncio.sleep(0)
            finally:
                self._request_streams.pop(req_id, None)

    async def safe_pop_with_default_except(self, req_id: str) -> None:
        if req_id in self._request_streams:
            try:
                await asyncio.sleep(0)
            except RuntimeError:
                self._request_streams.pop(req_id, None)

    async def safe_pop_with_default_kwarg_and_discard(self, req_id: str) -> None:
        if req_id in self._request_streams:
            await asyncio.sleep(0)
            self._request_streams.pop(req_id, default=None)
        if req_id in self._active:
            await asyncio.sleep(0)
            self._active.discard(req_id)

    async def bad_one_arg_pop_still_flagged(self, req_id: str) -> None:
        if req_id in self._request_streams:
            await asyncio.sleep(0)
            self._request_streams.pop(req_id)

    async def bad_del_still_flagged(self, req_id: str) -> None:
        if req_id in self._request_streams:
            await asyncio.sleep(0)
            del self._request_streams[req_id]

    async def bad_remove_still_flagged(self, req_id: str) -> None:
        if req_id in self._active:
            await asyncio.sleep(0)
            self._active.remove(req_id)

    async def bad_not_in_assign_still_flagged(self, k: str) -> None:
        if k not in self._cache:
            val = await fetch(k)
            self._cache[k] = val
""",
    )
    assert [d.rule_id for d in diags] == ["AV018"] * 4
    assert set(_fn_names(diags)) == {
        "bad_one_arg_pop_still_flagged",
        "bad_del_still_flagged",
        "bad_remove_still_flagged",
        "bad_not_in_assign_still_flagged",
    }


def test_av019_regression_textual_aiter_alias_dedup_and_cross_close(tmp_path: Path) -> None:
    diags = _eval_module_av019(
        tmp_path,
        {
            "sample.py": """
from contextlib import aclosing

class CommandPalette:
    async def _search_for(self, query: str):
        yield query

    async def bad_textual_dunder_aiter_single_diag(self, search_value: str) -> str:
        search_routine = self._search_for(search_value)
        search_results = search_routine.__aiter__()
        hit = await search_results.__anext__()
        hit = await search_routine.asend(None)
        return hit

    async def bad_aiter_builtin_single_diag(self, search_value: str) -> str:
        search_routine = self._search_for(search_value)
        search_results = aiter(search_routine)
        return await anext(search_results)

    async def safe_closed_via_original_after_alias_step(self, search_value: str) -> str:
        search_routine = self._search_for(search_value)
        search_results = search_routine.__aiter__()
        try:
            return await search_results.__anext__()
        finally:
            await search_routine.aclose()

    async def safe_closed_via_alias_after_original_step(self, search_value: str) -> str:
        search_routine = self._search_for(search_value)
        search_results = aiter(search_routine)
        try:
            return await search_routine.asend(None)
        finally:
            await search_results.aclose()

    async def safe_aclosing_on_alias(self, search_value: str) -> str:
        search_routine = self._search_for(search_value)
        search_results = search_routine.__aiter__()
        async with aclosing(search_results):
            return await search_results.__anext__()
""",
        },
    )
    assert [d.rule_id for d in diags] == ["AV019", "AV019"]
    assert _fn_names(diags) == [
        "bad_textual_dunder_aiter_single_diag",
        "bad_aiter_builtin_single_diag",
    ]
    # Both diagnostics should point to the original generator creation (`self._search_for`),
    # NOT emit a duplicate on `__aiter__()` or `aiter(...)`.
    assert all(
        "self._search_for" in d.symbol or d.symbol == "_search_for" for d in diags if d.symbol
    )
    assert diags[0].location.line == 9
    assert diags[1].location.line == 16
