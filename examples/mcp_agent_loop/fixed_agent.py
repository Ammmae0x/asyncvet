"""Fixed MCP/agent tool dispatcher with bounded concurrency and safe cancellation."""

from __future__ import annotations

import asyncio


async def audit_log(tool_name: str) -> None:
    await asyncio.sleep(0.01)


class FixedAgentDispatcher:
    def __init__(self, max_concurrency: int = 4) -> None:
        self._sem = asyncio.Semaphore(max_concurrency)
        self._bg_tasks: set[asyncio.Task[None]] = set()

    async def call_tool(self, tool_name: str, max_retries: int = 3) -> str:
        task = asyncio.create_task(audit_log(tool_name))
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

        for attempt in range(max_retries + 1):
            try:
                async with self._sem:
                    await asyncio.sleep(0.01)
                    return f"ok:{tool_name}"
            except asyncio.CancelledError:
                raise
            except TimeoutError:
                if attempt == max_retries:
                    raise
                await asyncio.sleep(0.02 * (attempt + 1))
        raise RuntimeError("unreachable")

    async def run_batch(self, tools: list[str]) -> list[str]:
        return await asyncio.gather(*(self.call_tool(t) for t in tools))
