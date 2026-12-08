# ASGI Event-Loop Guard & Lag Middleware

`asyncvet.middleware.AsyncVetASGIMiddleware` is a **zero-dependency ASGI 3.0 middleware** built strictly on the Python 3.11+ standard library. It measures real event-loop scheduling lag per HTTP request, captures culprit Python stack frames when synchronous work stalls the event loop, injects `Server-Timing` and `X-AsyncVet-Loop-Lag-Ms` response headers, and emits structured telemetry hooks without adding any framework dependencies.

---

## Why Heartbeat Lag (Not Wall-Clock Latency)?

Naive timing middleware measures request duration (`end - start`), which conflates healthy asynchronous I/O waits (database queries, upstream HTTP calls, `await asyncio.sleep(...)`, `await asyncio.to_thread(...)`) with synchronous event-loop stalls.

`AsyncVetASGIMiddleware` avoids false attribution completely:

1. **Event-Loop Heartbeat**: Schedules a lightweight callback on the running event loop every `sample_interval_ms` using high-resolution monotonic timing (`time.perf_counter_ns`) and measures **scheduling delay** (`actual_run_time - scheduled_time`).
2. **Background Stack Sampler**: A daemon watcher thread (`asyncvet-asgi-<id>`) monitors the heartbeat deadline. Whenever scheduling lag reaches `threshold_ms`, it snapshots the event-loop thread's live call stack via `sys._current_frames()` (reusing `asyncvet.profiler._capture_loop_frames`) without blocking the event loop.
3. **In-Flight & Finalized Stall Attribution**: If a handler blocks synchronously (e.g., `time.sleep(...)`, CPU-heavy JSON parsing, sync DB driver) and immediately calls `await send({"type": "http.response.start", ...})` before returning control to the event loop, the middleware inspects **both** finalized lag episodes during the request and any live in-flight overdue gap — ensuring headers, stats, and `on_stall` reports are accurate even before the next event-loop tick.
4. **Zero False Positives on Async & Offloaded Work**: Healthy `await asyncio.sleep(...)`, async I/O, and `await asyncio.to_thread(...)` allow heartbeats to keep ticking normally, reporting near-zero scheduling lag and `0` stalls.

---

## Quick Start by Framework

### FastAPI

#### Option A: Outer ASGI wrapper (Recommended for Production)

Wrapping the top-level `FastAPI` instance lets `AsyncVetASGIMiddleware` observe ASGI `lifespan` events (`lifespan.startup.complete` / `lifespan.shutdown.complete`), keeping a single warm watcher thread across the server's lifetime and shutting it down cleanly on exit:

```python
from fastapi import FastAPI
from asyncvet.middleware import AsyncVetASGIMiddleware, RequestStallReport

api = FastAPI()


@api.get("/items")
async def list_items() -> dict[str, str]:
    return {"status": "ok"}


def handle_stall(report: RequestStallReport) -> None:
    print(f"STALL {report.method} {report.path}: {report.lag_ms:.1f}ms at {report.top_frame}")


# Run with: uvicorn main:app
app = AsyncVetASGIMiddleware(
    api,
    threshold_ms=50.0,
    sample_interval_ms=10.0,
    exclude_paths=("/healthz", "/internal/*"),
    on_stall=handle_stall,
)
```

#### Option B: `app.add_middleware(...)`

You can also register `AsyncVetASGIMiddleware` directly on a FastAPI app. Reference-counted request tracking ensures background threads are cleaned up automatically when active requests drain:

```python
from fastapi import FastAPI
from asyncvet.middleware import AsyncVetASGIMiddleware

app = FastAPI()
app.add_middleware(
    AsyncVetASGIMiddleware,
    threshold_ms=50.0,
    exclude_paths=("/healthz", "/metrics"),
)
```

---

### Starlette

