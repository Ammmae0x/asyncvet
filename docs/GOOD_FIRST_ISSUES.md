# Contributor Roadmap & Good First Issues

Every task below maps to an **open GitHub issue** grounded in `asyncvet`'s production architecture and 10-repository corpus validation (`1,240` files, `17,201` functions). Please inspect the linked [GitHub Issues](https://github.com/Ammmae0x/asyncvet/issues), comment to claim an issue before starting work, and review [CONTRIBUTING.md](../CONTRIBUTING.md) for local dev setup (`uv sync --group dev`).

---

## Tier A — Starter (`good first issue`)

Approachable, self-contained tasks requiring zero prior compiler/call-graph experience:

| Issue | Area | Summary | Target Files |
| :--- | :---: | :--- | :--- |
| [#19](https://github.com/Ammmae0x/asyncvet/issues/19) | `area: analyzer` | Track `dict`-subscript task overwrites in loops & `asyncio.wait` retention in `AV005` | `src/asyncvet/analyzer.py`, `tests/test_av005_task_lifetime.py` |
| [#22](https://github.com/Ammmae0x/asyncvet/issues/22) | `area: signatures` | Add blocking signatures for Elasticsearch, OpenSearch, and GCS/Azure Blob clients (with clean async client controls; `openpyxl`/`pandas` landed in `#39`) | `src/asyncvet/signatures.py`, `src/asyncvet/indexer.py`, `tests/test_signatures_matrix.py` |

---

## Tier B — Intermediate Core (`help wanted`)

Targeted rule refinements, runtime hooks, and LSP protocol extensions:

| Issue | Area | Summary | Target Files |
| :--- | :---: | :--- | :--- |
| [#26](https://github.com/Ammmae0x/asyncvet/issues/26) | `area: analyzer` `false-positive` | Recognize indirect/offloaded context-manager `__exit__` bridges & configurable ASGI server boundaries in `AV007` (direct bridges landed in `#35`) | `src/asyncvet/analyzer.py`, `src/asyncvet/config.py`, `tests/test_av007_cfg.py` |
| [#27](https://github.com/Ammmae0x/asyncvet/issues/27) | `area: analyzer` | Track helper context managers & aliased `ExitStack` holding threading locks across `await` in `AV013` (direct `ExitStack` scopes landed in `#42`) | `src/asyncvet/analyzer.py`, `src/asyncvet/indexer.py`, `tests/test_av013_and_graph.py` |
| [#29](https://github.com/Ammmae0x/asyncvet/issues/29) | `area: lsp` | Add `textDocument/codeAction` quick fixes for inline ignore insertion/merging and remediation hints | `src/asyncvet/lsp.py`, `src/asyncvet/config.py`, `tests/test_lsp.py` |

---

## Tier C — Deep Systems & Architecture (`help wanted`)

Cross-procedural dataflow, event-loop engine portability, and new static rules:

| Issue | Area | Summary | Target Files |
| :--- | :---: | :--- | :--- |
| [#18](https://github.com/Ammmae0x/asyncvet/issues/18) | `area: analyzer` | Track returned `asyncio.Task` references across helper function boundaries in `AV005` | `src/asyncvet/indexer.py`, `src/asyncvet/analyzer.py`, `tests/test_av005_task_lifetime.py` |
| [#31](https://github.com/Ammmae0x/asyncvet/issues/31) | `area: guard` | Support non-`BaseEventLoop` / `uvloop` `AbstractEventLoop` subclasses in `AsyncLoopGuard` (`pytest --asyncvet-summary` landed in `#41`) | `src/asyncvet/guard.py`, `tests/test_guard_runtime.py` |
| [#32](https://github.com/Ammmae0x/asyncvet/issues/32) | `area: analyzer` | Add `AV014` to detect unbounded `asyncio.TaskGroup` / `create_task` loop fan-out without a concurrency limiter | `src/asyncvet/rules.py`, `src/asyncvet/analyzer.py`, `src/asyncvet/cache.py`, `docs/rules/AV014.md` |
