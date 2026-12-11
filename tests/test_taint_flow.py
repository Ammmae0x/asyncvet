"""TDD tests for inter-procedural higher-order callable & partial taint engine."""

from __future__ import annotations

from pathlib import Path

from asyncvet.analyzer import analyze_paths
from asyncvet.config import AsyncVetConfig
from asyncvet.indexer import index_project
from asyncvet.taint_flow import (
    compute_callable_invoking_params,
    resolve_higher_order_blocking_calls,
)


def _write_and_analyze(
    tmp_path: Path,
    files: dict[str, str],
    *,
    config: AsyncVetConfig | None = None,
) -> tuple[list[str], object]:
    paths: list[Path] = []
    for rel, code in files.items():
        fpath = tmp_path / rel
        fpath.parent.mkdir(parents=True, exist_ok=True)
        fpath.write_text(code, encoding="utf-8")
        paths.append(fpath)
    cfg = config if config is not None else AsyncVetConfig()
    report = analyze_paths(paths, config=cfg, root=tmp_path)
    return [d.rule_id for d in report.diagnostics], report


def test_taint_flow_direct_blocking_sink_in_sync_wrapper(tmp_path: Path) -> None:
    files = {
        "app.py": """
import requests

def sync_retry(fn, url: str):
    return fn(url, timeout=5)

async def handler(url: str):
    return sync_retry(requests.post, url)
"""
    }
    rule_ids, report = _write_and_analyze(tmp_path, files)
    assert rule_ids == ["AV002"]
    diag = report.diagnostics[0]  # type: ignore[attr-defined]
    assert diag.symbol == "requests.post"
    assert len(diag.call_chain) >= 3
    chain_exprs = " -> ".join(hop.expression for hop in diag.call_chain)
    assert "sync_retry" in chain_exprs
    assert "requests.post" in chain_exprs
    assert "fn()" in chain_exprs


def test_taint_flow_cross_module_partial_lambda_and_local_alias(tmp_path: Path) -> None:
    files = {
        "wrappers.py": """
def sync_executor(fn):
    return fn()
""",
        "app.py": """
import functools
import time
import requests
from wrappers import sync_executor

async def handle_partial_var() -> None:
    p = functools.partial(time.sleep, 1)
    sync_executor(p)

async def handle_partial_inline() -> None:
    sync_executor(functools.partial(time.sleep, 0.5))

async def handle_lambda_inline(url: str) -> None:
    sync_executor(lambda: requests.post(url))

async def handle_lambda_var(url: str) -> None:
    cb = lambda: requests.get(url)
    sync_executor(cb)

async def handle_local_fn_alias() -> None:
    sleeper = time.sleep
    sync_executor(lambda: sleeper(1))
""",
    }
    rule_ids, report = _write_and_analyze(tmp_path, files)
    assert rule_ids == ["AV002", "AV002", "AV002", "AV002", "AV002"]
    symbols = [d.symbol for d in report.diagnostics]  # type: ignore[attr-defined]
    assert symbols == [
        "time.sleep",
        "time.sleep",
        "requests.post",
        "requests.get",
        "time.sleep",
    ]


def test_taint_flow_local_alias_for_direct_blocking_fn_ref(tmp_path: Path) -> None:
    files = {
        "app.py": """
import requests

def run_cb(cb, url: str):
    return cb(url)

async def endpoint(url: str):
    sender = requests.post
    return run_cb(sender, url)
"""
    }
    rule_ids, report = _write_and_analyze(tmp_path, files)
    assert rule_ids == ["AV002"]
    assert report.diagnostics[0].symbol == "requests.post"  # type: ignore[attr-defined]


def test_taint_flow_param_local_alias_kwonly_and_multihop_forwarding(tmp_path: Path) -> None:
    files = {
        "low.py": """
def execute_fn(*, callback):
    alias = callback
    return alias()
""",
        "mid.py": """
from low import execute_fn

def forward_once(fn):
    return execute_fn(callback=fn)
""",
        "high.py": """
from mid import forward_once

def forward_twice(worker):
    return forward_once(worker)
""",
        "app.py": """
import time
from high import forward_twice

async def run_job() -> None:
    forward_twice(lambda: time.sleep(0.1))
""",
    }
    paths = [tmp_path / name for name in files]
    for rel, code in files.items():
        (tmp_path / rel).write_text(code, encoding="utf-8")
    index = index_project(paths, tmp_path, AsyncVetConfig())
    invoked = compute_callable_invoking_params(index)
    assert "callback" in invoked.get("low.execute_fn", frozenset())
    assert "fn" in invoked.get("mid.forward_once", frozenset())
    assert "worker" in invoked.get("high.forward_twice", frozenset())

    hits = resolve_higher_order_blocking_calls(
        index,
        max_depth=8,
        extra_blocking=frozenset(),
        safe_calls=frozenset(),
    )
    assert len(hits) == 1
    assert hits[0].blocking_name == "time.sleep"

    rule_ids, report = _write_and_analyze(tmp_path, files)
    assert rule_ids == ["AV002"]
    diag = report.diagnostics[0]  # type: ignore[attr-defined]
    assert diag.symbol == "time.sleep"
    assert len(diag.call_chain) >= 4


def test_taint_flow_transitive_sync_wrapper_and_project_blocking_fn(tmp_path: Path) -> None:
    files = {
        "app.py": """
import requests

def retry(fn, url: str):
    return fn(url)

def call_via_retry(url: str):
    return retry(requests.post, url)

def sync_blocking_leaf() -> None:
    requests.get("https://example.com")

async def endpoint(url: str):
    call_via_retry(url)
    retry(lambda: sync_blocking_leaf(), url)
"""
    }
    rule_ids, report = _write_and_analyze(tmp_path, files)
    assert rule_ids == ["AV002", "AV002"]
    symbols = {d.symbol for d in report.diagnostics}  # type: ignore[attr-defined]
    assert symbols == {"requests.post", "requests.get"}


def test_taint_flow_zero_fp_exclusions(tmp_path: Path) -> None:
    files = {
        "app.py": """
import asyncio
import functools
import requests
import time
import anyio
import trio
from asgiref.sync import sync_to_async

def custom_offload(fn, *args):
    return fn(*args)

def sync_wrapper(fn):
    return fn()

def closure_factory(fn):
    def inner():
        return fn()
    return inner

def safe_sync() -> int:
    return 42

async def async_target() -> int:
    await asyncio.sleep(0)
    return 1

async def async_wrapper(fn):
    return await fn()

async def safe_handler(url: str) -> None:
    loop = asyncio.get_running_loop()
    await asyncio.to_thread(requests.post, url)
    await asyncio.to_thread(functools.partial(time.sleep, 1))
    await asyncio.to_thread(lambda: requests.post(url))
    await loop.run_in_executor(None, requests.post, url)
    await anyio.to_thread.run_sync(requests.post, url)
    await trio.to_thread.run_sync(requests.post, url)
    await sync_to_async(requests.post)(url)
    await custom_offload(requests.post, url)
    sync_wrapper(safe_sync)
    closure_factory(requests.post)
    coro = sync_wrapper(async_target)
    await coro
    await async_wrapper(async_target)
"""
    }
    cfg = AsyncVetConfig(offload_wrappers={"app.custom_offload": 0})
    rule_ids, report = _write_and_analyze(tmp_path, files, config=cfg)
    assert rule_ids == [], f"Unexpected diagnostics: {report.diagnostics}"  # type: ignore[attr-defined]
