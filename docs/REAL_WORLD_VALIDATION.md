# Real-World Corpus Validation (`v0.3.0`)

To guard against synthetic-test overfitting and benchmark both **cold** and **incremental warm-cache** performance across modern async Python architectures, `asyncvet` is validated against ten widely used production Python async libraries cloned shallowly (`--depth 1`) and scanned via [scripts/benchmark_corpus.py](../scripts/benchmark_corpus.py).

## Reproducibility

```bash
python scripts/benchmark_corpus.py --repeats 3 --json
```

All measurements below were recorded on Python `3.12.8` (Windows 11, x86_64) using three timed wall-clock runs per mode (cold `--no-cache` vs. warm incremental JSON cache schema `2.3` with `tracemalloc` disabled) followed by one separate `tracemalloc` peak-memory pass. Every entry verified **100% cold-vs-warm diagnostic parity** and **0 parse errors**.

---

## 10-Repository Corpus Results (`v0.3.0` Optimized Benchmark)

| Repository Target | Commit | Files | Functions | Parse Errors | Cold Median (ms) | Warm Median (ms) | Cache Speedup | Peak Memory (MiB) | Diagnostics | Notes |
| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| [`encode/starlette`](https://github.com/encode/starlette) (`starlette/`) | `3b1f01e` | 36 | 519 | 0 | 195.87 | 59.90 | 3.27x | 12.58 | 0 | Zero diagnostics |
| [`encode/httpx`](https://github.com/encode/httpx) (`httpx/`) | `e347fb5` | 23 | 429 | 0 | 239.90 | 32.11 | 7.47x | 11.39 | 0 | Zero diagnostics |
| [`omnilib/aiosqlite`](https://github.com/omnilib/aiosqlite) (`aiosqlite/`) | `9b127ce` | 10 | 130 | 0 | 36.75 | 13.52 | 2.72x | 2.77 | 1 (`AV001`) | 0 in library code; 1 TP in `aiosqlite/tests/smoke.py:498` |
| [`modelcontextprotocol/python-sdk`](https://github.com/modelcontextprotocol/python-sdk) (`src/`) | `77001c9` | 136 | 1,107 | 0 | 700.59 | 176.10 | 3.98x | 48.48 | 2 (`AV008`) | 2 confirmed `AV008` findings; `test_runner.py` -> 0 (`4.38x` warm) |
| [`fastapi/fastapi`](https://github.com/fastapi/fastapi) (`fastapi/`) | `0124309` | 54 | 453 | 0 | 269.79 | 60.37 | 4.47x | 26.20 | 1 (`AV007`) | Conditional `if not ok: raise` after `cm.__exit__` in `fastapi/concurrency.py:40` |
| [`encode/uvicorn`](https://github.com/encode/uvicorn) (`uvicorn/`) | `f2f6590` | 45 | 341 | 0 | 280.84 | 95.33 | 2.95x | 12.41 | 9 (`1 AV005`, `8 AV007`) | 1 local `create_task` in `lifespan/on.py:51`; 8 ASGI protocol error boundaries |
| [`aio-libs/aiohttp`](https://github.com/aio-libs/aiohttp) (`aiohttp/`) | `1f05ba0` | 52 | 1,462 | 0 | 620.68 | 110.39 | 5.62x | 39.58 | 6 (`2 AV006`, `4 AV007`) | `0 AV005`; 2 dynamic `*gather`; 4 `.cancelling()`/`CleanupError` guards |
| [`agronholm/anyio`](https://github.com/agronholm/anyio) (`src/anyio/`) | `ab0a88f` | 46 | 1,030 | 0 | 358.82 | 78.42 | 4.58x | 21.71 | 8 (`AV007`) | `0 AV009`; `0` `_convert_socket_error` FPs; 8 low-level runtime/nursery boundaries |
| [`litestar-org/litestar`](https://github.com/litestar-org/litestar) (`litestar/`) | `e767d69` | 308 | 1,809 | 0 | 822.03 | 211.60 | 3.88x | 58.94 | 11 (`1 AV002`, `1 AV006`, `9 AV007`) | 1 genuine `AV002` in `testing/client/subprocess_client.py:81`; 1 `AV006`; 9 `AV007` cancellation/suppress boundaries |
| [`pydantic/pydantic-ai`](https://github.com/pydantic/pydantic-ai) (`pydantic_ai_slim/pydantic_ai/`) | `5cdc8fa` | 530 | 9,921 | 0 | 4,712.12 | 2,189.57 | 2.15x | 365.93 | 36 (`3 AV006`, `8 AV003`, `25 AV007`) | `0 AV002` (fixed shadowed `requests: CompactionRequests`); 8 `AV003` fast non-awaited `threading` lock guards (`0 AV013`) |

**Totals across the 10 package targets**: **1,240 files**, **17,201 indexed functions**, **0 parse errors**, **100% cold-vs-warm cache parity**, and **0 `AV013` false positives** across all 10 repositories. Production library modules also reported **0 false positives** across `AV001`, `AV002`, `AV004`, `AV005`, `AV008`, `AV009`, `AV010`, `AV011`, `AV012`, and `AV013`.

### Engine Optimization Impact (`v0.3.0` Profiling Sprint)

| Metric | Pre-Optimization (`v0.3.0-dev`) | Post-Optimization (`v0.3.0`) | Speedup | Diagnostic Parity |
| :--- | ---: | ---: | ---: | :---: |
| `pydantic-ai` Cold Median (530 files, 9,921 fns) | `40,929.09 ms` | `4,712.12 ms` | **`8.69x`** | 36 == 36 (100%) |
| `pydantic-ai` Warm Median (incremental JSON cache) | `17,133.19 ms` | `2,189.57 ms` | **`7.82x`** | 36 == 36 (100%) |
| `litestar` Cold / Warm Median (308 files) | `2,229.10 ms` / `3,529.11 ms` | `822.03 ms` / `211.60 ms` | **`2.71x`** / **`16.68x`** | 11 == 11 (100%) |
| `fastapi` Cold / Warm Median (54 files) | `1,749.27 ms` / `701.03 ms` | `269.79 ms` / `60.37 ms` | **`6.48x`** / **`11.61x`** | 1 == 1 (100%) |
| `anyio` Cold / Warm Median (46 files) | `2,571.20 ms` / `674.98 ms` | `358.82 ms` / `78.42 ms` | **`7.17x`** / **`8.61x`** | 8 == 8 (100%) |
| `aiohttp` Cold / Warm Median (52 files) | `4,406.18 ms` / `942.90 ms` | `620.68 ms` / `110.39 ms` | **`7.10x`** / **`8.54x`** | 6 == 6 (100%) |

*(Supplemental targeted check: `mcp-python-sdk/tests/server/test_runner.py` (1 file, 196 functions) runs in `66.87 ms` cold / `15.26 ms` warm (`4.38x`) and reports **0 diagnostics**.)*

---

## Detailed Diagnostic Audit & Root-Cause Engine Fixes

### Corpus-Driven Engine Fix Landed in `v0.3.0` (`indexer.py`)

Scanning `pydantic/pydantic-ai` (`530` files, `9,921` functions) uncovered a subtle symbol-resolution bug:

- **Typed local variable shadowing library imports (`AV002`, `pydantic-ai` -> 1 FP eliminated)**:
  - Pattern seen in `pydantic_ai_slim/pydantic_ai/_run_context.py:1404-1410`: `requests: CompactionRequests | None = self.__dict__.get('_compaction_requests')` followed by `requests.request(...)`, called from `OpenAICompaction.before_model_request`.
  - Root cause: `_resolve_call_candidates` appended `CompactionRequests.request` from the typed local variable **and** still appended the unprefixed raw fallback `"requests.request"`, causing `resolve_blocking_signature` to match `BLOCKING_SIGNATURES["requests.request"]`.
  - Fix: Skip shadowed module-import resolution and bare unprefixed `raw` fallback candidates whenever the receiver head variable has a local or module variable type annotation/binding. Verified by a regression test in [tests/test_type_aware_callgraph.py](../tests/test_type_aware_callgraph.py).

### Audited True Positives & `AV013` Precision Across 10 Repos

1. **`AV013` (`sync-lock-held-across-await`) — `0` False Positives Across 1,240 Files**:
   - In `pydantic/pydantic-ai`, `external_events.py:194`, `models/_batch_model.py` (`self._lock`), and `models/openai/_websocket_holder.py` (`self.lock`, explicitly documented *"Never hold this lock during network I/O"*) acquire synchronous `threading.RLock` / `Lock` inside `async def` (`8` `AV003` hits) to mutate in-memory state briefly and exit `with self.lock:` strictly **before** any `await`. `AV013` cleanly recognized all 8 as non-deadlocking (`0` `AV013` diagnostics across all 10 repos).
2. **`litestar/testing/client/subprocess_client.py:81` (`AV002`) — Confirmed True Positive**:
   - `async def subprocess_async_client` enters synchronous `with run_app(...)`, which calls `subprocess.Popen`, `httpx2.get`, and `time.sleep(retry_timeout)` (defaulting to up to `100s`) directly on the event-loop thread.
3. **`litestar` (`AV006` & `AV007`) and `pydantic-ai` (`AV003`, `AV006`, `AV007`) Boundaries**:
   - **Cancellation cleanup & `contextlib.suppress` boundaries**: `litestar` (`9x AV007` across `channels/`, `di/`, `testing/transport.py`) and `pydantic-ai` (`25x AV007` across `_utils.py`, `_sync_stream.py`, `_agent_graph.py`, `durable_exec/temporal/_toolset.py`, `realtime/`, `agent/`) intentionally catch or suppress `CancelledError`/`BaseException` during low-level task teardown, stream closing, or run recovery hooks.
   - **Dynamic `asyncio.gather(*...)`**: `litestar/channels/plugin.py:380` (`_on_shutdown`) and `pydantic-ai` (`_sync_stream.py:139`, `_utils.py:358`, `capabilities/process_event_stream.py:172`) fan out shutdown/cleanup tasks without a local limiter.
4. **Previously Audited Findings in `aiosqlite`, `mcp-python-sdk`, `fastapi`, `uvicorn`, `aiohttp`, and `anyio`**:
   - **`aiosqlite/tests/smoke.py:498` (`AV001`)** (test file only; `0` in production library), **`mcp-python-sdk/src/mcp/client/streamable_http.py:603,607` (`AV008`)** (confirmed recursive retries in `except`), **`uvicorn/lifespan/on.py:51` (`AV005`)** (local-only `create_task`), and framework `AV007`/`AV006` boundaries remain consistent.
