"""Pre-release edge-case resilience tests for indexer, analyzer, callgraph, config, and CLI."""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Callable
from pathlib import Path

import pytest

from asyncvet.analyzer import analyze_paths
from asyncvet.cli import main
from asyncvet.config import AsyncVetConfig, ConfigError, load_config
from asyncvet.models import AnalysisReport


def test_corrupted_truncated_binary_and_utf8_py_files(tmp_path: Path) -> None:
    (tmp_path / "truncated.py").write_text("async def incomplete():\n    x = (\n", encoding="utf-8")
    (tmp_path / "syntax_err.py").write_text("def broken(:\n    return 1\n", encoding="utf-8")
    (tmp_path / "bad_utf8.py").write_bytes(b"\xff\xfe\xfdasync def x():\n    pass\n")
    (tmp_path / "binary_elf.py").write_bytes(b"\x7fELF\x00\x01\x02\x03\x80\x81")
    (tmp_path / "ok.py").write_text(
        "import time\nasync def run() -> None:\n    time.sleep(0.01)\n", encoding="utf-8"
    )

    report = analyze_paths([tmp_path], root=tmp_path)
    assert report.files_scanned == 1
    assert len(report.parse_errors) == 4
    assert [d.rule_id for d in report.diagnostics] == ["AV001"]
    assert main(["check", str(tmp_path), "--strict-parse"]) == 2


