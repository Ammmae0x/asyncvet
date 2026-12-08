# Real-World Corpus Validation (`v0.4.0-dev`)

To guard against synthetic-test overfitting and benchmark both **cold** and **incremental warm-cache** performance across modern async Python architectures, `asyncvet` is validated against twelve widely used production Python async libraries cloned shallowly (`--depth 1`) and scanned via [scripts/benchmark_corpus.py](../scripts/benchmark_corpus.py).

## Reproducibility

```bash
python scripts/benchmark_corpus.py --repeats 3 --json
```

All measurements below were recorded on Python `3.12.8` (Windows 11, x86_64) across all **16 active static rules** (`AV001`–`AV013`, `AV015`–`AV017`) using three timed wall-clock runs per mode (cold `--no-cache` vs. warm incremental JSON cache schema `2.5` with `tracemalloc` disabled) followed by one separate `tracemalloc` peak-memory pass. Every entry verified **100% cold-vs-warm diagnostic parity** and **0 parse errors**.

---

## 12-Repository Corpus Results

| Repository Target | Commit | Files | Functions | Parse Errors | Cold Median (ms) | Warm Median (ms) | Cache Speedup | Peak Memory (MiB) | Diagnostics | Notes |
| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| [`encode/starlette`](https://github.com/encode/starlette) (`starlette/`) | `3b1f01e` | 36 | 519 | 0 | 126.28 | 37.02 | 3.41x | 12.75 | 0 | Zero diagnostics |
| [`encode/httpx`](https://github.com/encode/httpx) (`httpx/`) | `e347fb5` | 23 | 429 | 0 | 98.39 | 28.58 | 3.44x | 11.57 | 0 | Zero diagnostics |
| [`omnilib/aiosqlite`](https://github.com/omnilib/aiosqlite) (`aiosqlite/`) | `9b127ce` | 10 | 130 | 0 | 32.22 | 10.17 | 3.17x | 2.78 | 5 (`1 AV001`, `4 AV017`) | 0 in library code; 1 `AV001` + 4 intentional unclosed/error test fixtures in `aiosqlite/tests/smoke.py:391,440,498,515,523` |
| [`modelcontextprotocol/python-sdk`](https://github.com/modelcontextprotocol/python-sdk) (`src/`) | `77001c9` | 136 | 1,107 | 0 | 514.81 | 260.56 | 1.98x | 48.41 | 2 (`AV008`) | 2 confirmed `AV008` findings; `test_runner.py` -> 0 (`5.38x` warm) |
| [`fastapi/fastapi`](https://github.com/fastapi/fastapi) (`fastapi/`) | `0124309` | 54 | 453 | 0 | 280.73 | 116.63 | 2.41x | 26.23 | 1 (`AV007`) | Conditional `if not ok: raise` after `cm.__exit__` in `fastapi/concurrency.py:40` |
| [`encode/uvicorn`](https://github.com/encode/uvicorn) (`uvicorn/`) | `f2f6590` | 45 | 341 | 0 | 167.04 | 43.20 | 3.87x | 12.48 | 9 (`1 AV005`, `8 AV007`) | 1 local `create_task` in `lifespan/on.py:51`; 8 ASGI protocol error boundaries |
| [`aio-libs/aiohttp`](https://github.com/aio-libs/aiohttp) (`aiohttp/`) | `9129a46` | 52 | 1,462 | 0 | 439.40 | 84.99 | 5.17x | 39.77 | 6 (`2 AV006`, `4 AV007`) | `0 AV005`, `0 AV016`, `0 AV017`; 2 dynamic `*gather`; 4 `.cancelling()`/`CleanupError` guards |
| [`agronholm/anyio`](https://github.com/agronholm/anyio) (`src/anyio/`) | `ab0a88f` | 46 | 1,030 | 0 | 256.59 | 55.44 | 4.63x | 21.78 | 8 (`AV007`) | `0 AV009`, `0 AV017`, `0` `_convert_socket_error` FPs; 8 low-level runtime/nursery boundaries |
| [`litestar-org/litestar`](https://github.com/litestar-org/litestar) (`litestar/`) | `3c73fcc` | 308 | 1,809 | 0 | 810.56 | 222.07 | 3.65x | 59.30 | 12 (`1 AV002`, `1 AV006`, `9 AV007`, `1 AV016`) | 1 genuine `AV002` (`subprocess_client.py:81`), 1 `AV006`, 9 `AV007`, 1 helper-mutated `AV016` |
| [`pydantic/pydantic-ai`](https://github.com/pydantic/pydantic-ai) (`pydantic_ai_slim/pydantic_ai/`) | `f2480fb` | 531 | 9,961 | 0 | 4,614.91 | 817.55 | 5.64x | 368.72 | 36 (`8 AV003`, `3 AV006`, `25 AV007`) | `0 AV002`, `0 AV013`, `0 AV015`, `0 AV016`, `0 AV017`; faster cold & `2.68x` faster warm than `v0.3.0` |
| [`Textualize/textual`](https://github.com/Textualize/textual) (`src/textual/`) | `5e5b7ef` | 247 | 3,617 | 0 | 1,329.97 | 277.44 | 4.79x | 103.21 | 25 (`1 AV001`, `7 AV002`, `4 AV006`, `12 AV007`, `1 AV016`) | True-positive `AV001` (`time.sleep(0)`) & `AV016` busy-wait in `_sleep.py:44`; 7 `builtins.open` `AV002` hops |
| [`strawberry-graphql/strawberry`](https://github.com/strawberry-graphql/strawberry) (`strawberry/`) | `39807a2` | 258 | 1,600 | 0 | 715.92 | 192.39 | 3.72x | 48.26 | 13 (`2 AV005`, `2 AV006`, `9 AV007`) | `0 AV001`, `0 AV002`, `0 AV013`, `0 AV015`, `0 AV017`; GraphQL WS cleanup/gather boundaries |

**Totals across the 12 package targets**: **1,746 files**, **22,458 indexed functions**, **0 parse errors**, **117 total diagnostics**, **100% cold-vs-warm cache parity** (`14/14` targets), and **0 `AV013`, `AV015`, or `AV017` false positives across all production library modules** (`AV004`, `AV008`, `AV009`, `AV010`, `AV011`, `AV012`, `AV013`, `AV015`, and library-code `AV017` report zero false positives).

### Engine Optimization & Cold-Start Recovery (`v0.3.0` -> Wave 2)

| Metric | Pre-Optimization (`v0.3.0-dev`) | `v0.3.0` Baseline | Wave 2 (`v0.4.0-dev`, Schema `2.5`, 16 Rules) | Net Speedup (vs. Pre-Opt) | Diagnostic Parity |
| :--- | ---: | ---: | ---: | ---: | :---: |
| `pydantic-ai` Cold Median (531 files, 9,961 fns) | `40,929.09 ms` | `4,712.12 ms` | **`4,614.91 ms`** (recovered from `8,114.17 ms` Wave 1) | **`8.87x`** | 36 == 36 (100%) |
| `pydantic-ai` Warm Median (incremental JSON cache) | `17,133.19 ms` | `2,189.57 ms` | **`817.55 ms`** (`5.64x` cold-to-warm) | **`20.96x`** | 36 == 36 (100%) |
| `litestar` Cold / Warm Median (308 files) | `2,229.10 ms` / `3,529.11 ms` | `822.03 ms` / `211.60 ms` | **`810.56 ms` / `222.07 ms`** (recovered from `1,166.97 ms` Wave 1) | **`2.75x`** / **`15.89x`** | 12 == 12 (100%) |
| `fastapi` Cold / Warm Median (54 files) | `1,749.27 ms` / `701.03 ms` | `269.79 ms` / `60.37 ms` | **`280.73 ms` / `116.63 ms`** | **`6.23x`** / **`6.01x`** | 1 == 1 (100%) |
| `anyio` Cold / Warm Median (46 files) | `2,571.20 ms` / `674.98 ms` | `358.82 ms` / `80.33 ms` | **`256.59 ms` / `55.44 ms`** | **`10.02x`** / **`12.17x`** | 8 == 8 (100%) |
| `aiohttp` Cold / Warm Median (52 files) | `4,406.18 ms` / `942.90 ms` | `636.55 ms` / `122.98 ms` | **`439.40 ms` / `84.99 ms`** | **`10.03x`** / **`11.09x`** | 6 == 6 (100%) |

*(Supplemental targeted checks: `mcp-python-sdk/tests/server/test_runner.py` (1 file, 196 functions) runs in `42.89 ms` cold / `7.97 ms` warm (`5.38x`) and reports **0 diagnostics**; `aiosqlite` full repo (11 files, 130 functions) runs in `36.21 ms` cold / `12.28 ms` warm (`2.95x`).)*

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
4. **`Textualize/textual` (`src/textual/`) & `strawberry-graphql/strawberry` (`strawberry/`) Audit (`v0.4.0-dev`)**:
   - **`textual/_sleep.py:44-45` (`AV016` + `AV001` True Positives)**: `async def profile_sleep` runs an intentional CPU/timer busy-wait `while perf_counter() - start < sleep_for: sleep(0)` loop inside an `async def`, correctly flagged by both `AV016` and `AV001`.
   - **`textual` (`7x AV002` `builtins.open`, `4x AV006`, `12x AV007`)**: `AV002` traces UI theme/CSS reload and screen push helpers (`_on_css_change`, `push_screen_wait`, `action_show_code`) down to synchronous `builtins.open(...)` reads; `AV007` flags cancellation cleanup handlers across `app.py`, `worker.py`, `timer.py`, and `message_pump.py`.
   - **`strawberry` (`2x AV005`, `2x AV006`, `9x AV007`)**: Reports `0 AV001`, `0 AV002`, `0 AV013`, and `0 AV015` across 258 files; `AV005` flags local tasks awaited via a nested `cancel_tasks()` helper in `streaming.py`, and `AV007` flags WebSocket transport `contextlib.suppress(CancelledError|BaseException)` cleanup.
   - **Precision refinement for `AV016` & sparse cache `2.4`**: The initial 12-repo pass surfaced `8` conservative `AV016` hits where bounded `while` loops mutated `self._attr` cursors (`idx += 1`, `.pop()`, `.popitem()`). Extending `_expr_local_cursor_vars` / `_loop_mutates_local_cursor` in `analyzer.py` eliminated `7/8` cases (`mcp-python-sdk`, `aiohttp`, `pydantic-ai` x5), leaving `textual/_sleep.py:44` (TP) and one helper-method mutation loop in `litestar/stores/memory.py:82`. Pruning sparse optional keys from JSON cache schema `2.4` cut `pydantic-ai` (`531` files, `9,959` functions) warm-cache runtime from `2,189.57 ms` (`v0.3.0`) to `1,143.45 ms`.
5. **Previously Audited Findings in `aiosqlite`, `mcp-python-sdk`, `fastapi`, `uvicorn`, `aiohttp`, and `anyio`**:
   - **`aiosqlite/tests/smoke.py:498` (`AV001`)** (test file only; `0` in production library), **`mcp-python-sdk/src/mcp/client/streamable_http.py:603,607` (`AV008`)** (confirmed recursive retries in `except`), **`uvicorn/lifespan/on.py:51` (`AV005`)** (local-only `create_task`), and framework `AV007`/`AV006` boundaries remain consistent.
6. **`AV017` (`unclosed-async-resource`) Precision Audit (`0` Production Library False Positives)**:
   - Across all 12 repositories (`1,746` files), production library modules reported **`0 AV017` false positives**. Only 4 intentional unclosed/error-path test fixtures in `aiosqlite/tests/smoke.py:391,440,515,523` (`await aiosqlite.connect(...)` without `.close()` inside error/context-manager tests) fired `AV017`.
   - Initial corpus validation surfaced `nonlocal cm = opening` (`pydantic_ai/models/realtime/_openai_protocol.py:1220` where `opening = websockets.connect(...)` is transferred via an outer-scope closure variable) and `nonlocal db` (`aiosqlite/tests/smoke.py:530`). Adding `_collect_external_and_closure_names` (`Global`/`Nonlocal`) and local variable alias tracking in `_check_unclosed_async_resources` (`analyzer.py`) eliminated both false positives cleanly.
