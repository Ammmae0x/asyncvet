"""Parametrized and extended edge-case tests across all rules, CLI, and guard."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from asyncvet.analyzer import analyze_paths
from asyncvet.cli import main
from asyncvet.config import AsyncVetConfig
from asyncvet.formatters import format_github
from asyncvet.models import AnalysisReport


@pytest.mark.parametrize(
    ("import_stmt", "call_expr", "expected_symbol"),
    [
        ("import time", "time.sleep(0.1)", "time.sleep"),
        ("import builtins", "builtins.open('x.txt', 'r')", "builtins.open"),
        ("import io", "io.open('x.txt', 'r')", "io.open"),
        (
            "import urllib.request",
            "urllib.request.urlopen('https://example.com')",
            "urllib.request.urlopen",
        ),
        ("import socket", "socket.getaddrinfo('example.com', 80)", "socket.getaddrinfo"),
        (
            "import socket",
            "socket.create_connection(('127.0.0.1', 80))",
            "socket.create_connection",
        ),
        ("import subprocess", "subprocess.run(['echo', 'hi'])", "subprocess.run"),
        ("import subprocess", "subprocess.check_output(['echo', 'hi'])", "subprocess.check_output"),
        ("import os", "os.system('echo hi')", "os.system"),
        ("import shutil", "shutil.rmtree('/tmp/demo')", "shutil.rmtree"),
        ("import sqlite3", "sqlite3.connect(':memory:')", "sqlite3.connect"),
        ("import psycopg2", "psycopg2.connect('dbname=app')", "psycopg2.connect"),
        ("import pymongo", "pymongo.MongoClient('mongodb://localhost')", "pymongo.MongoClient"),
        ("import redis", "redis.Redis(host='localhost')", "redis.Redis"),
        ("import boto3", "boto3.client('s3')", "boto3.client"),
        (
            "import hashlib",
            "hashlib.pbkdf2_hmac('sha256', b'pw', b'salt', 1000)",
            "hashlib.pbkdf2_hmac",
        ),
        ("import bcrypt", "bcrypt.hashpw(b'pw', b'salt')", "bcrypt.hashpw"),
    ],
)
def test_av001_catalog_signatures(
    analyze_source: Callable[..., AnalysisReport],
    import_stmt: str,
    call_expr: str,
    expected_symbol: str,
) -> None:
    report = analyze_source(
        f"""
{import_stmt}

async def endpoint() -> None:
    {call_expr}
"""
    )
    assert [d.rule_id for d in report.diagnostics] == ["AV001"]
    assert report.diagnostics[0].symbol == expected_symbol


def test_class_inheritance_method_resolution(tmp_path: Path) -> None:
    (tmp_path / "base.py").write_text(
        """
import time

class BaseRepo:
    def fetch_sync(self) -> None:
        time.sleep(0.05)
""",
        encoding="utf-8",
    )
    (tmp_path / "child.py").write_text(
        """
from base import BaseRepo

class UserRepo(BaseRepo):
    async def load(self) -> None:
        self.fetch_sync()
""",
        encoding="utf-8",
    )

    report = analyze_paths([tmp_path], root=tmp_path)
    assert [d.rule_id for d in report.diagnostics] == ["AV002"]
    assert report.diagnostics[0].symbol == "time.sleep"


def test_relative_parent_import_from_subpackage(tmp_path: Path) -> None:
    pkg = tmp_path / "svc"
    sub = pkg / "api"
    sub.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (sub / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "db.py").write_text(
        "import sqlite3\ndef open_conn() -> None:\n    sqlite3.connect(':memory:')\n",
        encoding="utf-8",
    )
    (sub / "routes.py").write_text(
        "from ..db import open_conn\n\nasync def route() -> None:\n    open_conn()\n",
        encoding="utf-8",
    )

    report = analyze_paths([pkg], root=tmp_path)
    assert [d.rule_id for d in report.diagnostics] == ["AV002"]
    assert report.diagnostics[0].symbol == "sqlite3.connect"


def test_av005_additional_retention_patterns_clean(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

async def job() -> None:
    await asyncio.sleep(0)

class Runner:
    async def start(self) -> asyncio.Task[None]:
        self._task = asyncio.create_task(job())
        return asyncio.create_task(job())

    async def batch(self) -> list[None]:
        tasks = []
        for _ in range(3):
            t = asyncio.create_task(job())
            tasks.append(t)
        return await asyncio.gather(*tasks)
"""
    )
    # Only AV006 is expected if tasks has no semaphore; AV005 must NOT fire here.
    assert [d.rule_id for d in report.diagnostics] == ["AV006"]


