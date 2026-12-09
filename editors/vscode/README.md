# AsyncVet — Async Python Static Analyzer & Call Graph

Official VS Code extension for **[`asyncvet`](https://github.com/Ammmae0x/asyncvet)** — zero-dependency inter-procedural static call-graph analysis, blocking call-graph visualization, inlay hints, rule explanations, and safe auto-fixes for async Python (`3.11+`).

---

## Installation

Install **[`ammmae0x.asyncvet`](https://marketplace.visualstudio.com/items?itemName=ammmae0x.asyncvet)** from the Visual Studio Code Marketplace, or open Quick Open (`Ctrl+P` / `Cmd+P`) and run:

```text
ext install ammmae0x.asyncvet
```

Or via CLI:

```bash
code --install-extension ammmae0x.asyncvet
```

---

## Features

### 1. Inter-Procedural Async Diagnostics (`AV001`–`AV013`, `AV015`–`AV019`)

Powered by `asyncvet lsp` over local `stdio`, AsyncVet maintains an in-memory project call graph across edits and flags async production bugs that single-file linters and type checkers miss:

- **Transitive blocking I/O (`AV002`)** across multi-file sync helper chains, `Protocol` / `ABC` interfaces, and FastAPI/Litestar dependency injections (`async def endpoint()` → `service.process()` → `gateway.charge()` → `requests.post(...)`), with `relatedInformation` links to every hop.
- **Sync locks & `await` deadlocks (`AV003`, `AV013`)** via intra-procedural Basic-Block CFG path tracking.
- **Nested event-loop runs (`AV004`)**, **dangling/loop-overwritten `create_task()` (`AV005`)**, and **unbounded `asyncio.gather(*...)` (`AV006`)**.
- **`CancelledError` swallowing (`AV007`)**, **recursive async retries (`AV008`)**, **`return`/`break`/`continue` in async `finally` (`AV009`)**, and **`yield` in async-generator cleanup (`AV010`)**.
- **Unawaited coroutines (`AV011`, `AV015`)**, **blocking filesystem iterators (`AV012`)**, **unbounded `while` loops without `await`/`yield` (`AV016`)**, **unclosed async resources (`AV017`)**, **shared mutable state races across `await` (`AV018`)**, and **unclosed manually stepped async generators (`AV019`)**.

<details>
<summary>All 18 Active Static Rules (AV001–AV013, AV015–AV019)</summary>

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
| `AV018` | `shared-state-race-across-await` | `warning` | `self.<attr>` read or checked before `await` and mutated afterward without an async lock. |
| `AV019` | `unclosed-async-generator` | `warning` | Local async generator manually stepped (`anext`/`asend`) without `aclosing()` or `aclose()`. |

</details>

### 2. Live Call-Chain Hover & Inlay Hints

- **Hover (`textDocument/hover`)**: Inspect call signatures, `async`/`sync` callee classification, full multi-hop blocking call chains, and rule summaries directly at the cursor.
- **Inlay Hints (`textDocument/inlayHint`)**:
  - Blocking-hop hints (`/* ⚠ blocks via ... */`) on `AV002` and `AV004` call sites.
  - Offloaded-call hints (`/* ✓ offloaded */`) on calls delegated to `asyncio.to_thread`, `loop.run_in_executor`, `anyio.to_thread.run_sync`, `anyio.to_process.run_sync`, `trio.to_thread.run_sync`, `run_in_threadpool`, `sync_to_async`, or configured `offload-functions` / `offload-wrappers` (toggleable via `asyncvet.inlayHints.offloaded`).

### 3. Interactive Offline Blocking Call Graph Webview

Run **AsyncVet: Show Blocking Call Graph** from the Command Palette or click the graph icon in the Python editor title bar to open an interactive, 100% offline Webview visualizing multi-hop `async` → `sync` → `blocking` paths for the current file or workspace.

### 4. Rule Explainer (`asyncvet.explainRule`)

Run **AsyncVet: Explain Rule** (or enter a rule ID such as `AV002`) to view rule severity, rationale, bad/good code examples, and inline suppression syntax (`# asyncvet: ignore[AV002]`) powered by `asyncvet explain --json`.

### 5. Environment Doctor (`asyncvet.runDoctor`)

Run **AsyncVet: Run Doctor (Environment Check)** to run `asyncvet doctor --json` and inspect your active `asyncvet` version, Python runtime, discovered `pyproject.toml` / `asyncvet.toml` config, enabled rules, cache directory status, and `pytest11` plugin registration.

### 6. Safe Auto-Fixes (`asyncvet.safeFixCurrentFile` & `asyncvet.autoFixOnSave`)

Run **AsyncVet: Apply Safe Fixes to Current File** (or opt into `asyncvet.autoFixOnSave`) to apply strictly `SAFE`, format-preserving `asyncvet fix` edits without enabling `--unsafe-fixes`.

---

## Requirements

- **VS Code** `1.85.0` or newer.
- **`asyncvet >= 0.5.0`** (requires Python `3.11+` with zero third-party runtime dependencies).

The extension resolves `asyncvet` automatically in the following order:

1. Explicit **`asyncvet.executablePath`** setting (supports `${workspaceFolder}`).
2. Workspace Python virtual environment (`.venv` or `venv` in the workspace folder).
3. System **`PATH`** (`asyncvet`).
4. Automatic **`uvx`** fallback (`uvx --from asyncvet asyncvet`) when `asyncvet.useUvxFallback` is `true` and `uvx` is installed.

To install `asyncvet` in your project:

```bash
uv add --dev asyncvet
# or
pip install asyncvet
```

---

## Commands

| Command Title | Command ID | Description |
| :--- | :--- | :--- |
| `AsyncVet: Restart Language Server` | `asyncvet.restartServer` | Restarts the `asyncvet lsp` language server process. |
| `AsyncVet: Show Blocking Call Graph` | `asyncvet.showBlockingGraph` | Opens the interactive offline Blocking Call Graph Webview for the active Python file or workspace. |
| `AsyncVet: Explain Rule` | `asyncvet.explainRule` | Prompts for a rule ID (e.g. `AV002`) and opens its explanation, examples, and suppression syntax. |
| `AsyncVet: Run Doctor (Environment Check)` | `asyncvet.runDoctor` | Runs `asyncvet doctor` and displays environment, configuration, cache, and plugin diagnostics. |
| `AsyncVet: Apply Safe Fixes to Current File` | `asyncvet.safeFixCurrentFile` | Applies strictly safe `asyncvet fix` edits to the currently active Python file. |
| `AsyncVet: Show Output` | `asyncvet.showOutput` | Reveals the **AsyncVet** output channel. |

---

## Extension Settings

| Setting | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `asyncvet.enabled` | `boolean` | `true` | Enable or disable the AsyncVet Python language server. |
| `asyncvet.executablePath` | `string` | `""` | Optional explicit path to the `asyncvet` executable (supports `${workspaceFolder}`). |
| `asyncvet.useUvxFallback` | `boolean` | `true` | Fall back to `uvx --from asyncvet asyncvet` when `asyncvet` is not installed in the workspace venv or PATH. |
| `asyncvet.extraArgs` | `string[]` | `[]` | Additional arguments passed to `asyncvet lsp` (e.g. `["--config", "asyncvet.toml"]`). |
| `asyncvet.inlayHints.offloaded` | `boolean` | `true` | Show `/* ✓ offloaded */` inlay hints on thread/process-offloaded calls. |
| `asyncvet.trace.server` | `"off" \| "messages" \| "verbose"` | `"off"` | Traces communication between VS Code and the AsyncVet language server. |
| `asyncvet.debugLsp` | `boolean` | `false` | Pass `--debug` to `asyncvet lsp` for verbose stderr logging in the AsyncVet output channel. |
| `asyncvet.autoFixOnSave` | `boolean` | `false` | Automatically apply strictly safe `asyncvet fix` edits when saving Python files. |

---

## Privacy & Security

- **100% Local Execution**: Communicates with `asyncvet lsp` strictly over local `stdio` (`shell: false`).
- **Zero Telemetry**: The extension collects no telemetry, analytics, or crash reports.
- **Read-Only Static Analysis**: Source analysis uses Python's `ast` module without executing your project code. When `asyncvet.useUvxFallback` is enabled and no local `asyncvet` binary is found, `uvx` may fetch `asyncvet` from PyPI on first run; disable `asyncvet.useUvxFallback` in strictly air-gapped environments.
- **Offline Webviews**: All Webview panels enforce a strict Content Security Policy with zero external scripts, fonts, or network requests.

---

## License

Released under the [MIT License](LICENSE) (`Copyright (c) 2026 Ammmae0x`).
