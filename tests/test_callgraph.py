"""Tests for inter-procedural call-graph resolution, cycles, depth bounds, and re-exports."""

from __future__ import annotations

from pathlib import Path

from asyncvet.analyzer import analyze_paths
from asyncvet.config import AsyncVetConfig


def test_multi_file_four_hop_transitive_blocking_chain(tmp_path: Path) -> None:
    pkg = tmp_path / "app"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("from .routes import checkout\n", encoding="utf-8")
    (pkg / "routes.py").write_text(
        """
from .services import process_order

async def checkout(order_id: str) -> None:
    process_order(order_id)
""",
        encoding="utf-8",
    )
    (pkg / "services.py").write_text(
        """
from .gateway import submit_charge

def process_order(order_id: str) -> None:
    submit_charge(order_id)
""",
        encoding="utf-8",
    )
    (pkg / "gateway.py").write_text(
        """
import requests

def submit_charge(order_id: str) -> None:
    requests.post("https://pay.example.invalid/charge", json={"id": order_id}, timeout=5)
""",
        encoding="utf-8",
    )

    report = analyze_paths([pkg], root=tmp_path)
    av002 = [d for d in report.diagnostics if d.rule_id == "AV002"]
    assert len(av002) == 1
    diag = av002[0]
    assert diag.symbol == "requests.post"
    assert [hop.kind for hop in diag.call_chain] == ["async", "sync", "blocking"]
    assert "app/routes.py" in diag.call_chain[0].location.as_posix_rel(tmp_path)
    assert "app/gateway.py" in diag.call_chain[-1].location.as_posix_rel(tmp_path)


def test_package_init_reexport_and_typed_dependency_injection(tmp_path: Path) -> None:
    pkg = tmp_path / "billing"
    pkg.mkdir()
    (pkg / "client.py").write_text(
        """
import httpx

class BillingClient:
    def __init__(self) -> None:
        self._http = httpx.Client()

    def charge(self) -> None:
        self._http.post("https://billing.example.invalid/v1")
""",
        encoding="utf-8",
    )
    (pkg / "__init__.py").write_text(
        "from .client import BillingClient\n",
        encoding="utf-8",
    )
    (tmp_path / "api.py").write_text(
        """
from billing import BillingClient

async def handle_invoice(client: BillingClient) -> None:
    client.charge()
""",
        encoding="utf-8",
    )

    report = analyze_paths([tmp_path], root=tmp_path)
    assert [d.rule_id for d in report.diagnostics] == ["AV002"]
    assert report.diagnostics[0].symbol == "httpx.Client.post"


def test_mutual_recursion_terminates_cleanly(tmp_path: Path) -> None:
    (tmp_path / "cycles.py").write_text(
        """
import time

def ping(n: int) -> None:
    if n > 0:
        pong(n - 1)

def pong(n: int) -> None:
    if n <= 0:
        time.sleep(0.1)
    else:
        ping(n - 1)

async def start() -> None:
    ping(2)
""",
        encoding="utf-8",
    )

    report = analyze_paths([tmp_path], root=tmp_path)
    assert [d.rule_id for d in report.diagnostics] == ["AV002"]
    assert report.diagnostics[0].symbol == "time.sleep"


def test_max_depth_limits_transitive_traversal(tmp_path: Path) -> None:
    (tmp_path / "deep.py").write_text(
        """
import time

def hop3() -> None:
    time.sleep(0.01)

def hop2() -> None:
    hop3()

def hop1() -> None:
    hop2()

async def entry() -> None:
    hop1()
""",
        encoding="utf-8",
    )

    shallow = analyze_paths([tmp_path], config=AsyncVetConfig(max_depth=1), root=tmp_path)
    assert shallow.diagnostics == ()

    deep = analyze_paths([tmp_path], config=AsyncVetConfig(max_depth=4), root=tmp_path)
    assert [d.rule_id for d in deep.diagnostics] == ["AV002"]


def test_nested_sync_helper_offloaded_vs_direct(tmp_path: Path) -> None:
    (tmp_path / "nested.py").write_text(
        """
import asyncio
import time

async def safe_offload() -> None:
    def worker() -> None:
        time.sleep(0.01)
    await asyncio.to_thread(worker)

async def unsafe_direct() -> None:
    def worker() -> None:
        time.sleep(0.01)
    worker()
""",
        encoding="utf-8",
    )

    report = analyze_paths([tmp_path], root=tmp_path)
    assert len(report.diagnostics) == 1
    assert report.diagnostics[0].rule_id == "AV002"
    assert report.diagnostics[0].location.line == 13


