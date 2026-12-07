"""Regression and property-based tests for static analyzer hardening (Objective 4)."""

from __future__ import annotations

import os
import random
from collections.abc import Callable
from pathlib import Path
from textwrap import indent

import pytest

from asyncvet.analyzer import analyze_paths
from asyncvet.cli import main
from asyncvet.config import ConfigError, load_config, parse_inline_suppressions
from asyncvet.models import AnalysisReport


def test_symlink_outside_project_root_is_blocked(tmp_path: Path) -> None:
    proj = tmp_path / "project"
    outside = tmp_path / "outside"
    proj.mkdir()
    outside.mkdir()
    (proj / "app.py").write_text("async def ok() -> None:\n    pass\n", encoding="utf-8")
    (outside / "secret_bad.py").write_text(
        "import time\nasync def bad() -> None:\n    time.sleep(1)\n",
        encoding="utf-8",
    )

    try:
        os.symlink(outside / "secret_bad.py", proj / "linked_file.py")
        os.symlink(outside, proj / "linked_dir", target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Symlink creation requires elevated privileges on this OS: {exc}")

    report = analyze_paths([proj], root=proj)
    assert report.files_scanned == 1
    assert report.diagnostics == ()


def test_asyncvet_init_round_trip_and_unknown_config_key_rejected(tmp_path: Path) -> None:
    cfg_path = tmp_path / "asyncvet.toml"
    assert main(["init", "--output", str(cfg_path)]) == 0
    # Append ignore = ["AV001"] and verify load_config honors the generated template!
    cfg_text = cfg_path.read_text(encoding="utf-8")
    cfg_path.write_text(cfg_text.replace("ignore = []", 'ignore = ["AV001"]'), encoding="utf-8")
    cfg = load_config(tmp_path)
    assert cfg.ignore == ("AV001",)

    bad_cfg = tmp_path / "bad.toml"
    bad_cfg.write_text("max_depth = 4\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="Unknown configuration key"):
        load_config(tmp_path, bad_cfg)


def test_config_include_used_when_cli_paths_omitted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "pkg"
    other = tmp_path / "other"
    src.mkdir()
    other.mkdir()
    (src / "clean.py").write_text("async def ok() -> None:\n    pass\n", encoding="utf-8")
    (other / "bad.py").write_text(
        "import time\nasync def bad() -> None:\n    time.sleep(1)\n", encoding="utf-8"
    )
    (tmp_path / "asyncvet.toml").write_text('include = ["pkg"]\n', encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    assert main(["check"]) == 0


def test_lambda_deferred_calls_not_flagged_inline_but_iife_is_flagged(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import sqlite3
import time

def make_conn(factory):
    return factory

async def deferred_ok() -> None:
    _c = make_conn(lambda: sqlite3.connect(":memory:"))

async def iife_bad() -> None:
    (lambda: time.sleep(0.1))()
"""
    )
    assert [d.rule_id for d in report.diagnostics] == ["AV001"]
    assert report.diagnostics[0].location.line == 12


def test_av006_constant_range_non_asyncio_gather_and_module_semaphore(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
import threading

MOD_SEM = asyncio.Semaphore(4)

async def fetch(i: int) -> int:
    return i

async def bounded_small_range() -> list[int]:
    return await asyncio.gather(*[fetch(i) for i in range(10)])

async def custom_gather_safe(items: list[int]) -> list[int]:
    def gather(*args):
        return list(args)
    return gather(*items)

async def uses_module_sem(items: list[int]) -> list[int]:
    async def one(i: int) -> int:
        async with MOD_SEM:
            return await fetch(i)
    return await asyncio.gather(*(one(i) for i in items))

async def threading_sem_does_not_count(items: list[int]) -> list[int]:
    _sem = threading.Semaphore(4)
    return await asyncio.gather(*(fetch(i) for i in items))
"""
    )
    assert [d.rule_id for d in report.diagnostics] == ["AV006"]
    assert report.diagnostics[0].location.line == 26


def test_trystar_and_av007_branch_return_before_raise(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio

async def branch_return_swallows(flag: bool) -> None:
    try:
        await asyncio.sleep(0)
    except asyncio.CancelledError:
        if flag:
            return
        raise

async def trystar_swallows() -> None:
    try:
        await asyncio.sleep(0)
    except* asyncio.CancelledError:
        pass

async def trystar_stream_bad():
    try:
        yield 1
    except* asyncio.CancelledError:
        yield 2
        raise
"""
    )
    assert [d.rule_id for d in report.diagnostics] == ["AV007", "AV007", "AV010"]


@pytest.mark.parametrize("wrapped", [False, True])
def test_av007_recognizes_immediate_deferred_reraise(
    analyze_source: Callable[..., AnalysisReport], wrapped: bool
) -> None:
    body = """try:
    await asyncio.sleep(0)
except asyncio.CancelledError as exc:
    saved = exc
"""
    if wrapped:
        body = body.replace("await asyncio.sleep(0)", "yield 1")
        body = body.replace("asyncio.CancelledError", "BaseException")
        body = "async with asyncio.TaskGroup():\n" + indent(body, "    ")
    source = (
        "import asyncio\nasync def work():\n"
        "    saved = None\n"
        + indent(body, "    ")
        + "    if saved is not None:\n        raise saved\n"
    )
    report = analyze_source(source)
    assert "AV007" not in [d.rule_id for d in report.diagnostics]


@pytest.mark.parametrize(
    "tail",
    [
        "if flag:\n    return\nif saved is not None:\n    raise saved",
        "saved = None\nif saved is not None:\n    raise saved",
        "if flag and saved is not None:\n    raise saved",
        "if saved is not None:\n    raise RuntimeError()",
    ],
)
def test_av007_keeps_reporting_unproven_deferred_reraise(
    analyze_source: Callable[..., AnalysisReport], tail: str
) -> None:
    report = analyze_source(
        """import asyncio
async def work(flag):
    saved = None
    try:
        await asyncio.sleep(0)
    except BaseException as exc:
        saved = exc
"""
        + indent(tail, "    ")
    )
    assert [d.rule_id for d in report.diagnostics] == ["AV007"]


@pytest.mark.parametrize(
    ("handler", "cleanup"),
    [
        ("if flag:\n    saved = exc", ""),
        ("saved = exc\nreturn", ""),
        ("saved = exc", "finally:\n    saved = None\n"),
    ],
)
def test_av007_keeps_reporting_when_exception_can_be_lost(
    analyze_source: Callable[..., AnalysisReport], handler: str, cleanup: str
) -> None:
    body = (
        "saved = None\ntry:\n    await asyncio.sleep(0)\nexcept BaseException as exc:\n"
        + indent(handler, "    ")
        + "\n"
        + cleanup
        + "if saved is not None:\n    raise saved\n"
    )
    report = analyze_source("import asyncio\nasync def work(flag):\n" + indent(body, "    "))
    assert "AV007" in [d.rule_id for d in report.diagnostics]


def test_with_context_manager_binding_and_path_division_types(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
from pathlib import Path
from textwrap import indent
import httpx

async def io_ops(base_dir: Path) -> str:
    with httpx.Client() as client:
        client.get("https://example.com")
    target = base_dir / "config.json"
    return target.read_text(encoding="utf-8")
"""
    )
    assert [d.rule_id for d in report.diagnostics] == ["AV001", "AV001"]
    assert [d.symbol for d in report.diagnostics] == ["httpx.Client.get", "pathlib.Path.read_text"]


def test_star_import_chained_reexport_circular_import_multilevel_inheritance_and_custom_method(
    tmp_path: Path,
) -> None:
    pkg = tmp_path / "my_pkg"
    sub = pkg / "sub"
    sub.mkdir(parents=True)
    (pkg / "__init__.py").write_text("from .sub import blocked_fn\n", encoding="utf-8")
    (sub / "__init__.py").write_text("from .impl import *\n", encoding="utf-8")
    (sub / "impl.py").write_text(
        """
import time
__all__ = ["blocked_fn"]

def blocked_fn() -> None:
    time.sleep(0.1)
""",
        encoding="utf-8",
    )

    # Circular imports + 3-level inheritance + nested def inside `if` + custom run_forever
    (pkg / "a.py").write_text(
        """
from .b import helper_b

def helper_a() -> None:
    helper_b()
""",
        encoding="utf-8",
    )
    (pkg / "b.py").write_text(
        """
from .a import helper_a

def helper_b() -> None:
    if False:
        helper_a()
""",
        encoding="utf-8",
    )
    (pkg / "models.py").write_text(
        """
import time

class GrandParent:
    def do_io(self) -> None:
        time.sleep(0.1)

class Parent(GrandParent):
    pass

class Child(Parent):
    async def run(self) -> None:
        self.do_io()

class CustomServer:
    def run_forever(self) -> None:
        return None

    async def start(self) -> None:
        self.run_forever()
""",
        encoding="utf-8",
    )
    (pkg / "entry.py").write_text(
        """
from my_pkg import blocked_fn
from my_pkg.a import helper_a

async def endpoint(flag: bool) -> None:
    if flag:
        def local_sync() -> None:
            blocked_fn()
        local_sync()
    helper_a()
""",
        encoding="utf-8",
    )

    report = analyze_paths([pkg], root=tmp_path)
    av_hits = [(d.rule_id, d.location.as_posix_rel(tmp_path), d.symbol) for d in report.diagnostics]
    assert ("AV002", "my_pkg/models.py", "time.sleep") in av_hits
    assert ("AV002", "my_pkg/entry.py", "time.sleep") in av_hits
    # CustomServer.run_forever must NOT trigger AV004!
    assert all(d.rule_id != "AV004" for d in report.diagnostics)


def test_property_random_cyclic_graphs_are_order_independent_and_deterministic(
    tmp_path: Path,
) -> None:
    rng = random.Random(20261207)  # noqa: S311
    mod_count = 8
    files: list[Path] = []

    for i in range(mod_count):
        lines = ["import time"]
        next_i = (i + 1) % mod_count
        prev_i = (i - 1) % mod_count
        lines.append(f"from mod_{next_i} import fn_{next_i}")
        lines.append(f"from mod_{prev_i} import fn_{prev_i}")
        lines.append(f"def fn_{i}(depth: int = 0) -> None:")
        if i == mod_count - 1:
            lines.append("    time.sleep(0.01)")
        else:
            target = next_i if rng.random() > 0.2 else prev_i
            lines.append(f"    fn_{target}(depth + 1)")
        if i == 0:
            lines.append("async def entry() -> None:")
            lines.append("    fn_0()")
        p = tmp_path / f"mod_{i}.py"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        files.append(p)

    baseline = analyze_paths(files, root=tmp_path)
    for _ in range(5):
        shuffled = list(files)
        rng.shuffle(shuffled)
        run = analyze_paths(shuffled, root=tmp_path)
        assert [(d.rule_id, d.fingerprint, d.location.line) for d in run.diagnostics] == [
            (d.rule_id, d.fingerprint, d.location.line) for d in baseline.diagnostics
        ]


def test_property_comments_inside_strings_never_suppress() -> None:
    rng = random.Random(99)  # noqa: S311
    for _ in range(30):
        code = rng.choice(["AV001", "AV002", "AV005", "AV007"])
        src = (
            f's = "# asyncvet: ignore[{code}]"\n'
            f'm = """\n# asyncvet: ignore\n# noqa: {code}\n"""\n'
            f"x = 1  # asyncvet: ignore[{code}]\n"
        )
        sup = parse_inline_suppressions(src)
        assert not sup.is_suppressed(1, code)
        assert not sup.is_suppressed(3, code)
        assert not sup.is_suppressed(4, code)
        assert sup.is_suppressed(6, code)
