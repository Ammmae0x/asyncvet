# Real-World Corpus Validation (`v0.6.0` / `21` Active Rules)

To guard against synthetic-test overfitting and benchmark **cold sequential (`--jobs 1`)**, **cold parallel (`--jobs auto`)**, and **incremental warm-cache** performance across modern async Python architectures, `asyncvet` is validated against sixteen widely used production Python async libraries cloned shallowly (`--depth 1`) and scanned via [scripts/benchmark_corpus.py](../scripts/benchmark_corpus.py).

## Reproducibility

```bash
python scripts/benchmark_corpus.py --repeats 3 --json
```

All measurements below were recorded on Python `3.12.8` (Windows 11, x86_64) across all **21 active static rules** (`AV001`–`AV013`, `AV015`–`AV022`, with `AV014` reserved) using three timed wall-clock runs per mode (cold `--jobs 1 --no-cache`, cold `--jobs auto --no-cache`, and warm incremental JSON cache schema `2.7` with `tracemalloc` disabled) followed by one separate `tracemalloc` peak-memory pass. Every entry verified **100% diagnostic parity across `--jobs 1`, `--jobs auto`, and warm cache** (`18/18` targets) and **0 parse errors**.

---

## 16-Repository Corpus Results (`v0.6.0`)

| Repository Target | Commit | Files | Functions | Parse Errors | Cold `--jobs 1` (ms) | Cold `--jobs auto` (ms) | Parallel Speedup | Warm Cache (ms) | Cache Speedup | Peak Memory (MiB) | Diagnostics | Notes |
| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| [`encode/starlette`](https://github.com/encode/starlette) (`starlette/`) | `3b1f01e` | 36 | 519 | 0 | 187.00 | 160.23 | 1.17x* | 113.53 | 1.65x | 12.51 | 0 | Zero diagnostics (`<48` files single-process) |
| [`encode/httpx`](https://github.com/encode/httpx) (`httpx/`) | `e347fb5` | 23 | 429 | 0 | 142.11 | 118.74 | 1.20x* | 29.09 | 4.89x | 11.55 | 0 | Zero diagnostics (`<48` files single-process) |
| [`omnilib/aiosqlite`](https://github.com/omnilib/aiosqlite) (`aiosqlite/`) | `9b127ce` | 10 | 130 | 0 | 52.20 | 52.43 | 1.00x* | 24.84 | 2.10x | 2.78 | 5 (`1 AV001`, `4 AV017`) | `0` in library code; 5 intentional test fixtures in `tests/smoke.py` |
| [`modelcontextprotocol/python-sdk`](https://github.com/modelcontextprotocol/python-sdk) (`src/`) | `77001c9` | 136 | 1,107 | 0 | 641.52 | 896.29 | 0.72x | 378.81 | 1.69x | 48.76 | 3 (`2 AV008`, `1 AV018`) | 2 true `AV008` + 1 true `AV018` (`streamable_http.py:980`); `test_runner.py` -> 0 |
| [`fastapi/fastapi`](https://github.com/fastapi/fastapi) (`fastapi/`) | `91a9707` | 54 | 455 | 0 | 387.18 | 447.92 | 0.86x* | 247.34 | 1.57x | 26.46 | 1 (`AV007`) | Adaptive `auto` avoids spawn overhead (`54 < 96`); 1 `AV007` in `concurrency.py:40` |
| [`encode/uvicorn`](https://github.com/encode/uvicorn) (`uvicorn/`) | `f2f6590` | 45 | 341 | 0 | 315.22 | 306.86 | 1.03x* | 54.03 | 5.83x | 12.71 | 9 (`1 AV005`, `8 AV007`) | 1 local `create_task` in `lifespan/on.py:51`; 8 ASGI protocol error boundaries |
| [`aio-libs/aiohttp`](https://github.com/aio-libs/aiohttp) (`aiohttp/`) | `719cbef` | 52 | 1,462 | 0 | 1,124.90 | 890.52 | 1.26x* | 322.34 | 3.49x | 39.71 | 7 (`2 AV006`, `4 AV007`, `1 AV020`) | 1 true `AV020` in sync `streams.py:552` (`# TODO: Save and await`); 2 `*gather`; 4 `AV007` |
| [`agronholm/anyio`](https://github.com/agronholm/anyio) (`src/anyio/`) | `ab0a88f` | 46 | 1,030 | 0 | 404.30 | 535.50 | 0.75x* | 146.89 | 2.75x | 21.72 | 9 (`8 AV007`, `1 AV020`) | 1 true bare `AV020` in sync `_asyncio.py:2796`; 8 runtime/nursery boundaries |
| [`litestar-org/litestar`](https://github.com/litestar-org/litestar) (`litestar/`) | `7c307d3` | 308 | 1,809 | 0 | 1,257.69 | 1,173.75 | 1.07x | 708.69 | 1.77x | 59.38 | 12 (`1 AV002`, `1 AV006`, `9 AV007`, `1 AV016`) | 1 true `AV002` (`subprocess_client.py:81`), `0 AV018`–`AV022` |
| [`pydantic/pydantic-ai`](https://github.com/pydantic/pydantic-ai) (`pydantic_ai_slim/pydantic_ai/`) | `f71f61c` | 533 | 10,076 | 0 | 7,505.07 | 4,702.56 | **1.60x** | 4,658.77 | 1.61x | 373.46 | 41 (`1 AV002`, `8 AV003`, `3 AV006`, `26 AV007`, `2 AV018`, `1 AV020`) | 2 true `AV018`, 1 true `AV020` (`_sync_stream.py:161`), `0` `AV013`/`AV015`/`AV017`/`AV019`/`AV021`/`AV022` |
| [`Textualize/textual`](https://github.com/Textualize/textual) (`src/textual/`) | `5e5b7ef` | 247 | 3,617 | 0 | 2,259.87 | 1,808.33 | **1.25x** | 502.69 | **4.50x** | 103.25 | 26 (`1 AV001`, `7 AV002`, `4 AV006`, `12 AV007`, `1 AV016`, `1 AV019`) | 1 true `AV019` (`src/textual/command.py:1100`), `AV001`+`AV016` in `_sleep.py:44`, `0 AV020`–`AV022` |
| [`strawberry-graphql/strawberry`](https://github.com/strawberry-graphql/strawberry) (`strawberry/`) | `39807a2` | 258 | 1,600 | 0 | 1,117.02 | 951.61 | **1.17x** | 648.94 | 1.72x | 48.23 | 13 (`2 AV005`, `2 AV006`, `9 AV007`) | `0 AV001`/`AV002`/`AV013`/`AV015`/`AV017`–`AV022` |
| [`MagicStack/asyncpg`](https://github.com/MagicStack/asyncpg) (`asyncpg/`) | `13b0191` | 22 | 408 | 0 | 227.16 | 277.80 | 0.82x* | 157.92 | 1.44x | 11.80 | 24 (`7 AV002`, `2 AV004`, `5 AV006`, `4 AV007`, `1 AV008`, `1 AV018`, `4 AV020`) | 4 true sync `AV020` (`connection.py:1724,1735,1748,1969`), 1 textbook `AV018`, 1 `AV008` |
| [`python-websockets/websockets`](https://github.com/python-websockets/websockets) (`src/websockets/`) | `52b100c` | 52 | 586 | 0 | 487.77 | 627.95 | 0.78x* | 291.04 | 1.68x | 23.13 | 6 (`AV007`) | `0 AV001`–`AV006`, `0 AV008`–`AV022`; 6 intentional protocol/nursery `AV007` handlers |
| [`redis/redis-py`](https://github.com/redis/redis-py) (`redis/asyncio/`) | `4e683a6` | 24 | 897 | 0 | 737.94 | 584.19 | 1.26x* | 187.27 | **3.94x** | 26.27 | 24 (`20 AV006`, `4 AV007`) | `0 AV001`–`AV005`, `0 AV008`–`AV022`; 20 cluster/multidb `*gather` fan-outs, 4 `AV007` teardown boundaries |
| [`sqlalchemy/sqlalchemy`](https://github.com/sqlalchemy/sqlalchemy) (`lib/sqlalchemy/ext/asyncio/`) | `99a1421` | 7 | 282 | 0 | 53.71 | 58.58 | 0.92x* | 20.04 | 2.68x | 6.10 | 2 (`AV007`) | `0 AV001`–`AV006`, `0 AV008`–`AV022`; 2 `AV007` greenlet/aexit boundaries (`base.py:60,235`) |

*\*Targets with fewer than `96` files stay single-process under adaptive `--jobs auto` scaling (`max(1, file_count // 48)`) to avoid Windows `spawn` process-startup overhead; timing differences on those rows reflect normal host jitter.*

**Totals across the 16 package targets**: **1,853 files**, **24,748 indexed functions**, **0 parse errors**, **182 total diagnostics**, **100% parity across `--jobs 1`, `--jobs auto`, and warm cache (`18/18` targets)**, and **0 `AV013`, `AV015`, `AV018`, `AV019`, `AV020`, `AV021`, or `AV022` false positives across all 16 production repositories** (and `0` `AV017` false positives in production library modules).

*(Supplemental targeted checks: `mcp-python-sdk/tests/server/test_runner.py` (1 file, 196 functions) runs in `68.36 ms` cold / `8.76 ms` warm (`7.81x`) with `0` diagnostics; `aiosqlite` full repo (11 files, 130 functions) runs in `54.87 ms` cold / `25.90 ms` warm with the same 5 `tests/smoke.py` diagnostics.)*

---

## 18-Repository Corpus Results (`v0.7.0`)

The `v0.7.0` sprint expanded the corpus from 16 to 18 major async Python projects. It added `tornadoweb/tornado` (`tornado/`) and `django/channels` (`channels/`).

Read-only shallow/sparse clones were analyzed with `asyncvet check --no-cache` on Python 3.12.3:

| Metric | Result |
| --- | --- |
| Repositories | 18 |
| Files scanned | 1,956 |
| Functions indexed | 28,697 |
| Parse errors | 0 |
| Total diagnostics | 183 |

Benchmark parity was verified for every target with `scripts/benchmark_corpus.py --repeats 1`: `parallel_parity=true` (`--jobs 1` vs `--jobs auto`) and `cache_parity=true` (cold vs warm JSON cache) on all 18 repositories, including `pydantic-ai` (534 files, 7,153 ms cold, 4,911 ms warm, 374.1 MiB peak) and `litestar` (308 files, 1,371 ms cold, 417 ms warm, 59.0 MiB peak).

### `AV023`-`AV025` Forensic TP/FP Audit Across 18 Repos

| Repo | `AV023` | `AV024` | `AV025` |
| --- | --- | --- | --- |
| starlette, httpx, aiosqlite, mcp-python-sdk, fastapi, uvicorn, aiohttp, anyio, litestar, textual, strawberry, asyncpg, websockets, redis-py, sqlalchemy, tornado, channels | 0 | 0 | 0 |
| pydantic-ai | 8 (all false positives, fixed) | 0 | 0 |

**Root cause found and fixed**: the first run reported 8 `AV023` hits on `pydantic-ai`. Each one called `gather(...)` imported from `pydantic_ai._utils`, a project wrapper that uses an `anyio` task group and is not `asyncio.gather`. The engine treated any bare `gather` name as `asyncio.gather`. `AV023` now resolves the callee through the module import table (`from asyncio import gather` aliases still match; local or third-party `gather` helpers never match). A TDD regression test covers both cases. The re-run reports `0` `AV023`, `0` `AV024`, and `0` `AV025` findings across all 18 repositories.

`tornado` (77 files, 3,669 functions) reported only `1` `AV001`, `1` `AV002`, and `4` `AV007`. `channels` (25 files, 149 functions) reported only `1` `AV007`. Both new targets report zero `AV023`-`AV025` findings.

## Detailed Diagnostic Audit & Root-Cause Engine Fixes

### `AV020` (`fire-and-forget-task`), `AV021` (`sync-context-manager-in-async`) & `AV022` (`async-lock-reentrant-deadlock`) Forensic Audit Across 16 Repos (`v0.6.0`)

Across all **1,853 files / 24,748 functions**, `AV020`–`AV022` emitted **7 total diagnostics — all 7 verified true positives (`0` false positives)**:

1. **`aio-libs/aiohttp` — `aiohttp/streams.py:552` (`AV020`, Confirmed True Positive)**:
   - Synchronous `read_nowait` executes bare `asyncio.create_task(cb(chunk))` without storing a strong reference (adjacent `# TODO: Save and await this task` comment confirms the risk).
2. **`agronholm/anyio` — `src/anyio/_backends/_asyncio.py:2796` (`AV020`, Confirmed True Positive)**:
   - Synchronous `setup_process_pool_exit_at_shutdown` spawns bare `create_task(_shutdown_process_pool_on_exit(workers), ...)` without retaining the `Task` handle.
3. **`pydantic/pydantic-ai` — `pydantic_ai_slim/pydantic_ai/_sync_stream.py:161` (`AV020`, Confirmed True Positive)**:
   - Synchronous `request_exit` spawns bare `loop.create_task(_request_exit(...))` without saving a reference.
4. **`MagicStack/asyncpg` — `asyncpg/connection.py:1724, 1735, 1748, 1969` (`AV020`, 4 Confirmed True Positives)**:
   - Four synchronous dispatch helpers (`_process_log_message`, `_call_termination_listeners`, `_process_notification`, `_time_and_log`) invoke bare `self._loop.create_task(...)` without retaining task references.

#### Root-Cause Refinements Driven by the 16-Repo Audit (`src/asyncvet/concurrency_rules.py`)
The initial 16-repo pass surfaced 4 general Python task-lifetime patterns in `AV020`, all resolved at engine root cause with TDD regression tests in [tests/test_v060_rules.py](../tests/test_v060_rules.py):
- **Synchronous `loop.run_until_complete(task)` retention (`aiohttp/web.py:462`, `pydantic-ai/_sync_stream.py:87`, 2 FPs eliminated)**: Recognized `.run_until_complete(...)` alongside `asyncio.gather`/`wait`/`wait_for`/`shield`/`as_completed`.
- **Chained multi-target attribute assignments (`pydantic-ai/capabilities/process_event_stream.py:214`, 1 FP eliminated)**: Recognized `self.next_task = next_task = asyncio.create_task(...)` as immediately retained via the escaping `self.*` target in the same `ast.Assign`.
- **`.done()` CFG edge-guard refinement (`aiohttp/client_reqrep.py:1173,1181`, `client_ws.py:190,196`, `web_ws.py:211,217`, `pydantic-ai/_sync_stream.py:87`, 7 FPs eliminated)**: Consumed `task` along edges where `task.done()` holds (`if task.done(): ... else: self._writer = task`, `if not ping_task.done(): ...`, and `while not waiter.done(): loop.run_until_complete(waiter)` exit edges).
- **Wrapper-constructor aliasing (`pydantic-ai/in_flight.py:390`, 1 FP eliminated)**: Propagated active task CIDs across non-readonly wrapper bindings (`work = InFlightWork(..., task=task); self._started.add(work)`) while still flagging dead wrappers (`dead = Box(task=t)`) and read-only sinks (`weakref.ref(t)`).

### `AV018` & `AV019` Forensic Audit Across 16 Repos (`v0.5.0`–`v0.6.0`)

Across all **1,853 files / 24,748 functions**, `AV018` and `AV019` emitted **5 total diagnostics — all 5 verified true positives (`0` false positives)**:

1. **`MagicStack/asyncpg` — `asyncpg/connection.py:164` (`AV018`, Confirmed True Positive)**:
   - `add_listener` executes `if channel not in self._listeners: await self.fetch('LISTEN ...'); self._listeners[channel] = set()`.
2. **`modelcontextprotocol/python-sdk` — `src/mcp/server/streamable_http.py:980` (`AV018`, Confirmed True Positive)**:
   - `replay_sender` checks `if stream_id and stream_id not in self._request_streams:`, yields across `await`, and overwrites `self._request_streams[stream_id]`.
3. **`pydantic/pydantic-ai` — `pydantic_ai_slim/pydantic_ai/agent/__init__.py:5341` (`AV018`, Confirmed True Positive)**:
   - `_RunModelResources.enter_model` checks `if model_identity in self.entered_model_ids: return`, awaits `enter_async_context(...)`, and mutates `self.entered_model_ids` afterward.
4. **`pydantic/pydantic-ai` — `pydantic_ai_slim/pydantic_ai/_agent_graph.py:4737` (`AV018`, Confirmed True Positive)**:
   - `_record_instructions_and_settings` executes `self._resolved_loaded_parts |= await _get_loaded_instructions(...)`.
5. **`Textualize/textual` — `src/textual/command.py:1100` (`AV019`, Confirmed True Positive)**:
   - `_gather_commands` manually steps `search_routine = self._search_for(search_value)` via `__anext__()`/`asend(...)` without `contextlib.aclosing(...)` or `aclose()`.

### `redis/redis-py` & `sqlalchemy/sqlalchemy` Audit (`v0.6.0`)
- **`redis-py` (`redis/asyncio/`, `24` files, `897` functions, `24` diagnostics)**: `20` unbounded `asyncio.gather(*...)` calls (`AV006` in `cluster.py`, `connection.py`, `maint_notifications.py`, `multidb/`, `sentinel.py`) and `4` `AV007` teardown/loop handlers (`client.py:1313,1928`, `cluster.py:970`, `keyspace_notifications.py:472`); `0` `AV001`–`AV005` and `0` `AV008`–`AV022`.
- **`sqlalchemy` (`lib/sqlalchemy/ext/asyncio/`, `7` files, `282` functions, `2` diagnostics)**: `2` intentional greenlet/`__aexit__` `AV007` cancellation handlers (`base.py:60,235`); `0` findings across all other 20 rules.