def test_src_layout_cross_module_av011_unawaited(tmp_path: Path) -> None:
    src = tmp_path / "src" / "myproj"
    src.mkdir(parents=True)
    (src / "__init__.py").write_text("", encoding="utf-8")
    (src / "repo.py").write_text(
        """
import asyncio

async def persist() -> None:
    await asyncio.sleep(0)
""",
        encoding="utf-8",
    )
    (src / "service.py").write_text(
        """
from myproj.repo import persist

async def run() -> None:
    persist()
""",
        encoding="utf-8",
    )

    report = analyze_paths([src], root=tmp_path)
    assert [d.rule_id for d in report.diagnostics] == ["AV011"]


def test_sibling_script_imports_from_parent_root(tmp_path: Path) -> None:
    sub = tmp_path / "examples" / "service"
    sub.mkdir(parents=True)
    (sub / "billing.py").write_text(
        "import requests\ndef charge() -> None:\n    requests.post('https://pay.invalid')\n",
        encoding="utf-8",
    )
    (sub / "app.py").write_text(
        "from billing import charge\n\nasync def endpoint() -> None:\n    charge()\n",
        encoding="utf-8",
    )

    report = analyze_paths([sub / "app.py", sub / "billing.py"], root=tmp_path)
    assert [d.rule_id for d in report.diagnostics] == ["AV002"]
    assert report.diagnostics[0].symbol == "requests.post"


def test_issue_30_anyio_trio_executors_and_eager_call_detection(tmp_path: Path) -> None:
    (tmp_path / "offloads.py").write_text(
        """
import asyncio
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import functools
import anyio.to_process
import trio.to_thread

def sync_work() -> bytes:
    with open("data.bin", "rb") as fh:
        return fh.read()

async def safe_offloads(
    tpool: ThreadPoolExecutor,
    ppool: ProcessPoolExecutor,
) -> None:
    await anyio.to_process.run_sync(sync_work)
    await trio.to_thread.run_sync(sync_work)
    fut1 = tpool.submit(sync_work)
    await asyncio.wrap_future(fut1)
    fut2 = ppool.submit(functools.partial(sync_work))
    await asyncio.wrap_future(fut2)
    with ThreadPoolExecutor() as local_pool:
        await asyncio.wrap_future(local_pool.submit(sync_work))

async def eager_call_bug() -> None:
    # Eager call sync_work() runs on the event loop before to_thread() receives its result
    await asyncio.to_thread(sync_work())

async def bare_call_bug() -> None:
    sync_work()
""",
        encoding="utf-8",
    )

    report = analyze_paths([tmp_path / "offloads.py"], root=tmp_path)
    av002 = [d for d in report.diagnostics if d.rule_id == "AV002"]
    assert len(av002) == 2
    assert {d.symbol for d in av002} == {"builtins.open"}
    lines = {d.location.line for d in av002}
    # Both eager_call_bug and bare_call_bug are flagged; safe_offloads emits 0 diagnostics
    assert len(lines) == 2


def test_issue_30_custom_offload_wrappers_index_and_kwarg(tmp_path: Path) -> None:
    (tmp_path / ".asyncvet.toml").write_text(
        """
offload-functions = ["run_blocking"]

[offload-wrappers]
dispatch_on_pool = 1
run_named = "target"
""",
        encoding="utf-8",
    )
    (tmp_path / "wrappers.py").write_text(
        """
import asyncio

def sync_io() -> bytes:
    with open("x.bin", "rb") as fh:
        return fh.read()

async def run_blocking(fn: object) -> object:
    return await asyncio.to_thread(fn)  # type: ignore[arg-type]

async def dispatch_on_pool(pool_name: str, fn: object) -> object:
    _ = pool_name
    return await asyncio.to_thread(fn)  # type: ignore[arg-type]

async def run_named(*, target: object) -> object:
    return await asyncio.to_thread(target)  # type: ignore[arg-type]

async def safe_uses() -> None:
    await run_blocking(sync_io)
    await dispatch_on_pool("io", sync_io)
    await run_named(target=sync_io)

async def unsafe_eager_wrapper() -> None:
    await dispatch_on_pool("io", sync_io())
""",
        encoding="utf-8",
    )

    from asyncvet.config import load_config

    cfg = load_config(tmp_path)
    assert cfg.offload_functions == ("run_blocking",)
    assert cfg.offload_wrappers == {"dispatch_on_pool": 1, "run_named": "target"}

    report = analyze_paths([tmp_path / "wrappers.py"], config=cfg, root=tmp_path)
    av002 = [d for d in report.diagnostics if d.rule_id == "AV002"]
    assert len(av002) == 1
    assert av002[0].symbol == "builtins.open"
    assert "unsafe_eager_wrapper" in (av002[0].call_chain[0].symbol if av002[0].call_chain else "")
