# Organic Community Growth & Distribution Strategy

`asyncvet` grows by solving a real, recurring production pain point—event-loop stalls and concurrency bugs in async Python—without spam, artificial metrics, or low-quality PR farming.

## Target Audiences & Downstream Integrators

1. **FastAPI / Starlette / aiohttp Backend Teams**: API services where a single sync helper (`requests`, `boto3`, `psycopg2`, `open()`) freezes every concurrent request.
2. **MCP Server & AI Agent Maintainers**: Python `asyncio` + `stdio`/`SSE` servers where blocking I/O or swallowed `CancelledError` hangs tool calls.
3. **Async Library Authors**: Maintainers needing `pytest --asyncvet` in CI to guarantee async APIs never perform accidental blocking calls on the event-loop thread.

## Primary Distribution Channels

- **PyPI (`asyncvet`)**: Zero-dependency package (`uv add --dev asyncvet` / `pip install asyncvet`), plus `pytest11` auto-discovery.
- **GitHub Marketplace Action (`Ammmae0x/asyncvet@v0.1.0`)**: Drop-in SARIF upload to GitHub Code Scanning.
- **pre-commit Hook (`.pre-commit-hooks.yaml`)**: Fast local commit verification.

## Ethical Outreach & Launch Plan

1. **Technical Launch Write-Up**: Publish a reproducible engineering post demonstrating how intra-procedural linters miss 3-hop sync blocking chains and how `asyncvet` catches them statically + via `pytest --asyncvet` (with benchmarks and SARIF output).
2. **Relevant Developer Communities**:
   - Python Discussions / `r/Python` (Show & Tell / tooling thread)
   - FastAPI & Pydantic community channels (real integration example in `examples/fastapi_service/`)
   - MCP Python developer discussions (real integration example in `examples/mcp_agent_loop/`)
   - Hacker News ("Show HN") once PyPI package and initial community feedback stabilize.
3. **Organic Contributor Onboarding**:
   - Maintain curated `good first issue` tickets for high-value library signatures (`sqlalchemy`, `pika`, `PIL`) and AST edge cases.
   - Review every external PR thoroughly against test, `mypy --strict`, and `ruff` gates. Never merge trivial or artificial PRs.
