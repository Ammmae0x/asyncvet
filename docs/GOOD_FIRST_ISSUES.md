# Good First Issues & Contributor Backlog

Every task below addresses real functionality, precision, compatibility, or ecosystem integrations. Contributors are welcome to claim or open an issue on GitHub Issues before starting work.

---

### 1. Inter-Procedural `NoReturn` Re-Raise Tracking in `AV007`
- **Problem**: Low-level async libraries delegate exception conversion/re-raise to helper methods annotated `-> NoReturn` (e.g., `self._convert_socket_error(exc)` inside `except BaseException as exc:` in `anyio/_backends/_trio.py`). Because `AV007` only checks intra-procedural exits today, those call sites emit false positives.
- **Expected Behavior**: Resolve single-hop project helper callees annotated `-> NoReturn` whose body ends cleanly in `raise` (and never `return`s), treating the helper invocation as guaranteed termination by raise without relaxing checks for ordinary returning helpers.
- **Acceptance Criteria**: Update `src/asyncvet/analyzer.py` and add positive/negative tests in `tests/test_av007_cfg.py`.
- **Files**: `src/asyncvet/analyzer.py`, `src/asyncvet/indexer.py`, `tests/test_av007_cfg.py`
- **Difficulty**: Medium | **Background**: Python AST & typing

### 2. Detect `dict`-Subscript Overwrites & `asyncio.wait` Sets in `AV005`
- **Problem**: `AV005` tracks local variables, loop overwrites, mutually exclusive `If`/`Match` branches, `TaskGroup`, and collection mutators like `.add()`, while dynamic `tasks[key] = asyncio.create_task(...)` subscript tracking across loops and `asyncio.wait(...)` edge cases need broader coverage.
- **Expected Behavior**: Ensure dict-retained tasks and `asyncio.wait` sets remain zero-FP while repeated overwrites of the same static key inside a loop are caught accurately.
- **Acceptance Criteria**: Add parametrized retention edge-case tests in `tests/test_av005_task_lifetime.py`.
- **Files**: `src/asyncvet/analyzer.py`, `tests/test_av005_task_lifetime.py`
- **Difficulty**: Easy–Medium | **Background**: Python `ast` & `asyncio`

### 3. Improve `AV002` Call-Chain Grouping for Branching Sync Helpers
- **Problem**: When a single helper calls multiple distinct blocking sinks across different lines, diagnostics repeat shared call prefixes verbatim.
- **Expected Behavior**: Deterministic ordering and cleaner grouped text presentation without hiding any terminal sink or modifying SARIF `codeFlows` parity.
- **Acceptance Criteria**: Regression tests in `tests/test_type_aware_callgraph.py` and `tests/test_formatters.py`.
- **Files**: `src/asyncvet/callgraph.py`, `src/asyncvet/formatters.py`
- **Difficulty**: Medium | **Background**: Graph algorithms & formatting

### 4. Runtime Guard: Optional Blocking-Thread Detection for `logging.FileHandler`
- **Problem**: Synchronous disk-writing `logging.FileHandler` calls on high-throughput event loops stall latencies; add an opt-in `LoopGuardConfig` flag without breaking default `pytest` console logging.
- **Expected Behavior**: Opt-in runtime check documented clearly with zero false positives in default mode.
- **Acceptance Criteria**: Configurable flag in `LoopGuardConfig` + stress/runtime tests.
- **Files**: `src/asyncvet/guard.py`, `tests/test_guard_runtime.py`
- **Difficulty**: Hard | **Background**: Python `logging` & `asyncio`
