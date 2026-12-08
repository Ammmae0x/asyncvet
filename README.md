# asyncvet

[![PyPI version](https://img.shields.io/pypi/v/asyncvet.svg)](https://pypi.org/project/asyncvet/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen.svg)](pyproject.toml)

**Inter-procedural static call-graph analyzer and zero-config `pytest` runtime event-loop guard for async Python.**

`asyncvet` catches the async production bugs that intra-procedural linters (`ruff`, `flake8-async`) and type checkers (`mypy`, `pyright`) miss:

- **Transitive blocking I/O (`AV002`)** across multi-file synchronous helper call chains, `Protocol` / `ABC` interfaces, and FastAPI/Litestar dependency injections (`async def endpoint()` → `service.process()` → `gateway.charge()` → `requests.post(...)`), with exact hop-by-hop call paths.
- **Sync locks in async code (`AV003`, `AV013`)**, **nested event-loop runs (`AV004`)**, **dangling/loop-overwritten `create_task()` (`AV005`)**, **unbounded `asyncio.gather(*...)` (`AV006`)**, **`CancelledError` swallowing (`AV007`)**, **recursive async retries (`AV008`)**, **`return`/`break`/`continue` in async `finally` (`AV009`)**, **`yield` in async-generator cleanup (`AV010`)**, **cross-file & CFG-tracked unawaited coroutines (`AV011`, `AV015`)**, **blocking filesystem iterators (`AV012`)**, **unbounded `while` loops without `await`/`yield` (`AV016`)**, and **unclosed async HTTP/DB/WebSocket resources (`AV017`)**.
- **CFG + Deep Type-Flow Engine & Surgical Auto-Fixer (`cfg.py`, `indexer.py`, `callgraph.py`, `fixer.py`)**: Intra-procedural Basic-Block CFG dataflow for coroutine liveness (`AV015`), lock-held-across-await tracking (`AV013`), loop starvation (`AV016`), and unclosed async resource tracking (`AV017`), generic container element types (`list`/`dict`/`Sequence`/`Mapping`), higher-order callback propagation, decorator transparency (`@wraps`, `@dataclass`, `@overload`), and semantics-safe format-preserving auto-fixes (`asyncvet fix`, `check --fix --diff`).
- **Zero-dependency Language Server (`asyncvet lsp`), visual call graphs (`asyncvet graph`), PR/HTML reports, & live stall flight recorder (`asyncvet trace`)**: Inline editor diagnostics, hover, blocking-hop/offloaded inlay hints, Mermaid graph commands, PR-ready `--format markdown`, XSS-hardened standalone `--format html` reports, and Chrome/Perfetto JSON stall profiling built strictly on Python 3.11+ stdlib.
- **Runtime `pytest` event-loop guard (`pytest --asyncvet`)** that fails tests immediately when `time.sleep`, synchronous `open()`, blocking `socket.connect()`, `subprocess.run`, `sqlite3.connect()`, leaked background `Task`s, or excessive event-loop lag occur on the event-loop thread—while allowing `asyncio.to_thread()` and non-blocking `asyncio` I/O.

---

## Why `asyncvet`?

| Capability | `ruff` (`ASYNC`) / `flake8-async` | `mypy` / `pyright` | `blockbuster` / `pyleak` | **`asyncvet`** |
| :--- | :---: | :---: | :---: | :---: |
| Direct blocking call (`AV001`) | Yes | No | Runtime only | **Yes (Static + Runtime)** |
| **Multi-file transitive call graph (`AV002`)** | **No** | **No** | Runtime only | **Yes (with full call chain)** |
| Thread locks & `await` deadlocks (`AV003`, `AV013`) | No | No | No | **Yes** |
| Dangling / overwritten `create_task` (`AV005`) | Partial (`RUF006`) | No | `pyleak` (runtime) | **Yes (Static + Runtime)** |
| Unbounded `asyncio.gather(*...)` (`AV006`) | No | No | No | **Yes** |
| `CancelledError` / `finally` hazards (`AV007`, `AV009`, `AV010`) | Partial | No | No | **Yes** |
| Recursive async retry stack growth (`AV008`) | No | No | No | **Yes** |
| SARIF 2.1.0 `codeFlows` + GitLab + deterministic baselines | No | No | No | **Yes** |
| Zero-dependency LSP (`asyncvet lsp`) & `asyncvet graph` | No | Partial | No | **Yes** |
| Runtime `pytest` plugin (0 dependencies) | No | No | Separate libs | **Yes (`pytest --asyncvet`)** |

---

## Installation

`asyncvet` supports **Python 3.11+** with **zero runtime dependencies**.

```bash
# Run directly without installing
uvx asyncvet check src/

# With uv
uv add --dev asyncvet

# Or with pip
pip install asyncvet
```

---

## Quick Start

### 1. Static Analysis CLI (< 30 Seconds)

**Before (`AV002` — hidden synchronous HTTP call reached across modules):**

```python
# legacy_billing.py
def submit_payment(order_id: str) -> int:
    return requests.post("https://billing.example.invalid/charge", json={"id": order_id}, timeout=5).status_code

# routes.py
async def checkout(order_id: str) -> int:
    return submit_payment(order_id)  # AV002: stalls the entire event loop thread
```

**After (use a native async client or offload explicitly):**

```python
async def checkout(order_id: str, http: httpx.AsyncClient) -> int:
    resp = await http.post("https://billing.example.invalid/charge", json={"id": order_id})
    return resp.status_code
```

```bash
# Scan your project (with incremental JSON caching)
asyncvet check src/ --cache-dir .asyncvet_cache

# Scan only files impacted by changes since main (via reverse call graph)
asyncvet check src/ --changed-since origin/main

# Summarize findings per rule before generating a baseline
asyncvet check src/ --statistics

# Generate SARIF 2.1.0, GitHub, GitLab, Markdown PR tables, or interactive HTML reports
asyncvet check src/ --format sarif --output asyncvet.sarif
asyncvet check src/ --format gitlab --output gl-code-quality-report.json
asyncvet check src/ --format markdown --output asyncvet-summary.md
asyncvet check src/ --format html --output asyncvet-report.html

# Preview or apply semantics-safe, format-preserving auto-fixes
asyncvet fix src/ --dry-run --diff
asyncvet check src/ --fix

# Visualize blocking call chains (ASCII, Mermaid for PRs/docs, or Graphviz DOT)
asyncvet graph src/ --format mermaid

# Start the zero-dependency LSP server for Neovim / Helix / Zed / VS Code
asyncvet lsp

# Record runtime event-loop stalls (>25 ms) and export Chrome/Perfetto JSON
asyncvet trace --threshold-ms 25 --trace-out stall.json -- app.py

# Adopt incrementally on legacy codebases via a deterministic baseline
asyncvet check src/ --generate-baseline .asyncvet-baseline.json
asyncvet check src/ --baseline .asyncvet-baseline.json

# Verify discovered config, active rules, cache state, and pytest11 plugin registration
asyncvet doctor

# Inspect built-in rules (supports --json and prints inline suppression syntax)
asyncvet rules
asyncvet explain AV002 --json
```

Example output on a multi-file FastAPI service (`examples/fastapi_service/`):

```text
examples/fastapi_service/buggy_app.py:9:14: AV002 [error] Transitive blocking call `requests.post` reachable from `create_order` via `submit_payment`
  9 |     status = submit_payment(order_id, amount_cents)
    |              ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  call chain:
    ├─▶ [async] examples.fastapi_service.buggy_app.create_order (examples/fastapi_service/buggy_app.py:9) ──▶ submit_payment(order_id, amount_cents)
    ├─▶ [sync] examples.fastapi_service.legacy_billing.submit_payment (examples/fastapi_service/legacy_billing.py:15) ──▶ _send_gateway_request(payload)
    └─▶ [blocking] requests.post (examples/fastapi_service/legacy_billing.py:9) ──▶ requests.post("https://billing.example.invalid/charge", json=payload, timeout=5)
  help: Use `httpx.AsyncClient` or `aiohttp.ClientSession` instead.
```

### 2. Zero-Config Runtime Guard in `pytest`

`asyncvet` registers as a `pytest11` plugin automatically:

```bash
# Guard all async tests against blocking I/O and leaked background tasks
pytest --asyncvet

# Also enforce an event-loop scheduling lag budget of 25ms
pytest --asyncvet --asyncvet-max-lag-ms=25
```

Or guard specific tests / scopes explicitly:

```python
import pytest
from asyncvet import loop_guard

@pytest.mark.asyncvet(max_lag_ms=20.0)
async def test_webhook_handler() -> None:
    ...

async def test_targeted_scope() -> None:
    async with loop_guard(check_task_leaks=True, max_lag_ms=15.0):
        ...
```

---

## Built-in Rules (16 Active Rules: `AV001`–`AV013`, `AV015`–`AV017`)

| Rule ID | Name | Severity | Summary |
| :--- | :--- | :--- | :--- |
| `AV001` | `direct-blocking-call` | `error` | Blocking I/O, DNS, subprocess, sleep, or CPU call directly in `async def`. |
| `AV002` | `transitive-blocking-call` | `error` | `async def` calls sync project helper(s) reaching a blocking operation. |
| `AV003` | `sync-lock-in-async` | `error` | `threading.Lock`/`RLock`/`Semaphore`/`Condition` used in `async def`. |
| `AV004` | `nested-event-loop-run` | `error` | `asyncio.run` / `run_until_complete` called directly or transitively from `async def`. |
| `AV005` | `dangling-background-task` | `warning` | `create_task()` discarded, overwritten in loop, or unretained local reference. |
| `AV006` | `unbounded-concurrency-gather` | `warning` | Dynamic `asyncio.gather(*...)` fan-out without a `Semaphore` or `CapacityLimiter`. |
| `AV007` | `cancelled-error-swallowed` | `error` | `CancelledError` or `BaseException` caught in `async def` without re-raising. |
| `AV008` | `recursive-async-retry` | `warning` | Self-recursive `await fn(...)` inside an `except` block (stack exhaustion risk). |
| `AV009` | `return-in-async-finally` | `error` | `return`, `break`, or `continue` in async `finally` suppresses `CancelledError`. |
| `AV010` | `yield-in-async-cancel-or-finally` | `error` | `yield` inside `finally` or `CancelledError` handler of an async generator. |
| `AV011` | `unawaited-coroutine-call` | `error` | Project `async def` coroutine called without `await` or scheduling. |
| `AV012` | `blocking-iterator-in-async` | `warning` | Synchronous `for` traversal over `os.walk`, `Path.rglob`, `glob`, or open files. |
| `AV013` | `sync-lock-held-across-await` | `error` | Synchronous threading lock held across `await`, `async with`, or `async for`. |
| `AV015` | `unawaited-coroutine` | `error` | Coroutine bound to variable, `self` attribute, or local container dropped unawaited. |
| `AV016` | `async-loop-without-yield` | `warning` | Unbounded `while` loop in `async def` with no `await`/`async for`/`async with`/`yield`. |
| `AV017` | `unclosed-async-resource` | `warning` | Async client/session/connection created in `async def` without `async with` or cleanup. |

---

## Configuration (`pyproject.toml` / `asyncvet.toml`)

```toml
[tool.asyncvet]
max-depth = 8
fail-on = "warning"
extend-exclude = ["migrations", "scripts/one_off.py"]
ignore = []
cache-dir = ".asyncvet_cache"
extra-blocking-calls = ["legacy_sdk.sync_request"]
safe-calls = ["custom_fast_helper"]
offload-functions = ["my_app.concurrency.run_blocking"]
per-file-ignores = { "tests/*" = ["AV001", "AV005"] }
```

Inline suppressions use tokenizer-aware comments (comments inside strings never suppress):

```python
legacy_call()  # asyncvet: ignore[AV001]
```

---

## CI & `pre-commit` Integration

### `pre-commit`

Add to `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/Ammmae0x/asyncvet
    rev: v0.3.0
    hooks:
      - id: asyncvet
```

### GitHub Actions

```yaml
- uses: Ammmae0x/asyncvet@v0.3.0
  with:
    paths: src
    format: sarif
    output: asyncvet.sarif
```

---

## Real-World Validation

Validated across twelve production Python async repositories (`1,746` files, `22,458` indexed functions, `0` parse errors, `0` `AV013`/`AV015` false positives, `0` `AV017` false positives in production library modules, `100%` cold-vs-warm cache parity on `Python 3.12.8`; full breakdown and diagnostic audit in [docs/REAL_WORLD_VALIDATION.md](docs/REAL_WORLD_VALIDATION.md)):

- **`encode/starlette` (`starlette/`, 36 files)**: `0` diagnostics (`126.3 ms` cold / `37.0 ms` warm, `3.41x`).
- **`encode/httpx` (`httpx/`, 23 files)**: `0` diagnostics (`98.4 ms` cold / `28.6 ms` warm, `3.44x`).
- **`omnilib/aiosqlite` (`aiosqlite/`, 10 files)**: `0` library diagnostics; `1` `AV001` + `4` intentional unclosed/error test fixtures (`AV017`) in `tests/smoke.py` (`32.2 ms` cold / `10.2 ms` warm, `3.17x`).
- **`modelcontextprotocol/python-sdk` (`src/`, 136 files)**: `2` true `AV008` findings (`514.8 ms` cold / `260.6 ms` warm, `1.98x`), plus `0` diagnostics on `tests/server/test_runner.py`.
- **`fastapi/fastapi` (`fastapi/`, 54 files)**: `1` `AV007` conditional `cm.__exit__` boundary (`280.7 ms` cold / `116.6 ms` warm, `2.41x`).
- **`encode/uvicorn` (`uvicorn/`, 45 files)**: `1` `AV005` + `8` top-level ASGI `AV007` handlers (`167.0 ms` cold / `43.2 ms` warm, `3.87x`).
- **`aio-libs/aiohttp` (`aiohttp/`, 52 files)**: `0` `AV005`/`AV016`/`AV017`, `2` `AV006`, `4` `.cancelling()`/`CleanupError` `AV007` guards (`439.4 ms` cold / `85.0 ms` warm, `5.17x`).
- **`agronholm/anyio` (`src/anyio/`, 46 files)**: `0` `AV009`/`AV017`, `0` `_convert_socket_error` FPs, `8` low-level runtime/nursery `AV007` boundaries (`256.6 ms` cold / `55.4 ms` warm, `4.63x`).
- **`litestar-org/litestar` (`litestar/`, 308 files)**: `1` true `AV002` in `testing/client/subprocess_client.py:81`, `1` `AV006`, `9` `AV007` boundaries, `1` `AV016` (`810.6 ms` cold / `222.1 ms` warm, `3.65x`).
- **`pydantic/pydantic-ai` (`pydantic_ai_slim/pydantic_ai/`, 531 files, 9,961 functions)**: `0` `AV002`, `0` `AV013`, `0` `AV015`, `0` `AV016`, `0` `AV017`, `8` non-awaited `AV003` lock guards, `3` `AV006`, `25` `AV007` (`4.61 s` cold / `817.6 ms` warm, `5.64x`).
- **`Textualize/textual` (`src/textual/`, 247 files)**: `1` `AV001` (`time.sleep(0)`) + `1` `AV016` busy-wait in `_sleep.py:44`, `7` `AV002`, `4` `AV006`, `12` `AV007` (`1.33 s` cold / `277.4 ms` warm, `4.79x`).
- **`strawberry-graphql/strawberry` (`strawberry/`, 258 files)**: `0` `AV001`/`AV002`/`AV015`/`AV017`, `2` `AV005`, `2` `AV006`, `9` `AV007` (`715.9 ms` cold / `192.4 ms` warm, `3.72x`).

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/API_REFERENCE.md](docs/API_REFERENCE.md), [docs/EDITOR_INTEGRATION.md](docs/EDITOR_INTEGRATION.md), [docs/REAL_WORLD_VALIDATION.md](docs/REAL_WORLD_VALIDATION.md), [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md), and [CONTRIBUTING.md](CONTRIBUTING.md).

---

## Known Limitations

- **Static AST Boundaries**: `asyncvet` cannot prove arbitrary runtime object lifetimes across cross-function heap aliases (`AV005`), resolve unannotated `metaclass`/computed `getattr()` targets (`AV002`, though annotated `Protocol`/ABC/FastAPI `Depends`/Litestar `Provide` interfaces are resolved up to `MAX_DISPATCH_FANOUT = 8`), or parse third-party `site-packages` internals (use `extra-blocking-calls` in config).
- **Structured Cancellation Guards (`AV007`)**: A direct `asyncio.current_task().cancelling()` guard, or the single-assignment `(task := asyncio.current_task()) and task.cancelling()` form, can re-raise current-task cancellation while allowing a cancelled child to finish cleanup. AV007 recognizes these forms in a plain `except asyncio.CancelledError` handler. AV007 also recognizes a direct context-manager wrapper that yields from a manager's entry method and re-raises unless the same manager's exit method accepts the caught exception. Broader framework boundaries and indirect exit calls are still checked conservatively; suppress explicitly with `# asyncvet: ignore[AV007]` when intentional.
- **By-Value Imports Under `loop_guard`**: Functions imported by value before guard entry (for example `from time import sleep`) hold their own reference rather than going through `time.sleep`.

---

## Contributing

Contributions are welcome! Browse our categorized [Contributor Roadmap & Good First Issues](docs/GOOD_FIRST_ISSUES.md) and read [CONTRIBUTING.md](CONTRIBUTING.md) for local setup (`uv sync --group dev`), test commands, and architecture guidelines before opening a pull request.

---

## License

Released under the [MIT License](LICENSE).
