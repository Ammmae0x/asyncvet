# `asyncvet` `v1.0.0` Rule Stability Contract

Starting in `1.x`, `asyncvet` guarantees strict semantic versioning stability across rule IDs, default severities, categories, and configuration aliases.

## Stability Tiers

| Tier | Contract |
| :--- | :--- |
| `stable` | Rule ID, canonical name, and default severity will not be removed or silently narrowed in `1.x`. Breaking changes require a `2.0.0` major release. |
| `preview` | Experimental rule whose thresholds or heuristics may evolve across minor releases before promotion to `stable`. |
| `deprecated` | Superseded rule retained with automatic alias resolution; emits deprecation notice only when explicitly selected. |

## Categories

Every built-in rule maps to one of five stability categories queryable via `asyncvet rules --category <cat>`:

- `blocking`: Synchronous I/O, DNS, subprocess, sleep, or blocking context managers/iterators on the event loop.
- `concurrency`: Async/sync lock races, deadlocks, lock-order inversions, busy-wait loops, and unbounded fan-out.
- `cancellation`: `CancelledError` / `BaseException` swallowing, `finally` control-flow traps, `shield()` leaks, and unawaited cancellations.
- `resource`: Unclosed async clients/connections/generators, dangling tasks, and unbounded queues.
- `correctness`: Nested event-loop runners and unawaited coroutine calls/variables.

## Rule-ID Alias Resolution

`asyncvet.stability.resolve_rule_id()` resolves canonical IDs (`AV001`), kebab-case rule names (`direct-blocking-call`), and legacy aliases (`nested-event-loop`, `unbounded-queue`) across:

- `pyproject.toml` / `asyncvet.toml` (`select`, `ignore`, `per-file-ignores`)
- CLI `--select`, `--ignore`, and `asyncvet explain <RULE>`
- Programmatic `get_rule()` and `get_rule_stability()`

## Built-in Rule Catalog (`31` Active Rules)

| Rule ID | Name | Severity | Category | Stability | Since |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `AV001` | `direct-blocking-call` | `error` | `blocking` | `stable` | `0.1.0` |
| `AV002` | `transitive-blocking-call` | `error` | `blocking` | `stable` | `0.1.0` |
| `AV003` | `sync-lock-in-async` | `error` | `concurrency` | `stable` | `0.1.0` |
| `AV004` | `nested-event-loop-run` | `error` | `correctness` | `stable` | `0.1.0` |
| `AV005` | `dangling-background-task` | `warning` | `resource` | `stable` | `0.1.0` |
| `AV006` | `unbounded-concurrency-gather` | `warning` | `concurrency` | `stable` | `0.1.0` |
| `AV007` | `cancelled-error-swallowed` | `error` | `cancellation` | `stable` | `0.1.0` |
| `AV008` | `recursive-async-retry` | `warning` | `concurrency` | `stable` | `0.1.0` |
| `AV009` | `return-in-async-finally` | `error` | `cancellation` | `stable` | `0.1.0` |
| `AV010` | `yield-in-async-cancel-or-finally` | `error` | `cancellation` | `stable` | `0.1.0` |
| `AV011` | `unawaited-coroutine-call` | `error` | `correctness` | `stable` | `0.1.0` |
| `AV012` | `blocking-iterator-in-async` | `warning` | `blocking` | `stable` | `0.1.0` |
| `AV013` | `sync-lock-held-across-await` | `error` | `concurrency` | `stable` | `0.3.0` |
| `AV014` | `unbounded-task-loop-fanout` | `warning` | `concurrency` | `stable` | `1.0.0` |
| `AV015` | `unawaited-coroutine` | `error` | `correctness` | `stable` | `0.4.0` |
| `AV016` | `async-loop-without-yield` | `warning` | `concurrency` | `stable` | `0.4.0` |
| `AV017` | `unclosed-async-resource` | `warning` | `resource` | `stable` | `0.4.0` |
| `AV018` | `shared-state-race-across-await` | `warning` | `concurrency` | `stable` | `0.5.0` |
| `AV019` | `unclosed-async-generator` | `warning` | `resource` | `stable` | `0.5.0` |
| `AV020` | `fire-and-forget-task` | `warning` | `resource` | `stable` | `0.6.0` |
| `AV021` | `sync-context-manager-in-async` | `warning` | `blocking` | `stable` | `0.6.0` |
| `AV022` | `async-lock-reentrant-deadlock` | `error` | `concurrency` | `stable` | `0.6.0` |
| `AV023` | `unbounded-concurrency-gather` | `warning` | `concurrency` | `stable` | `0.7.0` |
| `AV024` | `async-lock-order-inversion` | `error` | `concurrency` | `stable` | `0.7.0` |
| `AV025` | `cancelled-task-not-awaited` | `warning` | `cancellation` | `stable` | `0.7.0` |
| `AV026` | `asyncio-run-in-async` | `error` | `correctness` | `stable` | `1.0.0` |
| `AV027` | `busy-wait-sleep-zero-loop` | `warning` | `concurrency` | `stable` | `1.0.0` |
| `AV028` | `shield-raw-coroutine` | `warning` | `cancellation` | `stable` | `1.0.0` |
| `AV029` | `swallowed-cancelled-error` | `warning` | `cancellation` | `stable` | `1.0.0` |
| `AV030` | `shared-global-mutation-across-await` | `warning` | `concurrency` | `stable` | `1.0.0` |
| `AV031` | `unbounded-async-queue` | `info` | `resource` | `stable` | `1.0.0` |
