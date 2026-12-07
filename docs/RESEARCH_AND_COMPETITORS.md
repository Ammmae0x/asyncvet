# Ecosystem Research, Competitor Analysis, and Candidate Evaluation

This document records the Phase 1 ecosystem research conducted prior to building `asyncvet`.

## 1. Competitor & Existing Tool Analysis (18 Tools Evaluated)

| # | Tool / Project | Reference | What It Does | Concrete Gaps / Pain Points |
| :--- | :--- | :--- | :--- | :--- |
| 1 | **Ruff (`ASYNC`, `RUF006`)** | `https://github.com/astral-sh/ruff` | Intra-procedural Rust linter | Explicitly single-function only; misses `async def -> sync_helper() -> requests.get()`, loop-overwritten `create_task`, `threading.Lock` in `async def`, unbounded `gather`, recursive async retries, cross-file unawaited coroutines. |
| 2 | **`flake8-async`** | `https://github.com/python-trio/flake8-async` | Intra-procedural Flake8 plugin | Trio/AnyIO-focused; no cross-function or cross-file call-graph propagation. |
| 3 | **`blockbuster`** | `https://github.com/cbornet/blockbuster` | Runtime monkeypatcher for tests | Blind to untested branches (error handlers, retry fallbacks, webhooks) and structural concurrency bugs (`gather`, `CancelledError`, recursive retry). |
| 4 | **`pyleak`** | `https://github.com/deepankarm/pyleak` | Runtime test leak detector | Runtime-only; no static call-graph analysis or CI SARIF reporting. |
| 5 | **`strato`** | `https://github.com/tasercake/strato` | Experimental Rust/ty blocking checker | Not on PyPI, built on unstable `ty` internals, checks only blocking seeds (no task leaks, lock-in-async, cancellation, unbounded `gather`, recursive retry, baselines, or runtime `pytest` guard), high barrier for Python contributors. |
| 6 | **`aiodebug`** | `https://github.com/qntln/aiodebug` | Passive production slow-callback logger | Reactive runtime logging only; cannot fail CI or pinpoint static call chains. |
| 7 | **`mypy`** | `https://github.com/python/mypy` | Static type checker | Treats sync blocking calls inside `async def` as valid types; blind to event-loop hazards. |
| 8 | **`pyright` / `basedpyright`** | `https://github.com/microsoft/pyright` | Strict static type checker | No blocking I/O, sync lock, unbounded fan-out, or runtime loop verification. |
| 9 | **`pylint`** | `https://github.com/pylint-dev/pylint` | General Python AST linter | Heavy configuration, slow, lacks inter-procedural async blocking call-graph analysis. |
| 10 | **`bandit`** | `https://github.com/PyCQA/bandit` | Security AST scanner | Misses async availability/DoS hazards (loop starvation, task leaks, recursive retry stack growth). |
| 11 | **`semgrep` (OSS)** | `https://github.com/semgrep/semgrep` | Multi-language SAST | Cross-file inter-procedural analysis (`--pro`) is gated behind commercial licensing; OSS is single-file. |
| 12 | **`codeql`** | `https://github.com/github/codeql` | Enterprise query engine | Non-OSI CLI license, slow DB build, unusable as a fast `pre-commit` hook or `pytest` plugin. |
| 13 | **`deptry`** | `https://github.com/osprey-oss/deptry` | Python dependency hygiene CLI | Benchmark model for how a focused tool filling a Ruff/Mypy gap earns broad `pyproject.toml` adoption. |
| 14 | **`griffe`** | `https://github.com/mkdocstrings/griffe` | API signature diffing | Focused on public API breaking changes rather than runtime/async correctness. |
| 15 | **`mcp-validation` / `mcp-scan`** | `https://github.com/RHEcosystemAppEng/mcp-validation` | MCP compliance & prompt scanning | Narrowly scoped to MCP protocol/security rather than general Python async reliability. |
| 16 | **`tool-schema-lint` / `schemafit`** | `https://github.com/OrionArchitekton/schemafit` | LLM JSON Schema compatibility linters | Crowded niche with high vendor-rule churn. |
| 17 | **`vcrpy`** | `https://github.com/kevin1024/vcrpy` | HTTP cassette testing | Struggles with streaming SSE / stdio transports (issues `#597`, `#989`); `agent-vcr` / `testmcpy` emerging. |
| 18 | **`squawk` / `migration-lint` / `pg-migration-guard`** | `https://pypi.org/project/migration-lint/` | SQL/Alembic lock linters | Existing tools already cover Postgres/Alembic DDL lock hazards well. |

## 2. Candidate Scoring Matrix (1–10 Scale Across 10 Criteria)

| Candidate Idea | Demand | Severity | Unmet | Feasibility | Diff. | Contrib. | Downstream Dep. | Maint. | Sec/Rel | v0.1 Utility | **Total (/100)** |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **1. `asyncvet` (Selected)** | 9 | 9 | 10 | 9 | 9 | 10 | 9 | 9 | 9 | 9 | **92** |
| 2. Streaming SSE / Stdio Cassette Recorder | 8 | 7 | 7 | 8 | 8 | 7 | 8 | 7 | 8 | 8 | **76** |
| 3. Structured Log Secret/PII Taint Verifier | 8 | 9 | 6 | 7 | 7 | 7 | 7 | 7 | 9 | 7 | **74** |
| 4. LLM Tool Schema & MCP Contract Linter | 8 | 7 | 6 | 8 | 6 | 7 | 7 | 6 | 8 | 8 | **73** |
| 5. Virtualenv Hallucinated API Verifier | 8 | 7 | 6 | 6 | 7 | 6 | 7 | 7 | 8 | 6 | **71** |
| 6. Alembic Migration Lock Linter | 7 | 9 | 5 | 8 | 5 | 7 | 7 | 8 | 7 | 6 | **69** |

## 3. Why `asyncvet` Won

1. **Unmet Gap**: Combines **multi-file inter-procedural static call-graph analysis** AND a **zero-config `pytest` runtime event-loop guard** in one pure-Python, zero-dependency package.
2. **Downstream Dependency Fit**: Every async Python service (`FastAPI`, `aiohttp`, `Pyrogram`/`Telethon`, `MCP` servers, async SDKs) can add `asyncvet` to `[dependency-groups].dev` and CI workflows with zero dependency conflicts.
3. **High Contributor Surface**: Library blocking signatures (`signatures.py`), AST edge cases, and framework examples create natural, meaningful `good first issue` opportunities for Python developers.