def test_av007_if_else_both_raise_is_valid_cleanup(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

async def guarded(flag: bool) -> None:
    try:
        await asyncio.sleep(0)
    except asyncio.CancelledError:
        if flag:
            raise
        else:
            raise
"""
    )
    assert report.diagnostics == ()


def test_av009_break_and_continue_in_async_finally(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

async def loop_finally(items: list[int]) -> None:
    for item in items:
        try:
            await asyncio.sleep(0)
        finally:
            if item == 0:
                continue
            break
"""
    )
    assert [d.rule_id for d in report.diagnostics] == ["AV009", "AV009"]


def test_av012_open_var_and_path_iterators(analyze_source: Callable[..., AnalysisReport]) -> None:
    report = analyze_source(
        """
import glob
from pathlib import Path

async def read_all(p: Path) -> list[str]:
    out: list[str] = []
    f = open("data.txt", "r")  # AV001 on open()
    for line in f:  # AV012 on iterating f
        out.append(line)
    for match in glob.glob("*.txt"):  # AV012 only (no duplicate AV001)
        out.append(match)
    for child in p.iterdir():  # AV012 only
        out.append(child.name)
    return out
"""
    )
    assert [d.rule_id for d in report.diagnostics] == ["AV001", "AV012", "AV012", "AV012"]


def test_fail_on_severity_and_select_cli_flags(tmp_path: Path) -> None:
    f = tmp_path / "warnings_only.py"
    f.write_text(
        """
import asyncio

async def job() -> None:
    await asyncio.sleep(0)

async def spawn() -> None:
    asyncio.create_task(job())
""",
        encoding="utf-8",
    )
    # AV005 is WARNING: fails on warning, passes when --fail-on error
    assert main(["check", str(f), "--fail-on", "warning"]) == 1
    assert main(["check", str(f), "--fail-on", "error"]) == 0
    assert main(["check", str(f), "--select", "AV001"]) == 0


def test_per_file_ignores_config(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        """
[tool.asyncvet]
per-file-ignores = { "tests/*" = ["AV001"] }
""",
        encoding="utf-8",
    )
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_demo.py").write_text(
        "import time\nasync def test_x() -> None:\n    time.sleep(0.1)\n",
        encoding="utf-8",
    )
    assert main(["check", str(tmp_path)]) == 0


def test_github_formatter_escapes_special_characters(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(
        "import time\nasync def f() -> None:\n    time.sleep(1)\n",
        encoding="utf-8",
    )
    report = analyze_paths([tmp_path], config=AsyncVetConfig(), root=tmp_path)
    out = format_github(report, report.diagnostics)
    assert "\r" not in out
    assert out.count("\n") == 0
    assert "::error file=a.py,line=3,col=5," in out


def test_av009_nested_loop_in_finally_break_continue_allowed_while_return_flagged(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

async def prune(items: list[int], flag: bool) -> int:
    try:
        await asyncio.sleep(0)
    finally:
        for item in items:
            if item < 0:
                continue
            if item == 0:
                break
        while items:
            if flag:
                return 1  # STILL suppresses CancelledError -> AV009!
            break
    return 0
"""
    )
    assert [(d.rule_id, d.symbol, d.location.line) for d in report.diagnostics] == [
        ("AV009", "return", 15),
    ]