```python
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from asyncvet.middleware import AsyncVetASGIMiddleware


async def homepage(request: Request) -> JSONResponse:
    return JSONResponse({"hello": "world"})


starlette_app = Starlette(
    routes=[Route("/", homepage)],
    middleware=[
        Middleware(
            AsyncVetASGIMiddleware,
            threshold_ms=50.0,
            exclude_paths=("/healthz", "/internal/*"),
        )
    ],
)

# Or wrap at the outer ASGI boundary for lifespan-managed warm monitoring:
app = AsyncVetASGIMiddleware(starlette_app, threshold_ms=50.0)
```

---

### Litestar

```python
from litestar import Litestar, get
from litestar.middleware import DefineMiddleware

from asyncvet.middleware import AsyncVetASGIMiddleware


@get("/items")
async def get_items() -> dict[str, str]:
    return {"status": "ok"}


app = Litestar(
    route_handlers=[get_items],
    middleware=[
        DefineMiddleware(
            AsyncVetASGIMiddleware,
            threshold_ms=50.0,
            exclude_paths=("/healthz", "/internal/*"),
        )
    ],
)
```

---

### Raw ASGI 3.0

```python
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from asyncvet.middleware import AsyncVetASGIMiddleware

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]


async def raw_app(scope: Scope, receive: Receive, send: Send) -> None:
    if scope["type"] != "http":
        return
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"text/plain")],
        }
    )
    await send({"type": "http.response.body", "body": b"ok"})


app = AsyncVetASGIMiddleware(
    raw_app,
    threshold_ms=50.0,
    sample_interval_ms=10.0,
)
```

---

## Configuration Reference

```python
AsyncVetASGIMiddleware(
    app,
    *,
    threshold_ms: float = 50.0,
    sample_interval_ms: float = 10.0,
    inject_headers: bool = True,
    server_timing: bool = True,
    lag_header_name: str = "x-asyncvet-loop-lag-ms",
    on_stall: Callable[[RequestStallReport], Any] | None = None,
    enabled: bool = True,
    exclude_paths: Sequence[str] = (),
    max_recent_stalls: int = 100,
    logger_name: str = "asyncvet.middleware",
)
```

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `app` | `ASGIApp` | *(required)* | Wrapped ASGI 3.0 callable (`async def (scope, receive, send) -> None`). |
| `threshold_ms` | `float` | `50.0` | Minimum event-loop lag (ms) considered a stall. Must be finite and `> 0`. |
| `sample_interval_ms` | `float` | `10.0` | Heartbeat timer interval (ms). Must be finite and `> 0`. Automatically clamped to `<= threshold_ms / 2` internally for Nyquist sampling accuracy. |
| `inject_headers` | `bool` | `True` | Master toggle for injecting lag response headers on `http.response.start`. |
| `server_timing` | `bool` | `True` | Append `asyncvet-lag;dur=<ms>` to the `Server-Timing` header (requires `inject_headers=True`). |
| `lag_header_name` | `str` | `"x-asyncvet-loop-lag-ms"` | Custom numeric lag header name (normalized lowercase ASCII). Pass `""` to disable while keeping `Server-Timing`. |
| `on_stall` | `Callable[[RequestStallReport], Any] \| None` | `None` | Optional sync or `async def` callback invoked whenever `lag_ms >= threshold_ms`. Exceptions are caught and logged without breaking the HTTP response. |
| `enabled` | `bool` | `True` | When `False`, acts as a zero-overhead direct passthrough (`await self.app(scope, receive, send)`). |
| `exclude_paths` | `Sequence[str]` | `()` | Paths skipped without overhead or stats. Supports exact matches (`"/healthz"`) and trailing wildcard prefixes (`"/internal/*"`). |
| `max_recent_stalls` | `int` | `100` | Bounded ring-buffer capacity for `stats().recent_stalls` (`>= 0`). Prevents unbounded memory growth in long-running servers. |
| `logger_name` | `str` | `"asyncvet.middleware"` | Standard-library logger name used for stall and callback-failure warnings. |

