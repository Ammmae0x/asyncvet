# Migrating from `0.x` to `v1.0.0`

`asyncvet` `1.0.0` graduates the analyzer, CLI, runtime `pytest` guard, ASGI middleware, Language Server, and VS Code extension to production stability under Semantic Versioning (`1.x`), with **zero runtime dependencies** (pure Python `3.11+` stdlib).

---

## What Changed for `0.x` Users

### 1. Backward Compatibility & Zero-Churn Rule Stability Contract
- All `24` rules from `0.7.0` (`AV001`–`AV013`, `AV015`–`AV025`) retain their exact IDs, canonical names, and default severities (`AV014` remains reserved for `#32`).
- See [docs/STABILITY.md](STABILITY.md) for the formal `1.x` stability tiers (`stable`, `preview`, `deprecated`) and queryable catalog via `asyncvet rules [--category ...] [--severity ...] [--json] [--markdown]`.
- Canonical rule names and legacy aliases resolve automatically in `select`, `ignore`, `per-file-ignores`, `--select`, `--ignore`, and `asyncvet explain`.

### 2. Higher-Order `AV002` Taint & 6 New Rules (`AV026`–`AV031`)
`1.0.0` adds inter-procedural higher-order callable/`functools.partial`/`lambda` taint flow to `AV002` and enables 6 new rules (`30` active rules total):

| Rule ID | Name | Severity | Catch |
| :--- | :--- | :--- | :--- |
| `AV026` | `asyncio-run-in-async` | `error` | `asyncio.run` / `anyio.run` / `trio.run` inside `async def` |
| `AV027` | `busy-wait-sleep-zero-loop` | `warning` | `while` loops yielding solely via `await sleep(0)` |
| `AV028` | `shield-raw-coroutine` | `warning` | `await asyncio.shield(coro())` without a retained `Task` handle |
| `AV029` | `swallowed-cancelled-error` | `warning` | `CancelledError` / `BaseException` handlers exiting without `raise` |
| `AV030` | `shared-global-mutation-across-await` | `warning` | Module-level mutable containers / `global` vars mutated across `await` |
| `AV031` | `unbounded-async-queue` | `info` | `asyncio.Queue()` without `maxsize` inside producer/worker loops |

Incremental JSON caches automatically detect `CACHE_SCHEMA_VERSION = "2.9"` and rebuild cleanly on the first run.

---

## Incremental Adoption for Legacy Codebases (Baseline Ratchet)

Large teams can adopt `asyncvet` `1.0.0` in CI immediately without fixing every historical warning upfront:

```bash
# 1. Capture existing debt with 64-char line-shift-resilient SHA-256 fingerprints
asyncvet baseline create src/ --output .asyncvet-baseline.json

# 2. Check status (remaining debt, new regressions, resolved entries ready to prune)
asyncvet baseline status src/ --baseline .asyncvet-baseline.json [--json]

# 3. Fail CI only on new findings (and optionally fail when resolved debt is ready to prune)
asyncvet check src/ --baseline .asyncvet-baseline.json --fail-on-stale-baseline
```

Or configure the baseline once in `pyproject.toml`:

```toml
[tool.asyncvet]
baseline = ".asyncvet-baseline.json"
```

Line insertions or edits above an unchanged baselined function no longer invalidate its SHA-256 fingerprint.

---

## Enterprise CI Exporters & Interactive HTML Dashboard

- **`--format junit`**: Standard JUnit XML (`<testsuites>` / `<testsuite>` / `<testcase>` / `<failure>`) for Jenkins, Azure Pipelines, CircleCI, and GitLab test tabs.
- **`--format rdjson`**: Reviewdog Diagnostic Format for inline PR review annotations.
- **`--format gitlab`**: GitLab Code Quality JSON reports.
- **`--format html`**: Self-contained, offline, zero-CDN interactive engineering dashboard combining Readiness Score & Grade, Refactor ROI Hotspot, Suppression Debt, search/severity/rule filters, and expandable call chains.

---

## Frozen `1.0.0` Public Python API

All primary entry points are exported and `__all__`-documented from top-level `asyncvet`:

- `analyze_paths`, `AsyncVetConfig`, `load_config`
- `AuditReport`, `build_audit_report`, `RefactorRecommendation`
- `BaselineFile`, `BaselineEntry`, `BaselineStatusReport`
- `SuppressionAuditReport`, `collect_suppressions`
- `ProjectStats`
- `AsyncVetPlugin`, `CustomRuleSpec`
- `AsyncVetASGIMiddleware`, `RequestStallReport`, `ASGIStats`
- `loop_guard`, `AsyncLoopGuard`, `EventLoopTracer`, `trace_loop`
