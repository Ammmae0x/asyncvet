"""Shared pytest fixtures and pytester plugin enablement."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from asyncvet.analyzer import analyze_paths
from asyncvet.config import AsyncVetConfig
from asyncvet.models import AnalysisReport

pytest_plugins = ["pytester"]


@pytest.fixture
def analyze_source(tmp_path: Path) -> Callable[..., AnalysisReport]:
    """Write a temporary Python snippet and run `analyze_paths` on it."""

    def _run(
        code: str,
        *,
        filename: str = "sample.py",
        config: AsyncVetConfig | None = None,
    ) -> AnalysisReport:
        target = tmp_path / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(code, encoding="utf-8")
        return analyze_paths([tmp_path], config=config or AsyncVetConfig(), root=tmp_path)

    return _run