Invalid values (`threshold_ms <= 0`, `NaN`/`inf`, `sample_interval_ms <= 0`, `max_recent_stalls < 0`, or invalid/non-ASCII `lag_header_name`) raise `ValueError` immediately at initialization.

---

## Response Headers

When `inject_headers=True`, `AsyncVetASGIMiddleware` shallow-copies `http.response.start` and its headers list (never mutating caller objects in place):

- **`Server-Timing`** (when `server_timing=True`):
  - If absent, adds `server-timing: asyncvet-lag;dur=0.42`.
  - If already present (matched case-insensitively, e.g., `Server-Timing: db;dur=3.1`), preserves all existing metrics and appends cleanly:
    `server-timing: db;dur=3.1, asyncvet-lag;dur=0.42`.
  - Visible directly in browser DevTools under **Network → Timing → Server Timing**.
- **`X-AsyncVet-Loop-Lag-Ms`** (when `lag_header_name` is non-empty):
  - Emits `<lag_header_name.lower()>: <lag_ms:.2f>`, replacing any pre-existing header of the same name to prevent duplicates.

> **Security Tip**: In public-facing production environments where you do not want to expose internal scheduling metrics to external clients, set `inject_headers=False` (or strip the headers at your reverse proxy) and rely on `on_stall`, logging, and `stats()`.

---

## Telemetry Hooks (`on_stall`)

When a request experiences `lag_ms >= threshold_ms`, the middleware builds an immutable `RequestStallReport`:

```python
@dataclass(frozen=True, slots=True)
class RequestStallReport:
    method: str                 # e.g. "POST"
    path: str                   # e.g. "/reports/export"
    status_code: int | None     # HTTP status, or None if app raised before response.start
    lag_ms: float               # Peak event-loop scheduling lag observed (ms)
    threshold_ms: float         # Configured stall threshold (ms)
    duration_ms: float          # Total request wall-clock duration (ms)
    top_frame: str              # Innermost culprit frame: "file.py:42 in render_pdf"
    frames: tuple[str, ...]     # Innermost-first stack frames captured during the stall
    timestamp_ns: int           # Wall-clock epoch timestamp (time.time_ns())
```

Both synchronous functions and `async def` coroutines are supported. Exceptions raised by `on_stall` are logged as warnings to `logger_name` and never disrupt the HTTP response.

### Structured Logging

Every stall automatically emits a `WARNING` record to `logging.getLogger(logger_name)` (default `"asyncvet.middleware"`):

```text
WARNING asyncvet.middleware: Event-loop stall on POST /reports/export (status=200): lag=84.12ms >= threshold=50.00ms (duration=85.03ms, top_frame=app/reports.py:42 in render_pdf)
```

### Prometheus Integration

```python
from prometheus_client import Counter, Histogram
from asyncvet.middleware import AsyncVetASGIMiddleware, RequestStallReport

LOOP_STALLS = Counter(
    "http_event_loop_stalls_total",
    "HTTP requests that stalled the asyncio event loop",
    ["method", "path"],
)
LOOP_STALL_LAG_MS = Histogram(
    "http_event_loop_stall_lag_ms",
    "Event-loop scheduling lag during stalled HTTP requests (ms)",
    buckets=(25, 50, 100, 250, 500, 1000, 2500),
)


def record_prometheus_stall(report: RequestStallReport) -> None:
    LOOP_STALLS.labels(method=report.method, path=report.path).inc()
    LOOP_STALL_LAG_MS.observe(report.lag_ms)


app = AsyncVetASGIMiddleware(
    api,
    threshold_ms=50.0,
    on_stall=record_prometheus_stall,
)
```

### OpenTelemetry Integration

