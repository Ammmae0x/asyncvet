"""Runnable demonstration of `asyncvet` pytest runtime guards."""

from __future__ import annotations

import asyncio
import time

import pytest


@pytest.mark.asyncvet(max_lag_ms=50.0)
async def test_offloaded_work_passes_runtime_guard() -> None:
    result = await asyncio.to_thread(lambda: (time.sleep(0.005), "done")[1])
    assert result == "done"
