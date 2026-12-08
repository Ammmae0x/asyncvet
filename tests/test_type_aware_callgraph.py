"""Tests for Protocol/ABC dispatch, return-type propagation, DI, properties, and partial."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from asyncvet.analyzer import analyze_paths
from asyncvet.formatters import format_sarif
from asyncvet.models import AnalysisReport


def test_protocol_structural_and_explicit_concrete_dispatch(tmp_path: Path) -> None:
    (tmp_path / "ports.py").write_text(
        """
from typing import Protocol

class UserRepo(Protocol):
    def get_user(self, user_id: int) -> dict[str, str]: ...

class EmptyMarker(Protocol):
    pass
""",
        encoding="utf-8",
    )
    (tmp_path / "adapters.py").write_text(
        """
import sqlite3

class SqliteUserRepo:
    def get_user(self, user_id: int) -> dict[str, str]:
        sqlite3.connect("users.db")
        return {"id": str(user_id)}
""",
        encoding="utf-8",
    )
    (tmp_path / "api.py").write_text(
        """
from ports import EmptyMarker, UserRepo

async def fetch_user(repo: UserRepo, marker: EmptyMarker, uid: int) -> dict[str, str]:
    _ = marker
    return repo.get_user(uid)
""",
        encoding="utf-8",
    )

    report = analyze_paths([tmp_path], root=tmp_path)
    av002 = [d for d in report.diagnostics if d.rule_id == "AV002"]
    assert len(av002) == 1
    diag = av002[0]
    assert diag.symbol == "sqlite3.connect"
    assert any("SqliteUserRepo.get_user" in hop.symbol for hop in diag.call_chain)

    sarif = json.loads(format_sarif(report, report.diagnostics))
    code_flows = sarif["runs"][0]["results"][0]["codeFlows"]
    locs = code_flows[0]["threadFlows"][0]["locations"]
    assert any("SqliteUserRepo.get_user" in loc["location"]["message"]["text"] for loc in locs)


def test_protocol_and_abc_async_or_nonblocking_implementations_stay_clean(tmp_path: Path) -> None:
    (tmp_path / "contracts.py").write_text(
        """
from abc import ABC, abstractmethod
from typing import Protocol

class AsyncStore(Protocol):
    async def save(self, key: str) -> None: ...

class SafeGateway(ABC):
    @abstractmethod
    def format_payload(self, key: str) -> str: ...
""",
        encoding="utf-8",
    )
    (tmp_path / "impls.py").write_text(
        """
import asyncio
from contracts import SafeGateway

class MemoryAsyncStore:
    async def save(self, key: str) -> None:
        await asyncio.sleep(0)

class PureGateway(SafeGateway):
    def format_payload(self, key: str) -> str:
        return key.strip().upper()
""",
        encoding="utf-8",
    )
    (tmp_path / "handler.py").write_text(
        """
from contracts import AsyncStore, SafeGateway

async def handle(store: AsyncStore, gw: SafeGateway, key: str) -> str:
    await store.save(key)
    return gw.format_payload(key)
""",
        encoding="utf-8",
    )

    report = analyze_paths([tmp_path], root=tmp_path)
    assert report.diagnostics == ()


def test_abc_abstract_method_dispatch_catches_blocking_subclass(tmp_path: Path) -> None:
    (tmp_path / "base.py").write_text(
        """
from abc import ABC, abstractmethod

class PaymentGateway(ABC):
    @abstractmethod
    def charge(self, amount: int) -> None: ...
""",
        encoding="utf-8",
    )
    (tmp_path / "stripe_sync.py").write_text(
        """
import requests
from base import PaymentGateway

class SyncHttpGateway(PaymentGateway):
    def charge(self, amount: int) -> None:
        requests.post("https://pay.example.invalid/charge", json={"amount": amount})
""",
        encoding="utf-8",
    )
    (tmp_path / "checkout.py").write_text(
        """
from base import PaymentGateway

class OrderService:
    def __init__(self, gateway: PaymentGateway) -> None:
        self.gateway = gateway

    async def submit(self, amount: int) -> None:
        self.gateway.charge(amount)
""",
        encoding="utf-8",
    )

    report = analyze_paths([tmp_path], root=tmp_path)
    av002 = [d for d in report.diagnostics if d.rule_id == "AV002"]
    assert len(av002) == 1
    assert av002[0].symbol == "requests.post"
    assert any("SyncHttpGateway.charge" in hop.symbol for hop in av002[0].call_chain)


def test_return_type_propagation_union_optional_and_fastapi_depends(tmp_path: Path) -> None:
    (tmp_path / "clients.py").write_text(
        """
from typing import Protocol
import httpx

class Repo(Protocol):
    def read(self) -> str: ...

class BlockingRepo:
    def read(self) -> str:
        with open("data.txt", encoding="utf-8") as fh:
            return fh.read()

class SafeRepo:
    def read(self) -> str:
        return "in-memory"

def build_sync_client() -> httpx.Client:
    return httpx.Client()

def build_inferred_client():
    return httpx.Client()

def get_safe_repo() -> SafeRepo:
    return SafeRepo()

def get_blocking_repo() -> BlockingRepo:
    return BlockingRepo()

async def get_async_http() -> httpx.AsyncClient:
    return httpx.AsyncClient()
""",
        encoding="utf-8",
    )
    (tmp_path / "routes.py").write_text(
        """
