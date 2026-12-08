# Contributor Roadmap & Good First Issues

Every task below maps to an **open GitHub issue** grounded in `asyncvet`'s production architecture and 10-repository corpus validation (`1,240` files, `17,201` functions). Please inspect the linked [GitHub Issues](https://github.com/Ammmae0x/asyncvet/issues), comment to claim an issue before starting work, and review [CONTRIBUTING.md](../CONTRIBUTING.md) for local dev setup (`uv sync --group dev`).

---

## Tier A — Starter (`good first issue`)

Approachable, self-contained tasks requiring zero prior compiler/call-graph experience:

| Issue | Area | Summary | Target Files |
| :--- | :---: | :--- | :--- |
| [#19](https://github.com/Ammmae0x/asyncvet/issues/19) | `area: analyzer` | Track `dict`-subscript task overwrites in loops & `asyncio.wait` retention in `AV005` | `src/asyncvet/analyzer.py`, `tests/test_av005_task_lifetime.py` |
| [#22](https://github.com/Ammmae0x/asyncvet/issues/22) | `area: signatures` | Add blocking signatures for Elasticsearch, OpenSearch, GCS/Azure Blob, `openpyxl`, and `pandas` I/O (with clean async client controls) | `src/asyncvet/signatures.py`, `src/asyncvet/indexer.py`, `tests/test_signatures_matrix.py` |
| [#23](https://github.com/Ammmae0x/asyncvet/issues/23) | `area: cli` | Add `asyncvet init --detect` smart framework presets using stdlib `tomllib` | `src/asyncvet/cli.py`, `src/asyncvet/config.py`, `tests/test_cli_formatters.py` |
| [#24](https://github.com/Ammmae0x/asyncvet/issues/24) | `area: cli` | Add `asyncvet check --watch` pure-stdlib `mtime_ns` polling mode | `src/asyncvet/cli.py`, `src/asyncvet/indexer.py`, `tests/test_cli_formatters.py` |
| [#25](https://github.com/Ammmae0x/asyncvet/issues/25) | `area: testing` | Add deterministic stdlib AST fuzz & crash-resilience property test harness (Python 3.11–3.14) | `tests/test_ast_fuzz_resilience.py` |

---

## Tier B — Intermediate Core (`help wanted`)

Targeted rule refinements, runtime hooks, and LSP protocol extensions:

| Issue | Area | Summary | Target Files |
| :--- | :---: | :--- | :--- |
| [#26](https://github.com/Ammmae0x/asyncvet/issues/26) | `area: analyzer` `false-positive` | Recognize sync context-manager `__exit__` conditional re-raise bridges & configurable ASGI server boundaries in `AV007` | `src/asyncvet/analyzer.py`, `src/asyncvet/config.py`, `tests/test_av007_and_av009_v020.py` |
| [#27](https://github.com/Ammmae0x/asyncvet/issues/27) | `area: analyzer` | Track `contextlib.ExitStack` and helper context managers holding threading locks across `await` in `AV013` | `src/asyncvet/analyzer.py`, `src/asyncvet/indexer.py`, `tests/test_av013_sync_lock_across_await.py` |
| [#28](https://github.com/Ammmae0x/asyncvet/issues/28) | `area: guard` | Detect synchronous DNS resolution (`socket.getaddrinfo`, `gethostbyname`, `gethostbyaddr`) in `AsyncLoopGuard` | `src/asyncvet/guard.py`, `tests/test_guard_and_pytest_plugin.py` |
| [#29](https://github.com/Ammmae0x/asyncvet/issues/29) | `area: lsp` | Add `textDocument/codeAction` quick fixes for inline ignore insertion/merging and remediation hints | `src/asyncvet/lsp.py`, `src/asyncvet/config.py`, `tests/test_lsp.py` |

---

## Tier C — Deep Systems & Architecture (`help wanted`)

Cross-procedural dataflow, event-loop engine portability, and new static rules:

| Issue | Area | Summary | Target Files |
| :--- | :---: | :--- | :--- |
| [#18](https://github.com/Ammmae0x/asyncvet/issues/18) | `area: analyzer` | Track returned `asyncio.Task` references across helper function boundaries in `AV005` | `src/asyncvet/indexer.py`, `src/asyncvet/analyzer.py`, `tests/test_av005_task_lifetime.py` |
| [#30](https://github.com/Ammmae0x/asyncvet/issues/30) | `area: callgraph` | Support `anyio.to_process.run_sync`, `trio.to_thread.run_sync`, `concurrent.futures` executors, local offload wrappers, & custom arg indices | `src/asyncvet/signatures.py`, `src/asyncvet/indexer.py`, `src/asyncvet/config.py`, `tests/test_type_aware_callgraph.py` |
| [#31](https://github.com/Ammmae0x/asyncvet/issues/31) | `area: guard` | Support non-`BaseEventLoop` / `uvloop` `AbstractEventLoop` subclasses in `AsyncLoopGuard` & add `pytest --asyncvet-summary` | `src/asyncvet/guard.py`, `src/asyncvet/pytest_plugin.py`, `tests/test_guard_and_pytest_plugin.py` |
| [#32](https://github.com/Ammmae0x/asyncvet/issues/32) | `area: analyzer` | Add `AV014` to detect unbounded `asyncio.TaskGroup` / `create_task` loop fan-out without a concurrency limiter | `src/asyncvet/rules.py`, `src/asyncvet/analyzer.py`, `src/asyncvet/cache.py`, `docs/rules/AV014.md`, `tests/test_analyzer_edge_cases.py` |
