"""TDD tests for Pillar 2: container element flow, callbacks, and decorator transparency."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from asyncvet.analyzer import analyze_paths
from asyncvet.config import AsyncVetConfig
from asyncvet.models import AnalysisReport


def test_generic_container_element_inference_across_annotations_and_loops(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
import time
from collections.abc import Iterable, Mapping, Sequence

class SyncClient:
    def fetch(self) -> None:
        time.sleep(0.05)

class AsyncClient:
    async def fetch(self) -> None:
        await asyncio.sleep(0.01)

async def bad_sequence_loop(clients: Sequence[SyncClient]) -> None:
    for client in clients:
        client.fetch()

async def bad_iterable_set_tuple(
    workers: Iterable[SyncClient],
    s_workers: set[SyncClient],
    t_workers: tuple[SyncClient, ...],
) -> None:
    for w in workers:
        w.fetch()
    for s in s_workers:
        s.fetch()
    for t in t_workers:
        t.fetch()

async def bad_mapping_values_items_subscript(
    stores: Mapping[str, SyncClient],
    extra: dict[str, SyncClient],
    ordered: list[SyncClient],
) -> None:
    for store in stores.values():
        store.fetch()
    for _k, store in extra.items():
        store.fetch()
    stores["primary"].fetch()
    ordered[0].fetch()

async def bad_literals() -> None:
    lit_clients = [SyncClient()]
    for lc in lit_clients:
        lc.fetch()
    lit_map = {"a": SyncClient()}
    lit_map["a"].fetch()

async def good_async_containers(clients: list[AsyncClient]) -> None:
    for c in clients:
        await c.fetch()
    await asyncio.to_thread(SyncClient().fetch)
"""
    )
    av002 = [d for d in report.diagnostics if d.rule_id == "AV002"]
    fns = [d.enclosing_qualname.split(".")[-1] for d in av002]
    assert fns.count("bad_sequence_loop") == 1
    assert fns.count("bad_iterable_set_tuple") == 3
    assert fns.count("bad_mapping_values_items_subscript") == 4
    assert fns.count("bad_literals") == 2
    assert "good_async_containers" not in fns


def test_higher_order_callback_propagation_cross_file_and_cache_parity(tmp_path: Path) -> None:
    (tmp_path / "retry.py").write_text(
        """
import asyncio
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")

def run_with_retry(fn: Callable[[], T], attempts: int = 3) -> T:
    for _ in range(attempts):
        return fn()
    return fn()

class Runner:
    def execute(self, work: Callable[[], T]) -> T:
        return work()

async def safe_offloaded_runner(fn: Callable[[], T]) -> T:
    return await asyncio.to_thread(fn)
""",
        encoding="utf-8",
    )
    (tmp_path / "service.py").write_text(
        """
import asyncio
import time
from retry import Runner, run_with_retry, safe_offloaded_runner

def blocking_helper() -> int:
    time.sleep(0.1)
    return 1

class Worker:
    def sync_step(self) -> int:
        time.sleep(0.1)
        return 2

async def bad_pos_callback(w: Worker) -> None:
    run_with_retry(blocking_helper)
    run_with_retry(w.sync_step)

async def bad_kw_and_method_callback() -> None:
    run_with_retry(fn=blocking_helper, attempts=2)
    r = Runner()
    r.execute(blocking_helper)

async def good_offloaded_callback() -> None:
    await asyncio.to_thread(blocking_helper)
    await safe_offloaded_runner(blocking_helper)
""",
        encoding="utf-8",
    )

    cfg_cold = AsyncVetConfig(use_cache=False)
    cfg_warm = AsyncVetConfig(use_cache=True, cache_dir=str(tmp_path / ".cache"))
    cold = analyze_paths([tmp_path], config=cfg_cold, root=tmp_path)
    prime = analyze_paths([tmp_path], config=cfg_warm, root=tmp_path)
    warm = analyze_paths([tmp_path], config=cfg_warm, root=tmp_path)

    for rep in (cold, prime, warm):
        av002 = [d for d in rep.diagnostics if d.rule_id == "AV002"]
        fns = [d.enclosing_qualname.split(".")[-1] for d in av002]
        assert fns.count("bad_pos_callback") == 2
        assert fns.count("bad_kw_and_method_callback") == 2
        assert "good_offloaded_callback" not in fns
        assert [(d.rule_id, d.location.file.name, d.location.line) for d in rep.diagnostics] == [
            (d.rule_id, d.location.file.name, d.location.line) for d in cold.diagnostics
        ]


def test_decorator_transparency_classmethod_dataclass_and_overload(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import dataclasses
import functools
import time
from typing import overload

def trace_dec(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return fn(*args, **kwargs)
    return wrapper

class BlockingStore:
    def save(self) -> None:
        time.sleep(0.05)

@dataclasses.dataclass
class BaseService:
    store: BlockingStore

@dataclasses.dataclass
class ChildService(BaseService):
    clients: list[BlockingStore]

    @classmethod
    def class_sync_load(cls) -> None:
        cls._do_sync_io()

    @classmethod
    def _do_sync_io(cls) -> None:
        time.sleep(0.05)

    @staticmethod
    def static_sync_io() -> None:
        time.sleep(0.05)

@trace_dec
def wrapped_sync_call() -> None:
    time.sleep(0.05)

def overloaded_helper(x: int) -> int:
    time.sleep(0.05)
    return x

@overload
def overloaded_helper(x: str) -> str: ...

async def bad_decorated_calls(svc: ChildService) -> None:
    svc.store.save()
    for c in svc.clients:
        c.save()
    ChildService.class_sync_load()
    ChildService.static_sync_io()
    wrapped_sync_call()
    overloaded_helper(1)
"""
    )
    av002 = [d for d in report.diagnostics if d.rule_id == "AV002"]
    assert len(av002) == 6
    assert {d.symbol for d in av002} == {"time.sleep"}
