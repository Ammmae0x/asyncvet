"""Tests for inter-procedural call-graph resolution, cycles, depth bounds, and re-exports."""

from __future__ import annotations

from pathlib import Path

from asyncvet.analyzer import analyze_paths
from asyncvet.callgraph import resolve_project_callees
from asyncvet.config import AsyncVetConfig
from asyncvet.indexer import index_project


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


def test_protocol_dispatch_requires_a_provider_with_the_full_method_shape(tmp_path: Path) -> None:
    (tmp_path / "contracts.py").write_text(
        """
from typing import Protocol as Interface

class Store(Interface):
    def save(self) -> None: ...
    def ready(self, key: str) -> bool: ...
""",
        encoding="utf-8",
    )
    (tmp_path / "providers.py").write_text(
        """
import time

class Ready:
    def ready(self, key: str) -> bool:
        return True

class SlowStore(Ready):
    def save(self) -> None:
        time.sleep(0)

class SafeStore(Ready):
    def save(self) -> None:
        pass

class Unrelated:
    def save(self) -> None:
        time.sleep(0)

class Incompatible(Ready):
    def save(self, destination: str) -> None:
        time.sleep(0)
""",
        encoding="utf-8",
    )
    (tmp_path / "entry.py").write_text(
        """
from contracts import Store

async def run(store: Store) -> None:
    store.save()
""",
        encoding="utf-8",
    )

    report = analyze_paths([tmp_path], root=tmp_path)
    assert [d.rule_id for d in report.diagnostics] == ["AV002"]
    assert report.diagnostics[0].symbol == "time.sleep"
    assert report.diagnostics[0].call_chain[-1].location.line == 10


def test_abc_dispatch_is_nominal_concrete_and_respects_max_depth(tmp_path: Path) -> None:
    (tmp_path / "contracts.py").write_text(
        """
from abc import ABC, abstractmethod

class Store(ABC):
    @abstractmethod
    def save(self) -> None: ...

    @abstractmethod
    def ready(self) -> bool: ...
""",
        encoding="utf-8",
    )
    (tmp_path / "providers.py").write_text(
        """
import asyncio
from contracts import Store

async def work() -> None:
    pass

def loop() -> None:
    asyncio.run(work())

class Intermediate(Store):
    def save(self) -> None:
        loop()

class Actual(Intermediate):
    def ready(self) -> bool:
        return True

class Safe(Store):
    def ready(self) -> bool:
        return True

    def save(self) -> None:
        pass

class Unrelated:
    def ready(self) -> bool:
        return True

    def save(self) -> None:
        asyncio.run(work())

class NotConcrete(Store):
    def save(self) -> None:
        asyncio.run(work())
""",
        encoding="utf-8",
    )
    (tmp_path / "entry.py").write_text(
        """
from contracts import Store

class Runner:
    store: Store

    async def run(self) -> None:
        self.store.save()
""",
        encoding="utf-8",
    )

    shallow = analyze_paths([tmp_path], config=AsyncVetConfig(max_depth=1), root=tmp_path)
    assert shallow.diagnostics == ()

    deep = analyze_paths([tmp_path], config=AsyncVetConfig(max_depth=2), root=tmp_path)
    assert [d.rule_id for d in deep.diagnostics] == ["AV004"]
    assert deep.diagnostics[0].call_chain[-1].location.line == 9


def test_interface_dispatch_is_stable_and_bounded(tmp_path: Path) -> None:
    fixture = tmp_path / "providers.py"
    fixture.write_text(
        """from typing import Protocol

class Store(Protocol):
    def save(self) -> None: ...

async def run(store: Store) -> None:
    store.save()

async def explicit_class_call(store: Store) -> None:
    Store.save(store)

store: Store

async def untyped_shadow(store) -> None:
    store.save()

"""
        + "\n".join(
            f"class Provider{i:02}:\n    def save(self) -> None: pass\n"
            for i in reversed(range(20))
        ),
        encoding="utf-8",
    )
    index = index_project([fixture], tmp_path, AsyncVetConfig())

    typed_call = index.functions["providers.run"].calls[0]
    assert [
        fn.qualname for fn in resolve_project_callees(typed_call, index, expand_interfaces=True)
    ] == [
        "providers.Store.save",
        *(f"providers.Provider{i:02}.save" for i in range(16)),
    ]
    explicit_call = index.functions["providers.explicit_class_call"].calls[0]
    assert [
        fn.qualname for fn in resolve_project_callees(explicit_call, index, expand_interfaces=True)
    ] == ["providers.Store.save"]

    untyped_call = index.functions["providers.untyped_shadow"].calls[0]
    assert [
        fn.qualname for fn in resolve_project_callees(untyped_call, index, expand_interfaces=True)
    ] == ["providers.Store.save"]
