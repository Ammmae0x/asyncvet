# MCP / Async Agent Loop Example

Demonstrates common async concurrency bugs in Python agent and MCP server loops:
- Unbounded `asyncio.gather(*...)` tool fan-out (`AV006`)
- Dangling `create_task` references (`AV005`)
- Swallowing `asyncio.CancelledError` (`AV007`)
- Recursive `await self.call_tool(...)` retry (`AV008`)

Run:

```bash
asyncvet check examples/mcp_agent_loop/buggy_agent.py
asyncvet check examples/mcp_agent_loop/fixed_agent.py
```
