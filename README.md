# asyncvet

[![PyPI version](https://img.shields.io/pypi/v/asyncvet.svg)](https://pypi.org/project/asyncvet/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen.svg)](pyproject.toml)

**Inter-procedural static call-graph analyzer and zero-config `pytest` runtime event-loop guard for async Python.**

`asyncvet` catches the async production bugs that intra-procedural linters (`ruff`, `flake8-async`) and type checkers (`mypy`, `pyright`) miss:

- **Transitive blocking I/O (`AV002`)** across multi-file synchronous helper call chains, `Protocol` / `ABC` interfaces, and FastAPI/Litestar dependency injections (`async def endpoint()` → `service.process()` → `gateway.charge()` → `requests.post(...)`), with exact hop-by-hop call paths.
- **Sync locks in async code (`AV003`, `AV013`)**, **nested event-loop runs (`AV004`)**, **dangling/loop-overwritten `create_task()` (`AV005`)**, **unbounded `asyncio.gather(*...)` (`AV006`)**, **`CancelledError` swallowing (`AV007`)**, **recursive async retries (`AV008`)**, **`return`/`break`/`continue` in async `finally` (`AV009`)**, **`yield` in async-generator cleanup (`AV010`)**, **cross-file unawaited coroutines (`AV011`)**, and **blocking filesystem iterators (`AV012`)**.
- **Zero-dependency Language Server (`asyncvet lsp`) & visual call graphs (`asyncvet graph`)**: Inline editor diagnostics (Neovim, Helix, Zed, VS Code) and Mermaid/DOT/ASCII blocking chains built strictly on Python 3.11+ stdlib.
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

# Generate SARIF 2.1.0, GitHub annotations, or GitLab Code Quality JSON
asyncvet check src/ --format sarif --output asyncvet.sarif
asyncvet check src/ --format gitlab --output gl-code-quality-report.json

# Visualize blocking call chains (ASCII, Mermaid for PRs/docs, or Graphviz DOT)
asyncvet graph src/ --format mermaid

# Start the zero-dependency LSP server for Neovim / Helix / Zed / VS Code
asyncvet lsp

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

## Built-in Rules (`AV001`–`AV013`)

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

Validated across ten production Python async repositories (`1,240` files, `17,201` indexed functions, `0` parse errors, `0` `AV013` false positives, `100%` cold-vs-warm cache parity on `Python 3.12.8`; full breakdown and diagnostic audit in [docs/REAL_WORLD_VALIDATION.md](docs/REAL_WORLD_VALIDATION.md)):

- **`encode/starlette` (`starlette/`, 36 files)**: `0` diagnostics (`195.9 ms` cold / `59.9 ms` warm, `3.27x`).
- **`encode/httpx` (`httpx/`, 23 files)**: `0` diagnostics (`239.9 ms` cold / `32.1 ms` warm, `7.47x`).
- **`omnilib/aiosqlite` (`aiosqlite/`, 10 files)**: `0` library diagnostics; `1` true `AV001` in `tests/smoke.py:498` (`36.8 ms` cold / `13.5 ms` warm, `2.72x`).
- **`modelcontextprotocol/python-sdk` (`src/`, 136 files)**: `2` true `AV008` findings (`700.6 ms` cold / `176.1 ms` warm, `3.98x`), plus `0` diagnostics on `tests/server/test_runner.py`.
- **`fastapi/fastapi` (`fastapi/`, 54 files)**: `1` `AV007` conditional `cm.__exit__` boundary (`269.8 ms` cold / `60.4 ms` warm, `4.47x`).
- **`encode/uvicorn` (`uvicorn/`, 45 files)**: `1` `AV005` + `8` top-level ASGI `AV007` handlers (`280.8 ms` cold / `95.3 ms` warm, `2.95x`).
- **`aio-libs/aiohttp` (`aiohttp/`, 52 files)**: `0` `AV005`, `2` `AV006`, `4` `.cancelling()`/`CleanupError` `AV007` guards (`620.7 ms` cold / `110.4 ms` warm, `5.62x`).
- **`agronholm/anyio` (`src/anyio/`, 46 files)**: `0` `AV009`, `0` `_convert_socket_error` FPs, `8` low-level runtime/nursery `AV007` boundaries (`358.8 ms` cold / `78.4 ms` warm, `4.58x`).
- **`litestar-org/litestar` (`litestar/`, 308 files)**: `1` true `AV002` in `testing/client/subprocess_client.py:81`, `1` `AV006`, `9` `AV007` boundaries (`822.0 ms` cold / `211.6 ms` warm, `3.88x`).
- **`pydantic/pydantic-ai` (`pydantic_ai_slim/pydantic_ai/`, 530 files, 9,921 functions)**: `0` `AV002`, `0` `AV013`, `8` non-awaited `AV003` lock guards, `3` `AV006`, `25` `AV007` (`4.71 s` cold / `2.19 s` warm, `2.15x`).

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
