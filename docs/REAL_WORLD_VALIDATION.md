# Real-World Corpus Validation (`v0.2.0`)

To guard against synthetic-test overfitting and benchmark both **cold** and **incremental warm-cache** performance, `asyncvet` is validated against eight widely used production Python async libraries cloned shallowly (`--depth 1`) and scanned via [scripts/benchmark_corpus.py](../scripts/benchmark_corpus.py).

## Reproducibility

```bash
python scripts/benchmark_corpus.py --repeats 3 --json
```

All measurements below were recorded on Python `3.12.8` (Windows 11, x86_64) using three timed wall-clock runs per mode (cold `--no-cache` vs. warm incremental JSON cache with `tracemalloc` disabled) followed by one separate `tracemalloc` peak-memory pass. Every entry verified **100% cold-vs-warm diagnostic parity**.

---

## 8-Repository Corpus Results (`v0.2.0` @ `db93cda` / `1c163c7`)

| Repository Target | Commit | Files | Functions | Parse Errors | Cold Median (ms) | Warm Median (ms) | Cache Speedup | Peak Memory (MiB) | Diagnostics | Notes |
| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| [`encode/starlette`](https://github.com/encode/starlette) (`starlette/`) | `3b1f01e` | 36 | 519 | 0 | 273.61 | 84.00 | 3.26x | 12.48 | 0 | Zero diagnostics |
| [`encode/httpx`](https://github.com/encode/httpx) (`httpx/`) | `e347fb5` | 23 | 429 | 0 | 185.60 | 53.31 | 3.48x | 11.21 | 0 | Zero diagnostics |
| [`omnilib/aiosqlite`](https://github.com/omnilib/aiosqlite) (`aiosqlite/`) | `9b127ce` | 10 | 130 | 0 | 61.33 | 17.96 | 3.42x | 2.77 | 1 (`AV001`) | 0 in library code; 1 TP in `aiosqlite/tests/smoke.py:498` |
| [`modelcontextprotocol/python-sdk`](https://github.com/modelcontextprotocol/python-sdk) (`src/`) | `77001c9` | 136 | 1,107 | 0 | 1,004.89 | 309.75 | 3.24x | 48.34 | 2 (`AV008`) | 2 confirmed `AV008` findings; `test_runner.py` -> 0 (`#11` verified) |
| [`fastapi/fastapi`](https://github.com/fastapi/fastapi) (`fastapi/`) | `0124309` | 54 | 453 | 0 | 391.38 | 152.66 | 2.56x | 26.20 | 1 (`AV007`) | Conditional `if not ok: raise` after `cm.__exit__` in `fastapi/concurrency.py:40` |
| [`encode/uvicorn`](https://github.com/encode/uvicorn) (`uvicorn/`) | `f2f6590` | 45 | 341 | 0 | 300.63 | 85.69 | 3.51x | 12.69 | 9 (`1 AV005`, `8 AV007`) | 1 local `create_task` in `lifespan/on.py:51`; 8 ASGI protocol error boundaries |
| [`aio-libs/aiohttp`](https://github.com/aio-libs/aiohttp) (`aiohttp/`) | `1f05ba0` | 52 | 1,462 | 0 | 723.30 | 159.75 | 4.53x | 39.34 | 9 (`2 AV006`, `7 AV007`) | `0 AV005` after branch fix; 2 dynamic `*gather`; 7 `.cancelling()`/`CleanupError` guards |
| [`agronholm/anyio`](https://github.com/agronholm/anyio) (`src/anyio/`) | `ab0a88f` | 46 | 1,030 | 0 | 493.87 | 118.47 | 4.17x | 21.49 | 8 (`AV007`) | `0 AV009`; `0` `_convert_socket_error` FPs (14 eliminated via `NoReturn`); 8 low-level runtime/nursery boundaries |

**Totals across the 8 package targets**: **402 files**, **5,471 indexed functions**, **0 parse errors**, **100% cache parity**, and **0 false positives** for `AV001`, `AV002`, `AV003`, `AV004`, `AV005`, `AV008`, `AV009`, `AV010`, `AV011`, and `AV012` on production library modules (with `anyio`/`uvicorn` re-benchmarked at `1c163c7`).

*(Supplemental targeted check: `mcp-python-sdk/tests/server/test_runner.py` (1 file, 196 functions) runs in 105.97ms cold / 11.13ms warm (`9.52x`) and reports **0 diagnostics**, confirming `#11` eliminated both `v0.1.0` `AV007` false positives.)*

---

## Detailed Diagnostic Audit & Root-Cause Engine Fixes

### Corpus-Driven Engine Fixes Landed in `v0.2.0` (`db93cda`)

Running `asyncvet` across `aiohttp` and `anyio` uncovered two genuine intra-procedural AST flaws that were fixed cleanly with regression tests rather than repo-specific suppressions:

1. **Mutually exclusive `if`/`elif`/`else` `create_task` branches (`AV005`, `aiohttp` -> 3 FPs eliminated)**:
   - Pattern seen in `aiohttp/_websocket/writer.py:105`, `aiohttp/connector.py:1197`, and `aiohttp/client_reqrep.py:1173`: assigning the same variable name across mutually exclusive Python-version branches (`if sys.version_info >= (3, 14): task = asyncio.create_task(...) ... else: task = asyncio.create_task(...)`) before storing `self._background_tasks.add(task)` / `self._writer = task`.
   - Root cause: `_find_next_rebind_idx` treated a later branch assignment as sequentially overwriting an earlier mutually-exclusive branch. Tracking `_BranchPath` (`If` / `Match` arm tuples) across `_collect_scope_events_ordered` lets `_is_task_var_retained` ignore mutually exclusive sibling branches while preserving soundness against real sequential overwrites and cross-branch non-retention.
2. **Loops declared inside `finally:` (`AV009`, `anyio` -> 1 FP eliminated)**:
   - Pattern seen in `anyio/src/anyio/to_interpreter.py:218`: `while idle_workers: if ...: break` nested inside a `finally:` block.
   - Root cause: `_walk_own_scope` flagged every `Break` and `Continue` under `finally:`, even when targeting an inner loop enclosed within `finally:` rather than escaping `finally:` into an outer loop. Replacing that traversal with `_walk_finally_control_flow` suppresses `Break`/`Continue` bound to loops declared inside `finally:` while still flagging `Return`, `Yield`, `YieldFrom`, and outer-loop jumps (including `for...else` jumps).

### Audited True Positives & Known `AV006`/`AV007` Precision Boundaries

1. **`aiosqlite/aiosqlite/tests/smoke.py:498` (`AV001`) — Confirmed True Positive (test file)**:
   - Calls `sqlite3.connect(self.db)` directly inside `async def test_backup_sqlite`. Production `aiosqlite` library code produces 0 diagnostics.
2. **`mcp-python-sdk/src/mcp/client/streamable_http.py:603, 607` (`AV008`) — Confirmed True Positives**:
   - Calls `await self._handle_reconnection(...)` recursively from within `except` handlers (lines 603 and 607).
3. **`uvicorn/uvicorn/lifespan/on.py:51` (`AV005`) — True Heuristic Finding**:
   - `main_lifespan_task = loop.create_task(self.main())` stores the task only in a local variable (`# noqa: F841`) inside `startup()`, dropping the local binding once `startup()` returns.
4. **Top-Level Protocol & Framework Runtime Boundaries (`uvicorn`, `fastapi`, `aiohttp`, `anyio` — `AV007` & `AV006`)**:
   - **ASGI protocol error isolation (`uvicorn` 8x `AV007`)**: `run_asgi` and `LifespanOn.main` catch `BaseException` at the top of connection/lifespan servers to log, emit HTTP 500, and close transports without crashing the server process.
   - **Sync context-manager bridge (`fastapi/concurrency.py:40`, 1x `AV007`)**: `if not ok: raise` delegates suppression decisions to an arbitrary synchronous `cm.__exit__(...)` return value, which static AST analysis conservatively flags.
   - **Sibling vs. outer cancellation guards (`aiohttp` 7x `AV007`)** & **cleanup shutdown gathers (`aiohttp` 2x `AV006`)**: `if (task := asyncio.current_task()) and task.cancelling(): raise` intentionally re-raises only when the outer task is actively cancelling, while `aiohttp/web_app.py:444` collects exceptions into `CleanupError`. `connector.py:520` and `web_server.py:136` fan out dynamically with `asyncio.gather(*...)`.
3. **Inter-procedural `NoReturn` / `Never` helper tracking (`AV007`, `anyio` -> 14 FPs eliminated in `1c163c7`)**:
   - Pattern seen in `anyio/src/anyio/_backends/_trio.py`: `except BaseException as exc: self._convert_socket_error(exc)` where `_convert_socket_error` is annotated `-> NoReturn`.
   - Fix: Index `is_noreturn` across functions/methods (`NoReturn`, `Never`, `typing.*`, `typing_extensions.*`), store required `noreturn_call_groups` cleanly in cache schema `2.1`, and resolve direct/inherited helpers live against `ProjectIndex` so cached callers react immediately if a helper loses `-> NoReturn`. Remaining `8` `AV007` hits in `anyio` are low-level runtime/nursery/test-harness cancellation boundaries or `isinstance(exc, Exception)`/`isinstance(exc, OSError)` discriminators (`_asyncio.py`, `_trio.py:995`, `_core/_sockets.py:420`, `from_thread.py:281`, `streams/tls.py:384`).
