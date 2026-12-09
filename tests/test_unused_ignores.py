"""Tests for `--warn-unused-ignores` and Phase 2 CLI/cache/custom-rule integration."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from asyncvet.analyzer import analyze_paths
from asyncvet.cli import main
from asyncvet.config import AsyncVetConfig, load_config


def test_unused_ignores_targeted_partial_bare_and_noqa_isolation(tmp_path: Path) -> None:
    app = tmp_path / "svc.py"
    app.write_text(
        """
import time

def sync_noop() -> None:
    x = 1  # noqa: E501, SLF001
    _ = x

async def handler() -> None:
    time.sleep(0.1)  # asyncvet: ignore[AV001]
    time.sleep(0.2)  # asyncvet: ignore[AV001, AV005]
    x = 1  # asyncvet: ignore[AV001]
    y = 2  # asyncvet: ignore
    _ = (x, y)
""",
        encoding="utf-8",
    )

    # Disabled by default -> zero diagnostics
    clean_report = analyze_paths([app], root=tmp_path)
    assert clean_report.diagnostics == ()

    # Enabled via AsyncVetConfig(warn_unused_ignores=True)
    warn_report = analyze_paths(
        [app],
        config=AsyncVetConfig(warn_unused_ignores=True),
        root=tmp_path,
    )
    unused = [d for d in warn_report.diagnostics if d.rule_id == "unused-ignore"]
    assert [(d.location.line, d.symbol) for d in unused] == [
        (10, "AV005"),
        (11, "AV001"),
        (12, None),
    ]
    assert all(d.severity.value == "warning" for d in unused)


def test_unused_ignores_config_and_cli_with_warm_cache_parity(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        """
[tool.asyncvet]
warn-unused-ignores = true
cache-dir = ".asyncvet_cache"

[[tool.asyncvet.custom_rules]]
id = "CORP001"
name = "forbid-legacy-sdk"
severity = "error"
message = "Use async_sdk instead of legacy_sdk.call."
calls = ["legacy_sdk.call"]
async_only = true
""",
        encoding="utf-8",
    )
    (tmp_path / "mod.py").write_text(
        """
import legacy_sdk

async def endpoint() -> None:
    legacy_sdk.call()  # asyncvet: ignore[CORP001]
    x = 1  # asyncvet: ignore[CORP001]
    _ = x
""",
        encoding="utf-8",
    )

    cfg = load_config(tmp_path)
    assert cfg.warn_unused_ignores is True
    assert len(cfg.custom_rules) == 1

    # Cold run via CLI
    capsys.readouterr()
    rc_cold = main(["check", str(tmp_path), "--no-cache", "--format", "json"])
    assert rc_cold == 1
    cold_payload = json.loads(capsys.readouterr().out)
    cold_diags = [
        (d["rule_id"], d["location"]["line"], d["symbol"]) for d in cold_payload["diagnostics"]
    ]
    assert cold_diags == [("unused-ignore", 6, "CORP001")]

    # Warm run via CLI (uses JSON cache)
    capsys.readouterr()
    assert main(["check", str(tmp_path), "--format", "json"]) == 1
    capsys.readouterr()
    assert main(["check", str(tmp_path), "--format", "json"]) == 1
    warm_payload = json.loads(capsys.readouterr().out)
    warm_diags = [
        (d["rule_id"], d["location"]["line"], d["symbol"]) for d in warm_payload["diagnostics"]
    ]
    assert warm_diags == cold_diags

    # Update custom_rules in pyproject.toml -> cache must invalidate cleanly!
    (tmp_path / "pyproject.toml").write_text(
        """
[tool.asyncvet]
cache-dir = ".asyncvet_cache"

[[tool.asyncvet.custom_rules]]
id = "CORP002"
name = "forbid-other-sdk"
severity = "error"
message = "Use new_sdk."
calls = ["other_sdk.run"]
""",
        encoding="utf-8",
    )
    (tmp_path / "mod.py").write_text(
        """
import other_sdk

