# Changelog

All notable changes to `asyncvet` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.1] - 2026-12-07

### Added
- `AV005` task-lifetime analysis support for `ast.NamedExpr` (`:=`), `ast.AnnAssign`, tuple unpacking, `asyncio.TaskGroup`, imported/aliased `create_task` callables, local container escape/retention checking, and CPython's `bg.add(t); t.add_done_callback(bg.discard)` pattern.
- `ContextVar`-isolated runtime guard stacks in `AsyncLoopGuard` alongside dynamic `_SAVED_ORIGINALS` save/restore so nested guards, concurrent async tasks, and `pytest.monkeypatch` compose cleanly.
- Path confinement in `discover_python_files` (`is_relative_to(resolved_root)`) and `AsyncLoopGuard._is_allowed_open_target` (`Path.resolve(strict=False).is_relative_to(...)`).
- Support for `ast.TryStar` (`except*`) in `AV007`–`AV010`, multi-level class inheritance BFS resolution in `callgraph.py`, star-import (`__all__`) resolution, chained `__init__.py` re-exports, `with` context manager bindings, `Path / "..."` binary-division types, and `asyncvet init` standalone TOML generation with strict config key validation.
- Real-world corpus validation harness (`scripts/benchmark_corpus.py`) and benchmark report (`docs/REAL_WORLD_VALIDATION.md`) covering `starlette`, `httpx`, `aiosqlite`, and `mcp-python-sdk`.

### Fixed
- Eliminated `AV005` false positives on CPython strong-reference sets and deferred `lambda` walrus (`:=`) scopes, and fixed false negatives when tasks were passed to `logger.info` / `print` / `weakref` / arbitrary helpers or overwritten directly inside loops.
- Hardened `AsyncLoopGuard` against out-of-order same-context exits, concurrent `asyncvet-lag-watchdog` false `TaskLeakError` triggers, inner `pytest.monkeypatch` teardown recursion, and multi-threaded patch teardown races; rejected booleans (`true`/`false`) as integers and invalid UTF-8 bytes cleanly in TOML configuration loading.
- Fixed `AV006` false positives on non-`asyncio` `.gather(...)` methods, small bounded `range(<=20)` comprehensions, and limiters referenced inside nested functions.
- Fixed `AV007` false negatives where an early `return` inside an `except BaseException:` block appeared before a trailing `raise`.
- Fixed `AV004` false positives on user-defined methods named `run_forever` or `run_until_complete` outside `asyncio` event loops.
- Fixed `cli.py` ignoring `config.include` when positional `paths` are omitted, and reduced static analysis runtime via `O(1)` line slicing (`extract_snippet`) and cached per-function AST scope walks.

## [0.1.0] - 2026-12-07

### Added
- Zero-dependency inter-procedural Python AST indexer and BFS call-graph engine (`src/asyncvet/indexer.py`, `src/asyncvet/callgraph.py`) supporting `src/` and flat package layouts, `__init__.py` re-exports, class inheritance, `self` attribute type inference, and thread-offload recognition (`asyncio.to_thread`, `run_in_executor`, `anyio.to_thread.run_sync`, `run_in_threadpool`, `sync_to_async`).
- 12 static rules (`AV001`–`AV012`) covering direct and transitive blocking I/O, synchronous locks in `async def`, nested event-loop runs, dangling or loop-overwritten `create_task()`, unbounded `asyncio.gather(*...)`, swallowed `CancelledError`/`BaseException`, recursive async retries, `return`/`break`/`continue` in async `finally`, `yield` in async-generator cleanup, cross-file unawaited coroutines, and blocking filesystem iterators.
- Tokenizer-safe inline suppressions (`# asyncvet: ignore[AVxxx]`, `# noqa: AVxxx`) and TOML configuration via `pyproject.toml` (`[tool.asyncvet]`) or `asyncvet.toml`.
- Deterministic SHA-256 baseline workflow (`asyncvet baseline`, `--baseline`) for incremental adoption.
- Output formatters for terminal text (with `cp1252`-safe ASCII fallback), JSON, GitHub Actions annotations, and SARIF 2.1.0 with multi-hop `codeFlows`.
- Runtime event-loop guard (`asyncvet.loop_guard`, `AsyncLoopGuard`) and zero-config `pytest11` plugin (`pytest --asyncvet`, `@pytest.mark.asyncvet`, `@pytest.mark.no_asyncvet`, `asyncvet_guard` fixture) catching blocking I/O, event-loop lag, and leaked `asyncio.Task` objects.
- Reusable GitHub Action (`action.yml`) and pre-commit hook definitions (`.pre-commit-hooks.yaml`).
