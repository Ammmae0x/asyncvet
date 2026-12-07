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
