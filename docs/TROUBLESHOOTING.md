# Troubleshooting

## False Positives on Custom Async Wrappers or Non-Blocking Helpers

If your project wraps a synchronous function in a custom executor helper (e.g., `my_app.pool.run_blocking(fn)`), declare it in `pyproject.toml`:

```toml
[tool.asyncvet]
offload-functions = ["my_app.pool.run_blocking"]
```

If a helper matches a name in `signatures.py` but is verified non-blocking in your codebase, mark it safe globally or suppress a single line:

```toml
[tool.asyncvet]
safe-calls = ["custom_fast_helper"]
```

```python
safe_legacy_call()  # asyncvet: ignore[AV001]
```

## False Positives on `open()` Inside `pytest --asyncvet`

Third-party test helpers or fixture loaders occasionally open local files on the event-loop thread (for example loading fixture JSON files). You can:

1. Pass `--asyncvet-allow-open` while keeping `time.sleep`, `socket`, `subprocess`, `sqlite3`, and task-leak checks active.
2. Or pass `allow_paths=(str(FIXTURES_DIR),)` to `loop_guard(...)`.

## `AV002` Does Not Trace Into Third-Party Installed Packages

By design, `asyncvet` builds its call graph across your project's source files and matches terminal calls against `BLOCKING_SIGNATURES` + `extra-blocking-calls`. It does not parse arbitrary `site-packages` trees for performance and determinism. Add third-party blocking endpoints to `extra-blocking-calls` in `pyproject.toml` or submit a PR adding them to [src/asyncvet/signatures.py](../src/asyncvet/signatures.py).

## Event-Loop Lag Watchdog Sensitivity on Loaded CI Runners

Shared CI VMs can experience brief OS scheduling jitter (5–15ms). When using `--asyncvet-max-lag-ms` in CI, set a realistic threshold (for example `25.0`–`50.0` ms) to catch true synchronous stalls without flaky jitter failures.

## Functions Imported by Value Before `loop_guard()` Activates

Because `AsyncLoopGuard` patches module attributes (`time.sleep`, `builtins.open`, `socket.socket.connect`, `subprocess`, `sqlite3.connect`), code that captured `from time import sleep` prior to entering `loop_guard()` continues holding the original function object. Prefer importing the module (`import time; time.sleep(...)`) in code under test.

## Runtime Cancellation Guards & Intentional ASGI Boundaries (`AV007`)

While `AV007` recognizes deferred post-`try` re-raises (`body_exc = e; ... if body_exc is not None: raise body_exc`) and inter-procedural `-> NoReturn` / `typing.Never` helpers (`self._convert_socket_error(exc)`), it conservatively flags conditional `if (t := asyncio.current_task()) and t.cancelling(): raise` guards and top-level server `except BaseException:` isolation loops. If a handler intentionally isolates cancellation or server errors, add `# asyncvet: ignore[AV007]` with a brief rationale comment. See [docs/REAL_WORLD_VALIDATION.md](REAL_WORLD_VALIDATION.md) for real-world examples.

## Verifying Config, Cache, or `pytest11` Setup

Run `asyncvet doctor` (or `asyncvet doctor --json`) to inspect which config file was discovered, whether keys parsed cleanly, how many rules are enabled, and whether the `pytest11` entry point is registered. To bypass stale cached summaries when debugging rules or plugins, pass `--no-cache`.

## Debugging Editor Integration (`asyncvet lsp`)

If editor diagnostics do not appear when running `asyncvet lsp`, launch the server with `asyncvet lsp --debug` (or point your editor configuration's command arguments to `["lsp", "--debug"]`). All LSP debug messages are written strictly to `stderr` so `stdout` remains pure JSON-RPC 2.0, and unsaved editor buffers never pollute `.asyncvet_cache`. See [docs/EDITOR_INTEGRATION.md](EDITOR_INTEGRATION.md) for Neovim, Helix, Zed, and VS Code configurations.

## Understanding `AV015` (Unawaited Coroutines Stored or Passed Along)

`AV015` tracks coroutine objects created from `async def` functions and bound to locals, attributes, or containers when control flow can leave the function or overwrite the binding without `await`, task scheduling (`create_task`, `ensure_future`, `gather`, `wait`, `TaskGroup.create_task`), returning the coroutine to a caller, or `.close()`. If a custom helper consumes coroutine objects safely, prefer returning the coroutine directly or awaiting it explicitly, or suppress the intentional handoff line with `# asyncvet: ignore[AV015]`.

## Busy-Wait `while` Loops Inside `async def` (`AV016`)

`AV016` flags unbounded `while` loops inside `async def` whose body has no `await`, `async for`, `async with`, or `yield` across any execution path. Bounded progress loops that directly advance a loop-condition cursor (such as `idx += 1`, `.pop()`, or `.popitem()`) or exit cleanly on every iteration are excluded. If an `async def` intentionally delegates condition-variable mutation to a helper method inside a short bounded loop (such as an eviction helper `self._pop(...)`), either yield briefly with `await asyncio.sleep(0)` if the loop can grow large, or annotate with `# asyncvet: ignore[AV016]` and a short rationale.

## Live Event-Loop Stall Tracing (`asyncvet trace`)

Use `asyncvet trace` to catch runtime stalls that only appear under production-like payloads or third-party C/native extensions:

```bash
asyncvet trace --threshold-ms 25 --trace-out stall-trace.json -- your_app.py
```

Open `stall-trace.json` in Chrome (`chrome://tracing`) or Perfetto (`https://ui.perfetto.dev`) to inspect exact stall windows, stack frames, and task-count deltas without installing any extra Python dependencies.

## Handling `AV017` (`unclosed-async-resource`)

`AV017` flags known async network/database resources (`aiohttp.ClientSession`, `httpx.AsyncClient`, `aiosqlite.connect`, `websockets.connect`, `asyncpg.connect`/`create_pool`) created in an `async def` when control flow can exit or overwrite the binding without `async with`, explicit `await resource.close()` / `aclose()`, or ownership escape (`return`, `self.*`, `nonlocal`/`global` assignment). Prefer `async with ... as client:` or `try: ... finally: await client.aclose()`. For intentional unclosed-resource fixtures in test suites, annotate `# asyncvet: ignore[AV017]`.

## Surgical Auto-Fixes (`asyncvet fix`)

Preview proposed edits without modifying files first using:

```bash
asyncvet fix src/ --dry-run --diff
```

If an expected transform is skipped automatically, check whether `# asyncvet: ignore[...]` / `# noqa: AV...` suppresses that line or whether a local variable/parameter shadows `asyncio`. All rewrites preserve existing CRLF/LF newlines and inline comments and are validated with `ast.parse()` before atomic replacement.