def test_circular_ancestor_symlink_terminates_cleanly(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    sub = pkg / "sub"
    sub.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (sub / "worker.py").write_text(
        "import time\nasync def run() -> None:\n    time.sleep(0.01)\n", encoding="utf-8"
    )

    try:
        os.symlink(pkg, sub / "loop_back", target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Symlink creation requires elevated privileges on this OS: {exc}")

    report = analyze_paths([pkg], root=tmp_path)
    assert report.files_scanned == 2
    assert [d.rule_id for d in report.diagnostics] == ["AV001"]


def test_three_way_mutual_imports_and_init_reexport_cycle(tmp_path: Path) -> None:
    mod_root = tmp_path / "cycle_mods"
    mod_root.mkdir()
    (mod_root / "a.py").write_text(
        """
from .b import step_b

async def entry() -> None:
    step_b()

def step_a() -> None:
    step_b()
""",
        encoding="utf-8",
    )
    (mod_root / "b.py").write_text(
        """
from .c import step_c

def step_b() -> None:
    step_c()
""",
        encoding="utf-8",
    )
    (mod_root / "c.py").write_text(
        """
import time
from .a import step_a

def step_c(recurse: bool = False) -> None:
    if recurse:
        step_a()
    time.sleep(0.01)
""",
        encoding="utf-8",
    )

    for name in ("pkg_a", "pkg_b", "pkg_c"):
        (tmp_path / name).mkdir()
    (tmp_path / "pkg_a" / "__init__.py").write_text("from pkg_b import sym\n", encoding="utf-8")
    (tmp_path / "pkg_b" / "__init__.py").write_text("from pkg_c import sym\n", encoding="utf-8")
    (tmp_path / "pkg_c" / "__init__.py").write_text("from pkg_a import sym\n", encoding="utf-8")
    (tmp_path / "pkg_user.py").write_text(
        "from pkg_a import sym\n\nasync def use_it() -> None:\n    sym()\n", encoding="utf-8"
    )

    report = analyze_paths([tmp_path], root=tmp_path)
    av002 = [d for d in report.diagnostics if d.rule_id == "AV002"]
    assert len(av002) == 1
    assert av002[0].symbol == "time.sleep"


def test_async_gen_async_comp_decorated_and_deep_closures_plus_lambda_walrus(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
import time
from collections.abc import AsyncIterator, Callable
from functools import wraps
from typing import Any

def passthrough(fn: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(fn)
    async def inner(*args: Any, **kwargs: Any) -> Any:
        return await fn(*args, **kwargs)
    return inner

async def numbers() -> AsyncIterator[int]:
    yield 1

async def work() -> None:
    await asyncio.sleep(0)

@passthrough
async def decorated_and_nested() -> list[int]:
    def level1() -> None:
        def level2() -> None:
            time.sleep(0.01)  # AV002 from outer async def
        level2()
    level1()
    _factory = lambda: (t := asyncio.create_task(work()))  # noqa: E731 - deferred lambda scope
    return [n async for n in numbers()]

async def async_comp_with_blocking() -> list[float | None]:
    return [time.sleep(0.01) async for _ in numbers()]  # AV001

async def blocking_async_gen() -> AsyncIterator[int]:
    time.sleep(0.01)  # AV001
    yield 1
"""
    )
    rules = [d.rule_id for d in report.diagnostics]
    assert rules.count("AV005") == 0
    assert sorted(rules) == ["AV001", "AV001", "AV002"]


def test_malformed_config_types_empty_utf8_and_cli_flag_edge_cases(tmp_path: Path) -> None:
    # Empty TOML file -> clean default config
    empty_cfg = tmp_path / "empty.toml"
    empty_cfg.write_text("", encoding="utf-8")
    assert load_config(tmp_path, empty_cfg) == AsyncVetConfig()

    # Invalid UTF-8 bytes in TOML config -> ConfigError & CLI exit code 2
    bad_utf8_cfg = tmp_path / "bad_utf8.toml"
    bad_utf8_cfg.write_bytes(b"\xff\xfeinvalid-toml")
    with pytest.raises(ConfigError):
        load_config(tmp_path, bad_utf8_cfg)

    target = tmp_path / "svc.py"
    target.write_text(
        "import time\nasync def f() -> None:\n    time.sleep(0.1)\n", encoding="utf-8"
    )
    assert main(["check", str(target), "--config", str(bad_utf8_cfg)]) == 2

    # Bad value types including bool masquerading as int!
    for snippet in (
        "unknown-key = true\n",
        'max-depth = "8"\n',
        "max-depth = true\n",
        "max-file-size-bytes = true\n",
        'ignore = "AV001"\n',
        'per-file-ignores = ["AV001"]\n',
        "fail-on = 123\n",
    ):
        cfg_file = tmp_path / "invalid.toml"
        cfg_file.write_text(snippet, encoding="utf-8")
        with pytest.raises(ConfigError):
            load_config(tmp_path, cfg_file)

    # CLI flags: invalid --max-depth -> exit 2; --select AV001 --ignore AV001 -> suppressed (exit 0)
    assert main(["check", str(target), "--max-depth", "99"]) == 2
    assert main(["check", str(target), "--max-depth", "-1"]) == 2
    assert main(["check", str(target), "--select", "AV001", "--ignore", "AV001"]) == 0


def test_pre_commit_hooks_yaml_valid_and_matches_console_script() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    hooks_text = (repo_root / ".pre-commit-hooks.yaml").read_text(encoding="utf-8")
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    scripts = pyproject["project"]["scripts"]

    entry: dict[str, str] = {}
    for line in hooks_text.splitlines():
        cleaned = line.strip()
        if not cleaned or cleaned.startswith("#"):
            continue
        if cleaned.startswith("- "):
            cleaned = cleaned[2:].strip()
        match = re.match(r"^([A-Za-z0-9_]+):\s*(.+)$", cleaned)
        assert match is not None, f"Unexpected hook YAML line: {line!r}"
        key, val = match.groups()
        entry[key] = val.strip().strip("\"'")

    assert entry.get("id") == "asyncvet"
    assert entry.get("language") == "python"
    assert entry.get("types") == "[python]"
    assert entry.get("pass_filenames") == "true"
    assert "minimum_pre_commit_version" in entry
    cmd_parts = entry.get("entry", "").split()
    assert cmd_parts and cmd_parts[0] in scripts
    assert scripts[cmd_parts[0]] == "asyncvet.cli:main"
