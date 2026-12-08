# Real-World Corpus Validation (`v0.5.0`)

To guard against synthetic-test overfitting and benchmark **cold sequential (`--jobs 1`)**, **cold parallel (`--jobs auto`)**, and **incremental warm-cache** performance across modern async Python architectures, `asyncvet` is validated against fourteen widely used production Python async libraries cloned shallowly (`--depth 1`) and scanned via [scripts/benchmark_corpus.py](../scripts/benchmark_corpus.py).

## Reproducibility

```bash
python scripts/benchmark_corpus.py --repeats 3 --json
```

All measurements below were recorded on Python `3.12.8` (Windows 11, x86_64) across all **18 active static rules** (`AV001`–`AV013`, `AV015`–`AV019`, with `AV014` reserved) using three timed wall-clock runs per mode (cold `--jobs 1 --no-cache`, cold `--jobs auto --no-cache`, and warm incremental JSON cache schema `2.6` with `tracemalloc` disabled) followed by one separate `tracemalloc` peak-memory pass. Every entry verified **100% diagnostic parity across `--jobs 1`, `--jobs auto`, and warm cache** (`16/16` targets) and **0 parse errors**.

---

## 14-Repository Corpus Results

| Repository Target | Commit | Files | Functions | Parse Errors | Cold `--jobs 1` (ms) | Cold `--jobs auto` (ms) | Parallel Speedup | Warm Cache (ms) | Cache Speedup | Peak Memory (MiB) | Diagnostics | Notes |
| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| [`encode/starlette`](https://github.com/encode/starlette) (`starlette/`) | `3b1f01e` | 36 | 519 | 0 | 282.65 | 337.32 | 0.84x* | 140.24 | 2.02x | 12.54 | 0 | Zero diagnostics (`<48` files single-process) |
| [`encode/httpx`](https://github.com/encode/httpx) (`httpx/`) | `e347fb5` | 23 | 429 | 0 | 197.22 | 153.05 | 1.29x* | 47.03 | 4.19x | 11.41 | 0 | Zero diagnostics (`<48` files single-process) |
| [`omnilib/aiosqlite`](https://github.com/omnilib/aiosqlite) (`aiosqlite/`) | `9b127ce` | 10 | 130 | 0 | 72.06 | 97.29 | 0.74x* | 16.40 | 4.39x | 2.78 | 5 (`1 AV001`, `4 AV017`) | `0` in library code; 5 intentional test fixtures in `tests/smoke.py` |
| [`modelcontextprotocol/python-sdk`](https://github.com/modelcontextprotocol/python-sdk) (`src/`) | `77001c9` | 136 | 1,107 | 0 | 1,243.22 | 1,252.31 | 0.99x | 183.80 | 6.76x | 48.85 | 3 (`2 AV008`, `1 AV018`) | 2 true `AV008` + 1 true `AV018` (`streamable_http.py:980`); `test_runner.py` -> 0 |
| [`fastapi/fastapi`](https://github.com/fastapi/fastapi) (`fastapi/`) | `0124309` | 54 | 453 | 0 | 365.78 | 393.35 | 0.93x* | 222.56 | 1.64x | 26.23 | 1 (`AV007`) | Adaptive `auto` avoids spawn overhead (`54 < 96`); 1 `AV007` in `concurrency.py:40` |
| [`encode/uvicorn`](https://github.com/encode/uvicorn) (`uvicorn/`) | `f2f6590` | 45 | 341 | 0 | 357.41 | 354.60 | 1.01x* | 61.05 | 5.85x | 12.60 | 9 (`1 AV005`, `8 AV007`) | 1 local `create_task` in `lifespan/on.py:51`; 8 ASGI protocol error boundaries |
| [`aio-libs/aiohttp`](https://github.com/aio-libs/aiohttp) (`aiohttp/`) | `9129a46` | 52 | 1,462 | 0 | 990.27 | 1,048.38 | 0.94x* | 156.21 | 6.34x | 40.32 | 6 (`2 AV006`, `4 AV007`) | `0 AV005`/`AV016`/`AV017`/`AV018`/`AV019`; 2 dynamic `*gather`; 4 `AV007` guards |
| [`agronholm/anyio`](https://github.com/agronholm/anyio) (`src/anyio/`) | `ab0a88f` | 46 | 1,030 | 0 | 512.80 | 508.61 | 1.01x* | 81.30 | 6.31x | 21.80 | 8 (`AV007`) | `0 AV009`/`AV017`/`AV018`/`AV019`; 8 low-level runtime/nursery boundaries |
| [`litestar-org/litestar`](https://github.com/litestar-org/litestar) (`litestar/`) | `3c73fcc` | 308 | 1,809 | 0 | 1,316.07 | 1,160.39 | 1.13x | 324.96 | 4.05x | 59.42 | 12 (`1 AV002`, `1 AV006`, `9 AV007`, `1 AV016`) | 1 true `AV002` (`subprocess_client.py:81`), `0 AV018`/`AV019` |
| [`pydantic/pydantic-ai`](https://github.com/pydantic/pydantic-ai) (`pydantic_ai_slim/pydantic_ai/`) | `3fe2194` | 531 | 9,988 | 0 | 8,000.98 | 4,797.09 | **1.67x** | 1,156.77 | **6.92x** | 369.88 | 38 (`8 AV003`, `3 AV006`, `25 AV007`, `2 AV018`) | 2 true `AV018` (`agent/__init__.py:5341`, `_agent_graph.py:4737`); `0 AV013`/`AV015`/`AV017`/`AV019` |
| [`Textualize/textual`](https://github.com/Textualize/textual) (`src/textual/`) | `5e5b7ef` | 247 | 3,617 | 0 | 8,009.72 | 6,900.62 | **1.16x**† | 3,617.85 | 2.21x | 103.26 | 26 (`1 AV001`, `7 AV002`, `4 AV006`, `12 AV007`, `1 AV016`, `1 AV019`) | 1 true `AV019` (`src/textual/command.py:1100`); `AV001`+`AV016` busy-wait in `_sleep.py:44` |
| [`strawberry-graphql/strawberry`](https://github.com/strawberry-graphql/strawberry) (`strawberry/`) | `39807a2` | 258 | 1,600 | 0 | 4,563.36 | 1,433.04 | **3.18x** | 1,257.15 | 3.63x | 48.27 | 13 (`2 AV005`, `2 AV006`, `9 AV007`) | `0 AV001`/`AV002`/`AV013`/`AV015`/`AV017`/`AV018`/`AV019` |
| [`MagicStack/asyncpg`](https://github.com/MagicStack/asyncpg) (`asyncpg/`) | `13b0191` | 22 | 408 | 0 | 982.88 | 1,095.63 | 0.90x* | 215.71 | 4.56x | 12.03 | 20 (`7 AV002`, `2 AV004`, `5 AV006`, `4 AV007`, `1 AV008`, `1 AV018`) | 1 textbook `AV018` (`connection.py:164`), 1 recursive `AV008` (`connection.py:2110`), test-cluster `AV002`/`AV004` |
| [`python-websockets/websockets`](https://github.com/python-websockets/websockets) (`src/websockets/`) | `52b100c` | 52 | 586 | 0 | 1,964.69 | 2,060.62 | 0.95x* | 358.92 | 5.47x | 23.36 | 6 (`AV007`) | `0 AV001`–`AV006`, `0 AV008`–`AV019`; 6 intentional protocol/nursery `AV007` teardown handlers |

*\*Targets with fewer than `96` files stay single-process under adaptive `--jobs auto` scaling (`max(1, file_count // 48)`) to avoid Windows `spawn` process-startup overhead; timing differences on those rows reflect normal host jitter.*
*†On an unloaded pass of `textual` (`247` files, `3,617` functions), cold `--jobs 1` measured `2,317.03 ms` vs. cold `--jobs auto` `1,302.40 ms` (`1.78x`, warm `299.54 ms`, `7.74x`).*

**Totals across the 14 package targets**: **1,820 files**, **23,479 indexed functions**, **0 parse errors**, **147 total diagnostics**, **100% parity across `--jobs 1`, `--jobs auto`, and warm cache (`16/16` targets)**, and **0 `AV013`, `AV015`, `AV018`, or `AV019` false positives across all 14 production repositories** (and `0` `AV017` false positives in production library modules).

*(Supplemental targeted checks: `mcp-python-sdk/tests/server/test_runner.py` (1 file, 196 functions) runs in `89.71 ms` cold / `10.93 ms` warm (`8.21x`) with `0` diagnostics; `aiosqlite` full repo (11 files, 130 functions) runs in `93.63 ms` cold / `47.30 ms` warm with the same 5 `tests/smoke.py` diagnostics.)*

---

## Detailed Diagnostic Audit & Root-Cause Engine Fixes

### `AV018` (`shared-state-race-across-await`) & `AV019` (`unclosed-async-generator`) Forensic Audit Across 14 Repos (`v0.5.0`)

Across all **1,820 files / 23,479 functions**, `AV018` and `AV019` emitted **5 total diagnostics — all 5 verified true positives (`0` false positives)**:

1. **`MagicStack/asyncpg` — `asyncpg/connection.py:164` (`AV018`, Confirmed True Positive)**:
   - `add_listener` executes `if channel not in self._listeners: await self.fetch('LISTEN ...'); self._listeners[channel] = set()`. Two concurrent callers registering callbacks on the same new channel both pass the membership guard, yield at `await`, and the second overwrites `self._listeners[channel] = set()`, silently dropping the first callback.
2. **`modelcontextprotocol/python-sdk` — `src/mcp/server/streamable_http.py:980` (`AV018`, Confirmed True Positive)**:
   - `replay_sender` checks `if stream_id and stream_id not in self._request_streams:`, awaits `_mint_priming_event(...)` and `sse_stream_writer.send(...)`, and then overwrites `self._request_streams[stream_id] = anyio.create_memory_object_stream(...)` without an async lock (adjacent code comments even note the pre-existing reconnect race window).
3. **`pydantic/pydantic-ai` — `pydantic_ai_slim/pydantic_ai/agent/__init__.py:5341` (`AV018`, Confirmed True Positive)**:
   - `_RunModelResources.enter_model` checks `if model_identity in self.entered_model_ids: return`, yields at `await self._stack.enter_async_context(selected_model)`, and only afterward adds `model_identity` to `self.entered_model_ids` — allowing concurrent invocations to enter the same model context twice.
4. **`pydantic/pydantic-ai` — `pydantic_ai_slim/pydantic_ai/_agent_graph.py:4737` (`AV018`, Confirmed True Positive)**:
   - `_record_instructions_and_settings` executes `self._resolved_loaded_parts |= await _get_loaded_instructions(...)`, evaluating `self._resolved_loaded_parts` before the `await` and writing back after.
5. **`Textualize/textual` — `src/textual/command.py:1100` (`AV019`, Confirmed True Positive)**:
   - `_gather_commands` constructs `search_routine = self._search_for(search_value)`, aliases `search_results = search_routine.__aiter__()`, manually steps it with `await search_results.__anext__()` and `await search_routine.asend(...)`, and exits early via `if worker.is_cancelled: break` without `contextlib.aclosing(...)` or `await search_routine.aclose()`.

#### Root-Cause Refinements Driven by the 14-Repo Audit (`src/asyncvet/dataflow.py` & `src/asyncvet/parallel.py`)
The initial 14-repo pass surfaced 4 subtle heuristic issues, all fixed at engine root cause with TDD regression tests in [tests/test_v050_rules.py](../tests/test_v050_rules.py) and [tests/test_parallel.py](../tests/test_parallel.py):
- **Call-argument over-tainting (`aiohttp/test_utils.py:111`, 1 FP eliminated)**: Restricted `AV018` stale-read taint so passing `self.<attr>` as an argument to arbitrary constructors/factories (`self.socket_factory(..., self.port)` -> `SockSite(..., sock=_sock)`) no longer taints unrelated downstream objects, and cleared prior reads when `self.<attr>` is overwritten before `await`.
- **Atomic drain + non-destructive rollback (`pydantic-ai/realtime/_session.py:3461`, 1 FP eliminated)**: Recognized simultaneous tuple-unpack drains (`calls, self._tool_rounds_over = self._tool_rounds_over, []`) and empty-range slice insertions (`self._tool_rounds_over[:0] = calls`) as non-overwriting rollbacks rather than lost-update races.
- **Idempotent removal methods (`mcp-python-sdk/streamable_http.py:472,1101`, 2 FPs eliminated)**: Excluded idempotent 2-argument `.pop(key, default)` and `.discard(key)` from `AV018` check-then-act races while keeping 1-argument `.pop(key)`, `del`, `.remove()`, and subscript overwrites flagged.
- **`__aiter__()` alias deduplication (`textual/command.py:1100,1101`, 1 duplicate eliminated)**: Linked `alias = gen.__aiter__()` and `alias = aiter(gen)` to the underlying generator ID so stepping/closing via either name tracks a single resource and emits one diagnostic.
- **Adaptive `"auto"` parallel worker scaling (`parallel.py`)**: Scaled `jobs="auto"` workers by `min(auto_cap, max(1, file_count // PARALLEL_MIN_FILES))` so 48–95 file repos (`fastapi`, `websockets`) stay single-process with zero Windows `spawn` overhead while 100–530+ file repos (`litestar`, `textual`, `strawberry`, `pydantic-ai`) scale up to `1.67x`–`3.18x` faster cold analysis.
- **Zero-extra-walk `AV018`/`AV019` CFG pre-gating (`has_v050_cfg_hints` in `dataflow.py`)**: Unloaded `cProfile` profiling on `strawberry` and `pydantic-ai` identified `has_v050_rule_hints` re-walking async function ASTs up to 3 times per function and triggering `1,209` unnecessary `AV018` CFG builds on read-only `self.<attr>` methods (`~34%` of `pydantic-ai` profiled time). Reusing `_scan_own_scope_summary`'s flat `scope_nodes` and requiring both read and mutation of the same `self.<attr>` (or `self.<attr> <op>= ...`) cut unloaded `strawberry` cold median from `2,891.31 ms` to **`986.71 ms`** (`2.93x`, `261.5 files/s`, warm `378.06 ms`) and `pydantic-ai` from `30.03 s` to **`23.30 s`** (warm **`1,482.87 ms`**, `15.72x`, under base-clock `2.4 GHz` thermal limits) with `100%` diagnostic parity (`13/13` and `38/38`).

### `MagicStack/asyncpg` & `python-websockets/websockets` Audit
- **`asyncpg` (`22` files, `408` functions, `20` diagnostics)**: `1` textbook `AV018` (`connection.py:164`), `1` bounded recursive `AV008` retry (`connection.py:2110`, `_do_execute(..., retry=False)`), `7` `AV002` + `2` `AV004` in `asyncpg/cluster.py:128` (`Cluster.connect` synchronously probing local PostgreSQL clusters via `subprocess.run`/`time.sleep`/`run_until_complete`) and `connect_utils.py:1269` (`.pgpass` `Path.open`), `5` `AV006` (`pool.py` `_initialize`/`close` + `_testbase/fuzzer.py`), and `4` low-level `AV007` protocol/pool cancellation guards (`connection.py:1696`, `pool.py:205,275,678`).
- **`websockets` (`52` files, `586` functions, `6` diagnostics)**: `0` findings across `AV001`–`AV006` and `AV008`–`AV019`; all `6` diagnostics are intentional `AV007` protocol/nursery teardown handlers (`asyncio/server.py:406`, `cli.py:159`, `legacy/protocol.py:775,1289`, `trio/client.py:590`, `trio/connection.py:672`).

### Previously Audited Corpora (`v0.2.0`–`v0.4.0`)
- **Typed local variable shadowing (`pydantic-ai`, `v0.3.0`)**: Resolved `requests: CompactionRequests | None` without falling back to `requests.request` (`0` `AV002` FPs).
- **`AV013` (`sync-lock-held-across-await`)**: `0` false positives across all `1,820` files (`pydantic-ai`'s `8` `AV003` sync locks exit before every `await`).
- **`AV016` (`async-loop-without-yield`)**: Catches `textual/_sleep.py:44` intentional busy-wait TP alongside `AV001` (`time.sleep(0)`), plus 1 helper-mutated loop in `litestar/stores/memory.py:82`.
- **`AV017` (`unclosed-async-resource`)**: `0` false positives across all production library modules in all 14 repositories (4 intentional test fixtures in `aiosqlite/tests/smoke.py`).
- **`litestar/testing/client/subprocess_client.py:81` (`AV002`)** and **`mcp-python-sdk/src/mcp/client/streamable_http.py:603,607` (`AV008`)**: Confirmed true positives remain consistent.