async def endpoint() -> None:
    other_sdk.run()
""",
        encoding="utf-8",
    )
    capsys.readouterr()
    assert main(["check", str(tmp_path), "--format", "json"]) == 1
    updated_payload = json.loads(capsys.readouterr().out)
    assert [d["rule_id"] for d in updated_payload["diagnostics"]] == ["CORP002"]


def test_av022_interprocedural_warm_cache_parity(tmp_path: Path) -> None:
    (tmp_path / "svc.py").write_text(
        """
import asyncio

class Store:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()

    async def outer(self) -> None:
        async with self._lock:
            await self.inner()

    async def inner(self) -> None:
        async with self._lock:
            pass
""",
        encoding="utf-8",
    )
    cold = analyze_paths([tmp_path], config=AsyncVetConfig(use_cache=False), root=tmp_path)
    assert [d.rule_id for d in cold.diagnostics] == ["AV022"]

    cache_dir = str(tmp_path / ".cache")
    # Prime cache
    analyze_paths(
        [tmp_path], config=AsyncVetConfig(use_cache=True, cache_dir=cache_dir), root=tmp_path
    )
    # Warm cache hit must preserve inter-procedural AV022
    warm = analyze_paths(
        [tmp_path], config=AsyncVetConfig(use_cache=True, cache_dir=cache_dir), root=tmp_path
    )
    assert [d.rule_id for d in warm.diagnostics] == ["AV022"]
    assert len(warm.diagnostics[0].call_chain) == 2


def test_cli_stats_and_git_diff_since_staged_e2e(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    git_exe = shutil.which("git")
    if git_exe is None:
        pytest.skip("git not installed")

    def _git(*args: str) -> None:
        subprocess.run(
            [git_exe, *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        )

    _git("init")
    _git("config", "user.email", "ci@example.com")
    _git("config", "user.name", "CI")

    utils = tmp_path / "utils.py"
    routes = tmp_path / "routes.py"
    utils.write_text("def sync_helper() -> int:\n    return 1\n", encoding="utf-8")
    routes.write_text(
        "from utils import sync_helper\n\nasync def handle() -> int:\n    return sync_helper()\n",
        encoding="utf-8",
    )
    _git("add", "utils.py", "routes.py")
    _git("commit", "-m", "initial clean")

    # Modify utils.py to add blocking call and stage it; routes.py is UNMODIFIED
    utils.write_text(
        "import time\n\ndef sync_helper() -> int:\n    time.sleep(0.1)\n    return 1\n",
        encoding="utf-8",
    )
    _git("add", "utils.py")

    # --staged --diff-scope impact must surface AV002 on unmodified routes.py!
    capsys.readouterr()
    rc_impact = main(
        ["check", str(tmp_path), "--staged", "--diff-scope", "impact", "--format", "json"]
    )
    assert rc_impact == 1
    impact_json = json.loads(capsys.readouterr().out)
    assert any(
        d["rule_id"] == "AV002" and d["location"]["file"].endswith("routes.py")
        for d in impact_json["diagnostics"]
    )

    # --staged --diff-scope lines should NOT include unmodified routes.py
    capsys.readouterr()
    rc_lines = main(
        ["check", str(tmp_path), "--staged", "--diff-scope", "lines", "--format", "json"]
    )
    assert rc_lines == 0
    lines_json = json.loads(capsys.readouterr().out)
    assert lines_json["diagnostics"] == []

    # Invalid --since ref must return exit code 2
    capsys.readouterr()
    assert main(["check", str(tmp_path), "--since=--upload-pack=evil"]) == 2

    # asyncvet stats --json --top 5
    capsys.readouterr()
    assert main(["stats", str(tmp_path), "--json", "--top", "5"]) == 0
    stats_payload = json.loads(capsys.readouterr().out)
    assert stats_payload["files_scanned"] == 2
    assert stats_payload["async_functions"] == 1
    assert stats_payload["top_blocking_sink_hotspots"][0]["name"] == "time.sleep"
