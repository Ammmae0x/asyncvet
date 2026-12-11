# Real-World Corpus Validation (`v1.0.0` / `30` Active Rules)

To guard against synthetic-test overfitting and benchmark **cold sequential (`--jobs 1`)**, **cold parallel (`--jobs auto`)**, and **incremental warm-cache** performance across modern async Python architectures, `asyncvet` is validated against **20 widely used production Python async libraries** cloned shallowly (`--depth 1`) and scanned via [scripts/benchmark_corpus.py](../scripts/benchmark_corpus.py).

## Reproducibility

```bash
python scripts/benchmark_corpus.py --repeats 3 --json
```

All `v1.0.0` measurements below were recorded across all **30 active static rules** (`AV001`–`AV013`, `AV015`–`AV031`, with `AV014` reserved) and cache schema `2.9`, with `tracemalloc` peak-memory measurement and `100%` diagnostic parity verified across `--jobs 1`, `--jobs auto`, and warm cache (`20/20` package targets, `0` parse errors).

---

## 20-Repository Corpus Results (`v1.0.0`)

`v1.0.0` expanded the corpus from 18 to **20 repositories** by adding **`python-telegram-bot/python-telegram-bot`** (`src/telegram/`, `234` files, `1,459` functions) and **`encode/databases`** (`databases/`, `16` files, `204` functions):

