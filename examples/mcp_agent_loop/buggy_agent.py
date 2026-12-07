"""Example MCP/agent tool dispatcher with common async reliability bugs."""

from __future__ import annotations

import asyncio


async def audit_log(tool_name: str) -> None:
    await asyncio.sleep(0.01)


class BuggyAgentDispatcher:
    async def call_tool(self, tool_name: str, attempt: int = 0) -> str:
        asyncio.create_task(audit_log(tool_name))
        try:
            await asyncio.sleep(0.01)
            return f"ok:{tool_name}"
        except asyncio.CancelledError:
            return "cancelled"
        except TimeoutError:
            return await self.call_tool(tool_name, attempt + 1)

    async def run_batch(self, tools: list[str]) -> list[str]:
        return await asyncio.gather(*(self.call_tool(t) for t in tools))