from typing import Annotated, Optional, Union
from fastapi import Depends
import httpx
from clients import (
    BlockingRepo,
    Repo,
    SafeRepo,
    build_inferred_client,
    build_sync_client,
    get_async_http,
    get_blocking_repo,
    get_safe_repo,
)

async def explicit_return_bad() -> None:
    c = build_sync_client()
    c.get("https://example.invalid")

async def inferred_return_bad() -> None:
    c = build_inferred_client()
    c.post("https://example.invalid")

async def optional_union_bad(client: Optional[httpx.Client], alt: httpx.Client | None) -> None:
    if client is not None:
        client.get("https://example.invalid")
    if alt is not None:
        alt.delete("https://example.invalid")

async def union_multi_bad(client: Union[httpx.AsyncClient, httpx.Client]) -> None:
    client.put("https://example.invalid")  # resolves httpx.Client.put

async def di_safe_annotated_clean(
    repo: Annotated[Repo, Depends(get_safe_repo)],
) -> str:
    # Even though BlockingRepo also exists for Repo, Depends(get_safe_repo) narrows cleanly!
    return repo.read()

async def di_default_depends_bad(
    repo: Repo = Depends(get_blocking_repo),
) -> str:
    return repo.read()

async def awaited_factory_clean() -> None:
    c = await get_async_http()
    await c.get("https://example.invalid")
""",
        encoding="utf-8",
    )

    report = analyze_paths([tmp_path], root=tmp_path)
    items = [(d.rule_id, d.location.line, d.symbol) for d in report.diagnostics]
    assert ("AV001", 18, "httpx.Client.get") in items
    assert ("AV001", 22, "httpx.Client.post") in items
    assert ("AV001", 26, "httpx.Client.get") in items
    assert ("AV001", 28, "httpx.Client.delete") in items
    assert ("AV001", 31, "httpx.Client.put") in items
    assert ("AV002", 42, "builtins.open") in items
    # Verify neither di_safe_annotated_clean (line 38) nor awaited_factory_clean (line 46) fired:
    assert all(line not in {38, 46} for _, line, _ in items)


def test_property_cached_property_and_functools_partial(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
import functools
from functools import cached_property
import requests

class ConfigLoader:
    @property
    def raw_body(self) -> str:
        return open("cfg.json", encoding="utf-8").read()

    @cached_property
    def cached_body(self) -> str:
        return requests.get("https://cfg.example.invalid").text

async def read_props(cfg: ConfigLoader) -> tuple[str, str]:
    return cfg.raw_body, cfg.cached_body

async def direct_partial_bad(url: str) -> object:
    fn = functools.partial(requests.get, url, timeout=5)
    return fn()

async def offloaded_partial_clean(url: str) -> object:
    loop = asyncio.get_running_loop()
    a = await loop.run_in_executor(None, functools.partial(requests.get, url, timeout=5))
    b = await asyncio.to_thread(functools.partial(requests.post, url))
    return a, b
"""
    )
    items = [(d.rule_id, d.symbol) for d in report.diagnostics]
    assert sorted(items) == [
        ("AV001", "requests.get"),
        ("AV002", "builtins.open"),
        ("AV002", "requests.get"),
    ]


def test_incomplete_abc_subclass_excluded_and_inherited_protocol_members_matched(
    tmp_path: Path,
) -> None:
    (tmp_path / "contracts.py").write_text(
        """
from abc import ABC, abstractmethod
from typing import Protocol

class StoreABC(ABC):
    @abstractmethod
    def save(self) -> None: ...

    @abstractmethod
    def ready(self) -> bool: ...

class StoreProto(Protocol):
    def save(self) -> None: ...
    def ready(self) -> bool: ...
""",
        encoding="utf-8",
    )
    (tmp_path / "providers.py").write_text(
        """
import asyncio
import time
from contracts import StoreABC

async def bg() -> None:
    await asyncio.sleep(0)

class IncompleteABC(StoreABC):
    # Leaves ready() unimplemented — abstract class, must NOT be dispatched as concrete!
    def save(self) -> None:
        asyncio.run(bg())

class SafeConcreteABC(StoreABC):
    def save(self) -> None:
        pass

    def ready(self) -> bool:
        return True

class ReadyMixin:
    def ready(self) -> bool:
        return True

class InheritedBlockingProto(ReadyMixin):
    def save(self) -> None:
        time.sleep(0.05)
""",
        encoding="utf-8",
    )
    (tmp_path / "entry.py").write_text(
        """
from contracts import StoreABC, StoreProto

async def run_abc(store: StoreABC) -> None:
    store.save()

async def run_proto(store: StoreProto) -> None:
    store.save()
""",
        encoding="utf-8",
    )

    report = analyze_paths([tmp_path], root=tmp_path)
    assert [(d.rule_id, d.symbol) for d in report.diagnostics] == [
        ("AV002", "time.sleep"),
    ]


def test_typed_local_variable_named_requests_does_not_match_requests_library(
    tmp_path: Path,
) -> None:
    (tmp_path / "compaction.py").write_text(
        """
class CompactionRequests:
    def request(self, reason: str) -> None:
        self._last = reason

def enqueue_compaction(store: dict[str, CompactionRequests]) -> None:
    requests: CompactionRequests | None = store.get("k")
    if requests is not None:
        requests.request("threshold")

async def handler(store: dict[str, CompactionRequests]) -> None:
    enqueue_compaction(store)
""",
        encoding="utf-8",
    )
    report = analyze_paths([tmp_path], root=tmp_path)
    assert report.diagnostics == ()
