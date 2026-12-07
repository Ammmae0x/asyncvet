# Changelog

All notable changes to `asyncvet` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0] - 2026-12-07

### Added
- Zero-dependency inter-procedural Python AST indexer and BFS call-graph engine (`src/asyncvet/indexer.py`, `src/asyncvet/callgraph.py`) supporting `src/` and flat package layouts, `__init__.py` re-exports, class inheritance, `self` attribute type inference, and thread-offload recognition (`asyncio.to_thread`, `run_in_executor`, `anyio.to_thread.run_sync`, `run_in_threadpool`, `sync_to_async`).
- 12 static rules (`AV001`–`AV012`) covering direct and transitive blocking I/O, synchronous locks in `async def`, nested event-loop runs, dangling or loop-overwritten `create_task()`, unbounded `asyncio.gather(*...)`, swallowed `CancelledError`/`BaseException`, recursive async retries, `return`/`break`/`continue` in async `finally`, `yield` in async-generator cleanup, cross-file unawaited coroutines, and blocking filesystem iterators.
- Tokenizer-safe inline suppressions (`# asyncvet: ignore[AVxxx]`, `# noqa: AVxxx`) and TOML configuration via `pyproject.toml` (`[tool.asyncvet]`) or `asyncvet.toml`.
- Deterministic SHA-256 baseline workflow (`asyncvet baseline`, `--baseline`) for incremental adoption.
- Output formatters for terminal text (with `cp1252`-safe ASCII fallback), JSON, GitHub Actions annotations, and SARIF 2.1.0 with multi-hop `codeFlows`.
- Runtime event-loop guard (`asyncvet.loop_guard`, `AsyncLoopGuard`) and zero-config `pytest11` plugin (`pytest --asyncvet`, `@pytest.mark.asyncvet`, `@pytest.mark.no_asyncvet`, `asyncvet_guard` fixture) catching blocking I/O, event-loop lag, and leaked `asyncio.Task` objects.
- Reusable GitHub Action (`action.yml`) and pre-commit hook definitions (`.pre-commit-hooks.yaml`).
