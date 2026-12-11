# Contributor Roadmap & Good First Issues

Every task in this backlog is tracked in [GitHub Issues](https://github.com/Ammmae0x/asyncvet/issues). Please inspect open issues, comment to claim an issue before starting work, and review [CONTRIBUTING.md](../CONTRIBUTING.md) for local dev setup (`uv sync --group dev`).

---

## Recently Completed Wave (`main` / `[Unreleased]`)

All eight previously tracked contributor issues (`#18`, `#19`, `#22`, `#26`, `#27`, `#29`, `#31`, `#32`) have been implemented on `main`:

| Issue | Area | Resolution Summary | Target Files |
| :--- | :---: | :--- | :--- |
| [#18](https://github.com/Ammmae0x/asyncvet/issues/18) | `area: analyzer` | Tracked `returns_task` helper calls across function/module boundaries in `AV005` | `src/asyncvet/indexer.py`, `src/asyncvet/analyzer.py`, `tests/test_av005_task_lifetime.py` |
| [#19](https://github.com/Ammmae0x/asyncvet/issues/19) | `area: analyzer` | Tracked static-key `dict`-subscript loop overwrites & `asyncio.wait` retention in `AV005` | `src/asyncvet/analyzer.py`, `tests/test_av005_task_lifetime.py` |
| [#22](https://github.com/Ammmae0x/asyncvet/issues/22) | `area: signatures` | Added blocking signatures for Elasticsearch, OpenSearch, and GCS/Azure Blob clients (plus `openpyxl`/`pandas`) | `src/asyncvet/signatures.py`, `src/asyncvet/indexer.py`, `tests/test_signatures_matrix.py` |
| [#26](https://github.com/Ammmae0x/asyncvet/issues/26) | `area: analyzer` | Added indirect `__enter__` / `run_sync(__exit__)` bridges & configurable `cancellation-boundaries` in `AV007` | `src/asyncvet/analyzer.py`, `src/asyncvet/config.py`, `tests/test_av007_cfg.py` |
| [#27](https://github.com/Ammmae0x/asyncvet/issues/27) | `area: analyzer` | Tracked `@contextmanager` lock helpers & pre-constructed/aliased `ExitStack` scopes in `AV013` | `src/asyncvet/analyzer.py`, `src/asyncvet/indexer.py`, `tests/test_av013_and_graph.py` |
| [#29](https://github.com/Ammmae0x/asyncvet/issues/29) | `area: lsp` | Implemented `textDocument/codeAction` Quick Fixes (`codeActionProvider`) for inline ignore insertion & merging | `src/asyncvet/lsp.py`, `tests/test_lsp.py`, `editors/vscode/test/lsp_bridge.test.ts` |
| [#31](https://github.com/Ammmae0x/asyncvet/issues/31) | `area: guard` | Added refcounted loop-instance `create_task` fallback interception for non-`BaseEventLoop` loops (plus `--asyncvet-summary`) | `src/asyncvet/guard.py`, `tests/test_guard_hardening.py` |
| [#32](https://github.com/Ammmae0x/asyncvet/issues/32) | `area: analyzer` | Registered rule `AV014` (`unbounded-task-loop-fanout`) and documented [docs/rules/AV014.md](rules/AV014.md) | `src/asyncvet/rules.py`, `src/asyncvet/analyzer.py`, `src/asyncvet/cache.py`, `docs/rules/AV014.md` |