```python
from opentelemetry import trace
from asyncvet.middleware import AsyncVetASGIMiddleware, RequestStallReport


def annotate_otel_span(report: RequestStallReport) -> None:
    span = trace.get_current_span()
    if span.is_recording():
        span.add_event(
            "asyncvet.event_loop.stall",
            attributes={
                "asyncvet.lag_ms": round(report.lag_ms, 2),
                "asyncvet.threshold_ms": report.threshold_ms,
                "asyncvet.top_frame": report.top_frame,
                "http.request.method": report.method,
                "url.path": report.path,
            },
        )


app = AsyncVetASGIMiddleware(
    api,
    threshold_ms=50.0,
    on_stall=annotate_otel_span,
)
```

### Async Webhook / Alerting Sink

```python
async def send_alert(report: RequestStallReport) -> None:
    payload = report.to_dict()
    await alert_queue.put(payload)


app = AsyncVetASGIMiddleware(api, threshold_ms=100.0, on_stall=send_alert)
```

---

## Runtime Statistics (`stats()`)

Call `middleware.stats()` from any thread to obtain an immutable `ASGIStats` snapshot:

```python
stats = app.stats()
print(stats.total_requests)    # int: total monitored HTTP requests
print(stats.stalled_requests)  # int: total stalls (unbounded counter)
print(stats.max_lag_ms)        # float: highest lag observed across all requests
print(stats.recent_stalls)     # tuple[RequestStallReport, ...]: bounded by max_recent_stalls

# JSON-ready dictionary representation:
payload = stats.to_dict()
```

You can expose this safely on an excluded internal diagnostic endpoint:

```python
from fastapi import FastAPI
from asyncvet.middleware import AsyncVetASGIMiddleware

api = FastAPI()
app = AsyncVetASGIMiddleware(
    api,
    threshold_ms=50.0,
    exclude_paths=("/healthz", "/internal/*"),
    max_recent_stalls=100,
)


@api.get("/internal/loop-stats")
async def loop_stats() -> dict[str, object]:
    return app.stats().to_dict()
```

---

## Scope Handling & Lifecycle Shutdown

- **`http` scopes**: Monitored unless `enabled=False` or `scope["path"]` matches `exclude_paths`.
- **`websocket` (and any other non-HTTP scopes)**: Passed directly to `self.app(scope, receive, send)` untouched with zero overhead.
- **`lifespan` scopes**: Passed directly to `self.app` without modifying any lifespan message. The middleware passively observes:
  - `lifespan.startup.complete` → starts and keeps the watcher thread warm for the server lifetime.
  - `lifespan.shutdown.complete` / `lifespan.shutdown.failed` (or abnormal lifespan exit) → calls `self.close()` automatically to stop and join the background watcher thread.
- **Standalone / Non-Lifespan Execution**: Active HTTP requests are reference-counted. When not inside an active lifespan session and active requests drop to `0`, the watcher thread is stopped and joined immediately — ensuring **zero leaked background threads** in unit tests, serverless adapters, or direct ASGI calls.
- **Explicit Shutdown & Context Managers**: `middleware.close()` and `await middleware.aclose()` are idempotent, and both `with middleware:` and `async with middleware:` are supported.

```python
async with AsyncVetASGIMiddleware(raw_app, threshold_ms=50.0) as guarded_app:
    await guarded_app(scope, receive, send)
```

---

## Recommended Production Workflow

Combine static analysis, profiling, and live ASGI guarding for end-to-end event-loop safety:

1. **CI / Editor**: Run `asyncvet check` and `asyncvet lsp` to catch blocking calls (`AV001`–`AV017`) before merge.
2. **Staging / Load Tests**: Enable `AsyncVetASGIMiddleware` with `threshold_ms=25.0` and `inject_headers=True` to surface subtle CPU/C-extension stalls in `Server-Timing` and `on_stall` traces.
3. **Production**: Run with `threshold_ms=50.0` (or `100.0`), `exclude_paths=("/healthz", "/readyz", "/metrics")`, `inject_headers=False`, and wire `on_stall` to Prometheus/OpenTelemetry + structured logs.
