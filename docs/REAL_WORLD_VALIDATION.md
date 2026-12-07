# Real-World Corpus Validation & Performance Benchmarks

This report documents reproducible validation of `asyncvet` against four widely used open-source Python `asyncio` repositories, run on Python `3.12.8` (Windows 11 x86_64) using [scripts/benchmark_corpus.py](../scripts/benchmark_corpus.py). External repositories were shallow-cloned locally in read-only mode and were never modified.

---

## 1. Corpus Under Test

| Repository | Commit | Scope Scanned | Files | Functions |
| :--- | :---: | :--- | :---: | :---: |
| `encode/starlette` | `3b1f01e` | `starlette/` package only | 36 | 519 |
| `encode/starlette` | `3b1f01e` | Full repo (`starlette/` + `tests/`) | 84 | 1,832 |
| `encode/httpx` | `e347fb5` | `httpx/` package only | 23 | 429 |
| `encode/httpx` | `e347fb5` | Full repo (`httpx/` + `tests/`) | 60 | 1,092 |
| `omnilib/aiosqlite` | `9b127ce` | Full repo (`aiosqlite/` + `tests/`) | 11 | 130 |
| `modelcontextprotocol/python-sdk` | `77001c9` | `src/` library package only | 136 | 1,107 |
| `modelcontextprotocol/python-sdk` | `77001c9` | Full repo (`src/` + `examples/` + `tests/` + `docs_src/`) | 870 | 8,501 |

---

## 2. Performance & Memory Benchmarks (Before vs. After Hardening)

Measured via `scripts/benchmark_corpus.py --repeats 3` (median wall-clock duration with `tracemalloc` disabled, followed by a separate `tracemalloc` pass for peak traced memory):

| Target | v0.1.0 Baseline (ms) | Hardened v0.1.1 Median (ms) | Speedup | Throughput (files/s) | Peak Memory (MiB) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `starlette (pkg)` | 2,328.2 ms | **236.7 ms** | **9.8x** | 152.1 | 11.93 MiB |
| `starlette (all)` | 2,845.7 ms | **733.1 ms** | **3.9x** | 114.6 | 39.93 MiB |
| `httpx (pkg)` | 2,306.4 ms | **181.0 ms** | **12.7x** | 127.1 | 10.85 MiB |
| `httpx (all)` | 2,242.1 ms | **444.3 ms** | **5.0x** | 135.0 | 24.94 MiB |
| `aiosqlite (all)` | 140.3–546.9 ms | **69.4 ms** | **2.0x–7.9x** | 158.5 | 2.71 MiB |
| `mcp-python-sdk (src)` | 8,840.3 ms | **893.1 ms** | **9.9x** | 152.3 | 46.41 MiB |
| `mcp-python-sdk (all)` | 30,181.3 ms | **6,406.0 ms** | **4.7x** | 135.8 | 229.48 MiB |

Primary optimization drivers verified via `cProfile`:
- Replaced `ast.get_source_segment` (`_splitlines_no_ff` called 4,692 times on `mcp-python-sdk/src`) with `O(1)` pre-split line slicing (`extract_snippet`).
- Cached single-pass `_walk_own_scope` per async function and folded async limiter detection into `_FunctionBodyCollector`.

---

## 3. Diagnostic Audit: True Positives vs. False Positives

### Production Library Packages (`starlette/`, `httpx/`, `mcp/src/`, `aiosqlite/`)

- **`starlette/starlette` (36 files, 519 functions)**: `0` diagnostics (`0` false positives).
- **`httpx/httpx` + `httpx/tests` (60 files, 1,092 functions)**: `0` diagnostics (`0` false positives).
- **`mcp-python-sdk/src` (136 files, 1,107 functions)**: **`2` diagnostics (`AV008`)**, `0` false positives:
  - `src/mcp/client/streamable_http.py:603` (`AV008`): `await self._handle_reconnection(...)` called recursively inside `except httpx2.SSEError:` (`attempt + 1`). While consecutive exception retries are capped at `MAX_RECONNECTION_ATTEMPTS = 2` (line `548`), successful SSE stream reconnects reset the attempt counter (`attempt = 0` at line `596`) via another recursive self-call, so long-lived sessions across repeated disconnects/errors still grow the Python call stack instead of using an iterative `while` loop (contrast `start_get_stream` at line `230`).
  - `src/mcp/client/streamable_http.py:607` (`AV008`): `await self._handle_reconnection(...)` called recursively inside `except Exception:` (`attempt + 1`).

### Examples & Test Suites (Precision Improvements + Observed Edge Cases)

1. **`aiosqlite/tests/smoke.py`**:
   - **Fixed False Positives (3 eliminated)**:
     - Lines `80`, `95` (`AV006`): `asyncio.gather(*[... for i in range(10)])` — fixed by recognizing small constant `range(N)` bounds (`N <= 20`).
     - Line `398` (`AV001`): `aiosqlite.Connection(lambda: sqlite3.connect(":memory:"))` — fixed by deferring `ast.Lambda` bodies in `_FunctionBodyCollector` (since `aiosqlite.Connection` executes the factory on a background worker thread).
   - **Remaining True Positive (1)**:
     - Line `498` (`AV001`): `with sqlite3.connect(":memory:") as db2:` directly inside `async def test_backup_sqlite` (sync DB open inside async test fixture setup).
2. **`mcp-python-sdk` (`examples/`, `docs_src/`, `tests/`)**:
   - **True Positives**:
     - `examples/clients/simple-chatbot/mcp_simple_chatbot/main.py:404` (`AV002`): `async def run()` calls `config.load_config(...)` -> `open(file_path, encoding="utf-8")`.
     - `examples/mcpserver/memory.py:271` (`AV006`): `await asyncio.gather(*[add_memory(content, deps) for content in contents])` without concurrency bound.
     - `docs_src/oauth_clients/tutorial001.py:35` & `examples/**/main.py` (`AV001`): synchronous `builtins.input(...)` inside `async def` CLI/OAuth loops.
     - `tests/**/test_*.py` (`AV001` / `AV002`): synchronous `Path.write_bytes`, `Path.write_text`, `Path.read_bytes`, `open()`, and `Popen.wait()` inside async test functions (typically exempted in test directories via `per-file-ignores = { "tests/*" = ["AV001", "AV002"] }`).
   - **Documented Control-Flow Nuance (`AV007` in `tests/server/test_runner.py:164,1483`)**:
     - `connected_runner` catches `BaseException as e:` inside `async with anyio.create_task_group() as tg:`, assigns `body_exc = e`, exits the task group, and re-raises `if body_exc is not None: raise body_exc` **after** the `try`/`with` block. Because `asyncvet` checks unconditional `raise` inside the `except` handler body itself, it flags deferred post-handler re-raise patterns conservatively (`AV007`).

---

## 4. Known False-Negative Boundaries Observed

- **Dynamic dependency injection / untyped attributes**: Calls through untyped third-party containers, `Protocol` interfaces, or dynamic `getattr` dispatch cannot be statically resolved to a concrete callee.
- **AnyIO task groups & `asyncio.Task` cancellation wrappers**: `anyio.create_task_group()` shares `TaskGroup` semantics, while custom wrapper classes must expose type annotations ending in `TaskGroup` to be recognized as safe schedulers.

---

## 5. Reproducing This Report

```bash
uv run python scripts/benchmark_corpus.py --repeats 3
```
