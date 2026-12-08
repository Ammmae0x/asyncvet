# Changelog

All notable changes to `asyncvet` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Blocking call signatures and factory return-type tracking (`_KNOWN_RETURN_TYPES`) for `grpc.insecure_channel` / `grpc.secure_channel`, `dns.resolver` / `dns.resolver.Resolver` / `get_default_resolver`, `ldap3.Connection` / `ldap3.Server`, and `paramiko.SFTPClient` (`get`, `put`, `listdir`, `open_sftp`, `from_transport`) with clean `grpc.aio` and `dns.asyncresolver` controls (contributed by @techkayacodes in #21, closing #17).

## [0.3.0] - 2026-12-08

### Added
- **Zero-dependency Language Server (`asyncvet lsp`)**: Implemented a pure-stdlib JSON-RPC 2.0 `stdio` Language Server (`src/asyncvet/lsp.py`) with bounded `16 MiB` `Content-Length` framing, `-32700` parse-error recovery, Windows/POSIX `file://` URI handling, persistent in-memory `ProjectIndex` with sub-second (`~1.5 ms` on a 180-file workspace) single-module `didOpen`/`didChange` updates (`update_module_in_index`), reverse-call-graph invalidation (`compute_impacted_scope`) and disk cache updates on `didSave`, mid-keystroke `SyntaxError` state preservation, and `relatedInformation` pointing to inter-procedural `AV002`/`AV004` hops, plus [docs/EDITOR_INTEGRATION.md](docs/EDITOR_INTEGRATION.md).
- **High-signal deadlock rule `AV013` (`sync-lock-held-across-await`)**: Detects acquiring a synchronous threading lock (`threading.Lock`, `RLock`, `Semaphore`, `BoundedSemaphore`, `Condition`, including `self._lock` attributes and module-level locks) and executing `await`, `async with`, or `async for` while holding the lock—supporting both `with lock:` and `lock.acquire()`/`lock.release()` (`finally: lock.release()`) with zero false positives on `asyncio`/`anyio`/`trio` locks or locks released before awaiting ([docs/rules/AV013.md](docs/rules/AV013.md)).
- **Call-graph visualizer (`asyncvet graph`)**: Added `src/asyncvet/graph.py` and `asyncvet graph [--format ascii|mermaid|dot] [--all]` rendering multi-hop blocking chains or bounded full project call graphs with Mermaid/DOT label sanitization.
- **CI & developer ergonomics**: Added GitLab Code Quality output (`--format gitlab`) using deterministic baseline fingerprints, rule frequency summaries (`--statistics` in text & JSON), and enhanced `asyncvet explain <RULE_ID> [--json]` with inline suppression syntax and valid rule hints.
- **10-repo validation corpus & performance optimization sprint**: Expanded `scripts/benchmark_corpus.py` and `docs/REAL_WORLD_VALIDATION.md` to 10 production async repositories (`starlette`, `httpx`, `aiosqlite`, `mcp-python-sdk`, `fastapi`, `uvicorn`, `aiohttp`, `anyio`, `litestar`, `pydantic-ai` — 1,240 files, 17,201 indexed functions, 0 parse errors, 0 `AV013` false positives), and eliminated $O(N^2)$ indexing/call-graph bottlenecks—cutting `pydantic-ai` (`530` files, `9,921` functions) cold analysis from `40.93s` to `4.71s` (`8.69x`) and warm analysis from `17.13s` to `2.19s` (`7.82x`) and fixing `litestar` warm caching (`3.53s` -> `0.21s`, `16.68x`) with 100% bit-for-bit diagnostic parity.

### Fixed
- **Typed local variable shadowing (`indexer.py`)**: Prevented typed local/module variables (such as `requests: CompactionRequests | None` seen in `pydantic-ai`) from falling back to bare global module names like `requests.request`, and avoided shadowing `AV003`/`AV013` module-level lock names when a local async lock shares the same identifier.
- **Engine algorithmic & cache fast paths (`indexer.py`, `callgraph.py`, `analyzer.py`, `cache.py`, `config.py`)**: Replaced $O(M \cdot I)$ prefix scans in `_resolve_sibling_imports` and repeated class-closure recomputations in `_build_class_hierarchy` with linear/memoized indexes, added reverse-reachability pre-filtering in `callgraph.py`, skipped leaf AST subtrees via single-pass scope summaries in `_scan_own_scope_summary`, fast-pathed files without suppression comments in `parse_inline_suppressions`, and upgraded `CACHE_SCHEMA_VERSION` to `"2.3"` using racy-mtime-guarded `(file_size, file_mtime_ns)` checks (`2s` safety window) so clean warm runs avoid re-reading `.py` source bytes.

## [0.2.0] - 2026-12-08

### Added
- **Type-aware `Protocol` & `ABC` call-graph dispatch (`#12`)**: Resolve concrete project implementations for explicit and structural `typing.Protocol` interfaces and `abc.ABC` (`@abstractmethod`) base classes (capped by `MAX_DISPATCH_FANOUT = 8`) with concrete `[impl]` hops in `AV002` chains and SARIF `codeFlows`.
- **Cross-file return-type propagation, DI narrowing & wrappers**: Propagate explicit return annotations and constructor return inference across modules, unwrap `Optional`/`|`/`Union`/`Annotated`/`ClassVar`/`Final`, narrow FastAPI `Depends(...)` and Litestar `Provide(...)` parameters, trace `@property` / `@cached_property` attribute calls, and distinguish direct vs. offloaded `functools.partial(...)` calls.
- **Expanded blocking signature matrix & async disambiguation (`#1`, `#2`)**: Added signatures for `PIL.Image`, `yaml` (`load`/`safe_load`/`dump`), `zipfile`, `tarfile` (`tarfile.open` and `tarfile.TarFile`), `shutil` archives, `pika`, `kafka-python`, `confluent_kafka`, `pymysql`, synchronous `sqlalchemy`, and synchronous `redis`, while disambiguating async clients (`redis.asyncio`, `sqlalchemy.ext.asyncio`, `httpx.AsyncClient`, `aiohttp.ClientSession`, `motor`, `aioboto3`) cleanly.
- **Incremental JSON AST cache (`cache.py`) & `O(1)` property guard**: Added versioned (`schema_version = "2.1"`), SHA-256-keyed, atomic JSON AST/summary cache (`--cache-dir`, `--no-cache`, `[tool.asyncvet] cache-dir`), preserving exact cold-vs-warm diagnostic parity with `2.5x`–`9.5x` warm speedups.
- **CI adoption ergonomics**: Added `--generate-baseline` (atomic writes with cross-OS POSIX fingerprint normalization), baseline resolved/suppressed diff counts, NUL-delimited `--changed-since <git-ref>` reverse-call-graph diff scoping (handling renames, spaces/non-ASCII filenames, shallow-clone hints, and multi-target roots), and `asyncvet doctor [--json]` environment/plugin diagnostics (`#4`).
- **8-repo validation corpus & concurrency stress suite**: Expanded `scripts/benchmark_corpus.py` and `docs/REAL_WORLD_VALIDATION.md` across `starlette`, `httpx`, `aiosqlite`, `mcp-python-sdk`, `fastapi`, `uvicorn`, `aiohttp`, and `anyio`, plus 35-task and 4-thread concurrent `AsyncLoopGuard` stress tests.

### Fixed
- **Control-flow-aware & `NoReturn` `AV007` (`#11`)**: Recognize deferred post-`try` and `except*` (`TryStar`) re-raises (excluding `global`/`nonlocal` or `finally`-clobbered holders) plus inter-procedural `-> NoReturn` / `typing.Never` helper delegates (`14` `anyio` false positives eliminated), while catching `contextlib.suppress(CancelledError|BaseException)` and preserving strict flagging of partial swallows.
- **Concrete interface dispatch completeness**: Exclude incomplete `ABC` subclasses leaving inherited `@abstractmethod` members unimplemented from concrete Protocol/ABC call-graph fan-out.
- **Context-scoped runtime task-leak attribution (`guard.py`)**: Track tasks created within each active `AsyncLoopGuard` scope via `asyncio.BaseEventLoop.create_task` and `Task.get_context()` so concurrent sibling tasks spawned outside a guarded scope are never misattributed or cancelled.
- **Corpus-driven `AV005` & `AV009` fixes**: Preserved `AV005` variable lifetime across mutually exclusive `if`/`elif`/`else` and `match` branches retained afterwards (`aiohttp`), and excluded `break`/`continue` belonging to loops declared inside `finally:` in `AV009` (`anyio`) while still catching `return` and outer-loop escapes.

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
