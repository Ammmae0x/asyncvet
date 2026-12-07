# Roadmap

This roadmap tracks planned technical milestones for `asyncvet`. Community impact and adoption milestones are tracked separately in [docs/impact/ROADMAP.md](docs/impact/ROADMAP.md).

## v0.1.x (Initial Release & Stability)

- [x] Zero-dependency inter-procedural AST indexer and BFS call-graph analyzer
- [x] Static rules `AV001`–`AV012` with positive/negative test coverage
- [x] SARIF 2.1.0 (`codeFlows`), JSON, GitHub Actions, and `cp1252`-safe text formatters
- [x] Deterministic JSON baselines and tokenizer-safe inline suppressions
- [x] Runtime `AsyncLoopGuard` and `pytest11` plugin (`--asyncvet`, markers, `asyncvet_guard` fixture)
- [ ] Publish `v0.1.0` to PyPI via OIDC Trusted Publishing (requires maintainer PyPI setup)
- [ ] Expand third-party signature coverage via community PRs (`sqlalchemy`, `boto3` sub-clients, `pika`, `paramiko`, `PIL`)

## v0.2.0 (Precision & Scale)

- [ ] Incremental AST/index caching across large monorepos (`.asyncvet_cache/`)
- [ ] `asyncio.TaskGroup` inner exception-swallowing and `except*` (`ExceptionGroup`) checks
- [ ] `anyio` and `trio` task-nursery pattern awareness
- [ ] Inter-procedural lock-held-across-`await` detection (sync locks acquired in helper and held over async suspension points)
- [ ] Optional HTML summary report for CI artifacts

## v0.3.0 (Ecosystem Integrations)

- [ ] Editor integration guide + optional LSP diagnostic bridge
- [ ] Framework-specific signature packs (FastAPI, Starlette, aiohttp, MCP Python SDK, Celery/ARQ async workers)
- [ ] `asyncvet doctor` diagnostic command verifying `pytest` plugin registration and config resolution
