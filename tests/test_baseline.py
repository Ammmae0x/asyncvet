"""Tests for deterministic baseline generation and debt filtering."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from asyncvet.analyzer import analyze_paths
from asyncvet.baseline import BaselineError, filter_by_baseline, load_baseline, write_baseline


def test_baseline_suppresses_existing_and_catches_new_debt(tmp_path: Path) -> None:
    app = tmp_path / "service.py"
    app.write_text(
        """
import time

async def old_endpoint() -> None:
    time.sleep(0.1)
""",
        encoding="utf-8",
    )

    initial = analyze_paths([tmp_path], root=tmp_path)
    assert len(initial.diagnostics) == 1

    baseline_path = tmp_path / ".asyncvet-baseline.json"
    written = write_baseline(baseline_path, initial.diagnostics, root=tmp_path)
    assert written == 1

    payload = json.loads(baseline_path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "1.0"
    assert payload["entries"][0]["file"] == "service.py"

    # Line number shift does not invalidate fingerprint
    app.write_text(
        """
# added header comment
import time

async def old_endpoint() -> None:
    time.sleep(0.1)

async def new_endpoint() -> None:
    time.sleep(0.2)
""",
        encoding="utf-8",
    )
    updated = analyze_paths([tmp_path], root=tmp_path)
    assert len(updated.diagnostics) == 2

    fingerprints = load_baseline(baseline_path)
    remaining = filter_by_baseline(updated.diagnostics, fingerprints)
    assert len(remaining) == 1
    assert remaining[0].location.line == 9


def test_load_missing_or_corrupt_baseline_raises(tmp_path: Path) -> None:
    with pytest.raises(BaselineError):
        load_baseline(tmp_path / "missing.json")

    bad = tmp_path / "bad.json"
    bad.write_text("{not-json", encoding="utf-8")
    with pytest.raises(BaselineError):
        load_baseline(bad)