| Repository Target | Commit | Files | Functions | Parse Errors | Cold `--jobs 1` (ms) | Cold `--jobs auto` (ms) | Parallel Speedup | Warm Cache (ms) | Peak Memory (MiB) | Diagnostics | `AV026`–`AV031` & New Audit Notes |
| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| [`encode/starlette`](https://github.com/encode/starlette) (`starlette/`) | `3b1f01e` | 36 | 519 | 0 | 831.48 | 260.60 | 3.19x | 643.90 | 12.78 | 0 | Zero diagnostics (`0 AV026`–`AV031`) |
| [`encode/httpx`](https://github.com/encode/httpx) (`httpx/`) | `e347fb5` | 23 | 429 | 0 | 699.45 | 245.22 | 2.85x | 744.13 | 11.72 | 0 | Zero diagnostics (`0 AV026`–`AV031`) |
| [`omnilib/aiosqlite`](https://github.com/omnilib/aiosqlite) (`aiosqlite/`) | `9b127ce` | 10 | 130 | 0 | 237.48 | 88.14 | 2.69x | 152.17 | 2.79 | 5 (`1 AV001`, `4 AV017`) | Test fixtures only; `0 AV026`–`AV031` |
| [`modelcontextprotocol/python-sdk`](https://github.com/modelcontextprotocol/python-sdk) (`src/`) | `77001c9` | 136 | 1,107 | 0 | 2,737.55 | 1,446.35 | 1.89x | 2,094.67 | 48.92 | 3 (`2 AV008`, `1 AV018`) | `0 AV026`–`AV031` |
| [`fastapi/fastapi`](https://github.com/fastapi/fastapi) (`fastapi/`) | `db70c3c` | 54 | 457 | 0 | 1,642.59 | 491.72 | 3.34x | 1,052.51 | 26.52 | 1 (`AV007`) | `0 AV026`–`AV031` |
| [`encode/uvicorn`](https://github.com/encode/uvicorn) (`uvicorn/`) | `f2f6590` | 45 | 341 | 0 | 1,037.87 | 406.61 | 2.55x | 848.44 | 12.62 | 9 (`1 AV005`, `8 AV007`) | `0 AV026`–`AV031` |
| [`aio-libs/aiohttp`](https://github.com/aio-libs/aiohttp) (`aiohttp/`) | `719cbef` | 52 | 1,462 | 0 | 1,932.88 | 1,136.40 | 1.70x | 1,907.05 | 40.03 | 7 (`2 AV006`, `4 AV007`, `1 AV020`) | `0 AV026`–`AV031` |
| [`agronholm/anyio`](https://github.com/agronholm/anyio) (`src/anyio/`) | `ab0a88f` | 46 | 1,030 | 0 | 1,079.07 | 718.76 | 1.50x | 740.56 | 21.83 | 10 (`8 AV007`, `1 AV020`, `1 AV027`) | 1 `AV027` (`checkpoint_if_cancelled` backend delivery `_asyncio.py:2559`) |
| [`litestar-org/litestar`](https://github.com/litestar-org/litestar) (`litestar/`) | `3b49f1e` | 308 | 1,811 | 0 | 5,777.97 | 1,377.22 | 4.20x | 4,023.11 | 60.21 | 12 (`1 AV002`, `1 AV006`, `9 AV007`, `1 AV016`) | `0 AV026`–`AV031` |
| [`pydantic/pydantic-ai`](https://github.com/pydantic/pydantic-ai) (`pydantic_ai/`) | `a506c3b` | 535 | 10,221 | 0 | 17,480.21 | 7,366.99 | 2.37x | 12,405.20 | 383.56 | 42 (`1 AV002`, `8 AV003`, `3 AV006`, `26 AV007`, `2 AV018`, `1 AV020`, `1 AV030`) | 1 true `AV030` (`_durability.py:668` global dict race) |
| [`Textualize/textual`](https://github.com/Textualize/textual) (`src/textual/`) | `5e5b7ef` | 247 | 3,617 | 0 | 5,238.49 | 1,798.42 | 2.91x | 4,236.26 | 104.57 | 29 (`1 AV001`, `7 AV002`, `4 AV006`, `12 AV007`, `1 AV016`, `1 AV019`, `2 AV028`, `1 AV031`) | 2 true `AV028` (`app.py:2300`, `_markdown.py:102`) + 1 true `AV031` (`command.py:949`) |
| [`strawberry-graphql/strawberry`](https://github.com/strawberry-graphql/strawberry) (`strawberry/`) | `39807a2` | 258 | 1,600 | 0 | 4,581.46 | 1,277.97 | 3.58x | 3,632.79 | 48.98 | 13 (`2 AV005`, `2 AV006`, `9 AV007`) | `0 AV026`–`AV031` |
| [`MagicStack/asyncpg`](https://github.com/MagicStack/asyncpg) (`asyncpg/`) | `13b0191` | 22 | 408 | 0 | 612.67 | 261.77 | 2.34x | 360.50 | 12.05 | 25 (`7 AV002`, `2 AV004`, `5 AV006`, `4 AV007`, `1 AV008`, `1 AV018`, `4 AV020`, `1 AV028`) | 1 true `AV028` (`pool.py:1055` unretained `shield`) |
| [`python-websockets/websockets`](https://github.com/python-websockets/websockets) (`src/websockets/`) | `52b100c` | 52 | 586 | 0 | 1,501.82 | 625.68 | 2.40x | 1,072.04 | 23.27 | 6 (`AV007`) | `0 AV026`–`AV031` |
| [`redis/redis-py`](https://github.com/redis/redis-py) (`redis/asyncio/`) | `01f8fd2` | 24 | 897 | 0 | 1,264.58 | 941.05 | 1.34x | 982.81 | 26.05 | 29 (`20 AV006`, `4 AV007`, `5 AV028`) | 5 true `AV028` (`client.py:811,849,1169`, `cluster.py:1091,1129`) |
| [`sqlalchemy/sqlalchemy`](https://github.com/sqlalchemy/sqlalchemy) (`lib/sqlalchemy/ext/asyncio/`) | `c3c8a1f` | 7 | 282 | 0 | 248.10 | 97.77 | 2.54x | 91.11 | 6.14 | 2 (`AV007`) | `0 AV026`–`AV031` |
| [`tornadoweb/tornado`](https://github.com/tornadoweb/tornado) (`tornado/`) | `3e051be` | 77 | 3,669 | 0 | 3,554.04 | 2,083.92 | 1.71x | 2,497.08 | 88.52 | 10 (`1 AV001`, `5 AV002`, `4 AV007`) | `0 AV026`–`AV031` |
| [`django/channels`](https://github.com/django/channels) (`channels/`) | `531894e` | 25 | 149 | 0 | 323.25 | 64.01 | 5.05x | 399.66 | 2.81 | 1 (`AV007`) | `0 AV026`–`AV031` |
| [`python-telegram-bot/python-telegram-bot`](https://github.com/python-telegram-bot/python-telegram-bot) (`src/telegram/`) | `b7d2f80` | 234 | 1,459 | 0 | 5,223.58 | 1,460.17 | 3.58x | 3,128.28 | 70.17 | 65 (`6 AV001`, `50 AV002`, `4 AV006`, `3 AV007`, `1 AV016`, `1 AV028`) | 1 true `AV028` (`_jobqueue.py:993`); sync pickle/file I/O on event loop |
| [`encode/databases`](https://github.com/encode/databases) (`databases/`) | `ae3fb16` | 16 | 204 | 0 | 303.15 | 111.82 | 2.71x | 237.37 | 4.20 | 0 | Zero diagnostics (`0 AV026`–`AV031`) |

**`v1.0.0` Totals across 20 Package Targets**: **2,207 files**, **30,378 indexed functions**, **0 parse errors**, **269 total diagnostics**, and **100% parity across `--jobs 1`, `--jobs auto`, and warm cache (`22/22` targets including `aiosqlite` all & `mcp-python-sdk` `test_runner`)**.

### Forensic TP/FP Audit of `AV026`–`AV031` & Higher-Order Taint (`v1.0.0`)

Every single `AV026`–`AV031` and `AV002` finding across all **2,207 files / 30,378 functions** was manually inspected against upstream source:

- **`AV026` (`asyncio-run-in-async`)**: `0` findings (`0` false positives).
- **`AV027` (`busy-wait-sleep-zero-loop`)**: `1` finding (`anyio/src/anyio/_backends/_asyncio.py:2559` inside `checkpoint_if_cancelled`, where the backend walks `cancel_scope = cancel_scope._parent_scope` in the `else` branch and calls `await sleep(0)` under `if cancel_scope.cancel_called:` as its low-level cancellation exception trigger — `AV027` intentionally remains sound on conditional `await sleep(0)` branches so busy-wait bugs in user code are caught).
- **`AV028` (`shield-raw-coroutine`)**: `9` findings (`textual/app.py:2300`, `textual/widgets/_markdown.py:102`, `asyncpg/pool.py:1055`, `redis/asyncio/client.py:811,849,1169`, `redis/asyncio/cluster.py:1091,1129`, `telegram/ext/_jobqueue.py:993`) — **9/9 verified True Positives (`0` FPs)**: all call `await asyncio.shield(coro(...))` on unretained coroutine calls.
- **`AV029` (`swallowed-cancelled-error`)**: `0` findings (`0` false positives).
- **`AV030` (`shared-global-mutation-across-await`)**: `1` finding (`pydantic_ai_slim/pydantic_ai/durable_exec/dbos/_durability.py:668` — `_recorded_children` checks module dict `_recorded_children_by_execution` before `await asyncio.create_task(...)` and mutates via `.setdefault(...)` afterward without an async lock — **verified True Positive, `0` FPs**).
- **`AV031` (`unbounded-async-queue`)**: `1` finding (`textual/src/textual/command.py:949` — unbounded `commands = Queue()` in producer/worker `_search_for` loop — **verified True Positive `info`, `0` FPs**).
- **Higher-order `taint_flow` (`AV002`)**: **`0` False Positives** across all 20 repositories (`0` spurious findings from `asyncio.to_thread`, `anyio.to_thread.run_sync`, `run_in_executor`, or `functools.partial`).

---

## Historical `v0.6.0` Results (`16` Repositories / `21` Active Rules)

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
